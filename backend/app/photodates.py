"""Reading when photos and videos were taken, on the server, in the background.

The job is the music tag scanner's (see music/scan.py), with another read:

- A photo's EXIF date, with `thumbs.describe`. A JPEG keeps it at the very
  start, so the first 256 KB is read first; other images (HEIC, PNG, WebP)
  may keep it anywhere, so one with no date there is read whole, up to
  32 MB.
- An MP4 or MOV video's creation time, from its `mvhd` box: the top-level
  boxes are stepped through by their headers until `moov`, whose start is
  read. That time is UTC; it is kept as the time taken, as a photo's is.

Either way the file's details get `dated` set, so one with no date in it
isn't read again; its date stays its own last-modified time or upload time.

A new file is read as it passes through on its way to Telegram
(see passing.py), which fetches nothing. What that can't tell (an upload resumed
after a restart, a photo not kept whole with no date in its first chunk) is left to
the job (after_upload): a file from a browser or WebDAV AFTER_UPLOAD seconds
after it is stored, as a browser sends a JPEG's date itself by then; one the
server fetched, at once.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Awaitable, Callable, Generator

from . import crypto, thumbs
from .gallery import media_kind
from .music.scan import TagScanner
from .storage import Drive, Entry, NotFound, Storage, StorageError

HEAD = 256 * 1024
WHOLE_MAX = 32 * 1024 * 1024
MP4_EXTENSIONS = {".mp4", ".m4v", ".mov", ".3gp"}
#: How much of `moov` is read to find `mvhd`, which comes first in it.
MOOV_HEAD = 64 * 1024
#: Seconds from 1904-01-01 (MP4's epoch) to 1970-01-01.
MP4_EPOCH = 2_082_844_800
#: No camera made videos before this: an earlier time is a zero or junk.
EARLIEST = 315_532_800   # 1980

#: Seconds a new file is left for the browser that sent it to say when it was taken.
AFTER_UPLOAD = 30.0

Fetch = Callable[[int, int], Awaitable[bytes]]


async def read_date(fetch: Fetch, size: int, name: str) -> dict:
    """What can be found of when and with what it was taken: {"taken": ...,
    and for a photo its width, height and camera}, or {}."""
    kind = media_kind(name, size)
    if kind == "image":
        found = await asyncio.to_thread(thumbs.describe, await fetch(0, min(size, HEAD)))
        if "taken" not in found and HEAD < size <= WHOLE_MAX:
            found = await asyncio.to_thread(thumbs.describe, await fetch(0, size)) or found
        return found
    if kind == "video" and os.path.splitext(name)[1].lower() in MP4_EXTENSIONS:
        return taken_at(await mp4_created(fetch, size))
    return {}


def taken_at(created: int | None) -> dict:
    return {} if created is None else {"taken": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(created))}


async def mp4_created(fetch: Fetch, size: int) -> int | None:
    """The movie's creation time (Unix seconds, UTC), or None."""
    return await _follow(mp4_steps(size), fetch)


async def mp4_duration(fetch: Fetch, size: int) -> float | None:
    """How long the movie is, in seconds, or None where its header doesn't say (a fragmented one)."""
    return _mvhd_duration(await _follow(_mvhd_steps(size), fetch))


async def _follow(steps: Generator, fetch: Fetch):
    """Gives `steps` each range it asks for, and returns what it comes to."""
    try:
        want = next(steps)
        while True:
            want = steps.send(await fetch(*want))
    except StopIteration as found:
        return found.value


def mp4_steps(size: int) -> Generator[tuple[int, int], bytes, int | None]:
    """The reading itself: yields each range it needs, is sent its bytes
    (fewer if the file ends first) and returns the creation time or None.
    Each range starts after the one before it did, and is at most MOOV_HEAD long."""
    return _mvhd_created((yield from _mvhd_steps(size)))


def _mvhd_steps(size: int) -> Generator[tuple[int, int], bytes, bytes | None]:
    """mp4_steps, returning what is in the `mvhd` box."""
    pos = 0
    for _ in range(64):   # top-level boxes are few; more is a broken file
        if pos + 8 > size:
            return None
        head = yield pos, min(pos + 16, size)
        if len(head) < 8:
            return None
        box, kind, header = int.from_bytes(head[:4], "big"), head[4:8], 8
        if box == 1 and len(head) >= 16:
            box, header = int.from_bytes(head[8:16], "big"), 16
        elif box == 0:
            box = size - pos
        if box < header:
            return None
        if kind == b"moov":
            return _mvhd((yield pos + header, min(pos + box, pos + header + MOOV_HEAD, size)))
        pos += box
    return None


