"""Searching a drive's photos and videos by what is in them.

A model (CLIP) turns a picture into a vector, and words into one close to
those of pictures they describe. A photo's vector is made from its thumbnail,
a video's from its thumbnail and the frames of its first preview sheet, so
nothing is downloaded whole for it unless a photo has no thumbnail yet; then
Storage.thumbnail reads it once, and learns whatever else isn't known of it.

It is off in a drive until turned on there. Vectors say what is in a photo,
so they are sealed with its key, like its thumbnail. To search, a drive's are
opened into memory, and dropped when the drive is locked or after KEPT seconds.

Which model is used is one setting for the server. Vectors of different
models can't be compared: after a change every file is looked at again, and
until then only those done with the new one are found.

What is left to do is worked out from the database (`missing`), not kept in a
queue: after an upload, when previews were made of a video, when a drive is
opened and when a model is downloaded, `nudge` has it worked out again. So a
restart, or files from before this was turned on, need nothing special.
"""
from __future__ import annotations

import asyncio
import json
import logging
import struct
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image

from .. import crypto
from ..gallery import Gallery, Item, media_kind
from ..music.scan import TagScanner
from ..storage import Conflict, Drive, NotFound, Storage, StorageError, TransportUnavailable
from ..videosheets import COLUMNS, PER_PART, frame_time, level_frames
from .client import Worker, WorkerError, missing_packages
from .models import CATALOG, Models

if TYPE_CHECKING:
    import numpy as np   # optional, so only imported where it is used

log = logging.getLogger("tgdrive.vision")

#: Seconds from an upload to looking at what is new: its thumbnail comes
#: after it, and more files usually do.
NUDGE = 45.0
#: Seconds a drive's vectors stay in memory after a search.
KEPT = 600.0
#: The most a search finds.
FOUND_MAX = 300
#: How far below the best match the last one may be, for words and for photos like another.
TEXT_SPREAD, LIKE_SPREAD = 0.1, 0.3
#: How far the closest match asked for moves the floor, in spreads.
MATCH_SHIFT = 0.6
#: A video's frame this like one already kept adds nothing.
SAME_FRAME = 0.9
QUERIES_KEPT = 32


def _pack(times: list[float | None], vectors: "np.ndarray") -> bytes:
    head = json.dumps(times).encode()
    return struct.pack(">I", len(head)) + head + vectors.astype("<f2").tobytes()


def _unpack(blob: bytes) -> tuple[list[float | None], "np.ndarray"]:
    import numpy as np
    n = struct.unpack(">I", blob[:4])[0]
    times = json.loads(blob[4:4 + n])
    return times, np.frombuffer(blob, "<f2", offset=4 + n).reshape(len(times), -1)


def _outline(blob: bytes) -> tuple[list[float | None], int]:
    """The times in what _pack made, and how many numbers each vector has; needs no numpy."""
    n = struct.unpack(">I", blob[:4])[0]
    times = json.loads(blob[4:4 + n])
    return times, (len(blob) - 4 - n) // 2 // len(times) if times else 0


def cut_frames(sheet: bytes, plan: dict, level: int = 0, part: int = 0) -> list[tuple[float, bytes]]:
    """The frames of one part of a video's preview, its first unless said, each with its time in seconds."""
    out, w, h = [], plan["w"], plan["h"]
    with Image.open(BytesIO(sheet)) as im:
        im = im.convert("RGB")
    for m in range(min(level_frames(plan["base"], level) - part * PER_PART, PER_PART)):
        left, top = (m % COLUMNS) * w, (m // COLUMNS) * h
        if left + w > im.width or top + h > im.height:
            break
        buf = BytesIO()
        im.crop((left, top, left + w, top + h)).save(buf, "BMP")
        out.append((round(frame_time(plan, level, part * PER_PART + m), 2), buf.getvalue()))
    return out


@dataclass(frozen=True)
class Match:
    id: str
    score: float
    #: Where in a video it is, in seconds; None for a photo or a video's thumbnail.
    moment: float | None


@dataclass
class _Vectors:
    """A drive's vectors, opened."""
    model: str
    files: dict[str, tuple[list[float | None], "np.ndarray"]]
    #: All of them as one matrix, with each file's id and first row; None after a change.
    matrix: tuple[list[str], "np.ndarray", "np.ndarray"] | None = None
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)


