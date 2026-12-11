"""What goes to and from Telegram, and out to browsers, counted for
TGDRIVE_DEBUG: how much a rewrite, or making a folder's previews or
thumbnails, really costs.

The transport is wrapped once at startup, so every read and send is counted:
in all, by the Telegram message it is of, and for the job running it, if any
(job_meter, set by a task such as a rewrite; tasks it starts count to it too).
A file's share is what was read of the messages its chunks are in (a pack
counts once, shared by its files), and what was served of it to browsers.
Counts only go up; a client takes them before and after, and subtracts.
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import AsyncIterator

from .transport import BlobRef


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


class Traffic:
    def __init__(self) -> None:
        self.total = Meter()
        self.by_message: dict[tuple[str, int], Meter] = {}
        self.served: dict[str, int] = {}   # node id -> bytes sent to browsers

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
        async with contextlib.aclosing(self._inner.stream(ref, start, end)) as pieces:
            async for piece in pieces:
                for m in meters:
                    m.down += len(piece)
                yield piece

    async def get_range(self, ref: BlobRef, start: int, end: int) -> bytes:
        return b"".join([piece async for piece in self.stream(ref, start, end)])

    async def get(self, ref: BlobRef) -> bytes:
        meters = self.traffic.meters(ref)
        data = await self._inner.get(ref)
        for m in meters:
            m.requests += 1
            m.down += len(data)
        return data

    async def put(self, data: bytes) -> BlobRef:
        ref = await self._inner.put(data)
        for m in self.traffic.meters(ref):
            m.up += len(data)
            m.sent += 1
        return ref

    async def put_snapshot(self, data: bytes) -> str:
        sid = await self._inner.put_snapshot(data)
        for m in self.traffic.meters(None):
            m.up += len(data)
            m.sent += 1
        return sid
