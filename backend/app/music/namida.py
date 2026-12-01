"""Importing a Namida backup: its listening history, queues, favourites,
playlists, daily listening time and library settings.

A backup (`Namida Backup - <date> - auto.zip`) is a zip of zips, one per
folder of Namida's:

    TEMPDIR_History.zip     <day>.json: [{dateAdded: ms, track: path, source?}], newest first
    TEMPDIR_Queues.zip      <ms>.json: JSON {source, homePageItem, date, isFav, tracks: [path]},
                            or the binary form below
    TEMPDIR_Playlists.zip   <name>.json: {name, creationDate, modifiedDate, tracks: [{dateAdded, track}]}
    LOCAL_FILES.zip         favs.json (as a playlist), latest_queue.json (binary), tracks.db
                            (SQLite, path -> tags: hints for matching), listen_time_daily.db
                            (SQLite, day -> {"tr": seconds}), namida_settings.json,
                            namida_settings_extra.json (lastPlayedIndex)

The binary queue: a version byte (1), a flags byte, a u32 LE length and
that much JSON (the queue's details; none in latest_queue.json), a u32 LE
count, then per song a type byte, with flag 1 a u32 LE (the song's place
in the unshuffled order), a u32 LE length and the path in UTF-8.

Matching a Namida path (/storage/26A0-1213/Music/A/01.mp3) to a song:
1. Without the storage root (/storage/<volume>/, /storage/emulated/0/,
   /sdcard/), the rest is the end of exactly one song's drive path. An
   extra prefix (folders the drive has above Namida's) can be given.
2. Else exactly one song has that file name.
3. Else exactly one song has the same size and length (from tracks.db),
   or the same title and artist.

Importing twice adds nothing twice: plays, queues and playlists get ids
made from the drive and what they are (a play from its time and path), and
the daily listening time is replaced, not added to. A play that matched no
song is kept, with its path sealed (`orphan_enc`), and matched again when
the library changes (`rematch`). Queues, favourites and playlists keep
only the songs that matched; a queue or playlist with none is left out. A
playlist imported before is left as it is.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import struct
import tempfile
import time
import zipfile
from collections import Counter
from dataclasses import dataclass, field

from ..storage import Drive, StorageError
from .library import Index, _norm
from .queues import KEEP, LABEL_MAX, MAX_ITEMS

#: The most a backup, or one file in it, may unpack to.
MAX_MEMBER = 256 * 1024 * 1024
MAX_TOTAL = 1024 * 1024 * 1024
#: Paths listed in a report as not found or ambiguous, most played first.
REPORT_PATHS = 300

STORAGE_ROOT = re.compile(r"^/*(?:storage/(?:emulated/\d+|self/primary|[^/]+)|sdcard|mnt/[^/]+)/", re.I)

#: Namida's queue sources, as tgdrive's kinds (history.SOURCES), and the name shown.
SOURCES = {
    "album": ("album", "album"), "artist": ("artist", "artist"), "genre": ("genre", "genre"),
    "playlist": ("playlist", "playlist"), "favourites": ("favourites", "favourites"),
    "search": ("search", "search"), "allTracks": ("songs", "all songs"), "mostPlayed": ("stats", "most played"),
    "history": ("history", "history"), "folder": ("folder", "folder"), "queuePage": ("queue", "queue"),
    "playerQueue": ("queue", "queue"), "selectedTracks": ("other", "selected songs"),
    "homePageItem": ("mix", "mix"),
}
HOME_ITEMS = {
    "mixes": "Mixes", "recentListens": "Recent listens", "topRecentListens": "Top Recents",
    "lostMemories": "Lost memories", "recentlyAdded": "Recently added", "recentAlbums": "Recent albums",
    "recentArtists": "Recent artists", "topRecentAlbums": "Top recent albums",
    "topRecentArtists": "Top recent artists",
}


class BadBackup(StorageError):
    pass


@dataclass
class NQueue:
    date: int                  # ms
    kind: str | None
    label: str | None
    starred: bool
    paths: list[str]
    places: list[int] | None = None     # each song's place in the unshuffled order
    position: int = 0


@dataclass
class NPlaylist:
    name: str
    created: int               # ms
    modified: int
    items: list[tuple[int, str]]


@dataclass
class Backup:
    history: list[tuple[int, str]] = field(default_factory=list)      # (ms, path), oldest first
    queues: list[NQueue] = field(default_factory=list)
    latest: NQueue | None = None
    favourites: list[tuple[int, str]] = field(default_factory=list)
    playlists: list[NPlaylist] = field(default_factory=list)
    tracks: dict[str, dict] = field(default_factory=dict)             # path -> tags
    days: dict[str, float] = field(default_factory=dict)              # "YYYY-MM-DD" -> seconds
    total_seconds: float | None = None
    settings: dict = field(default_factory=dict)                      # as tgdrive's library settings


# --- reading -------------------------------------------------------------------------------

class _Budget:
    def __init__(self):
        self.left = MAX_TOTAL

    def read(self, z: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
        if info.file_size > MAX_MEMBER or info.file_size > self.left:
            raise BadBackup(f"{info.filename} is too large to import")
        self.left -= info.file_size
        return z.read(info)


def _inner(outer: zipfile.ZipFile, name: str, budget: _Budget) -> zipfile.ZipFile | None:
    try:
        info = outer.getinfo(name)
    except KeyError:
        return None
    try:
        return zipfile.ZipFile(io.BytesIO(budget.read(outer, info)))
    except zipfile.BadZipFile:
        raise BadBackup(f"{name} in the backup isn't a zip") from None


def _json(data: bytes, what: str):
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise BadBackup(f"{what} isn't valid JSON") from None


def _sqlite_rows(data: bytes, table: str) -> list[tuple[str, str]]:
    """(key, value) rows of one of Namida's key-value SQLite files."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "db")
        with open(path, "wb") as f:
            f.write(data)
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return conn.execute(f"SELECT key, value FROM {table}").fetchall()
        except sqlite3.DatabaseError:
            return []
        finally:
            conn.close()


