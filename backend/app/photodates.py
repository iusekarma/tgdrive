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
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Awaitable, Callable

from . import crypto, thumbs
from .gallery import media_kind
from .music.scan import TagScanner
from .storage import Drive, NotFound, StorageError

HEAD = 256 * 1024
WHOLE_MAX = 32 * 1024 * 1024
MP4_EXTENSIONS = {".mp4", ".m4v", ".mov", ".3gp"}
#: How much of `moov` is read to find `mvhd`, which comes first in it.
MOOV_HEAD = 64 * 1024
#: Seconds from 1904-01-01 (MP4's epoch) to 1970-01-01.
MP4_EPOCH = 2_082_844_800
#: No camera made videos before this: an earlier time is a zero or junk.
EARLIEST = 315_532_800   # 1980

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
        created = await mp4_created(fetch, size)
        if created is not None:
            return {"taken": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(created))}
    return {}


async def mp4_created(fetch: Fetch, size: int) -> int | None:
    """The movie's creation time (Unix seconds, UTC), or None."""
    pos = 0
    for _ in range(64):   # top-level boxes are few; more is a broken file
        if pos + 8 > size:
            return None
        head = await fetch(pos, min(pos + 16, size))
        box, kind, header = int.from_bytes(head[:4], "big"), head[4:8], 8
        if box == 1 and len(head) >= 16:
            box, header = int.from_bytes(head[8:16], "big"), 16
        elif box == 0:
            box = size - pos
        if box < header:
            return None
        if kind == b"moov":
            return _mvhd_created(await fetch(pos + header, min(pos + box, pos + header + MOOV_HEAD, size)))
        pos += box
    return None


def _mvhd_created(moov: bytes) -> int | None:
    pos = 0
    while pos + 8 <= len(moov):
        box, kind = int.from_bytes(moov[pos:pos + 4], "big"), moov[pos + 4:pos + 8]
        if kind == b"mvhd":
            body = moov[pos + 8:pos + box]
            if len(body) < 12:
                return None
            created = int.from_bytes(body[4:12] if body[0] == 1 else body[4:8], "big") - MP4_EPOCH
            return created if created >= EARLIEST else None
        if box < 8:
            return None
        pos += box
    return None


def needs_date(info: dict) -> bool:
    return not info.get("taken") and not info.get("dated")


class DateScanner(TagScanner):
    """One job per drive reading photos' and videos' dates; see TagScanner."""
    noun = "file"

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
