"""Favourites, ratings and playlists, and M3U files in and out.

Stars and ratings are ids and times only (`stars`, `ratings`): a song is
its file's node id, an album `al-...` and an artist `ar-...` (see
library.py), so they are the same from one index build to the next. A star
whose song has left the library stays, and shows again if the song comes
back; lists leave out what isn't in the library now.

A playlist's name and comment are sealed with the drive's music key. Its
items are node ids in order; one song may be in it more than once.
`updated_at` moves on every edit, so a Subsonic client knows to fetch it
again (it compares `changed`).

A smart playlist (`kind` "smart") has rules instead of items, sealed like
its name; its songs are worked out from them (see smart.py), so they can't
be added, moved or taken out one by one.

M3U export writes each song's path relative to the folder all of them are
in. Import matches each entry to a song in the library by its path, as
much of it as matches from the file name up: a phone's absolute path
(/storage/.../Music/Artist/Album/01.mp3) finds Music/Artist/Album/01.mp3
in the drive. Failing that, a song with the same name but another
extension (the same song, re-encoded). An entry two songs match equally
well is ambiguous and left out.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

from ..storage import Drive, NotFound, StorageError
from . import smart

KINDS = ("song", "album", "artist")

#: The most songs one playlist holds.
MAX_ITEMS = 5000
NAME_MAX = 200
COMMENT_MAX = 2000


@dataclass
class Marks:
    """A drive's stars (kind -> id -> when) and ratings (id -> 1..5)."""
    stars: dict[str, dict[str, int]]
    ratings: dict[str, int]

    def starred(self, kind: str, target_id: str) -> int | None:
        return self.stars[kind].get(target_id)

    def liked(self, song_id: str) -> bool:
        """Starred, or rated 3 or more (Namida's "rating ≥ 60 of 100")."""
        return song_id in self.stars["song"] or self.ratings.get(song_id, 0) >= 3


