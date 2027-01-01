"""Finding photos that are the same picture at another size, quality or crop:
the comparing itself, in its real process, and what is made of it."""
import asyncio
import io
import random
import sqlite3
import unittest
from unittest import mock

from PIL import Image, ImageDraw, ImageFilter

try:
    import cv2  # noqa: F401
    import numpy as np
except ImportError:
    raise unittest.SkipTest("numpy or opencv not installed (requirements-search.txt)")

from app import db, thumbs
from app.vision import similar, worker
from app.vision.client import Worker
from tests import test_vision as tv

DRIVE = tv.DRIVE


def scene(seed: int, size=(960, 720)) -> Image.Image:
    """A made-up photo: shapes on a gradient, a little blurred."""
    r = random.Random(seed)
    im = Image.linear_gradient("L").resize(size).convert("RGB")
    draw = ImageDraw.Draw(im)
    for _ in range(60):
        x, y, w, h = r.randrange(size[0]), r.randrange(size[1]), r.randrange(20, 220), r.randrange(20, 220)
        draw.__getattribute__(r.choice(("ellipse", "rectangle")))(
            (x, y, x + w, y + h), fill=tuple(r.randrange(256) for _ in range(3)))
    return im.filter(ImageFilter.GaussianBlur(1.5))


def saved(im: Image.Image, form="JPEG", **how) -> bytes:
    buf = io.BytesIO()
    im.save(buf, form, **how)
    return buf.getvalue()


def cropped(im: Image.Image, share: float) -> Image.Image:
    w, h = im.size
    left, top = round(w * (1 - share) / 2), round(h * (1 - share) / 3)
    return im.crop((left, top, left + round(w * share), top + round(h * share)))


class SamePictureTest(unittest.IsolatedAsyncioTestCase):
    async def test_copies_and_others(self):
        """In the process the server starts, on thumbnails as the server keeps them."""
        im = scene(1)
        moved = im.copy()
        moved.paste(scene(9).crop((0, 0, 300, 300)), (300, 200))
        cases = [("half size", im.resize((480, 360)), {}, 1), ("compressed", im, {"quality": 12}, 1),
                 ("cropped a little", cropped(im, 0.85), {}, 1), ("cropped more", cropped(im, 0.7), {}, 1),
                 ("another", scene(2), {}, 0), ("something in it changed", moved, {}, 0)]
        w = Worker(1)
        self.addAsyncCleanup(w.stop)
        bad, found = await w.ask({}, "same", [thumbs.make(saved(im, quality=92)), b"not a picture",
                                              *(thumbs.make(saved(c, **{"quality": 92, **how})) for _, c, how, _ in cases)])
        self.assertEqual((bad, found[0]), ([1], similar.UNREAD))
        for (name, *_, want), got in zip(cases, found[1:], strict=True):
            with self.subTest(name):
                self.assertEqual(got, want)

    def test_with_too_little_to_line_up(self):
        def same(a, b):
            return worker.answer_same(None, "same", [tv.picture(a, (320, 240)), b])[1][0]
        self.assertEqual(same("red", tv.picture("red", (160, 120))), 1)
        self.assertEqual(same("red", tv.picture("blue", (160, 120))), 0)
        self.assertEqual(same("red", tv.picture("red", (320, 100))), 0)   # another shape

    def test_the_shortlist_keeps_the_nearest(self):
        line = np.array([[np.cos(a), np.sin(a)] for a in np.linspace(0, 0.3, 30)] + [[-1, 0]], np.float32)
        with mock.patch.object(similar, "BLOCK", 7):
            near = dict(row for start in range(0, 31, 7) for row in similar.nearest(line, start, 0.75))
        self.assertNotIn(30, near)
        self.assertEqual(sorted(near[0]), list(range(1, 21)))
        self.assertEqual({len(n) for n in near.values()}, {similar.NEIGHBOURS})


async def ask(self, files, op, parts):
    """In place of Worker.ask: the comparing is the real one, without its process."""
    if op != "same":
        return await tv.colours(self, files, op, parts)
    return [], (await asyncio.to_thread(worker.answer_same, None, op, parts))[1]


