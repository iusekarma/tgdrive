"""What a drive is made of, for its debug page (TGDRIVE_DEBUG): its files by
extension with what has been made of them, how they sit in Telegram, what
is missing or broken, and what its photos, music and database rows come to.

Reads the database and local disk only, nothing from Telegram. Every file's
name and details are decrypted for it, off the event loop: a second or so in
a drive of tens of thousands, so it is only worked out when asked for.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from collections import Counter

from . import crypto
from .dates import believable
from .storage import Drive, Storage
from .thumbs import FACES_LEVEL

#: A .ts file no larger is TypeScript, not a video (format.ts), so they are counted apart.
TS_TEXT_MAX = 1024 * 1024
#: Upper ends of the groups files are counted in by size; the last has none.
SIZE_STEPS = (100 * 1024, 1024 ** 2, 10 * 1024 ** 2, 100 * 1024 ** 2, 1024 ** 3)
#: Broken files named, at most.
NAMED = 50


async def drive_stats(store: Storage, drive: Drive) -> dict:
    conn = store.conn
    of_drive = "(SELECT id FROM nodes WHERE drive_id = ?)"

    def rows(sql: str) -> list[sqlite3.Row]:
        return conn.execute(sql, (drive.id,)).fetchall()

    def one(sql: str) -> sqlite3.Row:
        return conn.execute(sql, (drive.id,)).fetchone()

    nodes = rows("SELECT id, parent_id, kind, name_enc, wrapped_key, size, state, created_at, info_enc, trashed_at, "
                 "content_hash FROM nodes WHERE drive_id = ?")
    chunks = rows("SELECT c.node_id, c.chat_id, c.message_id, c.size, c.format, c.pack_offset, c.pack_length "
                  "FROM nodes n CROSS JOIN chunks c ON c.node_id = n.id WHERE n.drive_id = ?")
    thumb_rows = rows("SELECT t.node_id, t.chat_id, t.message_id, t.pack_length "
                      "FROM nodes n CROSS JOIN thumbs t ON t.node_id = n.id WHERE n.drive_id = ?")
    sheet_rows = rows("SELECT s.node_id, s.level, s.part, s.chat_id, s.message_id, s.pack_length "
                      "FROM nodes n CROSS JOIN sheets s ON s.node_id = n.id WHERE n.drive_id = ?")
    shared = conn.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT c.chat_id, c.message_id FROM nodes n CROSS JOIN chunks c ON c.node_id = n.id "
        "WHERE n.drive_id = ?1 AND c.pack_offset IS NOT NULL) m WHERE EXISTS (SELECT 1 FROM chunks o JOIN nodes p "
        "ON p.id = o.node_id WHERE o.chat_id = m.chat_id AND o.message_id = m.message_id AND p.drive_id != ?1)",
        (drive.id,)).fetchone()[0]

    ids = {r["id"] for r in nodes}
    waiting = {i: (w.size, len(w.blob)) for i, w in store._waiting.items() if i in ids}
    queued = [slot for slot in store._thumb_queue if slot.partition(".")[0] in ids]
    failed = {r["node_id"] for r in rows("SELECT u.node_id FROM unmakeable u JOIN nodes n ON n.id = u.node_id "
                                         "WHERE n.drive_id = ? AND u.what = 'thumb'")}

    vision = one("SELECT (SELECT COUNT(*) FROM vision_drives WHERE drive_id = ?1) AS on_here, "
                 "(SELECT model FROM vision) AS model")
    vectors = rows("SELECT v.model, COUNT(*) AS files, SUM(v.vectors_enc IS NULL) AS blank, "
                   "TOTAL(LENGTH(v.vectors_enc)) AS bytes FROM nodes n CROSS JOIN vectors v ON v.node_id = n.id "
                   "WHERE n.drive_id = ? GROUP BY v.model")
    scans = one(f"SELECT COUNT(*) AS files, TOTAL(full AND NOT frames) AS full, TOTAL(NOT readable) AS unreadable "
                f"FROM face_scans WHERE node_id IN {of_drive}")
    faces = one(f"SELECT COUNT(*) AS faces, TOTAL(person_id IS NOT NULL) AS known, TOTAL(LENGTH(face_enc)) AS bytes "
                f"FROM faces WHERE NOT not_face AND node_id IN {of_drive}")
    people = one("SELECT COUNT(*) AS people, TOTAL(name_enc IS NOT NULL) AS named FROM people WHERE drive_id = ?")

    def count(table: str, where: str = "drive_id = ?") -> int:
        return one(f"SELECT COUNT(*) FROM {table} WHERE {where}")[0]

    out = {
        "created_at": one("SELECT created_at FROM drives WHERE id = ?")[0],
        "photos": {
            "search_on": bool(vision["on_here"]), "model": vision["model"],
            "indexed": [{"model": r["model"], "files": r["files"], "blank": r["blank"]} for r in vectors],
            "faces_on": count("face_drives") > 0, "scanned": scans["files"], "scanned_full": int(scans["full"]),
            "unreadable": int(scans["unreadable"]), "faces": faces["faces"], "faces_known": int(faces["known"]),
            "people": people["people"], "people_named": int(people["named"]),
            "albums": count("albums"),
            "in_albums": count("album_items", "album_id IN (SELECT id FROM albums WHERE drive_id = ?)"),
        },
        "music": {"library": count("music_library") > 0, "plays": count("plays"), "playlists": count("playlists"),
                  "starred": count("stars"), "rated": count("ratings")},
        "starred": count("node_stars"),
    }
    worked_out = await asyncio.to_thread(
        _work_out, store, drive, nodes, chunks, thumb_rows, sheet_rows, waiting, queued, failed)
    out |= worked_out
    out["telegram"]["shared_packs"] = shared
    out["database"] |= {"vectors": int(sum(r["bytes"] for r in vectors)), "faces": int(faces["bytes"])}
    return out


def _live(nodes: list[sqlite3.Row]) -> dict[str, int]:
    """How deep each node is (1: at the top), those in the trash or under a folder in it left out."""
    children: dict[str | None, list[sqlite3.Row]] = {}
    for r in nodes:
        if r["trashed_at"] is None:
            children.setdefault(r["parent_id"], []).append(r)
    depths: dict[str, int] = {}
    level: list[str | None] = [None]
    depth = 0
    while level:
        depth += 1
        below = [r for parent in level for r in children.get(parent, ())]
        depths.update((r["id"], depth) for r in below)
        level = [r["id"] for r in below if r["kind"] == "dir"]
    return depths


def _size_step(size: int) -> int:
    return next((i for i, step in enumerate(SIZE_STEPS) if size < step), len(SIZE_STEPS))


def _work_out(store: Storage, drive: Drive, nodes, chunks, thumb_rows, sheet_rows,
              waiting: dict[str, tuple[int, int]], queued: list[str], failed: set[str]) -> dict:
    """Everything that takes a look at each row. In a thread: no database here."""
    depths = _live(nodes)
    ids = {r["id"] for r in nodes}

    # Thumbnails and previews, as Storage.has_thumbnail and has_sheet have them.
    cached: dict[str, int] = {}   # slot -> bytes on local disk
    if store.thumb_dir:
        for path, size, _ in store._thumb_files():
            slot, ext = os.path.splitext(os.path.basename(path))
            if ext == ".thumb" and slot.partition(".")[0] in ids:
                cached[slot] = size
    with_thumb = {r["node_id"] for r in thumb_rows} | {s for s in cached if "." not in s} if store.thumb_dir else set()
    with_sheet = ({r["node_id"] for r in sheet_rows if r["level"] == 0 and r["part"] == 0}
                  | {s.partition(".")[0] for s in queued if s.endswith(".s0.0")}) if store.thumb_dir else set()

    stored: Counter[str] = Counter()   # node -> bytes of it in Telegram
    formats: Counter[int] = Counter()
    chats: Counter[str] = Counter()
    single, packs = set(), set()
    packed_files = set()
    sealed = 0
    for c in chunks:
        message = (c["chat_id"], c["message_id"])
        stored[c["node_id"]] += c["size"]
        formats[c["format"]] += 1
        sealed += c["pack_length"] or crypto.sealed_size(c["format"], c["size"])
        if c["pack_offset"] is None:
            single.add(message)
        else:
            packs.add(message)
            packed_files.add(c["node_id"])
    pictures = {(r["chat_id"], r["message_id"]) for r in [*thumb_rows, *sheet_rows]}
    everything = single | packs | pictures
    for chat, _ in everything:
        chats[chat] += 1

    kinds: dict[tuple[str, bool], dict] = {}
    sizes = [{"below": step, "files": 0, "bytes": 0} for step in (*SIZE_STEPS, None)]
    months: dict[str, dict] = {}
    levels: Counter[int] = Counter()
    copies: Counter[bytes] = Counter()
    copy_size: dict[bytes, int] = {}
    broken: list[dict] = []
    totals = {"files": 0, "folders": 0, "bytes": 0, "empty_files": 0, "empty_folders": 0, "trashed_files": 0,
              "trashed_folders": 0, "trashed_bytes": 0, "uploading": 0, "deepest": max(depths.values(), default=0),
              "largest": 0, "first_added": None, "last_added": None}
    parents = {r["parent_id"] for r in nodes if r["id"] in depths}
    info_unreadable = broken_files = 0

    for r in nodes:
        live, file = r["id"] in depths, r["kind"] == "file"
        if r["state"] != "ready":
            totals["uploading"] += 1
            continue
        if not file:
            totals["folders" if live else "trashed_folders"] += 1
            totals["empty_folders"] += live and r["id"] not in parents
            continue
        size = r["size"]
        name = drive.keys.decrypt_name(r["id"], r["name_enc"])
        if r["id"] not in waiting and (stored[r["id"]] != size or r["id"] not in stored):
            broken_files += 1
            if len(broken) < NAMED:
                broken.append({"id": r["id"], "name": name, "size": size, "stored": stored[r["id"]]})
        if not live:
            totals["trashed_files"] += 1
            totals["trashed_bytes"] += size
            continue
        totals["files"] += 1
        totals["bytes"] += size
        totals["empty_files"] += size == 0
        totals["largest"] = max(totals["largest"], size)
        totals["first_added"] = min(totals["first_added"] or r["created_at"], r["created_at"])
        totals["last_added"] = max(totals["last_added"] or 0, r["created_at"])
        step = sizes[_size_step(size)]
        month = months.setdefault(time.strftime("%Y-%m", time.localtime(r["created_at"])), {"files": 0, "bytes": 0})
        for group in (step, month):
            group["files"] += 1
            group["bytes"] += size
        if r["content_hash"] is not None and size > 0:
            copies[r["content_hash"]] += 1
            copy_size[r["content_hash"]] = size

        info: dict = {}
        if r["info_enc"]:
            try:
                key = drive.keys.unwrap_file_key(r["id"], r["wrapped_key"])
                info = believable(json.loads(crypto.decrypt_info(key, r["id"], r["info_enc"])), r["created_at"])
            except Exception:   # counted: the rest still shows
                info_unreadable += 1
        ext = name.rpartition(".")[2].lower() if "." in name else ""
        k = kinds.setdefault((ext, ext == "ts" and size > TS_TEXT_MAX), {
            "ext": ext, "files": 0, "bytes": 0, "largest": 0, "thumbs": 0, "thumbs_failed": 0, "previews": 0,
            "hashed": 0, "info": 0, "taken": 0, "titled": 0, "timed": 0, "seconds": 0.0})
        k["files"] += 1
        k["bytes"] += size
        k["largest"] = max(k["largest"], size)
        k["thumbs"] += r["id"] in with_thumb
        k["thumbs_failed"] += r["id"] in failed and r["id"] not in with_thumb
        k["hashed"] += r["content_hash"] is not None
        k["info"] += bool(info)
        k["taken"] += bool(info.get("taken"))
        k["titled"] += bool(info.get("title"))
        if isinstance(info.get("duration"), (int, float)):
            k["timed"] += 1
            k["seconds"] += info["duration"]
        if r["id"] in with_sheet:
            k["previews"] += 1
            levels[(info.get("sheets") or {}).get("levels", 0)] += 1

    extra = {h: n - 1 for h, n in copies.items() if n > 1}
    face_parts = sum(r["level"] == FACES_LEVEL for r in sheet_rows)
    return {
        "totals": totals,
        "kinds": sorted(kinds.values(), key=lambda k: -k["bytes"]),
        "sizes": sizes,
        "months": [{"month": m, **months[m]} for m in sorted(months)],
        "preview_levels": [{"levels": n, "videos": levels[n]} for n in sorted(levels)],
        "copies": {"contents": len(extra), "files": sum(extra.values()),
                   "bytes": sum(n * copy_size[h] for h, n in extra.items())},
        "telegram": {
            "messages": len(everything), "single": len(single), "packs": len(packs), "pictures": len(pictures),
            "chunks": len(chunks), "formats": {str(f): n for f, n in sorted(formats.items())},
            "packed_files": len(packed_files), "sealed_bytes": sealed,
            "thumb_rows": len(thumb_rows), "sheet_rows": len(sheet_rows) - face_parts, "face_rows": face_parts,
            "picture_bytes": sum(r["pack_length"] for r in [*thumb_rows, *sheet_rows]),
            "chats": [{"chat_id": c, "messages": n} for c, n in chats.most_common()],
            "first_message": min((m for _, m in everything), default=None),
            "last_message": max((m for _, m in everything), default=None),
        },
        "here": {"waiting_files": len(waiting), "waiting_bytes": sum(b for _, b in waiting.values()),
                 "queued_pictures": len(queued), "cached_pictures": len(cached), "cached_bytes": sum(cached.values())},
        "trouble": {"broken": broken_files, "files": broken, "info_unreadable": info_unreadable},
        "database": {"nodes": len(nodes), "names": sum(len(r["name_enc"]) for r in nodes),
                     "info": sum(len(r["info_enc"] or b"") for r in nodes)},
    }