def _source(source, home_item) -> tuple[str | None, str | None]:
    """A queue's kind and label, from Namida's source ("album", or
    {"s": "playlist", "t": "Name"}) and home page item ("mixes")."""
    name = None
    if isinstance(source, dict):
        source, name = source.get("s"), source.get("t")
    if not isinstance(source, str):
        return None, None
    kind, shown = SOURCES.get(source, ("other", None))
    if source == "homePageItem" and isinstance(home_item, str):
        name = HOME_ITEMS.get(home_item, home_item)
    if isinstance(name, str) and name and not name.isdigit():
        return kind, f"{shown or kind} {name}"
    return kind, shown


def parse_binary_queue(data: bytes) -> tuple[dict, list[str], list[int] | None]:
    """The details, paths and (with flag 1) unshuffled places of a binary queue."""
    try:
        if data[0] != 1:
            raise BadBackup("a queue in an unknown format")
        flags, at = data[1], 2
        (meta_len,) = struct.unpack_from("<I", data, at)
        at += 4
        meta = json.loads(data[at:at + meta_len]) if meta_len else {}
        at += meta_len
        (count,) = struct.unpack_from("<I", data, at)
        at += 4
        paths, places = [], [] if flags & 1 else None
        for _ in range(count):
            at += 1   # the item's type: always 0 (a track) so far
            if places is not None:
                places.append(struct.unpack_from("<I", data, at)[0])
                at += 4
            (length,) = struct.unpack_from("<I", data, at)
            at += 4
            if at + length > len(data):
                raise IndexError
            paths.append(data[at:at + length].decode("utf-8"))
            at += length
        return (meta if isinstance(meta, dict) else {}), paths, places
    except (IndexError, struct.error, UnicodeDecodeError, ValueError):
        raise BadBackup("a queue is cut short or garbled") from None


def _queue(data: bytes, name: str) -> NQueue | None:
    if data[:1] == b"\x01":
        meta, paths, places = parse_binary_queue(data)
    else:
        meta = _json(data, name)
        if not isinstance(meta, dict):
            return None
        paths, places = [p for p in meta.get("tracks") or [] if isinstance(p, str)], None
    date = meta.get("date")
    if not isinstance(date, int):
        stem = os.path.splitext(os.path.basename(name))[0]
        date = int(stem) if stem.isdigit() else 0
    kind, label = _source(meta.get("source"), meta.get("homePageItem"))
    return NQueue(date, kind, label, bool(meta.get("isFav")), paths, places)


