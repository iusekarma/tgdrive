"""Debounced database snapshots: many changes, one upload."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from .storage import SnapshotConflict

log = logging.getLogger("tgdrive.backup")

HOLD_CHECK = 5.0   # seconds between looks at whether what holds a snapshot is over


class BackupScheduler:
    """Each change asks for a snapshot within some time: `debounce` seconds
    by default, or a longer `delay` for changes that can wait, such as
    listening history (a snapshot per song played would be one upload per
    song). The snapshot is taken when the earliest of those comes due, and
    covers every change made before it.

    One that is due while `busy` says so (a big upload is going, which it
    would slow down) is held until that is over, for `hold_max` seconds at
    most. `now` and `stop` don't wait for that."""

    def __init__(self, backup: Callable[[], Awaitable], debounce: float = 30.0, retry: float = 60.0,
                 conflict_retry: float = 300.0, on_change: Callable[[], None] = lambda: None,
                 busy: Callable[[], bool] = lambda: False, hold_max: float = 1800.0):
        self._backup = backup
        #: Called on every change asked to be saved, retries aside
        #: (`Storage.note_unsaved`, so a restart knows there are some).
        self._on_change = on_change
        self.debounce = debounce
        self.retry = retry
        #: Another server's snapshot stays until someone acts, so look less often.
        self.conflict_retry = conflict_retry
        self._busy = busy
        self.hold_max = hold_max
        self._asked = False   # by `now`: not held
        #: Due, but held while a big upload goes on.
        self.held = False
        self._wake = asyncio.Event()
        self._due: float | None = None
        self._task: asyncio.Task | None = None
        #: The last snapshot that failed, as (time, why); None once one is stored.
        self.last_error: tuple[float, str] | None = None
        #: A snapshot is being taken and sent right now.
        self.running = False

    @property
    def dirty(self) -> bool:
        return self._due is not None

    @property
    def due_in(self) -> float | None:
        """Seconds until the next snapshot, if one is due."""
        if self._due is None:
            return None
        return max(0.0, self._due - asyncio.get_running_loop().time())

    def debug_stats(self) -> dict:
        error = self.last_error
        return {"due_in": self.due_in, "held": self.held, "error": None if error is None else {"at": error[0], "why": error[1]}}

    def mark_dirty(self, delay: float | None = None) -> None:
        self._on_change()
        self._schedule(delay)

    def _schedule(self, delay: float | None) -> None:
        due = asyncio.get_running_loop().time() + (self.debounce if delay is None else delay)
        if self._due is None or due < self._due:
            self._due = due
            self._wake.set()

    def now(self) -> bool:
        """Take the snapshot that is waiting at once; False if none is."""
        if self._due is None:
            return False
        self._asked = True
        self._schedule(0)
        self._wake.set()   # it may be held, and due already
        return True

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await self._wake.wait()
            # Sleep until due; an earlier deadline set meanwhile wakes us.
            while True:
                self._wake.clear()
                if self._due is None:
                    break
                wait = self._due - loop.time()
                if wait <= 0:
                    left = self.hold_max + wait
                    self.held = not self._asked and left > 0 and self._busy()
                    if not self.held:
                        break
                    wait = min(HOLD_CHECK, left)
                try:
                    await asyncio.wait_for(self._wake.wait(), wait)
                except TimeoutError:
                    pass
            if self._due is None:
                continue
            self._due = None
            self._asked = False
            self.running = True
            try:
                await self._backup()
                self.last_error = None
            except asyncio.CancelledError:
                self._due = loop.time()
                raise
            except SnapshotConflict as e:
                log.error("snapshot not stored: %s", e)
                self.last_error = (time.time(), str(e))
                self._schedule(self.conflict_retry)
            except Exception as e:
                log.exception("snapshot failed; will retry")
                self.last_error = (time.time(), str(e) or type(e).__name__)
                self._schedule(self.retry)
            finally:
                self.running = False

    async def stop(self, flush: bool = True) -> None:
        """Stop the loop and, with `flush`, snapshot any change that has not been."""
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if flush and self._due is not None:
            try:
                await self._backup()
                self._due = None
            except SnapshotConflict as e:
                log.error("final snapshot not stored: %s", e)
            except Exception:
                log.exception("final snapshot failed")
