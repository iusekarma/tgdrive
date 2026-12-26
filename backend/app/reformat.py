"""Rewriting old (format 1) chunks in the current format, in the background.

One job per drive, kept in memory. Its work is a queue of messages to
rewrite: a chunk with a message to itself, a pack of small files, which is
rewritten whole, or a group of small files with a message each, which are
put together in one (Storage.reformat_small). It holds the file keys it needs, so it carries on while
the drive is locked again; a restart forgets it, and asking again picks up
from what is still in format 1, as each message is rewritten on its own.
Messages are rewritten one at a time across all drives
(Storage._reformat_gate), behind Telegram's limits like any upload.

Counts are in pieces (chunks), as the UI shows them: a pack of twelve old
files is one message but twelve pieces.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter, deque
from dataclasses import dataclass, field

from . import crypto
from .storage import PATIENCE_REWRITE, Drive, Storage, _Study
from .traffic import Meter, job_meter
from .transport import Wait, on_wait

SEND_GAP = 3.0   # least seconds between rewritten pieces sent

log = logging.getLogger("tgdrive.reformat")


@dataclass(frozen=True)
class _Item:
    """One message to rewrite. For a chunk, `ref` is (node id, idx) and its
    key is in the job's `keys`; for a pack, `ref` is (chat id, message id)
    and the keys of its files in this drive come with it. For small files
    to put together, `ref` is their node ids, and their keys come with it."""
    kind: str                       # 'chunk' | 'pack' | 'small'
    ref: tuple
    pieces: int                     # format 1 chunks it covers
    keys: dict = field(default_factory=dict, compare=False, hash=False)


@dataclass
class ReformatJob:
    drive: Drive
    todo: deque[_Item] = field(default_factory=deque)
    keys: dict[str, bytes] = field(default_factory=dict)   # file keys of the chunks still to do
    left: Counter = field(default_factory=Counter)         # chunks still to do, per file
    #: The file whose chunks are being rewritten, and what is learned from them
    #: (they come in order, so a file all in format 1 is read whole).
    study: tuple[str, _Study | None] | None = None
    total: int = 0      # pieces
    done: int = 0       # rewritten
    skipped: int = 0    # nothing to do any more: deleted, already rewritten, or not this drive's to do
    failed: int = 0     # failed their integrity check, so were left as they are
    paused: bool = False
    error: str | None = None   # why it paused itself
    wait: Wait | None = None
    wait_until: float = 0.0
    task: asyncio.Task | None = None
    #: What it has moved to and from Telegram, and how long it has run (paused time left out).
    meter: Meter = field(default_factory=Meter)
    ran: float = 0.0              # seconds, of runs that are over
    run_started: float | None = None

    def seconds(self) -> float:
        now = time.monotonic()
        return self.ran + (now - self.run_started if self.run_started is not None else 0.0)

    def done_studying(self) -> None:
        if self.study is not None and self.study[1] is not None:
            self.study[1].close()
        self.study = None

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
            "left": sum(item.pieces for item in self.todo),
            "error": self.error,
            "wait": wait and {
                "reason": wait.reason,
                "attempt": wait.attempt,
                "attempts": wait.attempts,
                "retry_in": round(max(0.0, self.wait_until - time.monotonic()), 1),
            },
            "stats": {**self.meter.as_dict(), "seconds": round(self.seconds(), 1)},
        }


def _drive_id(drive: Drive | str) -> str:
    return drive if isinstance(drive, str) else drive.id


class Reformatter:
    def __init__(self, store: Storage):
        self.store = store
        #: Background work is held (see Tasks): jobs stop after what they are doing now.
        self.held = False
        self.jobs: dict[str, ReformatJob] = {}   # by drive id

    def status(self, drive: Drive) -> dict | None:
        job = self.jobs.get(drive.id)
        return job.status() if job else None

    def add(self, drive: Drive, node_ids: list[str] | None = None) -> dict:
        """Queues the format 1 chunks of the given files and folders (or the
        whole drive) that aren't queued already, and starts, resuming a
        paused job: asking for a rewrite means wanting it to run.
        A file in a pack brings the whole pack, so its neighbours in this
        drive are rewritten too. The status says, in `added`, how many
        pieces were queued."""
        chunks = self.store.legacy_chunks(drive, node_ids)
        packs = self.store.legacy_packs(drive, node_ids)
        job = self.jobs.get(drive.id)
        if job is None or (not job.todo and not job.running):
            job = self.jobs[drive.id] = ReformatJob(drive)   # a finished one starts its counts over
        queued = {(item.kind, item.ref) for item in job.todo}
        grouped = {node_id for item in job.todo if item.kind == "small" for node_id in item.ref}
        added = 0
        for group in self.store.legacy_small(drive, node_ids):
            group = [n for n in group if n not in grouped and ("chunk", (n, 0)) not in queued]
            if len(group) < 2:
                continue   # nothing to put it with: rewritten on its own below
            grouped.update(group)
            job.todo.append(_Item("small", tuple(group), len(group),
                                  {n: self.store.file_key(drive, n) for n in group}))
            added += len(group)
        for node_id, idx in chunks:
            if ("chunk", (node_id, idx)) in queued or node_id in grouped:
                continue
            if node_id not in job.keys:
                job.keys[node_id] = self.store.file_key(drive, node_id)
            job.todo.append(_Item("chunk", (node_id, idx), 1))
            job.left[node_id] += 1
            added += 1
        for pack in packs:
            if ("pack", pack) in queued:
                continue
            keys, pieces = self.store.pack_keys(drive, pack)
            if pieces:
                job.todo.append(_Item("pack", pack, pieces, keys))
                added += pieces
        job.total += added
        job.paused, job.error = False, None
        self._start(job)
        return {**job.status(), "added": added}

    def pause(self, drive: Drive | str) -> dict | None:
        """Stops after the message being rewritten now."""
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
        """Forgets the job. The message being rewritten now is still finished."""
        job = self.jobs.pop(_drive_id(drive), None)
        if job is None:
            return
        job.paused = True
        job.todo.clear()
        job.left.clear()
        job.done_studying()

    def hold(self, held: bool) -> None:
        """Holds every job back, or lets them go on; a job paused on its own stays paused."""
        self.held = held
        if not held:
            for job in self.jobs.values():
                if not job.paused:
                    self._start(job)

    async def stop(self) -> None:
        """At shutdown. A message cut off part-way is simply done again next time."""
        tasks = [job.task for job in self.jobs.values() if job.running]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for job in self.jobs.values():
            job.done_studying()

    def _start(self, job: ReformatJob) -> None:
        if job.todo and not job.running and not self.held:
            job.task = asyncio.create_task(self._run(job))

    def _fetch(self, item: _Item) -> asyncio.Task:
        return asyncio.create_task(self.store.fetch_small(item.ref) if item.kind == "small"
                                   else self.store.fetch_legacy(item.kind, item.ref))

    async def _do(self, job: ReformatJob, item: _Item, fetched=None) -> None:
        """Rewrites one item and counts what happened to its pieces."""
        if item.kind == "chunk":
            node_id, idx = item.ref
            if job.study is None or job.study[0] != node_id:
                job.done_studying()
                job.study = (node_id, self.store.study(job.drive, node_id, PATIENCE_REWRITE) if idx == 0 else None)
            try:
                changed = await self.store.reformat_chunk(job.keys[node_id], node_id, idx, fetched, job.study[1])
            except crypto.BadKey:
                log.error("chunk %d of %s failed its integrity check; left as it is", idx, node_id)
                job.failed += 1
                return
            if changed:
                job.done += 1
            else:
                job.skipped += 1
            return
        if item.kind == "small":
            rewritten, failed = await self.store.reformat_small(item.keys, fetched, job.drive)
        else:
            rewritten, failed = await self.store.reformat_pack(item.ref, item.keys, fetched, job.drive)
        job.done += rewritten
        job.failed += failed
        job.skipped += max(0, item.pieces - rewritten - failed)

    async def _run(self, job: ReformatJob) -> None:
        """One message is sent while the next is downloaded, so the two don't
        take turns. Only one (or one group of small files) is fetched ahead,
        as each is held whole."""
        ahead: tuple[_Item, asyncio.Task] | None = None
        last_send = 0.0
        counting = job_meter.set(job.meter)   # this task's reads and sends, and the fetches it starts
        job.run_started = time.monotonic()
        try:
            while job.todo and not job.paused and not self.held:
                item = job.todo[0]
                token = on_wait.set(job.waiting)
                try:
                    if ahead is not None and ahead[0] is not item:
                        ahead[1].cancel()   # the queue changed under it
                        ahead = None
                    if ahead is None:
                        ahead = (item, self._fetch(item))
                    fetched = await ahead[1]
                    ahead = None
                    if len(job.todo) > 1:
                        nxt = job.todo[1]
                        ahead = (nxt, self._fetch(nxt))
                    # Telegram allows about 20 messages a minute to one chat.
                    pause = last_send + SEND_GAP - time.monotonic()
                    if pause > 0:
                        await asyncio.sleep(pause)
                    try:
                        await self._do(job, item, fetched)
                    except Exception as e:
                        log.warning("could not rewrite %s %s", item.kind, item.ref, exc_info=True)
                        job.error = f"Telegram didn't take the rewritten piece: {e}"
                        job.paused = True
                        return   # this item stays first, for resume
                    finally:
                        last_send = time.monotonic()
                finally:
                    on_wait.reset(token)
                    job.wait = None
                if not job.todo or job.todo[0] is not item:
                    break   # cancelled meanwhile
                job.todo.popleft()
                if item.kind == "chunk":
                    node_id = item.ref[0]
                    job.left[node_id] -= 1
                    if job.left[node_id] <= 0:
                        del job.left[node_id]
                        job.keys.pop(node_id, None)
                if not job.todo:
                    # Over once its videos have their previews: the web UI then has those without any made.
                    job.done_studying()
                    if self.store.live_video is not None:
                        # More may be added meanwhile.
                        await self.store.live_video.rewritten(job.drive, PATIENCE_REWRITE)
            if not job.todo:
                job.keys.clear()
                job.done_studying()
        finally:
            if ahead is not None:
                ahead[1].cancel()
            job.ran += time.monotonic() - job.run_started
            job.run_started = None
            job_meter.reset(counting)