def _entries(items) -> list[tuple[int, str]]:
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get("track"), str) and isinstance(item.get("dateAdded"), int):
            out.append((item["dateAdded"], item["track"]))
    return out


def _settings(namida: dict) -> dict:
    """Namida's settings as tgdrive's library settings."""
    out = {}
    pairs = (("trackArtistsSeparators", "artist_separators"), ("trackGenresSeparators", "genre_separators"),
             ("trackArtistsSeparatorsBlacklist", "artist_keep"))
    for theirs, ours in pairs:
        value = namida.get(theirs)
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            longest, most = (20, 30) if ours.endswith("separators") else (200, 1000)
            out[ours] = list(dict.fromkeys(v for v in value if v and len(v) <= longest))[:most]
    for theirs, ours, lo, hi in (("isTrackPlayedSecondsCount", "listen_seconds", 1, 3600),
                                 ("isTrackPlayedPercentageCount", "listen_percent", 1, 100),
                                 ("indexMinDurationInSec", "min_duration", 0, 3600),
                                 ("indexMinFileSizeInB", "min_size", 0, 100 * 1024 * 1024)):
        value = namida.get(theirs)
        if isinstance(value, int) and not isinstance(value, bool):
            out[ours] = max(lo, min(hi, value))
    return out


def read(data: bytes) -> Backup:
    """Everything tgdrive imports from a backup's bytes."""
    budget = _Budget()
    try:
        outer = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise BadBackup("that isn't a Namida backup: it isn't a zip file") from None
    names = set(outer.namelist())
    if not names & {"TEMPDIR_History.zip", "LOCAL_FILES.zip", "TEMPDIR_Queues.zip"}:
        raise BadBackup("that isn't a Namida backup: it has no history, queues or library files")
    b = Backup()

    history = _inner(outer, "TEMPDIR_History.zip", budget)
    if history:
        for info in history.infolist():
            if info.filename.endswith(".json"):
                b.history += _entries(_json(budget.read(history, info), info.filename))
    b.history.sort()

    queues = _inner(outer, "TEMPDIR_Queues.zip", budget)
    if queues:
        for info in queues.infolist():
            if info.filename.endswith(".json"):
                q = _queue(budget.read(queues, info), info.filename)
                if q and q.paths:
                    b.queues.append(q)
    b.queues.sort(key=lambda q: q.date)

    playlists = _inner(outer, "TEMPDIR_Playlists.zip", budget)
    if playlists:
        for info in playlists.infolist():
            if not info.filename.endswith(".json"):
                continue
            p = _json(budget.read(playlists, info), info.filename)
            if not isinstance(p, dict):
                continue
            name = p.get("name") if isinstance(p.get("name"), str) else os.path.splitext(info.filename)[0]
            name = " ".join(name.split())[:200]
            if not name:
                continue
            created = p.get("creationDate") if isinstance(p.get("creationDate"), int) else 0
            modified = p.get("modifiedDate") if isinstance(p.get("modifiedDate"), int) else created
            b.playlists.append(NPlaylist(name, created, modified, _entries(p.get("tracks"))))

    local = _inner(outer, "LOCAL_FILES.zip", budget)
    if local:
        files = {i.filename: i for i in local.infolist()}
        get = lambda n: budget.read(local, files[n]) if n in files else None
        if (favs := get("favs.json")) is not None:
            f = _json(favs, "favs.json")
            b.favourites = _entries(f.get("tracks")) if isinstance(f, dict) else []
        extra = get("namida_settings_extra.json")
        last_index = 0
        if extra is not None:
            e = _json(extra, "namida_settings_extra.json")
            if isinstance(e, dict) and isinstance(e.get("lastPlayedIndex"), int):
                last_index = e["lastPlayedIndex"]
        if (latest := get("latest_queue.json")) is not None and latest:
            meta, paths, places = parse_binary_queue(latest) if latest[:1] == b"\x01" else ({}, [], None)
            if paths:
                b.latest = NQueue(0, "queue", "queue", False, paths, places,
                                  max(0, min(last_index, len(paths) - 1)))
        if (tracks := get("tracks.db")) is not None:
            for path, value in _sqlite_rows(tracks, "tracks"):
                try:
                    t = json.loads(value)
                except (TypeError, ValueError):
                    continue
                if isinstance(t, dict):
                    b.tracks[path] = {
                        "size": t.get("size"), "duration_ms": t.get("durationMS"),
                        "title": t.get("title"), "artist": t.get("originalArtist") or t.get("artist"),
                    }
        if (daily := get("listen_time_daily.db")) is not None:
            for key, value in _sqlite_rows(daily, "listen_time_daily"):
                try:
                    seconds = json.loads(value).get("tr")
                    day = int(key)
                except (TypeError, ValueError, AttributeError):
                    continue
                if isinstance(seconds, (int, float)) and seconds > 0 and 0 < day < 100_000:
                    b.days[time.strftime("%Y-%m-%d", time.gmtime(day * 86400))] = float(seconds)
        if (total := get("total_listen.txt")) is not None:
            try:
                b.total_seconds = float(json.loads(total).get("tr"))
            except (TypeError, ValueError, AttributeError):
                pass
        if (settings := get("namida_settings.json")) is not None:
            s = _json(settings, "namida_settings.json")
            b.settings = _settings(s) if isinstance(s, dict) else {}
    return b


