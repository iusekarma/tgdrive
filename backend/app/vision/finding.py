"""Looking through a drive's photos and videos for faces, in the background.

There are two looks, each a job (a TagScanner, as the others that read files):

- RoughScanner looks at what is at hand: a photo's thumbnail, a video's
  thumbnail and up to 64 of the preview frames it has, again once it has more. It takes little time
  and next to no downloading, but misses faces that are small there.
- FullScanner reads the photos themselves. It is only done where it was asked
  for (People.full, or `FaceFinder.check` for a few photos), after the rough look, and photos a face was seen in go
  first, as most of the others have none.

A photo that is read whole for any other reason (uploaded, hashed, opened, its
thumbnail made) is looked through then, whether or not the full look is on,
so that nothing is downloaded twice: Storage asks `wants_photo` and hands it to
`on_photo`. They wait in memory, shrunk, for their turn. A read of a stored file
waits while there is no room for it (`photo_room`); an upload doesn't, and leaves it
to the jobs. Where new files wait to be asked for (People.auto), photos passing by
are let go, except while a job is at work in the drive.

Larger frames of a video, sent while its preview is made, are looked at in
sharp.py; until that is done the video is left alone here (`coming`). The one its
thumbnail is of is among them, and the thumbnail itself is always looked at too.

The faces found are then put together into people (grouping.py): once a job is
done, and every so often while there are new ones.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Callable

from .. import crypto, thumbs
from ..gallery import Gallery, media_kind
from ..music.scan import ScanJob, TagScanner
from ..storage import Conflict, Drive, NotFound, Storage, StorageError, TransportUnavailable
from . import grouping
from ..videosheets import PER_PART, FFmpegError, ServerSheets, frames_made, is_video, level_frames
from .client import WorkerError
from .covers import Covers
from .faces import Face, FaceReader
from .people import SAME_PERSON, Found, KnownFace, People, model_version, same_face
from .search import NUDGE, cut_frames

log = logging.getLogger("tgdrive.vision")

#: How many bytes of photos passing by may wait.
WAITING_MAX = 64 * 1024 * 1024
#: The most frames of a video that are looked at: whole levels of its preview.
FRAMES_MAX = 64
#: The levels of a preview whose frames are looked at larger where they can be (as
#: many frames as FRAMES_MAX), and their longest side in pixels.
FACE_LEVELS, FACE_SIDE = 3, 1280
#: A face at least this many pixels wide in one of those, and this surely one, says who
#: someone is. Others may be blurred by moving, and are only maybe of someone. Both are guesses.
CLEAR_SIDE, CLEAR_SURE = 80, 0.9
#: Seconds from the first new face to grouping them, or longer: at least this
#: many times what it took the last time.
GROUP_WAIT, GROUP_REST = 60.0, 20
#: And from the last correction.
GROUP_CORRECTED = 3.0
#: How many faces are stored at a time, for the server not to be held up.
GROUP_BATCH = 200


class FaceScanner(TagScanner):
    noun = "file"
    parallel = 2   # one's picture is fetched while the other's is looked at

    def __init__(self, finder: "FaceFinder"):
        super().__init__(finder.store)
        self.finder = finder

    def failure(self, error: Exception) -> str:
        return str(error) if isinstance(error, WorkerError) else super().failure(error)

    def stopped(self, drive: Drive) -> bool:
        job = self.jobs.get(drive.id)
        return self.held or job is None or job.paused


class RoughScanner(FaceScanner):
    async def read(self, drive: Drive, node_id: str, again: bool = False) -> str:
        return await self.finder.look_roughly(drive, node_id, again)

    async def _run(self, job: ScanJob) -> None:
        await super()._run(job)
        if not job.todo and not job.paused and self.jobs.get(job.drive.id) is job:
            self.finder.looked_roughly(job.drive)
            self.finder.group_now(job.drive)


class FullScanner(FaceScanner):
    async def _run(self, job: ScanJob) -> None:
        await super()._run(job)
        if not job.todo and not job.paused and self.jobs.get(job.drive.id) is job:
            self.finder.group_now(job.drive)

    async def read(self, drive: Drive, node_id: str, again: bool = False) -> str:
        return await self.finder.look_in_full(drive, node_id, again)


class FaceFinder:
    def __init__(self, store: Storage, gallery: Gallery, reader: FaceReader, people: People):
        self.store, self.gallery, self.reader, self.people = store, gallery, reader, people
        self.covers = Covers(people)
        self.rough = RoughScanner(self)
        self.full = FullScanner(self)
        self._nudged: dict[str, asyncio.TimerHandle] = {}
        #: Makes larger frames of videos (ServerSheets), if the server can.
        self.sheets: ServerSheets | None = None
        self._looking: set[str] = set()               # drives looked through roughly for all there is, not only files asked for
        self._waiting: dict[str, Drive] = {}          # drives to go on with once the model is here
        self._reading: set[str] = set()               # photos being read for their faces
        self._passing: deque[tuple[Drive, str, bytes]] = deque()
        self._passed: set[str] = set()                # those in _passing, and the one being looked through
        self._bytes = 0
        self._room = asyncio.Event()
        self._task: asyncio.Task | None = None
        #: Held while a file's faces are stored, so two looks at it don't mix.
        self._keeping = asyncio.Lock()
        self._group_due: dict[str, asyncio.TimerHandle] = {}   # drives with faces to group
        self._group_tasks: dict[str, asyncio.Task] = {}
        self._group_took: dict[str, float] = {}
        self._grouping = asyncio.Lock()   # one drive at a time, as it takes much memory
        #: Set by SharpFrames: whether a video has larger frames coming, and to give up a drive's.
        self.coming: Callable[[str], bool] = lambda node_id: False
        self.drop_coming: Callable[[Drive], None] = lambda drive: None
        reader.models.on_ready = self._model_ready
        store.wants_photo, store.on_photo, store.photo_room = self.wants_photo, self.on_photo, self.photo_room
        store.on_drive_opened.append(self._opened)

    async def stop(self) -> None:
        self.store.on_drive_opened.remove(self._opened)
        self.store.wants_photo = lambda drive, node_id: False
        self.store.photo_room = None
        for timer in self._nudged.values():
            timer.cancel()
        self._nudged.clear()
        await self.covers.stop()
        await self.rough.stop()
        await self.full.stop()
        for timer in self._group_due.values():
            timer.cancel()
        self._group_due.clear()
        self._drop()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        tasks = list(self._group_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.reader.stop()

    def _opened(self, drive: Drive) -> None:
        self.nudge(drive)
        self.group_soon(drive)   # there may have been no time for it when the server stopped

    # --- on or off --------------------------------------------------------------

    def _model_ready(self, model_id: str) -> None:
        waiting, self._waiting = self._waiting, {}
        for drive in waiting.values():
            self.nudge(drive, 0)

    async def remove_model(self) -> None:
        for scanner in (self.rough, self.full):
            for drive_id, job in list(scanner.jobs.items()):
                self._waiting[drive_id] = job.drive
                scanner.cancel(drive_id)
        self._drop()
        await self.reader.remove()

    def enable(self, drive: Drive, full: bool = False, folders: list[str] | None = None) -> None:
        """Turns it on in the drive, looking through the photos themselves too
        if `full`, and starts. Turning only that off keeps what was found, and
        so does looking only in some `folders` from now on (and those in them)."""
        if not self.reader.available:
            raise Conflict("finding faces isn't set up on this server")
        before, was_full = self.people.folders(drive), self.people.full(drive)
        if folders is not None:
            folders = list(dict.fromkeys(folders))
            for folder in folders:   # one there already may be gone since
                if folder not in (before or ()) and self.store.stat(drive, folder).kind != "dir":
                    raise Conflict("not a folder")
        self.people.enable(drive, full, folders)
        if folders != before:   # what is queued may be elsewhere; what isn't is queued again
            self.rough.cancel(drive)
            self.full.cancel(drive)
            self._drop(drive.id)
            self.drop_coming(drive)
        if not full and was_full:   # else there are only photos `check` was asked for, which go on
            self.full.cancel(drive)
        self.nudge(drive, 0)

    def _check(self, drive: Drive) -> None:
        if not self.reader.available:
            raise Conflict("finding faces isn't set up on this server")
        if not self.people.enabled(drive):
            raise Conflict("finding faces is off in this drive")

    def set_auto(self, drive: Drive, auto: bool) -> None:
        """Whether new files are looked through by themselves. Turning it on also
        looks at what came meanwhile; off lets work under way finish."""
        self._check(drive)
        self.people.set_auto(drive, auto)
        if auto:
            self.nudge(drive, 0)
        elif (timer := self._nudged.pop(drive.id, None)) is not None:
            timer.cancel()

    def look_now(self, drive: Drive) -> None:
        """Looks at whatever is still to be looked at, however new files are treated."""
        self._check(drive)
        self.rough.resume(drive)
        self.full.resume(drive)
        if (timer := self._nudged.pop(drive.id, None)) is not None:
            timer.cancel()
        if self.reader.ready:
            self._due(drive)
        else:
            self._waiting[drive.id] = drive

    def check(self, drive: Drive, node_ids: list[str]) -> int:
        """Reads these photos themselves, whether or not that is on, to see the
        faces in them better. How many are to be read: not videos, nor those
        read before. Those not read yet when the server stops are forgotten."""
        self._check(drive)
        if not self.reader.ready:
            raise Conflict("the model that finds faces isn't downloaded")
        photos = []
        for node_id in dict.fromkeys(node_ids):
            entry = self.store.stat(drive, node_id)
            if (entry.kind == "file" and media_kind(entry.name, entry.size) == "image"
                    and thumbs.can_generate(entry.name, entry.size) and not self._done(node_id, full=True)):
                photos.append(node_id)
        if photos:
            self.full.add(drive, photos)
        return len(photos)

    def look_again(self, drive: Drive, node_ids: list[str], full: bool) -> dict:
        """Looks at these photos and videos afresh, however they were looked at
        before, ahead of any others: at thumbnails and previews or, if `full`, at
        the photos themselves and larger frames got from the videos. `queued`: how
        many; `small`: how many of them only the first way, as there is no other;
        `paused`: they wait, as that job is paused. Forgotten when the server stops."""
        self._check(drive)
        if not self.reader.ready:
            raise Conflict("the model that finds faces isn't downloaded")
        rough, whole = [], []
        for node_id in dict.fromkeys(node_ids):
            entry = self.store.stat(drive, node_id)
            kind = media_kind(entry.name, entry.size) if entry.kind == "file" else None
            if kind is None:
                continue
            can = self.sheets is not None if kind == "video" else thumbs.can_generate(entry.name, entry.size)
            (whole if full and can else rough).append(node_id)
        paused = False
        for scanner, ids in ((self.rough, rough), (self.full, whole)):
            if ids:
                scanner.add(drive, ids, again=True)
                job = scanner.jobs[drive.id]
                asked = set(ids)
                job.todo = deque([*ids, *(i for i in job.todo if i not in asked)])
                paused = paused or job.paused
        return {"queued": len(rough) + len(whole), "small": len(rough) if full else 0, "paused": paused}

    async def still(self, sheets: ServerSheets, drive: Drive, face: KnownFace) -> tuple[bytes, tuple[float, ...]] | None:
        """The whole frame of the video a face is in, and where in it the face is.
        None if it can't be had, or the face isn't seen there: a preview made
        elsewhere may be of another moment."""
        entry = self.store.stat(drive, face.node_id)
        if not is_video(entry.name, entry.size):
            return None
        for other in (False, True):
            try:
                frame = await sheets.still(drive, face.node_id, face.moment, other)
                if not self.reader.ready:   # no way to check: only where it should be the very frame
                    return (frame, face.box) if face.moment is not None else None
                [found] = await self.reader.read([await self.store.shrink_photo(frame)])
            except (FFmpegError, OSError, ValueError, WorkerError, thumbs.BadImage) as e:
                log.info("no frame of video %s for a face in it: %s", face.node_id, e)
                continue
            there = same_face(face, found or ())
            if there is not None:
                return frame, there.box
        return None

    async def disable(self, drive: Drive) -> None:
        self.cancel(drive)
        await self.people.disable(drive)

    def cancel(self, drive: Drive) -> None:
        """Stops all work on the drive, for when it is turned off there or deleted."""
        self.drop_coming(drive)   # first, as it nudges
        timer = self._nudged.pop(drive.id, None)
        if timer is not None:
            timer.cancel()
        self._waiting.pop(drive.id, None)
        self._looking.discard(drive.id)
        self.covers.cancel(drive)
        self.rough.cancel(drive)
        self.full.cancel(drive)
        self._drop(drive.id)
        timer = self._group_due.pop(drive.id, None)
        if timer is not None:
            timer.cancel()
        task = self._group_tasks.get(drive.id)
        if task is not None:
            task.cancel()

    def _drop(self, drive_id: str | None = None) -> None:
        """Forgets the photos waiting, of one drive or all."""
        waiting, self._passing = self._passing, deque()
        for drive, node_id, photo in waiting:
            if drive_id is not None and drive.id != drive_id:
                self._passing.append((drive, node_id, photo))
            else:
                self._passed.discard(node_id)
                self._bytes -= len(photo)
        self._room.set()

    # --- what is left to do -------------------------------------------------------

    def _survey(self, drive: Drive, folders: list[str] | None) -> dict:
        """Of what is in `folders` (None: the whole drive), `rough` and `full`: files to look at each way, the newest first, in
        `full` those with a face in them before the others; `size`: the bytes
        of the latter; `blank`: files with no picture to look at; `total`."""
        scans, model = self.people.scans(drive), model_version()
        items = self.gallery.under(drive, folders)
        sizes = {r["id"]: r["size"] for r in self.store.conn.execute(
            "SELECT id, size FROM nodes WHERE drive_id = ? AND kind = 'file'", (drive.id,))}
        rough, full, blank = [], [], 0
        for item in items:
            scan = scans.get(item.id)
            if scan is not None and scan.model != model:
                scan = None
            if (scan is not None and scan.full) or item.id in self._passed or self.coming(item.id):
                continue
            if item.kind == "image" and sizes.get(item.id, 0) <= thumbs.SOURCE_MAX:
                full.append(item.id)
            if scan is not None and scan.frames >= _frames(item.frames):
                blank += not scan.readable
            elif item.kind == "image" or item.sheet or self.store.has_thumbnail(item.id):
                rough.append(item.id)
            else:
                blank += 1
        faces = self.people.with_faces(drive)
        full.sort(key=lambda node_id: node_id not in faces)
        return {"rough": rough, "full": full, "size": sum(sizes[i] for i in full), "blank": blank, "total": len(items)}

    def photos(self, drive: Drive, folders: list[str] | None) -> dict:
        """How many photos a full look would have to read, and their size,
        were it to look in these folders (None: the whole drive)."""
        s = self._survey(drive, folders)
        return {"files": len(s["full"]), "size": s["size"]}

    def status(self, drive: Drive) -> dict:
        """For people: whether it is on, and how far it is. `photos` is what a
        full look has still to read, whether or not it is on."""
        enabled = self.people.enabled(drive)
        folders = self.people.folders(drive)
        s = self._survey(drive, folders)
        out = {"enabled": enabled, "auto": self.people.auto(drive), "full": self.people.full(drive), "folders": folders, "total": s["total"],
               "missing": 0, "blank": 0, "with_faces": 0,
               "unframed": len(self.without_frames(drive)), "photos": {"files": len(s["full"]), "size": s["size"]},
               "people": 0, "grouping": False, "job": None, "task": None, "full_job": None, "full_task": None}
        if enabled:
            out.update(missing=len(s["rough"]), blank=s["blank"], with_faces=len(self.people.with_faces(drive)),
                       people=self.people.count(drive),
                       grouping=drive.id in self._group_due or drive.id in self._group_tasks,
                       job=self.rough.status(drive), task=f"faces:{drive.id}",
                       full_job=self.full.status(drive), full_task=f"fullfaces:{drive.id}")
        return out

    def without_frames(self, drive: Drive) -> list[str]:
        """Videos with no preview, of which a thumbnail is all there is to look
        at, if that. Not those no preview can be made of."""
        hopeless = self.store.without_sheet_for_good(drive)
        return [i.id for i in self.gallery.under(drive, self.people.folders(drive))
                if i.kind == "video" and not i.sheet and i.id not in hopeless]

    def new_picture(self, drive: Drive, node_id: str) -> None:
        """A browser sent the file's thumbnail: it may be one nothing could be made of before."""
        self.people.forget_unreadable(node_id)
        self.nudge(drive)

    def nudge(self, drive: Drive, delay: float = NUDGE) -> None:
        """Something may be new in the drive: it is looked at `delay` seconds from
        now, unless new files wait to be asked for there. 0: it was asked for."""
        if not self.reader.available or not self.people.enabled(drive) or (delay and not self.people.auto(drive)):
            return
        if not self.reader.ready:
            self._waiting[drive.id] = drive
            return
        old = self._nudged.get(drive.id)
        if old is not None:
            if delay:
                return   # soon enough, and the wait isn't drawn out by each new file
            old.cancel()
        self._nudged[drive.id] = asyncio.get_running_loop().call_later(delay, self._due, drive)

    def _due(self, drive: Drive) -> None:
        self._nudged.pop(drive.id, None)
        try:
            if self.reader.ready and self.people.enabled(drive):
                rough = self._survey(drive, self.people.folders(drive))["rough"]
                if rough:
                    self._looking.add(drive.id)
                    self.rough.add(drive, rough)   # and then looked_roughly
                else:
                    self.start_full(drive)
        except (StorageError, crypto.BadKey):
            log.warning("could not see what is new in drive %s", drive.name, exc_info=True)

    def looked_roughly(self, drive: Drive) -> None:
        """The rough look is over. What is still to be read in full follows, unless
        it was only at files someone asked for: the others may wait to be asked for too."""
        if drive.id in self._looking:
            self._looking.discard(drive.id)
            self.start_full(drive)

    def start_full(self, drive: Drive) -> None:
        """Queues the photos still to be read whole, if that is on."""
        if self.reader.ready and self.people.full(drive):
            photos = self._survey(drive, self.people.folders(drive))["full"]
            if photos:
                self.full.add(drive, photos)

    # --- looking --------------------------------------------------------------------

    def _done(self, node_id: str, full: bool, frames: int = 0) -> bool:
        """Whether it was looked at this well or better, or is about to be.
        `frames`: a rough look only counts if it was at this many of a video's."""
        if node_id in self._passed or self.coming(node_id):
            return True
        r = self.store.conn.execute("SELECT s.model, s.full, s.frames FROM face_scans s WHERE node_id = ?",
                                    (node_id,)).fetchone()
        return r is not None and r["model"] == model_version() and bool(
            r["full"] or (not full and r["frames"] >= frames))

    async def look_roughly(self, drive: Drive, node_id: str, again: bool = False) -> str:
        """At what is at hand of the file: "done", "skipped" or "failed", as TagScanner.read.
        `again`: even if it was looked at as well before, or better."""
        store = self.store
        frames = 0
        try:
            entry = store.stat(drive, node_id)
            kind = media_kind(entry.name, entry.size) if entry.kind == "file" else None
            plan = (store.info(drive, node_id).get("sheets") or {}) if kind == "video" else {}
            frames = _frames(frames_made(plan))
            if kind is None or (not again and self._done(node_id, full=False, frames=frames)):
                return "skipped"
            pictures: list[tuple[float | None, bytes]] = []
            thumb = await store.thumbnail(drive, node_id)
            if not again and self._done(node_id, full=True):   # it had none, so the photo was read for it
                return "done"
            if thumb is not None:
                pictures.append((None, thumb))
            level, left = 0, frames
            while left > 0:
                count = level_frames(plan["base"], level)
                for part in range(-(-count // PER_PART)):
                    sheet = await store.sheet(drive, node_id, level, part)
                    if sheet is not None:
                        pictures += await asyncio.to_thread(cut_frames, sheet, plan, level, part)
                level, left = level + 1, left - count
        except NotFound:
            return "skipped"   # deleted meanwhile
        except TransportUnavailable:
            raise   # the job stops, to go on later
        except (crypto.BadKey, StorageError):
            log.error("no picture of %s could be read to look for faces", node_id, exc_info=True)
            self.people.mark(drive, node_id, full=False, readable=False, frames=frames)
            return "failed"
        if not pictures:
            if kind == "image":
                self.people.mark(drive, node_id, full=False, readable=False)
            return "skipped"
        seen = []
        for i in range(0, len(pictures), PER_PART):   # not all at once, for others to have their turn
            seen += await self.reader.read([p for _, p in pictures[i:i + PER_PART]], small=True)
        if all(faces is None for faces in seen):
            self.people.mark(drive, node_id, full=False, readable=False, frames=frames)
            return "failed"
        found = [Found(face, at) for (at, _), faces in zip(pictures, seen) for face in faces or []]
        if kind == "image":   # its thumbnail shows them as well as they can be
            return await self._keep(drive, node_id, found, False, again=again)
        return await self._keep(drive, node_id, _once_each(found), False, frames, pictured=True, again=again)

    async def look_in_full(self, drive: Drive, node_id: str, again: bool = False) -> str:
        """At the photo itself, read for it; or, only ever `again`, at larger frames of a video."""
        store = self.store
        if node_id in self._reading or (not again and self._done(node_id, full=True)):   # queued again while it is read
            return "skipped"
        try:
            entry = store.stat(drive, node_id)
            if entry.kind != "file":
                return "skipped"
            if again and self.sheets is not None and is_video(entry.name, entry.size):
                return await self._look_at_frames(self.sheets, drive, node_id)
            if not thumbs.can_generate(entry.name, entry.size):
                self.people.mark(drive, node_id, full=True, readable=True)   # its thumbnail is all there will be
                return "skipped"
            data = bytearray()
            self._reading.add(node_id)
            try:
                # This read also teaches whatever else isn't known of the photo (Storage.study).
                async with contextlib.aclosing(store.download(drive, node_id)) as pieces:
                    async for piece in pieces:
                        data += piece
                        if self.full.stopped(drive):
                            return "stopped"
            finally:
                self._reading.discard(node_id)
        except NotFound:
            return "skipped"
        except TransportUnavailable:
            raise
        except (crypto.BadKey, StorageError):
            log.error("%s could not be read to look for faces", node_id, exc_info=True)
            self.people.mark(drive, node_id, full=True, readable=False)
            return "failed"
        return await self._look(drive, node_id, bytes(data))

    async def _look_at_frames(self, sheets: ServerSheets, drive: Drive, node_id: str) -> str:
        """At larger frames of the video, got for it. If none can be, what was found before stays."""
        found: list[Found] = []
        pictured: list[Face] = []
        looked = 0
        try:
            async with contextlib.aclosing(sheets.frames(drive, node_id, FACE_LEVELS, FACE_SIDE)) as frames:
                async for at, picture, of_thumbnail in frames:
                    if self.full.stopped(drive):
                        return "stopped"
                    [faces] = await self.reader.read([picture])
                    if faces is not None:
                        if of_thumbnail:
                            pictured = faces
                        else:
                            looked += 1
                        found = _once_each(found + [in_frame(face, at) for face in faces])
            if looked:
                found = await self._with_thumbnail(drive, node_id, found, pictured)
        except FFmpegError as e:
            log.info("no frames of video %s to look for faces in: %s", node_id, e)
            return "failed"
        except (NotFound, TransportUnavailable):
            raise   # as for a photo
        except (crypto.BadKey, StorageError):
            log.error("video %s could not be read to look for faces", node_id, exc_info=True)
            return "failed"
        if not looked:
            return "failed"
        return await self._keep(drive, node_id, found, True, looked, pictured=True)

    async def _look(self, drive: Drive, node_id: str, photo: bytes) -> str:
        [faces] = await self.reader.read([photo])
        if faces is None:
            self.people.mark(drive, node_id, full=True, readable=False)
            return "failed"
        return await self._keep(drive, node_id, [Found(face) for face in faces], True, pictured=True)

    def wants_frames(self, drive: Drive, node_id: str | None = None) -> bool:
        """Whether larger frames of a video are to be looked at while its preview
        is made. None: of one not stored yet, so it may turn out not to be so."""
        return (self.reader.ready and self.people.enabled(drive) and self.people.auto(drive)
                and (node_id is None or (not self._done(node_id, full=True) and self.people.looks_in(drive, node_id))))

    async def _with_thumbnail(self, drive: Drive, node_id: str, found: list[Found], pictured: list[Face]) -> list[Found]:
        """`found` in larger frames of a video, and whoever only its thumbnail shows. `pictured`:
        the faces in the larger frame it is of, which aren't taken again from the thumbnail."""
        thumb = await self.store.thumbnail(drive, node_id)
        if thumb is None:
            return found
        [faces] = await self.reader.read([thumb], small=True)
        return _once_each(found + [Found(f, full=False) for f in faces or [] if same_face(f, pictured) is None])

    async def keep_frames(self, drive: Drive, node_id: str, found: list[Found], frames: int, pictured: list[Face]) -> None:
        """Stores the faces seen in `frames` larger frames of a video, `pictured` in that of
        its thumbnail, and those in the thumbnail itself."""
        try:
            found = await self._with_thumbnail(drive, node_id, found, pictured)
        except (StorageError, crypto.BadKey):   # the frames are gone after this, so what they showed is kept
            log.info("video %s is looked through for faces without its thumbnail", node_id, exc_info=True)
        await self._keep(drive, node_id, found, True, frames, pictured=True)

    async def _keep(self, drive: Drive, node_id: str, found: list[Found], full: bool, frames: int = 0,
                    pictured: bool = False, again: bool = False) -> str:
        async with self._keeping:
            if not self.people.enabled(drive) or (not full and not again and self._done(node_id, full=True)):
                return "skipped"
            try:
                await self.people.set_pictures(drive, node_id, [f.face.cut for f in found] if pictured else [])
            except NotFound:
                return "skipped"
            except StorageError:   # thumbnails are turned off, and so these are
                pictured = False
            if not self.people.keep(drive, node_id, found, full, frames, pictured=pictured, again=again):
                return "skipped"
            if found:
                self.group_soon(drive)
            return "done"

    # --- putting them together ----------------------------------------------------------

    def corrected(self, drive: Drive) -> None:
        """Someone said whose faces are, or aren't: what follows from it is
        worked out once they have paused."""
        timer = self._group_due.pop(drive.id, None)
        if timer is not None:
            timer.cancel()
        self.group_soon(drive, GROUP_CORRECTED)

    def group_soon(self, drive: Drive, wait: float | None = None) -> None:
        """There are faces that may be someone's: they are grouped in a while,
        with those found until then."""
        if self.reader.available and self.people.enabled(drive) and drive.id not in self._group_due:
            if wait is None:
                wait = max(GROUP_WAIT, GROUP_REST * self._group_took.get(drive.id, 0))
            self._group_due[drive.id] = asyncio.get_running_loop().call_later(wait, self._start_grouping, drive)

    def group_now(self, drive: Drive) -> None:
        """No more are coming for now: those waiting to be grouped are."""
        timer = self._group_due.get(drive.id)
        if timer is not None:
            timer.cancel()
            self._start_grouping(drive)

    def _start_grouping(self, drive: Drive) -> None:
        self._group_due.pop(drive.id, None)
        if drive.id in self._group_tasks:   # it began without the newest
            self.group_soon(drive)
            return
        task = self._group_tasks[drive.id] = asyncio.create_task(self._group(drive))

        def over(_: asyncio.Task) -> None:
            if self._group_tasks.get(drive.id) is task:
                del self._group_tasks[drive.id]
        task.add_done_callback(over)

    async def _group(self, drive: Drive) -> None:
        try:
            async with self._grouping:
                began = time.monotonic()
                while self.people.enabled(drive) and not await self._group_once(drive):
                    await asyncio.sleep(1)   # someone is saying who is who: again, by what they said
                self._group_took[drive.id] = time.monotonic() - began
        except Exception:
            log.warning("could not group the faces in drive %s", drive.name, exc_info=True)

    async def _group_once(self, drive: Drive) -> bool:
        """False if someone said something of the people meanwhile. What was
        stored by then is as good as any."""
        people = self.people
        said = people.said.get(drive.id)
        outdated = people.outdated(drive)   # put together by older rules: once more, by these
        if outdated:
            people.confirm_covers(drive)
        apart, kept = people.apart(drive), people.kept(drive)
        faces = await people.every(drive)
        plan = await asyncio.to_thread(grouping.afresh if outdated else grouping.group, faces, apart, kept)
        if people.said.get(drive.id) != said:
            return False
        people.absorb(drive, plan.same)
        # Someone new with all their faces, or nearly: those of one person follow each other.
        whose = sorted(plan.whose.items(), key=lambda pair: pair[1] or "")
        for i in range(0, len(whose), GROUP_BATCH):
            some = dict(whose[i:i + GROUP_BATCH])
            people.group(drive, some, plan.new & set(some.values()))
            await asyncio.sleep(0)
            if people.said.get(drive.id) != said:
                return False
        if outdated:
            people.set_grouped(drive)
        return True

    # --- photos passing by ------------------------------------------------------------

    def wants_photo(self, drive: Drive, node_id: str) -> bool:
        return (self.reader.ready and self.people.enabled(drive) and node_id not in self._reading
                and (self.people.auto(drive) or self._at_work(drive))
                and not self._done(node_id, full=True) and self.people.looks_in(drive, node_id))

    def _at_work(self, drive: Drive) -> bool:
        return any(job is not None and job.running for job in (self.rough.jobs.get(drive.id), self.full.jobs.get(drive.id)))

    async def photo_room(self) -> None:
        while self._bytes >= WAITING_MAX:
            self._room.clear()
            await self._room.wait()

    def on_photo(self, drive: Drive, node_id: str, photo: bytes) -> None:
        if self._bytes >= WAITING_MAX or not self.wants_photo(drive, node_id):
            return
        self._passing.append((drive, node_id, photo))
        self._passed.add(node_id)
        self._bytes += len(photo)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._look_at_passing())

    async def _look_at_passing(self) -> None:
        while self._passing:
            drive, node_id, photo = self._passing.popleft()
            try:
                await self._look(drive, node_id, photo)
            except WorkerError as e:
                log.warning("a photo wasn't looked through for faces: %s", e)
            except Exception:
                log.warning("could not look for faces in %s", node_id, exc_info=True)
            finally:
                self._passed.discard(node_id)
                self._bytes -= len(photo)
                self._room.set()


def _frames(made: int) -> int:
    """How many of a video's preview frames are looked at: the whole levels FRAMES_MAX has room for."""
    while made > FRAMES_MAX:
        made //= 2
    return made


def in_frame(face: Face, at: float) -> Found:
    """A face seen in a larger frame of a video, `at` seconds into it."""
    return Found(face, at, full=face.side >= CLEAR_SIDE and face.sure >= CLEAR_SURE)


def _once_each(found: list[Found]) -> list[Found]:
    """Each person in a video once, where their face is clear, if it is anywhere, and largest. Faces too
    small to know anyone by are left out: there are many, and better ones."""
    kept: list[Found] = []
    for f in sorted((f for f in found if f.face.vector is not None), key=lambda f: (not f.full, -f.face.side)):
        if not any(_alike(f.face, k.face) >= SAME_PERSON for k in kept):
            kept.append(f)
    return kept


def _alike(a: Face, b: Face) -> float:
    return float(a.vector @ b.vector)
