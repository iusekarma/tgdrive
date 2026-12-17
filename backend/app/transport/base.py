from __future__ import annotations

import contextlib
from abc import ABC, abstractmethod
from contextvars import ContextVar
from dataclasses import dataclass
from typing import AsyncIterator, Callable, Iterator


@dataclass(frozen=True)
class BlobRef:
    """Where a blob lives. message_id is the durable reference; file_id is a
    per-bot handle that can be re-derived from the message."""
    chat_id: str
    message_id: int
    file_id: str


@dataclass(frozen=True)
class Wait:
    """A transport call failed and will be tried again after `seconds`.
    reason: 'rate_limited', 'unreachable' or 'server_error'."""
    reason: str
    seconds: float
    attempt: int   # the attempt that just failed, from 1
    attempts: int  # how many it makes before giving up
    error: str = ""   # what went wrong, for the debug panel: an exception or an HTTP status


#: Set by whoever awaits a transport call and wants to hear about its retries.
#: A context variable, so it reaches the transport without being passed down.
on_wait: ContextVar[Callable[[Wait], None] | None] = ContextVar("on_wait", default=None)


#: Also told of every wait, whoever awaits the call: the debug counters (traffic.py).
wait_watchers: list[Callable[[Wait], None]] = []

#: What the blob being sent is, for the debug panel: a small dict such as
#: {"kind": "chunk", "node": id, "idx": 3}. Set around a put with `labelled`.
put_label: ContextVar[dict | None] = ContextVar("put_label", default=None)


@contextlib.contextmanager
def labelled(**what) -> Iterator[None]:
    token = put_label.set(what)
    try:
        yield
    finally:
        put_label.reset(token)


def report_wait(wait: Wait) -> None:
    listener = on_wait.get()
    if listener is not None:
        listener(wait)
    for watch in wait_watchers:
        watch(wait)


class Transport(ABC):
    #: Largest blob that can be both stored and fetched back.
    max_blob_size: int
    #: Whether stream() fetches only the bytes asked for. When it doesn't,
    #: readers fetch whole blobs once and cut them up themselves.
    ranges: bool = False

    @abstractmethod
    async def put(self, data: bytes) -> BlobRef: ...

    @abstractmethod
    async def get(self, ref: BlobRef) -> bytes: ...

    async def stream(self, ref: BlobRef, start: int, end: int) -> AsyncIterator[bytes]:
        """Bytes [start, end) of the blob, in pieces as they arrive. This
        default fetches the whole blob; see `ranges`."""
        blob = await self.get(ref)
        yield blob[start:end]

    async def get_range(self, ref: BlobRef, start: int, end: int) -> bytes:
        return b"".join([piece async for piece in self.stream(ref, start, end)])

    @abstractmethod
    async def delete(self, ref: BlobRef) -> None: ...

    async def delete_many(self, refs: list[BlobRef]) -> None:
        """Delete every blob it can; a transport may batch these."""
        for ref in refs:
            await self.delete(ref)

    @abstractmethod
    async def put_snapshot(self, data: bytes) -> str:
        """Store the database snapshot where a fresh install can find it.
        Returns its id: what `snapshot_id()` gives until another replaces it."""

    @abstractmethod
    async def get_snapshot(self) -> bytes | None: ...

    @abstractmethod
    async def snapshot_id(self) -> str | None:
        """Which snapshot is stored now, or None if there is none. A server
        compares it with the id of the last one it stored, to see whether
        another server has stored one since."""

    async def close(self) -> None:
        pass