# --- matching --------------------------------------------------------------------------------

def _parts(path: str) -> list[str]:
    return [p for p in path.replace("\\", "/").split("/") if p and p != "."]


def strip_root(path: str) -> str:
    return STORAGE_ROOT.sub("", path, count=1)


@dataclass
class Found:
    song: str | None
    how: str | None             # "path", "name" or "details"
    ambiguous: bool = False


class Matcher:
    """Matches Namida paths to the library's songs, given each song's drive
    path (names). Remembers each path's answer."""

    def __init__(self, index: Index, paths: dict[str, list[str]], prefix: str = ""):
        self.index = index
        self.prefix = [p.casefold() for p in _parts(prefix)]
        self.by_name: dict[str, list[tuple[str, list[str]]]] = {}
        for song_id, path in paths.items():
            folded = [p.casefold() for p in path]
            self.by_name.setdefault(folded[-1], []).append((song_id, folded))
        self._by_size: dict[int, list[str]] | None = None
        self._by_tags: dict[tuple[str, str], list[str]] | None = None
        self._memo: dict[str, Found] = {}

    def _details(self, hint: dict | None, among: list[str] | None) -> str | None:
        if not hint:
            return None
        songs = self.index.songs
        if self._by_size is None:
            self._by_size, self._by_tags = {}, {}
            for s in songs.values():
                self._by_size.setdefault(s.size, []).append(s.id)
                if s.artist:
                    self._by_tags.setdefault((_norm(s.title), _norm(s.artist)), []).append(s.id)
        size, ms = hint.get("size"), hint.get("duration_ms")
        if isinstance(size, int):
            same = [s for s in self._by_size.get(size, [])
                    if not isinstance(ms, (int, float)) or songs[s].duration is None
                    or abs(songs[s].duration * 1000 - ms) <= 1500]
            if among is not None:
                same = [s for s in same if s in among]
            if len(same) == 1:
                return same[0]
        title, artist = hint.get("title"), hint.get("artist")
        if isinstance(title, str) and isinstance(artist, str) and title and artist:
            same = self._by_tags.get((_norm(title), _norm(artist)), [])
            if among is not None:
                same = [s for s in same if s in among]
            if len(same) == 1:
                return same[0]
        return None

    def match(self, path: str, hint: dict | None = None) -> Found:
        if path in self._memo:
            return self._memo[path]
        parts = self.prefix + [p.casefold() for p in _parts(strip_root(path))]
        found = Found(None, None)
        if parts:
            named = self.by_name.get(parts[-1], [])
            tail = [s for s, p in named if len(p) >= len(parts) and p[-len(parts):] == parts]
            if len(tail) == 1:
                found = Found(tail[0], "path")
            elif len(tail) > 1:
                pick = self._details(hint, tail)
                found = Found(pick, "details") if pick else Found(None, None, True)
            elif len(named) == 1:
                found = Found(named[0][0], "name")
            else:
                pick = self._details(hint, None)
                found = Found(pick, "details") if pick else Found(None, None, len(named) > 1)
        self._memo[path] = found
        return found


