"""The gallery: every photo and video in a drive, newest first, and albums.

The index is built in memory from the tree, as the music library's is, and
kept until the tree changes (`Storage.version`). It holds only what orders
and groups the files: each one's id, kind, date and folder. Names, sizes and
thumbnails are read again for the page asked for, so they are never stale.

A file's date is when it was taken (EXIF, from its details), failing that
its own last-modified time, failing that when it was uploaded. `taken` is
camera-local with no time zone; it is kept as if it were UTC, so the day and
hour shown are the camera's, and the page shows it in UTC (see `local`).

Folders can be hidden from the gallery (screenshots, app folders): what is
in them, at any depth, leaves the timeline and the folder list, but still
shows in an album it was put in, and in the folder's own page. The list is
the drive's gallery settings, sealed with the album key.

A file whose date isn't when it was taken, and that hasn't been read for
one (`dated` in its details), is `undated`: photodates.py reads it.

An album is a name, sealed with the drive's album key, and a set of files.
Its files show in the gallery's order, newest first. An album holds only
photos and videos; anything else given is left out. A file in the trash
stays in its albums and shows again when restored; deleting it takes it out.
"""
from __future__ import annotations

import calendar
import json
import os
import sqlite3
import time
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime

from . import crypto
from .fuzzy import Fuzzy, fold
from .storage import Drive, Entry, NotFound, Storage, StorageError
from .videosheets import frames_made, is_video

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".heic", ".heif", ".hif"}
KINDS = ("image", "video")
#: The top of the drive, as a folder id.
ROOT = "root"
NAME_MAX = 200


def media_kind(name: str, size: int) -> str | None:
    """"image", "video" or None, by the file's extension, as format.ts has it."""
    if os.path.splitext(name)[1].lower() in IMAGE_EXTENSIONS:
        return "image"
    return "video" if is_video(name, size) else None


@dataclass(frozen=True)
class Item:
    id: str
    kind: str
    #: Unix seconds; for a photo's `taken`, its camera-local time as if UTC.
    at: int
    #: Where `at` came from: "taken", "modified" or "added".
    source: str
    parent_id: str | None
    #: In a folder hidden from the gallery, or under one.
    hidden: bool = False
    #: Not dated by when it was taken, and not read for a date yet.
    undated: bool = False
    #: A video with a preview sheet.
    sheet: bool = False
    #: How many preview frames a video has, on all its levels.
    frames: int = 0


def _taken(text: str) -> int | None:
    try:
        return calendar.timegm(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timetuple())
    except (TypeError, ValueError):
        return None


