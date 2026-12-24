"""Which faces are put together: strangers alike by chance, what was said by hand, new faces, changes meanwhile."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

try:
    import numpy as np
except ImportError:
    raise unittest.SkipTest("numpy not installed (requirements-search.txt)") from None

from app.vision import finding, grouping
from app.vision.finding import FaceFinder
from app.vision.people import Found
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


class GroupTest(unittest.TestCase):
    def setUp(self):
        self.faces = []

    def add(self, vector, person=None, by_hand=False):
        self.faces.append(SimpleNamespace(id=f"f{len(self.faces)}", vector=vector, person_id=person, by_hand=by_hand))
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


class StoredTest(test_people.PeopleCase):
    """With the database, and someone saying who is who meanwhile."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        reader = mock.Mock(available=True, ready=False, stop=mock.AsyncMock())
        self.finder = FaceFinder(self.store, mock.Mock(), reader, self.people)
        self.addAsyncCleanup(self.finder.stop)
        self.who = [direction(), direction()]
        self.n = 0

    async def photo(self, *who):
        self.n += 1
        node_id = await self.store.upload(self.drive, None, f"p{self.n}.jpg", test_people.gen(b"x"))
        self.people.keep(self.drive, node_id, [
            Found(test_people.Face((.1 + .3 * w, .1, .2, .3), 80.0, .9, near(self.who[w]))) for w in who], False)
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
        ids = [await self.photo(0) for _ in range(6)]
        faces = [self.people.of_file(self.drive, i)[0].id for i in ids]
        self.people.group(self.drive, dict.fromkeys(faces[:2], "x" * 32) | dict.fromkeys(faces[2:5], "y" * 32),
                          {"x" * 32, "y" * 32})
        self.assertEqual(await self.grouped(), [("y" * 32, 6)])
        self.assertEqual(self.people.count(self.drive), 1)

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
