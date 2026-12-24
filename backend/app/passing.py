"""Reading new files as they pass through on their way to Telegram.

Every file stored, however it comes (a browser, WebDAV, a link, a torrent),
goes through Storage in chunks, in order and not yet encrypted. What can be
learned there costs nothing; learned later, it has to be fetched back:

- an MP4 or MOV: when it was taken, box by box (see photodates.py);
- a photo: when and with what it was taken, its size, and its thumbnail, if
  there is room to keep all of it meanwhile (UPLOADS_KEPT);
- a song: its tags, length and cover (see music/tags.py).

Storage asks `watcher` for a reader by the file's name (Storage.watch), feeds
it each chunk, and saves what it learned once the file is stored. A reader
never fails an upload: whatever it can't tell is left to what reads stored
files, which are DateScanner, the music TagScanner and Storage.thumbnail.

The same goes for a stored file fetched whole again, for whatever reason (to
hash it, make its thumbnail, download it, rewrite its chunks): Storage.study
asks `stored_watcher` for a reader of what isn't known of it yet, so one read
does for everything. A new job that needs whole files should learn from them
here too, not in a read of its own.
"""
from __future__ import annotations

import asyncio
import logging
import os
import weakref
from typing import Coroutine

from . import thumbs
from .gallery import IMAGE_EXTENSIONS
from .music import tags
from .music.library import is_audio, needs_tags
from .photodates import MP4_EXTENSIONS, mp4_steps, needs_date, taken_at
from .storage import Learned, Storage

log = logging.getLogger("tgdrive.passing")

#: How much of a song over one chunk is kept to read its tags from: they are
#: at its start, cover included, or in some formats at its end.
SONG_HEAD = 8 * 1024 * 1024
SONG_TAIL = 4 * 1024 * 1024
#: How much is kept of photos over one chunk while they upload, all of them
#: together. Room for one of any size a thumbnail is made of (thumbs.SOURCE_MAX).
UPLOADS_KEPT = 64 * 1024 * 1024


def watcher(store: Storage, name: str) -> Passing | None:
    """What reads a new file called `name`, or None if there is nothing to learn."""
    ext = os.path.splitext(name)[1].lower()
    if ext in MP4_EXTENSIONS:
        return PassingVideo()
    if ext in IMAGE_EXTENSIONS:
        return UploadedPhoto(store, name)
    return PassingSong(store, name) if is_audio(name) else None


def stored_watcher(store: Storage, name: str, size: int, info: dict, wants_thumb: bool,
                   wants_photo: bool = False) -> Passing | None:
    """What reads a stored file for what isn't in its details (`info`) yet, or None."""
    ext = os.path.splitext(name)[1].lower()
    if ext in MP4_EXTENSIONS:
        return PassingVideo() if needs_date(info) else None
    if ext in IMAGE_EXTENSIONS or thumbs.can_generate(name, size):
        makes_thumb = wants_thumb and thumbs.can_generate(name, size)
        wants_photo = wants_photo and thumbs.can_generate(name, size)
        if not makes_thumb and not needs_date(info) and not wants_photo:
            return None
        photo = WholePhoto(store, name) if size <= thumbs.SOURCE_MAX else PassingPhoto(store, name)
        photo.makes_thumb, photo.wants_photo = makes_thumb, wants_photo
        return photo
    return PassingSong(store, name) if is_audio(name) and needs_tags(info) else None


class Passing:
    """Sees that chunks are taken once each and in order, and that nothing raises."""
    #: The photo itself is wanted too, for the faces in it (see vision/finding.py).
    wants_photo = False

    def __init__(self) -> None:
        self.passed = 0       # how much of the file has been seen
        self._lost = False    # a chunk was missed, or couldn't be read
        self._work: asyncio.Task[Learned | None] | None = None

    def feed(self, start: int, data: bytes, final: bool) -> None:
        """The file's bytes from `start` on. A chunk seen already (sent again) is let by."""
        if self._lost or start < self.passed:
            return
        if start > self.passed:   # an upload begun before a restart
            self._lost = True
            return
        self.passed += len(data)
        try:
            self.take(start, data, final)
        except Exception:
            log.warning("could not read a file being uploaded", exc_info=True)
            self._lost = True

    async def result(self) -> Learned | None:
        if self._lost or self._work is None:
            return None
        try:
            return await self._work
        except Exception:
            log.warning("could not read a file being uploaded", exc_info=True)
            return None

    def work(self, coro: Coroutine[None, None, Learned | None]) -> None:
        """Reads alongside the chunk's sending, for `result` to wait for."""
        self._work = asyncio.create_task(coro)

    def take(self, start: int, data: bytes, final: bool) -> None:
        raise NotImplementedError


