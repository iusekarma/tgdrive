"""The faces found in a drive's photos and videos, and the people they are of.

Only keeping them is done here: faces.py reads faces from pictures. Where a
face is and its vector are sealed with its file's key, people's names with a
key of the drive's. Whose face it is isn't sealed, as which photos are in an
album isn't.

A file is first looked through by its thumbnail, and perhaps later in full.
What is found then takes the place of what was there: a face in the same place
keeps its id, and with it what was said of it by hand. Whose it is by itself is
worked out again once it is seen in the photo, not only in a thumbnail.

A face is clear (KnownFace.clear) or blurry, and a blurry one is only maybe of
who it is with, until someone says so. grouping.py says what follows from that.

What someone said (a name, whose a face is or isn't) can't be made again, so
it goes into the next database snapshot. What the model found can, and waits.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import struct
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass, field
from io import BytesIO
from typing import TYPE_CHECKING

from PIL import Image

from .. import crypto, thumbs
from ..storage import Conflict, Drive, NotFound, Storage, StorageError
from ..thumbs import FACES_LEVEL
from .faces import CUT, MODEL, Face
from .grouping import ENOUGH, VERSION, faces_in_line, in_line
from .models import FACES

if TYPE_CHECKING:
    import numpy as np

log = logging.getLogger("tgdrive.vision")


class CoverError(StorageError):
    """Why there is no sharper picture of someone."""


#: The most faces kept of a file, the largest first.
KEPT = 100
#: Two boxes that share this much of what they cover together are of the same face.
SAME_PLACE = 0.4
#: Two faces of a video this alike are one person, kept once.
SAME_PERSON = 0.5
#: A face cut out is a square of this many pixels, in grids of ACROSS by ACROSS.
CELL = CUT
ACROSS = 8
#: How much around a face is cut out with it, as a share of its longer side.
AROUND = 0.3
NAME_MAX = 100
#: The most names someone can go by besides their own.
OTHER_NAMES_MAX = 50
#: The side of the picture someone is shown by, if it was cut from the photo itself.
COVER = 512
#: How many of someone's faces are looked at for the one to show them by.
COVER_FROM = 8

#: Before the vector: the box, side, sure, moment (nan: none) and cell (-1: none).
_HEAD = struct.Struct("<7fi")

#: KnownFace.clear, of a row of `faces`.
_CLEAR = "(full OR by_hand)"
#: Whether someone said something of a person, a row `p` of `people`.
_KEPT = ("(p.name_enc IS NOT NULL OR p.hidden OR p.cover_face_id IS NOT NULL "
         "OR EXISTS (SELECT 1 FROM faces k WHERE k.person_id = p.id AND (k.by_hand OR k.merged)))")


def _tidied(name: str) -> str:
    return " ".join(name.split())


def model_version() -> str:
    """What vectors are made with. Those of another version can't be compared."""
    return f"{MODEL}:{FACES[MODEL].revision[:12]}"


@dataclass(frozen=True, eq=False)
class Found:
    """A face to be kept."""
    face: Face
    #: Where in a video it is, in seconds; None in a photo or thumbnail.
    moment: float | None = None
    #: Whether it says who someone is (KnownFace.full), where that differs
    #: from face to face; None: as the look at the file was.
    full: bool | None = None


@dataclass(frozen=True, eq=False)
class KnownFace:
    id: str
    node_id: str
    person_id: str | None
    by_hand: bool
    #: Found in the photo itself, not only its thumbnail, or large and sure in a larger frame of a video.
    full: bool
    box: tuple[float, float, float, float]
    side: float
    sure: float
    moment: float | None
    #: Its place among the faces cut out of the file, if it was.
    cell: int | None
    #: None if it is too small to know anyone by, or made with another version of the model.
    vector: "np.ndarray | None" = field(repr=False)
    #: Blurry, but there because someone made two people one: it stays with them.
    merged: bool = False
    #: Someone said it is no face at all: only kept for a later look not to bring it back.
    not_face: bool = False

    @property
    def clear(self) -> bool:
        """It says who someone is. Any other is only maybe of who it is with."""
        return self.full or self.by_hand

    @property
    def seen(self) -> str:
        return "video" if self.moment is not None else "photo" if self.full else "thumbnail"


@dataclass(frozen=True)
class Scan:
    model: str
    full: bool
    frames: int
    readable: bool


@dataclass(frozen=True)
class Person:
    id: str
    name: str | None
    #: What else they go by (a pet name, a handle), to be found by. Only `name` is shown for them.
    other_names: tuple[str, ...]
    hidden: bool
    #: The face chosen to show them by; None if none was.
    cover: str | None
    faces: int
    #: Photos and videos with a clear face of theirs.
    files: int
    #: And those with only blurry ones, so they are maybe in them.
    maybe: int
    #: There is a sharper picture of the cover, cut from the photo itself.
    sharp: bool
    #: Someone said something of them, or they have enough clear faces. Anyone
    #: else is less certain, made of blurry faces mostly.
    sure: bool


def _pack(face: Face, moment: float | None, cell: int | None) -> bytes:
    head = _HEAD.pack(*face.box, face.side, face.sure, math.nan if moment is None else moment, -1 if cell is None else cell)
    return head + (b"" if face.vector is None else face.vector.astype("<f2").tobytes())