class Favourites:
    """Stars and ratings. Read whole per drive and kept until they change."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.version = 0
        self._cache: dict[str, tuple[int, Marks]] = {}

    def marks(self, drive_id: str) -> Marks:
        cached = self._cache.get(drive_id)
        if cached and cached[0] == self.version:
            return cached[1]
        version = self.version
        stars: dict[str, dict[str, int]] = {k: {} for k in KINDS}
        for r in self.conn.execute("SELECT kind, target_id, starred_at FROM stars WHERE drive_id = ?", (drive_id,)):
            stars[r["kind"]][r["target_id"]] = r["starred_at"]
        ratings = {r["target_id"]: r["rating"] for r in self.conn.execute(
            "SELECT target_id, rating FROM ratings WHERE drive_id = ?", (drive_id,))}
        marks = Marks(stars, ratings)
        self._cache[drive_id] = (version, marks)
        return marks

    def star(self, drive_id: str, kind: str, ids: list[str], now: int | None = None) -> None:
        """Stars them; ones already starred keep their time."""
        if kind not in KINDS:
            raise StorageError(f"can't star a {kind}")
        now = int(time.time()) if now is None else now
        with self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO stars (drive_id, kind, target_id, starred_at) VALUES (?, ?, ?, ?)",
                [(drive_id, kind, i, now) for i in dict.fromkeys(ids)])
        self.version += 1

    def unstar(self, drive_id: str, kind: str, ids: list[str]) -> None:
        if kind not in KINDS:
            raise StorageError(f"can't star a {kind}")
        with self.conn:
            self.conn.executemany("DELETE FROM stars WHERE drive_id = ? AND kind = ? AND target_id = ?",
                                  [(drive_id, kind, i) for i in ids])
        self.version += 1

    def rate(self, drive_id: str, target_id: str, rating: int, now: int | None = None) -> None:
        """1 to 5; 0 takes the rating away."""
        if not 0 <= rating <= 5:
            raise StorageError("a rating is 1 to 5, or 0 for none")
        with self.conn:
            if rating == 0:
                self.conn.execute("DELETE FROM ratings WHERE drive_id = ? AND target_id = ?", (drive_id, target_id))
            else:
                self.conn.execute(
                    "INSERT INTO ratings (drive_id, target_id, rating, rated_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (drive_id, target_id) DO UPDATE SET rating = excluded.rating, rated_at = excluded.rated_at",
                    (drive_id, target_id, rating, int(time.time()) if now is None else now))
        self.version += 1


@dataclass
class Playlist:
    id: str
    name: str
    comment: str | None
    kind: str
    created_at: int
    updated_at: int
    items: list[tuple[str, int]]   # (node id, added_at), in order; none for a smart one
    rules: dict | None = None      # a smart playlist's rules (smart.py)

    @property
    def smart(self) -> bool:
        return self.kind == "smart"


def _check_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise StorageError("a playlist needs a name")
    if len(name) > NAME_MAX:
        raise StorageError("that name is too long")
    return name


class Playlists:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def _seal(self, drive: Drive, what: str, playlist_id: str, text: str | None) -> bytes | None:
        return None if text is None else drive.keys.seal_music(f"playlist-{what}|{playlist_id}", text.encode())

    def _open(self, drive: Drive, what: str, playlist_id: str, blob: bytes | None) -> str | None:
        return None if blob is None else drive.keys.open_music(f"playlist-{what}|{playlist_id}", blob).decode()

    def _row(self, drive: Drive, playlist_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM playlists WHERE id = ? AND drive_id = ?",
                                (playlist_id, drive.id)).fetchone()
        if row is None:
            raise NotFound("no such playlist")
        return row

    def _playlist(self, drive: Drive, row: sqlite3.Row, items: list[tuple[str, int]]) -> Playlist:
        rules = self._open(drive, "rules", row["id"], row["rules_enc"])
        return Playlist(row["id"], self._open(drive, "name", row["id"], row["name_enc"]),
                        self._open(drive, "comment", row["id"], row["comment_enc"]),
                        row["kind"], row["created_at"], row["updated_at"], items,
                        json.loads(rules) if rules else None)

    def all(self, drive: Drive) -> list[Playlist]:
        """Every playlist of the drive, newest edit first."""
        items: dict[str, list[tuple[str, int]]] = {}
        for r in self.conn.execute(
                "SELECT i.playlist_id, i.node_id, i.added_at FROM playlist_items i "
                "JOIN playlists p ON p.id = i.playlist_id WHERE p.drive_id = ? ORDER BY i.playlist_id, i.position",
                (drive.id,)):
            items.setdefault(r["playlist_id"], []).append((r["node_id"], r["added_at"]))
        rows = self.conn.execute("SELECT * FROM playlists WHERE drive_id = ? ORDER BY updated_at DESC, id",
                                 (drive.id,)).fetchall()
        return [self._playlist(drive, r, items.get(r["id"], [])) for r in rows]

    def get(self, drive: Drive, playlist_id: str) -> Playlist:
        row = self._row(drive, playlist_id)
        items = [(r["node_id"], r["added_at"]) for r in self.conn.execute(
            "SELECT node_id, added_at FROM playlist_items WHERE playlist_id = ? ORDER BY position", (playlist_id,))]
        return self._playlist(drive, row, items)

    def _seal_rules(self, drive: Drive, playlist_id: str, rules: dict) -> bytes:
        return self._seal(drive, "rules", playlist_id, json.dumps(smart.check(rules), separators=(",", ":")))

    def create(self, drive: Drive, name: str, comment: str | None = None, songs: list[str] = (),
               now: int | None = None, rules: dict | None = None) -> Playlist:
        """A playlist of these songs, or, given `rules`, a smart one."""
        now = int(time.time()) if now is None else now
        name = _check_name(name)
        if len(songs) > MAX_ITEMS:
            raise StorageError(f"a playlist holds at most {MAX_ITEMS} songs")
        if rules is not None and songs:
            raise StorageError("a smart playlist's songs come from its rules")
        playlist_id = uuid.uuid4().hex
        with self.conn:
            self.conn.execute(
                "INSERT INTO playlists (id, drive_id, kind, name_enc, comment_enc, rules_enc, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (playlist_id, drive.id, "manual" if rules is None else "smart",
                 self._seal(drive, "name", playlist_id, name),
                 self._seal(drive, "comment", playlist_id, comment or None),
                 None if rules is None else self._seal_rules(drive, playlist_id, rules), now, now))
            self._write_items(playlist_id, [(s, now) for s in songs])
        return self.get(drive, playlist_id)

    def _write_items(self, playlist_id: str, items: list[tuple[str, int]]) -> None:
        self.conn.execute("DELETE FROM playlist_items WHERE playlist_id = ?", (playlist_id,))
        self.conn.executemany(
            "INSERT INTO playlist_items (playlist_id, position, node_id, added_at) VALUES (?, ?, ?, ?)",
            [(playlist_id, i, node_id, added) for i, (node_id, added) in enumerate(items)])

    def _touch(self, playlist_id: str, now: int) -> None:
        # Never backwards, and always forwards: two edits in one second still move it.
        self.conn.execute("UPDATE playlists SET updated_at = MAX(?, updated_at + 1) WHERE id = ?", (now, playlist_id))

    def update(self, drive: Drive, playlist_id: str, *, name: str | None = None, comment: str | None = None,
               clear_comment: bool = False, rules: dict | None = None, now: int | None = None) -> Playlist:
        row = self._row(drive, playlist_id)
        now = int(time.time()) if now is None else now
        if rules is not None and row["kind"] != "smart":
            raise StorageError("only a smart playlist has rules")
        with self.conn:
            if rules is not None:
                self.conn.execute("UPDATE playlists SET rules_enc = ? WHERE id = ?",
                                  (self._seal_rules(drive, playlist_id, rules), playlist_id))
            if name is not None:
                self.conn.execute("UPDATE playlists SET name_enc = ? WHERE id = ?",
                                  (self._seal(drive, "name", playlist_id, _check_name(name)), playlist_id))
            if comment is not None or clear_comment:
                self.conn.execute("UPDATE playlists SET comment_enc = ? WHERE id = ?",
                                  (self._seal(drive, "comment", playlist_id, comment or None), playlist_id))
            self._touch(playlist_id, now)
        return self.get(drive, playlist_id)

    def set_songs(self, drive: Drive, playlist_id: str, songs: list[str], now: int | None = None) -> Playlist:
        """Replaces the songs, in this order: for moving and removing. A song
        kept keeps when it was added (the first time, for its first place)."""
        playlist = self._manual(drive, playlist_id)
        if len(songs) > MAX_ITEMS:
            raise StorageError(f"a playlist holds at most {MAX_ITEMS} songs")
        now = int(time.time()) if now is None else now
        added: dict[str, list[int]] = {}
        for node_id, at in playlist.items:
            added.setdefault(node_id, []).append(at)
        items = []
        for node_id in songs:
            times = added.get(node_id)
            items.append((node_id, times.pop(0) if times else now))
        with self.conn:
            self._write_items(playlist_id, items)
            self._touch(playlist_id, now)
        return self.get(drive, playlist_id)

    def add(self, drive: Drive, playlist_id: str, songs: list[str], position: int | None = None,
            now: int | None = None) -> Playlist:
        """Adds the songs at `position` (the end when None)."""
        playlist = self._manual(drive, playlist_id)
        if len(playlist.items) + len(songs) > MAX_ITEMS:
            raise StorageError(f"a playlist holds at most {MAX_ITEMS} songs")
        now = int(time.time()) if now is None else now
        at = len(playlist.items) if position is None else max(0, min(position, len(playlist.items)))
        items = playlist.items[:at] + [(s, now) for s in songs] + playlist.items[at:]
        with self.conn:
            self._write_items(playlist_id, items)
            self._touch(playlist_id, now)
        return self.get(drive, playlist_id)

    def _manual(self, drive: Drive, playlist_id: str) -> Playlist:
        playlist = self.get(drive, playlist_id)
        if playlist.smart:
            raise StorageError("a smart playlist's songs come from its rules: change its rules instead")
        return playlist

    def delete(self, drive: Drive, playlist_id: str) -> None:
        self._row(drive, playlist_id)
        with self.conn:
            self.conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))


# --- M3U ------------------------------------------------------------------------

def _parts(path: str) -> list[str]:
    """A path's folder and file names, with `.` and `..` worked out."""
    out: list[str] = []
    for part in path.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if out:
                out.pop()
            continue
        out.append(part)
    return out


