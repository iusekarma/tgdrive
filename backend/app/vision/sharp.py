"""Looking at larger frames of a video while its preview is made.

A preview's frames are small (videosheets.FRAME_SIDE), and faces and much else
are hard to see in them. Whoever makes one has the whole frame at hand, so
where faces or searching by content is on, larger ones are sent here too:
`begin` says which are wanted, `add` takes each, and `done` says those were all.
A preview made on this server does so through a `Feed`.

Each is looked at in turn and dropped. They are only ever in memory, and
nothing is stored until all were looked at. While a video has some coming,
FaceFinder and VisionSearch leave it alone (`coming`). They are an extra: if
anything goes wrong the video is given up (`give_up`), and those two look at its
preview, as they would have without this. After a restart they do so by themselves.
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..gallery import media_kind
from ..storage import Conflict, Drive
from ..videosheets import THUMBNAIL, level_frames
from .client import WorkerError
from .faces import Face
from .finding import FACE_LEVELS, FACE_SIDE, FaceFinder, _once_each, in_frame
from .people import Found
from .search import VisionSearch

if TYPE_CHECKING:
    import numpy as np

log = logging.getLogger("tgdrive.vision")

#: The levels of a preview whose frames are wanted, and their longest side in
#: pixels, for searching alone (for faces: finding.FACE_LEVELS and FACE_SIDE).
SEARCH_LEVELS, SEARCH_SIDE = 1, 640
#: How many bytes of frames may wait, of all videos.
WAITING_MAX = 64 * 1024 * 1024
#: Seconds without a frame after which no more are expected.
PATIENCE = 180.0


@dataclass(eq=False)
class _Video:
    drive: Drive
    node_id: str
    levels: int
    #: Whether faces are looked for, and the model it is made searchable with, if it is.
    faces: bool
    model: str | None
    taken: set[tuple[int, int]] = field(default_factory=set)   # level and place of each frame that came
    found: list[Found] = field(default_factory=list)
    pictured: list[Face] = field(default_factory=list)         # the faces in the frame the thumbnail is of
    looked: int = 0                                            # frames that could be read for faces, but for that one
    vectors: list[tuple[float, "np.ndarray"]] = field(default_factory=list)
    ended: bool = False
    timer: asyncio.TimerHandle | None = None


class SharpFrames:
    def __init__(self, finder: FaceFinder, search: VisionSearch):
        self.finder, self.search = finder, search
        self._videos: dict[str, _Video] = {}   # by file id
        #: Frames to look at: the video, level, moment and picture; no picture: that was the last.
        self._queue: deque[tuple[_Video, int, float, bytes | None]] = deque()
        self._bytes = 0
        self._task: asyncio.Task | None = None
        self._room = asyncio.Event()           # set whenever there may be more of it
        finder.coming = search.coming = self.coming
        finder.drop_coming = search.drop_coming = self.drop

    async def stop(self) -> None:
        for video in list(self._videos.values()):
            self._forget(video)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def coming(self, node_id: str) -> bool:
        """Whether the video has frames coming, or being looked at."""
        return node_id in self._videos

    # --- taking them --------------------------------------------------------------

    def begin(self, drive: Drive, node_id: str) -> dict:
        """A preview of the video is about to be made: which larger frames are
        wanted. Those of the first `levels` levels, none if 0, no larger than `side`;
        `thumbnail`: and the one its thumbnail is of."""
        entry = self.finder.store.stat(drive, node_id)
        old = self._videos.get(node_id)
        if old is not None:   # begun again: a tab was reloaded, say
            self._forget(old)
        faces, model = False, None
        if entry.kind == "file" and media_kind(entry.name, entry.size) == "video":
            faces = self.finder.wants_frames(drive, node_id)
            model = self.search.wants_frames(drive)
        if not faces and model is None:
            if old is not None:
                self._nudge(drive)
            return {"levels": 0, "side": 0, "thumbnail": False}
        video = _Video(drive, node_id, FACE_LEVELS if faces else SEARCH_LEVELS, faces, model)
        self._videos[node_id] = video
        self._wait(video)
        return {"levels": video.levels, "side": FACE_SIDE if faces else SEARCH_SIDE, "thumbnail": faces}

    def wanted(self, drive: Drive) -> tuple[int, int, bool]:
        """What `begin` would answer, levels, side and thumbnail, for a video on its way into the drive."""
        if self.finder.wants_frames(drive):
            return FACE_LEVELS, FACE_SIDE, True
        return (0, 0, False) if self.search.wants_frames(drive) is None else (SEARCH_LEVELS, SEARCH_SIDE, False)

    def feed(self, drive: Drive, node_id: str) -> Feed | None:
        """`begin`, for a preview made here; None if no frames are wanted."""
        side = self.begin(drive, node_id)["side"]
        return Feed(self, self._videos[node_id], side) if side else None

    def _video(self, drive: Drive, node_id: str) -> _Video:
        video = self._videos.get(node_id)
        if video is None or video.drive.id != drive.id or video.ended:
            raise Conflict("no frames of this video are expected")
        return video

    def add(self, drive: Drive, node_id: str, level: int, m: int, at: float, picture: bytes) -> bool:
        """Frame `m` of a level, `at` seconds into the video by the preview's
        plan. `level` THUMBNAIL, `m` 0: the one its thumbnail is of. False if there
        is no room for it: the video is given up."""
        video = self._video(drive, node_id)
        if not (video.faces and m == 0 if level == THUMBNAIL else 0 <= level < video.levels and m < level_frames(16, level)):
            raise Conflict("this frame isn't wanted")
        self._wait(video)
        if (level, m) in video.taken:   # sent again
            return True
        if self._bytes + len(picture) > WAITING_MAX:
            log.info("no room for the frames of video %s", node_id)
            self.give_up(video)
            return False
        video.taken.add((level, m))
        self._bytes += len(picture)
        self._put(video, level, round(at, 2), picture)
        return True

    def done(self, drive: Drive, node_id: str) -> None:
        """All were sent. What was seen is kept once the last was looked at."""
        video = self._video(drive, node_id)
        video.ended = True
        if video.timer is not None:
            video.timer.cancel()
        self._put(video, 0, 0.0, None)

    def _put(self, video: _Video, level: int, at: float, picture: bytes | None) -> None:
        self._queue.append((video, level, at, picture))
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())

    # --- giving up ------------------------------------------------------------------

    def _wait(self, video: _Video) -> None:
        if video.timer is not None:
            video.timer.cancel()
        video.timer = asyncio.get_running_loop().call_later(PATIENCE, self.give_up, video)

    def _forget(self, video: _Video) -> None:
        if video.timer is not None:
            video.timer.cancel()
        if self._videos.get(video.node_id) is video:
            del self._videos[video.node_id]
        queue, self._queue = self._queue, deque()
        for item in queue:
            if item[0] is video:
                self._bytes -= len(item[3] or b"")
            else:
                self._queue.append(item)
        self._room.set()

    def _nudge(self, drive: Drive) -> None:
        self.finder.nudge(drive)
        self.search.nudge(drive)

    def give_up(self, video: _Video) -> None:
        """Forgets what was seen of the video, and leaves it to a look at its preview."""
        self._forget(video)
        self._nudge(video.drive)

    def drop(self, drive: Drive) -> None:
        """Gives up all of a drive's: something was turned off there, or it is deleted."""
        for video in [v for v in self._videos.values() if v.drive.id == drive.id]:
            self.give_up(video)

    # --- looking ----------------------------------------------------------------------

    async def _run(self) -> None:
        while self._queue:
            video, level, at, picture = self._queue.popleft()
            try:
                if picture is not None:
                    await self._look(video, level, at, picture)
                elif await self._keep(video):
                    self._forget(video)
                else:
                    self.give_up(video)
            except WorkerError as e:
                log.warning("the frames of video %s weren't looked at: %s", video.node_id, e)
                self.give_up(video)
            except Exception:
                log.warning("could not look at the frames of video %s", video.node_id, exc_info=True)
                self.give_up(video)
            finally:
                self._bytes -= len(picture or b"")
                self._room.set()

    async def _look(self, video: _Video, level: int, at: float, picture: bytes) -> None:
        if video.faces:
            [faces] = await self.finder.reader.read([picture])
            if faces is not None:
                if level == THUMBNAIL:
                    video.pictured = faces
                else:
                    video.looked += 1
                video.found = _once_each(video.found + [in_frame(f, at) for f in faces])
        if video.model is not None and 0 <= level < SEARCH_LEVELS:   # the thumbnail is added there
            vector = await self.search.vector(video.model, picture)
            if vector is not None:
                video.vectors.append((at, vector))

    async def _keep(self, video: _Video) -> bool:
        """Stores what was seen. False if there is something its preview is to be looked at for."""
        kept = True
        if video.faces:
            if video.looked:
                await self.finder.keep_frames(video.drive, video.node_id, video.found, video.looked, video.pictured)
            else:
                kept = False
        # It may have been given up while the faces were being stored.
        if video.model is not None and self._videos.get(video.node_id) is video:
            if video.vectors:
                await self.search.keep_frames(video.drive, video.node_id, video.model,
                                              sorted(video.vectors, key=lambda v: v[0]))
            kept = kept and bool(video.vectors) and self.search.model == video.model
        return kept


