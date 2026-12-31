"""Video preview sheets made on the server with ffmpeg (TGDRIVE_FFMPEG), for
videos a browser can't make them of: a codec or container it can't play, a
transport stream, or no tab open at all.

They are the sheets a browser makes (frontend/src/sheets.ts): the plan
(base, levels, span, w, h) is worked out the same way and stored in the same
place, so browsers show them, and could go on from them, without telling
them apart.

ffmpeg reads the file over HTTP from a server of this process on 127.0.0.1
(Source), which serves the plaintext from Storage.download by ranges: a seek
fetches only what it covers from Telegram, as a browser's would. What was
read is kept in memory for the run (BLOCK_CACHE), so the index each ffmpeg
run reads again comes from Telegram once. There is one ffmpeg run per frame,
at the keyframe at or before its moment (or exactly there, when asked).

ffmpeg parses whatever was uploaded, so it is kept on a short lead: only the
container formats in FORMATS are opened (no playlists, which could point
anywhere), only over http and tcp, a few runs at a time, at a lower priority,
for at most RUN_SECONDS. Frames of a video read from Telegram, where nearly all
of the time is spent waiting, are taken FRAMES_AT_ONCE at a time.

Jobs come from two places. After an upload (after_upload), a video that
still has no sheet AFTER_UPLOAD seconds later gets FIRST_LEVELS levels: by
then a browser that had the file has made its own from its local copy, or
says it is still to (claim), which puts the job off for as long as it keeps
saying so. After
a torrent, or a link downloaded to disk (after_import), the job is given the
downloaded file itself, and makes every level from it at once, reading
nothing back from Telegram; the file is deleted when the job ends, or sooner
if a download needs the room (make_room). And
browsers ask (ask), for videos they can't make sheets of themselves, or to
have the server do the work. The queue lives in memory and holds the keys
of the drives it has work in until that work is done, like a rewrite does;
a restart forgets it.

A video ffmpeg has all it needs of and still can't make a preview or
thumbnail of is marked so in the database (Storage.mark_unmakeable), and
left out when many are asked for. One that failed because Telegram did, or
because it took too long, isn't.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import secrets
import shutil
import signal
import socket
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from io import BytesIO
from typing import TYPE_CHECKING, AsyncIterator, Awaitable, Callable

from PIL import Image

from .storage import Drive, Entry, Storage

if TYPE_CHECKING:
    from .vision.sharp import SharpFrames

log = logging.getLogger("tgdrive.videosheets")

# --- the layout, as frontend/src/sheets.ts has it ------------------------------

FRAME_SIDE = 240     # longest side of one frame, in pixels
COLUMNS = 4
PER_PART = 16        # frames in one part of a level
GAP = 15             # seconds between frames that are close enough
LAST_LEVEL = 4
SHORT = 30           # videos shorter than this get 8 frames, not 16, and no more
MISSES = 3           # frames missed in a row, after some came, before giving up
FIRST_LEVELS = 2     # what a video gets without being opened
FRAMES_AT_ONCE = 3   # ffmpeg runs at once for a video read from Telegram; one read from disk gets one
THUMBNAIL = -1       # stands for the level of the frame the thumbnail is of, where frames are looked at
THUMB_SIDE = 320     # as thumbs.SIZE
STILL_SIDE = 4096    # longest side of one frame taken whole (ServerSheets.still)


def sheet_levels(base: int, span: float) -> int:
    """How many levels a video of this length gets."""
    level = 0
    while level < LAST_LEVEL and span / (base * 2 ** level) > GAP:
        level += 1
    return 1 if base < 16 else level + 1


def level_frames(base: int, level: int) -> int:
    return base if level == 0 else base * 2 ** (level - 1)


def frames_made(plan: dict) -> int:
    """How many frames a video has, by its details' `sheets` (perhaps empty)."""
    levels = plan.get("levels", 0)
    return plan["base"] * 2 ** (levels - 1) if levels > 0 else 0


def frame_place(base: int, level: int, m: int) -> float:
    """How far into the video (0 to 1) frame m of a level is."""
    return m / base if level == 0 else (2 * m + 1) / (base * 2 ** level)


def frame_time(plan: dict, level: int, m: int) -> float:
    """When that is, in seconds. The very first frame is a moment in, past a black first frame."""
    place = frame_place(plan["base"], level, m)
    return min(2, plan["span"] / (4 * plan["base"])) if place == 0 else place * plan["span"]


def nearest_frame(plan: dict, at: float) -> tuple[float, bool]:
    """Of the frames a video's sheets have, the one at about `at` seconds: when
    it is, precisely, and whether it is the frame then, not the keyframe before."""
    frames = [(frame_time(plan, level, m), frame_place(plan["base"], level, m) == 0)
              for level in range(plan["levels"]) for m in range(level_frames(plan["base"], level))]
    if not frames:
        return at, False
    time_, first = min(frames, key=lambda f: abs(f[0] - at))
    return time_, first or not plan.get("keyframes")