def export_m3u(songs: list[tuple[list[str], float | None, str | None, str]]) -> str:
    """An extended M3U (UTF-8) of songs given as (drive path as names,
    length, artist, title); each path relative to the folder all of them
    share."""
    paths = [p for p, _, _, _ in songs]
    common = 0
    if paths:
        shortest = min(len(p) for p in paths) - 1   # folders only, never a file name
        while common < shortest and all(p[common] == paths[0][common] for p in paths):
            common += 1
    lines = ["#EXTM3U"]
    for path, duration, artist, title in songs:
        shown = f"{artist} - {title}" if artist else title
        lines.append(f"#EXTINF:{round(duration) if duration else -1},{' '.join(shown.split())}")
        lines.append("/".join(path[common:]))
    return "\n".join(lines) + "\n"


def parse_m3u(text: str) -> list[str]:
    """The entries of an M3U or M3U8 playlist, in order: paths, with file://
    URLs turned into paths. Other URLs are left out."""
    entries = []
    for line in text.lstrip("﻿").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "://" in line:
            url = urlparse(line)
            if url.scheme != "file":
                continue
            line = unquote(url.path)
        entries.append(line)
    return entries


@dataclass
class Resolved:
    songs: list[str]        # the songs matched, in the playlist's order
    missing: list[str]      # entries nothing matched
    ambiguous: list[str]    # entries several songs matched equally well


def resolve_m3u(entries: list[str], library: dict[str, list[str]]) -> Resolved:
    """Matches entries to songs, given as song id -> drive path (names).
    The song whose path matches the most of the entry's, from the file name
    up, wins; then a song of the same name with another extension."""
    fold = lambda s: s.casefold()
    by_name: dict[str, list[tuple[str, list[str]]]] = {}
    by_stem: dict[str, list[str]] = {}
    for song_id, path in library.items():
        folded = [fold(p) for p in path]
        by_name.setdefault(folded[-1], []).append((song_id, folded))
        by_stem.setdefault(os.path.splitext(folded[-1])[0], []).append(song_id)
    out = Resolved([], [], [])
    for entry in entries:
        parts = [fold(p) for p in _parts(entry)]
        if not parts:
            continue
        candidates = by_name.get(parts[-1], [])
        if candidates:
            def depth(path: list[str]) -> int:
                n = 0
                while n < min(len(path), len(parts)) and path[-1 - n] == parts[-1 - n]:
                    n += 1
                return n
            scored = [(depth(path), song_id) for song_id, path in candidates]
            best = max(n for n, _ in scored)
            winners = [song_id for n, song_id in scored if n == best]
        else:
            winners = by_stem.get(os.path.splitext(parts[-1])[0], [])
        if len(winners) == 1:
            out.songs.append(winners[0])
        elif winners:
            out.ambiguous.append(entry)
        else:
            out.missing.append(entry)
    return out