class Feed:
    """The larger frames of one video whose preview is made here. Nothing
    raises: once the video is given up, no more are wanted."""

    def __init__(self, sharp: SharpFrames, video: _Video, side: int):
        self._sharp, self._of, self.side = sharp, video, side

    @property
    def levels(self) -> int:
        """Those of the first so many levels are wanted; 0 once it is over."""
        expected = self._sharp._videos.get(self._of.node_id) is self._of and not self._of.ended
        return self._of.levels if expected else 0

    @property
    def thumbnail(self) -> bool:
        """Whether the frame the thumbnail is of is wanted, as level THUMBNAIL."""
        return self.levels > 0 and self._of.faces

    def _wants(self, level: int) -> bool:
        return self.thumbnail if level == THUMBNAIL else level < self.levels

    async def send(self, level: int, m: int, at: float, picture: bytes) -> None:
        """As SharpFrames.add, but waits for room, which nobody else is held up by."""
        sharp = self._sharp
        while self._wants(level) and sharp._bytes >= WAITING_MAX // 2:
            sharp._room.clear()
            await sharp._room.wait()
        if self._wants(level):
            sharp.add(self._of.drive, self._of.node_id, level, m, at, picture)

    def done(self) -> None:
        if self.levels:
            self._sharp.done(self._of.drive, self._of.node_id)

    def close(self) -> None:
        """No more will come. Without `done` before it, the video is given up."""
        if self.levels:
            self._sharp.give_up(self._of)
