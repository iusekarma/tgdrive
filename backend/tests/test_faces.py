"""Finding faces: the steps around the two models, the process they run in, and downloading them."""
from __future__ import annotations

import hashlib
import io
import math
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

import httpx
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

try:
    import numpy as np
    import onnxruntime  # noqa: F401
    import tokenizers  # noqa: F401
except ImportError:
    raise unittest.SkipTest("requirements-search.txt isn't installed") from None

from app import thumbs
from app.config import Config
from app.server import create_app
from app.vision import faces as faces_module
from app.vision import worker
from app.vision.client import Worker, WorkerError
from app.vision.faces import FaceReader
from app.vision.models import FACES, Model, ModelFile, Models

CUT_SIZE = faces_module.CUT ** 2 * 3
FIND, KNOW = b"f" * 300, b"k" * 700
CATALOG = {"faces": Model("faces", "Faces", "", "MIT", "some/know", "b" * 40, {
    "find": ModelFile("find.onnx", 300, hashlib.sha256(FIND).hexdigest(), "other/find", "a" * 40),
    "know": ModelFile("know.onnx", 700, hashlib.sha256(KNOW).hexdigest())}, vector=128)}


def serve(request: httpx.Request) -> httpx.Response:
    content = {f"/other/find/resolve/{'a' * 40}/find.onnx": FIND,
               f"/some/know/resolve/{'b' * 40}/know.onnx": KNOW}.get(request.url.path)
    return httpx.Response(404) if content is None else httpx.Response(200, content=content)


def png(im: Image.Image, **options) -> bytes:
    buf = io.BytesIO()
    im.save(buf, **{"format": "PNG", **options})
    return buf.getvalue()