class SimilarApi(tv.VisionBase):
    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(Worker, "ask", ask),):
            patch.start()
            self.addCleanup(patch.stop)
        for m in tv.CATALOG.values():   # colours alone don't tell scenes apart: everything is compared
            object.__setattr__(m, "alike_floor", 0.0)

    def similar(self, **params):
        r = self.c.get(f"{DRIVE}/similar", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def look(self, status=202):
        r = self.c.post(f"{DRIVE}/similar/look")
        self.assertEqual(r.status_code, status, r.text)
        if status == 202:
            self.wait(lambda: not (s := self.similar())["listing"] and (s["job"] or {"state": "done"})["state"] == "done")
        return self.similar()

    def groups(self, **params):
        return [[e["id"] for e in g["entries"]] for g in self.similar(**params)["groups"]]

    def post(self, what, status=204, **body):
        r = self.c.post(f"{DRIVE}/similar/{what}", json=body)
        self.assertEqual(r.status_code, status, r.text)

    def rows(self):
        return self.c.app.state.store.conn.execute("SELECT * FROM alike").fetchall()

    def test_found_kept_and_trashed(self):
        im = scene(1)
        small = self.upload("small.jpg", saved(im.resize((480, 360))))
        full = self.upload("full.jpg", saved(im, quality=95))
        twin = self.upload("twin.jpg", saved(im, quality=95))   # the same contents: not for here
        other = self.upload("other.jpg", saved(scene(2)))
        self.look(409)   # content search is off
        self.assertFalse(self.similar()["ready"])
        self.turn_on()
        self.assertEqual(self.groups(), [])   # nothing by itself
        found = self.look()
        self.assertEqual(self.groups(), [[full, small]])   # the best first
        self.assertEqual(found["wasted"], found["groups"][0]["entries"][1]["size"])
        self.assertEqual((found["ready"], found["error"], found["groups"][0]["entries"][0]["path"]), (True, None, []))
        self.assertEqual(len(self.rows()), 3)   # three contents

        # Again: only what is new is compared.
        with mock.patch.object(Worker, "ask", side_effect=AssertionError("compared again")):
            self.assertIsNone(self.look()["error"])
        crop = self.upload("crop.jpg", saved(cropped(im, 0.8)))
        self.settled()
        self.look()
        self.assertEqual(len(self.rows()), 6)
        self.assertEqual(self.groups(), [[full, crop, small]])

        # The first of two with the same contents goes: the other stands for it.
        self.assertEqual(self.c.post(f"{DRIVE}/nodes/trash", json={"ids": [full]}).status_code, 204)
        self.assertEqual(self.groups(), [[twin, crop, small]])
        self.post("trash", 409, ids=[twin, crop, small])
        self.post("trash", 409, ids=[other])
        self.assertEqual(len(self.groups()[0]), 3)
        self.post("trash", ids=[crop, small])
        self.assertEqual(self.groups(), [])

    def test_not_the_same(self):
        im = scene(3)
        a, b, c = (self.upload(f"{n}.jpg", saved(im.resize((n, n * 3 // 4)))) for n in (900, 700, 500))
        self.turn_on()
        self.look()
        self.assertEqual(self.groups(), [[a, b, c]])
        self.post("apart", ids=[c], others=[a, b])
        self.assertEqual(self.groups(), [[a, b]])
        self.post("apart", ids=[c], others=[a, b], apart=False)   # taken back
        self.assertEqual(self.groups(), [[a, b, c]])
        self.post("apart", ids=[c], others=[a, b])
        # Found again, it is still as it was said; and a snapshot has that, and only that.
        self.c.app.state.similar._keep(mock.Mock(id=self.drive_id()), {tuple(sorted((a, c))): 1})
        self.assertEqual(self.groups(), [[a, b]])
        import gzip
        import os
        out = os.path.join(self.tmp.name, "copy.db")
        with open(out, "wb") as f:
            f.write(gzip.decompress(db.snapshot(self.c.app.state.store.conn)))
        copy = sqlite3.connect(out)
        self.assertEqual(copy.execute("SELECT COUNT(*), MIN(chosen) FROM alike").fetchone(), (2, 1))
        copy.close()
        # Turned off in the drive, what was found goes, and what was said stays.
        self.assertEqual(self.c.put(f"{DRIVE}/vision", json={"enabled": False}).status_code, 200)
        self.assertEqual({r["chosen"] for r in self.rows()}, {1})
        self.post("apart", 404, ids=[a, "nothing"])

    def drive_id(self):
        return self.c.app.state.store.conn.execute("SELECT id FROM drives WHERE name = 'main'").fetchone()["id"]

    def test_a_new_thumbnail_is_compared_again(self):
        im = scene(4)
        a = self.upload("a.jpg", saved(im))
        self.upload("b.jpg", saved(im.resize((480, 360))))
        self.turn_on()
        self.look()
        self.assertEqual(len(self.groups()), 1)
        r = self.c.put(f"{DRIVE}/files/{a}/thumbnail", content=saved(scene(5)))
        self.assertLess(r.status_code, 300, r.text)
        self.assertEqual((self.groups(), len(self.rows())), ([], 0))
        self.look()
        self.assertEqual((self.groups(), len(self.rows())), ([], 1))

    def test_many_are_given_as_pairs(self):
        self.turn_on()
        ids = [self.upload(f"{n}.jpg", saved(scene(6).resize((n, n * 3 // 4)))) for n in range(400, 1100, 100)]
        self.settled()
        self.look()
        groups = self.groups()
        self.assertGreater(len(groups), 1)
        self.assertEqual({len(g) for g in groups}, {2})
        self.assertEqual({i for g in groups for i in g}, set(ids))
        self.assertEqual(len(self.similar(limit=1)["groups"]), 1)
        paged = [g for n in range(len(groups)) for g in self.similar(limit=1, offset=n)["groups"]]
        self.assertEqual(paged, self.similar()["groups"])
        self.post("trash", 409, ids=ids)

    def test_without_opencv_what_looks_alike_is_listed(self):
        """Photos and videos by their vectors alone: colours, here."""
        self.c.app.state.similar.checks = False
        self.turn_on()
        big = self.upload("big.png", tv.picture("red", (640, 480)))
        small = self.upload("small.png", tv.picture("red", (64, 48)))
        near = self.upload("near.png", tv.picture((255, 130, 0), (32, 24)))   # 0.89 like red
        self.upload("blue.png", tv.picture("blue"))
        films = [self.upload(f"{n}.mp4", b"x" * (100 - n)) for n in range(3)]
        for film, seen in zip(films, (["red", "green"], ["red", "green"], ["red", "blue"])):
            self.keep(film, seen)
        self.settled()
        with mock.patch.object(Worker, "ask", side_effect=AssertionError("nothing is compared")):
            found = self.look()
        self.assertEqual((found["checks"], found["available"], found["job"]), (False, True, None))
        self.assertEqual({tuple(g) for g in self.groups()}, {(big, small, near), tuple(films[:2])})
        self.assertEqual({g["checked"] for g in found["groups"]}, {False})
        self.assertEqual({tuple(g) for g in self.groups(closeness=1)}, {(big, small), tuple(films[:2])})
        folder = self.c.post(f"{DRIVE}/folders", json={"name": "Trip"}).json()["id"]
        inside = self.upload("there.png", tv.picture("red", (100, 75)), folder)
        self.settled()
        self.look()
        self.assertEqual(self.groups(folder=folder), [])
        self.assertEqual({tuple(g) for g in self.groups(folder=folder, elsewhere=True)}, {(big, inside, small, near)})
        self.post("trash", ids=[inside])
        # None of a group as it is shown can go whole.
        self.assertEqual(self.c.post(f"{DRIVE}/similar/trash?closeness=1", json={"ids": [big, small]}).status_code, 409)
        self.post("apart", ids=[near], others=[big, small])
        self.look()
        self.assertEqual({tuple(g) for g in self.groups()}, {(big, small), tuple(films[:2])})
        self.post("trash", ids=[small, films[1]])
        self.assertEqual(self.groups(), [])

        # With OpenCV from then on, photos are compared after all.
        self.c.app.state.similar.checks = True
        self.look()
        self.assertEqual({r["same"] for r in self.rows() if films[0] not in (r["a"], r["b"]) and not r["chosen"]}, {0})

    def keep(self, node_id, colours):
        state = self.c.app.state
        got = []
        with mock.patch.object(state.vision, "drive_status", side_effect=lambda drive: got.append(drive) or {}):
            self.status()
        vectors = np.array([tv.COLOURS[c] for c in colours], np.float32) / 255
        self.assertTrue(self.c.portal.call(
            state.vision._keep, got[0], node_id, "one", 1, [float(i) for i in range(len(colours))], vectors))

    def test_how_much_of_a_video_is_in_another(self):
        x, y, z = np.eye(3, dtype=np.float32)
        each = [[x, y], [x], [x, y, z], [z]]   # the second is part of the first, not the other way round
        starts = np.cumsum([0] + [len(e) for e in each])
        for size in (1, 3, 100):
            with mock.patch.object(similar, "BLOCK", size):
                cut = similar.blocks(starts)
                self.assertEqual([i for a, b in cut for i in range(a, b)], [0, 1, 2, 3])
                found = {}
                for first, last in cut:
                    found |= similar.likeness(np.concatenate([np.stack(e) for e in each]), starts, first, last, 0.1)
            self.assertEqual({k: round(v, 2) for k, v in found.items()}, {
                (0, 1): .5, (0, 2): 1, (1, 0): 1, (1, 2): 1, (2, 0): .67, (2, 1): .33, (2, 3): .33, (3, 2): 1})

    def test_the_task(self):
        for n in (900, 600):
            self.upload(f"{n}.jpg", saved(scene(7).resize((n, n * 3 // 4))))
        self.turn_on()
        self.c.app.state.tasks.hold(True)
        self.c.post(f"{DRIVE}/similar/look")
        self.wait(lambda: self.similar()["job"])
        task = next(t for t in self.c.get("/api/tasks").json()["tasks"] if t["kind"] == "alike")
        self.assertEqual((task["name"], task["progress"]["total"]), ("Looking for similar photos", 1))
        r = self.c.post("/api/tasks/action", json={"id": task["id"], "action": "cancel"})
        self.assertLess(r.status_code, 300, r.text)
        self.assertIsNone(self.similar()["job"])
        self.c.app.state.tasks.hold(False)
        self.look()
        self.assertEqual(len(self.groups()), 1)


if __name__ == "__main__":
    unittest.main()
