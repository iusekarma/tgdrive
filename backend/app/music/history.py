"""Listening history: plays as clients report them, which of them count as
listens, and the counts and totals made from them.

A play is one time a song was played. The client makes its id and reports
it as it goes (every 30 s, and on skip, end and page close), so a crash
loses little; each report replaces the last, and the time heard only ever
grows. The time heard is the time actually played: seeking past half the
song doesn't make it a listen.

A play counts as a listen once the time heard reaches `listen_seconds`, or
`listen_percent` of the song, whichever comes first (the library settings;
40 s and 40 % by default, as in Namida). Once counted, it stays counted.

Ids and times are plain in the database (`plays`, `listen_days`), so the
counts are SQL. Someone holding the database learns when a file was
played, not what it is: the same as it already shows sizes and dates.
"""
from __future__ import annotations

import hashlib
import sqlite3
import time
from dataclasses import dataclass

from ..storage import Conflict, NotFound, StorageError

#: Kinds of thing playback can start from. Only the kind is kept: a search's
#: words or an album's name would give away what was played.
SOURCES = {"album", "artist", "genre", "songs", "search", "folder", "queue", "history", "stats",
           "playlist", "favourites", "mix", "file", "app", "import", "other"}

#: How far a report's times may be from the server's clock.
CLOCK_SLACK = 120


def counts_as_listen(listened_ms: int | None, duration_ms: int | None, seconds: int, percent: int) -> bool:
    """`seconds` of the song, or `percent` of it, whichever is less."""
    if listened_ms is None:
        return False
    need = seconds * 1000
    if duration_ms:
        need = min(need, duration_ms * percent / 100)
    return listened_ms >= need


def local_day(timestamp: float, tz_minutes: int) -> str:
    """The calendar day `timestamp` falls on, `tz_minutes` east of UTC."""
    return time.strftime("%Y-%m-%d", time.gmtime(timestamp + tz_minutes * 60))


@dataclass
class Played:
    """How often a song has been listened to, and when first and last."""
    plays: int
    first: int
    last: int


