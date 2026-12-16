"""Who sends to Telegram next.

Every send (a chunk, a pack, thumbnails, a snapshot) needs one of a few
slots, so the bot never has more than that many uploads going at once
whoever asks: uploads from browsers, link downloads, torrents and the
rewriting and thumbnails done in the background all share them. When a slot
comes free it goes to the most urgent send waiting, oldest first among
equals.

How urgent a send is comes from the task that makes it (`send_priority`, a
context variable, so it reaches the transport without being passed down):
a task that downloads links sets IMPORT once, and everything it stores is
sent at that priority.
"""
from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
from contextvars import ContextVar
from typing import AsyncIterator, Iterator

#: Lower goes first.
SNAPSHOT = 0     # the database snapshot: what makes everything else findable again
UPLOAD = 1       # files people are uploading now (the default)
IMPORT = 2       # link downloads and torrents: nobody is watching them byte by byte
BACKGROUND = 3   # thumbnails, preview sheets, rewriting old chunks

NAMES = {SNAPSHOT: "snapshot", UPLOAD: "upload", IMPORT: "import", BACKGROUND: "background"}

send_priority: ContextVar[int] = ContextVar("send_priority", default=UPLOAD)


@contextlib.contextmanager
def prioritized(level: int) -> Iterator[None]:
    token = send_priority.set(level)
    try:
        yield
    finally:
        send_priority.reset(token)


class PriorityGate:
    """At most `slots` holders at once; a freed slot goes straight to the
    most urgent waiter, so a later urgent send never loses its turn to an
    earlier background one that happened to be woken first."""

    def __init__(self, slots: int):
        self.slots = max(1, slots)
        self.busy = 0
        self._waiters: list[tuple[int, int, asyncio.Future[None]]] = []
        self._order = itertools.count()
        #: Sends at this priority or less urgent wait, however many slots are free (see hold).
        self.held_from: int | None = None

    def hold(self, level: int | None) -> None:
        """Holds back sends at `level` and below (None: none). Those already
        going finish; those held start when it is lifted."""
        self.held_from = level
        while self.busy < self.slots:
            top = self._top()
            if top is None or self._held(top[0]):
                break
            heapq.heappop(self._waiters)[2].set_result(None)
            self.busy += 1

    def _held(self, level: int) -> bool:
        return self.held_from is not None and level >= self.held_from

    @contextlib.asynccontextmanager
    async def slot(self, priority: int | None = None) -> AsyncIterator[None]:
        level = send_priority.get() if priority is None else priority
        top = self._top()
        if self.busy < self.slots and not self._held(level) and (top is None or self._held(top[0])):
            self.busy += 1
        else:
            fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            heapq.heappush(self._waiters, (level, next(self._order), fut))
            try:
                await fut
            except BaseException:
                if fut.done() and not fut.cancelled():
                    self._release()   # it was handed the slot just as it was cancelled: pass it on
                else:
                    fut.cancel()      # left in the heap; skipped when it comes up
                raise
        try:
            yield
        finally:
            self._release()

    def _top(self) -> tuple[int, int, asyncio.Future[None]] | None:
        """The most urgent send still waiting."""
        while self._waiters and self._waiters[0][2].done():
            heapq.heappop(self._waiters)
        return self._waiters[0] if self._waiters else None

    def _release(self) -> None:
        top = self._top()
        if top is not None and not self._held(top[0]):   # held ones are the least urgent: all of them are
            heapq.heappop(self._waiters)[2].set_result(None)   # the slot passes to it: busy stays the same
            return
        self.busy -= 1

    def waiting(self) -> dict[str, int]:
        """How many wait, by priority name."""
        out: dict[str, int] = {}
        for level, _, fut in self._waiters:
            if not fut.done():
                name = NAMES.get(level, str(level))
                out[name] = out.get(name, 0) + 1
        return out