def new_plan(duration: float, width: int, height: int) -> dict:
    scale = FRAME_SIDE / max(width, height)
    return {
        "base": 8 if duration < SHORT else 16,
        "levels": 0,
        "span": round(duration, 3),
        "w": max(1, round(width * scale)),
        "h": max(1, round(height * scale)),
    }


def thumb_time(duration: float) -> float:
    """As frameTime in frontend/src/frames.ts."""
    return min(max(duration * 0.1, 3), 180, duration / 2)


VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".ogv", ".m2ts", ".mts", ".ts",
                    ".avi", ".wmv", ".flv", ".mpg", ".mpeg", ".3gp"}
TS_TEXT_MAX = 1024 * 1024   # a smaller .ts is TypeScript, as format.ts has it


def is_video(name: str, size: int) -> bool:
    ext = os.path.splitext(name)[1].lower()
    if ext == ".ts":
        return size > TS_TEXT_MAX
    return ext in VIDEO_EXTENSIONS and size > 0


# --- serving a file to ffmpeg ---------------------------------------------------

BLOCK = 256 * 1024
BLOCK_CACHE = 64 * 1024 * 1024   # per file being served
SEND_AHEAD = 64 * 1024           # what may be on its way to ffmpeg before it reads it

Opener = Callable[[int, int], AsyncIterator[bytes]]


class _Served:
    """One file, and the blocks of it read so far (the least recently used go first)."""

    def __init__(self, size: int, opener: Opener, room: int | None = None):
        self.size = size
        self.room = room   # BLOCK_CACHE unless given
        self.opener = opener
        self.blocks: OrderedDict[int, bytes] = OrderedDict()
        self.total = 0

    def _keep(self, n: int, block: bytes) -> None:
        old = self.blocks.pop(n, None)
        if old is not None:
            self.total -= len(old)
        self.blocks[n] = block
        self.total += len(block)
        while self.total > (BLOCK_CACHE if self.room is None else self.room):
            _, gone = self.blocks.popitem(last=False)
            self.total -= len(gone)

    async def read(self, start: int, end: int) -> AsyncIterator[bytes]:
        """Bytes [start, end): kept blocks from memory, the rest read from
        the opener in one go up to the next block kept, and kept."""
        pos = start
        while pos < end:
            n = pos // BLOCK
            block = self.blocks.get(n)
            if block is not None:
                self.blocks.move_to_end(n)
                at = n * BLOCK
                yield block[pos - at:end - at]
                pos = min(at + len(block), end)
                continue
            last, final = n, (end - 1) // BLOCK
            while last < final and last + 1 not in self.blocks:
                last += 1
            a, b = n * BLOCK, min((last + 1) * BLOCK, self.size)
            at = a
            buf = bytearray()
            async with contextlib.aclosing(self.opener(a, b)) as pieces:
                async for piece in pieces:
                    buf += piece
                    while len(buf) >= BLOCK or (buf and at + len(buf) >= b):
                        take = min(BLOCK, len(buf))
                        block = bytes(buf[:take])
                        del buf[:take]
                        self._keep(at // BLOCK, block)
                        if at + take > pos and pos < end:
                            yield block[pos - at:min(end, at + take) - at]
                            pos = min(end, at + take)
                        at += take
            if at < b:
                raise OSError("the file is shorter than recorded")


class Source:
    """A small HTTP server on 127.0.0.1, on a port of its own, serving files
    by range to ffmpeg. Each file is at a random path for as long as `serve`
    lasts; anything else is a 404."""

    def __init__(self) -> None:
        self._server: asyncio.Server | None = None
        self._files: dict[str, _Served] = {}
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 5)

    @contextlib.contextmanager
    def serve(self, size: int, opener: Opener, room: int | None = None):
        token = secrets.token_urlsafe(24)
        self._files[token] = _Served(size, opener, room)
        try:
            yield f"http://127.0.0.1:{self.port}/{token}"
        finally:
            del self._files[token]

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            lines = head.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                name, _, value = line.partition(":")
                headers[name.strip().lower()] = value.strip()
            served = self._files.get(path.lstrip("/"))
            if served is None or method not in ("GET", "HEAD"):
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            size = served.size
            start, end, status, extra = 0, size, "200 OK", ""
            m = re.fullmatch(r"bytes=(\d+)-(\d*)", headers.get("range", ""))
            if m:
                start = int(m.group(1))
                end = min(int(m.group(2)) + 1, size) if m.group(2) else size
                if start >= size or start >= end:
                    writer.write(f"HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{size}\r\n"
                                 "Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
                    return
                status, extra = "206 Partial Content", f"Content-Range: bytes {start}-{end - 1}/{size}\r\n"
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: application/octet-stream\r\n"
                         f"Content-Length: {end - start}\r\nAccept-Ranges: bytes\r\n{extra}"
                         "Connection: close\r\n\r\n".encode())
            if method == "GET":
                # ffmpeg asks for everything from where it seeks to, and hangs
                # up once it has its frame: what went out ahead of its reading
                # was fetched for nothing, so very little does.
                sock = writer.get_extra_info("socket")
                if sock is not None:
                    with contextlib.suppress(OSError):
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_AHEAD)
                writer.transport.set_write_buffer_limits(high=SEND_AHEAD)
                async with contextlib.aclosing(served.read(start, end)) as pieces:
                    async for piece in pieces:
                        for i in range(0, len(piece), SEND_AHEAD):
                            writer.write(piece[i:i + SEND_AHEAD])
                            await writer.drain()
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                asyncio.TimeoutError, ValueError):
            pass   # ffmpeg went on to another range, or sent nonsense
        except Exception:
            log.warning("could not serve a video to ffmpeg", exc_info=True)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


