"""Reading songs' tags on the server, in the background.

One job per drive, kept in memory like the reformat job: a queue of songs,
read a few at a time. It holds the unlocked drive, so it carries on while
the drive is locked again; a restart forgets it, and starting it again
picks up whatever still has no tags. Each song costs a couple of ranged
reads from Telegram (see tags.py), behind Telegram's limits like anything
else. What is read is merged into the file's details with `tags` set, so a
song with no tags at all isn't read again; its embedded cover becomes its
thumbnail, if it has none.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field

from .. import crypto, thumbs
from ..storage import Drive, NotFound, Storage, StorageError
from ..transport import Wait, on_wait
from . import tags
from .library import needs_tags

log = logging.getLogger("tgdrive.music")

#: Songs read at once per drive. Each read waits mostly on Telegram.
PARALLEL = 3


@dataclass
class ScanJob:
    drive: Drive
    todo: deque[str] = field(default_factory=deque)
    again: set[str] = field(default_factory=set)   # read even if they have tags
    total: int = 0
    done: int = 0       # read, tags or not
    skipped: int = 0    # gone, or read meanwhile by someone else
    failed: int = 0     # couldn't be read: its data failed its check
    paused: bool = False
    error: str | None = None
    wait: Wait | None = None
    wait_until: float = 0.0
    task: asyncio.Task | None = None
    active: int = 0

    def waiting(self, wait: Wait) -> None:
        self.wait, self.wait_until = wait, time.monotonic() + wait.seconds

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def status(self) -> dict:
        wait = self.wait
        return {
            "state": ("waiting" if wait and self.running else "running" if self.running
                      else "paused" if self.todo else "done"),
            "total": self.total,
            "done": self.done,
            "skipped": self.skipped,
            "failed": self.failed,
            "left": len(self.todo) + self.active,
            "error": self.error,
            "wait": wait and {
                "reason": wait.reason,
                "attempt": wait.attempt,
                "attempts": wait.attempts,
                "retry_in": round(max(0.0, self.wait_until - time.monotonic()), 1),
            },
        }


def _drive_id(drive: Drive | str) -> str:
    return drive if isinstance(drive, str) else drive.id


class TagScanner:
    #: What one item is, for the error when Telegram doesn't send it.
    noun = "song"
    #: How many are read at once per drive.
    parallel = PARALLEL

    def __init__(self, store: Storage):
        self.store = store
        #: Background work is held (see Tasks): jobs stop after what they are doing now.
        self.held = False
        self.jobs: dict[str, ScanJob] = {}   # by drive id

    def status(self, drive: Drive) -> dict | None:
        job = self.jobs.get(drive.id)
        return job.status() if job else None

    def add(self, drive: Drive, node_ids: list[str], again: bool = False) -> dict:
        """Queues the songs not queued already, and starts unless paused.
        With `again`, they are read even if their tags were read before.
        `added` in the status says how many that was."""
        job = self.jobs.get(drive.id)
        if job is None or (not job.todo and not job.running):
            job = self.jobs[drive.id] = ScanJob(drive)   # a finished one starts its counts over
        queued = set(job.todo)
        added = 0
        for node_id in dict.fromkeys(node_ids):
            if again:
                job.again.add(node_id)
            if node_id not in queued:
                job.todo.append(node_id)
                added += 1
        job.total += added
        if not job.paused:
            self._start(job)
        return {**job.status(), "added": added}

    def pause(self, drive: Drive | str) -> dict | None:
        """Stops once the songs being read now are done."""
        job = self.jobs.get(_drive_id(drive))
        if job is None:
            return None
        job.paused = True
        return job.status()

    def resume(self, drive: Drive | str) -> dict | None:
        job = self.jobs.get(_drive_id(drive))
        if job is None:
            return None
        job.paused, job.error = False, None
        self._start(job)
        return job.status()

    def cancel(self, drive: Drive | str) -> None:
        job = self.jobs.pop(_drive_id(drive), None)
        if job is not None:
            job.paused = True
            job.todo.clear()

    def hold(self, held: bool) -> None:
        """Holds every job back, or lets them go on; a job paused on its own stays paused."""
        self.held = held
        if not held:
            for job in self.jobs.values():
                if not job.paused:
                    self._start(job)

    async def stop(self) -> None:
        tasks = [job.task for job in self.jobs.values() if job.running]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _start(self, job: ScanJob) -> None:
        if job.todo and not job.running and not self.held:
            job.task = asyncio.create_task(self._run(job))

    async def _run(self, job: ScanJob) -> None:
        token = on_wait.set(job.waiting)
        try:
            await asyncio.gather(*(self._worker(job) for _ in range(self.parallel)))
        finally:
            on_wait.reset(token)
            job.wait = None

    async def _worker(self, job: ScanJob) -> None:
        while job.todo and not job.paused and not self.held:
            node_id = job.todo.popleft()
            job.active += 1
            try:
                job.wait = None
                outcome = await self.read(job.drive, node_id, again=node_id in job.again)
            except Exception as e:
                log.warning("could not read %s (%s)", node_id, type(self).__name__, exc_info=True)
                job.todo.appendleft(node_id)   # first again, for resume
                job.error = self.failure(e)
                job.paused = True
                return
            finally:
                job.active -= 1
            if outcome == "stopped":   # part-way, to be read again from its start
                job.todo.appendleft(node_id)
                return
            job.again.discard(node_id)
            if outcome == "done":
                job.done += 1
            elif outcome == "failed":
                job.failed += 1
            else:
                job.skipped += 1

    def failure(self, error: Exception) -> str:
        """Why the job stopped, for people."""
        return f"Telegram didn't send the {self.noun}: {error}"

    async def read(self, drive: Drive, node_id: str, again: bool = False) -> str:
        """Reads one song's tags and saves them: "done", "skipped" (gone, or
        has its tags already, unless `again`) or "failed" (its data failed
        its integrity check). Raises when Telegram gives up."""
        store = self.store
        try:
            entry = store.stat(drive, node_id)
            if entry.kind != "file" or (not again and not needs_tags(store.info(drive, node_id))):
                return "skipped"
        except (NotFound, StorageError):
            return "skipped"

        async def fetch(start: int, end: int) -> bytes:
            return b"".join([piece async for piece in store.download(drive, node_id, start, end)])

        try:
            fields, picture = await tags.read(fetch, entry.size, entry.name)
        except crypto.BadKey:
            log.error("%s failed its integrity check while its tags were read", node_id)
            return "failed"
        except (NotFound, StorageError):
            return "skipped"   # deleted meanwhile
        try:
            store.set_info(drive, node_id, {**fields, "tags": 1})
            if picture and not store.has_thumbnail(node_id):
                try:
                    await store.set_thumbnail(drive, node_id, picture)
                except (thumbs.BadImage, StorageError):
                    pass   # a cover Pillow can't read, or thumbnails are off
        except (NotFound, StorageError):
            return "skipped"
        store.on_change()
        return "done"
