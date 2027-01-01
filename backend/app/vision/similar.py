"""Photos and videos that are alike, for a person to compare: copies that were
resized, compressed again or cropped, and shots of the same thing.

Files with the same contents have the same content hash, and are
Storage.duplicates' business. These differ in every byte. The vectors files
are searched by say which look alike, and those that do are listed (ALIKE).

Two shots of a burst look as alike as a photo and its copy, though. With
OpenCV installed, photos' vectors only make a shortlist, and the thumbnails of
each pair on it are then lined up and compared by their pixels, in worker.py:
what is listed then is the same picture. Videos are listed by their looks
either way.

It runs only when asked. What was found of each pair is kept (the table
`alike`), so the next time only new photos are compared. Nothing is ever
trashed by it: it suggests, and a person may say two aren't the same.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .. import crypto
from ..gallery import Item
from ..music.scan import TagScanner
from ..storage import Conflict, Drive, StorageError, TransportUnavailable
from .client import Worker, WorkerError, missing_packages
from .models import CATALOG
from .search import VisionSearch

if TYPE_CHECKING:
    import numpy as np   # optional, so only imported where it is used

log = logging.getLogger("tgdrive.vision")

#: At most this many others are compared with a photo for its own sake.
NEIGHBOURS = 20
#: Photos whose likeness to all others is worked out at once: 100 MB for 50,000 of them.
BLOCK = 500
#: Groups are joined through pairs, so a burst of shots can chain into one. A larger one is shown as its pairs.
GROUP_MAX = 6
#: `same` in the table: two that only look alike; nothing compared their pixels.
ALIKE = 2
#: How far the closeness asked for moves Model.twin_floor: from -1, looser, to 1. Pairs are kept from the loosest on.
CLOSENESS = 0.06
#: What worker.py answers for a pair it couldn't read a picture of.
UNREAD = 2


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


@dataclass(frozen=True)
class Group:
    #: The one to keep first: the most pixels, then the largest, then the oldest.
    ids: list[str]
    #: Which were found to be the same.
    pairs: list[tuple[str, str]]
    #: Bytes of all but the first.
    wasted: int
    #: Found to be one picture by their pixels; else they look alike.
    checked: bool


class PairScanner(TagScanner):
    """One job per drive comparing photos with those on their shortlists; see TagScanner."""
    noun = "photo"
    parallel = 2   # one's thumbnails are fetched while the other's are compared

    def __init__(self, similar: "SimilarPhotos"):
        super().__init__(similar.store)
        self.similar = similar

    def failure(self, error: Exception) -> str:
        return str(error) if isinstance(error, WorkerError) else super().failure(error)

    async def read(self, drive: Drive, node_id: str, again: bool = False) -> str:
        return await self.similar.compare(drive, node_id)

    def cancel(self, drive: Drive | str) -> None:
        super().cancel(drive)
        self.similar.drop(drive if isinstance(drive, str) else drive.id)


class SimilarPhotos:
    def __init__(self, search: VisionSearch, worker: Worker):
        self.search = search
        self.store = search.store
        self.gallery = search.gallery
        #: Of its own, so a search needn't wait for it, and its memory doesn't hold the model.
        self.worker = worker
        self.available = search.available
        #: Whether photos are compared by their pixels too.
        self.checks = self.available and not missing_packages(("cv2",))
        self.scanner = PairScanner(self)
        #: By drive id: each photo to compare, with which.
        self._others: dict[str, dict[str, list[str]]] = {}
        #: By drive id: the shortlist being made.
        self._listing: dict[str, asyncio.Task] = {}
        self._errors: dict[str, str] = {}

    async def stop(self) -> None:
        listing = list(self._listing.values())
        for task in listing:
            task.cancel()
        await asyncio.gather(*listing, return_exceptions=True)
        await self.scanner.stop()
        await self.worker.stop()

    def status(self, drive: Drive) -> dict:
        """`lacking`: packages the server hasn't; `checks`: photos are compared
        by their pixels; `ready`: the drive can be searched by content."""
        return {"available": self.available, "lacking": self.search.lacking, "checks": self.checks,
                "ready": self.available and self.search.ready and self.search.enabled(drive),
                "listing": drive.id in self._listing, "error": self._errors.get(drive.id),
                "job": self.scanner.status(drive), "task": f"alike:{drive.id}"}

    # --- the shortlist ----------------------------------------------------------

    def look(self, drive: Drive) -> None:
        """Lists what looks alike, and compares the photos that weren't before. Going on with a job there is, if any."""
        if not self.available:
            raise Conflict("searching by content isn't set up on this server")
        if not self.search.enabled(drive):
            raise Conflict("searching by content is off in this drive")
        if not self.search.ready:
            raise Conflict("the model isn't downloaded yet")
        job = self.scanner.jobs.get(drive.id)
        if job is not None and (job.todo or job.running):
            self.scanner.resume(drive)
            return
        if drive.id in self._listing:
            return
        self._errors.pop(drive.id, None)
        task = self._listing[drive.id] = asyncio.create_task(self._list(drive))
        task.add_done_callback(lambda done: self._listing.get(drive.id) is done and self._listing.pop(drive.id))

    async def _list(self, drive: Drive) -> None:
        try:
            await self._list_alike(drive, ("video",) if self.checks else ("image", "video"))
            others = await self._shortlist(drive) if self.checks else {}
        except Exception as e:
            log.warning("could not see which photos look alike in drive %s", drive.name, exc_info=True)
            self._errors[drive.id] = str(e) or type(e).__name__
            return
        if others:
            self._others[drive.id] = others
            self.scanner.add(drive, list(others))

    def _contents(self, drive: Drive) -> dict[str, bytes | str]:
        """What tells each file's contents apart: its hash, or its id while it has none. Those in the trash too."""
        return {r["id"]: r["content_hash"] or r["id"] for r in self.store.conn.execute(
            "SELECT id, content_hash FROM nodes WHERE drive_id = ? AND kind = 'file' ORDER BY created_at, rowid",
            (drive.id,))}

    async def _vectors(self, drive: Drive, kind: str) -> tuple[list[str], list["np.ndarray"]]:
        """Each photo or video looked at, one of each contents, in upload order (as their thumbnails are packed)."""
        opened = await self.search._open(drive, self.search.model)
        wanted = {i.id for i in self.gallery.items(drive) if i.kind == kind and i.id in opened.files}
        ids, seen = [], set()
        for node_id, contents in self._contents(drive).items():
            if node_id in wanted and contents not in seen:
                seen.add(contents)
                ids.append(node_id)
        return ids, [opened.files[i][1] for i in ids]

    async def _list_alike(self, drive: Drive, kinds: tuple[str, ...]) -> None:
        """Finds afresh the files that look alike, and keeps them in place of those found before."""
        import numpy as np
        floor = CATALOG[self.search.model].twin_floor - CLOSENESS
        found: list[tuple[str, str, float]] = []
        for kind in kinds:
            ids, vectors = await self._vectors(drive, kind)
            if len(ids) < 2:
                continue
            starts = np.cumsum([0] + [len(v) for v in vectors])
            matrix = await asyncio.to_thread(lambda: np.concatenate(vectors).astype(np.float32))
            near: dict[tuple[int, int], float] = {}
            for first, last in blocks(starts):   # a block at a time, so it can be cancelled
                near |= await asyncio.to_thread(likeness, matrix, starts, first, last, floor)
            for (i, j), score in near.items():
                # Both ways round: all of a short video can be in a long one, and little of the long one in it.
                if i < j and (back := near.get((j, i))) is not None:
                    found.append((*_pair(ids[i], ids[j]), min(score, back)))
        with self.store.conn as conn:
            conn.execute("DELETE FROM alike WHERE same = ? AND NOT chosen AND a IN (SELECT id FROM nodes WHERE drive_id = ?)",
                         (ALIKE, drive.id))
            conn.executemany(
                "INSERT OR IGNORE INTO alike (a, b, same, score) SELECT ?1, ?2, ?3, ?4 WHERE "
                "(SELECT COUNT(*) FROM nodes WHERE id IN (?1, ?2) AND drive_id = ?5) = 2",
                [(a, b, ALIKE, score, drive.id) for a, b, score in found])

    async def _shortlist(self, drive: Drive) -> dict[str, list[str]]:
        import numpy as np
        model = CATALOG[self.search.model]
        ids, each = await self._vectors(drive, "image")
        if len(ids) < 2:
            return {}
        vectors = await asyncio.to_thread(lambda: np.stack([v[0] for v in each]).astype(np.float32))
        done = {(r["a"], r["b"]) for r in self.store.conn.execute(
            "SELECT a, b FROM alike JOIN nodes ON nodes.id = a WHERE drive_id = ? AND same != ?", (drive.id, ALIKE))}
        out: dict[str, list[str]] = {}
        for start in range(0, len(ids), BLOCK):   # a block at a time, so it can be cancelled
            for i, near in await asyncio.to_thread(nearest, vectors, start, model.alike_floor):
                for j in near:
                    pair = _pair(ids[i], ids[j])
                    if pair not in done:
                        done.add(pair)
                        out.setdefault(ids[i], []).append(ids[j])
        return out

    # --- comparing ----------------------------------------------------------------

    async def _thumbnail(self, drive: Drive, node_id: str) -> bytes | None:
        try:
            return await self.store.thumbnail(drive, node_id)
        except TransportUnavailable:
            raise   # the job stops, to go on later
        except crypto.BadKey:
            log.error("the thumbnail of %s failed its integrity check", node_id)
        except StorageError:   # deleted meanwhile, or it can't be read
            log.info("%s could not be read to compare it", node_id, exc_info=True)
        return None

    async def compare(self, drive: Drive, node_id: str) -> str:
        """Compares a photo with those on its shortlist, and keeps what is found: as TagScanner.read."""
        others = self._others.get(drive.id, {}).get(node_id)
        if not others:
            return "skipped"
        mine = await self._thumbnail(drive, node_id)
        outcome = "failed"
        if mine is not None:
            thumbs = {o: t for o in others if (t := await self._thumbnail(drive, o)) is not None}
            if thumbs:
                _, found = await self.worker.ask({}, "same", [mine, *thumbs.values()])
                self._keep(drive, {_pair(node_id, o): same for o, same in zip(thumbs, found) if same != UNREAD})
                outcome = "done"
        self._others.get(drive.id, {}).pop(node_id, None)   # only now: a job that stopped asks again
        return outcome

    def _keep(self, drive: Drive, found: dict[tuple[str, str], int]) -> None:
        """Pairs with a file deleted meanwhile are left out. Those a person set apart stay so."""
        with self.store.conn as conn:
            conn.executemany(
                "INSERT INTO alike (a, b, same) SELECT ?1, ?2, ?3 WHERE "
                "(SELECT COUNT(*) FROM nodes WHERE id IN (?1, ?2) AND drive_id = ?4) = 2 "
                "ON CONFLICT (a, b) DO UPDATE SET same = excluded.same, score = NULL",
                [(a, b, int(same), drive.id) for (a, b), same in found.items()])

    # --- what was found -------------------------------------------------------------

    def _joined(self, drive: Drive, closeness: float, folder: str | None, elsewhere: bool) -> list[tuple[list[Item], list[tuple[str, str]], bool]]:
        """Files joined by pairs found the same, or that look alike enough,
        with those pairs, and whether their pixels were compared. Of files
        with the same contents only the first uploaded is in it, and stands
        for the others, those in the trash too."""
        inside = {i.id for i in self.gallery.within(drive, folder)}
        live = {i.id: i for i in self.gallery.items(drive) if elsewhere or i.id in inside}
        contents = self._contents(drive)
        first: dict[bytes | str, str] = {}
        for node_id, c in contents.items():
            if node_id in live:
                first.setdefault(c, node_id)
        model = CATALOG.get(self.search.model)
        floor = (model.twin_floor if model else 0) + closeness * CLOSENESS
        said: dict[tuple[str, str], tuple[int, int]] = {}
        for r in self.store.conn.execute(
                "SELECT a, b, same, chosen FROM alike JOIN nodes ON nodes.id = a "
                "WHERE drive_id = ? AND (same = 1 OR chosen OR (same = ? AND score >= ?))", (drive.id, ALIKE, floor)):
            a, b = first.get(contents.get(r["a"])), first.get(contents.get(r["b"]))
            if a is not None and b is not None and a != b:
                # Of two answers for the same contents, that a person set them apart is the one that counts.
                said[_pair(a, b)] = max(said.get(_pair(a, b), (0, 0)), (r["chosen"], r["same"]))
        pairs = [pair for pair, (apart, same) in said.items() if same and not apart]
        group: dict[str, set[str]] = {}
        for a, b in pairs:
            small, large = sorted((group.get(a, {a}), group.get(b, {b})), key=len)
            large |= small
            for node_id in (*small, a, b):
                group[node_id] = large
        of: dict[int, list[tuple[str, str]]] = defaultdict(list)
        for a, b in pairs:
            of[id(group[a])].append((a, b))
        return [([live[i] for i in g], of[key], all(said[pair][1] != ALIKE for pair in of[key]))
                for key, g in {id(g): g for g in group.values()}.items() if not inside.isdisjoint(g)]

    def groups(self, drive: Drive, closeness: float = 0.0, folder: str | None = None,
               elsewhere: bool = False) -> list[Group]:
        """Files that are the same picture or look alike, those with the most
        to gain first. `closeness`: from -1, looser, to 1, for those that only look alike.
        Only files in `folder`, or with `elsewhere` also those anywhere that are like one in it."""
        added = {node_id: n for n, node_id in enumerate(self._contents(drive))}

        def made(items: list[Item], pairs: list[tuple[str, str]], checked: bool) -> Group:
            items = sorted(items, key=lambda i: (-i.width * i.height, -i.size, added[i.id]))
            return Group([i.id for i in items], pairs, sum(i.size for i in items[1:]), checked)

        out = []
        for items, pairs, checked in self._joined(drive, closeness, folder, elsewhere):
            # Those that only look alike stay together, however many: a burst is to be gone through as one.
            if len(items) <= GROUP_MAX or not checked:
                out.append(made(items, pairs, checked))
            else:
                by_id = {i.id: i for i in items}
                out += [made([by_id[a], by_id[b]], [(a, b)], True) for a, b in pairs]
        return sorted(out, key=lambda g: (-g.wasted, g.ids))

    def check_trash(self, drive: Drive, node_ids: Collection[str], closeness: float = 0.0) -> None:
        """Raises Conflict unless each is in a group, as `groups` with that `closeness` has them, of which one stays."""
        going = set(node_ids)
        safe: set[str] = set()
        for group in self.groups(drive, closeness):
            if not going.issuperset(group.ids):
                safe.update(group.ids)
        for node_id in going - safe:
            raise Conflict(f"nothing like {self.store.stat(drive, node_id).name} would be left; nothing was moved")

    def set_apart(self, drive: Drive, node_ids: Collection[str], others: Collection[str] | None = None,
                  apart: bool = True) -> None:
        """A person says these aren't like `others`, or each other; or, not
        `apart`, takes that back: then what was found of them counts again."""
        for node_id in {*node_ids, *(others or ())}:
            self.store.stat(drive, node_id)
        pairs = {_pair(a, b) for a in node_ids for b in (node_ids if others is None else others) if a != b}
        with self.store.conn as conn:
            if apart:   # a pair nothing was found of has no score, so alone it isn't listed either way
                conn.executemany("INSERT INTO alike (a, b, same, chosen) VALUES (?, ?, ?, 1) "
                                 "ON CONFLICT (a, b) DO UPDATE SET chosen = 1", [(*pair, ALIKE) for pair in pairs])
            else:
                conn.executemany("UPDATE alike SET chosen = 0 WHERE a = ? AND b = ?", list(pairs))

    def drop(self, drive_id: str) -> None:
        """Forgets the shortlist, as its job was cancelled."""
        task = self._listing.pop(drive_id, None)
        if task is not None:
            task.cancel()
        self._others.pop(drive_id, None)

    def forget(self, drive: Drive) -> None:
        """Searching by content was turned off in the drive: what was found goes too, but not what a person said."""
        self.scanner.cancel(drive)
        with self.store.conn as conn:
            conn.execute("DELETE FROM alike WHERE NOT chosen AND a IN (SELECT id FROM nodes WHERE drive_id = ?)",
                         (drive.id,))