# --- ffmpeg -----------------------------------------------------------------------

#: Demuxers ffmpeg may open (as ffmpeg names them; "mov" is MP4 too, and
#: "matroska" WebM). Playlist formats (HLS, concat...) can name other files
#: and URLs, so they are left out.
FORMATS = "mov,matroska,avi,mpegts,flv,asf,mpeg,ogg"
INPUT = ["-protocol_whitelist", "http,tcp", "-format_whitelist", FORMATS]
RUN_SECONDS = 120   # one run, which may have to wait for Telegram


class FFmpegError(Exception):
    pass


class FFmpegStopped(FFmpegError):
    """It took too long or was killed, which says nothing of the video itself."""


class FFmpeg:
    def __init__(self, ffmpeg: str, ffprobe: str, nice: str | None = None):
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self._prefix = [nice, "-n", "10"] if nice else []
        #: Whether it is waiting for a file still on its way here, which doesn't count as time taken.
        self.waiting: Callable[[], bool] = lambda: False

    @classmethod
    def find(cls) -> FFmpeg | None:
        ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            return None
        return cls(ffmpeg, ffprobe, shutil.which("nice"))

    async def _run(self, args: list[str]) -> bytes:
        proc = await asyncio.create_subprocess_exec(
            *self._prefix, *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await self._in_time(asyncio.ensure_future(proc.communicate()))
        except BaseException:   # timed out, or the job was stopped
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(proc.wait(), 5)
            raise
        if proc.returncode in (-signal.SIGKILL, -signal.SIGTERM):   # out of memory, say
            raise FFmpegStopped("ffmpeg was stopped")
        if proc.returncode != 0:
            message = err.decode(errors="replace").strip().splitlines()
            raise FFmpegError(message[-1] if message else f"ffmpeg exited with {proc.returncode}")
        return out

    async def _in_time(self, run: asyncio.Future) -> tuple[bytes, bytes]:
        left = float(RUN_SECONDS)
        try:
            while left > 0:
                tick = min(1.0, left)
                done, _ = await asyncio.wait({run}, timeout=tick)
                if done:
                    return run.result()
                if not self.waiting():
                    left -= tick
            raise asyncio.TimeoutError
        finally:
            run.cancel()

    async def probe(self, url: str) -> tuple[float, int, int]:
        """(duration in seconds, width, height) of the first video stream that
        isn't cover art, as shown: pixel aspect and rotation applied."""
        try:
            out = await self._run([self.ffprobe, "-v", "error", *INPUT, "-print_format", "json",
                                   "-show_format", "-show_streams", "-select_streams", "V:0", url])
        except asyncio.TimeoutError:
            raise FFmpegStopped("reading the video took too long") from None
        data = json.loads(out or b"{}")
        streams = data.get("streams") or []
        if not streams:
            raise FFmpegError("no video in the file")
        s = streams[0]
        w, h = int(s.get("width") or 0), int(s.get("height") or 0)
        sar = re.fullmatch(r"(\d+):(\d+)", s.get("sample_aspect_ratio") or "")
        if sar and int(sar.group(1)) > 0 and int(sar.group(2)) > 0:
            w = round(w * int(sar.group(1)) / int(sar.group(2)))
        rotation = 0.0
        for side in s.get("side_data_list") or []:
            if "rotation" in side:
                rotation = float(side["rotation"])
        if not rotation and (s.get("tags") or {}).get("rotate"):
            rotation = float(s["tags"]["rotate"])
        if round(abs(rotation)) % 180 == 90:
            w, h = h, w
        duration = 0.0
        for d in ((data.get("format") or {}).get("duration"), s.get("duration")):
            with contextlib.suppress(TypeError, ValueError):
                duration = duration or float(d)
        if not (w > 0 and h > 0 and duration > 0 and math.isfinite(duration)):
            raise FFmpegError("the video's size or length can't be read")
        return duration, w, h

    async def frame(self, url: str, at: float, w: int, h: int, exact: bool) -> Image.Image:
        """The frame at `at` seconds, `w` by `h`; unless `exact`, the keyframe
        at or before it, which costs far less to fetch. Decoding only
        keyframes keeps a seek that lands between them (in a transport stream)
        from showing a broken picture, but some keyframes (HEVC's open-GOP
        ones) give nothing that way: those are decoded as usual."""
        if exact:
            return await self._frame(url, at, w, h, [])
        try:
            return await self._frame(url, at, w, h, ["-noaccurate_seek", "-skip_frame", "nokey"])
        except FFmpegError:
            return await self._frame(url, at, w, h, ["-noaccurate_seek"])

    async def _frame(self, url: str, at: float, w: int, h: int, seek: list[str]) -> Image.Image:
        args = [self.ffmpeg, "-nostdin", "-v", "error", *INPUT, "-threads", "1", *seek,
                "-ss", f"{max(at, 0):.3f}", "-i", url, "-map", "0:V:0", "-an", "-sn", "-dn",
                "-frames:v", "1", "-fps_mode", "passthrough", "-vf", f"scale={w}:{h}:flags=bilinear,format=rgb24",
                "-f", "rawvideo", "pipe:1"]
        try:
            out = await self._run(args)
        except asyncio.TimeoutError:
            raise FFmpegStopped("the frame took too long") from None
        if len(out) != w * h * 3:
            raise FFmpegError("no frame there")
        return Image.frombytes("RGB", (w, h), out)


def larger(width: int, height: int, side: int) -> tuple[int, int]:
    """The size to take frames of a video in to look at them too: `side`
    pixels on the longest side, or as large as they are."""
    scale = min(1, side / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def split(im: Image.Image, w: int, h: int) -> tuple[Image.Image, bytes]:
    """A larger frame as it goes in a sheet, `w` by `h`, and as a JPEG to be looked at (see vision/sharp.py)."""
    return im.resize((w, h), Image.Resampling.BICUBIC), _jpeg(im)


def _jpeg(im: Image.Image) -> bytes:
    buf = BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _png(im: Image.Image) -> bytes:
    buf = BytesIO()
    im.save(buf, "PNG", compress_level=1)   # re-encoded as WebP when stored
    return buf.getvalue()


# --- the jobs -------------------------------------------------------------------

AFTER_UPLOAD = 120.0   # seconds a new video is left for the browser that sent it
CLAIM = 180.0          # and again each time that browser says it is still to make its sheets
KEEP_FINISHED = 600.0  # seconds a finished job's outcome can still be asked for


@dataclass(eq=False)
class _Job:
    drive: Drive
    node_id: str
    levels: int | None   # up to this many; None for all the video gets
    exact: bool
    asked: bool          # by a browser, rather than after an upload
    after: float         # when it may start (time.monotonic)
    local: str | None = None   # the whole file on this server's disk, this job's to delete
    state: str = "queued"   # queued, working, done, failed, cancelled
    progress: float = 0.0
    error: str | None = None
    finished: float = 0.0
    waiting: bool = False      # working, but only waiting for those made as the video passed
    batch: str | None = None   # those asked for together; new videos of a drive are one too
    paused: bool = False       # queued, but not started until resumed


def _new_videos(drive: Drive) -> str:
    """The batch of a drive's videos that nobody asked for: those just stored."""
    return f"new-{drive.id}"


#: A download kept for its video's sheets, in the folder it was downloaded to.
_LOCAL_FILE = re.compile(r"^preview-[0-9a-f]{32}\.video$")


def clear_local(folders: list[str]) -> None:
    """Deletes the downloads a run before a restart had kept: its queue is gone."""
    for folder in folders:
        with contextlib.suppress(OSError):
            for name in os.listdir(folder):
                if _LOCAL_FILE.match(name):
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(folder, name))


async def _read_file(path: str, start: int, end: int) -> AsyncIterator[bytes]:
    with open(path, "rb") as f:
        f.seek(start)
        while start < end:
            piece = await asyncio.to_thread(f.read, min(BLOCK, end - start))
            if not piece:
                return
            start += len(piece)
            yield piece


class ServerSheets:
    """The queue of videos to make sheets of, worked through one at a time."""

    def __init__(self, store: Storage, ffmpeg: FFmpeg, auto: bool = True):
        self.store = store
        self.ffmpeg = ffmpeg
        self.auto = auto
        self.source = Source()
        self._jobs: dict[str, _Job] = {}   # by node id, in the order they came
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._current: tuple[_Job, asyncio.Task] | None = None
        self._stills = asyncio.Lock()   # one at a time, beside the job
        self._looks = asyncio.Lock()    # and one video at a time in `frames`
        #: Background work is held (see Tasks): none starts; the one working goes on.
        self.held = False
        #: Called with the drive when a video in it got its first sheet.
        self.on_made: Callable[[Drive], None] = lambda drive: None
        #: Waits for the sheets being made of a video that has just passed
        #: through (livesheets.LiveSheets.coming), or None when there are none.
        self.coming: Callable[[str], Awaitable[None] | None] = lambda node_id: None
        #: Looks at larger frames of a video whose preview is made from its first level on.
        self.sharp: SharpFrames | None = None

    def hold(self, held: bool) -> None:
        self.held = held
        self._wake.set()

    def working(self, node_id: str) -> bool:
        job = self._jobs.get(node_id)
        return job is not None and job.state == "working" and not job.waiting

    def jobs(self) -> list[_Job]:
        """Every job lately, in the order they came."""
        self._prune()
        return list(self._jobs.values())

    def job(self, node_id: str) -> _Job | None:
        return self._jobs.get(node_id)

    def pause(self, node_id: str) -> None:
        """Keeps a queued video from being started until it is resumed, or asked for again."""
        job = self._jobs.get(node_id)
        if job is not None and job.state == "queued":
            job.paused = True

    def resume(self, node_id: str) -> None:
        job = self._jobs.get(node_id)
        if job is not None:
            job.paused = False
            self._wake.set()

    def first(self, node_id: str) -> None:
        """Moves a queued video to the front: next, before any other not asked for."""
        job = self._jobs.get(node_id)
        if job is None or job.state != "queued":
            return
        self._jobs.pop(node_id)
        self._jobs = {node_id: job, **self._jobs}
        job.asked, job.after = True, 0.0
        self._wake.set()

    async def start(self) -> None:
        await self.source.start()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task
        await self.source.stop()
        for job in self._jobs.values():
            self._drop_local(job)

    # --- asking -----------------------------------------------------------

    def after_upload(self, drive: Drive, entry: Entry) -> None:
        """A file has just been uploaded: a video gets sheets if no browser made them."""
        if not self.auto or entry.kind != "file" or not is_video(entry.name, entry.size):
            return
        job = self._jobs.get(entry.id)
        if job is not None and job.state in ("queued", "working"):
            return
        self._add(_Job(drive, entry.id, FIRST_LEVELS, False, False, time.monotonic() + AFTER_UPLOAD,
                       batch=_new_videos(drive)))

    def claim(self, drive: Drive, node_ids: list[str]) -> None:
        """A browser still has these videos' files and is to make their sheets:
        those only waiting after their upload are left to it for CLAIM more
        seconds. It says so again until it is done; if it stops, they are made here."""
        until = time.monotonic() + CLAIM
        for node_id in node_ids:
            job = self._jobs.get(node_id)
            if job is not None and job.drive.id == drive.id and job.state == "queued" \
                    and not job.asked and job.local is None:
                job.after = max(job.after, until)

    def made(self, drive: Drive, node_id: str) -> None:
        """A browser has made sheets of the video: if it only waited here after
        its upload there is nothing left to do, so it is done now, not once its turn comes."""
        job = self._jobs.get(node_id)
        if (job is not None and job.drive.id == drive.id and job.state == "queued" and not job.asked
                and self.store.has_sheet(node_id)):
            self._finish(job, "done")

    def after_import(self, drive: Drive, entry: Entry, path: str, folder: str) -> None:
        """A file the server downloaded has just been stored, and is still
        whole at `path`, on the same disk as `folder`. For a video, it is
        moved there and its sheets are made from it; otherwise it stays."""
        if not self.auto or entry.kind != "file" or not is_video(entry.name, entry.size):
            return
        if self.store.has_sheet(entry.id):
            return   # made while it was being stored (see livesheets.py)
        job = self._jobs.get(entry.id)
        if job is not None and job.state in ("queued", "working"):
            return
        local = os.path.join(folder, f"preview-{entry.id}.video")
        try:
            if os.path.islink(path) or os.path.getsize(path) != entry.size:
                raise OSError("it isn't the file that was stored")
            os.rename(path, local)
        except OSError as e:
            log.info("video %s is read back from Telegram for its preview: %s", entry.id, e)
            self.after_upload(drive, entry)
            return
        self._add(_Job(drive, entry.id, None, False, False, 0.0, local=local, batch=_new_videos(drive)))

    def make_room(self, folder: str, need: int) -> int:
        """Deletes downloads waiting for their turn until `need` bytes are free
        where `folder` is, the last in line first; their sheets are then made
        from Telegram. Returns what is free."""
        free = shutil.disk_usage(folder).free
        for job in reversed(list(self._jobs.values())):
            if free >= need:
                break
            if job.state == "queued" and job.local is not None:
                self._drop_local(job)
                if not job.asked:
                    job.levels = FIRST_LEVELS   # each further level costs far more to fetch
                free = shutil.disk_usage(folder).free
        return free

    @staticmethod
    def _drop_local(job: _Job) -> None:
        if job.local is not None:
            with contextlib.suppress(OSError):
                os.remove(job.local)
            job.local = None

    def ask_many(self, drive: Drive, node_ids: list[str], levels: int | None, exact: bool) -> str:
        """Asks for all of them, as one batch, whose id it returns. One asked
        for before stays in the batch it was in."""
        batch = secrets.token_hex(8)
        for node_id in node_ids:
            self.ask(drive, node_id, levels, exact, batch)
        return batch

    def ask(self, drive: Drive, node_id: str, levels: int | None, exact: bool, batch: str | None = None) -> dict:
        """Makes the video's sheets up to `levels` (None: all), before any
        that are only waiting after an upload. Asking again while one is
        queued widens it; while one is working, it stands."""
        job = self._jobs.get(node_id)
        if job is not None and job.state == "queued":
            if job.asked:
                job.levels = None if levels is None or job.levels is None else max(levels, job.levels)
                job.exact = job.exact or exact
            else:   # only waiting after an upload: what is asked for now is what counts
                job.levels, job.exact, job.batch = levels, exact, batch
            job.asked, job.after, job.drive, job.paused = True, 0.0, drive, False
            self._wake.set()
        elif job is None or job.state != "working":
            self._add(_Job(drive, node_id, levels, exact, True, 0.0, batch=batch))
        return self.status(drive, node_id)

    def cancel(self, drive: Drive, node_id: str) -> None:
        job = self._jobs.get(node_id)
        if job is None or job.drive.id != drive.id or job.state not in ("queued", "working"):
            return
        self._finish(job, "cancelled")
        if self._current is not None and self._current[0] is job:
            self._current[1].cancel()

    def status(self, drive: Drive, node_id: str) -> dict:
        """What became of the video's job: its state ("none" when there was
        none lately), how far along it is (0 to 1), and once it has begun,
        the file's details as they now are."""
        self._prune()
        job = self._jobs.get(node_id)
        if job is None or job.drive.id != drive.id:
            return {"state": "none"}
        out: dict = {"state": job.state, "progress": round(job.progress, 3)}
        if job.error:
            out["error"] = job.error
        if job.state != "queued":
            with contextlib.suppress(Exception):
                out["info"] = self.store.info(drive, node_id)
        return out

    def debug_stats(self) -> dict:
        """How many videos are in each state, and the one being worked on, for the debug panel."""
        states: dict[str, int] = {}
        for job in self._jobs.values():
            states[job.state] = states.get(job.state, 0) + 1
        current = None
        if self._current is not None and not self._current[1].done():
            job = self._current[0]
            current = {"node": job.node_id, "progress": job.progress}
        return {"states": states, "current": current}

    def _add(self, job: _Job) -> None:
        self._prune()
        self._jobs.pop(job.node_id, None)
        self._jobs[job.node_id] = job
        self._wake.set()

    def _finish(self, job: _Job, state: str, error: str | None = None) -> None:
        job.state, job.error, job.finished = state, error, time.monotonic()
        self._drop_local(job)

    def _prune(self) -> None:
        now = time.monotonic()
        for node_id, job in list(self._jobs.items()):
            if job.finished and now - job.finished > KEEP_FINISHED:
                del self._jobs[node_id]

    def _next(self) -> tuple[_Job | None, float | None]:
        """The job to do now (those asked for first), or else how long until one may start."""
        now = time.monotonic()
        if self.held:
            return None, None
        waiting = [j for j in self._jobs.values() if j.state == "queued" and not j.paused]
        for job in sorted(waiting, key=lambda j: not j.asked):
            if job.after <= now:
                return job, None
        return None, (min(j.after for j in waiting) - now if waiting else None)

    async def still(self, drive: Drive, node_id: str, at: float | None, other: bool = False) -> bytes:
        """The frame at `at` seconds, one of the video's sheets or its thumbnail's, or that of its thumbnail (None), as large as
        it is, as a BMP. Reads only what it takes of the video. `other`: the
        keyframe instead of the frame at that very moment, or the other way
        round, for sheets that were made differently. Raises FFmpegError."""
        entry = self.store.stat(drive, node_id)
        plan = self.store.info(drive, node_id).get("sheets") or {}
        async with self._stills:
            with self.source.serve(entry.size, lambda a, b: self.store.download(drive, node_id, a, b)) as url:
                duration, width, height = await self.ffmpeg.probe(url)
                if at is None:
                    at, exact = thumb_time(duration), False
                elif plan:
                    near, exact = nearest_frame(plan, at)
                    pictured = thumb_time(duration)
                    if abs(pictured - at) < abs(near - at):   # seen in the frame the thumbnail is of
                        near, exact = pictured, False
                    at = near
                else:
                    exact = False
                scale = min(1, STILL_SIDE / max(width, height))
                im = await self.ffmpeg.frame(url, at, max(1, round(width * scale)), max(1, round(height * scale)), exact != other)
        buf = BytesIO()
        await asyncio.to_thread(im.save, buf, "BMP")
        return buf.getvalue()

    async def frames(self, drive: Drive, node_id: str, levels: int, side: int) -> AsyncIterator[tuple[float, bytes, bool]]:
        """The frames of the first `levels` levels the video's sheets have, or would
        have, and last the one its thumbnail is of, `side` pixels on their longest side at
        most: when each is, in seconds, itself as a JPEG, and whether it is the thumbnail's. The sheets are left alone. Frames that can't be had are left out.
        Raises FFmpegError if none can be, and whatever kept the file from being read."""
        entry = self.store.stat(drive, node_id)
        plan = self.store.info(drive, node_id).get("sheets") or {}
        unread: Exception | None = None

        async def opener(a: int, b: int) -> AsyncIterator[bytes]:
            nonlocal unread
            try:
                async with contextlib.aclosing(self.store.download(drive, node_id, a, b)) as pieces:
                    async for piece in pieces:
                        yield piece
            except Exception as e:
                unread = e
                raise

        async with self._looks:
            with self.source.serve(entry.size, opener) as url:
                coming_in: deque[tuple[float, bool, asyncio.Task]] = deque()
                try:
                    duration, width, height = await self.ffmpeg.probe(url)
                    if not plan.get("levels"):
                        plan = new_plan(duration, width, height)
                    size, good, missed = larger(width, height, side), False, 0
                    todo = deque((frame_time(plan, level, m), frame_place(plan["base"], level, m) == 0, False)
                                 for level in range(min(levels, sheet_levels(plan["base"], plan["span"])))
                                 for m in range(level_frames(plan["base"], level)))
                    # Where a browser made the sheets, it most likely took the thumbnail at its very moment too.
                    todo.append((thumb_time(duration), plan["levels"] > 0 and not plan.get("keyframes"), True))
                    while todo or coming_in:
                        # As when sheets are made: one alone until one came, then several, used in order.
                        while todo and len(coming_in) < (FRAMES_AT_ONCE if good else 1):
                            at, exact, of_thumbnail = todo.popleft()
                            coming_in.append((at, of_thumbnail, asyncio.create_task(self.ffmpeg.frame(url, at, *size, exact))))
                        at, of_thumbnail, task = coming_in[0]
                        try:
                            im = await task
                        except FFmpegError:
                            missed += 1
                            if unread is not None or not good:
                                raise
                            if missed >= MISSES:   # the rest is missing, or broken
                                return
                            continue
                        finally:
                            if task.done():
                                coming_in.popleft()
                        good, missed = True, 0
                        yield at, await asyncio.to_thread(_jpeg, im), of_thumbnail
                except FFmpegError:
                    if unread is not None:
                        raise unread
                    raise
                finally:
                    for *_, task in coming_in:
                        task.cancel()
                    await asyncio.gather(*(task for *_, task in coming_in), return_exceptions=True)

    # --- working ----------------------------------------------------------

    async def _loop(self) -> None:
        while True:
            job, wait = self._next()
            if job is None:
                self._wake.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), wait)
                continue
            job.state, job.progress = "working", 0.0
            task = asyncio.create_task(self._make(job))
            self._current = (job, task)
            try:
                await task
            except asyncio.CancelledError:
                if job.state != "cancelled":   # the server is stopping
                    task.cancel()
                    raise
            except Exception as e:
                reason = str(e) or type(e).__name__
                log.info("no preview of video %s: %s", job.node_id, reason)
                self._finish(job, "failed", reason)
            else:
                self._finish(job, "done")
            finally:
                self._current = None

    async def _make(self, job: _Job) -> None:
        with contextlib.ExitStack() as after:
            await self._make_sheets(job, after)

    async def _make_sheets(self, job: _Job, after: contextlib.ExitStack) -> None:
        store, drive, node_id = self.store, job.drive, job.node_id
        coming = self.coming(node_id) if not job.exact else None
        if coming is not None:   # only a moment more, and nothing to fetch
            job.waiting = True
            try:
                await coming
            finally:
                job.waiting = False
        entry = store.stat(drive, node_id)
        if not job.asked and store.has_sheet(node_id):
            return   # the browser that uploaded it made them
        info = store.info(drive, node_id)
        going = info.get("sheets") if (info.get("sheets") or {}).get("levels", 0) > 0 else None

        local = job.local
        unread = False   # some of the file couldn't be had, so ffmpeg failing isn't the video's fault

        async def opener(a: int, b: int) -> AsyncIterator[bytes]:
            nonlocal unread
            source = _read_file(local, a, b) if local is not None else store.download(drive, node_id, a, b)
            try:
                async with contextlib.aclosing(source) as pieces:
                    async for piece in pieces:
                        yield piece
            except Exception:
                unread = True
                raise

        def give_up(e: FFmpegError, what: str) -> None:
            # Exact frames may fail where keyframes don't, which is how runs over many ask.
            if not unread and not job.exact and not isinstance(e, FFmpegStopped):
                store.mark_unmakeable(node_id, what)

        with self.source.serve(entry.size, opener) as url:
            if going is not None:
                plan = dict(going)
                feed = None
            else:
                try:
                    duration, width, height = await self.ffmpeg.probe(url)
                except FFmpegError as e:
                    if not store.has_thumbnail(node_id):
                        give_up(e, "thumb")
                    give_up(e, "sheet")
                    raise
                plan = new_plan(duration, width, height)
                feed = self.sharp.feed(drive, node_id) if self.sharp is not None else None
                if feed is not None:
                    after.callback(feed.close)
                    size = larger(width, height, feed.side)
                learned = {k: v for k, v in (("width", width), ("height", height), ("duration", round(duration, 3)))
                           if not info.get(k)}
                if learned:
                    store.set_info(drive, node_id, learned)
            if not job.exact:
                plan["keyframes"] = True

            missing = not store.has_thumbnail(node_id)
            looked_at = feed is not None and feed.thumbnail   # its frame is wanted larger, even if it is there
            if missing or looked_at:
                side = THUMB_SIDE / max(plan["w"], plan["h"])
                small = max(1, round(plan["w"] * side)), max(1, round(plan["h"] * side))
                at = thumb_time(plan["span"])
                try:
                    im = await self.ffmpeg.frame(url, at, *(size if looked_at else small), job.exact)
                    if looked_at:
                        im, picture = await asyncio.to_thread(split, im, *small)
                        await feed.send(THUMBNAIL, 0, at, picture)
                    if missing:
                        await store.set_thumbnail(drive, node_id, _png(im))
                except Exception as e:
                    log.info("no thumbnail of video %s: %s", node_id, e)
                    if missing and isinstance(e, FFmpegError):
                        give_up(e, "thumb")

            first = plan["levels"]
            target = sheet_levels(plan["base"], plan["span"])
            if job.levels is not None:
                # What is looked at is made in any case: this is the only time it is at hand.
                target = min(target, max(job.levels, feed.levels if feed is not None else 0))
            total = sum(level_frames(plan["base"], level) for level in range(first, target))
            w, h, done = plan["w"], plan["h"], 0
            held: Image.Image | None = None   # the last frame had, standing in for one that can't be
            good, missed = first > 0, 0

            async def take(level: int, m: int) -> tuple[Image.Image, bytes | None, float]:
                """Frame m of a level, the larger one to look at if wanted, and when it is."""
                # The first frame exactly: the keyframe before it is the black start.
                exact = job.exact or frame_place(plan["base"], level, m) == 0
                at = frame_time(plan, level, m)
                if feed is not None and level < feed.levels:
                    im = await self.ffmpeg.frame(url, at, *size, exact)
                    return *(await asyncio.to_thread(split, im, w, h)), at
                return await self.ffmpeg.frame(url, at, w, h, exact), None, at

            for level in range(first, target):
                count = level_frames(plan["base"], level)
                for part in range(-(-count // PER_PART)):
                    n = min(PER_PART, count - part * PER_PART)
                    sheet = Image.new("RGB", (COLUMNS * w, -(-n // COLUMNS) * h))
                    # Several are on their way at once, and used in order. One alone until
                    # one came: it reads the index for the rest, and a video that can't be
                    # read costs one try.
                    coming_in: deque[asyncio.Task] = deque()
                    asked = 0
                    try:
                        for i in range(n):
                            m = part * PER_PART + i
                            at_once = FRAMES_AT_ONCE if good and local is None else 1
                            while asked < n and len(coming_in) < at_once:
                                coming_in.append(asyncio.create_task(take(level, part * PER_PART + asked)))
                                asked += 1
                            try:
                                im, picture, at = await coming_in[0]
                            except FFmpegError as e:
                                missed += 1
                                if not good or missed >= MISSES:
                                    if level == 0:
                                        give_up(e, "sheet")
                                    raise
                                im = held
                            else:
                                good, missed, held = True, 0, im
                                if picture is not None and feed is not None:
                                    await feed.send(level, m, at, picture)
                            coming_in.popleft()
                            if im is not None:
                                sheet.paste(im, ((i % COLUMNS) * w, (i // COLUMNS) * h))
                            done += 1
                            job.progress = done / total
                    finally:   # given up, or stopped: no ffmpeg goes on without its job
                        for task in coming_in:
                            task.cancel()
                        await asyncio.gather(*coming_in, return_exceptions=True)
                    await store.set_sheet(drive, node_id, level, part, _png(sheet))
                if feed is not None and level + 1 == min(feed.levels, target):
                    feed.done()
                plan["levels"] = level + 1
                store.set_info(drive, node_id, {"sheets": dict(plan)})
                if level == 0:
                    self.on_made(drive)