# --- importing -------------------------------------------------------------------------------

def _id(prefix: str, drive_id: str, *parts) -> str:
    text = "\0".join([drive_id, *map(str, parts)])
    return prefix + hashlib.sha256(text.encode()).hexdigest()[:30]


def play_id(drive_id: str, ms: int, path: str) -> str:
    return _id("n-", drive_id, ms, path)


def _top(counter: Counter) -> list[dict]:
    return [{"path": p, "plays": n} for p, n in counter.most_common(REPORT_PATHS)]


def plan(conn: sqlite3.Connection, drive: Drive, backup: Backup, matcher: Matcher, settings: dict) -> dict:
    """What importing would do, without doing it."""
    hint = backup.tracks.get
    plays_by_path = Counter(p for _, p in backup.history)
    matched = {p: matcher.match(p, hint(p)) for p in plays_by_path}
    how = Counter(f.how for f in matched.values() if f.song)
    missing = Counter({p: n for p, n in plays_by_path.items() if not matched[p].song and not matched[p].ambiguous})
    ambiguous = Counter({p: n for p, n in plays_by_path.items() if matched[p].ambiguous})
    known = {r[0] for r in conn.execute("SELECT id FROM plays WHERE drive_id = ? AND id LIKE 'n-%'", (drive.id,))}
    new_plays = sum(1 for ms, p in backup.history if play_id(drive.id, ms, p) not in known)

    def songs(paths) -> list[str]:
        return [f.song for f in (matcher.match(p, hint(p)) for p in paths) if f.song]

    found = lambda p: matcher.match(p, hint(p)).song
    queues = _queues(conn, drive, backup, found)
    known_queues = {r[0] for r in conn.execute("SELECT id FROM queues WHERE drive_id = ? AND id LIKE 'nq-%'",
                                               (drive.id,))}
    fav_songs = songs(p for _, p in backup.favourites)
    starred = {r[0] for r in conn.execute("SELECT target_id FROM stars WHERE drive_id = ? AND kind = 'song'",
                                          (drive.id,))}
    known_lists = {r[0] for r in conn.execute("SELECT id FROM playlists WHERE drive_id = ?", (drive.id,))}
    changes = {k: v for k, v in backup.settings.items() if settings.get(k) != v}
    return {
        "plays": {
            "total": len(backup.history), "matched": sum(plays_by_path[p] for p, f in matched.items() if f.song),
            "missing": sum(missing.values()), "ambiguous": sum(ambiguous.values()), "new": new_plays,
            "first": backup.history[0][0] // 1000 if backup.history else None,
            "last": backup.history[-1][0] // 1000 if backup.history else None,
        },
        "songs": {"total": len(plays_by_path), "matched": sum(1 for f in matched.values() if f.song),
                  "missing": len(missing), "ambiguous": len(ambiguous),
                  "by": {"path": how["path"], "name": how["name"], "details": how["details"]}},
        "missing": _top(missing),
        "ambiguous": _top(ambiguous),
        "queues": {"total": len(backup.queues) + (1 if backup.latest else 0), "kept": len(queues),
                   "new": sum(1 for q in queues if q.id not in known_queues),
                   "latest": any(q.latest for q in queues)},
        "favourites": {"total": len(backup.favourites), "matched": len(set(fav_songs)),
                       "new": len(set(fav_songs) - starred)},
        "playlists": [{"name": p.name, "songs": len(p.items), "matched": len(songs(x for _, x in p.items)),
                       "exists": _id("np-", drive.id, p.name) in known_lists} for p in backup.playlists],
        "listen_time": {"days": len(backup.days), "seconds": round(sum(backup.days.values())),
                        "total": backup.total_seconds},
        "settings": backup.settings,
        "settings_changes": changes,
    }