class History:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._stats: dict[str, tuple[int, dict[str, Played]]] = {}   # drive id -> (version, stats)
        self._listens: dict[str, tuple[int, list[tuple[int, str]]]] = {}
        self.version = 0

    # --- recording ---------------------------------------------------------------

    def record(self, drive_id: str, play_id: str, node_id: str, started_at: int, listened_ms: int | None,
               duration_ms: int | None, source: str | None, client: str, tz_minutes: int,
               settings: dict, now: float | None = None) -> dict:
        """Creates the play, or updates it with a later report. Returns its
        id, whether it counts as a listen, and the time heard as kept."""
        now = time.time() if now is None else now
        if started_at > now + CLOCK_SLACK:
            raise StorageError("the play starts in the future")
        node = self.conn.execute(
            "SELECT kind FROM nodes WHERE id = ? AND drive_id = ?", (node_id, drive_id)).fetchone()
        if node is None:
            raise NotFound("no such file")
        if node["kind"] != "file":
            raise StorageError("only files can be played")
        if source is not None and source not in SOURCES:
            source = "other"
        if listened_ms is not None:
            # No more than the time since it started, give or take the clocks.
            listened_ms = max(0, min(listened_ms, int((now - started_at + CLOCK_SLACK) * 1000)))
        with self.conn:
            row = self.conn.execute("SELECT * FROM plays WHERE id = ?", (play_id,)).fetchone()
            if row is not None and (row["drive_id"] != drive_id or row["node_id"] != node_id):
                raise Conflict("that play id is another song's")
            before = row["listened_ms"] if row is not None else None
            if before is not None and (listened_ms is None or listened_ms < before):
                listened_ms = before
            if row is not None:
                started_at = row["started_at"]   # the first report's
                duration_ms = duration_ms or row["duration_ms"]
                source = row["source"]
            counted = bool(row and row["counted"]) or counts_as_listen(
                listened_ms, duration_ms, settings["listen_seconds"], settings["listen_percent"])
            self.conn.execute(
                "INSERT INTO plays (id, drive_id, node_id, started_at, listened_ms, duration_ms, counted, source, client) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET listened_ms = excluded.listened_ms, "
                "duration_ms = excluded.duration_ms, counted = excluded.counted",
                (play_id, drive_id, node_id, started_at, listened_ms, duration_ms, int(counted), source, client))
            added = (listened_ms or 0) - (before or 0)
            if added > 0:
                self._add_time(drive_id, local_day(started_at, tz_minutes), added / 1000)
        self.version += 1
        return {"id": play_id, "counted": counted, "listened_ms": listened_ms}

    def scrobble(self, drive_id: str, node_id: str, started_at: int, duration_ms: int | None, client: str,
                 tz_minutes: int = 0, now: float | None = None) -> bool:
        """A listen an app reports (Subsonic's `scrobble`): the app decided it
        counts, and how much was heard isn't known (`listened_ms` NULL). Its
        day is credited with the song's length, the best guess there is. The
        play's id comes from the song and the time, so an app sending the
        same scrobble again adds nothing. Returns whether it was new."""
        now = time.time() if now is None else now
        if started_at > now + CLOCK_SLACK:
            raise StorageError("the play starts in the future")
        node = self.conn.execute(
            "SELECT kind FROM nodes WHERE id = ? AND drive_id = ?", (node_id, drive_id)).fetchone()
        if node is None or node["kind"] != "file":
            raise NotFound("no such song")
        play_id = "s-" + hashlib.sha256(f"{drive_id}\0{node_id}\0{started_at}".encode()).hexdigest()[:30]
        with self.conn:
            added = self.conn.execute(
                "INSERT OR IGNORE INTO plays (id, drive_id, node_id, started_at, listened_ms, duration_ms, counted, "
                "source, client) VALUES (?, ?, ?, ?, NULL, ?, 1, 'app', ?)",
                (play_id, drive_id, node_id, started_at, duration_ms, client)).rowcount
            if added and duration_ms:
                self._add_time(drive_id, local_day(started_at, tz_minutes), duration_ms / 1000)
        if added:
            self.version += 1
        return bool(added)

    def _add_time(self, drive_id: str, day: str, seconds: float) -> None:
        self.conn.execute(
            "INSERT INTO listen_days (drive_id, day, seconds) VALUES (?, ?, ?) "
            "ON CONFLICT (drive_id, day) DO UPDATE SET seconds = seconds + excluded.seconds",
            (drive_id, day, seconds))

    def remove(self, drive_id: str, play_id: str, tz_minutes: int) -> None:
        """Takes the play out of the history, and its time out of its day."""
        with self.conn:
            row = self.conn.execute(
                "SELECT started_at, listened_ms FROM plays WHERE id = ? AND drive_id = ?",
                (play_id, drive_id)).fetchone()
            if row is None:
                raise NotFound("no such play")
            self.conn.execute("DELETE FROM plays WHERE id = ?", (play_id,))
            if row["listened_ms"]:
                self.conn.execute(
                    "UPDATE listen_days SET seconds = MAX(0, seconds - ?) WHERE drive_id = ? AND day = ?",
                    (row["listened_ms"] / 1000, drive_id, local_day(row["started_at"], tz_minutes)))
        self.version += 1

    # --- reading -----------------------------------------------------------------

    def plays(self, drive_id: str, *, since: int | None = None, until: int | None = None,
              after: tuple[int, str] | None = None, oldest_first: bool = False, every: bool = False,
              limit: int = 200) -> list[sqlite3.Row]:
        """Plays newest first (or oldest first), from `since` up to but not
        including `until`. `after` is the last (started_at, id) of the page
        before. Only listens, unless `every`."""
        where, args = ["drive_id = ?"], [drive_id]
        if not every:
            where.append("counted = 1")
        if since is not None:
            where.append("started_at >= ?")
            args.append(since)
        if until is not None:
            where.append("started_at < ?")
            args.append(until)
        if after is not None:
            where.append("(started_at, id) > (?, ?)" if oldest_first else "(started_at, id) < (?, ?)")
            args += list(after)
        order = "ASC" if oldest_first else "DESC"
        return self.conn.execute(
            f"SELECT * FROM plays WHERE {' AND '.join(where)} ORDER BY started_at {order}, id {order} LIMIT ?",
            (*args, limit)).fetchall()

    def song_stats(self, drive_id: str) -> dict[str, Played]:
        """Every song's listens, all time. Kept until the history changes."""
        cached = self._stats.get(drive_id)
        if cached and cached[0] == self.version:
            return cached[1]
        version = self.version
        stats = {
            r["node_id"]: Played(r["n"], r["first"], r["last"])
            for r in self.conn.execute(
                "SELECT node_id, COUNT(*) AS n, MIN(started_at) AS first, MAX(started_at) AS last "
                "FROM plays WHERE drive_id = ? AND counted = 1 AND node_id IS NOT NULL GROUP BY node_id",
                (drive_id,))
        }
        self._stats[drive_id] = (version, stats)
        return stats

    def listens(self, drive_id: str) -> list[tuple[int, str]]:
        """Every listen of a file still in the drive, as (started_at, node
        id), oldest first: what the mixes are made from. Kept until the
        history changes."""
        cached = self._listens.get(drive_id)
        if cached and cached[0] == self.version:
            return cached[1]
        version = self.version
        listens = [(r[0], r[1]) for r in self.conn.execute(
            "SELECT started_at, node_id FROM plays WHERE drive_id = ? AND counted = 1 AND node_id IS NOT NULL "
            "ORDER BY started_at, id", (drive_id,))]
        self._listens[drive_id] = (version, listens)
        return listens

    def span(self, drive_id: str) -> tuple[int, int] | None:
        """When the first and the last listen were, or None before any."""
        row = self.conn.execute(
            "SELECT MIN(started_at), MAX(started_at) FROM plays WHERE drive_id = ? AND counted = 1",
            (drive_id,)).fetchone()
        return None if row[0] is None else (row[0], row[1])

    def totals(self, drive_id: str, since: int | None, until: int | None) -> dict[str | None, tuple[int, int]]:
        """Listens and milliseconds heard per song in the range. Deleted
        files are under None."""
        where, args = ["drive_id = ?", "counted = 1"], [drive_id]
        if since is not None:
            where.append("started_at >= ?")
            args.append(since)
        if until is not None:
            where.append("started_at < ?")
            args.append(until)
        return {
            r["node_id"]: (r["n"], r["ms"] or 0)
            for r in self.conn.execute(
                f"SELECT node_id, COUNT(*) AS n, SUM(listened_ms) AS ms FROM plays "
                f"WHERE {' AND '.join(where)} GROUP BY node_id", args)
        }

    def days(self, drive_id: str, tz_minutes: int, since: int | None, until: int | None) -> list[dict]:
        """Per calendar day: listens, and seconds heard (all plays, counted or
        not, plus a Namida backup's total for the day), oldest first. Days
        with neither are left out."""
        where, args = ["drive_id = ?", "counted = 1"], [drive_id]
        if since is not None:
            where.append("started_at >= ?")
            args.append(since)
        if until is not None:
            where.append("started_at < ?")
            args.append(until)
        plays = {
            r["day"]: r["n"]
            for r in self.conn.execute(
                f"SELECT date(started_at + ?, 'unixepoch') AS day, COUNT(*) AS n FROM plays "
                f"WHERE {' AND '.join(where)} GROUP BY day", (tz_minutes * 60, *args))
        }
        day_where, day_args = ["drive_id = ?"], [drive_id]
        if since is not None:
            day_where.append("day >= ?")
            day_args.append(local_day(since, tz_minutes))
        if until is not None:
            day_where.append("day < ?")
            day_args.append(local_day(until, tz_minutes))
        seconds = {
            r["day"]: r["seconds"]
            for r in self.conn.execute(
                f"SELECT day, seconds + imported AS seconds FROM listen_days WHERE {' AND '.join(day_where)}", day_args)
        }
        return [
            {"day": day, "plays": plays.get(day, 0), "seconds": round(seconds.get(day, 0))}
            for day in sorted(plays.keys() | seconds.keys())
            if plays.get(day) or round(seconds.get(day, 0))
        ]
