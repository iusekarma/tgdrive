"""What goes to and from Telegram, and out to browsers, counted for
TGDRIVE_DEBUG: how much a rewrite, or making a folder's previews or
thumbnails, really costs.

The transport is wrapped once at startup, so every read and send is counted:
in all, by the Telegram message it is of, and for the job running it, if any
(job_meter, set by a task such as a rewrite; tasks it starts count to it too).
A file's share is what was read of the messages its chunks are in (a pack
counts once, shared by its files), and what was served of it to browsers.
Counts only go up; a client takes them before and after, and subtracts.

It also keeps what is being sent and read right now, the last few that
finished, the last few retries Telegram asked for, and how late the event
loop runs (LoopLag), for the debug panel's live view.
"""
from __future__ import annotations

import asyncio
import contextlib
import itertools
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from typing import AsyncIterator

from .transport import BlobRef, Wait, put_label, wait_watchers

#: Finished transfers and waits kept for the debug panel.
RECENT = 60
WAITS = 30


@dataclass
class Meter:
    down: int = 0       # bytes from Telegram
    requests: int = 0   # downloads asked of Telegram (a range, or a whole message)
    up: int = 0         # bytes sent to Telegram
    sent: int = 0       # messages sent

    def as_dict(self) -> dict:
        return asdict(self)

    def add(self, other: Meter) -> None:
        self.down += other.down
        self.requests += other.requests
        self.up += other.up
        self.sent += other.sent


#: The meter of the job the running task belongs to.
job_meter: ContextVar[Meter | None] = ContextVar("job_meter", default=None)


@dataclass(eq=False)
class Transfer:
    """One send to or read from Telegram, as the debug panel shows it."""
    id: int
    op: str                       # "send" or "read"
    size: int                     # bytes it moves when done
    what: dict | None = None      # for a send: what it is (see transport.labelled)
    chat_id: str | None = None    # the message: known up front for a read, at the end for a send
    message_id: int | None = None
    offset: int | None = None     # for a read: where in the message it starts
    done: int = 0
    started: float = field(default_factory=time.time)
    ended: float | None = None
    error: str | None = None

    def as_dict(self) -> dict:
        end = self.ended or time.time()
        took = max(end - self.started, 1e-6)
        return {"id": self.id, "op": self.op, "size": self.size, "done": self.done, "what": self.what,
                "chat_id": self.chat_id, "message_id": self.message_id, "offset": self.offset,
                "started": self.started, "ended": self.ended, "seconds": took,
                "speed": self.done / took, "error": self.error}


class Traffic:
    def __init__(self) -> None:
        self.total = Meter()
        self.by_message: dict[tuple[str, int], Meter] = {}
        self.served: dict[str, int] = {}   # node id -> bytes sent to browsers
        self.started = time.time()
        self.active: dict[int, Transfer] = {}
        self.recent: deque[Transfer] = deque(maxlen=RECENT)
        self.waits: deque[dict] = deque(maxlen=WAITS)
        self.failed = 0
        self._ids = itertools.count(1)

    def begin(self, op: str, size: int, ref: BlobRef | None = None, offset: int | None = None,
              what: dict | None = None) -> Transfer:
        t = Transfer(next(self._ids), op, size, what=what, offset=offset,
                     chat_id=str(ref.chat_id) if ref else None, message_id=int(ref.message_id) if ref else None)
        self.active[t.id] = t
        return t

    def end(self, t: Transfer, error: BaseException | None = None, ref: BlobRef | None = None) -> None:
        self.active.pop(t.id, None)
        t.ended = time.time()
        if ref is not None:
            t.chat_id, t.message_id = str(ref.chat_id), int(ref.message_id)
        if error is not None:
            t.error = "stopped" if isinstance(error, (asyncio.CancelledError, GeneratorExit)) else (
                str(error) or type(error).__name__)[:300]
            if t.error != "stopped":
                self.failed += 1
        self.recent.append(t)

    def note_wait(self, wait: Wait) -> None:
        self.waits.append({"at": time.time(), "reason": wait.reason, "seconds": wait.seconds,
                           "attempt": wait.attempt, "attempts": wait.attempts, "error": wait.error,
                           "what": put_label.get()})

    def watch_waits(self) -> None:
        if self.note_wait not in wait_watchers:
            wait_watchers.append(self.note_wait)

    def unwatch_waits(self) -> None:
        with contextlib.suppress(ValueError):
            wait_watchers.remove(self.note_wait)

    def meters(self, ref: BlobRef | None) -> list[Meter]:
        out = [self.total]
        if ref is not None:
            key = (str(ref.chat_id), int(ref.message_id))
            out.append(self.by_message.setdefault(key, Meter()))
        job = job_meter.get()
        if job is not None:
            out.append(job)
        return out

    def serve(self, node_id: str, n: int) -> None:
        self.served[node_id] = self.served.get(node_id, 0) + n

    def of_messages(self, messages: set[tuple[str, int]]) -> Meter:
        out = Meter()
        for key in messages:
            m = self.by_message.get((str(key[0]), int(key[1])))
            if m is not None:
                out.add(m)
        return out


