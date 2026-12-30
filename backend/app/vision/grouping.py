"""Which faces are of the same person.

Clear faces (KnownFace.clear: seen in the photo itself, or said by hand) decide
who someone is. Blurry ones, from thumbnails and videos, only suggest:

1. Clear faces, with the people those are of. The two most alike are taken
   first, then the next two, and so on. What they belong to becomes one if it is
   alike on the whole too: the faces of the one with those of the other, on
   average. Linking any two faces that are alike would be simpler, but among tens
   of thousands some strangers are, and one such link would make two people one.
2. Each blurry face, by itself, is suggested for the established person it is
   most like, if it is clearly most like them, and otherwise is nobody's (again).
   It stays with who it is with more easily than it comes to them, and with someone
   of fewer than ENOUGH clear faces, who go by all their faces, always.
   Established is whoever someone said something of, or who has ENOUGH clear faces.
3. What is still nobody's is put together as in 1, with stricter limits, into
   less certain people. These never become one with each other.

A clear face is never taken from an established person, and what someone said is
kept to: people they named (or hid, or put faces with) never become one, and a
face said not to be someone's never joins them.
"""
from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

    from .people import KnownFace

#: The version of these rules. A drive last grouped by older ones is grouped afresh once.
VERSION = 1
#: Two clear faces at least this alike may be of one person.
ALIKE = 0.55
#: And what they belong to must be this alike on average.
ON_AVERAGE = 0.52
#: A blurry face is suggested for someone it is this alike on average,
MAYBE_ALIKE = 0.45
#: and this much more than anyone else.
MAYBE_CLEAR = 0.05
#: One that was suggested for someone stays while it is this alike, and more like no one else.
MAYBE_STAYS = 0.35
#: Both limits for putting together what is left, blurry faces mostly.
REST = 0.6
#: Someone new is made of at least this many faces.
ENOUGH = 3
#: How many of the faces most like it are considered for each.
NEAREST = 32
#: Up to this many faces are put in line by comparing each with all others; more
#: are first parted into heaps of about HEAP.
AT_ONCE, HEAP = 2000, 500
#: How many numbers to work out at a time.
_BLOCK = 8_000_000


@dataclass
class Plan:
    #: Whose the faces are that are someone else's now, or nobody's (None); those of
    #: someone new have an id from `new`.
    whose: dict[str, str | None] = field(default_factory=dict)
    new: set[str] = field(default_factory=set)
    #: People who turned out to be someone else there is: who, by whom they were.
    same: dict[str, str] = field(default_factory=dict)