def commit(conn: sqlite3.Connection, drive: Drive, backup: Backup, matcher: Matcher,
           now_ms: int | None = None) -> dict:
    """Imports it all, in one transaction. Returns how much was new."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    hint = backup.tracks.get
    found = lambda p: matcher.match(p, hint(p)).song
    songs = matcher.index.songs
    added = Counter()
    with conn:
        # Plays: a listen each (Namida keeps only those), heard for an unknown time.
        for ms, path in backup.history:
            pid = play_id(drive.id, ms, path)
            song = found(path)
            h = hint(path) or {}
            duration = songs[song].duration if song and songs[song].duration else None
            duration_ms = int(duration * 1000) if duration else (
                h.get("duration_ms") if isinstance(h.get("duration_ms"), int) else None)
            orphan = None
            if song is None:
                orphan = drive.keys.seal_music(f"orphan|{pid}", json.dumps(
                    {"path": path, "prefix": "/".join(matcher.prefix), **h}, separators=(",", ":")).encode())
            added["plays"] += conn.execute(
                "INSERT OR IGNORE INTO plays (id, drive_id, node_id, started_at, listened_ms, duration_ms, counted, "
                "source, client, orphan_enc) VALUES (?, ?, ?, ?, NULL, ?, 1, 'import', 'namida', ?)",
                (pid, drive.id, song, ms // 1000, duration_ms, orphan)).rowcount
        # Daily listening time: replaced, so importing again adds nothing.
        for day, seconds in backup.days.items():
            conn.execute(
                "INSERT INTO listen_days (drive_id, day, seconds, imported) VALUES (?, ?, 0, ?) "
                "ON CONFLICT (drive_id, day) DO UPDATE SET imported = excluded.imported",
                (drive.id, day, seconds))
        # Queues, used when they were made, so the newest stays the current one
        # only if nothing has played here since.
        for q in _queues(conn, drive, backup, found):
            label = q.label[:LABEL_MAX] if q.label else None
            added["queues"] += conn.execute(
                "INSERT OR IGNORE INTO queues (id, drive_id, items, original, position, position_ms, source, "
                "label_enc, starred, created_at, updated_at, used_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
                (q.id, drive.id, json.dumps(q.items), q.original and json.dumps(q.original), q.position, q.kind,
                 label and drive.keys.seal_music(f"queue-label|{q.id}", label.encode()), int(q.starred),
                 q.at // 1000, q.at, q.at)).rowcount
        # Favourites keep when they were starred; ones starred already keep theirs.
        for ms, path in backup.favourites:
            song = found(path)
            if song:
                added["favourites"] += conn.execute(
                    "INSERT OR IGNORE INTO stars (drive_id, kind, target_id, starred_at) VALUES (?, 'song', ?, ?)",
                    (drive.id, song, ms // 1000)).rowcount
        # Playlists: new ones with songs in the library; one imported before
        # stays as it was left.
        for p in backup.playlists:
            playlist_id = _id("np-", drive.id, p.name)
            if conn.execute("SELECT 1 FROM playlists WHERE id = ?", (playlist_id,)).fetchone():
                continue
            items = [(s, ms // 1000) for ms, s in ((ms, found(path)) for ms, path in p.items) if s][:5000]
            if not items:
                continue
            created = (p.created or now_ms) // 1000
            conn.execute(
                "INSERT INTO playlists (id, drive_id, kind, name_enc, comment_enc, created_at, updated_at) "
                "VALUES (?, ?, 'manual', ?, ?, ?, ?)",
                (playlist_id, drive.id, drive.keys.seal_music(f"playlist-name|{playlist_id}", p.name.encode()),
                 drive.keys.seal_music(f"playlist-comment|{playlist_id}", b"Imported from Namida"),
                 created, max(created, (p.modified or now_ms) // 1000)))
            conn.executemany(
                "INSERT INTO playlist_items (playlist_id, position, node_id, added_at) VALUES (?, ?, ?, ?)",
                [(playlist_id, i, s, at) for i, (s, at) in enumerate(items)])
            added["playlists"] += 1
        # The newest 200 unstarred queues stay, as with any others.
        conn.execute(
            "DELETE FROM queues WHERE drive_id = ? AND starred = 0 AND id NOT IN ("
            "SELECT id FROM queues WHERE drive_id = ? AND starred = 0 ORDER BY used_at DESC, id LIMIT ?)",
            (drive.id, drive.id, KEEP))
    return {"plays": added["plays"], "queues": added["queues"], "favourites": added["favourites"],
            "playlists": added["playlists"], "days": len(backup.days)}


@dataclass
class _Queue:
    id: str
    at: int                    # ms: when it was made, and used
    kind: str | None
    label: str | None
    starred: bool
    items: list[str]
    original: list[str] | None
    position: int
    latest: bool               # Namida's current queue


def _latest(q: NQueue, found) -> tuple[list[str], list[str] | None, int]:
    """Namida's current queue as tgdrive's: the songs as they play, the
    unshuffled order when it was shuffled, and where it is."""
    songs = [found(p) for p in q.paths]
    items = [s for s in songs if s]
    position = sum(1 for s in songs[:q.position] if s)
    original = None
    if q.places and len(q.places) == len(songs) and sorted(q.places) == list(range(len(songs))) \
            and q.places != list(range(len(songs))):
        order = sorted(range(len(songs)), key=lambda i: q.places[i])
        original = [songs[i] for i in order if songs[i]]
    return items[:MAX_ITEMS], original and original[:MAX_ITEMS], min(position, max(0, len(items) - 1))


def _queues(conn: sqlite3.Connection, drive: Drive, backup: Backup, found) -> list[_Queue]:
    """The backup's queues with songs in the library, as they would be
    imported: Namida's current queue is its newest saved one with where it
    is and its unshuffled order when they hold the same songs, else a queue
    of its own just after it. Only queues the pruning would keep (starred
    ones, and the newest KEEP unstarred, these and the drive's own
    together), so importing again finds nothing new."""
    out: list[_Queue] = []
    for q in backup.queues:
        items = [s for s in map(found, q.paths) if s][:MAX_ITEMS]
        if items:
            out.append(_Queue(_id("nq-", drive.id, q.date), q.date, q.kind, q.label, q.starred, items, None, 0, False))
    if backup.latest:
        items, original, position = _latest(backup.latest, found)
        newest = backup.queues[-1] if backup.queues else None
        if items and out and newest and out[-1].id == _id("nq-", drive.id, newest.date) \
                and sorted(items) == sorted(out[-1].items):
            out[-1].items, out[-1].original, out[-1].position, out[-1].latest = items, original, position, True
        elif items:
            at = newest.date + 1 if newest else (backup.history[-1][0] if backup.history else int(time.time() * 1000))
            out.append(_Queue(_id("nq-", drive.id, "latest", at), at, backup.latest.kind, backup.latest.label,
                              False, items, original, position, True))
    ours = {q.id for q in out}
    unstarred = [(r["used_at"], r["id"]) for r in conn.execute(
        "SELECT id, used_at FROM queues WHERE drive_id = ? AND starred = 0", (drive.id,)) if r["id"] not in ours]
    unstarred += [(q.at, q.id) for q in out if not q.starred]
    unstarred.sort(key=lambda x: (-x[0], x[1]))
    kept = {i for _, i in unstarred[:KEEP]}
    return [q for q in out if q.starred or q.id in kept]


def orphans(conn: sqlite3.Connection, drive_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM plays WHERE drive_id = ? AND node_id IS NULL AND orphan_enc IS NOT NULL",
                        (drive_id,)).fetchone()[0]


def open_orphan(drive: Drive, play_id_: str, blob: bytes) -> dict:
    return json.loads(drive.keys.open_music(f"orphan|{play_id_}", blob))


def rematch(conn: sqlite3.Connection, drive: Drive, index: Index, paths: dict[str, list[str]]) -> int:
    """Matches imported plays that matched no song before, now that the
    library has changed. Returns how many matched."""
    rows = conn.execute("SELECT id, orphan_enc, duration_ms FROM plays "
                        "WHERE drive_id = ? AND node_id IS NULL AND orphan_enc IS NOT NULL", (drive.id,)).fetchall()
    matchers: dict[str, Matcher] = {}
    done = []
    for r in rows:
        o = open_orphan(drive, r["id"], r["orphan_enc"])
        prefix = o.get("prefix") or ""
        m = matchers.get(prefix) or matchers.setdefault(prefix, Matcher(index, paths, prefix))
        song = m.match(o.get("path") or "", o).song
        if song:
            duration = index.songs[song].duration
            done.append((song, r["duration_ms"] or (int(duration * 1000) if duration else None), r["id"]))
    if done:
        with conn:
            conn.executemany("UPDATE plays SET node_id = ?, duration_ms = ?, orphan_enc = NULL WHERE id = ?", done)
    return len(done)