class MeteredTransport:
    """The transport, counting into `traffic`. Everything else passes through."""

    def __init__(self, inner, traffic: Traffic):
        self._inner = inner
        self.traffic = traffic

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def stream(self, ref: BlobRef, start: int, end: int) -> AsyncIterator[bytes]:
        meters = self.traffic.meters(ref)
        for m in meters:
            m.requests += 1
        t = self.traffic.begin("read", end - start, ref, start)
        error: BaseException | None = None
        try:
            async with contextlib.aclosing(self._inner.stream(ref, start, end)) as pieces:
                async for piece in pieces:
                    for m in meters:
                        m.down += len(piece)
                    t.done += len(piece)
                    yield piece
        except BaseException as e:
            error = e
            raise
        finally:
            if error is None and t.done < t.size:
                error = GeneratorExit()   # the reader stopped early
            self.traffic.end(t, error)

    async def get_range(self, ref: BlobRef, start: int, end: int) -> bytes:
        return b"".join([piece async for piece in self.stream(ref, start, end)])

    async def get(self, ref: BlobRef) -> bytes:
        meters = self.traffic.meters(ref)
        t = self.traffic.begin("read", 0, ref, 0)
        try:
            data = await self._inner.get(ref)
        except BaseException as e:
            self.traffic.end(t, e)
            raise
        t.size = t.done = len(data)
        self.traffic.end(t)
        for m in meters:
            m.requests += 1
            m.down += len(data)
        return data

    async def put(self, data: bytes) -> BlobRef:
        t = self.traffic.begin("send", len(data), what=put_label.get())
        try:
            ref = await self._inner.put(data)
        except BaseException as e:
            self.traffic.end(t, e)
            raise
        t.done = len(data)
        self.traffic.end(t, ref=ref)
        for m in self.traffic.meters(ref):
            m.up += len(data)
            m.sent += 1
        return ref

    async def put_snapshot(self, data: bytes) -> str:
        t = self.traffic.begin("send", len(data), what={"kind": "snapshot"})
        try:
            sid = await self._inner.put_snapshot(data)
        except BaseException as e:
            self.traffic.end(t, e)
            raise
        t.done = len(data)
        self.traffic.end(t)
        for m in self.traffic.meters(None):
            m.up += len(data)
            m.sent += 1
        return sid


class LoopLag:
    """How late the event loop wakes a sleeper: anything that holds the loop
    (a big compress, a slow query) shows here as a stall for every stream and
    upload. Runs only while TGDRIVE_DEBUG is on."""

    def __init__(self, interval: float = 0.25, window: float = 60.0):
        self.interval = interval
        self.samples: deque[tuple[float, float]] = deque(maxlen=int(window / interval))
        self.worst_ever = 0.0
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            before = loop.time()
            await asyncio.sleep(self.interval)
            lag = max(0.0, loop.time() - before - self.interval)
            self.samples.append((time.time(), lag))
            self.worst_ever = max(self.worst_ever, lag)

    def as_dict(self) -> dict:
        lags = [lag for _, lag in self.samples]
        return {"now": lags[-1] if lags else 0.0, "worst_minute": max(lags, default=0.0),
                "worst_ever": self.worst_ever,
                "history": [round(lag * 1000, 1) for lag in lags]}
