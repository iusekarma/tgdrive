"""Searching photos and videos by what is in them: downloading a model, the
process it runs in, and what is made of a drive's files. The model here is
made up: it only knows colours."""
import asyncio
import hashlib
import io
import os
import sqlite3
import tempfile
import textwrap
import time
import unittest
from unittest import mock

import httpx
from PIL import Image

try:
    import numpy as np
except ImportError:
    raise unittest.SkipTest("numpy not installed (requirements-search.txt)")
try:
    from fastapi.testclient import TestClient
except ImportError:   # pragma: no cover
    raise unittest.SkipTest("fastapi not installed")

from app.config import Config
from app.server import create_app
from app.vision import client, models, search
from app.vision.client import Worker, WorkerError
from app.vision.models import Model, ModelFile, Models

DRIVE = "/api/drives/main"
COLOURS = {"red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255)}


def model(model_id: str, *contents: bytes) -> tuple[Model, dict[str, bytes]]:
    names = ("image", "text", "tokenizer")
    files = {n: ModelFile(f"{n}.bin", len(c), hashlib.sha256(c).hexdigest()) for n, c in zip(names, contents)}
    return (Model(model_id, model_id.title(), "", "MIT", f"test/{model_id}", "0123456789abcdef", files),
            {f"/test/{model_id}/resolve/0123456789abcdef/{n}.bin": c for n, c in zip(names, contents)})


ONE, ONE_FILES = model("one", b"i" * 5000, b"t" * 3000, b"k" * 10)
TWO, TWO_FILES = model("two", b"I" * 500, b"T" * 300, b"K" * 10)
CATALOG = {"one": ONE, "two": TWO}
SITE = {**ONE_FILES, **TWO_FILES}


def serve(request: httpx.Request) -> httpx.Response:
    data = SITE.get(request.url.path)
    if data is None:
        return httpx.Response(404)
    start = request.headers.get("range")
    if start:
        return httpx.Response(206, content=data[int(start[6:-1]):])
    return httpx.Response(200, content=data)


def picture(colour, size=(64, 48), form="PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, COLOURS.get(colour, colour)).save(buf, form)
    return buf.getvalue()


def sheet(colours, w=64, h=36) -> bytes:
    im = Image.new("RGB", (4 * w, -(-len(colours) // 4) * h))
    for i, c in enumerate(colours):
        im.paste(COLOURS[c], ((i % 4) * w, (i // 4) * h, (i % 4 + 1) * w, (i // 4 + 1) * h))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


async def colours(self, files, op, parts):
    """In place of Worker.ask: a picture's vector is its colour, a word's the colour it names."""
    out = []
    for part in parts:
        if op == "text":
            v = np.array(COLOURS.get(part.decode(), (90, 90, 90)), np.float32)
        else:
            v = np.asarray(Image.open(io.BytesIO(part)).convert("RGB"), np.float32).mean(axis=(0, 1)) + 1
        out.append(v / np.linalg.norm(v))
    return [], np.stack(out).astype(np.float32).tobytes()


class VisionBase(unittest.TestCase):
    """A server with a model that only knows colours; no tests of its own."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patch in (mock.patch.dict(search.CATALOG, CATALOG, clear=True),   # models.CATALOG is the same dict
                      mock.patch.object(search, "missing_packages", list),
                      mock.patch.object(Worker, "ask", colours),
                      mock.patch.object(search, "NUDGE", 0.05),
                      mock.patch.object(search.VisionSearch.nudge, "__defaults__", (0.05,))):
            patch.start()
            self.addCleanup(patch.stop)
        self.start()
        self.assertEqual(self.c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        self.assertEqual(self.c.post("/api/drives", json={"name": "main"}).status_code, 201)

    def start(self, vision="on"):
        cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local", bot_token=None, chat_id=None,
            local_dir=os.path.join(self.tmp.name, "blobs"), backup_passphrase=None, chunk_size=4096,
            backup_debounce=0.05, thumb_dir=os.path.join(self.tmp.name, "thumbs"), vision=vision,
            model_dir=os.path.join(self.tmp.name, "models"))
        client_ = TestClient(create_app(cfg))
        self.c = client_.__enter__()
        self.running = client_
        self.addCleanup(self.stop, client_)
        self.vision = self.c.app.state.vision
        self.vision.models._transport = httpx.MockTransport(serve)

    def stop(self, client_=None):
        if self.running is not None and client_ in (None, self.running):
            self.running, going = None, self.running
            going.__exit__(None, None, None)

    def upload(self, name, data=b"x", parent=None):
        r = self.c.put(f"{DRIVE}/files", params={"filename": name, **({"parent": parent} if parent else {})}, content=data)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def wait(self, what, seconds=8):
        end = time.monotonic() + seconds
        while not what():
            self.assertLess(time.monotonic(), end, "it never happened")
            time.sleep(0.02)

    def status(self):
        return self.c.get(f"{DRIVE}/vision").json()

    def turn_on(self, model_id="one"):
        self.assertEqual(self.c.put("/api/vision", json={"model": model_id}).status_code, 200)
        self.assertEqual(self.c.put(f"{DRIVE}/vision", json={"enabled": True}).status_code, 200)
        self.settled()

    def settled(self):
        self.wait(lambda: self.c.get("/api/vision").json()["ready"])
        self.wait(lambda: self.status()["missing"] == 0 and (self.status()["job"] or {"state": "done"})["state"] == "done")

    def find(self, status=200, **params):
        r = self.c.get(f"{DRIVE}/gallery", params=params)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def ids(self, **params):
        return [e["id"] for e in self.find(**params)["entries"]]


class VisionApi(VisionBase):
    def test_from_nothing_to_a_search(self):
        """Files there before it is turned on are found, once the model is downloaded."""
        red, blue = self.upload("a.png", picture("red")), self.upload("b.png", picture("blue"))
        self.upload("notes.txt")
        s = self.c.get("/api/vision").json()
        self.assertEqual((s["available"], s["model"], s["ready"]), (True, None, False))
        self.assertEqual(self.status(), {"enabled": False, "auto": True, "job": None, "task": None, "total": 2, "missing": 0, "blank": 0})
        self.find(409, content="red")
        self.turn_on()
        self.assertEqual(self.status()["total"], 2)
        got = self.find(content="red")
        self.assertEqual(([e["id"] for e in got["entries"]], got["total"], got["months"]), ([red], 1, None))
        self.assertGreater(got["entries"][0]["score"], 0.9)
        self.assertIsNone(got["entries"][0]["moment"])
        self.assertEqual(self.ids(content=" blue "), [blue])
        # The usual gallery is as it was.
        self.assertEqual(len(self.find()["months"]), 1)
        self.assertNotIn("score", self.find()["entries"][0])

    def test_new_files_trash_and_filters(self):
        self.turn_on()
        folder = self.c.post(f"{DRIVE}/folders", json={"name": "Trip"}).json()["id"]
        one, two = self.upload("1.png", picture("red")), self.upload("2.png", picture((250, 40, 40)), folder)
        self.wait(lambda: len(self.ids(content="red")) == 2)
        self.assertEqual(self.ids(content="red"), [one, two])   # best first
        self.assertEqual(self.ids(content="red", folder=folder), [two])
        self.assertEqual(self.ids(content="red", kind="video"), [])
        self.assertEqual(self.ids(content="red", offset=1, limit=1), [two])
        self.c.post(f"{DRIVE}/nodes/star", json={"ids": [two], "starred": True})
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [folder]})
        self.assertEqual(self.ids(content="red"), [one])
        self.c.post(f"{DRIVE}/nodes/trash", json={"ids": [one]})
        self.assertEqual(self.ids(content="red"), [])

    def test_photos_like_another(self):
        a, b, c = (self.upload(f"{i}.png", picture(p)) for i, p in enumerate(["green", (20, 250, 20), "blue"]))
        self.turn_on()
        self.assertEqual(self.ids(like=a), [b])
        self.assertEqual(self.ids(like=c), [])
        self.find(404, like="nothing")

    def test_how_close_a_match_has_to_be(self):
        faint = self.c.post(f"{DRIVE}/folders", json={"name": "Faint"}).json()["id"]
        # As close to red as 1, 0.93, 0.85, and, on its own, 0.17: less than is a match.
        near = [self.upload(f"{i}.png", picture(p)) for i, p in enumerate(["red", (240, 95, 0), (210, 130, 0)])]
        far = self.upload("far.png", picture((45, 180, 180)), faint)
        self.turn_on()
        self.assertEqual(self.ids(content="red"), near[:2])
        self.assertEqual(self.ids(content="red", match=0), near[:2])
        self.assertEqual(self.ids(content="red", match=-1), near)
        self.assertEqual(self.ids(content="red", match=1), near[:1])
        self.assertEqual(self.ids(content="red", folder=faint), [])
        self.assertEqual(self.ids(content="red", folder=faint, match=-1), [far])
        # Like the last of them: 0.98, 0.85.
        self.assertEqual(self.ids(like=near[2]), [near[1], near[0]])
        self.assertEqual(self.ids(like=near[2], match=1), [near[1], near[0]])
        self.assertEqual(self.ids(like=near[0], match=1), [near[1], near[2]])
        self.assertEqual(self.ids(like=far), [])
        self.assertEqual(self.ids(like=far, match=-1)[0], near[2])   # 0.51
        self.find(422, content="red", match=1.5)

    def test_larger_frames_of_a_video(self):
        """Sent while its preview is made, they are looked at instead of it."""
        self.turn_on()
        video = self.upload("clip.mp4", b"not really a video")
        self.assertEqual(self.c.post(f"{DRIVE}/files/{video}/frames").json(), {"levels": 1, "side": 640, "thumbnail": False})
        self.c.put(f"{DRIVE}/files/{video}/thumbnail", content=picture("green"))
        self.c.put(f"{DRIVE}/files/{video}/sheets/0/0", content=sheet(["green"] * 8))
        self.c.put(f"{DRIVE}/files/{video}/info", json={"sheets": {"base": 8, "levels": 1, "span": 16.0, "w": 64, "h": 36}})
        put = lambda m, at, colour: self.assertEqual(self.c.put(
            f"{DRIVE}/files/{video}/frames/0/{m}", params={"at": at}, content=picture(colour, (640, 360))).status_code, 204)
        put(2, 4.0, "red")   # not in order
        put(0, 0.5, "blue")
        put(1, 2.0, "blue")
        time.sleep(0.3)
        self.assertEqual((self.ids(content="red"), self.ids(content="green")), ([], []))
        self.assertEqual(self.c.post(f"{DRIVE}/files/{video}/frames/done").status_code, 202)
        self.wait(lambda: self.ids(content="red") == [video])
        self.assertEqual(self.find(content="red")["entries"][0]["moment"], 4.0)
        self.assertEqual(self.find(content="blue")["entries"][0]["moment"], 0.5)
        self.assertIsNone(self.find(content="green")["entries"][0]["moment"])
        self.settled()
        conn = self.c.app.state.store.conn
        self.assertEqual(conn.execute("SELECT frames FROM vectors").fetchone()[0], 3)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM face_scans").fetchone()[0], 0)
        self.assertEqual(self.c.post(f"{DRIVE}/files/{video}/frames").json()["levels"], 1)   # its preview is made again
        self.assertEqual(self.ids(content="red"), [video])                                  # and meanwhile it is still found

    def test_a_videos_moment(self):
        """A video is looked at once there is a picture of it, and again when its frames come."""
        video = self.upload("clip.mp4", b"not really a video")
        self.turn_on()
        self.assertEqual(self.status()["blank"], 1)
        self.c.put(f"{DRIVE}/files/{video}/thumbnail", content=picture("green"))
        self.wait(lambda: self.ids(content="green") == [video])
        self.assertIsNone(self.find(content="green")["entries"][0]["moment"])
        self.assertEqual(self.ids(content="red"), [])
        self.c.put(f"{DRIVE}/files/{video}/sheets/0/0", content=sheet(["blue"] * 6 + ["red", "red"]))
        self.c.put(f"{DRIVE}/files/{video}/info",
                   json={"sheets": {"base": 8, "levels": 1, "span": 16.0, "w": 64, "h": 36}})
        self.wait(lambda: self.ids(content="red") == [video])
        self.assertEqual(self.find(content="red")["entries"][0]["moment"], 12.0)
        self.assertEqual(self.status()["blank"], 0)

    def test_debug_details(self):
        self.c.app.state.cfg.debug = True

        def details(node_id):
            r = self.c.get(f"{DRIVE}/nodes/{node_id}/debug")
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()["vision"]
        red, notes = self.upload("a.png", picture("red")), self.upload("notes.txt")
        broken, video = self.upload("broken.jpg", b"not a picture"), self.upload("clip.mp4", b"not really a video")
        self.assertIsNone(details(notes))
        self.assertEqual((details(red)["enabled"], details(red)["state"]), (False, "missing"))
        self.turn_on()
        d = details(red)
        self.assertGreater(d.pop("sealed_bytes"), 0)
        self.assertEqual(d, {"enabled": True, "model_in_use": "one", "state": "done", "model": "one", "frames": 0,
                             "vectors": 1, "dimensions": 3, "moments": [], "error": None})
        self.assertEqual((details(broken)["state"], details(broken)["vectors"]), ("blank", 0))
        self.assertEqual(details(video)["state"], "missing")
        self.c.put(f"{DRIVE}/files/{video}/sheets/0/0", content=sheet(["blue"] * 6 + ["red", "red"]))
        self.c.put(f"{DRIVE}/files/{video}/info",
                   json={"sheets": {"base": 8, "levels": 1, "span": 16.0, "w": 64, "h": 36}})
        self.wait(lambda: details(video)["state"] == "done")
        d = details(video)
        self.assertEqual((d["frames"], d["vectors"], d["moments"][-1]), (8, 2, 12.0))
        with self.vision.store.conn:
            self.vision.store.conn.execute("UPDATE vectors SET model = 'two' WHERE node_id = ?", (red,))
        self.assertEqual((details(red)["state"], details(red)["model"]), ("outdated", "two"))

    def test_an_unreadable_photo_is_tried_once(self):
        self.upload("broken.jpg", b"not a picture")
        self.turn_on()
        s = self.status()
        self.assertEqual((s["missing"], s["blank"]), (0, 1))
        self.assertEqual(self.vision.without_picture(next(iter(self.vision.scanner.jobs.values())).drive), [])   # those are videos

    def test_what_is_stored_is_sealed_and_goes_when_turned_off(self):
        self.upload("a.png", picture("red"))
        self.turn_on()
        db = sqlite3.connect(os.path.join(self.tmp.name, "db", "t.db"))
        self.addCleanup(db.close)
        [(blob,)] = db.execute("SELECT vectors_enc FROM vectors").fetchall()
        plain = search._pack([None], np.array([[1, 0, 0]], np.float32))
        self.assertGreater(len(blob), len(plain))
        self.assertNotIn(b"null", blob)
        self.assertEqual(self.ids(content="red")[:1], self.ids(content="red"))
        self.assertTrue(self.vision._opened)
        self.c.post(f"{DRIVE}/lock")
        self.assertFalse(self.vision._opened)
        self.assertEqual(self.c.put(f"{DRIVE}/vision", json={"enabled": False}).json()["enabled"], False)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM vectors").fetchone(), (0,))
        self.find(409, content="red")

    def test_new_files_wait_when_not_automatic(self):
        def auto(on, status=200):
            r = self.c.patch(f"{DRIVE}/vision", json={"auto": on})
            self.assertEqual(r.status_code, status, r.text)
            return r.json()
        auto(False, 409)   # off in the drive
        self.assertEqual(self.c.post(f"{DRIVE}/vision/look").status_code, 409)
        self.turn_on()
        self.assertEqual(self.status()["auto"], True)
        self.assertEqual(auto(False)["auto"], False)
        red = self.upload("a.png", picture("red"))
        time.sleep(0.4)    # NUDGE is 0.05 here
        self.assertEqual((self.status()["missing"], self.vision._nudged), (1, {}))
        self.stop()
        self.start()       # nor when the drive is opened
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        time.sleep(0.4)
        self.assertEqual((self.status()["missing"], self.status()["auto"], self.ids(content="red")), (1, False, []))
        self.assertEqual(self.c.post(f"{DRIVE}/vision/look").json()["job"]["state"], "running")
        self.wait(lambda: self.ids(content="red") == [red])
        blue = self.upload("b.png", picture("blue"))
        time.sleep(0.4)
        self.assertEqual(self.ids(content="blue"), [])
        auto(True)         # catches up, and goes on
        self.wait(lambda: self.ids(content="blue") == [blue])
        green = self.upload("c.png", picture("green"))
        self.wait(lambda: self.ids(content="green") == [green])

    def test_changing_the_model_looks_again(self):
        red = self.upload("a.png", picture("red"))
        self.turn_on("one")
        self.assertEqual(self.ids(content="red"), [red])
        self.turn_on("two")
        rows = self.vision.store.conn.execute("SELECT model FROM vectors").fetchall()
        self.assertEqual([r["model"] for r in rows], ["two"])
        self.assertEqual(self.ids(content="red"), [red])
        self.assertTrue(self.vision.models.installed("one"))
        self.c.delete("/api/vision/models/one")
        self.assertFalse(self.vision.models.installed("one"))
        self.assertEqual(self.c.put("/api/vision", json={"model": "three"}).status_code, 404)

    def test_going_on_after_a_restart(self):
        self.turn_on()
        self.vision.scanner.hold(True)
        red = self.upload("late.png", picture("red"))
        self.stop()
        self.start()
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        self.wait(lambda: self.ids(content="red") == [red])

    def test_a_model_that_stops_pauses_the_job(self):
        async def broken(self, files, op, parts):
            raise WorkerError("the model stopped, probably for want of memory")
        red = self.upload("a.png", picture("red"))
        with mock.patch.object(Worker, "ask", broken):
            self.c.put("/api/vision", json={"model": "one"})
            self.c.put(f"{DRIVE}/vision", json={"enabled": True})
            self.wait(lambda: (self.status()["job"] or {}).get("state") == "paused")
            self.assertIn("want of memory", self.status()["job"]["error"])
            self.find(503, content="red")
            [task] = [t for t in self.c.get("/api/tasks").json()["tasks"] if t["kind"] == "vision"]
        self.c.post("/api/tasks/action", json={"id": task["id"], "action": "resume"})
        self.wait(lambda: self.ids(content="red") == [red])

    def test_turned_off_on_the_server(self):
        self.stop()
        self.start(vision="off")
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        s = self.c.get("/api/vision").json()
        self.assertEqual((s["available"], s["lacking"]), (False, []))
        self.assertEqual(self.c.put("/api/vision", json={"model": "one"}).status_code, 409)
        self.assertEqual(self.c.put(f"{DRIVE}/vision", json={"enabled": True}).status_code, 409)


class DownloadTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for patch in (mock.patch.dict(models.CATALOG, CATALOG, clear=True), mock.patch.object(models, "RETRY_WAIT", 0)):
            patch.start()
            self.addCleanup(patch.stop)
        self.asked = []

    def models(self, answer=serve):
        def noted(request):
            self.asked.append((request.url.path.rsplit("/", 1)[1], request.headers.get("range")))
            return answer(request)
        self.ready = []
        return Models(self.tmp.name, self.ready.append, transport=httpx.MockTransport(noted))

    async def test_a_cut_off_download_goes_on(self):
        class Cut(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"i" * 2000
                raise httpx.ReadError("cut")
        cut = [True]

        def answer(request):
            if cut and request.url.path.endswith("image.bin"):
                cut.clear()
                return httpx.Response(200, stream=Cut())
            return serve(request)
        m = self.models(answer)
        m.download("one")
        await m.downloads["one"].task
        self.assertTrue(m.installed("one"))
        self.assertEqual(self.ready, ["one"])
        self.assertEqual(self.asked[0], ("image.bin", None))
        self.assertTrue(self.asked[1][0] == "image.bin")
        with open(m.path(ONE, "image"), "rb") as f:
            self.assertEqual(f.read(), b"i" * 5000)
        self.assertEqual(m.list()[0]["download"], None)

    async def test_a_part_file_is_taken_up(self):
        m = self.models()
        path = m.path(ONE, "image")
        os.makedirs(os.path.dirname(path))
        with open(path + ".part", "wb") as f:
            f.write(b"i" * 1234)
        m.download("one")
        await m.downloads["one"].task
        self.assertEqual(self.asked[0], ("image.bin", "bytes=1234-"))
        self.assertTrue(m.installed("one"))

    async def test_a_changed_file_is_refused(self):
        m = self.models(lambda r: httpx.Response(200, content=b"x" * 5000))
        m.download("one")
        d = m.downloads["one"]
        await d.task
        self.assertIn("damaged", d.error)
        self.assertFalse(m.installed("one"))
        self.assertEqual(os.listdir(os.path.dirname(m.path(ONE, "image"))), [])
        self.assertEqual(self.ready, [])

    async def test_errors_are_told(self):
        for status, tries, words in ((404, 1, "refused (404)"), (503, models.ATTEMPTS, "answered 503")):
            self.asked.clear()
            m = self.models(lambda r: httpx.Response(status))
            m.download("one")
            d = m.downloads["one"]
            await d.task
            self.assertIn(words, d.error)
            self.assertEqual(len(self.asked), tries)

    async def test_cancelling(self):
        started = asyncio.Event()

        class Slow(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"i" * 10
                started.set()
                await asyncio.sleep(60)
        m = self.models(lambda r: httpx.Response(200, stream=Slow()))
        m.download("one")
        await started.wait()
        self.assertTrue(m.list()[0]["download"]["running"])
        await m.cancel("one")
        self.assertIsNone(m.list()[0]["download"])
        await m.remove("one")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "one")))


STUB = textwrap.dedent('''
    import json, os, struct, sys
    r, w = sys.stdin.buffer, sys.stdout.buffer
    while True:
        n = r.read(4)
        if len(n) < 4: break
        head = json.loads(r.read(struct.unpack(">I", n)[0]))
        parts = [r.read(k) for k in head["sizes"]]
        if parts[0] == b"die": os._exit(3)
        if parts[0] == b"hang":
            import time; time.sleep(60)
        if parts[0] == b"fail": reply, data = {"ok": False, "error": "no"}, b""
        else: reply, data = {"ok": True, "bad": []}, json.dumps(
            {"pid": os.getpid(), "secret": os.environ.get("TG_BOT_TOKEN"), "silent": os.environ.get("ORT_DISABLE_TELEMETRY"), "files": json.loads(sys.argv[1])["files"]}).encode()
        out = json.dumps({**reply, "sizes": [len(data)]}).encode()
        w.write(struct.pack(">I", len(out)) + out + data); w.flush()
''')


class WorkerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.program = os.path.join(self.tmp.name, "stub.py")
        with open(self.program, "w") as f:
            f.write(STUB)

    def worker(self, idle=60.0):
        w = Worker(1, idle, self.program)
        self.addAsyncCleanup(w.stop)
        return w

    async def ask(self, w, what=b"hi", files={"image": "a"}):
        import json
        return json.loads((await w.ask(files, "text", [what]))[1])

    async def test_one_process_with_no_secrets(self):
        with mock.patch.dict(os.environ, {"TG_BOT_TOKEN": "secret"}):
            w = self.worker()
            a, b = await asyncio.gather(self.ask(w), self.ask(w))
        self.assertEqual(a["pid"], b["pid"])
        self.assertIsNone(a["secret"])
        self.assertEqual(a["silent"], "1")   # ONNX Runtime tells no one of its use
        c = await self.ask(w, files={"image": "b"})   # another model: another process
        self.assertNotEqual(a["pid"], c["pid"])
        self.assertEqual(c["files"], {"image": "b"})

    async def test_it_comes_back_after_dying(self):
        w = self.worker()
        a = await self.ask(w)
        with self.assertRaisesRegex(WorkerError, "code 3"):
            await self.ask(w, b"die")
        self.assertNotEqual((await self.ask(w))["pid"], a["pid"])
        with self.assertRaisesRegex(WorkerError, "no"):
            await self.ask(w, b"fail")
        self.assertTrue(w.running)

    async def test_hanging_and_cancelled(self):
        w = self.worker()
        with mock.patch.object(client, "PATIENCE", 0.3):
            with self.assertRaisesRegex(WorkerError, "too long"):
                await self.ask(w, b"hang")
        task = asyncio.create_task(self.ask(w, b"hang"))
        await asyncio.sleep(0.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(w.running)
        self.assertIn("pid", await self.ask(w))   # and not the answer to the one before

    async def test_closed_when_idle(self):
        w = self.worker(idle=0.1)
        a = await self.ask(w)
        await asyncio.sleep(0.6)
        self.assertFalse(w.running)
        self.assertNotEqual((await self.ask(w))["pid"], a["pid"])


if __name__ == "__main__":
    unittest.main()