class Gallery:
    def __init__(self, store: Storage):
        self.store = store
        self._cache: dict[str, tuple[int, frozenset[str], list[Item]]] = {}   # drive id -> (tree version, hidden, items)

    @property
    def conn(self) -> sqlite3.Connection:
        return self.store.conn

    # --- the index ------------------------------------------------------------

    def items(self, drive: Drive) -> list[Item]:
        """Every photo and video not in the trash, newest first, hidden ones included."""
        hidden = frozenset(self.hidden(drive))
        cached = self._cache.get(drive.id)
        if cached and cached[0] == self.store.version and cached[1] == hidden:
            return cached[2]
        version = self.store.version
        items = self._build(drive, hidden)
        self._cache[drive.id] = (version, hidden, items)
        return items

    def within(self, drive: Drive, folder_id: str | None) -> list[Item]:
        """Those of `items` in the folder, at any depth; None: all of them."""
        return self.under(drive, None if folder_id is None else [folder_id])

    def under(self, drive: Drive, folder_ids: Collection[str] | None) -> list[Item]:
        """Those of `items` in any of the folders, at any depth; None: all of them."""
        if folder_ids is None:
            return self.items(drive)
        folders = self._under(drive, set(folder_ids))
        return [i for i in self.items(drive) if i.parent_id in folders]

    def _build(self, drive: Drive, hidden_folders: frozenset[str]) -> list[Item]:
        rows = self.conn.execute(
            "SELECT id, parent_id, kind, name_enc, size, created_at, wrapped_key, info_enc FROM nodes "
            "WHERE drive_id = ? AND state = 'ready' AND trashed_at IS NULL", (drive.id,)).fetchall()
        # Down from the top, so what is under a trashed folder is left out.
        children: dict[str | None, list[sqlite3.Row]] = {}
        for r in rows:
            children.setdefault(r["parent_id"], []).append(r)
        todo: list[tuple[str | None, bool]] = [(None, False)]
        items = []
        while todo:
            parent, hidden = todo.pop()
            for r in children.get(parent, ()):
                if r["kind"] == "dir":
                    todo.append((r["id"], hidden or r["id"] in hidden_folders))
                    continue
                kind = media_kind(drive.keys.decrypt_name(r["id"], r["name_enc"]), r["size"])
                if kind is None:
                    continue
                at, source, info = r["created_at"], "added", {}
                if r["info_enc"]:
                    try:
                        key = drive.keys.unwrap_file_key(r["id"], r["wrapped_key"])
                        info = json.loads(crypto.decrypt_info(key, r["id"], r["info_enc"]))
                    except Exception:   # unreadable details only cost the better date
                        info = {}
                    taken = _taken(info.get("taken"))
                    if taken is not None:
                        at, source = taken, "taken"
                    elif isinstance(info.get("modified"), int):
                        at, source = info["modified"], "modified"
                sheets = (info.get("sheets") or {}) if kind == "video" else {}
                items.append(Item(r["id"], kind, at, source, r["parent_id"], hidden,
                                  source != "taken" and not info.get("dated"),
                                  sheets.get("levels", 0) > 0, frames_made(sheets)))
        items.sort(key=lambda i: (-i.at, i.id))
        return items

    def page(self, drive: Drive, items: list[Item], offset: int, limit: int) -> list[tuple[Entry, Item, list[Entry]]]:
        """Entries for items[offset:offset + limit], each with the folders it is in."""
        chosen = items[offset:offset + limit]
        if not chosen:
            return []
        rows = {r["id"]: r for r in self.conn.execute(
            f"SELECT * FROM nodes WHERE id IN ({','.join('?' * len(chosen))})", [i.id for i in chosen])}
        starred = self.store._starred_ids(drive)
        paths: dict[str | None, list[Entry]] = {}
        out = []
        for item in chosen:
            row = rows.get(item.id)
            if row is None:   # deleted since the index was built
                continue
            if item.parent_id not in paths:
                paths[item.parent_id] = self.store.path(drive, item.parent_id)
            out.append((self.store._entry(drive, row, starred), item, paths[item.parent_id]))
        return out

    def select(self, drive: Drive, kind: str | None = None, album_id: str | None = None,
               folder_id: str | None = None, starred: bool = False, query: str = "",
               fuzzy: bool = False, only: Collection[str] | None = None,
               also: Mapping[str, Collection[str]] | None = None, within: str | None = None) -> list[Item]:
        """The timeline (hidden folders left out), or one album's, or what is
        right in one folder (ROOT for the top of the drive), of one kind or both.
        `starred` keeps only what is starred, or in a starred folder at any
        depth; on the timeline that includes what is in hidden folders, as a
        star is chosen as an album is. `query` keeps what matches a search (see
        `_matching`), with `fuzzy` loosely (see fuzzy.py); `also` has more names
        to search some files by, those of the people in them. `only`: none but
        these. `within`: only what is in this folder at any depth, hidden or not."""
        items = self.items(drive) if within is None else self.within(drive, self._folder(drive, within))
        if kind:
            items = [i for i in items if i.kind == kind]
        if only is not None:
            items = [i for i in items if i.id in only]
        if starred:
            stars = self.store._starred_ids(drive)
            folders = self._under(drive, stars)
            items = [i for i in items if i.id in stars or i.parent_id in folders]
        if album_id is not None:
            members = self._members(drive, album_id)
            items = [i for i in items if i.id in members]
        elif folder_id is not None:
            parent = self._folder(drive, folder_id)
            items = [i for i in items if i.parent_id == parent]
        elif not starred and within is None:
            items = [i for i in items if not i.hidden]
        if query.strip():
            items = self._matching(drive, items, query, folder_id is None, fuzzy, also or {})
        return items

    def _matching(self, drive: Drive, items: list[Item], query: str, folders: bool, fuzzy: bool,
                  also: Mapping[str, Collection[str]]) -> list[Item]:
        """Those of `items`, in their order, with every word of `query`, in any case,
        in the file's name, in one `also` has for it or, with `folders`, in the
        name of a folder it is in, at any depth. Names are decrypted for this and not kept."""
        close = Fuzzy(query) if fuzzy else None
        terms = close.terms if close else query.casefold().split()
        plain = fold if close else str.casefold

        def has(term: str, name: str) -> bool:
            return close.term_cost(term, name) is not None if close else term in name

        wanted = {i.id for i in items}
        names: dict[str, str] = {}
        parents: dict[str, str | None] = {}
        for r in self.conn.execute(
                "SELECT id, parent_id, kind, name_enc FROM nodes "
                "WHERE drive_id = ? AND state = 'ready' AND trashed_at IS NULL", (drive.id,)):
            if r["id"] in wanted or (folders and r["kind"] == "dir"):
                names[r["id"]] = plain(drive.keys.decrypt_name(r["id"], r["name_enc"]))
                parents[r["id"]] = r["parent_id"]
        left: dict[str | None, list[str]] = {}   # folder id -> the terms neither it nor one above it has

        def missing(folder: str | None) -> list[str]:
            if folder not in left:
                above = []
                at = folder
                while folders and at in names:
                    above.append(names[at])
                    at = parents[at]
                left[folder] = [t for t in terms if not any(has(t, name) for name in above)]
            return left[folder]

        def found(item: Item) -> bool:
            own = [names[item.id], *map(plain, also.get(item.id, ()))]
            return all(any(has(t, name) for name in own) for t in missing(item.parent_id))

        return [i for i in items if i.id in names and found(i)]

    def _under(self, drive: Drive, roots: set[str]) -> set[str]:
        """The folders among `roots`, and every folder inside them."""
        rows = self.conn.execute(
            "SELECT id, parent_id FROM nodes WHERE drive_id = ? AND kind = 'dir' AND trashed_at IS NULL",
            (drive.id,)).fetchall()
        children: dict[str | None, list[str]] = {}
        ids = set()
        for r in rows:
            children.setdefault(r["parent_id"], []).append(r["id"])
            ids.add(r["id"])
        found = roots & ids
        todo = list(found)
        while todo:
            for child in children.get(todo.pop(), ()):
                found.add(child)
                todo.append(child)
        return found

    def _folder(self, drive: Drive, folder_id: str) -> str | None:
        if folder_id == ROOT:
            return None
        if self.store.stat(drive, folder_id).kind != "dir":
            raise StorageError("not a folder")
        return folder_id

    def folders(self, drive: Drive, only: Collection[str] | None = None) -> list[dict]:
        """Every folder with photos or videos right in it, its newest first,
        with how many and its newest's id (the cover). Hidden ones are
        included, marked, for the page to show apart. With `only`, as if there
        were none but these, and hidden folders left out, as on the timeline."""
        found: dict[str | None, dict] = {}
        items = self.items(drive) if only is None else self.select(drive, only=only)
        for item in items:   # newest first, so a folder's first is its cover
            folder = found.get(item.parent_id)
            if folder is None:
                folder = found[item.parent_id] = {"id": item.parent_id or ROOT, "count": 0, "cover": item.id,
                                                  "at": item.at, "hidden": item.hidden}
            folder["count"] += 1
        out = []
        for parent, folder in found.items():
            path = self.store.path(drive, parent)
            out.append({**folder, "name": path[-1].name if path else drive.name,
                        "path": [{"id": p.id, "name": p.name} for p in path[:-1]]})
        return out

    def undated(self, drive: Drive) -> list[str]:
        """Photos and videos with no date taken and not read for one yet, newest first."""
        return [i.id for i in self.items(drive) if i.undated]

    # --- hidden folders -------------------------------------------------------

    def hidden(self, drive: Drive) -> list[str]:
        """The folders hidden from the gallery, as chosen (some may be gone since)."""
        row = self.conn.execute("SELECT settings_enc FROM gallery_settings WHERE drive_id = ?", (drive.id,)).fetchone()
        if row is None:
            return []
        return json.loads(drive.keys.open_gallery(drive.id, row["settings_enc"]))["hidden"]

    def hidden_folders(self, drive: Drive) -> list[dict]:
        """The hidden folders still in the drive, each with the folders it is in."""
        out = []
        for folder_id in self.hidden(drive):
            try:
                path = self.store.path(drive, folder_id)
            except NotFound:
                continue
            out.append({"id": folder_id, "name": path[-1].name, "path": [{"id": p.id, "name": p.name} for p in path[:-1]]})
        return out

    def set_hidden(self, drive: Drive, folder_ids: list[str]) -> None:
        """Replaces the hidden folders. Each must be a folder in the drive;
        ones since deleted are dropped."""
        keep = []
        for folder_id in dict.fromkeys(folder_ids):
            try:
                if self.store.stat(drive, folder_id).kind != "dir":
                    raise StorageError("only folders can be hidden")
            except NotFound:
                if folder_id in self.hidden(drive):
                    continue   # deleted since it was hidden
                raise
            keep.append(folder_id)
        blob = drive.keys.seal_gallery(drive.id, json.dumps({"hidden": keep}).encode())
        with self.conn:
            self.conn.execute(
                "INSERT INTO gallery_settings (drive_id, settings_enc, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT (drive_id) DO UPDATE SET settings_enc = excluded.settings_enc, updated_at = excluded.updated_at",
                (drive.id, blob, int(time.time())))

    @staticmethod
    def months(items: list[Item]) -> list[tuple[str, int]]:
        """("2026-12", how many), in the order of `items`. Dates are as `at` is, in UTC."""
        counts: dict[str, int] = {}
        for item in items:
            month = time.strftime("%Y-%m", time.gmtime(item.at))
            counts[month] = counts.get(month, 0) + 1
        return list(counts.items())

    # --- albums ---------------------------------------------------------------

    def _seal(self, drive: Drive, album_id: str, name: str) -> bytes:
        return drive.keys.seal_album(album_id, name.encode("utf-8"))

    def _name(self, drive: Drive, row: sqlite3.Row) -> str:
        return drive.keys.open_album(row["id"], row["name_enc"]).decode("utf-8")

    def _row(self, drive: Drive, album_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM albums WHERE id = ? AND drive_id = ?", (album_id, drive.id)).fetchone()
        if row is None:
            raise NotFound("no such album")
        return row

    def _members(self, drive: Drive, album_id: str) -> set[str]:
        self._row(drive, album_id)
        return {r[0] for r in self.conn.execute("SELECT node_id FROM album_items WHERE album_id = ?", (album_id,))}

    def albums(self, drive: Drive) -> list[dict]:
        """Every album, newest change first: its name, how many of its files
        show (none in the trash), and its cover: the one chosen, or else the newest."""
        items = self.items(drive)
        rank = {i.id: n for n, i in enumerate(items)}
        members: dict[str, list[str]] = {}
        for r in self.conn.execute(
                "SELECT i.album_id, i.node_id FROM album_items i JOIN albums a ON a.id = i.album_id "
                "WHERE a.drive_id = ?", (drive.id,)):
            if r["node_id"] in rank:
                members.setdefault(r["album_id"], []).append(r["node_id"])
        out = []
        for row in self.conn.execute("SELECT * FROM albums WHERE drive_id = ? ORDER BY updated_at DESC, id",
                                     (drive.id,)).fetchall():
            shown = sorted(members.get(row["id"], ()), key=rank.__getitem__)
            cover = row["cover_id"] if row["cover_id"] in rank else (shown[0] if shown else None)
            out.append({"id": row["id"], "name": self._name(drive, row), "count": len(shown), "cover": cover,
                        "created_at": row["created_at"], "updated_at": row["updated_at"]})
        return out

    def album(self, drive: Drive, album_id: str) -> dict:
        self._row(drive, album_id)
        return next(a for a in self.albums(drive) if a["id"] == album_id)

    def create(self, drive: Drive, name: str, node_ids: list[str] = ()) -> tuple[str, int]:
        """Returns the new album's id and how many of the files went in."""
        name = _check_name(name)
        album_id = uuid.uuid4().hex
        now = int(time.time())
        with self.conn:
            self.conn.execute(
                "INSERT INTO albums (id, drive_id, name_enc, cover_id, created_at, updated_at) VALUES (?, ?, ?, NULL, ?, ?)",
                (album_id, drive.id, self._seal(drive, album_id, name), now, now))
        added = self.add(drive, album_id, list(node_ids)) if node_ids else 0
        return album_id, added

    def update(self, drive: Drive, album_id: str, *, name: str | None = None,
               cover_id: str | None = None, clear_cover: bool = False) -> None:
        self._row(drive, album_id)
        with self.conn:
            if name is not None:
                self.conn.execute("UPDATE albums SET name_enc = ? WHERE id = ?",
                                  (self._seal(drive, album_id, _check_name(name)), album_id))
            if cover_id is not None:
                if cover_id not in self._members(drive, album_id):
                    raise StorageError("the cover must be in the album")
                self.conn.execute("UPDATE albums SET cover_id = ? WHERE id = ?", (cover_id, album_id))
            elif clear_cover:
                self.conn.execute("UPDATE albums SET cover_id = NULL WHERE id = ?", (album_id,))
            self._touch(album_id)

    def _touch(self, album_id: str) -> None:
        # Always forwards: two edits in one second still move it.
        self.conn.execute("UPDATE albums SET updated_at = MAX(?, updated_at + 1) WHERE id = ?",
                          (int(time.time()), album_id))

    def add(self, drive: Drive, album_id: str, node_ids: list[str]) -> int:
        """Adds the photos and videos among them; returns how many were new to it."""
        self._row(drive, album_id)
        media = []
        for node_id in dict.fromkeys(node_ids):
            entry = self.store.stat(drive, node_id)
            if entry.kind == "file" and media_kind(entry.name, entry.size):
                media.append(node_id)
        now = int(time.time())
        with self.conn:
            before = self.conn.total_changes
            self.conn.executemany(
                "INSERT OR IGNORE INTO album_items (album_id, node_id, added_at) VALUES (?, ?, ?)",
                [(album_id, n, now) for n in media])
            added = self.conn.total_changes - before
            if added:
                self._touch(album_id)
        return added

    def remove(self, drive: Drive, album_id: str, node_ids: list[str]) -> None:
        """Takes the files out of the album; the files themselves stay."""
        self._row(drive, album_id)
        with self.conn:
            self.conn.executemany("DELETE FROM album_items WHERE album_id = ? AND node_id = ?",
                                  [(album_id, n) for n in node_ids])
            self.conn.execute("UPDATE albums SET cover_id = NULL WHERE id = ? AND cover_id NOT IN "
                              "(SELECT node_id FROM album_items WHERE album_id = ?)", (album_id, album_id))
            self._touch(album_id)

    def delete(self, drive: Drive, album_id: str) -> None:
        """The album goes; its files stay."""
        self._row(drive, album_id)
        with self.conn:
            self.conn.execute("DELETE FROM albums WHERE id = ?", (album_id,))


def _check_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise StorageError("an album needs a name")
    if len(name) > NAME_MAX:
        raise StorageError(f"an album's name is at most {NAME_MAX} characters")
    return name