def _links(vectors: "np.ndarray", loose: "np.ndarray", alike: float) -> Iterable[tuple[int, int]]:
    """Pairs of alike faces, one of them `loose`, the most alike first."""
    import numpy as np
    n, near = len(vectors), min(NEAREST, len(vectors) - 1)
    step = max(1, _BLOCK // n)
    a, b, how = [], [], []
    for i in range(0, len(loose), step):
        rows = loose[i:i + step]
        likeness = vectors[rows] @ vectors.T
        likeness[np.arange(len(rows)), rows] = -1
        best = np.argpartition(likeness, n - near, axis=1)[:, n - near:]
        values = np.take_along_axis(likeness, best, axis=1)
        row, column = np.nonzero(values >= alike)
        a.append(rows[row])
        b.append(best[row, column])
        how.append(values[row, column])
    order = np.argsort(-np.concatenate(how), kind="stable")
    return zip(np.concatenate(a)[order].tolist(), np.concatenate(b)[order].tolist())


def in_line(people: dict[str, "np.ndarray"]) -> list[str]:
    """People's ids, each followed by whoever left looks most like them. The
    first stays first. By each one's vector: the sum of those of their faces."""
    import numpy as np
    if not people:
        return []
    ids = list(people)
    vectors = np.stack([people[i] for i in ids]).astype(np.float32)
    vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
    return [ids[i] for i in _chain(vectors)]


def _chain(vectors: "np.ndarray", after: "np.ndarray | None" = None) -> list[int]:
    """Their numbers, each followed by whichever left is most like it. The first
    is the one most like `after`, or else stays first."""
    import numpy as np
    vectors = np.array(vectors, np.float32)
    left = np.arange(len(vectors))
    at, line = 0 if after is None else int(np.argmax(vectors @ after)), []
    for last in range(len(vectors) - 1, -1, -1):
        now = vectors[at].copy()
        line.append(int(left[at]))
        vectors[at], left[at] = vectors[last], left[last]   # those left stay together, at the front
        if last:
            at = int(np.argmax(vectors[:last] @ now))
    return line


def faces_in_line(vectors: "np.ndarray", after: "np.ndarray | None" = None) -> list[int]:
    """As `_chain`, for however many faces: many are first parted into heaps of
    alike ones, as comparing each with all others would take minutes."""
    import numpy as np
    n = len(vectors)
    if n <= AT_ONCE:
        return _chain(vectors, after)
    heaps = n // HEAP
    centres = np.array(vectors[np.linspace(0, n - 1, heaps).astype(int)], np.float32)
    step = max(1, _BLOCK // heaps)
    for _ in range(4):
        nearest = np.concatenate([np.argmax(vectors[i:i + step] @ centres.T, axis=1) for i in range(0, n, step)])
        for heap in range(heaps):
            total = vectors[nearest == heap].sum(axis=0)
            size = float(np.linalg.norm(total))
            if size:
                centres[heap] = total / size
    line: list[int] = []
    for heap in _chain(centres, after):
        there = np.flatnonzero(nearest == heap)
        if len(there):
            line += there[_chain(vectors[there], after)].tolist()
            after = vectors[line[-1]]
    return line


def _join(faces: list["KnownFace"], owner: dict[str, str | None], apart: Collection[tuple[str, str]],
          kept: Collection[str], alike: float, on_average: float, rest: bool = False) -> tuple[set[str], dict[str, str]]:
    """Puts the faces that are nobody's in `owner` with each other and with
    the people the others are of, and says so there. Who is new, and who turned
    out to be whom. `rest`: these are blurry too, so they make no two people
    one, nor anyone of ENOUGH clear faces."""
    import numpy as np
    new: set[str] = set()
    same: dict[str, str] = {}
    loose = np.array([i for i, f in enumerate(faces) if owner[f.id] is None], np.int64)
    if len(faces) < 2 or not len(loose):
        return new, same
    vectors = np.stack([f.vector for f in faces])
    # Each group goes by the number of one of its faces.
    parent = list(range(len(faces)))
    total = vectors.astype(np.float64)   # the sum of a group's vectors
    count = [1] * len(faces)
    clear = [int(f.clear) for f in faces]
    people: dict[int, set[str]] = {}     # the people in a group
    barred: dict[int, set[str]] = {}     # those it can't be
    first: dict[str, int] = {}
    for i, f in enumerate(faces):
        person_id = owner[f.id]
        if person_id is None:
            continue
        g = first.setdefault(person_id, i)
        if g == i:
            people[g] = {person_id}
        else:
            parent[i] = g
            total[g] += vectors[i]
            count[g] += 1
            clear[g] += clear[i]
    size = {person_id: count[g] for person_id, g in first.items()}   # how many faces each person had
    number = {f.id: i for i, f in enumerate(faces)}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    last: set[int] = set()
    for face_id, person_id in apart:
        i = number.get(face_id)
        if i is not None:
            barred.setdefault(find(i), set()).add(person_id)
            if owner[face_id] is None:
                last.add(i)

    nobody: set[str] = set()
    links = list(_links(vectors, loose, alike))
    if last:
        # Faces said not to be someone's come after all others: what they
        # belong to can't be that person, and would take others along.
        links.sort(key=lambda link: link[0] in last or link[1] in last)
    for a, b in links:
        a, b = find(a), find(b)
        if a == b or float(total[a] @ total[b]) < on_average * count[a] * count[b]:
            continue
        of_a, of_b = people.get(a, nobody), people.get(b, nobody)
        if (barred.get(a, nobody) & of_b or barred.get(b, nobody) & of_a
                or (of_a & kept and of_b & kept)):
            continue
        if rest and ((of_a and of_b) or clear[a] + clear[b] >= ENOUGH):
            continue
        if count[a] < count[b]:
            a, b = b, a
        parent[b] = a
        total[a] += total[b]
        count[a] += count[b]
        clear[a] += clear[b]
        for sets in (people, barred):
            if b in sets:
                sets[a] = sets.get(a, set()) | sets.pop(b)

    who: dict[int, str] = {}
    for g, of in people.items():
        who[g] = max(of, key=lambda p: (p in kept, size[p], p))
        same.update((p, who[g]) for p in of if p != who[g])
    for i in loose.tolist():
        g = find(i)
        if g not in who:
            if count[g] < ENOUGH:
                continue
            who[g] = uuid.uuid4().hex
            new.add(who[g])
        owner[faces[i].id] = who[g]
    return new, same


def _suggest(faces: list["KnownFace"], owner: dict[str, str | None], apart: Collection[tuple[str, str]],
             established: Collection[str]) -> None:
    """Says in `owner` whom each blurry face is suggested for, by itself: those
    that are nobody's, were suggested before, or are of a less certain person
    who looks like someone established."""
    import numpy as np
    of: dict[str, list["KnownFace"]] = {}
    for f in faces:
        if owner[f.id] is not None:
            of.setdefault(owner[f.id], []).append(f)
    people = sorted(p for p in of if p in established)
    if not people:
        return
    shown_by = {p: [f for f in of[p] if f.clear] for p in people}
    # Few clear faces, blurry ones that someone confirmed perhaps, say too little to
    # judge the others by: whoever has no more goes by all of theirs, which stay.
    blurry = {p for p in people if len(shown_by[p]) < ENOUGH}
    # For each, the average of their faces: times another vector, how alike they are on average.
    looks = np.stack([np.mean([f.vector for f in (of[p] if p in blurry else shown_by[p])], axis=0) for p in people]).astype(np.float32)
    place = {p: i for i, p in enumerate(people)}

    def best(vectors: "np.ndarray", barred: Iterable[tuple[int, int]] = (), now: "np.ndarray | None" = None) -> list[str | None]:
        """`now`: whom each is with, by place; -1 for no one here."""
        likeness = vectors @ looks.T
        for row, column in barred:
            likeness[row, column] = -1
        first = np.argmax(likeness, axis=1)
        rows = np.arange(len(vectors))
        top = likeness[rows, first]
        likeness[rows, first] = -1
        sure = (top >= MAYBE_ALIKE) & (top - likeness.max(axis=1) >= MAYBE_CLEAR)
        if now is not None:
            sure |= (first == now) & (top >= MAYBE_STAYS)
        return [people[i] if ok else None for i, ok in zip(first.tolist(), sure.tolist())]

    uncertain = [p for p in of if p not in place]
    like_someone: set[str] = set()
    if uncertain:
        theirs = np.stack([np.mean([f.vector for f in of[p]], axis=0) for p in uncertain])
        like_someone = {p for p, who in zip(uncertain, best(theirs)) if who is not None}
    some = [f for f in faces if not f.clear and not f.merged
            and (owner[f.id] is None or owner[f.id] in like_someone or (owner[f.id] in place and owner[f.id] not in blurry))]
    if not some:
        return
    number = {f.id: i for i, f in enumerate(some)}
    barred = [(number[f], place[p]) for f, p in apart if f in number and p in place]
    moved: set[str] = set()
    now = np.array([place.get(owner[f.id], -1) for f in some])
    for f, person_id in zip(some, best(np.stack([f.vector for f in some]), barred, now)):
        if owner[f.id] in like_someone:
            if person_id is None:
                continue   # still like the others there
            moved.add(owner[f.id])
        owner[f.id] = person_id
    # Whoever is left with too few faces to be made of isn't anyone.
    left = Counter(owner.values())
    for p in moved:
        if left[p] < ENOUGH:
            owner.update((f.id, None) for f in of[p] if owner[f.id] == p)


def group(faces: list["KnownFace"], apart: Collection[tuple[str, str]] = (), kept: Collection[str] = ()) -> Plan:
    """`apart`: faces and the people they were said not to be. `kept`: people
    someone said something of."""
    plan = Plan()
    kept = set(kept)
    # A face said to be nobody's is left out, and so is one too small to know anyone by.
    faces = [f for f in faces if f.vector is not None and (f.person_id is not None or not f.by_hand)]
    owner = {f.id: f.person_id for f in faces}

    # 1. Someone kept with few clear faces goes by all of theirs, for the clear ones to come to join them.
    shown = Counter(f.person_id for f in faces if f.clear)
    some = [f for f in faces if f.clear or (f.person_id in kept and shown[f.person_id] < ENOUGH)]
    plan.new, plan.same = _join(some, owner, apart, kept, ALIKE, ON_AVERAGE)
    if plan.same:
        owner = {f: plan.same.get(p, p) for f, p in owner.items()}
        apart = {(f, plan.same.get(p, p)) for f, p in apart}
    # 2.
    clear = Counter(owner[f.id] for f in faces if f.clear)
    established = kept | {p for p, n in clear.items() if p is not None and n >= ENOUGH}
    _suggest(faces, owner, apart, established)
    # 3.
    new, _ = _join([f for f in faces if owner[f.id] not in established], owner, apart, kept, REST, REST, rest=True)
    plan.new |= new

    plan.whose = {f.id: owner[f.id] for f in faces
                  if owner[f.id] != plan.same.get(f.person_id, f.person_id)}
    return plan


def afresh(faces: list["KnownFace"], apart: Collection[tuple[str, str]] = (), kept: Collection[str] = ()) -> Plan:
    """As `group`, but as if those not `kept` weren't people yet, for when they
    were put together by older rules. Whoever is made of one's faces again
    keeps their id, and with it what a face was said not to be."""
    before = {f.id: f.person_id for f in faces if f.person_id is not None and f.person_id not in kept}
    plan = group([replace(f, person_id=None) if f.id in before else f for f in faces], apart, kept)
    shared = Counter((before[f], p) for f, p in plan.whose.items() if f in before and p in plan.new)
    ids: dict[str, str] = {}
    for (old, new), _ in shared.most_common():
        if new not in ids and old not in ids.values():
            ids[new] = old
    whose = {f: ids.get(p, p) for f, p in plan.whose.items()}
    plan.whose = {f: whose.get(f) for f in [*before, *(f for f in whose if f not in before)] if whose.get(f) != before.get(f)}
    plan.new -= set(ids)
    return plan