class VectorScanner(TagScanner):
    """One job per drive making vectors; see TagScanner."""
    noun = "file"
    parallel = 2   # one's picture is fetched while the other's is looked at

    def __init__(self, search: "VisionSearch"):
        super().__init__(search.store)
        self.search = search

    def failure(self, error: Exception) -> str:
        return str(error) if isinstance(error, WorkerError) else super().failure(error)

    async def read(self, drive: Drive, node_id: str, again: bool = False) -> str:
        return await self.search.look_at(drive, node_id)


class VisionSearch:
    def __init__(self, store: Storage, gallery: Gallery, models: Models, worker: Worker,
                 on: bool = True, changed: Callable[[], None] = lambda: None,
                 vectors_changed: Callable[[], None] = lambda: None):
        self.store = store
        self.gallery = gallery
        self.models = models
        self.worker = worker
        #: Called when there is something new for the database snapshot.
        self.changed = changed
        #: Called when vectors were stored or deleted: they are backed up apart.
        self.vectors_changed = vectors_changed
        self.lacking = missing_packages() if on else []
        self.available = on and not self.lacking
        self.scanner = VectorScanner(self)
        self._opened: dict[str, _Vectors] = {}            # by drive id
        self._opening: dict[str, asyncio.Lock] = {}
        self._late: dict[str, dict] = {}                  # files done while their drive's vectors were being opened
        self._queries: OrderedDict[tuple[str, str], "np.ndarray"] = OrderedDict()
        self._nudged: dict[str, asyncio.TimerHandle] = {}
        self._waiting: dict[str, Drive] = {}              # drives to go on with once the model is downloaded
        #: Set by SharpFrames: whether a video has larger frames coming, and to give up a drive's.
        self.coming: Callable[[str], bool] = lambda node_id: False
        self.drop_coming: Callable[[Drive], None] = lambda drive: None
        models.on_ready = self._model_ready
        store.on_drive_opened.append(self.nudge)

    async def stop(self) -> None:
        self.store.on_drive_opened.remove(self.nudge)
        for timer in self._nudged.values():
            timer.cancel()
        self._nudged.clear()
        await self.scanner.stop()
        await self.models.stop()
        await self.worker.stop()
        for drive_id in list(self._opened):
            self.forget(drive_id)

    # --- settings -------------------------------------------------------------

    @property
    def model(self) -> str | None:
        """The id of the model in use; None until one is chosen."""
        row = self.store.conn.execute("SELECT model FROM vision WHERE id = 1").fetchone()
        return row["model"] if row and row["model"] in CATALOG else None

    @property
    def ready(self) -> bool:
        model = self.model
        return self.available and model is not None and self.models.installed(model)

    def status(self) -> dict:
        return {"available": self.available, "lacking": self.lacking, "model": self.model, "ready": self.ready,
                "models": self.models.list()}

    def _check(self) -> None:
        if not self.available:
            raise Conflict("searching by content isn't set up on this server")

    def use(self, model_id: str) -> None:
        """Chooses the model, and downloads it if it isn't here."""
        self._check()
        if model_id not in CATALOG:
            raise NotFound("no such model")
        if model_id != self.model:
            with self.store.conn:
                self.store.conn.execute("INSERT INTO vision (id, model) VALUES (1, ?) "
                                        "ON CONFLICT (id) DO UPDATE SET model = excluded.model", (model_id,))
            for drive_id, job in list(self.scanner.jobs.items()):
                self._waiting[drive_id] = job.drive
                self.scanner.cancel(drive_id)
            for drive_id in list(self._opened):
                self.forget(drive_id)
            self.changed()
        if self.models.installed(model_id):
            self._model_ready(model_id)
        else:
            self.models.download(model_id)

    def _model_ready(self, model_id: str) -> None:
        if model_id == self.model:
            waiting, self._waiting = self._waiting, {}
            for drive in waiting.values():
                self.nudge(drive, 0)

    async def remove_model(self, model_id: str) -> None:
        if model_id not in CATALOG:
            raise NotFound("no such model")
        if model_id == self.model:
            for drive_id, job in list(self.scanner.jobs.items()):
                self._waiting[drive_id] = job.drive
                self.scanner.cancel(drive_id)
            await self.worker.close()
        await self.models.remove(model_id)

    def enabled(self, drive: Drive) -> bool:
        return self.store.conn.execute("SELECT 1 FROM vision_drives WHERE drive_id = ?",
                                       (drive.id,)).fetchone() is not None

    def enable(self, drive: Drive) -> None:
        self._check()
        with self.store.conn:
            self.store.conn.execute("INSERT OR IGNORE INTO vision_drives (drive_id, created_at) VALUES (?, ?)",
                                    (drive.id, int(time.time())))
        self.changed()
        self.nudge(drive, 0)

    def auto(self, drive: Drive) -> bool:
        """Whether new files are looked at by themselves, not only when asked for."""
        row = self.store.conn.execute("SELECT auto FROM vision_drives WHERE drive_id = ?", (drive.id,)).fetchone()
        return row is None or bool(row["auto"])

    def set_auto(self, drive: Drive, auto: bool) -> None:
        """Turning it on also looks at what came meanwhile; off lets work under way finish."""
        self._check()
        if not self.enabled(drive):
            raise Conflict("searching by content is off in this drive")
        with self.store.conn:
            self.store.conn.execute("UPDATE vision_drives SET auto = ? WHERE drive_id = ?", (int(auto), drive.id))
        self.changed()
        if auto:
            self.nudge(drive, 0)
        elif (timer := self._nudged.pop(drive.id, None)) is not None:
            timer.cancel()

    def look_now(self, drive: Drive) -> None:
        """Looks at whatever is still to be looked at, however new files are treated."""
        self._check()
        if not self.enabled(drive):
            raise Conflict("searching by content is off in this drive")
        self.scanner.resume(drive)
        if (timer := self._nudged.pop(drive.id, None)) is not None:
            timer.cancel()
        if self.ready:
            self._due(drive)
        else:
            self._waiting[drive.id] = drive

    def disable(self, drive: Drive) -> None:
        """Turns it off in the drive, and deletes every vector of its files."""
        self.cancel(drive)
        with self.store.conn:
            self.store.conn.execute("DELETE FROM vision_drives WHERE drive_id = ?", (drive.id,))
            self.store.conn.execute("DELETE FROM vectors WHERE node_id IN (SELECT id FROM nodes WHERE drive_id = ?)",
                                    (drive.id,))
        self.changed()
        self.vectors_changed()

    def cancel(self, drive: Drive) -> None:
        """Stops all work on the drive, for when it is turned off there or deleted."""
        self.drop_coming(drive)   # first, as it nudges
        timer = self._nudged.pop(drive.id, None)
        if timer is not None:
            timer.cancel()
        self._waiting.pop(drive.id, None)
        self.scanner.cancel(drive)
        self.forget(drive.id)

    # --- what is left to do ----------------------------------------------------

    def _survey(self, drive: Drive) -> tuple[list[str], list[str], int]:
        """Files to look at, the newest first; those with no picture that can be
        looked at; and how many files there are, in hidden folders too."""
        model, store = self.model, self.store
        items = self.gallery.items(drive)
        done = {r["node_id"]: r for r in store.conn.execute(
            "SELECT v.node_id, v.model, v.frames, v.vectors_enc IS NULL AS empty FROM vectors v "
            "JOIN nodes n ON n.id = v.node_id WHERE n.drive_id = ?", (drive.id,))}
        missing, blank = [], []
        for item in items:
            if self.coming(item.id):
                continue
            row = done.get(item.id)
            if row is not None and row["model"] == model:
                if item.sheet and not row["frames"]:
                    missing.append(item.id)   # done from its thumbnail, and there are frames now
                elif row["empty"]:
                    blank.append(item.id)
            elif item.kind == "image" or item.sheet or store.has_thumbnail(item.id):
                missing.append(item.id)
            else:
                blank.append(item.id)
        return missing, blank, len(items)

    def missing(self, drive: Drive) -> list[str]:
        return self._survey(drive)[0]

    def without_picture(self, drive: Drive) -> list[str]:
        """Videos there is neither a thumbnail nor a preview of yet, other than those none can be made of."""
        blank = set(self._survey(drive)[1]) - self.store.without_sheet_for_good(drive)
        return [i.id for i in self.gallery.items(drive) if i.id in blank and i.kind == "video"]

    def drive_status(self, drive: Drive) -> dict:
        if not self.enabled(drive):
            return {"enabled": False, "auto": True, "job": None, "task": None, "total": len(self.gallery.items(drive)), "missing": 0, "blank": 0}
        missing, blank, total = self._survey(drive)
        return {"enabled": True, "auto": self.auto(drive), "job": self.scanner.status(drive), "task": f"vision:{drive.id}", "total": total, "missing": len(missing),
                "blank": len(blank)}

    def debug_details(self, drive: Drive, node_id: str) -> dict | None:
        """What is stored of a photo or video for searching by content, for
        TGDRIVE_DEBUG; None for anything else. `state` is "done", "missing"
        (not looked at yet), "outdated" (done with another model), "partial"
        (a video done before it had preview frames) or "blank" (no picture of
        it could be read)."""
        entry = self.store.stat(drive, node_id)
        kind = media_kind(entry.name, entry.size) if entry.kind == "file" else None
        if kind is None:
            return None
        row = self.store.conn.execute(
            "SELECT v.model, v.frames, v.vectors_enc, n.wrapped_key FROM vectors v JOIN nodes n ON n.id = v.node_id "
            "WHERE v.node_id = ?", (node_id,)).fetchone()
        out = {"enabled": self.enabled(drive), "model_in_use": self.model, "state": "missing", "model": None,
               "frames": None, "vectors": 0, "dimensions": None, "moments": [], "sealed_bytes": None, "error": None}
        if row is None:
            return out
        blob = row["vectors_enc"]
        out.update(model=row["model"], frames=row["frames"], sealed_bytes=len(blob) if blob is not None else None)
        try:
            if blob is not None:
                key = drive.keys.unwrap_file_key(node_id, row["wrapped_key"])
                times, out["dimensions"] = _outline(crypto.decrypt_vectors(key, node_id, blob))
                out["vectors"], out["moments"] = len(times), [t for t in times if t is not None]
            has_frames = kind == "video" and (self.store.info(drive, node_id).get("sheets") or {}).get("levels", 0) > 0
        except crypto.BadKey as e:   # the rest should still show
            out["error"], has_frames = repr(e), False
        out["state"] = ("outdated" if row["model"] != self.model else "partial" if has_frames and not row["frames"]
                        else "blank" if blob is None else "done")
        return out

    def new_picture(self, drive: Drive, node_id: str) -> None:
        """A browser sent the file's thumbnail: it may be one nothing could be made of before."""
        with self.store.conn:
            self.store.conn.execute("DELETE FROM vectors WHERE node_id = ? AND vectors_enc IS NULL", (node_id,))
        self.nudge(drive)

    def nudge(self, drive: Drive, delay: float = NUDGE) -> None:
        """Something may be new in the drive: it is looked at `delay` seconds from
        now, unless new files wait to be asked for there. 0: it was asked for."""
        if not self.available or not self.enabled(drive) or (delay and not self.auto(drive)):
            return
        if not self.ready:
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
            if self.ready and self.enabled(drive):
                missing = self.missing(drive)
                if missing:
                    self.scanner.add(drive, missing)
        except (StorageError, crypto.BadKey):
            log.warning("could not see what is new in drive %s", drive.name, exc_info=True)

    # --- making vectors ----------------------------------------------------------

    def _files(self, model_id: str) -> dict[str, str]:
        model = CATALOG[model_id]
        return {part: self.models.path(model, part) for part in model.files}

    async def _vectors(self, model_id: str, op: str, parts: list[bytes]) -> tuple[list[int], "np.ndarray"]:
        import numpy as np
        if not self.models.installed(model_id):
            raise WorkerError("the model isn't downloaded")
        bad, data = await self.worker.ask(self._files(model_id), op, parts)
        return bad, np.frombuffer(data, np.float32).reshape(len(parts) if data else 0, -1 if data else 1)

    async def look_at(self, drive: Drive, node_id: str) -> str:
        """Makes and stores one file's vectors: "done", "skipped" or "failed", as TagScanner.read."""
        store, model = self.store, self.model
        if model is None or self.coming(node_id):
            return "skipped"
        try:
            entry = store.stat(drive, node_id)
            kind = media_kind(entry.name, entry.size) if entry.kind == "file" else None
            row = store.conn.execute("SELECT model, frames FROM vectors WHERE node_id = ?", (node_id,)).fetchone()
            plan = (store.info(drive, node_id).get("sheets") or {}) if kind == "video" else {}
            has_frames = plan.get("levels", 0) > 0
            if kind is None or (row is not None and row["model"] == model and (row["frames"] or not has_frames)):
                return "skipped"
            pictures: list[tuple[float | None, bytes]] = []
            thumb = await store.thumbnail(drive, node_id)
            if thumb is not None:
                pictures.append((None, thumb))
            sheet = await store.sheet(drive, node_id, 0, 0) if has_frames else None
            if sheet is not None:
                pictures += await asyncio.to_thread(cut_frames, sheet, plan)
        except crypto.BadKey:
            log.error("the thumbnail of %s failed its integrity check", node_id)
            return "failed"
        except NotFound:
            return "skipped"   # deleted meanwhile
        except TransportUnavailable:
            raise   # the job stops, to go on later
        except StorageError:
            log.warning("%s could not be read to look at it", node_id, exc_info=True)
            return "failed"
        if not pictures:
            if kind == "image":   # one no thumbnail can be made of; remembered, so it isn't tried each time
                self._keep(drive, node_id, model, 0, [], None)
            return "skipped"
        bad, vectors = await self._vectors(model, "images", [p for _, p in pictures])
        if self.coming(node_id):
            return "skipped"   # larger frames began to come meanwhile
        return self._keep_apart(drive, node_id, model, len(pictures) - (thumb is not None),
                                [(at, vectors[i]) for i, (at, _) in enumerate(pictures) if i not in bad])

    def wants_frames(self, drive: Drive) -> str | None:
        """The model to look at larger frames of a video with while its preview
        is made; None if they aren't wanted. A video searched already may have
        been looked at by its preview only, so one made again is looked at again."""
        return self.model if self.ready and self.enabled(drive) and self.auto(drive) else None

    async def vector(self, model: str, picture: bytes) -> "np.ndarray | None":
        """One picture's, or None if it can't be read. Raises WorkerError."""
        bad, vectors = await self._vectors(model, "images", [picture])
        return None if bad else vectors[0]

    async def keep_frames(self, drive: Drive, node_id: str, model: str, seen: list[tuple[float, "np.ndarray"]]) -> None:
        """Stores the vectors of a video's larger frames, and of its thumbnail, if there is one."""
        first = None
        try:
            thumb = await self.store.thumbnail(drive, node_id)
            first = await self.vector(model, thumb) if thumb is not None else None
        except (StorageError, crypto.BadKey):
            log.info("video %s is searched without its thumbnail", node_id, exc_info=True)
        self._keep_apart(drive, node_id, model, len(seen), ([(None, first)] if first is not None else []) + seen)

    def _keep_apart(self, drive: Drive, node_id: str, model: str, frames: int,
                    seen: "list[tuple[float | None, np.ndarray]]") -> str:
        """Stores those vectors that aren't much like one before them."""
        times, kept = [], []
        for at, vector in seen:
            if any(float(vector @ v) > SAME_FRAME for v in kept):
                continue
            times.append(at)
            kept.append(vector)
        if self.model != model or not self.enabled(drive):
            return "skipped"   # changed or turned off meanwhile
        import numpy as np
        if not self._keep(drive, node_id, model, frames, times, np.stack(kept) if kept else None):
            return "skipped"
        return "done" if kept else "failed"

    def _keep(self, drive: Drive, node_id: str, model: str, frames: int, times: list[float | None],
              vectors: "np.ndarray | None") -> bool:
        """Stores a file's vectors; False if it was deleted meanwhile."""
        conn = self.store.conn
        node = conn.execute("SELECT wrapped_key FROM nodes WHERE id = ? AND drive_id = ?", (node_id, drive.id)).fetchone()
        if node is None:
            return False
        blob = None
        if vectors is not None:
            key = drive.keys.unwrap_file_key(node_id, node["wrapped_key"])
            blob = crypto.encrypt_vectors(key, node_id, _pack(times, vectors))
        with conn:
            conn.execute("INSERT INTO vectors (node_id, model, frames, vectors_enc) VALUES (?, ?, ?, ?) "
                         "ON CONFLICT (node_id) DO UPDATE SET model = excluded.model, frames = excluded.frames, "
                         "vectors_enc = excluded.vectors_enc", (node_id, model, frames, blob))
        if vectors is not None:
            fresh = (times, vectors.astype("<f2"))
            if drive.id in self._late:
                self._late[drive.id][node_id] = fresh
            opened = self._opened.get(drive.id)
            if opened is not None and opened.model == model:
                opened.files[node_id] = fresh
                opened.matrix = None
        self.vectors_changed()
        return True

    # --- searching ---------------------------------------------------------------

    def forget(self, drive_id: str) -> None:
        """Drops the drive's vectors from memory."""
        opened = self._opened.pop(drive_id, None)
        if opened is not None and opened.timer is not None:
            opened.timer.cancel()

    async def _open(self, drive: Drive, model: str) -> _Vectors:
        async with self._opening.setdefault(drive.id, asyncio.Lock()):
            opened = self._opened.get(drive.id)
            if opened is None or opened.model != model:
                self.forget(drive.id)
                late = self._late[drive.id] = {}
                try:
                    rows = self.store.conn.execute(
                        "SELECT v.node_id, v.vectors_enc, n.wrapped_key FROM vectors v JOIN nodes n ON n.id = v.node_id "
                        "WHERE n.drive_id = ? AND v.model = ? AND v.vectors_enc IS NOT NULL", (drive.id, model)).fetchall()
                    files = await asyncio.to_thread(self._decrypt, drive, rows)
                finally:
                    del self._late[drive.id]
                opened = self._opened[drive.id] = _Vectors(model, {**files, **late})
            if opened.timer is not None:
                opened.timer.cancel()
            opened.timer = asyncio.get_running_loop().call_later(KEPT, self.forget, drive.id)
            return opened

    @staticmethod
    def _decrypt(drive: Drive, rows: list) -> dict:
        files = {}
        for r in rows:
            try:
                key = drive.keys.unwrap_file_key(r["node_id"], r["wrapped_key"])
                files[r["node_id"]] = _unpack(crypto.decrypt_vectors(key, r["node_id"], r["vectors_enc"]))
            except crypto.BadKey:
                log.error("the vectors of %s failed their integrity check", r["node_id"])
        return files

    async def _query(self, model: str, words: str) -> "np.ndarray":
        """The vector of what is searched for. The last few are kept: each page of results asks again."""
        key = (model, words)
        if key not in self._queries:
            self._queries[key] = (await self._vectors(model, "text", [words.encode()]))[1]
            while len(self._queries) > QUERIES_KEPT:
                self._queries.popitem(last=False)
        self._queries.move_to_end(key)
        return self._queries[key]

    async def find(self, drive: Drive, items: list[Item], words: str | None = None,
                   like: str | None = None, match: float = 0.0) -> list[tuple[Item, Match]]:
        """Those of `items` that `words` describe, or that are like the file
        `like`, the best match first. `match`: from -1, weaker matches too, to 1, only close ones."""
        self._check()
        if not self.ready:
            raise Conflict("the model isn't downloaded yet")
        if not self.enabled(drive):
            raise Conflict("searching by content is off in this drive")
        model = CATALOG[self.model]
        opened = await self._open(drive, model.id)
        if like is not None:
            self.store.stat(drive, like)
            if like not in opened.files:
                raise Conflict("that file hasn't been looked at yet")
            wanted, floor, spread = opened.files[like][1], model.like_floor, LIKE_SPREAD
        else:
            wanted, floor, spread = await self._query(model.id, " ".join(words.split())), model.text_floor, TEXT_SPREAD
        # Both: where the best match is far above the floor, the spread is what leaves the rest out.
        floor, spread = floor + match * MATCH_SHIFT * spread, spread * 2 ** -match
        by_id = {i.id: i for i in items if i.id != like}
        matches = await asyncio.to_thread(self._rank, opened, wanted, by_id.keys(), floor, spread)
        return [(by_id[m.id], m) for m in matches]

    @staticmethod
    def _rank(opened: _Vectors, wanted: "np.ndarray", among, floor: float, spread: float) -> list[Match]:
        import numpy as np
        matrix = opened.matrix
        if matrix is None:
            files = dict(opened.files)   # it may gain some meanwhile
            if not files:
                return []
            starts = np.cumsum([0] + [len(times) for times, _ in files.values()])[:-1]
            matrix = (list(files), starts, np.concatenate([v for _, v in files.values()]).astype(np.float32))
            if len(files) == len(opened.files):
                opened.matrix = matrix
        ids, starts, vectors = matrix
        scores = (vectors @ wanted.astype(np.float32).T).max(axis=1)
        best = np.maximum.reduceat(scores, starts)
        out: list[Match] = []
        for i in np.argsort(-best):
            score = float(best[i])
            if score < floor or len(out) == FOUND_MAX or (out and score < out[0].score - spread):
                break
            if ids[i] in among:
                times = opened.files[ids[i]][0]
                at = int(np.argmax(scores[starts[i]:starts[i] + len(times)]))
                out.append(Match(ids[i], round(score, 4), times[at]))
        return out