def _mvhd(moov: bytes) -> bytes | None:
    pos = 0
    while pos + 8 <= len(moov):
        box, kind = int.from_bytes(moov[pos:pos + 4], "big"), moov[pos + 4:pos + 8]
        if kind == b"mvhd":
            return moov[pos + 8:pos + box]
        if box < 8:
            return None
        pos += box
    return None


def _mvhd_created(body: bytes | None) -> int | None:
    if body is None or len(body) < 12:
        return None
    created = int.from_bytes(body[4:12] if body[0] == 1 else body[4:8], "big") - MP4_EPOCH
    return created if created >= EARLIEST else None


def _mvhd_duration(body: bytes | None) -> float | None:
    if body is None or len(body) < 20:
        return None
    scale, length = (body[20:24], body[24:32]) if body[0] == 1 else (body[12:16], body[16:20])
    if len(length) < (8 if body[0] == 1 else 4) or length == b"\xff" * len(length):   # all ones: not known
        return None
    per_second = int.from_bytes(scale, "big")
    return (int.from_bytes(length, "big") / per_second or None) if per_second else None


def needs_date(info: dict) -> bool:
    return not info.get("taken") and not info.get("dated")


class DateScanner(TagScanner):
    """One job per drive reading photos' and videos' dates; see TagScanner."""
    noun = "file"

    def __init__(self, store: Storage):
        super().__init__(store)
        self._waiting: dict[str, tuple[str, asyncio.TimerHandle]] = {}   # node id -> (drive id, timer)

    def after_upload(self, drive: Drive, entry: Entry, delay: float | None = None) -> None:
        """A file has just been stored: a photo or video is read `delay`
        seconds from now (AFTER_UPLOAD unless given), if it has no date by then."""
        if (entry.kind != "file" or media_kind(entry.name, entry.size) is None
                or not needs_date(self.store.info(drive, entry.id))):
            return
        old = self._waiting.pop(entry.id, None)
        if old is not None:
            old[1].cancel()
        timer = asyncio.get_running_loop().call_later(
            AFTER_UPLOAD if delay is None else delay, self._due, drive, entry.id)
        self._waiting[entry.id] = (drive.id, timer)

    def _due(self, drive: Drive, node_id: str) -> None:
        self._waiting.pop(node_id, None)
        try:
            if not needs_date(self.store.info(drive, node_id)):
                return
        except (NotFound, StorageError):
            return   # deleted meanwhile
        self.add(drive, [node_id])
        job = self.jobs[drive.id]
        if job.paused and job.error:
            self.resume(drive)   # stopped by Telegram, not by the user, and Telegram just took a file

    def cancel(self, drive: Drive | str) -> None:
        drive_id = drive if isinstance(drive, str) else drive.id
        for node_id, (owner, timer) in list(self._waiting.items()):
            if owner == drive_id:
                timer.cancel()
                del self._waiting[node_id]
        super().cancel(drive)

    async def stop(self) -> None:
        for _, timer in self._waiting.values():
            timer.cancel()
        self._waiting.clear()
        await super().stop()

    async def read(self, drive: Drive, node_id: str, again: bool = False) -> str:
        store = self.store
        try:
            entry = store.stat(drive, node_id)
            if (entry.kind != "file" or media_kind(entry.name, entry.size) is None
                    or (not again and not needs_date(store.info(drive, node_id)))):
                return "skipped"
        except (NotFound, StorageError):
            return "skipped"

        async def fetch(start: int, end: int) -> bytes:
            return b"".join([piece async for piece in store.download(drive, node_id, start, end)])

        try:
            fields = await read_date(fetch, entry.size, entry.name)
        except crypto.BadKey:
            return "failed"
        except (NotFound, StorageError):
            return "skipped"   # deleted meanwhile
        try:
            store.set_info(drive, node_id, {**fields, "dated": 1})
        except (NotFound, StorageError):
            return "skipped"
        store.on_change()
        return "done"