def _shared(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """How much of what two boxes cover together both do, from 0 to 1."""
    across = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    down = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    both = max(across, 0) * max(down, 0)
    return both / ((a[2] * a[3] + b[2] * b[3] - both) or 1)


def same_face(face: KnownFace | Face, found: Iterable[Face]) -> Face | None:
    """Which of those found in a better picture of the same thing it is, if any."""
    def fits(f: Face) -> float:
        alike = 0.0 if f.vector is None or face.vector is None else float(f.vector @ face.vector)
        return max(_shared(f.box, face.box), alike)
    best = max(found, key=fits, default=None)
    return best if best is not None and fits(best) >= SAME_PLACE else None


def _same_moment(a: float | None, b: float | None) -> bool:
    return a is b if a is None or b is None else abs(a - b) < 0.05   # it is stored less precisely


def around(box: tuple[float, float, float, float], width: int, height: int) -> tuple[int, int, int, int]:
    """The square to cut from a picture of this size to show a face: left, top, right, bottom."""
    x, y, w, h = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    side = min(max(w, h) * (1 + 2 * AROUND), width, height)
    left = min(max(x + w / 2 - side / 2, 0), width - side)
    top = min(max(y + h / 2 - side / 2, 0), height - side)
    return round(left), round(top), round(left + side), round(top + side)


def _cut(picture: bytes, box: tuple[int, int, int, int]) -> bytes:
    with Image.open(BytesIO(picture)) as im:
        out = im.convert("RGB").crop(box)
    if out.width != CELL:
        out = out.resize((CELL, CELL), Image.Resampling.BICUBIC)
    buf = BytesIO()
    out.save(buf, "WEBP", quality=80)
    return buf.getvalue()


def _grid(cuts: list[bytes]) -> bytes:
    im = Image.new("RGB", (min(len(cuts), ACROSS) * CELL, math.ceil(len(cuts) / ACROSS) * CELL))
    for i, cut in enumerate(cuts):
        im.paste(Image.frombytes("RGB", (CELL, CELL), cut), (i % ACROSS * CELL, i // ACROSS * CELL))
    buf = BytesIO()
    im.save(buf, "PNG")   # made into WebP when stored
    return buf.getvalue()


#: Gets the whole frame of the video a face is in, and where in it the face is; None if it can't be had.
Still = Callable[[KnownFace], Awaitable[tuple[bytes, tuple[float, ...]] | None]]


class People:
    def __init__(self, store: Storage, changed: Callable[[], None] = lambda: None):
        self.store = store
        #: Called when there is something for the next snapshot that could be made again.
        self.changed = changed
        #: How often someone said something of each drive's people, for
        #: grouping to notice that what it went by is no longer so.
        self.said: dict[str, int] = {}
        self._covers: dict[str, str] = {}   # person -> the face picked to show them, if none was chosen
        self._looks: dict[str, int] = {}    # drive id -> how often faces were kept, so any may look different
        self._lines: dict[str, tuple[tuple, list[str]]] = {}   # drive id -> the faces put in line last: which, and how

    def _said(self, drive: Drive) -> None:
        self.said[drive.id] = self.said.get(drive.id, 0) + 1
        self.store.on_change()

    @property
    def conn(self) -> sqlite3.Connection:
        return self.store.conn

    # --- on or off in a drive ---------------------------------------------------

    def enabled(self, drive: Drive) -> bool:
        return self.conn.execute("SELECT 1 FROM face_drives WHERE drive_id = ?", (drive.id,)).fetchone() is not None

    def full(self, drive: Drive) -> bool:
        """Whether photos are looked through themselves, not only their thumbnails."""
        row = self.conn.execute("SELECT full FROM face_drives WHERE drive_id = ?", (drive.id,)).fetchone()
        return row is not None and bool(row["full"])

    def folders(self, drive: Drive) -> list[str] | None:
        """The only folders looked through, with those in them; None: the whole drive."""
        row = self.conn.execute("SELECT folders FROM face_drives WHERE drive_id = ?", (drive.id,)).fetchone()
        return None if row is None or row["folders"] is None else json.loads(row["folders"])

    def auto(self, drive: Drive) -> bool:
        """Whether new files are looked through by themselves, not only when asked for."""
        row = self.conn.execute("SELECT auto FROM face_drives WHERE drive_id = ?", (drive.id,)).fetchone()
        return row is None or bool(row["auto"])

    def set_auto(self, drive: Drive, auto: bool) -> None:
        with self.conn:
            self.conn.execute("UPDATE face_drives SET auto = ? WHERE drive_id = ?", (int(auto), drive.id))
        self.store.on_change()

    def looks_in(self, drive: Drive, node_id: str) -> bool:
        """Whether the file is in a folder looked through, at any depth."""
        folders = self.folders(drive)
        return folders is None or self.conn.execute(
            "WITH RECURSIVE up(id) AS (SELECT parent_id FROM nodes WHERE id = ? UNION "
            "SELECT n.parent_id FROM nodes n JOIN up ON n.id = up.id) SELECT 1 FROM up "
            "WHERE id IN (SELECT value FROM json_each(?))",
            (node_id, json.dumps(folders))).fetchone() is not None

    def enable(self, drive: Drive, full: bool = False, folders: list[str] | None = None) -> None:
        with self.conn:
            self.conn.execute("INSERT INTO face_drives (drive_id, full, folders, created_at, grouped) VALUES (?, ?, ?, ?, ?) "
                              "ON CONFLICT (drive_id) DO UPDATE SET full = excluded.full, folders = excluded.folders",
                              (drive.id, int(full), None if folders is None else json.dumps(folders), int(time.time()), VERSION))
        self.store.on_change()

    def outdated(self, drive: Drive) -> bool:
        """Whether its people were put together by older rules (grouping.VERSION)."""
        row = self.conn.execute("SELECT grouped FROM face_drives WHERE drive_id = ?", (drive.id,)).fetchone()
        return row is not None and row["grouped"] < VERSION

    def set_grouped(self, drive: Drive) -> None:
        with self.conn:
            self.conn.execute("UPDATE face_drives SET grouped = ? WHERE drive_id = ?", (VERSION, drive.id))
        self.changed()

    def confirm_covers(self, drive: Drive) -> None:
        """Faces chosen to show someone by are theirs, as `set_cover` says since."""
        with self.conn:
            self.conn.execute("UPDATE faces SET by_hand = 1, merged = 0 WHERE EXISTS (SELECT 1 FROM people p WHERE "
                              "p.drive_id = ? AND p.cover_face_id = faces.id AND p.id = faces.person_id)", (drive.id,))

    async def disable(self, drive: Drive) -> None:
        """Turns it off, and deletes every face and person in the drive, names too."""
        with self.conn:
            self.conn.execute("DELETE FROM face_drives WHERE drive_id = ?", (drive.id,))
            for table in ("faces", "face_scans"):
                self.conn.execute(f"DELETE FROM {table} WHERE node_id IN (SELECT id FROM nodes WHERE drive_id = ?)",
                                  (drive.id,))
            self.conn.execute("DELETE FROM people WHERE drive_id = ?", (drive.id,))
        self._said(drive)
        await self.store.remove_face_sheets(drive)

    # --- what was found ----------------------------------------------------------

    def scans(self, drive: Drive) -> dict[str, Scan]:
        """The files looked through, by id."""
        return {r["node_id"]: Scan(r["model"], bool(r["full"]), r["frames"], bool(r["readable"]))
                for r in self.conn.execute("SELECT s.* FROM face_scans s JOIN nodes n ON n.id = s.node_id "
                                           "WHERE n.drive_id = ?", (drive.id,))}

    def with_faces(self, drive: Drive) -> set[str]:
        """The files a face was found in."""
        return {r["node_id"] for r in self.conn.execute(
            "SELECT DISTINCT f.node_id FROM faces f JOIN nodes n ON n.id = f.node_id WHERE n.drive_id = ? AND NOT f.not_face", (drive.id,))}

    def mark(self, drive: Drive, node_id: str, full: bool, readable: bool, frames: int = 0) -> None:
        """The file was looked through, or can't be, with nothing to keep: what
        it has stays, and it isn't tried again."""
        if not self.enabled(drive):
            return
        with self.conn:
            self.conn.execute(
                "INSERT INTO face_scans (node_id, model, full, frames, readable) SELECT id, ?, ?, ?, ? FROM nodes "
                "WHERE id = ? AND drive_id = ? ON CONFLICT (node_id) DO UPDATE SET model = excluded.model, "
                "full = MAX(full, excluded.full), frames = excluded.frames, readable = excluded.readable",
                (model_version(), int(full), frames, int(readable), node_id, drive.id))
        self.changed()

    def forget_unreadable(self, node_id: str) -> None:
        """There is a new picture of a file none could be read of before."""
        with self.conn:
            self.conn.execute("DELETE FROM face_scans WHERE node_id = ? AND NOT readable", (node_id,))

    def keep(self, drive: Drive, node_id: str, found: list[Found], full: bool, frames: int = 0,
             readable: bool = True, pictured: bool = False, again: bool = False) -> bool:
        """Stores the faces found in a file, in place of those it had.
        `pictured`: `set_pictures` was given one of each, in the same order.
        `again`: someone asked for this look, so it counts whatever there was before.

        False, with nothing changed, if it is turned off in the drive, the file
        is gone, or it was looked through in full before and this wasn't (unless `again`)."""
        node = self.conn.execute("SELECT wrapped_key FROM nodes WHERE id = ? AND drive_id = ?",
                                 (node_id, drive.id)).fetchone()
        if node is None or not self.enabled(drive):
            return False
        model = model_version()
        scan = self.conn.execute("SELECT model, full FROM face_scans WHERE node_id = ?", (node_id,)).fetchone()
        if scan is not None and scan["full"] and not full and not again and scan["model"] == model:
            return False
        key = drive.keys.unwrap_file_key(node_id, node["wrapped_key"])
        found = found[:KEPT]
        clear = [full if f.full is None else f.full for f in found]
        old = {f.id: f for f in self.of_file(drive, node_id)}
        # Which face is which, the pairs that fit best first.
        pairs = sorted(((_shared(f.face.box, k.box), i, k.id) for i, f in enumerate(found) for k in old.values()
                        if _same_moment(f.moment, k.moment)), reverse=True)
        same: dict[int, str] = {}
        for shared, i, face_id in pairs:
            if shared >= SAME_PLACE and i not in same and face_id not in same.values():
                same[i] = face_id
        # In a video, someone may be kept from another moment this time. What was said of them still holds.
        told = [k for k in old.values() if k.by_hand and k.vector is not None and k.id not in same.values()]
        alike = sorted(((float(f.face.vector @ k.vector), i, k.id) for i, f in enumerate(found) for k in told
                        if i not in same and f.face.vector is not None and (f.moment is not None or k.moment is not None)),
                       reverse=True)
        for how, i, face_id in alike:
            if how >= SAME_PERSON and i not in same and face_id not in same.values():
                same[i] = face_id
        gone = [f for f in old.values() if f.id not in same.values()]
        with self.conn:
            for i, f in enumerate(found):
                face_id = same.get(i) or uuid.uuid4().hex
                blob = crypto.encrypt_face(key, node_id, face_id, _pack(f.face, f.moment, i if pictured else None))
                self.conn.execute(
                    "INSERT INTO faces (id, node_id, full, face_enc) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (id) DO UPDATE SET full = excluded.full, face_enc = excluded.face_enc",
                    (face_id, node_id, int(clear[i]), blob))
            for f in gone:
                if f.by_hand:   # someone knew it, so it stays; its picture may not
                    face = Face(f.box, f.side, f.sure, f.vector)
                    self.conn.execute("UPDATE faces SET face_enc = ? WHERE id = ?",
                                      (crypto.encrypt_face(key, node_id, f.id, _pack(face, f.moment, None)), f.id))
                else:
                    self.conn.execute("DELETE FROM faces WHERE id = ?", (f.id,))
            self.conn.execute(
                "INSERT INTO face_scans (node_id, model, full, frames, readable) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (node_id) DO UPDATE SET model = excluded.model, full = excluded.full, "
                "frames = excluded.frames, readable = excluded.readable",
                (node_id, model, int(full), frames, int(readable)))
            # Seen better now, a face may turn out to be someone else's: it is grouped
            # afresh. The last one of a person someone said something of stays, or
            # there would be nothing left to know them by.
            better = [face_id for i, face_id in same.items() if clear[i] and not old[face_id].full
                      and not old[face_id].by_hand and not old[face_id].merged and old[face_id].person_id is not None]
            for face_id in better:
                self.conn.execute(
                    "UPDATE faces SET person_id = NULL WHERE id = ?1 AND "
                    "(EXISTS (SELECT 1 FROM faces o WHERE o.person_id = faces.person_id AND o.id != ?1) "
                    f"OR NOT EXISTS (SELECT 1 FROM people p WHERE p.id = faces.person_id AND {_KEPT}))", (face_id,))
            self._tidy({f.person_id for f in gone} | {old[face_id].person_id for face_id in better})
        self._looks[drive.id] = self._looks.get(drive.id, 0) + 1
        self.changed()
        return True

    _FACES = ("SELECT f.*, n.wrapped_key, s.model FROM faces f JOIN nodes n ON n.id = f.node_id "
              "LEFT JOIN face_scans s ON s.node_id = f.node_id WHERE n.drive_id = ?")

    def of_file(self, drive: Drive, node_id: str) -> list[KnownFace]:
        """The faces in a file, the largest first, with those that were said not to be any."""
        rows = self.conn.execute(f"{self._FACES} AND f.node_id = ?", (drive.id, node_id)).fetchall()
        return sorted(self._open(drive, rows), key=lambda f: -f.side)

    def of_person(self, drive: Drive, person_id: str) -> list[KnownFace]:
        """A person's faces, the largest first."""
        self._person(drive, person_id)
        rows = self.conn.execute(f"{self._FACES} AND f.person_id = ?", (drive.id, person_id)).fetchall()
        return sorted(self._open(drive, rows), key=lambda f: -f.side)

    async def every(self, drive: Drive) -> list[KnownFace]:
        """Every face in the drive, opened without holding the server up."""
        rows = self.conn.execute(f"{self._FACES} AND NOT f.not_face", (drive.id,)).fetchall()
        return await asyncio.to_thread(self._open, drive, rows)

    @staticmethod
    def _open(drive: Drive, rows: Iterable[sqlite3.Row]) -> list[KnownFace]:
        import numpy as np
        out, model = [], model_version()
        keys: dict[str, bytes] = {}
        for r in rows:
            node_id = r["node_id"]
            try:
                if node_id not in keys:
                    keys[node_id] = drive.keys.unwrap_file_key(node_id, r["wrapped_key"])
                data = crypto.decrypt_face(keys[node_id], node_id, r["id"], r["face_enc"])
            except crypto.BadKey:
                log.error("a face in %s failed its integrity check", node_id)
                continue
            *box, side, sure, moment, cell = _HEAD.unpack_from(data)
            known = len(data) > _HEAD.size and r["model"] == model
            out.append(KnownFace(
                r["id"], node_id, r["person_id"], bool(r["by_hand"]), bool(r["full"]), tuple(box), side, sure,
                None if math.isnan(moment) else moment, None if cell < 0 else cell,
                np.frombuffer(data, "<f2", offset=_HEAD.size).astype(np.float32) if known else None,
                bool(r["merged"]), bool(r["not_face"])))
        return out

    # --- pictures of them ----------------------------------------------------------

    async def set_pictures(self, drive: Drive, node_id: str, cuts: list[bytes]) -> None:
        """Stores the faces cut out of a file (Face.cut), in place of those it
        had. They are kept in Telegram, as thumbnails are."""
        cuts = cuts[:KEPT]
        size = ACROSS * ACROSS
        parts = [cuts[i:i + size] for i in range(0, len(cuts), size)]
        for part, some in enumerate(parts):
            await self.store.set_sheet(drive, node_id, FACES_LEVEL, part, await asyncio.to_thread(_grid, some))
        # If it was turned off meanwhile, these came too late to be deleted with the rest.
        await self.store.remove_face_sheets(drive, node_id, first=len(parts) if self.enabled(drive) else 0)

    async def picture(self, drive: Drive, face_id: str, sharp: bool = False) -> bytes | None:
        """A face to show, as WebP: as it was cut out, or else from the photo's
        thumbnail. None if there is neither. `sharp`: the larger picture of someone's
        cover, if this is one and has it."""
        if sharp:
            row = self.conn.execute(
                "SELECT c.* FROM people_covers c JOIN people p ON p.id = c.person_id AND p.cover_face_id = c.face_id "
                "WHERE p.drive_id = ? AND c.face_id = ?", (drive.id, face_id)).fetchone()
            if row is not None:
                try:
                    return drive.keys.open_cover(row["person_id"], face_id, row["picture_enc"])
                except crypto.BadKey:
                    log.error("the picture of person %s failed its integrity check", row["person_id"])
        rows = self.conn.execute(f"{self._FACES} AND f.id = ?", (drive.id, face_id)).fetchall()
        if not rows:
            raise NotFound("no such face")
        opened = self._open(drive, rows)
        if not opened:
            return None
        face = opened[0]
        if face.cell is not None:
            part, i = divmod(face.cell, ACROSS * ACROSS)
            sheet = await self.store.sheet(drive, face.node_id, FACES_LEVEL, part)
            if sheet is not None:
                left, top = i % ACROSS * CELL, i // ACROSS * CELL
                return await asyncio.to_thread(_cut, sheet, (left, top, left + CELL, top + CELL))
        if face.moment is not None:
            return None
        thumb = await self.store.thumbnail(drive, face.node_id)
        if thumb is None:
            return None
        with Image.open(BytesIO(thumb)) as im:
            size = im.size
        return await asyncio.to_thread(_cut, thumb, around(face.box, *size))

    # --- people ----------------------------------------------------------------------

    def _person(self, drive: Drive, person_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM people WHERE id = ? AND drive_id = ?", (person_id, drive.id)).fetchone()
        if row is None:
            raise NotFound("no such person")
        return row

    def check_faces(self, drive: Drive, face_ids: Collection[str]) -> None:
        got = self.conn.execute(
            "SELECT COUNT(*) FROM faces f JOIN nodes n ON n.id = f.node_id "
            "WHERE n.drive_id = ? AND f.id IN (SELECT value FROM json_each(?))",
            (drive.id, json.dumps(list(face_ids)))).fetchone()[0]
        if got != len(set(face_ids)):
            raise NotFound("no such face")

    def name_of(self, drive: Drive, person_id: str) -> str | None:
        return self._name(drive, self._person(drive, person_id))

    def _name(self, drive: Drive, row: sqlite3.Row) -> str | None:
        if row["name_enc"] is None:
            return None
        try:
            return drive.keys.open_person(row["id"], row["name_enc"])
        except crypto.BadKey:
            log.error("the name of person %s failed its integrity check", row["id"])
            return None

    def _other_names(self, drive: Drive, row: sqlite3.Row) -> list[str]:
        if row["other_names_enc"] is None:
            return []
        try:
            return json.loads(drive.keys.open_other_names(row["id"], row["other_names_enc"]))
        except crypto.BadKey:
            log.error("the other names of person %s failed their integrity check", row["id"])
            return []

    def _all_names(self, drive: Drive, row: sqlite3.Row) -> list[str]:
        """Their name, if they have one, then what else they go by."""
        name = self._name(drive, row)
        return ([] if name is None else [name]) + self._other_names(drive, row)

    def _set_other_names(self, drive: Drive, person_id: str, name: str | None, others: Iterable[str]) -> None:
        """Each once, in any case, and not `name` itself. For within a transaction."""
        once: dict[str, str] = {}
        for other in map(_tidied, others):
            once.setdefault(other.casefold(), other)
        once.pop("", None)
        once.pop((name or "").casefold(), None)
        kept = list(once.values())[:OTHER_NAMES_MAX]
        self.conn.execute("UPDATE people SET other_names_enc = ? WHERE id = ?",
                          (drive.keys.seal_other_names(person_id, json.dumps(kept).encode()) if kept else None, person_id))

    def people(self, drive: Drive, among: Collection[str]) -> list[Person]:
        """Everyone in the files `among` (the photos and videos not in the
        trash), those in the most first. Someone with a name is there even if
        in none."""
        counts: dict[str, int] = {}
        sure: dict[str, set[str]] = {}    # the files with a clear face of each
        seen: dict[str, set[str]] = {}    # and with any
        for r in self.conn.execute(f"SELECT person_id, node_id, {_CLEAR} AS clear FROM faces WHERE person_id IN "
                                   "(SELECT id FROM people WHERE drive_id = ?)", (drive.id,)):
            if r["node_id"] in among:
                counts[r["person_id"]] = counts.get(r["person_id"], 0) + 1
                seen.setdefault(r["person_id"], set()).add(r["node_id"])
                if r["clear"]:
                    sure.setdefault(r["person_id"], set()).add(r["node_id"])
        established = self.established(drive)
        sharp = {r["person_id"] for r in self.conn.execute(
            "SELECT c.person_id FROM people_covers c JOIN people p ON p.id = c.person_id AND p.cover_face_id = c.face_id "
            "WHERE p.drive_id = ?", (drive.id,))}
        out = []
        for row in self.conn.execute("SELECT * FROM people WHERE drive_id = ? ORDER BY created_at, id", (drive.id,)):
            person_id = row["id"]
            if person_id in seen or row["name_enc"] is not None:
                files = len(sure.get(person_id, ()))
                out.append(Person(person_id, self._name(drive, row), tuple(self._other_names(drive, row)),
                                  bool(row["hidden"]), row["cover_face_id"],
                                  counts.get(person_id, 0), files, len(seen.get(person_id, ())) - files, person_id in sharp,
                                  person_id in established))
        return sorted(out, key=lambda p: (-p.files, -p.maybe))

    async def _sums(self, drive: Drive, among: Collection[str]) -> dict[str, "np.ndarray"]:
        """What each person looks like: the sum of their clear faces' vectors
        (or the blurry ones', with no others), in the files `among`. Those with
        no face to compare are left out."""
        rows = [r for r in self.conn.execute(f"{self._FACES} AND f.person_id IS NOT NULL", (drive.id,))
                if r["node_id"] in among]

        def add() -> dict[str, np.ndarray]:
            by: dict[bool, dict[str, np.ndarray]] = {True: {}, False: {}}
            for f in self._open(drive, rows):
                if f.vector is not None:
                    sums = by[f.clear]
                    sums[f.person_id] = sums[f.person_id] + f.vector if f.person_id in sums else f.vector
            return by[False] | by[True]
        return await asyncio.to_thread(add)

    async def likeness(self, drive: Drive, of: str, among: Collection[str]) -> dict[str, float]:
        """How much everyone looks like `of`, a face or a person, up to 1.
        Nothing if that is too small to tell, or in none of the files `among`."""
        import numpy as np
        rows = self.conn.execute(f"{self._FACES} AND f.id = ?", (drive.id, of)).fetchall()
        if not rows:
            self._person(drive, of)
        sums = await self._sums(drive, among)
        wanted = next((f.vector for f in self._open(drive, rows)), None) if rows else sums.get(of)
        if wanted is None:
            return {}
        size = float(np.linalg.norm(wanted))
        return {person_id: float(v @ wanted) / (float(np.linalg.norm(v)) * size or 1) for person_id, v in sums.items()}

    async def alike(self, drive: Drive, people: list[Person], among: Collection[str]) -> list[Person]:
        """The same people, those who look alike next to each other: the first,
        then whoever is most like them, then most like that one, and so on.
        Those hidden come after the others, in a line of their own, as they are
        shown apart; and last those with no face to compare in the files `among`."""
        sums = await self._sums(drive, among)

        def order() -> dict[str, int]:
            line = []
            for hidden in (False, True):
                line += in_line({p.id: sums[p.id] for p in people if p.hidden == hidden and p.id in sums})
            return {person_id: i for i, person_id in enumerate(line)}
        place = await asyncio.to_thread(order)
        return sorted(people, key=lambda p: place.get(p.id, len(place)))

    async def covers(self, drive: Drive, among: Collection[str], keep: bool = True) -> dict[str, str]:
        """The face to show each person by, in the files `among`: the one
        chosen, or else a large one of theirs, clear if any is. `keep`: the one picked is to stay."""
        theirs: dict[str, list[sqlite3.Row]] = {}
        chosen: dict[str, str | None] = {}
        for r in self.conn.execute("SELECT f.id, f.node_id, f.person_id, f.full OR f.by_hand AS clear, p.cover_face_id FROM faces f "
                                   "JOIN people p ON p.id = f.person_id WHERE p.drive_id = ?", (drive.id,)):
            if r["node_id"] in among:
                theirs.setdefault(r["person_id"], []).append(r)
                chosen[r["person_id"]] = r["cover_face_id"]
        out, look = {}, []
        for person_id, faces in theirs.items():
            if chosen[person_id] in {r["id"] for r in faces}:
                out[person_id] = chosen[person_id]
                continue
            faces = [r for r in faces if r["clear"]] or faces
            ids = sorted(r["id"] for r in faces)
            if self._covers.get(person_id) in ids:
                out[person_id] = self._covers[person_id]
            else:   # each has to be opened to see how large it is, so only a few are
                look += ids[:COVER_FROM]
        if look:
            rows = self.conn.execute(f"{self._FACES} AND f.id IN (SELECT value FROM json_each(?))",
                                     (drive.id, json.dumps(look))).fetchall()
            best: dict[str, KnownFace] = {}
            for face in await asyncio.to_thread(self._open, drive, rows):
                if face.person_id is not None and (face.person_id not in best or face.side > best[face.person_id].side):
                    best[face.person_id] = face
            picked = {person_id: face.id for person_id, face in best.items()}
            if keep:
                self._covers.update(picked)
            out.update(picked)
        return out

    def files_of(self, drive: Drive, person_id: str, maybe: bool = False) -> set[str]:
        """The files a person is in: those with a clear face of theirs, or with any,
        if they are less certain, or with `maybe`."""
        self._person(drive, person_id)
        only = "" if maybe or person_id not in self.established(drive) else f"AND {_CLEAR}"
        return {r["node_id"] for r in self.conn.execute(
            f"SELECT DISTINCT node_id FROM faces WHERE person_id = ? {only}", (person_id,))}

    def names(self, drive: Drive) -> dict[str, list[str]]:
        """All the names of the people in each file, those hidden, and those only maybe in it, left out."""
        out: dict[str, list[str]] = {}
        for row in self.conn.execute("SELECT * FROM people WHERE drive_id = ? AND name_enc IS NOT NULL AND NOT hidden",
                                     (drive.id,)).fetchall():
            names = self._all_names(drive, row)
            if names:
                for node_id in self.files_of(drive, row["id"]):
                    out.setdefault(node_id, []).extend(names)
        return out

    def in_file(self, drive: Drive, node_id: str) -> list[dict]:
        """The faces in a file, for people to see: those of someone first, then the largest."""
        out = self._told(drive, [f for f in self.of_file(drive, node_id) if not f.not_face])
        return sorted(out, key=lambda f: (f["person"] is None, f["nobody"], not f["known"]))

    def _told(self, drive: Drive, faces: Iterable[KnownFace]) -> list[dict]:
        """What people are told of these faces: whose they are, above all."""
        names = {r["id"]: self._name(drive, r)
                 for r in self.conn.execute("SELECT * FROM people WHERE drive_id = ?", (drive.id,))}
        return [{"id": f.id, "person": f.person_id, "name": names.get(f.person_id),
                 "nobody": f.by_hand and f.person_id is None, "known": f.vector is not None, "moment": f.moment,
                 "maybe": f.person_id is not None and not f.clear, "seen": f.seen}
                for f in faces]

    async def listed(self, drive: Drive, files: list[str], loose: bool, offset: int, limit: int, person: str | None = None,
                     maybe: bool = False, removed: bool = False, order: str = "files", unnamed: bool = False) -> tuple[int, list[dict]]:
        """How many faces were found in these files, and some of them, each with
        its `file`. `loose`: only those that are of
        no one yet, and weren't said to be of nobody. `unnamed`: those, and the ones
        of someone without a name. `person`: only theirs.
        `maybe`: only those that are maybe of who they are with. `removed`: only
        those said not to be faces, which are left out otherwise.

        `order`: "files", as these are given; "alike", those that look alike next
        to each other, whatever file they are in; or "files_alike", the files as
        given, and in each of them those alike next to each other."""
        if person is not None:
            self._person(drive, person)
        place = {node_id: i for i, node_id in enumerate(files)}
        found = [r for r in self.conn.execute(
            "SELECT f.id, f.node_id, f.person_id, f.by_hand, f.full OR f.by_hand AS clear, p.name_enc IS NOT NULL AS named "
            "FROM faces f JOIN nodes n ON n.id = f.node_id LEFT JOIN people p ON p.id = f.person_id WHERE n.drive_id = ? AND f.not_face = ?", (drive.id, int(removed)))
            if r["node_id"] in place and not (loose and (r["person_id"] is not None or r["by_hand"]))
            and not (unnamed and (r["named"] or (r["person_id"] is None and r["by_hand"])))
            and (person is None or r["person_id"] == person) and not (maybe and (r["person_id"] is None or r["clear"]))]
        found.sort(key=lambda r: (place[r["node_id"]], r["id"]))
        if order == "files":
            ids = [r["id"] for r in found]
        else:
            ids = await self._in_line(drive, [(r["node_id"], r["id"]) for r in found], by_file=order == "files_alike")
        ids = ids[offset:offset + limit]
        rows = self.conn.execute(f"{self._FACES} AND f.id IN (SELECT value FROM json_each(?))",
                                 (drive.id, json.dumps(ids))).fetchall()
        faces = {f.id: f for f in self._open(drive, rows)}
        faces = [faces[i] for i in ids if i in faces]
        return len(found), [{**told, "file": f.node_id} for f, told in zip(faces, self._told(drive, faces))]

    async def _in_line(self, drive: Drive, faces: list[tuple[str, str]], by_file: bool) -> list[str]:
        """These faces (file and id, by file), alike ones next to each other: all of them, or in
        each file, going on from the one before. Those with nothing to compare come last.
        Kept for the next page of them. It goes by looks alone, so naming some moves none."""
        which = (by_file, self._looks.get(drive.id, 0), tuple(face_id for _, face_id in faces))
        kept = self._lines.get(drive.id)
        if kept is not None and kept[0] == which:
            return kept[1]
        rows = self.conn.execute(f"{self._FACES} AND f.id IN (SELECT value FROM json_each(?))",
                                 (drive.id, json.dumps(which[2]))).fetchall()

        def line() -> list[str]:
            import numpy as np
            vectors = {f.id: f.vector for f in self._open(drive, rows) if f.vector is not None}
            groups: dict[str | None, list[str]] = {}
            for node_id, face_id in faces:
                groups.setdefault(node_id if by_file else None, []).append(face_id)
            out, last = [], None
            for group in groups.values():
                known = [i for i in group if i in vectors]
                if known:
                    known = [known[i] for i in faces_in_line(np.stack([vectors[i] for i in known]), last)]
                    last = vectors[known[-1]]
                out += known + [i for i in group if i not in vectors]
            return out
        ids = await asyncio.to_thread(line)
        self._lines[drive.id] = (which, ids)
        return ids

    def create(self, drive: Drive, name: str | None = None) -> str:
        """Someone new, with no faces yet. Their id."""
        person_id = uuid.uuid4().hex
        with self.conn:
            self.conn.execute("INSERT INTO people (id, drive_id, created_at) VALUES (?, ?, ?)",
                              (person_id, drive.id, int(time.time())))
        if name is not None:
            self.rename(drive, person_id, name)
        return person_id

    def rename(self, drive: Drive, person_id: str, name: str | None) -> None:
        """Without a name, what else they went by goes too."""
        row = self._person(drive, person_id)
        name = _tidied(name or "")
        if len(name) > NAME_MAX:
            raise Conflict(f"a name can be at most {NAME_MAX} characters long")
        with self.conn:
            self.conn.execute("UPDATE people SET name_enc = ? WHERE id = ?",
                              (drive.keys.seal_person(person_id, name) if name else None, person_id))
            self._set_other_names(drive, person_id, name, self._other_names(drive, row) if name else ())
        self._said(drive)

    def call_also(self, drive: Drive, person_id: str, others: Collection[str]) -> None:
        """What else they go by, in place of what there was: to be found by, for someone with a name."""
        row = self._person(drive, person_id)
        others = [_tidied(o) for o in others]
        if any(others) and row["name_enc"] is None:
            raise Conflict("someone needs a name before they can have others")
        if len(others) > OTHER_NAMES_MAX:
            raise Conflict(f"someone can have at most {OTHER_NAMES_MAX} other names")
        if any(len(o) > NAME_MAX for o in others):
            raise Conflict(f"a name can be at most {NAME_MAX} characters long")
        with self.conn:
            self._set_other_names(drive, person_id, self._name(drive, row), others)
        self._said(drive)

    def hide(self, drive: Drive, person_id: str, hidden: bool) -> None:
        self._person(drive, person_id)
        with self.conn:
            self.conn.execute("UPDATE people SET hidden = ? WHERE id = ?", (int(hidden), person_id))
        self._said(drive)

    def set_cover(self, drive: Drive, person_id: str, face_id: str | None) -> None:
        """Shows them by this face, which says too that it is theirs. None: by whichever is picked."""
        self._person(drive, person_id)
        if face_id is not None and self.conn.execute(
                "SELECT 1 FROM faces WHERE id = ? AND person_id = ?", (face_id, person_id)).fetchone() is None:
            raise NotFound("that face isn't theirs")
        with self.conn:
            self.conn.execute("UPDATE people SET cover_face_id = ? WHERE id = ?", (face_id, person_id))
            self.conn.execute("UPDATE faces SET by_hand = 1, merged = 0 WHERE id = ?", (face_id,))
        self._said(drive)

    def shown_by(self, person_id: str, face_id: str) -> bool:
        """Whether that is the face someone chose for them, still."""
        return self.conn.execute("SELECT 1 FROM people WHERE id = ? AND cover_face_id = ?", (person_id, face_id)).fetchone() is not None

    def _chosen(self, drive: Drive, person_id: str) -> KnownFace | None:
        face_id = self._person(drive, person_id)["cover_face_id"]
        rows = self.conn.execute(f"{self._FACES} AND f.id = ?", (drive.id, face_id)).fetchall() if face_id is not None else []
        return next(iter(self._open(drive, rows)), None)

    def cover_now(self, drive: Drive, person_id: str, frame: bool) -> str:
        """Whether there is a larger picture of their chosen cover ("sharp"), one could be got
        ("wanted"), or there is only the small one ("small"): of a face in a video, unless its `frame` was asked
        for. Without that, any frame had before is dropped."""
        face = self._chosen(drive, person_id)
        if face is None:
            return "small"
        had = self.conn.execute("SELECT 1 FROM people_covers WHERE person_id = ? AND face_id = ?", (person_id, face.id)).fetchone()
        try:
            entry = self.store.stat(drive, face.node_id)
        except StorageError:
            return "small"
        if frame or thumbs.can_generate(entry.name, entry.size):
            return "sharp" if had else "wanted"
        if had:
            with self.conn:
                self.conn.execute("DELETE FROM people_covers WHERE person_id = ?", (person_id,))
            self.store.on_change()
        return "small"

    async def sharpen_cover(self, drive: Drive, person_id: str, still: Still | None = None) -> bool:
        """Reads the photo their chosen cover is in, for a sharper picture of it
        than the small one every face has. For one in a video, `still` gets the frame and where the
        face is in it. Whether there is one now: not without that, nor if another was chosen
        meanwhile. Raises CoverError if it can't be had, with the small one left to show."""
        now = self.cover_now(drive, person_id, still is not None)
        face = self._chosen(drive, person_id)
        if now != "wanted" or face is None:
            return now == "sharp"
        face_id, box = face.id, face.box
        try:
            entry = self.store.stat(drive, face.node_id)
            if thumbs.can_generate(entry.name, entry.size):
                # As any read of a photo, this one also teaches whatever else isn't known of it.
                photo = b"".join([piece async for piece in self.store.download(drive, face.node_id)])
            else:
                got = await still(face) if still is not None else None
                if got is None:
                    raise CoverError("The frame couldn't be read from the video, or the face isn't clear in it")
                photo, box = got
            picture = await self.store.cut_photo(photo, lambda width, height: around(box, width, height), COVER)
        except CoverError:
            raise
        except (StorageError, crypto.BadKey, thumbs.BadImage) as e:
            log.warning("no sharper picture could be made of a face in %s", face.node_id, exc_info=True)
            raise CoverError("The photo or video it is in couldn't be read") from e
        with self.conn:
            # Unless another was chosen, or they or the face are gone, meanwhile.
            done = self.conn.execute(
                "INSERT INTO people_covers (person_id, face_id, picture_enc) SELECT id, cover_face_id, ? FROM people "
                "WHERE id = ? AND cover_face_id = ? ON CONFLICT (person_id) DO UPDATE SET "
                "face_id = excluded.face_id, picture_enc = excluded.picture_enc",
                (drive.keys.seal_cover(person_id, face_id, picture), person_id, face_id)).rowcount > 0
        if done:
            self.store.on_change()
        return done

    def named(self, drive: Drive, name: str) -> str | None:
        """Who goes by this name already, in any case: whoever has it as
        their name, before anyone it is another name of."""
        wanted, also = _tidied(name).casefold(), None
        for row in self.conn.execute("SELECT * FROM people WHERE drive_id = ? AND name_enc IS NOT NULL "
                                     "ORDER BY created_at, id", (drive.id,)).fetchall():
            if (self._name(drive, row) or "").casefold() == wanted:
                return row["id"]
            if also is None and wanted in map(str.casefold, self._other_names(drive, row)):
                also = row["id"]
        return also

    def merge(self, drive: Drive, person_id: str, others: Collection[str]) -> None:
        """They are all one person: `person_id`, who keeps their name, or
        gets the first of the others' if they have none. The other names any
        of them had find them from now on."""
        into = self._person(drive, person_id)
        rows = [self._person(drive, other) for other in dict.fromkeys(others) if other != person_id]
        name = self._name(drive, into) or next(filter(None, (self._name(drive, r) for r in rows)), None)
        names = [n for r in (into, *rows) for n in self._all_names(drive, r)]
        with self.conn:
            for r in rows:
                # Said by hand from now on, so that grouping doesn't part them again. That was said
                # of the people, though, not of each blurry face: those stay too, but as maybes.
                self.conn.execute(f"UPDATE faces SET person_id = ?, by_hand = {_CLEAR}, merged = NOT {_CLEAR} "
                                  "WHERE person_id = ?", (person_id, r["id"]))
                # Whoever isn't one of them isn't the other either.
                self.conn.execute("INSERT OR IGNORE INTO faces_apart (face_id, person_id) "
                                  "SELECT face_id, ?1 FROM faces_apart WHERE person_id = ?2", (person_id, r["id"]))
                self.conn.execute("DELETE FROM people WHERE id = ?", (r["id"],))
            self.conn.execute("DELETE FROM faces_apart WHERE person_id = ?1 AND face_id IN "
                              "(SELECT id FROM faces WHERE person_id = ?1)", (person_id,))
            if name is not None:
                self.conn.execute("UPDATE people SET name_enc = ? WHERE id = ?",
                                  (drive.keys.seal_person(person_id, name), person_id))
                self._set_other_names(drive, person_id, name, names)
        self._said(drive)

    def delete(self, drive: Drive, person_id: str) -> None:
        """Forgets the person. Their faces stay, to be grouped afresh."""
        self._person(drive, person_id)
        with self.conn:
            self.conn.execute("UPDATE faces SET person_id = NULL, by_hand = 0, merged = 0 WHERE person_id = ?", (person_id,))
            self.conn.execute("DELETE FROM people WHERE id = ?", (person_id,))
        self._said(drive)

    # --- whose a face is ---------------------------------------------------------------

    def assign(self, drive: Drive, face_ids: Collection[str], person_id: str | None) -> None:
        """Someone said whose these faces are; None: nobody to know."""
        self.check_faces(drive, face_ids)
        if person_id is not None:
            self._person(drive, person_id)
        ids = json.dumps(list(face_ids))
        with self.conn:
            before = self._owners(ids)
            # `merged` only matters again if this is taken back (`unsay`).
            self.conn.execute("UPDATE faces SET person_id = ?1, by_hand = 1, not_face = 0, merged = merged AND person_id IS ?1 "
                              "WHERE id IN (SELECT value FROM json_each(?2))",
                              (person_id, ids))
            self.conn.execute("DELETE FROM faces_apart WHERE person_id = ? AND face_id IN (SELECT value FROM json_each(?))",
                              (person_id, ids))
            self._uncover(ids)
            self._tidy(before - {person_id})
        self._said(drive)

    def unsay(self, drive: Drive, face_ids: Collection[str], person_id: str) -> None:
        """Takes back that these faces are, or aren't, this person's: they are
        only maybe theirs again. One seen in its photo since is grouped afresh."""
        self.check_faces(drive, face_ids)
        self._person(drive, person_id)
        ids = json.dumps(list(face_ids))
        with self.conn:
            before = self._owners(ids)
            self.conn.execute("DELETE FROM faces_apart WHERE person_id = ? AND face_id IN (SELECT value FROM json_each(?))",
                              (person_id, ids))
            self.conn.execute("UPDATE faces SET person_id = CASE WHEN full THEN NULL ELSE ? END, by_hand = 0, not_face = 0 "
                              "WHERE id IN (SELECT value FROM json_each(?))", (person_id, ids))
            self._uncover(ids)
            self._tidy(before - {person_id})
        self._said(drive)

    def remove(self, drive: Drive, face_ids: Collection[str]) -> None:
        """Someone said these aren't faces at all. They show nowhere from now on,
        and a later look at their files doesn't bring them back; `restore` does."""
        self.check_faces(drive, face_ids)
        ids = json.dumps(list(face_ids))
        with self.conn:
            before = self._owners(ids)
            self.conn.execute("UPDATE faces SET person_id = NULL, by_hand = 1, merged = 0, not_face = 1 "
                              "WHERE id IN (SELECT value FROM json_each(?))", (ids,))
            self._uncover(ids)
            self._tidy(before)
        self._said(drive)

    def restore(self, drive: Drive, face_ids: Collection[str]) -> None:
        """They are faces after all, of no one yet: to be grouped afresh."""
        self.check_faces(drive, face_ids)
        with self.conn:
            self.conn.execute("UPDATE faces SET by_hand = 0, not_face = 0 WHERE not_face AND id IN (SELECT value FROM json_each(?))",
                              (json.dumps(list(face_ids)),))
        self._said(drive)

    def reject_in(self, drive: Drive, person_id: str, node_ids: Collection[str]) -> int:
        """Someone said the person isn't in these files. How many faces that was."""
        self._person(drive, person_id)
        faces = [r["id"] for r in self.conn.execute(
            "SELECT id FROM faces WHERE person_id = ? AND node_id IN (SELECT value FROM json_each(?))",
            (person_id, json.dumps(list(node_ids))))]
        if faces:
            self.reject(drive, faces)
        return len(faces)

    def reject(self, drive: Drive, face_ids: Collection[str]) -> None:
        """Someone said these faces aren't of the person they are with. They
        may be grouped with anyone else."""
        self.check_faces(drive, face_ids)
        ids = json.dumps(list(face_ids))
        with self.conn:
            before = self._owners(ids)
            self.conn.execute("INSERT OR IGNORE INTO faces_apart (face_id, person_id) SELECT id, person_id FROM faces "
                              "WHERE person_id IS NOT NULL AND id IN (SELECT value FROM json_each(?))", (ids,))
            self.conn.execute("UPDATE faces SET person_id = NULL, by_hand = 0, merged = 0 "
                              "WHERE person_id IS NOT NULL AND id IN (SELECT value FROM json_each(?))", (ids,))
            self._uncover(ids)
            self._tidy(before)
        self._said(drive)

    def apart(self, drive: Drive) -> set[tuple[str, str]]:
        """Each face and person it was said not to be."""
        return {(r["face_id"], r["person_id"]) for r in self.conn.execute(
            "SELECT a.* FROM faces_apart a JOIN people p ON p.id = a.person_id WHERE p.drive_id = ?", (drive.id,))}

    def kept(self, drive: Drive) -> set[str]:
        """The people someone said something of, whom grouping doesn't make one."""
        return {r["id"] for r in self.conn.execute(
            f"SELECT id FROM people p WHERE drive_id = ? AND {_KEPT}", (drive.id,))}

    def established(self, drive: Drive) -> set[str]:
        """Those, and whoever has enough clear faces. Anyone else is less certain."""
        return self.kept(drive) | {r["person_id"] for r in self.conn.execute(
            f"SELECT person_id FROM faces WHERE {_CLEAR} AND person_id IN (SELECT id FROM people WHERE drive_id = ?) "
            "GROUP BY person_id HAVING COUNT(*) >= ?", (drive.id, ENOUGH))}

    def count(self, drive: Drive) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM people WHERE drive_id = ?", (drive.id,)).fetchone()[0]

    def absorb(self, drive: Drive, same: dict[str, str]) -> None:
        """Grouping found that these people are others there are: who, by whom
        they were. Unlike `merge`, none of it is by hand."""
        kept = self.kept(drive)
        with self.conn:
            for old, person_id in same.items():
                self._person(drive, person_id)
                if old in kept:
                    continue
                self.conn.execute("UPDATE faces SET person_id = ? WHERE person_id = ?", (person_id, old))
                self.conn.execute("INSERT OR IGNORE INTO faces_apart (face_id, person_id) "
                                  "SELECT face_id, ?1 FROM faces_apart WHERE person_id = ?2", (person_id, old))
                self.conn.execute("DELETE FROM people WHERE id = ? AND drive_id = ?", (old, drive.id))
        if same:
            self.changed()

    def group(self, drive: Drive, whose: dict[str, str | None], new: Collection[str] = ()) -> int:
        """What grouping made of faces: whose each is (None: nobody's), those in `new`
        being people there weren't. Leaves alone what was said by hand, and what is
        gone meanwhile. How many it changed."""
        changed = 0
        with self.conn:
            self.conn.executemany("INSERT OR IGNORE INTO people (id, drive_id, created_at) VALUES (?, ?, ?)",
                                  [(p, drive.id, int(time.time())) for p in new])
            before: set[str | None] = set()
            for face_id, person_id in whose.items():
                row = self.conn.execute(
                    "SELECT f.person_id FROM faces f JOIN nodes n ON n.id = f.node_id "
                    "WHERE f.id = ? AND n.drive_id = ? AND NOT f.by_hand AND NOT f.merged", (face_id, drive.id)).fetchone()
                if row is None or row["person_id"] == person_id:
                    continue
                if person_id is not None and self.conn.execute(
                        "SELECT 1 FROM people p WHERE p.id = ?1 AND p.drive_id = ?2 AND NOT EXISTS (SELECT 1 FROM "
                        "faces_apart WHERE face_id = ?3 AND person_id = ?1)", (person_id, drive.id, face_id)).fetchone() is None:
                    continue
                before.add(row["person_id"])
                self.conn.execute("UPDATE faces SET person_id = ? WHERE id = ?", (person_id, face_id))
                changed += 1
            self._uncover(json.dumps(list(whose)))
            self._tidy(before | set(new))
        if changed:
            self.changed()
        return changed

    def _owners(self, ids: str) -> set[str | None]:
        return {r["person_id"] for r in self.conn.execute(
            "SELECT DISTINCT person_id FROM faces WHERE id IN (SELECT value FROM json_each(?))", (ids,))}

    def _uncover(self, ids: str) -> None:
        """No one is shown by a face that isn't theirs any more."""
        self.conn.execute(
            "UPDATE people SET cover_face_id = NULL WHERE cover_face_id IN (SELECT value FROM json_each(?)) AND NOT EXISTS "
            "(SELECT 1 FROM faces WHERE faces.id = people.cover_face_id AND faces.person_id = people.id)", (ids,))

    def _tidy(self, person_ids: set[str | None]) -> None:
        """Deletes those of them no face is left of, unless someone named or hid them."""
        self.conn.executemany(
            "DELETE FROM people WHERE id = ?1 AND name_enc IS NULL AND NOT hidden "
            "AND NOT EXISTS (SELECT 1 FROM faces WHERE person_id = ?1)", [(p,) for p in person_ids if p is not None])
