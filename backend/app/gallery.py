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

The feed is the gallery shuffled, one at a time, as a phone app shows short
videos: by its own settings (kept with the hidden folders), only photos or
only videos, only upright videos, none longer than so long, only from some
folders, never from others. A seed makes each shuffle, so one feed's pages
follow on with nothing twice; a feed opened again has a new one. Each file's
place comes from the seed and its own id alone, so one taken out or added
leaves the others in the order they were in. It can go in order instead: by
date, name or size, all together or folder by folder.

An album is a name, sealed with the drive's album key, and a set of files.
Its files show in the gallery's order, newest first. An album holds only
photos and videos; anything else given is left out. A file in the trash
stays in its albums and shows again when restored; deleting it takes it out.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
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
#: What the feed can go by.
FEED_ORDERS = ("shuffle", "date", "name", "size")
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
    #: Seconds, of a video whose length is known.
    duration: float | None = None
    #: As shown; 0 when not known.
    width: int = 0
    height: int = 0
    #: Bytes.
    size: int = 0


def _taken(text: str) -> int | None:
    try:
        return calendar.timegm(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timetuple())
    except (TypeError, ValueError):
        return None


class Gallery:
    def __init__(self, store: Storage):
        self.store = store
        self._cache: dict[str, tuple[int, frozenset[str], list[Item]]] = {}   # drive id -> (tree version, hidden, items)
        # drive id -> (tree version, file id -> its place by name, folder id -> its place in the tree)
        self._places: dict[str, tuple[int, dict[str, int], dict[str | None, tuple[int, ...]]]] = {}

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
                duration = info.get("duration") if kind == "video" else None
                items.append(Item(r["id"], kind, at, source, r["parent_id"], hidden,
                                  source != "taken" and not info.get("dated"),
                                  sheets.get("levels", 0) > 0, frames_made(sheets),
                                  float(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
                                  _size(info.get("width")), _size(info.get("height")), r["size"]))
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
            items = self._matching(drive, items, query, folder_id is None, fuzzy, also or {}, within)
        return items

    def _matching(self, drive: Drive, items: list[Item], query: str, folders: bool, fuzzy: bool,
                  also: Mapping[str, Collection[str]], within: str | None = None) -> list[Item]:
        """Those of `items`, in their order, with every word of `query`, in any case,
        in the file's name, in one `also` has for it or, with `folders`, in the
        name of a folder it is in, at any depth, up to but not `within`, which all of
        them are in. Names are decrypted for this and not kept."""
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
                while folders and at in names and at != within:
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

    def folders(self, drive: Drive, only: Collection[str] | None = None, within: str | None = None) -> list[dict]:
        """Every folder with photos or videos right in it, its newest first,
        with how many and its newest's id (the cover). Hidden ones are
        included, marked, for the page to show apart. With `only`, as if there
        were none but these, and hidden folders left out, as on the timeline.
        `within`: only the folders in this one, at any depth, those hidden too."""
        found: dict[str | None, dict] = {}
        top = None if within is None else self._folder(drive, within)
        items = self.within(drive, top) if only is None else self.select(drive, only=only, within=within)
        for item in items:   # newest first, so a folder's first is its cover
            if top is not None and item.parent_id == top:
                continue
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

    # --- settings: hidden folders and the feed ---------------------------------

    def _settings(self, drive: Drive) -> dict:
        row = self.conn.execute("SELECT settings_enc FROM gallery_settings WHERE drive_id = ?", (drive.id,)).fetchone()
        return {} if row is None else json.loads(drive.keys.open_gallery(drive.id, row["settings_enc"]))

    def _save(self, drive: Drive, **changed) -> None:
        blob = drive.keys.seal_gallery(drive.id, json.dumps({**self._settings(drive), **changed}).encode())
        with self.conn:
            self.conn.execute(
                "INSERT INTO gallery_settings (drive_id, settings_enc, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT (drive_id) DO UPDATE SET settings_enc = excluded.settings_enc, updated_at = excluded.updated_at",
                (drive.id, blob, int(time.time())))

    def hidden(self, drive: Drive) -> list[str]:
        """The folders hidden from the gallery, as chosen (some may be gone since)."""
        return self._settings(drive).get("hidden", [])

    def hidden_folders(self, drive: Drive) -> list[dict]:
        """The hidden folders still in the drive, each with the folders it is in.
        Those in the trash, or in a folder there, are left out: nothing in them
        shows in Gallery anyway. They stay chosen, so one restored is hidden again."""
        out = []
        for folder_id in self.hidden(drive):
            try:
                if self.store.in_trash(drive, folder_id):
                    continue
                path = self.store.path(drive, folder_id)
            except NotFound:
                continue
            out.append({"id": folder_id, "name": path[-1].name, "path": [{"id": p.id, "name": p.name} for p in path[:-1]]})
        return out

    def set_hidden(self, drive: Drive, folder_ids: list[str]) -> None:
        """Replaces the hidden folders. Each must be a folder in the drive;
        ones since deleted are dropped. Ones hidden before and in the trash
        now are kept, as hidden_folders doesn't list them to be sent back."""
        keep = []
        for folder_id in self.hidden(drive):
            try:
                if folder_id not in folder_ids and self.store.in_trash(drive, folder_id):
                    keep.append(folder_id)
            except NotFound:
                pass
        for folder_id in dict.fromkeys(folder_ids):
            try:
                if self.store.stat(drive, folder_id).kind != "dir":
                    raise StorageError("only folders can be hidden")
            except NotFound:
                if folder_id in self.hidden(drive):
                    continue   # deleted since it was hidden
                raise
            keep.append(folder_id)
        self._save(drive, hidden=keep)

    def feed_settings(self, drive: Drive) -> dict:
        """The feed's settings (FEED_DEFAULTS for those never set). Folders
        since deleted, or in the trash, are left out of `include` and `exclude`."""
        out = {**FEED_DEFAULTS, **self._settings(drive).get("feed", {})}
        for key in ("include", "exclude"):
            out[key] = [f for f in out[key] if self._live_folder(drive, f)]
        return out

    def set_feed(self, drive: Drive, settings: Mapping) -> dict:
        """Changes the feed's settings given; the rest stay. Each folder
        given must be one in the drive; one in both lists is only excluded."""
        old = {**FEED_DEFAULTS, **self._settings(drive).get("feed", {})}
        new = {**old, **{k: v for k, v in settings.items() if k in FEED_DEFAULTS}}
        for key in ("include", "exclude"):
            new[key] = list(dict.fromkeys(new[key]))
            for folder_id in new[key]:
                if folder_id not in old[key] and self.store.stat(drive, folder_id).kind != "dir":
                    raise StorageError("only folders can be chosen")
        new["include"] = [f for f in new["include"] if f not in new["exclude"]]
        self._save(drive, feed=new)
        return self.feed_settings(drive)

    def _live_folder(self, drive: Drive, folder_id: str) -> bool:
        try:
            return self.store.stat(drive, folder_id).kind == "dir" and not self.store.in_trash(drive, folder_id)
        except NotFound:
            return False

    def feed(self, drive: Drive, seed: int, settings: Mapping | None = None, within: str | None = None,
             only: Collection[str] | None = None, starred: bool = False,
             order: str = "shuffle", desc: bool = False, by_folder: bool = False) -> list[Item]:
        """The photos and videos the feed shows, in the order `seed` shuffles
        them to, or in another of FEED_ORDERS (see `_in_order`). Folders hidden from the gallery are left out, unless one is
        chosen in `include`, or is in one chosen there that is itself hidden:
        a folder chosen doesn't bring back those hidden inside it. Videos of
        a length or a size not known yet are left out when it matters.

        `within`: what is in this folder instead, at any depth, hidden or not,
        as a folder's own feed: what it shows is chosen as above, but not where from.
        `only`: none but these, as a person's own feed, from the timeline (hidden
        folders left out) or from `within`; again not where the settings choose.
        `starred`: only what is starred, or in a starred folder at any depth, as
        `select` has it: hidden folders too, and not where the settings choose."""
        s = self.feed_settings(drive) if settings is None else {**FEED_DEFAULTS, **settings}
        kinds = {k for k, on in (("image", s["photos"]), ("video", s["videos"])) if on}
        if within is not None or only is not None or starred:
            items = self.select(drive, starred=starred, only=only, within=within)
            shown_hidden, left_out = {i.parent_id for i in items}, set()
        else:
            include = set(s["include"])
            items = self.under(drive, include) if include else self.items(drive)
            shown_hidden = self._under(drive, include & self._under(drive, set(self.hidden(drive))))
            left_out = self._under(drive, set(s["exclude"]))
        longest = s["max_length"]

        def shows(item: Item) -> bool:
            if item.kind not in kinds or item.parent_id in left_out:
                return False
            if item.hidden and item.parent_id not in shown_hidden:
                return False
            if item.kind == "video":
                if longest and (item.duration is None or item.duration > longest):
                    return False
                if s["vertical_only"] and not item.height > item.width:
                    return False
            return True

        shown = [i for i in items if shows(i)]
        if order != "shuffle":
            return self._in_order(drive, shown, order, desc, by_folder)
        salt = str(seed).encode()
        return sorted(shown, key=lambda i: hashlib.blake2b(i.id.encode(), digest_size=8, key=salt).digest())

    def _in_order(self, drive: Drive, items: list[Item], order: str, desc: bool, by_folder: bool) -> list[Item]:
        """`items` by "date", "name" or "size", ties by name. With `by_folder`,
        one folder after another down the tree: what is right in a folder, then
        the folders in it, by name (Z to A when the files are too)."""
        names, folders = self._name_places(drive)
        way = -1 if desc else 1
        folder_way = way if order == "name" else 1
        above = {f: tuple(n * folder_way for n in place) for f, place in folders.items()} if by_folder else {}

        def key(item: Item) -> tuple:
            name = names.get(item.id, 0)
            value = {"date": item.at, "size": item.size}.get(order, name)
            return above.get(item.parent_id, ()), value * way, name

        return sorted(items, key=key)

    def _name_places(self, drive: Drive) -> tuple[dict[str, int], dict[str | None, tuple[int, ...]]]:
        """Each photo's and video's place by name in the whole drive, and each
        folder's in the tree: its place among its siblings, after those of the
        folders it is in, so a folder sorts right before what is inside it.
        Kept until the tree changes, as `items` is; the names themselves aren't."""
        cached = self._places.get(drive.id)
        if cached and cached[0] == self.store.version:
            return cached[1], cached[2]
        version = self.store.version
        wanted = {i.id for i in self.items(drive)}
        files: list[tuple] = []
        children: dict[str | None, list[tuple]] = {}
        for r in self.conn.execute(
                "SELECT id, parent_id, kind, name_enc FROM nodes "
                "WHERE drive_id = ? AND state = 'ready' AND trashed_at IS NULL", (drive.id,)):
            if r["kind"] == "dir" or r["id"] in wanted:
                name = drive.keys.decrypt_name(r["id"], r["name_enc"])
                place = (_natural(name), name, r["id"])
                (children.setdefault(r["parent_id"], []) if r["kind"] == "dir" else files).append(place)
        names = {place[-1]: n for n, place in enumerate(sorted(files))}
        folders: dict[str | None, tuple[int, ...]] = {None: ()}
        todo: list[str | None] = [None]
        while todo:
            parent = todo.pop()
            for n, place in enumerate(sorted(children.get(parent, ())), 1):   # from 1, so none is its own opposite
                folders[place[-1]] = (*folders[parent], n)
                todo.append(place[-1])
        self._places[drive.id] = (version, names, folders)
        return names, folders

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

    def albums(self, drive: Drive, within: str | None = None) -> list[dict]:
        """Every album, newest change first: its name, how many of its files
        show (none in the trash), and its cover: the one chosen, or else the newest.
        `within`: only what is in this folder, at any depth, counts, and albums with none of it are left out."""
        items = self.items(drive) if within is None else self.within(drive, self._folder(drive, within))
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
            if within is not None and not shown:
                continue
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


#: The feed's settings as they are until changed. `max_length`: seconds, or None for any.
FEED_DEFAULTS: dict = {"enabled": False, "photos": True, "videos": True, "vertical_only": False,
                       "max_length": None, "include": [], "exclude": []}


def _natural(name: str) -> list:
    """To sort names as Files does: "2" before "10", case and accents aside."""
    return [int(part) if n % 2 else part for n, part in enumerate(re.split(r"([0-9]+)", fold(name)))]


def _size(value) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def _check_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise StorageError("an album needs a name")
    if len(name) > NAME_MAX:
        raise StorageError(f"an album's name is at most {NAME_MAX} characters")
    return name