class PassingVideo(Passing):
    """Steps through the boxes, keeping only what the next step has begun
    to see: at most photodates.MOOV_HEAD between chunks."""

    def __init__(self) -> None:
        super().__init__()
        self._steps = mp4_steps(1 << 62)   # the size may not be known yet
        self._want = next(self._steps)
        self._kept = b""                   # what has passed from _want's start on
        self._learned: Learned | None = None

    def take(self, start: int, data: bytes, final: bool) -> None:
        if self._learned is not None:
            return
        if self._kept:
            data, start = self._kept + data, start - len(self._kept)
            self._kept = b""
        end = start + len(data)
        try:
            while self._want[1] <= end or final:
                a, b = self._want
                self._want = self._steps.send(data[max(0, a - start):max(0, b - start)])
        except StopIteration as found:
            self._learned = Learned({**taken_at(found.value), "dated": 1})
            return
        self._kept = data[max(0, self._want[0] - start):]

    async def result(self) -> Learned | None:
        return None if self._lost else self._learned


class PassingPhoto(Passing):
    """Reads the first chunk, which for most photos is all of it."""
    makes_thumb = True

    def __init__(self, store: Storage, name: str):
        super().__init__()
        self.store, self.name = store, name

    def take(self, start: int, data: bytes, final: bool) -> None:
        if start == 0 and data:
            self.work(self._read(data, final))

    async def _read(self, data: bytes, whole: bool) -> Learned:
        info = await asyncio.to_thread(thumbs.describe, data)
        if whole or "taken" in info:
            info["dated"] = 1
        learned = Learned(info)
        if whole and thumbs.can_generate(self.name, len(data)):
            try:
                if self.makes_thumb:
                    learned.thumb = await self.store.make_thumbnail(data)
                if self.wants_photo:
                    learned.photo = await self.store.shrink_photo(data)
            except thumbs.BadImage:
                learned.unreadable = True
        return learned


class WholePhoto(PassingPhoto):
    """Keeps all of a photo, so one of several pieces gets its thumbnail too."""

    def __init__(self, store: Storage, name: str):
        super().__init__(store, name)
        self._kept = bytearray()

    def take(self, start: int, data: bytes, final: bool) -> None:
        self._kept += data
        if final:
            data, self._kept = bytes(self._kept), bytearray()
            self.work(self._read(data, True))


class UploadedPhoto(PassingPhoto):
    """Keeps all of a photo of several chunks while there is room for it, as
    many may upload at once, and a stalled one stays a while. With no room, or
    when it is too large for a thumbnail, its first chunk has to do."""
    #: Those there are, for what they keep. One whose upload is gone drops out by itself.
    _all: weakref.WeakSet[UploadedPhoto] = weakref.WeakSet()

    def __init__(self, store: Storage, name: str):
        super().__init__(store, name)
        self._kept = bytearray()
        self._keeps = thumbs.can_generate(name, 0)
        self.holds = 0   # bytes kept, until they are read
        self._all.add(self)

    def take(self, start: int, data: bytes, final: bool) -> None:
        super().take(start, data, final)   # its first chunk
        if not self._keeps or (start == 0 and final):
            return
        if (self.holds + len(data) > thumbs.SOURCE_MAX
                or sum(p.holds for p in self._all) + len(data) > UPLOADS_KEPT):
            self._keeps, self._kept, self.holds = False, bytearray(), 0
            return
        self._kept += data
        self.holds += len(data)
        if final:
            data, self._kept = bytes(self._kept), bytearray()
            self.work(self._read_all(self._work, data))

    async def _read_all(self, first: asyncio.Task[Learned | None] | None, data: bytes) -> Learned:
        try:
            if first is not None:
                await first
            return await self._read(data, True)
        finally:
            self.holds = 0


class PassingSong(Passing):
    """Keeps a song's start and end, and reads its tags from them once the
    last chunk is here. One that needs more is left to the music scan."""

    def __init__(self, store: Storage, name: str):
        super().__init__()
        self.store, self.name = store, name
        self._head = b""
        self._tail = b""

    def take(self, start: int, data: bytes, final: bool) -> None:
        if start == 0 and final:
            self._head = data   # all of it
        else:
            if len(self._head) < SONG_HEAD:
                self._head += data[:SONG_HEAD - len(self._head)]
            self._tail = (self._tail + data[-SONG_TAIL:])[-SONG_TAIL:]   # may reach into the chunk before
        if final and self.passed:
            self.work(self._read(self.passed))

    async def _read(self, size: int) -> Learned | None:
        head, tail = self._head, self._tail

        async def fetch(start: int, end: int) -> bytes:
            if end <= len(head):
                return head[start:end]
            at = size - len(tail)
            if start >= at:
                return tail[start - at:end - at]
            raise _NotKept

        try:
            fields, picture = await tags.read(fetch, size, self.name)
        except _NotKept:
            return None
        learned = Learned({**fields, "tags": 1})
        if picture:
            try:
                learned.thumb = await self.store.make_thumbnail(picture)
            except thumbs.BadImage:
                pass   # a cover Pillow can't read
        return learned


class _NotKept(Exception):
    """A song's tags are somewhere between what was kept of its start and end."""
