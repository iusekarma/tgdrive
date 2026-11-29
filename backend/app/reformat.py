"""Rewriting old (format 1) chunks in the current format, in the background.

One job per drive, kept in memory. It holds the file keys of the files it
still has to do, so it carries on while the drive is locked again; a
restart forgets it, and asking again picks up from the chunks still left,
as each one is rewritten on its own. Chunks are rewritten one at a time
across all drives (Storage._reformat_gate), behind Telegram's limits like
any upload.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter, deque
from dataclasses import dataclass, field

from . import crypto
from .storage import Drive, Storage
from .transport import Wait, on_wait

log = logging.getLogger("tgdrive.reformat")


@dataclass
class ReformatJob:
    todo: deque[tuple[str, int]] = field(default_factory=deque)   # (node id, idx), in order
    keys: dict[str, bytes] = field(default_factory=dict)          # file keys of those still to do
    left: Counter = field(default_factory=Counter)                # chunks still to do, per file
    total: int = 0
    done: int = 0       # rewritten
    skipped: int = 0    # nothing to do any more: deleted, or already rewritten
    failed: int = 0     # failed their integrity check, so were left as they are
    paused: bool = False
    error: str | None = None   # why it paused itself
    wait: Wait | None = None
    wait_until: float = 0.0
    task: asyncio.Task | None = None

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
            "left": len(self.todo),
            "error": self.error,
            "wait": wait and {
                "reason": wait.reason,
                "attempt": wait.attempt,
                "attempts": wait.attempts,
                "retry_in": round(max(0.0, self.wait_until - time.monotonic()), 1),
            },
        }


class Reformatter:
    def __init__(self, store: Storage):
        self.store = store
        self.jobs: dict[str, ReformatJob] = {}   # by drive id

    def status(self, drive: Drive) -> dict | None:
        job = self.jobs.get(drive.id)
        return job.status() if job else None

    def add(self, drive: Drive, node_ids: list[str] | None = None) -> dict:
        """Queues the format 1 chunks of the given files and folders (or the
        whole drive) that aren't queued already, and starts unless paused."""
        chunks = self.store.legacy_chunks(drive, node_ids)
        job = self.jobs.get(drive.id)
        if job is None or (not job.todo and not job.running):
            job = self.jobs[drive.id] = ReformatJob()   # a finished one starts its counts over
        queued = set(job.todo)
        for node_id, idx in chunks:
            if (node_id, idx) in queued:
                continue
            if node_id not in job.keys:
                job.keys[node_id] = self.store.file_key(drive, node_id)
            job.todo.append((node_id, idx))
            job.left[node_id] += 1
            job.total += 1
        if not job.paused:
            self._start(job)
        return job.status()

    def pause(self, drive: Drive) -> dict | None:
        """Stops after the chunk being rewritten now."""
        job = self.jobs.get(drive.id)
        if job is None:
            return None
        job.paused = True
        return job.status()

    def resume(self, drive: Drive) -> dict | None:
        job = self.jobs.get(drive.id)
        if job is None:
            return None
        job.paused, job.error = False, None
        self._start(job)
        return job.status()

    def cancel(self, drive: Drive) -> None:
        """Forgets the job. The chunk being rewritten now is still finished."""
        job = self.jobs.pop(drive.id, None)
        if job is None:
            return
        job.paused = True
        job.todo.clear()
        job.left.clear()

    async def stop(self) -> None:
        """At shutdown. A chunk cut off part-way is simply done again next time."""
        tasks = [job.task for job in self.jobs.values() if job.running]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _start(self, job: ReformatJob) -> None:
        if job.todo and not job.running:
            job.task = asyncio.create_task(self._run(job))

    async def _run(self, job: ReformatJob) -> None:
        while job.todo and not job.paused:
            node_id, idx = job.todo[0]
            token = on_wait.set(job.waiting)
            try:
                changed = await self.store.reformat_chunk(job.keys[node_id], node_id, idx)
            except crypto.BadKey:
                log.error("chunk %d of %s failed its integrity check; left as it is", idx, node_id)
                job.failed += 1
            except Exception as e:
                log.warning("could not rewrite chunk %d of %s", idx, node_id, exc_info=True)
                job.error = f"Telegram didn't take the chunk: {e}"
                job.paused = True
                return   # this chunk stays first, for resume
            else:
                if changed:
                    job.done += 1
                else:
                    job.skipped += 1
            finally:
                on_wait.reset(token)
                job.wait = None
            if not job.todo or job.todo[0] != (node_id, idx):
                break   # cancelled meanwhile
            job.todo.popleft()
            job.left[node_id] -= 1
            if job.left[node_id] <= 0:
                del job.left[node_id]
                job.keys.pop(node_id, None)
        if not job.todo:
            job.keys.clear()
