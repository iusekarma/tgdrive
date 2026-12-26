"""Which faces are of the same person.

Starting from the people there are, each with their faces, and from every
other face by itself, the two faces most alike are taken first, then the next
two, and so on. What they belong to becomes one if it is alike on the whole
too: the faces of the one with those of the other, on average. Linking any two
faces that are alike would be simpler, but among tens of thousands some
strangers are, and one such link would make two people one.

Nothing is parted here, and what someone said is kept to: people they named
(or hid, or put faces with) never become one, and a face said not to be
someone's never joins them.
"""
from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

    from .people import KnownFace

#: Two faces at least this alike may be of one person.
ALIKE = 0.55
#: And what they belong to must be this alike on average.
ON_AVERAGE = 0.52
#: Someone new is made of at least this many faces.
ENOUGH = 3
#: How many of the faces most like it are considered for each.
NEAREST = 32
#: How many numbers to work out at a time.
_BLOCK = 8_000_000


@dataclass
class Plan:
    #: Whose the faces that were nobody's are; those of someone new have an id from `new`.
    whose: dict[str, str] = field(default_factory=dict)
    new: set[str] = field(default_factory=set)
    #: People who turned out to be someone else there is: who, by whom they were.
    same: dict[str, str] = field(default_factory=dict)


def _links(vectors: "np.ndarray", loose: "np.ndarray") -> Iterable[tuple[int, int]]:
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
        row, column = np.nonzero(values >= ALIKE)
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
    left = np.ones(len(ids), bool)
    at, line = 0, []
    while True:
        line.append(ids[at])
        left[at] = False
        if len(line) == len(ids):
            return line
        at = int(np.argmax(np.where(left, vectors @ vectors[at], -np.inf)))


def group(faces: list["KnownFace"], apart: Collection[tuple[str, str]] = (), kept: Collection[str] = ()) -> Plan:
    """`apart`: faces and the people they were said not to be. `kept`: people
    someone said something of."""
    import numpy as np
    plan = Plan()
    # A face said to be nobody's is left out, and so is one too small to know anyone by.
    faces = [f for f in faces if f.vector is not None and (f.person_id is not None or not f.by_hand)]
    loose = np.array([i for i, f in enumerate(faces) if f.person_id is None], np.int64)
    if len(faces) < 2 or not len(loose):
        return plan
    vectors = np.stack([f.vector for f in faces])
    kept = set(kept)
    # Each group goes by the number of one of its faces.
    parent = list(range(len(faces)))
    total = vectors.astype(np.float64)   # the sum of a group's vectors
    count = [1] * len(faces)
    people: dict[int, set[str]] = {}     # the people in a group
    barred: dict[int, set[str]] = {}     # those it can't be
    first: dict[str, int] = {}
    for i, f in enumerate(faces):
        if f.person_id is None:
            continue
        g = first.setdefault(f.person_id, i)
        if g == i:
            people[g] = {f.person_id}
        else:
            parent[i] = g
            total[g] += vectors[i]
            count[g] += 1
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
            if faces[i].person_id is None:
                last.add(i)

    nobody: set[str] = set()
    links = list(_links(vectors, loose))
    if last:
        # Faces said not to be someone's come after all others: what they
        # belong to can't be that person, and would take others along.
        links.sort(key=lambda link: link[0] in last or link[1] in last)
    for a, b in links:
        a, b = find(a), find(b)
        if a == b or float(total[a] @ total[b]) < ON_AVERAGE * count[a] * count[b]:
            continue
        of_a, of_b = people.get(a, nobody), people.get(b, nobody)
        if (barred.get(a, nobody) & of_b or barred.get(b, nobody) & of_a
                or (of_a & kept and of_b & kept)):
            continue
        if count[a] < count[b]:
            a, b = b, a
        parent[b] = a
        total[a] += total[b]
        count[a] += count[b]
        for sets in (people, barred):
            if b in sets:
                sets[a] = sets.get(a, set()) | sets.pop(b)

    size = {}   # how many faces each person had
    for f in faces:
        if f.person_id is not None:
            size[f.person_id] = size.get(f.person_id, 0) + 1
    who: dict[int, str] = {}
    for g, of in people.items():
        who[g] = max(of, key=lambda p: (p in kept, size[p], p))
        plan.same.update((p, who[g]) for p in of if p != who[g])
    for i in loose.tolist():
        g = find(i)
        if g not in who:
            if count[g] < ENOUGH:
                continue
            who[g] = uuid.uuid4().hex
            plan.new.add(who[g])
        plan.whose[faces[i].id] = who[g]
    return plan
