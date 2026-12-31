"""Keeping faces and people: what survives a better look, what is said by hand, sealing, crops, clean-up."""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from unittest import mock

from PIL import Image

try:
    import numpy as np
except ImportError:
    raise unittest.SkipTest("numpy not installed (requirements-search.txt)") from None

from app import crypto, db, thumbs
from app.storage import Conflict, NotFound, Storage
from app.transport.local import LocalTransport
from app.vision import people as people_module
from app.vision.faces import Face
from app.vision.people import CELL, Found, People, around

LEFT, RIGHT = (.1, .1, .2, .3), (.6, .1, .2, .3)
COLOURS = {"red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255)}


async def gen(data):
    yield data


def face(box=LEFT, seed=1, side=80.0) -> Face:
    v = np.random.default_rng(seed).normal(size=128).astype(np.float32)
    return Face(box, side, .9, v / np.linalg.norm(v))


def cut(colour) -> bytes:
    return bytes(COLOURS[colour]) * (CELL * CELL)


def picture(colour, size=(CELL, CELL)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, COLOURS.get(colour, colour)).save(buf, "PNG")
    return buf.getvalue()


def colour_of(webp: bytes) -> str:
    with Image.open(io.BytesIO(webp)) as im:
        assert im.size == (CELL, CELL)
        at = im.convert("RGB").getpixel((CELL // 2, CELL // 2))
    return min(COLOURS, key=lambda c: sum(abs(a - b) for a, b in zip(COLOURS[c], at)))


class PeopleCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.transport = LocalTransport(os.path.join(self.tmp.name, "blobs"))
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")), self.transport, chunk_size=4096,
                             thumb_dir=os.path.join(self.tmp.name, "thumbs"), blob_cache_bytes=0)
        self.addCleanup(self.store.conn.close)
        vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(vault, "main", None)
        self.other, _ = await self.store.create_drive(vault, "other", None)
        self.slow, self.soon = mock.Mock(), mock.Mock()
        self.people = People(self.store, self.slow)
        self.people.enable(self.drive)
        self.store.on_change = self.soon
        self.a, self.b = [await self.store.upload(self.drive, None, n, gen(b"x")) for n in ("a.jpg", "b.jpg")]

    def keep(self, node_id, *faces, full=False, **more):
        return self.people.keep(self.drive, node_id, [f if isinstance(f, Found) else Found(f) for f in faces], full, **more)

    def faces(self, node_id):
        """By where they are, from the left."""
        return sorted(self.people.of_file(self.drive, node_id), key=lambda f: f.box[0])

    def names(self):
        return [(p.name, p.files) for p in self.people.people(self.drive, {self.a, self.b})]

    def rows(self, table):
        return self.store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class PeopleTest(PeopleCase):
    async def test_what_is_kept_comes_back(self):
        one, tiny = face(seed=3), Face(RIGHT, 12.0, .85, None)
        self.assertTrue(self.keep(self.a, one, tiny))
        got, small = self.faces(self.a)
        np.testing.assert_allclose(got.box, LEFT, atol=1e-6)
        self.assertEqual((got.side, round(got.sure, 4), got.full, got.moment, got.cell), (80, .9, False, None, None))
        self.assertGreater(float(got.vector @ one.vector), .9999)
        self.assertIsNone(small.vector)
        self.assertTrue(self.keep(self.b, Found(one, 12.5), frames=8))
        self.assertEqual(self.faces(self.b)[0].moment, 12.5)
        scans = self.people.scans(self.drive)
        self.assertEqual((scans[self.a].full, scans[self.b].frames, self.people.scans(self.other)), (False, 8, {}))
        self.assertEqual(len(await self.people.every(self.drive)), 3)
        self.assertEqual(await self.people.every(self.other), [])
        self.assertTrue(self.slow.called)      # it can be made again, so no hurry with a snapshot
        self.assertFalse(self.soon.called)

    async def test_a_better_look_keeps_whose_a_face_is(self):
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2))
        left, right = self.faces(self.a)
        anna = self.people.create(self.drive, "Anna")
        self.people.assign(self.drive, [left.id], anna)
        self.people.set_cover(self.drive, anna, left.id)
        # In full, found a little to the side, the other not at all, and one more.
        moved = (.12, .11, .19, .29)
        self.assertTrue(self.keep(self.a, face((.4, .6, .05, .05), 5), face(moved, 9), full=True))
        now = {f.id: f for f in self.faces(self.a)}
        self.assertEqual(len(now), 2)
        self.assertNotIn(right.id, now)
        self.assertEqual((now[left.id].person_id, now[left.id].by_hand, now[left.id].full), (anna, True, True))
        self.assertGreater(float(now[left.id].vector @ face(seed=9).vector), .99)
        self.assertEqual(self.people.people(self.drive, {self.a})[0].cover, left.id)
        # The thumbnail has nothing to add after that.
        self.assertFalse(self.keep(self.a, face(seed=7)))
        self.assertEqual({f.id for f in self.faces(self.a)}, set(now))

    async def test_a_face_known_by_hand_outlives_not_being_found(self):
        self.keep(self.a, face(LEFT, 1), pictured=True)
        [known] = self.faces(self.a)
        anna = self.people.create(self.drive, "Anna")
        self.people.assign(self.drive, [known.id], anna)
        self.keep(self.a, full=True)
        [still] = self.faces(self.a)
        self.assertEqual((still.id, still.person_id, still.full, still.cell), (known.id, anna, False, None))
        self.assertGreater(float(still.vector @ known.vector), .999)

    async def test_another_version_of_the_model(self):
        self.keep(self.a, face(), full=True)
        with mock.patch.object(people_module, "model_version", lambda: "faces:next"):
            self.assertIsNone(self.faces(self.a)[0].vector)   # not to be compared with the new ones
            self.assertTrue(self.keep(self.a, face()))
            self.assertIsNotNone(self.faces(self.a)[0].vector)

    async def test_naming_merging_and_hiding(self):
        p, d = self.people, self.drive
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2))
        self.keep(self.b, face(LEFT, 3))
        (one, two), [three] = self.faces(self.a), self.faces(self.b)
        x, y, z = (p.create(d) for _ in range(3))
        self.assertEqual(p.group(d, {one.id: x, two.id: y, three.id: z}), 3)
        self.assertEqual(self.names(), [(None, 0)] * 3)     # only maybe in them, as these are thumbnails
        self.assertEqual({(q.maybe, q.sure) for q in p.people(d, {self.a, self.b})}, {(1, False)})
        p.rename(d, z, "  Anna   Maria ")
        p.reject(d, [two.id])                     # not y, who had no one else and so is gone
        self.assertEqual(len(self.names()), 2)
        p.group(d, {two.id: x})
        self.soon.reset_mock()
        p.merge(d, x, [z, x])
        self.assertEqual([(q.name, q.files, q.maybe, q.sure) for q in p.people(d, {self.a, self.b})],
                         [("Anna Maria", 0, 2, True)])      # that doesn't make each face theirs for sure
        self.assertEqual({(f.by_hand, f.clear) for f in p.of_person(d, x)}, {(False, False)})
        self.assertTrue(self.soon.called)         # what someone said is saved soon
        self.assertEqual(p.group(d, {three.id: p.create(d)}), 0)   # merged by hand: not parted again
        self.assertEqual([len(p.of_person(d, x)), p.people(d, {self.b})[0].faces], [3, 1])
        p.hide(d, x, True)
        self.assertTrue(p.people(d, {self.a})[0].hidden)
        p.rename(d, x, " ")
        self.assertEqual(self.names(), [(None, 0)])
        self.assertEqual(p.kept(d), {x})                    # still known to be one
        with self.assertRaises(Conflict):
            p.rename(d, x, "a" * 101)
        p.delete(d, x)
        self.assertEqual(self.names(), [])
        self.assertEqual({(f.person_id, f.by_hand) for f in self.faces(self.a) + self.faces(self.b)}, {(None, False)})

    async def test_other_names(self):
        p, d = self.people, self.drive
        self.keep(self.a, face(), full=True)
        anna, ben = p.create(d, "Anna"), p.create(d, "Ben")
        p.assign(d, [self.faces(self.a)[0].id], anna)
        others = lambda: {q.name: q.other_names for q in p.people(d, set())}
        self.soon.reset_mock()
        p.call_also(d, anna, [" Annie ", "@ann.lee", "annie", "", "ANNA"])
        self.assertTrue(self.soon.called)
        self.assertEqual(others(), {"Anna": ("Annie", "@ann.lee"), "Ben": ()})
        self.assertEqual(p.names(d), {self.a: ["Anna", "Annie", "@ann.lee"]})
        self.assertNotIn(b"Annie", b"".join(r[0] for r in self.store.conn.execute(
            "SELECT other_names_enc FROM people WHERE other_names_enc IS NOT NULL")))
        # Whoever has it as their name comes before whoever is also called that.
        self.assertEqual((p.named(d, "ANNIE"), p.named(d, "ben"), p.named(d, "Cat")), (anna, ben, None))
        p.call_also(d, anna, ["Annie", "Ben"])
        self.assertEqual(p.named(d, "Ben"), ben)
        p.rename(d, anna, "Annie")                # which isn't another name any more
        self.assertEqual(others()["Annie"], ("Ben",))
        # Made one, all their names find them.
        p.call_also(d, ben, ["Benny"])
        p.merge(d, ben, [anna])
        self.assertEqual(others(), {"Ben": ("Benny", "Annie")})
        nobody = p.create(d)
        p.merge(d, nobody, [ben])
        self.assertEqual(others(), {"Ben": ("Benny", "Annie")})
        p.call_also(d, nobody, [])
        self.assertEqual(others(), {"Ben": ()})
        p.call_also(d, nobody, ["Benny"])
        p.rename(d, nobody, None)                 # none without a name
        self.assertEqual(p.named(d, "Benny"), None)
        with self.assertRaises(Conflict):
            p.call_also(d, nobody, ["Benny"])
        p.rename(d, nobody, "Ben")
        self.assertEqual(others(), {"Ben": ()})
        for wrong in (["a" * 101], [str(i) for i in range(people_module.OTHER_NAMES_MAX + 1)]):
            with self.assertRaises(Conflict):
                p.call_also(d, nobody, wrong)
        with self.assertRaises(NotFound):
            p.call_also(self.other, nobody, ["x"])

    async def test_sure_and_maybe(self):
        p, d = self.people, self.drive
        c = await self.store.upload(d, None, "c.mp4", gen(b"x"))
        self.keep(self.a, face(LEFT, 1), full=True)
        self.keep(self.b, face(LEFT, 2, 300.0))
        self.keep(c, Found(face(LEFT, 3), 4.0))
        among = {self.a, self.b, c}
        ids = [self.faces(i)[0].id for i in (self.a, self.b, c)]
        ann = p.create(d)
        p.group(d, dict.fromkeys(ids, ann))
        told = lambda: [(q.files, q.maybe, q.sure) for q in p.people(d, among)]
        self.assertEqual((told(), p.files_of(d, ann)), ([(1, 2, False)], among))
        self.assertEqual(await p.covers(d, among), {ann: ids[0]})     # clear, though another is larger
        np.testing.assert_allclose((await p._sums(d, among))[ann], self.faces(self.a)[0].vector)
        p.rename(d, ann, "Ann")
        self.assertEqual((told(), p.files_of(d, ann), p.files_of(d, ann, maybe=True)), ([(1, 2, True)], {self.a}, among))
        self.assertEqual(p.names(d), {self.a: ["Ann"]})
        self.assertEqual([(f["maybe"], f["seen"]) for i in (self.a, self.b, c) for f in p.in_file(d, i)],
                         [(False, "photo"), (True, "thumbnail"), (True, "video")])
        files = [self.a, self.b, c]
        self.assertEqual([f["id"] for f in (await p.listed(d, files, False, 0, 9, ann, True))[1]], ids[1:])
        self.assertEqual((await p.listed(d, files, False, 0, 9, ann))[0], 3)
        p.assign(d, [ids[1]], ann)
        self.assertEqual((told(), (await p.listed(d, files, False, 0, 9, maybe=True))[0]), ([(2, 1, True)], 1))
        p.set_cover(d, ann, ids[2])                                   # which says it is theirs
        self.assertEqual(told(), [(3, 0, True)])
        with self.assertRaises(NotFound):
            await p.listed(d, files, False, 0, 9, "nope")

    async def test_taking_back_what_was_said(self):
        p, d = self.people, self.drive
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2))
        one, two = [f.id for f in self.faces(self.a)]
        ann, ben = p.create(d, "Ann"), p.create(d, "Ben")
        p.group(d, {one: ann})
        p.group(d, {two: ben})
        p.merge(d, ann, [ben])                                # so two stays with Ann, still a maybe
        was = [(f.person_id, f.by_hand, f.merged) for f in self.faces(self.a)]
        self.assertEqual(was, [(ann, False, False), (ann, False, True)])
        p.assign(d, [one, two], ann)
        self.assertTrue(all(f.clear for f in self.faces(self.a)))
        p.unsay(d, [one, two], ann)
        self.assertEqual([(f.person_id, f.by_hand, f.merged) for f in self.faces(self.a)], was)
        p.reject(d, [one])
        other = p.create(d)
        p.group(d, {one: other})                              # grouped with someone else meanwhile
        p.unsay(d, [one], ann)
        self.assertEqual((self.faces(self.a)[0].person_id, self.faces(self.a)[0].clear, p.apart(d)), (ann, False, set()))
        self.assertEqual({q.name for q in p.people(d, {self.a})}, {"Ann"})
        p.assign(d, [one], ann)
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2), full=True)
        p.unsay(d, [one], ann)                                # seen better since: for grouping to say
        self.assertIsNone(self.faces(self.a)[0].person_id)
        with self.assertRaises(NotFound):
            p.unsay(d, [one], "nope")
        with self.assertRaises(NotFound):
            p.unsay(self.other, [one], ann)

    async def test_seen_in_full_it_is_grouped_afresh(self):
        p, d = self.people, self.drive
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2))
        auto, said = self.faces(self.a)
        x, ann = p.create(d), p.create(d, "Ann")
        p.group(d, {auto.id: x})
        p.assign(d, [said.id], ann)
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2))              # another thumbnail: nothing new
        self.assertEqual([f.person_id for f in self.faces(self.a)], [x, ann])
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2), full=True)
        self.assertEqual([(f.id, f.person_id, f.full) for f in self.faces(self.a)],
                         [(auto.id, None, True), (said.id, ann, True)])
        self.assertEqual([q.id for q in p.people(d, {self.a})], [ann])   # x had no other

    async def test_those_alike_next_to_each_other(self):
        p, d = self.people, self.drive
        one, two = face(seed=1).vector, face(seed=2).vector

        def like(a, b):
            v = a * one + b * two
            return Face(LEFT, 80.0, .9, v / np.linalg.norm(v))
        ids = {}
        for name, faces in {"Ann": [like(1, 0)] * 3, "Bob": [like(0, 1)] * 2, "Ann?": [like(1, .3)],
                            "Hid": [like(1, .1)], "Small": [Face(LEFT, 10.0, .9, None)]}.items():
            ids[name] = p.create(d, name)
            for i, f in enumerate(faces):
                node = await self.store.upload(d, None, f"{name}{i}.jpg".replace("?", "x"), gen(b"x"))
                p.keep(d, node, [Found(f)], full=True)
                p.assign(d, [p.of_file(d, node)[0].id], ids[name])
        p.hide(d, ids["Hid"], True)
        among = {r["id"] for r in self.store.conn.execute("SELECT id FROM nodes")}
        everyone = p.people(d, among)
        self.assertEqual([x.name for x in everyone][:2], ["Ann", "Bob"])
        self.assertEqual([x.name for x in await p.alike(d, everyone, among)], ["Ann", "Ann?", "Bob", "Hid", "Small"])
        self.assertEqual(await p.alike(d, [], set()), [])
        # And how much they look like one person, or one face.
        async def closest(of):
            by = await p.likeness(d, of, among)
            return [next(n for n, i in ids.items() if i == x) for x in sorted(by, key=lambda x: -by[x])]
        self.assertEqual(await closest(ids["Ann"]), ["Ann", "Hid", "Ann?", "Bob"])
        self.assertEqual(await closest(p.of_person(d, ids["Bob"])[0].id), ["Bob", "Ann?", "Hid", "Ann"])
        self.assertAlmostEqual((await p.likeness(d, ids["Ann"], among))[ids["Ann"]], 1, places=3)
        self.assertEqual(await closest(ids["Small"]), [])
        self.assertEqual(await closest(p.of_person(d, ids["Small"])[0].id), [])
        with self.assertRaises(NotFound):
            await p.likeness(d, "nope", among)
        with self.assertRaises(NotFound):
            await p.likeness(self.other, ids["Ann"], among)

    async def test_not_a_face_stays_away(self):
        p, d = self.people, self.drive
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2))
        gone, stays = [f.id for f in self.faces(self.a)]
        ann = p.create(d, "Ann")
        p.assign(d, [gone, stays], ann)
        p.set_cover(d, ann, gone)
        p.remove(d, [gone])
        listed = lambda **more: p.listed(d, [self.a, self.b], False, 0, 9, **more)
        shown = lambda: [f["id"] for f in p.in_file(d, self.a)]
        self.assertEqual((shown(), [f["id"] for f in (await listed())[1]]), ([stays], [stays]))
        self.assertEqual([f["id"] for f in (await listed(removed=True))[1]], [gone])
        self.assertEqual([f.id for f in await p.every(d)], [stays])
        self.assertIsNone(p.people(d, {self.a})[0].cover)
        # A better look finds it in the same place, and one that misses it doesn't forget it.
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2), full=True)
        self.assertEqual(shown(), [stays])
        self.keep(self.a, full=True)
        self.keep(self.a, face(LEFT, 1), full=True)
        self.assertEqual(shown(), [stays])
        # In a video it may be seen at another moment, elsewhere in the picture.
        self.keep(self.b, Found(face(LEFT, 5), 4.0), Found(face(LEFT, 6), 8.0))
        statue = next(f for f in p.of_file(d, self.b) if f.moment == 4.0)
        p.remove(d, [statue.id])
        self.keep(self.b, Found(face(RIGHT, 5), 30.0), Found(face(LEFT, 7), 31.0), full=True)
        self.assertEqual([f["moment"] for f in p.in_file(d, self.b)], [31.0])
        with self.assertRaises(NotFound):
            p.remove(d, ["nope"])

        p.restore(d, [gone, stays])
        back = next(f for f in p.of_file(d, self.a) if f.id == gone)
        self.assertEqual((back.by_hand, back.not_face, back.person_id), (False, False, None))
        self.assertEqual(self.faces(self.a)[1].person_id, ann)   # it wasn't removed, so nothing is taken back
        p.remove(d, [gone])
        p.assign(d, [gone], ann)                                 # which says it is one
        self.assertEqual((await listed(removed=True))[0], 1)     # the statue alone
        self.assertIn(gone, shown())
        self.assertEqual(p.with_faces(d), {self.a, self.b})
        p.remove(d, [gone, stays])
        self.assertEqual(p.with_faces(d), {self.b})

    async def test_who_someone_is_in_a_video_looked_at_again(self):
        p, d = self.people, self.drive
        self.keep(self.b, Found(face(LEFT, 5), 4.0), Found(face(RIGHT, 6), 4.0))
        one = next(f for f in p.of_file(d, self.b) if f.box[0] < .5)
        ann = p.create(d, "Ann")
        p.assign(d, [one.id], ann)
        self.keep(self.b, Found(face(RIGHT, 5), 90.0), full=True)
        self.assertEqual([(f["id"], f["name"], f["moment"]) for f in p.in_file(d, self.b)], [(one.id, "Ann", 90.0)])

    async def test_looked_at_again_less_well(self):
        self.assertTrue(self.keep(self.a, face(LEFT, 1), full=True))
        self.assertFalse(self.keep(self.a, face(RIGHT, 2)))
        self.assertTrue(self.keep(self.a, face(RIGHT, 2), again=True))
        [now] = self.faces(self.a)
        self.assertEqual((round(now.box[0], 1), now.full), (.6, False))

    async def test_faces_alike_next_to_each_other(self):
        """Whatever file they are in, or only within each."""
        p, d = self.people, self.drive

        def at(angle):
            v = np.zeros(128, np.float32)
            v[:2] = np.cos(angle), np.sin(angle)
            return v
        places = [(x, .1, .1, .1) for x in (.0, .2, .4, .6)]
        looks = {}
        for node_id, angles in ((self.a, (0, 1.5, .1, None)), (self.b, (1.4, .2, 1.6, .05))):
            self.keep(node_id, *(Face(b, 80.0, .9, None if a is None else at(a)) for b, a in zip(places, angles)))
            looks |= {f.id: a for f, a in zip(self.faces(node_id), angles)}
        listed = lambda order, offset=0, limit=9: p.listed(d, [self.a, self.b], False, offset, limit, order=order)

        def jumps(line):
            return sum(abs(a - b) > .5 for a, b in zip(line, line[1:]))
        total, some = await listed("alike")
        line = [looks[f["id"]] for f in some]
        self.assertEqual((total, len(set(f["id"] for f in some)), line[-1], jumps(line[:-1])), (8, 8, None, 1))
        self.assertEqual([f["id"] for o in (0, 3, 6) for f in (await listed("alike", o, 3))[1]], [f["id"] for f in some])
        p.assign(d, [next(f["id"] for f in some if f["file"] == self.b)], p.create(d, "Ann"))   # nothing moves for being named
        self.assertEqual([f["id"] for f in (await listed("alike"))[1]], [f["id"] for f in some])
        _, some = await listed("files_alike")
        self.assertEqual([f["file"] for f in some], [self.a] * 4 + [self.b] * 4)
        first, second = ([looks[f["id"]] for f in some[i:i + 4]] for i in (0, 4))
        self.assertEqual((first[-1], jumps(first[:-1]), jumps(second)), (None, 1, 1))
        self.assertLess(abs(first[2] - second[0]), .5)      # going on from the file before
        # Looked at again, it is put in line anew.
        self.keep(self.a, Face(places[0], 80.0, .9, at(1.6)))
        self.assertEqual((await listed("alike"))[0], 5)

    async def test_what_is_said_by_hand_stands(self):
        p, d = self.people, self.drive
        self.keep(self.a, face(LEFT, 1), face(RIGHT, 2))
        one, two = self.faces(self.a)
        anna, ben = p.create(d, "Anna"), p.create(d, "Ben")
        p.group(d, {one.id: anna, two.id: anna})
        p.set_cover(d, anna, one.id)
        p.reject(d, [one.id])
        self.assertIsNone(next(x for x in p.people(d, set()) if x.id == anna).cover)
        self.assertEqual(p.apart(d), {(one.id, anna)})
        self.assertEqual(p.group(d, {one.id: anna}), 0)       # said not to be
        self.assertEqual(p.group(d, {one.id: ben}), 1)        # but may be another
        p.assign(d, [two.id], None)                           # nobody to know
        self.assertEqual(p.group(d, {two.id: ben}), 0)
        p.merge(d, ben, [anna])                               # not Anna, but Ben, who is Anna: said last, it counts
        self.assertEqual((p.apart(d), self.faces(self.a)[0].person_id), (set(), ben))
        p.reject(d, [one.id])
        p.assign(d, [one.id], ben)                            # changed their mind
        self.assertEqual(p.apart(d), set())

    async def test_only_the_drives_own(self):
        p = self.people
        self.keep(self.a, face())
        [f] = self.faces(self.a)
        mine, theirs = p.create(self.drive), p.create(self.other)
        for call in (lambda: p.assign(self.other, [f.id], theirs), lambda: p.assign(self.drive, [f.id], theirs),
                     lambda: p.reject(self.other, [f.id]), lambda: p.rename(self.other, mine, "x"),
                     lambda: p.merge(self.drive, mine, [theirs]), lambda: p.set_cover(self.drive, mine, f.id),
                     lambda: p.of_person(self.other, mine), lambda: p.assign(self.drive, [f.id, "none"], mine)):
            with self.assertRaises(NotFound):
                call()
        self.assertEqual((p.group(self.other, {f.id: theirs}), p.group(self.drive, {f.id: theirs})), (0, 0))
        with self.assertRaises(NotFound):
            await p.picture(self.other, f.id)
        self.assertFalse(p.keep(self.other, self.a, [], True))

    async def test_sealed(self):
        self.keep(self.a, face())
        self.keep(self.b, face())
        anna = self.people.create(self.drive, "Annabella")
        conn = self.store.conn
        dump = "\n".join(conn.iterdump())
        self.assertNotIn("Annabella", dump)
        self.assertNotIn("Annabella".encode().hex(), dump.lower())
        self.assertNotIn(face().vector.astype("<f2").tobytes()[:16].hex(), dump.lower())
        # One face can't be passed off as another's, nor one name as another's.
        [f], [g] = self.faces(self.a), self.faces(self.b)
        with conn:
            conn.execute("UPDATE faces SET face_enc = (SELECT face_enc FROM faces WHERE id = ?) WHERE id = ?", (g.id, f.id))
        with self.assertLogs("tgdrive.vision", "ERROR"):
            self.assertEqual(self.faces(self.a), [])
        name = conn.execute("SELECT name_enc FROM people WHERE id = ?", (anna,)).fetchone()[0]
        with self.assertRaises(crypto.BadKey):
            self.drive.keys.open_person("someone else", name)

    async def test_pictures_of_faces(self):
        p, d = self.people, self.drive
        some = [face((i / 100, 0, .005, .005), i) for i in range(70)]
        version = self.store.version
        await p.set_pictures(d, self.a, [cut("red")] * 69 + [cut("blue")])
        self.assertEqual(self.store.version, version)   # the gallery needn't be read again for it
        self.keep(self.a, *some, full=True, pictured=True)
        by_cell = {f.cell: f.id for f in self.faces(self.a)}
        self.assertEqual([colour_of(await p.picture(d, by_cell[i])) for i in (0, 63, 64, 69)], ["red"] * 3 + ["blue"])
        # From Telegram once out of the cache, and the previews of a video aren't these.
        await self.store.set_sheet(d, self.a, 0, 0, picture("green"))
        await self.store.flush_thumbnails()
        for name in os.listdir(self.store.thumb_dir):
            os.remove(os.path.join(self.store.thumb_dir, name))
        self.assertEqual(colour_of(await p.picture(d, by_cell[69])), "blue")
        await self.store.remove_sheets(d, self.a)
        self.assertFalse(self.store.has_sheet(self.a))
        self.assertEqual(colour_of(await p.picture(d, by_cell[69])), "blue")
        # Fewer the next time: the second grid goes.
        await p.set_pictures(d, self.a, [cut("green")])
        self.assertIsNone(await self.store.sheet(d, self.a, thumbs.FACES_LEVEL, 1))
        self.assertIsNotNone(await self.store.sheet(d, self.a, thumbs.FACES_LEVEL, 0))

    async def test_a_picture_from_the_thumbnail(self):
        self.keep(self.a, face((.6, .3, .1, .2)))
        [f] = self.faces(self.a)
        self.assertIsNone(await self.people.picture(self.drive, f.id))
        im = Image.new("RGB", (300, 200), "red")
        im.paste((0, 0, 255), (150, 0, 300, 200))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        await self.store.set_thumbnail(self.drive, self.a, buf.getvalue())
        self.assertEqual(colour_of(await self.people.picture(self.drive, f.id)), "blue")

    async def test_a_sharper_picture_of_the_one_chosen(self):
        p, d = self.people, self.drive
        im = Image.new("RGB", (3000, 2000), "red")
        im.paste((0, 0, 255), (1500, 0, 3000, 2000))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        big = await self.store.upload(d, None, "big.png", gen(buf.getvalue()))
        self.keep(big, face((.7, .3, .2, .3)), full=False)
        self.keep(self.b, Found(face(), 3.0))
        [one], [other] = self.faces(big), self.faces(self.b)
        ann = p.create(d, "Ann")
        p.group(d, {one.id: ann, other.id: ann})
        among = {big, self.b}
        told = lambda: [(q.cover, q.sharp) for q in p.people(d, among)]
        self.assertFalse(await p.sharpen_cover(d, ann))             # none chosen
        p.set_cover(d, ann, one.id)
        with mock.patch.object(self.store, "download", side_effect=self.store.download) as read:
            self.assertTrue(await p.sharpen_cover(d, ann))
            self.assertTrue(await p.sharpen_cover(d, ann))
        self.assertEqual((read.call_count, told()), (1, [(one.id, True)]))
        with Image.open(io.BytesIO(await p.picture(d, one.id, sharp=True))) as got:
            self.assertEqual(got.size, (people_module.COVER,) * 2)
            self.assertGreater(got.convert("RGB").getpixel((256, 256))[2], 200)
        self.assertEqual(colour_of(await p.picture(d, one.id)), "blue")   # small everywhere else, as before
        self.assertNotIn(b"WEBP", self.store.conn.execute("SELECT picture_enc FROM people_covers").fetchone()[0])
        # Another, in one that can't be read: there is only the small one of it.
        p.set_cover(d, ann, other.id)
        with self.assertLogs("tgdrive.vision", "WARNING"), self.assertRaises(people_module.CoverError):
            await p.sharpen_cover(d, ann)
        self.assertEqual(told(), [(other.id, False)])
        p.set_cover(d, ann, one.id)
        self.assertEqual(told(), [(one.id, True)])
        p.reject(d, [one.id])                                       # not theirs after all
        self.assertEqual(told(), [(None, False)])
        self.keep(self.a, face())                                   # a photo that can't be read
        [bad] = self.faces(self.a)
        p.assign(d, [bad.id], ann)
        p.set_cover(d, ann, bad.id)
        with self.assertLogs("tgdrive.vision", "WARNING"), self.assertRaises(people_module.CoverError):
            await p.sharpen_cover(d, ann)
        p.delete(d, ann)
        self.assertEqual(self.rows("people_covers"), 0)

    def test_the_square_around_a_face(self):
        self.assertEqual(around((.4, .4, .2, .2), 1000, 1000), (340, 340, 660, 660))
        for box in ((0, 0, .1, .1), (.95, .9, .05, .1), (0, 0, 1, 1), (-.01, .5, .3, .5)):
            left, top, right, bottom = around(box, 300, 200)
            self.assertTrue(0 <= left < right <= 300 and 0 <= top < bottom <= 200, box)
            self.assertLessEqual(abs((right - left) - (bottom - top)), 1)

    async def test_turning_it_off_leaves_nothing(self):
        p = self.people
        p.enable(self.other)
        c = await self.store.upload(self.other, None, "c.jpg", gen(b"x"))
        p.keep(self.other, c, [Found(face())], False)
        await p.set_pictures(self.other, c, [cut("red")])
        for node in (self.a, self.b):
            await p.set_pictures(self.drive, node, [cut("blue")])
            self.keep(node, face(), pictured=True)
        await self.store.flush_thumbnails()
        await p.set_pictures(self.drive, self.b, [cut("green")])   # and one still waiting to be sent
        one = self.faces(self.a)[0]
        p.assign(self.drive, [one.id], p.create(self.drive, "Anna"))
        p.reject(self.drive, [one.id])
        self.assertEqual((p.enabled(self.drive), p.full(self.drive)), (True, False))
        p.enable(self.drive, full=True)
        self.assertTrue(p.full(self.drive))
        await p.disable(self.drive)
        self.assertEqual([self.rows(t) for t in ("faces", "face_scans", "people", "faces_apart", "sheets")], [1, 1, 0, 0, 1])
        self.assertEqual([n for n in os.listdir(self.store.thumb_dir) if ".s99." in n], [f"{c}.s99.0.thumb"])
        self.assertFalse(self.keep(self.a, face()))
        await p.set_pictures(self.drive, self.a, [cut("red")])   # cut before, stored after
        self.assertIsNone(await self.store.sheet(self.drive, self.a, thumbs.FACES_LEVEL, 0))

    async def test_deleting_the_file(self):
        self.keep(self.a, face())
        await self.people.set_pictures(self.drive, self.a, [cut("red")])
        await self.store.flush_thumbnails()
        [f] = self.faces(self.a)
        anna = self.people.create(self.drive, "Anna")
        self.people.assign(self.drive, [f.id], anna)
        self.people.set_cover(self.drive, anna, f.id)
        await self.store.delete(self.drive, self.a)
        self.assertEqual([self.rows(t) for t in ("faces", "face_scans", "sheets")], [0, 0, 0])
        self.assertEqual([(p.name, p.cover, p.faces) for p in self.people.people(self.drive, {self.b})], [("Anna", None, 0)])
        self.assertFalse(self.keep(self.a, face()))

    async def test_snapshot_and_a_database_from_before(self):
        self.keep(self.a, face())
        anna = self.people.create(self.drive, "Anna")
        self.people.assign(self.drive, [self.faces(self.a)[0].id], anna)
        path = os.path.join(self.tmp.name, "restored.db")
        db.restore(path, db.snapshot(self.store.conn))
        conn = db.connect(path)
        self.addCleanup(conn.close)
        again = People(Storage(conn, self.transport, chunk_size=4096))
        self.assertEqual([p.name for p in again.people(self.drive, {self.a})], ["Anna"])
        self.assertEqual(len(again.of_file(self.drive, self.a)), 1)
        # One from before faces: they are only added.
        conn.executescript("DROP TABLE people_covers; DROP TABLE faces_apart; UPDATE people SET cover_face_id = NULL; DROP TABLE faces; "
                           "DROP TABLE people; DROP TABLE face_scans; DROP TABLE face_drives;")
        conn.close()
        older = db.connect(path)
        self.addCleanup(older.close)
        self.assertFalse(People(Storage(older, self.transport, chunk_size=4096)).enabled(self.drive))
        self.assertEqual(older.execute("SELECT COUNT(*) FROM nodes").fetchone()[0], 2)
        self.assertEqual(older.execute("PRAGMA foreign_key_check").fetchall(), [])
        # One from before looking in one folder: it goes on with the whole drive.
        older.executescript("ALTER TABLE face_drives DROP COLUMN folders;")
        older.execute("INSERT INTO face_drives (drive_id, full, created_at) VALUES (?, 1, 0)", (self.drive.id,))
        older.commit()
        older.close()
        old = db.connect(path)
        self.addCleanup(old.close)
        people = People(Storage(old, self.transport, chunk_size=4096))
        self.assertEqual((people.full(self.drive), people.folders(self.drive)), (True, None))
        # One from when it could be only one folder, which stays chosen.
        old.executescript("ALTER TABLE face_drives DROP COLUMN folders; ALTER TABLE face_drives ADD COLUMN folder_id TEXT; "
                          "UPDATE face_drives SET folder_id = 'trip';")
        old.close()
        one = db.connect(path)
        self.addCleanup(one.close)
        people = People(Storage(one, self.transport, chunk_size=4096))
        self.assertEqual(people.folders(self.drive), ["trip"])
        # One from before blurry faces were only maybes: its people are to be put together again.
        one.executescript("ALTER TABLE face_drives DROP COLUMN grouped; ALTER TABLE faces DROP COLUMN merged; ALTER TABLE faces DROP COLUMN not_face; "
                          "ALTER TABLE people DROP COLUMN other_names_enc;")
        one.close()
        last = db.connect(path)
        self.addCleanup(last.close)
        people = People(Storage(last, self.transport, chunk_size=4096))
        self.assertTrue(people.outdated(self.drive))
        self.assertEqual(last.execute("SELECT COUNT(*) FROM faces WHERE merged OR not_face").fetchone()[0], 0)
        cat = people.create(self.drive, "Cat")
        people.call_also(self.drive, cat, ["Kitty"])
        self.assertEqual(people.named(self.drive, "kitty"), cat)


if __name__ == "__main__":
    unittest.main()
