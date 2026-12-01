"""Play queues: the one playing now and the ones before it, kept on the
server so another device (or, later, a Subsonic app) can carry on.

The current queue is the one used last (`used_at`). Namida's rule decides
when a queue is new: starting playback from a new source (an album, a
playlist, a search...) starts a new queue; starting again from the same
source (the same kind and name) replaces the current queue's songs. Moving
through a queue, editing it, or saving where in the song playback is
updates it in place.

At most 2000 songs a queue (Namida's limit). Starred queues are kept; of
the rest, the newest 200 by use.

Items are node ids, plain like the history's; the label (what the source
was called: "album · Record") is sealed with the drive's music key.
`updated_at` is in milliseconds, so a device can tell whether the queue
changed since it last saw it.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass

from ..storage import Drive, NotFound, StorageError

MAX_ITEMS = 2000
#: Unstarred queues kept, newest by use first.
KEEP = 200
LABEL_MAX = 300


@dataclass
class Queue:
    id: str
    items: list[str]
    original: list[str] | None   # the unshuffled order, while shuffled
    position: int
    position_ms: int
    source: str | None
    label: str | None
    starred: bool
    created_at: int              # seconds
    updated_at: int              # milliseconds
    used_at: int                 # milliseconds


def _now_ms() -> int:
    return int(time.time() * 1000)


def _check(items: list[str], original: list[str] | None) -> None:
    if len(items) > MAX_ITEMS or (original is not None and len(original) > MAX_ITEMS):
        raise StorageError(f"a queue holds at most {MAX_ITEMS} songs")


class Queues:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def _queue(self, drive: Drive, r: sqlite3.Row) -> Queue:
        label = r["label_enc"] and drive.keys.open_music(f"queue-label|{r['id']}", r["label_enc"]).decode()
        return Queue(r["id"], json.loads(r["items"]), r["original"] and json.loads(r["original"]),
                     r["position"], r["position_ms"], r["source"], label, bool(r["starred"]),
                     r["created_at"], r["updated_at"], r["used_at"])

    def get(self, drive: Drive, queue_id: str) -> Queue:
        row = self.conn.execute("SELECT * FROM queues WHERE id = ? AND drive_id = ?", (queue_id, drive.id)).fetchone()
        if row is None:
            raise NotFound("no such queue")
        return self._queue(drive, row)

    def current(self, drive: Drive) -> Queue | None:
        row = self.conn.execute("SELECT * FROM queues WHERE drive_id = ? ORDER BY used_at DESC, id LIMIT 1",
                                (drive.id,)).fetchone()
        return row and self._queue(drive, row)

    def list(self, drive: Drive, offset: int = 0, limit: int = 50) -> tuple[int, list[Queue]]:
        """Queues, the one used last first."""
        total = self.conn.execute("SELECT COUNT(*) FROM queues WHERE drive_id = ?", (drive.id,)).fetchone()[0]
        rows = self.conn.execute("SELECT * FROM queues WHERE drive_id = ? ORDER BY used_at DESC, id LIMIT ? OFFSET ?",
                                 (drive.id, limit, offset)).fetchall()
        return total, [self._queue(drive, r) for r in rows]

    def start(self, drive: Drive, items: list[str], *, original: list[str] | None = None, position: int = 0,
              position_ms: int = 0, source: str | None = None, label: str | None = None,
              now_ms: int | None = None) -> Queue:
        """Playback started from a source: a new queue, or, from the same
        source as the current queue, the current queue with these songs."""
        _check(items, original)
        if label is not None and len(label) > LABEL_MAX:
            label = label[:LABEL_MAX]
        now = _now_ms() if now_ms is None else now_ms
        current = self.current(drive)
        with self.conn:
            if current is not None and current.source == source and current.label == label:
                queue_id = current.id
                self.conn.execute(
                    "UPDATE queues SET items = ?, original = ?, position = ?, position_ms = ?, "
                    "updated_at = ?, used_at = ? WHERE id = ?",
                    (json.dumps(items), original and json.dumps(original), position, position_ms,
                     max(now, current.updated_at + 1), max(now, current.used_at + 1), queue_id))
            else:
                queue_id = uuid.uuid4().hex
                # After the current one, even if a clock went backwards.
                used = max(now, current.used_at + 1) if current else now
                self.conn.execute(
                    "INSERT INTO queues (id, drive_id, items, original, position, position_ms, source, label_enc, "
                    "starred, created_at, updated_at, used_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                    (queue_id, drive.id, json.dumps(items), original and json.dumps(original), position,
                     position_ms, source,
                     label and drive.keys.seal_music(f"queue-label|{queue_id}", label.encode()),
                     now // 1000, used, used))
                self._prune(drive)
        return self.get(drive, queue_id)

    def update(self, drive: Drive, queue_id: str, *, items: list[str] | None = None,
               original: list[str] | None = None, clear_original: bool = False, position: int | None = None,
               position_ms: int | None = None, starred: bool | None = None, now_ms: int | None = None) -> Queue:
        """Changes what is given. Playing or editing it (anything but the
        star) makes it the current queue."""
        queue = self.get(drive, queue_id)
        _check(items or [], original)
        now = _now_ms() if now_ms is None else now_ms
        sets, args = [], []
        if items is not None:
            sets.append("items = ?")
            args.append(json.dumps(items))
        for column, value in (("position", position), ("position_ms", position_ms)):
            if value is not None:
                sets.append(f"{column} = ?")
                args.append(value)
        if original is not None or clear_original:
            sets.append("original = ?")
            args.append(original and json.dumps(original))
        if sets:
            top = self.conn.execute("SELECT MAX(used_at) FROM queues WHERE drive_id = ?", (drive.id,)).fetchone()[0]
            sets.append("used_at = ?")
            args.append(queue.used_at if queue.used_at == top else max(now, top + 1))
        if starred is not None:
            sets.append("starred = ?")
            args.append(int(starred))
        if not sets:
            return queue
        sets.append("updated_at = ?")
        args.append(max(now, queue.updated_at + 1))
        with self.conn:
            self.conn.execute(f"UPDATE queues SET {', '.join(sets)} WHERE id = ?", (*args, queue_id))
        return self.get(drive, queue_id)

    def use(self, drive: Drive, queue_id: str, now_ms: int | None = None) -> Queue:
        """Makes a past queue the current one again, to carry on with it."""
        queue = self.get(drive, queue_id)
        now = _now_ms() if now_ms is None else now_ms
        top = self.conn.execute("SELECT MAX(used_at) FROM queues WHERE drive_id = ?", (drive.id,)).fetchone()[0]
        if queue.used_at == top:
            return queue
        with self.conn:
            self.conn.execute("UPDATE queues SET used_at = ?, updated_at = ? WHERE id = ?",
                              (max(now, top + 1), max(now, queue.updated_at + 1), queue_id))
        return self.get(drive, queue_id)

    def delete(self, drive: Drive, queue_id: str) -> None:
        self.get(drive, queue_id)
        with self.conn:
            self.conn.execute("DELETE FROM queues WHERE id = ?", (queue_id,))

    def _prune(self, drive: Drive) -> None:
        self.conn.execute(
            "DELETE FROM queues WHERE drive_id = ? AND starred = 0 AND id NOT IN ("
            "SELECT id FROM queues WHERE drive_id = ? AND starred = 0 ORDER BY used_at DESC, id LIMIT ?)",
            (drive.id, drive.id, KEEP))