class StepsTest(unittest.TestCase):
    def test_a_face_is_straightened(self):
        """However it is turned, moved and sized, its points end up where SFace wants them."""
        colours = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (0, 255, 255)]
        for angle, scale in ((0, 1.0), (30, 2.5), (-75, 1.7), (180, 3.0)):
            c, s = scale * math.cos(math.radians(angle)), scale * math.sin(math.radians(angle))
            middle = worker.POINTS - 56
            points = np.stack([c * middle[:, 0] - s * middle[:, 1], s * middle[:, 0] + c * middle[:, 1]], axis=1) + 300
            im = Image.new("RGB", (600, 600))
            draw = ImageDraw.Draw(im)
            for (x, y), colour in zip(points, colours):
                draw.ellipse((x - 5 * scale, y - 5 * scale, x + 5 * scale, y + 5 * scale), fill=colour)
            cut = worker.straighten(im, points)
            self.assertEqual(cut.shape, (3, 112, 112))
            for (x, y), colour in zip(worker.POINTS, colours):
                np.testing.assert_allclose(cut[:, round(y), round(x)], colour, atol=2, err_msg=f"{angle} {scale}")
                # and its edge is 5 pixels away, so the scale is right
                self.assertLess(cut[:, round(y) + 8, round(x)].max(), 30)

    def test_the_scale_is_fitted_as_sface_was_taught(self):
        """No turn and scale bring the points of a face seen from the side to
        SFace's. The nearest is 1.14 times the picture's size measured in the
        square, as OpenCV does, but 1.30 measured in the picture."""
        points = worker.POINTS * (0.4, 1.0) + (100, 100)
        im = Image.new("RGB", (300, 300), "white")
        edge = points[:, 1].mean() - 30
        ImageDraw.Draw(im).rectangle((0, 0, 299, round(edge)), fill="black")
        cut = worker.straighten(im, points)
        at = int(np.argmax(cut[0, :, 56] > 128))   # the first white row
        self.assertAlmostEqual(at, worker.POINTS[:, 1].mean() - 30 * 1.14, delta=1.5)

    def test_one_box_a_face(self):
        boxes = np.array([[0, 0, 100, 100], [5, 5, 100, 100], [200, 0, 50, 50], [80, 0, 100, 100]], np.float32)
        self.assertEqual(worker.separate(boxes, np.array([.85, .95, .9, .82])), [1, 2, 3])
        self.assertEqual(worker.separate(boxes[:0], np.zeros(0)), [])

    def test_only_the_expected_model_is_opened_up(self):
        size = b"\x0a\x03\x08\x80\x05"
        out = worker.any_size(b"before" + size * 2 + b"after")
        self.assertEqual(out, b"before\x0a\x03\x12\x01h\x0a\x03\x12\x01wafter")
        with self.assertRaises(ValueError):
            worker.any_size(b"another model")

    def test_pictures_as_looked_at(self):
        turned = Image.new("RGB", (3000, 1500))
        exif = turned.getexif()
        exif[0x0112] = 6   # taken on its side
        self.assertEqual(worker.upright(png(turned, format="JPEG", exif=exif), False).size, (800, 1600))
        self.assertEqual(worker.upright(png(Image.new("RGBA", (320, 180))), True).size, (640, 360))
        self.assertEqual(worker.upright(png(Image.new("L", (500, 300))), False).size, (500, 300))
        with mock.patch.object(worker, "MAX_PIXELS", 1000), self.assertRaises(ValueError):
            worker.upright(png(Image.new("RGB", (100, 100))), False)
        with self.assertRaises(OSError):   # a format the app doesn't open
            worker.upright(png(Image.new("RGB", (10, 10)), format="TIFF"), False)

    def test_a_thumbnail_in_a_process_of_its_own(self):
        """Where nothing has made Pillow load what reads WebP yet, as in the worker."""
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import worker; "
                "print(worker.upright(sys.stdin.buffer.read(), True).size)")
        thumb = thumbs.make(png(Image.new("RGB", (640, 400))))
        got = subprocess.run([sys.executable, "-c", code, os.path.dirname(worker.__file__)], input=thumb, capture_output=True)
        self.assertEqual(got.stdout.strip(), b"(640, 400)", got.stderr.decode())

    def test_agreed_with_the_server(self):
        self.assertEqual((worker.CUT, worker.VECTOR), (faces_module.CUT, FACES["faces"].vector))
        self.assertEqual((worker.FACE_SIDE, worker.MAX_PIXELS), (thumbs.PHOTO_SIDE, thumbs.MAX_PIXELS))

    def test_an_answer(self):
        class Two:
            def look(self, picture, small):
                if picture == b"bad":
                    raise OSError("cannot identify image file")
                return [(np.full(worker.ROW - 1, 2 if small else 1, np.float32), bytes(CUT_SIZE))] * len(picture)
        reply, data = worker.answer_faces(Two(), "small", [b"", b"bad", b"xx"])
        size = worker.ROW * 4 + CUT_SIZE
        self.assertEqual(len(data), 2 * size)
        rows = np.stack([np.frombuffer(data, np.float32, worker.ROW, at) for at in (0, size)])
        self.assertEqual((reply, rows[:, 0].tolist(), rows[0, 1]), ({"ok": True, "bad": [1]}, [2, 2], 2))
        self.assertEqual(worker.answer_faces(Two(), "faces", [b"bad"]), ({"ok": True, "bad": [0]}, b""))
        self.assertFalse(worker.answer_faces(Two(), "text", [b"a"])[0]["ok"])


STUB = textwrap.dedent('''
    import json, struct, sys
    from array import array
    r, w = sys.stdin.buffer, sys.stdout.buffer
    while True:
        n = r.read(4)
        if len(n) < 4: break
        head = json.loads(r.read(struct.unpack(">I", n)[0]))
        for k in head["sizes"]: r.read(k)
        side = 80 if head["op"] == "faces" else 20
        data = (array("f", [0, .1, .2, .3, .4, side, .9] + [1] + [0] * 127).tobytes() + b"a" * 49152
                + array("f", [2, .5, .5, .1, .1, 10, .8] + [0] * 128).tobytes() + b"b" * 49152)
        out = json.dumps({"ok": True, "bad": [1], "sizes": [len(data)]}).encode()
        w.write(struct.pack(">I", len(out)) + out + data); w.flush()
''')


