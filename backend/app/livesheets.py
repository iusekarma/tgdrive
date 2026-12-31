"""Video preview sheets made while the video passes through this server, so
nothing is fetched again for them: its old chunks being rewritten, a link
streamed straight to Telegram, or a torrent being stored from disk.

The frames are made in the order they come in the video, by the same ffmpeg
runs as videosheets.py. ffmpeg reads from the last WINDOW bytes to have
passed; asking for what hasn't come yet, it waits, and what passes waits for
it before anything it may still need is let go (`feed`). Where the frames are
is in the video's index, which may be at its end: that is fetched on its own
(`fetch`) once the start of the file is here, and kept.

This suits the containers in EXTENSIONS, whose index says where every frame
is. Seeking in the others (a transport stream) jumps all over the file. An
MP4 in fragments has no such index either, and shows itself by what it
fetches: over FETCH_MAX the video is given up. So is anything else that goes
wrong. A video given up is left to ServerSheets, as if none of this was here;
what the file passed through for never fails because of it.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import logging
import os
import time
from collections import deque
from typing import AsyncIterator, Awaitable, Callable

from PIL import Image

from .storage import Drive, Storage
from .videosheets import (BLOCK, COLUMNS, MISSES, PER_PART, THUMB_SIDE, THUMBNAIL, FFmpeg, FFmpegError, Opener, ServerSheets,
                          _png, _read_file, frame_place, frame_time, is_video, larger, level_frames, new_plan,
                          sheet_levels, split, thumb_time)

log = logging.getLogger("tgdrive.livesheets")

EXTENSIONS = {".mp4", ".m4v", ".mov", ".3gp", ".mkv", ".webm", ".avi"}
WINDOW = 32 * 1024 * 1024      # what is kept of what has passed
BACK = 8 * 1024 * 1024         # how far before the furthest read a frame may still need
START = 8 * 1024 * 1024        # how much of the file is here before ffmpeg begins
CACHE = 32 * 1024 * 1024       # blocks ffmpeg has read, the index among them
FETCH_MAX = 48 * 1024 * 1024   # most that is fetched out of turn, index included
FETCHES = 20                   # and in how many reads
HEAD = 2 * 1024 * 1024         # the start of the file, which every ffmpeg run reads again
#: Seconds a file passing may be held up for its frames, all together.
PATIENCE = 60.0
#: What all videos being made this way may hold in memory; one more isn't.
MEMORY = 256 * 1024 * 1024
#: Larger frames of one video, kept until it is stored to be looked at (see vision/sharp.py).
FRAMES_KEPT = 16 * 1024 * 1024


class _TooFar(ConnectionError):
    """Too much of the video would have to be fetched. (Source takes it for ffmpeg hanging up.)"""


class Live:
    """One video on its way through. Neither `feed` nor `close` raises."""

    def __init__(self, owner: LiveSheets, size: int, fetch: Opener | None, patience: float, path: str | None = None):
        self.owner, self.size, self.fetch, self.patience, self.path = owner, size, fetch, patience, path
        self.small = size <= WINDOW   # all of it is kept, and made once it is all here
        self.memory = CACHE if path else size if self.small else WINDOW + CACHE
        #: The levels whose frames are to be kept larger too, and their longest side.
        self.larger = (0, 0, False)
        self.received = 0
        self._low = 0             # the first byte still kept
        self._pieces: deque[tuple[int, bytes]] = deque()
        self._head = bytearray()
        self._wanted = 0          # the furthest ffmpeg has got
        self._indexing = True     # until the first frame: what it jumps to ahead is the index
        self._starved = False     # ffmpeg is waiting for what hasn't passed yet
        self._ended = False       # nothing more will pass
        self._fetched = self._fetches = 0
        self._too_far = False
        self._changed = asyncio.Event()
        self._task: asyncio.Task[dict | None] | None = None
        self.settled = False      # its outcome is being waited for: `close` leaves it alone
        self.over = False
        if path is not None:
            self._start()

    # --- what passes ------------------------------------------------------

    async def feed(self, start: int, data: bytes) -> None:
        """The file's bytes from `start` on; those seen already are let by.
        Returns once there is room for them."""
        if self.over or self.path is not None:
            return
        if start < self.received:
            data, start = data[self.received - start:], self.received
        if not data:
            return
        if start > self.received:   # some didn't pass here; if a frame is there, it is fetched
            self._pieces.clear()
            self._low = self.received = start
        window = max(WINDOW, len(data) + BACK)
        while (not self.over and self.patience > 0
               and self.received + len(data) - window > max(0, self._wanted - BACK)):
            before = time.monotonic()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._changed.wait(), self.patience)
            self.patience -= time.monotonic() - before
        if self.over:
            return
        if start == len(self._head) < HEAD:
            self._head += data[:HEAD - start]
        self._pieces.append((start, data))
        self.received += len(data)
        while self.received - (self._pieces[0][0] + len(self._pieces[0][1])) >= window:
            self._pieces.popleft()
        self._low = self._pieces[0][0]
        if self._task is None and self.received >= min(self.size, self.size if self.small else START):
            self._start()
        self._notify()

    async def through(self, start: int, pieces: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        """`pieces` of the file from `start` on, seen as they go by."""
        async for piece in pieces:
            await self.feed(start, piece)
            start += len(piece)
            yield piece

    def close(self) -> None:
        """What it passed through for is over, or was cut short."""
        if not self.settled:
            self._drop()

    def _drop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._finish()

    def _finish(self) -> None:
        self.over = True
        self._pieces.clear()
        self.owner._gone(self)
        self._notify()

    def _notify(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    # --- what ffmpeg reads ------------------------------------------------

    async def _open(self, start: int, end: int) -> AsyncIterator[bytes]:
        pos = start
        while pos < end:
            if self._low <= pos < self.received:
                piece = self._kept(pos, min(end, pos + BLOCK))
                self._want(pos + len(piece))
                pos += len(piece)
                yield piece
            elif pos < len(self._head):
                piece = bytes(self._head[pos:end])
                pos += len(piece)
                yield piece
            elif pos < self._low or self._ended or (self._indexing and pos > self.received):
                stop = min(end, self._low) if pos < self._low else end
                async for piece in self._out_of_turn(pos, stop):
                    pos += len(piece)
                    yield piece
            else:
                self._want(pos)
                self._starved = True
                try:
                    await self._changed.wait()
                finally:
                    self._starved = False

    def _want(self, pos: int) -> None:
        if pos > self._wanted:
            self._wanted = pos
            self._notify()

    def _kept(self, start: int, end: int) -> bytes:
        for at, data in self._pieces:
            if at <= start < at + len(data):
                return data[start - at:end - at]
        raise _TooFar()   # not reached: the pieces kept have no gaps

    async def _out_of_turn(self, start: int, end: int) -> AsyncIterator[bytes]:
        self._fetches += 1
        if self.fetch is None or self._fetches > FETCHES:
            self._too_far = True
            raise _TooFar()
        got = 0
        async with contextlib.aclosing(self.fetch(start, end)) as pieces:
            async for piece in pieces:
                got += len(piece)
                self._fetched += len(piece)
                if self._fetched > FETCH_MAX:
                    self._too_far = True
                    raise _TooFar()
                yield piece
        if got != end - start:
            raise OSError("the file is shorter than recorded")

    # --- making -----------------------------------------------------------

    def _start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> dict | None:
        try:
            # Those all here never wait for more, so they can take turns.
            async with self.owner.turns if self.small and not self.path else contextlib.nullcontext():
                return await self._make()
        except Exception as e:
            log.info("a video's preview isn't made as it passes: %s", str(e) or type(e).__name__)
            return None
        finally:
            self._finish()

    async def _make(self) -> dict:
        ffmpeg = copy.copy(self.owner.sheets.ffmpeg)
        ffmpeg.waiting = lambda: self._starved
        path = self.path
        opener: Opener = self._open if path is None else lambda a, b: _read_file(path, a, b)
        with self.owner.sheets.source.serve(self.size, opener, CACHE) as url:
            duration, width, height = await ffmpeg.probe(url)
            plan = {**new_plan(duration, width, height), "keyframes": True}
            base, w, h = plan["base"], plan["w"], plan["h"]
            plan["levels"] = sheet_levels(base, plan["span"])
            scale = THUMB_SIDE / max(w, h)
            thumb_size = max(1, round(w * scale)), max(1, round(h * scale))
            sheets: dict[tuple[int, int], Image.Image] = {}
            spots = [(thumb_time(plan["span"]), THUMBNAIL, 0)]
            for level in range(plan["levels"]):
                count = level_frames(base, level)
                for part in range(-(-count // PER_PART)):
                    n = min(PER_PART, count - part * PER_PART)
                    sheets[level, part] = Image.new("RGB", (COLUMNS * w, -(-n // COLUMNS) * h))
                spots += [(frame_time(plan, level, m), level, m) for m in range(count)]
            thumb: Image.Image | None = None
            held: Image.Image | None = None   # the last frame had, standing in for one that can't be
            missed = 0
            levels, side, pictured = self.larger   # `pictured`: the thumbnail's frame is looked at too
            levels, big = min(levels, plan["levels"]), larger(width, height, side) if side else (w, h)
            frames: list[tuple[int, int, float, bytes]] = []
            kept = 0
            for at, level, m in sorted(spots):
                size = big if (pictured if level < 0 else level < levels) else (w, h) if level >= 0 else thumb_size
                try:
                    # The first frame exactly: the keyframe before it is the black start.
                    im = await ffmpeg.frame(url, at, *size, level >= 0 and frame_place(base, level, m) == 0)
                except FFmpegError:
                    if self._too_far:
                        raise FFmpegError("too much of it would have to be fetched") from None
                    if level < 0:
                        continue
                    missed += 1
                    if held is None or missed >= MISSES:
                        raise
                    im = held
                else:
                    if pictured if level < 0 else level < levels:
                        im, picture = await asyncio.to_thread(split, im, *(thumb_size if level < 0 else (w, h)))
                        kept += len(picture)
                        frames.append((level, m, at, picture))
                        if kept > FRAMES_KEPT:   # some would say less than the whole preview
                            levels, pictured, frames = 0, False, []
                    if level < 0:
                        thumb = im
                        continue
                    missed, held = 0, im
                self._indexing = False
                i = m % PER_PART
                sheets[level, m // PER_PART].paste(im, ((i % COLUMNS) * w, (i // COLUMNS) * h))
        return {"plan": plan, "thumb": thumb, "sheets": sheets, "frames": frames,
                "info": {"width": width, "height": height, "duration": round(duration, 3)}}

    async def result(self) -> dict | None:
        self._ended = True   # what never passed is fetched, not waited for
        self._notify()
        return await self._task if self._task is not None else None


class LiveSheets:
    """Those being made, and saving what comes of them."""

    def __init__(self, store: Storage, sheets: ServerSheets):
        self.store, self.sheets = store, sheets
        self.turns = asyncio.Semaphore(2)
        self._lives: set[Live] = set()
        self._tasks: dict[asyncio.Task, tuple[str, str, bool]] = {}   # each `settle`: drive, file, whether a new one
        sheets.coming = self.coming

    def start(self, name: str, size: int, fetch: Opener | None, patience: float = PATIENCE,
              drive: Drive | None = None) -> Live | None:
        """For a video about to pass; None for any other file, or when it has
        to be left to ServerSheets. `fetch(start, end)` reads a part of it out
        of turn. `drive`: where it goes, for its frames to be looked at too if that is on there. Whoever has it calls `keep` or `settle` once the file is
        stored, and `close` in any case."""
        if os.path.splitext(name)[1].lower() not in EXTENSIONS:
            return None
        return self._add(name, size, lambda: Live(self, size, fetch, patience), drive)

    def from_disk(self, name: str, size: int, path: str, drive: Drive | None = None) -> Live | None:
        """The same for one all at `path`, which stays there until it is closed."""
        return self._add(name, size, lambda: Live(self, size, None, 0, path), drive)

    def _add(self, name: str, size: int, make: Callable[[], Live], drive: Drive | None) -> Live | None:
        if not self.sheets.auto or not is_video(name, size) or self.store.thumb_dir is None:
            return None
        cost = CACHE + (WINDOW if size > WINDOW else 0)
        room = MEMORY - sum(live.memory for live in self._lives) - min(size, cost)
        if room < 0:
            return None
        live = make()
        if drive is not None and self.sheets.sharp is not None and room >= FRAMES_KEPT:
            live.larger = self.sheets.sharp.wanted(drive)
            live.memory += FRAMES_KEPT if live.larger[0] else 0
        self._lives.add(live)
        return live

    def _gone(self, live: Live) -> None:
        self._lives.discard(live)

    async def keep(self, live: Live, drive: Drive, node_id: str, within: float | None = None) -> bool:
        """Waits for the previews (at most `within` seconds) and saves them
        with the file, now stored. Whether it has any. Doesn't raise."""
        live.settled = True
        if live.path is None:   # by now it can be read from where it is stored
            live.fetch = lambda a, b: self.store.peek(drive, node_id, a, b)
        try:
            made = await asyncio.wait_for(live.result(), within)
            if made is not None:
                await self._save(drive, node_id, made)
        except asyncio.TimeoutError:
            log.info("the preview of video %s takes too long to wait for", node_id)
        except Exception:
            log.warning("could not save the preview of video %s", node_id, exc_info=True)
        finally:
            live._drop()
        return self.store.has_sheet(node_id)

    def settle(self, live: Live, drive: Drive, node_id: str, otherwise: bool = False) -> None:
        """`keep` in the background. `otherwise`: a new file, which gets its
        previews as any other upload does if there are none."""
        live.settled = True

        async def run():
            if not await self.keep(live, drive, node_id) and otherwise:
                with contextlib.suppress(Exception):   # deleted meanwhile
                    self.sheets.after_upload(drive, self.store.stat(drive, node_id))
        task = asyncio.create_task(run())
        self._tasks[task] = (drive.id, node_id, otherwise)
        task.add_done_callback(lambda task: self._tasks.pop(task, None))

    async def rewritten(self, drive: Drive, within: float) -> None:
        """Waits for the previews of the drive's videos whose rewrite has read
        them to the end, at most `within` seconds."""
        await self._over([t for t, (drive_id, _, new) in self._tasks.items() if drive_id == drive.id and not new],
                         within)

    def coming(self, node_id: str) -> Awaitable[None] | None:
        """For ServerSheets, asked for a video that has passed whole: waits
        until its previews are saved or given up. None if there are none to wait for."""
        tasks = [t for t, (_, of, _) in self._tasks.items() if of == node_id]
        return self._over(tasks) if tasks else None

    @staticmethod
    async def _over(tasks: list[asyncio.Task], within: float | None = None) -> None:
        if tasks:
            await asyncio.wait(tasks, timeout=within)   # stopping this doesn't stop them

    async def _save(self, drive: Drive, node_id: str, made: dict) -> None:
        store = self.store
        if store.has_sheet(node_id) or self.sheets.working(node_id):
            return   # a browser was first, or asked for them meanwhile
        if made["frames"] and self.sheets.sharp is not None:
            feed = self.sheets.sharp.feed(drive, node_id)   # before the preview is there to be looked at instead
            if feed is not None:
                try:
                    await self._save_thumbnail(drive, node_id, made)   # it is looked at with them
                    for frame in made["frames"]:
                        await feed.send(*frame)
                    feed.done()
                finally:
                    feed.close()
        known = store.info(drive, node_id)
        learned = {k: v for k, v in made["info"].items() if not known.get(k)}
        if learned:
            store.set_info(drive, node_id, learned)
        await self._save_thumbnail(drive, node_id, made)
        for (level, part), sheet in made["sheets"].items():
            await store.set_sheet(drive, node_id, level, part, _png(sheet))
        store.set_info(drive, node_id, {"sheets": made["plan"]})
        self.sheets.on_made(drive)
        store.on_change()

    async def _save_thumbnail(self, drive: Drive, node_id: str, made: dict) -> None:
        if made["thumb"] is not None and not self.store.has_thumbnail(node_id):
            await self.store.set_thumbnail(drive, node_id, _png(made["thumb"]))

    async def stop(self) -> None:
        for live in list(self._lives):
            live._drop()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
