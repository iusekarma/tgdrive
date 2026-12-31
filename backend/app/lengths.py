"""Reading how long stored videos are, on the server, in the background.

The job is the music tag scanner's (see music/scan.py), with another read: an
MP4 or MOV says its length in its `mvhd` box, a few small reads away (see
photodates.py), and its picture's size in a track's `tkhd` box just after.
Any other video, or an MP4 that doesn't say both, is given to ffprobe if the
server has it. Songs' lengths come with their tags.

The size is what tells an upright video (the feed in Gallery keeps to those if
asked). One whose size couldn't be found gets `sized` set, so it isn't read
again for it.
"""
from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator

from . import crypto
from .music.scan import TagScanner
from .photodates import MP4_EXTENSIONS, mp4_length
from .storage import Drive, NotFound, Storage, StorageError
from .videosheets import FFmpegError, FFmpegStopped, ServerSheets, is_video

log = logging.getLogger("tgdrive.lengths")


class LengthScanner(TagScanner):
    """One job per drive reading videos' lengths; see TagScanner."""
    noun = "video"

    def __init__(self, store: Storage):
        super().__init__(store)
        #: Has ffprobe, and serves it files; None without ffmpeg.
        self.sheets: ServerSheets | None = None

    def missing(self, drive: Drive) -> list[str]:
        """The videos of no known length or size that can be read here, those in the trash left out."""
        videos = [e.id for e in self.store.files_under(drive) if is_video(e.name, e.size)
                  and (self.sheets is not None or _is_mp4(e.name))]
        return [i for i, info in self.store.infos(drive, videos).items() if needs_length(info)]

    async def read(self, drive: Drive, node_id: str, again: bool = False) -> str:
        store = self.store
        try:
            entry = store.stat(drive, node_id)
            if (entry.kind != "file" or not is_video(entry.name, entry.size)
                    or (not again and not needs_length(store.info(drive, node_id)))):
                return "skipped"
        except (NotFound, StorageError):
            return "skipped"

        async def fetch(start: int, end: int) -> bytes:
            return b"".join([piece async for piece in store.download(drive, node_id, start, end)])

        try:
            found: dict = {}
            if _is_mp4(entry.name):
                found = await mp4_length(fetch, entry.size)
            if not (found.get("duration") and found.get("width")) and self.sheets is not None:
                found = {**found, **await self._probe(drive, node_id, entry.size)}
        except crypto.BadKey:
            return "failed"
        except (NotFound, StorageError):
            return "skipped"   # deleted meanwhile
        if not found.get("width"):
            found["sized"] = 1
        try:
            known = store.info(drive, node_id)
            store.set_info(drive, node_id, {k: v for k, v in found.items()
                                            if k in ("duration", "sized") or not known.get(k)})
        except (NotFound, StorageError):
            return "skipped"
        store.on_change()
        return "done" if found.get("duration") else "failed"

    async def _probe(self, drive: Drive, node_id: str, size: int) -> dict:
        """What ffprobe says, or {}. Raises what kept the file from being read, if that was why."""
        trouble: Exception | None = None

        async def opener(a: int, b: int) -> AsyncIterator[bytes]:
            nonlocal trouble
            try:
                async for piece in self.store.download(drive, node_id, a, b):
                    yield piece
            except Exception as e:
                trouble = e
                raise

        try:
            with self.sheets.source.serve(size, opener) as url:
                duration, width, height = await self.sheets.ffmpeg.probe(url)
        except FFmpegError as e:
            if trouble is not None:
                raise trouble from None
            log.info("no length of video %s: %s%s", node_id, e, " (stopped)" if isinstance(e, FFmpegStopped) else "")
            return {}
        return {"duration": round(duration, 3), "width": width, "height": height}


def needs_length(info: dict) -> bool:
    """No length known, or no size and not looked for one yet."""
    return not info.get("duration") or not (info.get("width") or info.get("sized"))


def _is_mp4(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in MP4_EXTENSIONS