class ReaderTest(unittest.IsolatedAsyncioTestCase):
    async def test_faces_of_each_picture(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(FACES, CATALOG, clear=True):
            program = os.path.join(tmp, "stub.py")
            with open(program, "w") as f:
                f.write(STUB)
            reader = FaceReader(Models(tmp, transport=httpx.MockTransport(serve), catalogue=FACES), Worker(1, 60, program))
            with self.assertRaisesRegex(WorkerError, "isn't downloaded"):
                await reader.read([b"a"])
            reader.download()
            await reader.models.downloads["faces"].task
            self.assertTrue(reader.ready)
            first, bad, third, none = await reader.read([b"a", b"b", b"c", b"d"])
            self.assertIsNone(bad)
            self.assertEqual(none, [])
            self.assertEqual([round(v, 4) for v in first[0].box], [.1, .2, .3, .4])
            self.assertEqual((first[0].side, first[0].vector.shape, float(first[0].vector[0])), (80, (128,), 1))
            self.assertEqual((first[0].cut, third[0].cut), (b"a" * CUT_SIZE, b"b" * CUT_SIZE))
            self.assertIsNone(third[0].vector)   # too small to know anyone by
            self.assertEqual((await reader.read([b"a", b"b", b"c"], small=True))[0][0].side, 20)
            await reader.stop()


class ApiTest(unittest.TestCase):
    def start(self, vision="on"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.dict(FACES, CATALOG, clear=True),
                      mock.patch.object(faces_module, "missing_packages", list)):
            patch.start()
            self.addCleanup(patch.stop)
        client = TestClient(create_app(Config(
            db_path=os.path.join(tmp.name, "t.db"), transport="local", bot_token=None, chat_id=None,
            local_dir=os.path.join(tmp.name, "blobs"), backup_passphrase=None, chunk_size=4096, backup_debounce=0.05,
            thumb_dir=os.path.join(tmp.name, "thumbs"), vision=vision, model_dir=os.path.join(tmp.name, "models"))))
        c = client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        self.assertEqual(c.get("/api/faces").status_code, 401)
        self.assertEqual(c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        return c

    def until(self, what, seconds=8):
        end = time.monotonic() + seconds
        while not (got := what()):
            self.assertLess(time.monotonic(), end, "it never happened")
            time.sleep(0.02)
        return got

    def test_downloading_the_model(self):
        c = self.start()
        models = c.app.state.faces.reader.models
        models._transport = httpx.MockTransport(lambda request: httpx.Response(404))
        s = c.get("/api/faces").json()
        self.assertEqual((s["available"], s["ready"], s["model"]["size"]), (True, False, 1000))
        self.assertEqual(c.put("/api/faces").status_code, 200)

        def failed():
            return [t for t in c.get("/api/tasks").json()["tasks"] if t["kind"] == "model" and t["state"] == "error"]
        [task] = self.until(failed)
        self.assertEqual((task["id"], task["actions"]), ("model:faces", ["retry", "dismiss"]))
        models._transport = httpx.MockTransport(serve)
        c.post("/api/tasks/action", json={"id": task["id"], "action": "retry"})
        self.until(lambda: c.get("/api/faces").json()["ready"])
        self.assertEqual(c.post("/api/tasks/action", json={"id": task["id"], "action": "retry"}).status_code, 404)
        # Those to search with are apart.
        self.assertNotIn("faces", [m["id"] for m in c.get("/api/vision").json()["models"]])
        self.assertFalse(c.delete("/api/faces/model").json()["ready"])

    def test_turned_off_on_the_server(self):
        c = self.start("off")
        self.assertFalse(c.get("/api/faces").json()["available"])
        self.assertEqual(c.put("/api/faces").status_code, 409)


if __name__ == "__main__":
    unittest.main()