def blocks(starts: "np.ndarray") -> list[tuple[int, int]]:
    """Files cut into runs of about BLOCK vectors, whole files each: the first, and the one after the last."""
    out, first = [], 0
    for i in range(1, len(starts)):
        if i == len(starts) - 1 or starts[i + 1] - starts[first] > BLOCK:
            out.append((first, i))
            first = i
    return out


def likeness(vectors: "np.ndarray", starts: "np.ndarray", first: int, last: int,
             floor: float) -> dict[tuple[int, int], float]:
    """How much of each file from `first` up to `last` is in each other one:
    for each of its vectors the one most like it there, on average. Those of at
    least `floor`, and of them the NEIGHBOURS highest for each file."""
    import numpy as np
    begin = starts[first]
    scores = np.maximum.reduceat(vectors[begin:starts[last]] @ vectors.T, starts[:-1], axis=1)
    scores = np.add.reduceat(scores, starts[first:last] - begin, axis=0) / np.diff(starts[first:last + 1])[:, None]
    out = {}
    for i, row in enumerate(scores, first):
        row[i] = -1
        for j in top(row, floor):
            out[i, j] = float(row[j])
    return out


def top(row: "np.ndarray", floor: float) -> list[int]:
    """Where the NEIGHBOURS highest are, of those at least `floor`."""
    import numpy as np
    near = np.flatnonzero(row >= floor)
    if len(near) > NEIGHBOURS:
        near = near[np.argpartition(-row[near], NEIGHBOURS)[:NEIGHBOURS]]
    return near.tolist()


def nearest(vectors: "np.ndarray", start: int, floor: float) -> list[tuple[int, list[int]]]:
    """For each row of a block from `start`, the NEIGHBOURS others most like it, of those at least `floor`."""
    out = []
    for i, row in enumerate(vectors[start:start + BLOCK] @ vectors.T, start):
        row[i] = -1
        if near := top(row, floor):
            out.append((i, near))
    return out
