"""Which faces are put together: strangers alike by chance, blurry faces only maybe someone's, what was said by hand, new faces, changes meanwhile."""
from __future__ import annotations

import unittest
from unittest import mock

try:
    import numpy as np
except ImportError:
    raise unittest.SkipTest("numpy not installed (requirements-search.txt)") from None

from app.vision import finding, grouping
from app.vision.finding import FaceFinder
from app.vision.people import Found, KnownFace
from tests import test_people

RNG = np.random.default_rng(5)


def unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


def direction():
    return unit(RNG.normal(size=128))


def near(who, likeness=.85):
    """A face about this alike to `who`; two of one person are so squared."""
    away = RNG.normal(size=128)
    away = unit(away - (away @ who) * who)
    return unit(likeness * who + (1 - likeness ** 2) ** .5 * away)


class InLineTest(unittest.TestCase):
    def test_each_is_followed_by_the_one_most_like_them(self):
        def at(degrees, length=1):   # further apart, less alike
            v = np.zeros(128, np.float32)
            v[:2] = np.cos(np.radians(degrees)), np.sin(np.radians(degrees))
            return v * length
        people = {"a1": at(0), "a4": at(60, 9), "far": at(170), "a2": at(10), "a3": at(30, 5)}
        self.assertEqual(grouping.in_line(people), ["a1", "a2", "a3", "a4", "far"])
        self.assertEqual((grouping.in_line({}), grouping.in_line({"a": at(0)})), ([], ["a"]))

    def test_very_many_faces_in_line(self):
        """Each once, those of one person together mostly, and soon enough to wait for."""
        import time
        rng = np.random.default_rng(1)
        who = rng.integers(0, 40, 12_000)
        vectors = (rng.normal(size=(40, 128))[who] + rng.normal(size=(12_000, 128)) * .4).astype(np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        began = time.monotonic()
        line = grouping.faces_in_line(vectors)
        self.assertLess(time.monotonic() - began, 20)
        self.assertEqual(sorted(line), list(range(12_000)))
        self.assertLess(np.count_nonzero(np.diff(who[line])), 200)
        self.assertEqual(who[grouping.faces_in_line(vectors, vectors[7])[0]], who[7])


class GroupTest(unittest.TestCase):
    def setUp(self):
        self.faces = []

    def add(self, vector, person=None, by_hand=False, full=True, merged=False):
        self.faces.append(KnownFace(f"f{len(self.faces)}", "node", person, by_hand, full, (0, 0, 1, 1), 80.0, .9,
                                    None, None, vector, merged))
        return self.faces[-1].id

    def group(self, apart=(), kept=()):
        plan = grouping.group(self.faces, apart, kept)
        self.assertLessEqual(plan.new, set(plan.whose.values()))
        return plan

    def test_people_and_passers_by(self):
        a, b = direction(), direction()
        of_a, of_b = [self.add(near(a)) for _ in range(5)], [self.add(near(b)) for _ in range(3)]
        pair, alone = [self.add(near(c)) for c in [direction()] * 2], self.add(direction())
        plan = self.group()
        self.assertEqual(len(plan.new), 2)
        self.assertEqual([len({plan.whose[f] for f in of}) for of in (of_a, of_b)], [1, 1])
        self.assertFalse({*pair, alone} & set(plan.whose))

    def test_strangers_alike_by_chance(self):
        a, b = direction(), direction()
        of_a, of_b = [near(a) for _ in range(6)], [near(b) for _ in range(6)]
        bridge = unit(of_a[0] + of_b[0])   # like one of each
        self.assertGreater(min(bridge @ of_a[0], bridge @ of_b[0]), grouping.ALIKE)
        ids = [self.add(v) for v in of_a + of_b]
        self.add(bridge)
        plan = self.group()
        self.assertNotEqual(plan.whose[ids[0]], plan.whose[ids[-1]])
        self.assertEqual(len(plan.new), 2)

    def test_new_faces_join_who_is_there(self):
        a = direction()
        self.add(near(a), "ann")
        new = self.add(near(a))
        plan = self.group()
        self.assertEqual((plan.whose, plan.new, plan.same), ({new: "ann"}, set(), {}))

    def test_too_small_or_nobody(self):
        a = direction()
        for _ in range(2):
            self.add(near(a))
        self.add(None)
        self.add(near(a), by_hand=True)   # said to be nobody
        self.assertEqual(self.group().whose, {})
        self.faces.clear()
        self.assertEqual(self.group().whose, {})

    def two(self):
        """One person taken for two, and a face that shows it."""
        a = direction()
        for person, n in (("few", 3), ("many", 5)):
            for _ in range(n):
                self.add(near(a), person)
        return self.add(near(a, .97))

    def test_two_that_are_one(self):
        new = self.two()
        self.assertEqual(self.group().same, {"few": "many"})
        plan = self.group(kept={"few"})   # someone named them, so they stay
        self.assertEqual((plan.same, plan.whose), ({"many": "few"}, {new: "few"}))

    def test_two_with_names_stay_two(self):
        new = self.two()
        plan = self.group(kept={"few", "many"})
        self.assertEqual(plan.same, {})
        self.assertIn(plan.whose[new], ("few", "many"))

    def test_said_not_to_be_them(self):
        a = direction()
        for _ in range(4):
            self.add(near(a), "ann")
        no = self.add(near(a))
        self.assertEqual(self.group(apart={(no, "ann")}).whose, {})
        others = [self.add(near(a)) for _ in range(3)]
        whose = self.group(apart={(no, "ann")}).whose
        self.assertNotEqual(whose.get(no), "ann")
        self.assertTrue(set(others) <= set(whose))

    def test_a_few_numbers_at_a_time(self):
        people = [direction() for _ in range(4)]
        for i in range(40):
            self.add(near(people[i % 4]))
        with mock.patch.object(grouping, "_BLOCK", 100):
            plan = self.group()
        self.assertEqual((len(plan.new), len(plan.whose)), (4, 40))
        self.assertEqual({len({plan.whose[f"f{i}"] for i in range(k, 40, 4)}) for k in range(4)}, {1})


class MaybeTest(GroupTest):
    """Blurry faces: they suggest, and decide nothing."""

    def blurry(self, vector, person=None, **more):
        return self.add(vector, person, full=False, **more)

    def test_a_blurry_bridge_joins_nobody(self):
        a = direction()
        few, many = [[self.add(near(a), p) for _ in range(n)] for p, n in (("few", 3), ("many", 5))]
        between = self.blurry(near(a, .97))
        plan = self.group()
        self.assertEqual((plan.same, plan.new, plan.whose), ({}, set(), {}))   # as like the one as the other
        # Nor less certain people with each other.
        self.faces.clear()
        for person in ("x", "y"):
            for _ in range(3):
                self.blurry(near(a), person)
        self.blurry(near(a, .97))
        plan = self.group()
        self.assertEqual((plan.same, plan.new, set(plan.whose.values()) <= {"x", "y"}), ({}, set(), True))

    def test_to_the_clear_winner(self):
        a, b = direction(), direction()
        for _ in range(3):
            self.add(near(a), "ann")
            self.add(near(b), "ben")
        of_a, of_b = self.blurry(near(a, .75)), self.blurry(near(b, .75))
        both, far = self.blurry(unit(a + b)), self.blurry(near(a, .3))
        self.assertEqual(self.group().whose, {of_a: "ann", of_b: "ben"})
        self.assertFalse({both, far} & set(self.group(kept={"ann", "ben"}).whose))
        self.assertEqual(self.group(apart={(of_a, "ann")}).whose, {of_b: "ben"})

    def test_it_moves_once_there_is_better(self):
        a, b = direction(), direction()
        for _ in range(3):
            self.add(near(a), "ann")
        wrong, far = self.blurry(near(b), "ann"), self.blurry(direction(), "ann")
        merged, said = self.blurry(near(b), "ann", merged=True), self.blurry(near(b), "ann", by_hand=True)
        self.assertEqual(self.group().whose, {wrong: None, far: None})
        ben = [self.add(near(b)) for _ in range(3)]
        plan = self.group()
        [new] = plan.new
        self.assertEqual(plan.whose, {wrong: new, far: None} | dict.fromkeys(ben, new))
        self.assertFalse({merged, said} & set(plan.whose))

    def test_a_few_confirmed_faces_lose_no_others(self):
        """Blurry faces of one person are often not much alike: one ✓ mustn't scatter the rest."""
        a = direction()
        self.blurry(near(a, .6), "ann", by_hand=True)
        others = [self.blurry(near(a, .6), "ann") for _ in range(6)]
        self.assertLess(np.mean([self.faces[0].vector @ f.vector for f in self.faces[1:]]), grouping.MAYBE_ALIKE)
        self.assertEqual(self.group(kept={"ann"}).whose, {})
        # Clear ones come: the others stay while they are like them, though too little to have come.
        for _ in range(5):
            self.add(near(a, .8), "ann")
        self.faces[1] = self.faces[1].__class__(**{**self.faces[1].__dict__, "vector": near(a, .52)})
        stranger = self.blurry(direction(), "ann")
        whose = self.group(kept={"ann"}).whose
        self.assertEqual(whose.get(stranger, 0), None)
        self.assertNotIn(others[0], whose)

    def test_less_certain_people(self):
        a = direction()
        ids = [self.blurry(near(a)) for _ in range(3)]
        plan = self.group()
        self.assertEqual((len(plan.new), set(plan.whose)), (1, set(ids)))
        self.faces.clear()
        for _ in range(3):
            self.blurry(near(a), "x")
        more = self.blurry(near(a))
        self.assertEqual(self.group().whose, {more: "x"})
        self.assertEqual(self.group(apart={(more, "x")}).whose, {})
        # Clear ones come: they are someone, and those blurry ones are maybe of them.
        clear = [self.add(near(a)) for _ in range(3)]
        plan = self.group()
        [new] = plan.new
        self.assertEqual(plan.whose, dict.fromkeys(["f0", "f1", "f2", more, *clear], new))

    def test_blurry_faces_make_no_one_established(self):
        a = direction()
        self.add(near(a), "x")
        for _ in range(3):
            self.blurry(near(a), "x")
        apart = [near(a, .7), near(a, .7)]
        for v in apart:   # clear, but too unlike the clear one to join it
            self.add(v)
        self.assertLess(max(v @ self.faces[0].vector for v in apart), .64)
        with mock.patch.object(grouping, "ALIKE", .99), mock.patch.object(grouping, "REST", .4):
            whose = self.group().whose
        self.assertLess(sum(who == "x" for who in whose.values()), 2)

    def test_a_name_on_blurry_faces(self):
        a, b = direction(), direction()
        for _ in range(2):
            self.blurry(near(a), "ann")
        stranger = self.blurry(near(b), "ann")
        self.assertEqual(self.group(kept={"ann"}).whose, {})        # they keep them, whatever those look like
        clear = [self.add(near(a)) for _ in range(3)]
        with mock.patch.object(grouping, "ON_AVERAGE", .4):          # one in three is a stranger
            plan = self.group(kept={"ann"})
        self.assertEqual((plan.new, plan.whose), (set(), dict.fromkeys(clear, "ann") | {stranger: None}))

    def test_afresh(self):
        a, b, c = direction(), direction(), direction()
        named = [self.add(near(c), "ann") for _ in range(3)]
        of_a, of_b = [self.blurry(near(a), "x") for _ in range(5)], [self.blurry(near(b), "x") for _ in range(4)]
        alone = self.blurry(direction(), "x")
        plan = grouping.afresh(self.faces, (), {"ann"})
        [new] = plan.new
        self.assertEqual(plan.whose, dict.fromkeys(of_b, new) | {alone: None})   # the most of x are still x
        self.assertFalse(set(named + of_a) & set(plan.whose))


class StoredTest(test_people.PeopleCase):
    """With the database, and someone saying who is who meanwhile."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        reader = mock.Mock(available=True, ready=False, stop=mock.AsyncMock())
        self.finder = FaceFinder(self.store, mock.Mock(), reader, self.people)
        self.addAsyncCleanup(self.finder.stop)
        self.who = [direction(), direction()]
        self.n = 0

    async def photo(self, *who, full=False):
        self.n += 1
        node_id = await self.store.upload(self.drive, None, f"p{self.n}.jpg", test_people.gen(b"x"))
        self.people.keep(self.drive, node_id, [
            Found(test_people.Face((.1 + .3 * w, .1, .2, .3), 80.0, .9, near(self.who[w]))) for w in who], full)
        return node_id

    def owners(self):
        return [tuple(r) for r in self.store.conn.execute(
            "SELECT person_id, COUNT(*) FROM faces GROUP BY person_id ORDER BY 2 DESC")]

    async def grouped(self):
        await self.finder._group(self.drive)
        return self.owners()

    async def test_stored(self):
        for _ in range(3):
            await self.photo(0, 1)
        await self.photo(0)
        self.soon.reset_mock()
        with mock.patch.object(finding, "GROUP_BATCH", 2):
            (ann, n), (ben, m) = await self.grouped()
        self.assertEqual((n, m), (4, 3))
        self.soon.assert_not_called()   # it can be made again, so the snapshot waits
        self.people.rename(self.drive, ann, "Ann")
        await self.photo(0, 1)
        self.assertEqual(await self.grouped(), [(ann, 5), (ben, 4)])
        self.people.delete(self.drive, ben)
        (_, n), (new, m) = await self.grouped()
        self.assertEqual((n, m), (5, 4))
        self.assertNotEqual(new, ben)

    async def test_two_become_one(self):
        ids = [await self.photo(0, full=True) for _ in range(6)]
        faces = [self.people.of_file(self.drive, i)[0].id for i in ids]
        self.people.group(self.drive, dict.fromkeys(faces[:2], "x" * 32) | dict.fromkeys(faces[2:5], "y" * 32),
                          {"x" * 32, "y" * 32})
        self.assertEqual(await self.grouped(), [("y" * 32, 6)])
        self.assertEqual(self.people.count(self.drive), 1)

    async def test_once_by_new_rules(self):
        photos = [await self.photo(w) for w in (0, 0, 0, 0, 1, 1, 1)]
        faces = [self.people.of_file(self.drive, i)[0].id for i in photos]
        ann = self.people.create(self.drive, "Ann")
        self.people.assign(self.drive, faces[:1], ann)
        x = "x" * 32
        self.people.group(self.drive, dict.fromkeys(faces[2:], x), {x})
        self.people.reject(self.drive, faces[1:2])   # of no one
        with self.store.conn as conn:
            conn.execute("UPDATE people SET cover_face_id = ? WHERE id = ?", (faces[0], ann))
            conn.execute("UPDATE face_drives SET grouped = 0")
        did = mock.Mock(side_effect=grouping.afresh)
        with mock.patch.object(grouping, "afresh", did):
            now = await self.grouped()
            self.assertEqual(await self.grouped(), now)
        self.assertEqual((did.call_count, self.people.outdated(self.drive)), (1, False))
        self.assertEqual(dict(now), {ann: 4, x: 3})
        self.assertEqual([p.name for p in self.people.people(self.drive, set(photos))], ["Ann", None])

    async def test_a_name_outlives_the_full_look(self):
        """Every photo of someone named by thumbnails is read in full before the next grouping."""
        photos = [await self.photo(0) for _ in range(4)]
        [(ann, _)] = await self.grouped()
        self.people.rename(self.drive, ann, "Ann")
        for node_id in photos:
            self.people.keep(self.drive, node_id, [
                Found(test_people.Face((.1, .1, .2, .3), 200.0, .9, near(self.who[0])))], True)
        self.assertEqual(await self.grouped(), [(ann, 4)])
        self.assertEqual([(p.name, p.files, p.maybe) for p in self.people.people(self.drive, set(photos))], [("Ann", 4, 0)])

    async def test_said_meanwhile(self):
        for _ in range(3):
            await self.photo(0)
        [(ann, _)] = await self.grouped()
        await self.photo(0)
        did, times = grouping.group, []

        def group(faces, *more):
            times.append(1)
            if len(times) == 1:
                self.people.said[self.drive.id] = self.people.said.get(self.drive.id, 0) + 1
            return did(faces, *more)
        with mock.patch.object(grouping, "group", group):
            self.assertEqual(await self.grouped(), [(ann, 4)])
        self.assertEqual(len(times), 2)

    async def test_turned_off_meanwhile(self):
        for _ in range(3):
            await self.photo(0)
        self.finder.group_soon(self.drive)
        self.finder.group_now(self.drive)
        await self.finder.disable(self.drive)
        await self.finder.stop()
        self.assertEqual((self.owners(), self.people.count(self.drive), self.finder._group_tasks), ([], 0, {}))
        self.store.on_drive_opened.append(self.finder._opened)   # stopped once more on the way out


if __name__ == "__main__":
    unittest.main()
