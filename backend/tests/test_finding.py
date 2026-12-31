"""Looking through a drive for faces: what is there, what is new, what is read for something else, each once."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image

try:
    import numpy as np
    from fastapi.testclient import TestClient
except ImportError:
    raise unittest.SkipTest("numpy not installed (requirements-search.txt)") from None

from app.config import Config
from app.server import create_app
from app.storage import StorageError
from app.transport.local import LocalTransport
from app.vision import faces as faces_module
from app.vision import finding, sharp
from app.vision.client import WorkerError
from app.vision.faces import CUT, Face, FaceReader
from app.vision.models import Models

DRIVE = "/api/drives/main"
COLOURS = {"red": (250, 0, 0), "green": (0, 250, 0), "blue": (0, 0, 250), "black": (0, 0, 0)}


def picture(colour, size=(400, 300), form="PNG", noise=False) -> bytes:
    im = Image.new("RGB", size, COLOURS[colour])
    if noise:   # so it takes some room
        im.paste(Image.effect_noise((size[0], size[1] // 2), 90).convert("RGB"), (0, size[1] // 2))
    buf = io.BytesIO()
    im.save(buf, form)
    return buf.getvalue()


def sheet(colours, w=64, h=36) -> bytes:
    im = Image.new("RGB", (4 * w, -(-len(colours) // 4) * h))
    for i, c in enumerate(colours):
        im.paste(COLOURS[c], ((i % 4) * w, (i // 4) * h, (i % 4 + 1) * w, (i // 4 + 1) * h))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


class FindingTest(unittest.TestCase):
    """The model is played by one that sees a face, whose vector is its
    colour, in every picture that isn't black at the top."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.looks: list[tuple[str, bool]] = []   # each picture looked at: its colour, and whether as a small one
        self.fetched: list[str] = []              # what was fetched from the channel
        self.wrong: Exception | None = None
        self.slow = 0.0
        test, got = self, LocalTransport.get

        async def read(reader, pictures, small=False):
            import asyncio
            await asyncio.sleep(test.slow)
            if test.wrong is not None:
                raise test.wrong
            return [test.see(p, small) for p in pictures]

        async def get(transport, ref, *args, **kw):
            test.fetched.append(ref.file_id)
            return await got(transport, ref, *args, **kw)
        for patch in (mock.patch.object(faces_module, "missing_packages", list), mock.patch.object(FaceReader, "read", read),
                      mock.patch.object(Models, "installed", lambda models, model_id: True),
                      mock.patch.object(LocalTransport, "get", get),
                      mock.patch.object(finding.FaceFinder.nudge, "__defaults__", (0.05,))):
            patch.start()
            self.addCleanup(patch.stop)
        self.start()
        self.assertEqual(self.c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        self.assertEqual(self.c.post("/api/drives", json={"name": "main"}).status_code, 201)

    def see(self, data, small):
        try:
            with Image.open(io.BytesIO(data)) as im:
                size, at = im.size, im.convert("RGB").getpixel((im.width // 2, im.height // 4))
        except OSError:
            return None
        colour = min(COLOURS, key=lambda c: sum(abs(a - b) for a, b in zip(COLOURS[c], at)))
        self.looks.append((colour, small))
        if colour == "black":
            return []
        v = np.zeros(128, np.float32)
        v[list(COLOURS).index(colour)] = 1
        return [Face((.4, .2, .2, .2), min(size) * .2 * (2 if small else 1), .9, v, bytes(COLOURS[colour]) * CUT ** 2)]

    def start(self, vision="on", ffmpeg="off"):
        cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local", bot_token=None, chat_id=None,
            local_dir=os.path.join(self.tmp.name, "blobs"), backup_passphrase=None, chunk_size=1024 * 1024,
            backup_debounce=30, thumb_dir=os.path.join(self.tmp.name, "thumbs"), vision=vision, chunk_cache_mb=0, ffmpeg=ffmpeg,
            model_dir=os.path.join(self.tmp.name, "models"))
        self.running = TestClient(create_app(cfg))
        self.c = self.running.__enter__()
        self.addCleanup(self.stop, self.running)
        self.finder = self.c.app.state.faces

    def stop(self, client=None):
        if self.running is not None and client in (None, self.running):
            self.running, going = None, self.running
            going.__exit__(None, None, None)

    def upload(self, name, data=b"x", parent=None):
        r = self.c.put(f"{DRIVE}/files", params={"filename": name} | ({"parent": parent} if parent else {}), content=data)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def wait(self, what, seconds=8):
        end = time.monotonic() + seconds
        while not (got := what()):
            self.assertLess(time.monotonic(), end, f"it never happened: {self.status()}")
            time.sleep(0.02)
        return got

    def status(self):
        return self.c.get(f"{DRIVE}/faces").json()

    def turn_on(self, full=False):
        r = self.c.put(f"{DRIVE}/faces", json={"enabled": True, "full": full})
        self.assertEqual(r.status_code, 200, r.text)
        self.settled()

    def settled(self):
        def still():
            s = self.status()
            return (s["missing"] == 0 and (not s["full"] or s["photos"]["files"] == 0) and not self.finder._passed
                    and not self.finder._nudged and all((s[j] or {"state": "done"})["state"] == "done" for j in ("job", "full_job")))
        self.wait(still)

    def rows(self, node_id):
        conn = self.c.app.state.store.conn
        scan = conn.execute("SELECT full, frames, readable FROM face_scans WHERE node_id = ?", (node_id,)).fetchone()
        return tuple(scan) if scan else None, conn.execute("SELECT COUNT(*) FROM faces WHERE node_id = ?", (node_id,)).fetchone()[0]

    def hashes_gone(self):
        with self.c.app.state.store.conn as conn:
            conn.execute("UPDATE nodes SET content_hash = NULL")

    def test_what_is_there_already(self):
        red, black = self.upload("a.png", picture("red")), self.upload("b.png", picture("black"))
        self.upload("notes.txt")
        s = self.status()
        self.assertEqual((s["enabled"], s["total"], s["missing"]), (False, 2, 0))
        self.fetched.clear()
        self.turn_on()
        s = self.status()
        self.assertEqual((s["enabled"], s["full"], s["with_faces"], s["blank"], s["photos"]["files"]), (True, False, 1, 0, 2))
        self.assertEqual(sorted(self.looks), [("black", True), ("red", True)])
        self.assertEqual(self.fetched, [])                       # only thumbnails, here already
        self.assertEqual((self.rows(red), self.rows(black)), (((0, 0, 1), 1), ((0, 0, 1), 0)))
        self.assertEqual(s["photos"]["size"], len(picture("red")) + len(picture("black")))
        s = self.c.put(f"{DRIVE}/faces", json={"enabled": False}).json()
        self.assertEqual((s["enabled"], self.rows(red)), (False, (None, 0)))

    def test_put_together(self):
        for i in range(3):
            self.upload(f"red{i}.png", picture("red", (400 + i, 300)))
        self.upload("green.png", picture("green"))
        self.turn_on()
        self.wait(lambda: self.status()["people"] == 1 and not self.status()["grouping"])
        self.c.put(f"{DRIVE}/faces", json={"enabled": False})
        self.assertEqual((self.status()["people"], self.status()["grouping"]), (0, False))

    def test_more_frames_of_a_video(self):
        self.turn_on()
        video = self.upload("clip.mp4", b"not really a video")
        self.assertEqual(self.status()["unframed"], 1)
        put = lambda level, part, colours: self.c.put(f"{DRIVE}/files/{video}/sheets/{level}/{part}", content=sheet(colours))
        plan = lambda levels: self.c.put(f"{DRIVE}/files/{video}/info", json={
            "sheets": {"base": 16, "levels": levels, "span": 640.0, "w": 64, "h": 36}})
        put(0, 0, ["black"] * 16)
        plan(1)
        self.wait(lambda: self.rows(video) == ((0, 16, 1), 0))
        put(1, 0, ["black"] * 15 + ["red"])
        put(2, 0, ["black"] * 16)
        put(2, 1, ["black", "blue"] + ["black"] * 14)
        put(3, 0, ["green"] * 16)   # more than are looked at
        plan(4)
        self.wait(lambda: self.rows(video) == ((0, 64, 1), 2))
        drive = self.finder.rough.jobs[next(iter(self.finder.rough.jobs))].drive
        self.assertEqual(sorted(f.moment for f in self.finder.people.of_file(drive, video)), [350.0, 620.0])
        self.assertEqual((self.status()["unframed"], self.status()["missing"]), (0, 0))

    # --- larger frames, sent while a preview is made ---

    def begin(self, video):
        r = self.c.post(f"{DRIVE}/files/{video}/frames")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def frame(self, video, level, m, at, data, status=204):
        r = self.c.put(f"{DRIVE}/files/{video}/frames/{level}/{m}", params={"at": at}, content=data)
        self.assertEqual(r.status_code, status, r.text)

    def frames_done(self, video, status=202):
        self.assertEqual(self.c.post(f"{DRIVE}/files/{video}/frames/done").status_code, status)

    def preview(self, video, colours=("green",) * 8):
        self.c.put(f"{DRIVE}/files/{video}/sheets/0/0", content=sheet(colours))
        self.c.put(f"{DRIVE}/files/{video}/info", json={"sheets": {"base": 8, "levels": 1, "span": 16.0, "w": 64, "h": 36}})

    def nothing_waits(self):
        s = self.c.app.state.sharp
        self.assertEqual((s._bytes, len(s._queue), s._videos), (0, 0, {}))

    def test_larger_frames_of_a_video(self):
        self.turn_on()
        video = self.upload("clip.mp4", b"not really a video")
        self.assertEqual(self.begin(video), {"levels": 3, "side": 1280, "thumbnail": True})
        self.preview(video)   # which is left alone meanwhile
        big = (1280, 720)
        self.frame(video, 0, 0, 0.5, picture("black", big))
        self.frame(video, 0, 1, 2.0, picture("red", (300, 200)))    # small, and then larger
        self.frame(video, 0, 2, 4.0, picture("red", big))
        self.frame(video, 0, 2, 4.0, picture("red", big))           # sent again
        self.frame(video, 0, 3, 6.0, b"garbage")
        self.frame(video, 1, 0, 1.0, picture("blue", (300, 200)))   # too small to be sure of
        time.sleep(0.3)
        self.assertEqual(self.rows(video), (None, 0))               # nothing is kept until all came
        self.frames_done(video)
        self.wait(lambda: self.rows(video) == ((1, 4, 1), 2))
        self.wait(lambda: not self.c.app.state.sharp._videos)
        self.settled()
        self.assertEqual(sorted(self.looks), [("black", False), ("blue", False), ("red", False), ("red", False)])
        conn = self.c.app.state.store.conn
        self.assertEqual(sorted(r[0] for r in conn.execute("SELECT full FROM faces")), [0, 1])
        faces = self.c.get(f"{DRIVE}/files/{video}/faces").json()["faces"]
        self.assertEqual({(f["moment"], f["seen"]) for f in faces}, {(4.0, "video"), (1.0, "video")})
        self.assertEqual(self.begin(video), {"levels": 0, "side": 0, "thumbnail": False})   # it was done
        self.frame(video, 0, 0, 0.5, picture("red"), 409)
        self.nothing_waits()

    def test_the_thumbnail_with_larger_frames(self):
        """Whoever only the thumbnail shows is found too, and better in the larger frame it is of."""
        self.turn_on()
        big = (1280, 720)
        faces = lambda video: {(f["moment"] and round(f["moment"], 2), f["seen"]) for f in self.c.get(f"{DRIVE}/files/{video}/faces").json()["faces"]}

        def look(name, pictured=None, thumbnail="green"):
            video = self.upload(name, b"not really a video")
            self.begin(video)
            self.c.put(f"{DRIVE}/files/{video}/thumbnail", content=picture(thumbnail))
            self.frame(video, 0, 0, 0.5, picture("red", big))
            if pictured:
                r = self.c.put(f"{DRIVE}/files/{video}/frames/thumbnail", params={"at": 3.2}, content=picture(pictured, big))
                self.assertEqual(r.status_code, 204, r.text)
            self.frames_done(video)
            self.wait(lambda: self.rows(video)[0] == (1, 1, 1))
            return video
        full = lambda video: sorted(r[0] for r in self.c.app.state.store.conn.execute("SELECT full FROM faces WHERE node_id = ?", (video,)))
        alone = look("alone.mp4")
        self.assertEqual({f for f in faces(alone)}, {(0.5, "video"), (None, "thumbnail")})
        self.assertEqual(full(alone), [0, 1])                        # the thumbnail's is blurry
        both = look("both.mp4", "green")
        self.assertEqual({f for f in faces(both)}, {(0.5, "video"), (3.2, "video")})
        self.assertEqual(full(both), [1, 1])
        self.assertEqual({f for f in faces(look("blurry.mp4", "blue"))}, {(0.5, "video"), (3.2, "video")})   # the same face, unlike itself
        self.assertEqual({f for f in faces(look("missed.mp4", "black"))}, {(0.5, "video"), (None, "thumbnail")})
        self.assertEqual({f for f in faces(look("same.mp4", thumbnail="red"))}, {(0.5, "video")})   # once each
        from app.storage import TransportUnavailable
        with mock.patch.object(self.c.app.state.store, "thumbnail", side_effect=TransportUnavailable("no")):
            self.assertEqual({f for f in faces(look("away.mp4"))}, {(0.5, "video")})   # what the frames showed is kept
        self.settled()
        self.nothing_waits()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is not installed")
    def test_someone_only_in_the_frame_of_the_thumbnail(self):
        """Green for two seconds, at a tenth of the way in, between two frames of the preview."""
        self.stop()
        self.start(ffmpeg="on")
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        path = os.path.join(self.tmp.name, "clip.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:size=1280x720:rate=2:duration=39", "-f", "lavfi",
                        "-i", "color=lime:size=1280x720:rate=2:duration=2", "-f", "lavfi", "-i", "color=red:size=1280x720:rate=2:duration=359",
                        "-filter_complex", "concat=n=3:v=1", "-c:v", "libx264", "-preset", "ultrafast", "-g", "2", path], check=True)
        with open(path, "rb") as f:
            data = f.read()
        there = self.upload("there.mp4", data)
        self.turn_on()
        green = lambda video: [f for f in self.c.get(f"{DRIVE}/files/{video}/faces").json()["faces"] if f["moment"] and 39 <= f["moment"] < 41]
        with mock.patch.object(finding, "FACE_LEVELS", 1), mock.patch.object(sharp, "FACE_LEVELS", 1):
            self.c.post(f"{DRIVE}/files/{there}/sheets/make", json={"levels": 1})
            self.wait(lambda: (self.rows(there)[0] or (0,))[0] == 1, 40)
            self.assertEqual((len(green(there)), self.rows(there)), (1, ((1, 16, 1), 2)))
            self.looks.clear()
            self.again(there, full=True)
            self.wait(lambda: self.status()["full_job"] and self.status()["full_job"]["state"] == "done", 40)
        self.assertEqual(self.looks.count(("green", False)), 1)
        self.assertEqual(self.looks.count(("green", True)), 1)     # the thumbnail itself
        [face] = green(there)
        self.assertEqual(self.rows(there), ((1, 16, 1), 2))
        ann = self.c.post(f"{DRIVE}/faces/assign", json={"faces": [face["id"]], "name": "Ann"}).json()["person"]
        r = self.c.put(f"{DRIVE}/people/{ann}/cover", json={"face": face["id"], "frame": True})
        self.assertEqual(r.json(), {"sharp": False, "getting": True})
        self.wait(lambda: self.c.get(f"{DRIVE}/people").json()["people"][0]["sharp"], 30)   # found again at its own moment

    def test_larger_frames_of_a_preview_made_here(self):
        """All that are looked at are made, however few levels are asked for."""
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg is not installed")
        self.stop()
        self.start(ffmpeg="on")
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        path = os.path.join(self.tmp.name, "clip.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:size=640x360:rate=1:duration=600",
                        "-c:v", "libx264", "-preset", "ultrafast", "-g", "5", path], check=True)
        with open(path, "rb") as f:
            data = f.read()
        there = self.upload("there.mp4", data)   # before it was turned on
        self.turn_on()
        info = lambda video: self.c.get(f"{DRIVE}/files/{video}/info").json()["sheets"]
        make = lambda video: self.c.post(f"{DRIVE}/files/{video}/sheets/make", json={"levels": 1})
        make(there)
        self.wait(lambda: self.rows(there) == ((1, 64, 1), 1), 40)
        self.assertEqual((info(there)["levels"], info(there)["w"], info(there)["h"]), (3, 240, 135))
        self.settled()
        self.assertEqual((self.looks.count(("red", False)), set(self.looks)), (65, {("red", False), ("red", True)}))   # the thumbnail's frame, and itself
        self.assertEqual(self.c.get(f"{DRIVE}/files/{there}/faces").json()["faces"][0]["seen"], "video")
        with Image.open(io.BytesIO(self.c.get(f"{DRIVE}/files/{there}/sheets/0/0").content)) as im:
            self.assertEqual(im.size, (4 * 240, 4 * 135))
        self.nothing_waits()

        # It breaks off halfway: what there is of the preview is looked at.
        from app.videosheets import FFmpeg, FFmpegError
        frame, taken = FFmpeg.frame, []

        async def some(ffmpeg, url, at, w, h, exact):
            taken.append(w)
            if len(taken) > 25:
                raise FFmpegError("no frame there")
            return await frame(ffmpeg, url, at, w, h, exact)
        with mock.patch.object(FFmpeg, "frame", some):
            other = self.upload("other.mp4", data)
            make(other)
            self.wait(lambda: self.rows(other) == ((0, 16, 1), 1), 30)
        self.assertEqual(info(other)["levels"], 1)
        self.nothing_waits()
        # Going on from a preview there is, no larger ones are taken.
        taken.clear()
        with mock.patch.object(FFmpeg, "frame", lambda f, url, at, w, h, exact: taken.append(w) or frame(f, url, at, w, h, exact)):
            self.c.post(f"{DRIVE}/files/{other}/sheets/make", json={"levels": 2})
            self.wait(lambda: info(other)["levels"] == 2, 30)
        self.assertEqual(set(taken), {240})

    def test_when_larger_frames_are_wanted(self):
        video, none = self.upload("clip.mp4", b"not really a video"), {"levels": 0, "side": 0, "thumbnail": False}
        self.assertEqual(self.begin(video), none)
        self.turn_on()
        self.assertEqual(self.begin(self.upload("a.png", picture("red"))), none)
        self.assertEqual(self.c.post(f"{DRIVE}/files/nothing/frames").status_code, 404)
        self.c.patch(f"{DRIVE}/faces", json={"auto": False})
        self.assertEqual(self.begin(video), none)
        self.c.patch(f"{DRIVE}/faces", json={"auto": True})
        folder = self.c.post(f"{DRIVE}/folders", json={"name": "Trip"}).json()["id"]
        inside = self.upload("in.mp4", b"not really a video", folder)
        self.c.put(f"{DRIVE}/faces", json={"enabled": True, "full": False, "folders": [folder]})
        self.assertEqual(self.begin(video), none)
        self.assertEqual(self.begin(inside)["levels"], 3)
        for level, m in ((3, 0), (0, 16), (2, 32)):
            self.frame(inside, level, m, 1, picture("red"), 409)
        self.assertEqual(self.c.put(f"{DRIVE}/files/{inside}/frames/0/0", params={"at": "nan"}, content=b"x").status_code, 422)
        self.frame(inside, 0, 0, 1, b"x" * (4 * 1024 * 1024 + 1), 413)
        with mock.patch.object(Models, "installed", lambda models, model_id: False):
            self.assertEqual(self.begin(inside), none)

    def test_larger_frames_given_up(self):
        """Whatever goes wrong, the preview is looked at instead."""
        self.turn_on()

        def started(name):
            video = self.upload(name, b"not really a video")
            self.assertEqual(self.begin(video)["levels"], 3)
            self.preview(video)
            return video

        def looked_at_roughly(video):
            self.wait(lambda: self.rows(video) == ((0, 8, 1), 1))
            self.nothing_waits()
        big = picture("red", (1280, 720))
        with self.subTest("no more came"), mock.patch.object(sharp, "PATIENCE", 0.3):
            video = started("a.mp4")
            self.frame(video, 0, 0, 1, big)
            looked_at_roughly(video)
            self.frames_done(video, 409)
        with self.subTest("no room"):
            video = started("b.mp4")
            with mock.patch.object(sharp, "WAITING_MAX", 10):
                self.frame(video, 0, 0, 1, big, 503)
            self.frame(video, 0, 1, 1, big, 409)
            looked_at_roughly(video)
        with self.subTest("no frame could be read"):
            video = started("c.mp4")
            self.frame(video, 0, 0, 1, b"garbage")
            self.frames_done(video)
            looked_at_roughly(video)
        with self.subTest("the model stopped"):
            video = started("d.mp4")
            self.wrong = WorkerError("no memory")
            self.frame(video, 0, 0, 1, big)
            self.wait(lambda: not self.c.app.state.sharp._videos)
            self.wrong = None
            self.assertLess(self.c.post(f"{DRIVE}/faces/look").status_code, 300)
            looked_at_roughly(video)
        with self.subTest("the server stopped"):
            video = started("e.mp4")
            self.frame(video, 0, 0, 1, big)
            self.stop()
            self.start()
            self.c.post("/api/vault/unlock", json={"password": "master-pw"})
            self.settled()
            looked_at_roughly(video)
        with self.subTest("it was deleted, or all turned off"):
            self.slow = 0.2
            gone, off = started("f.mp4"), started("g.mp4")
            for video in (gone, off):
                self.frame(video, 0, 0, 1, big)
            self.c.request("DELETE", f"{DRIVE}/nodes/{gone}")
            self.frames_done(gone)
            self.c.put(f"{DRIVE}/faces", json={"enabled": False})
            self.wait(lambda: not self.c.app.state.sharp._videos and not self.c.app.state.sharp._bytes)
            self.assertEqual((self.rows(gone), self.rows(off)), ((None, 0), (None, 0)))
            self.nothing_waits()

    def test_a_video_nothing_can_be_read_of(self):
        self.turn_on()
        video = self.upload("clip.mp4", b"not really a video")
        with mock.patch.object(self, "see", lambda data, small: None):
            self.c.put(f"{DRIVE}/files/{video}/sheets/0/0", content=sheet(["red"] * 8))
            self.c.put(f"{DRIVE}/files/{video}/info", json={"sheets": {"base": 8, "levels": 1, "span": 16.0, "w": 64, "h": 36}})
            self.wait(lambda: self.rows(video) == ((0, 8, 0), 0))
        self.assertEqual((self.status()["missing"], self.status()["blank"]), (0, 1))   # and isn't tried again and again

    def test_people(self):
        red = [self.upload(f"red{i}.png", picture("red", (400 + i, 300))) for i in range(4)]
        green = [self.upload(f"green{i}.png", picture("green", (400 + i, 300))) for i in range(3)]
        self.turn_on(full=True)
        settled = lambda: not self.status()["grouping"]
        self.wait(lambda: self.status()["people"] == 2 and settled())
        people = lambda: self.c.get(f"{DRIVE}/people").json()["people"]
        shown = lambda **q: {e["id"] for e in self.c.get(f"{DRIVE}/gallery", params=q).json()["entries"]}
        did = lambda r, code=204: self.assertEqual(r.status_code, code, r.text)
        ann, ben = people()
        self.assertEqual([(p["name"], p["hidden"], p["files"]) for p in (ann, ben)], [(None, False, 4), (None, False, 3)])
        did(self.c.get(f"{DRIVE}/faces/{ann['cover']}/picture"), 200)
        did(self.c.get(f"{DRIVE}/faces/nope/picture"), 404)
        self.assertEqual((shown(person=ann["id"]), shown(person=ben["id"])), (set(red), set(green)))
        did(self.c.get(f"{DRIVE}/gallery", params={"person": "nope"}), 404)

        did(self.c.patch(f"{DRIVE}/people/{ann['id']}", json={"name": " Annabel  Lee "}))
        self.assertEqual(people()[0]["name"], "Annabel Lee")
        self.assertEqual((shown(q="ann"), shown(q="lee red1"), shown(q="ann green")), (set(red), {red[1]}, set()))
        self.assertEqual(shown(q="anabel", fuzzy=True), set(red))
        did(self.c.patch(f"{DRIVE}/people/{ben['id']}", json={"other_names": ["Benny"]}), 409)   # no name yet
        did(self.c.patch(f"{DRIVE}/people/{ann['id']}", json={"other_names": ["Bunny"]}))
        self.assertEqual((shown(q="bunny"), shown(q="bunny red1"), shown(q="lee")), (set(red), {red[1]}, set(red)))
        did(self.c.patch(f"{DRIVE}/people/{ann['id']}", json={"hidden": True}))
        self.assertEqual((people()[0]["hidden"], shown(q="ann")), (True, set()))
        did(self.c.patch(f"{DRIVE}/people/{ann['id']}", json={"hidden": False}))

        with mock.patch.object(finding, "GROUP_CORRECTED", 0.05):
            r = self.c.post(f"{DRIVE}/people/{ann['id']}/remove", json={"ids": [red[0], green[0]]})
            self.assertEqual(r.json(), {"removed": 1})
            self.wait(settled)
            self.assertEqual(shown(person=ann["id"]), set(red[1:]))   # and it isn't put back
            [face] = self.c.get(f"{DRIVE}/files/{red[0]}/faces").json()["faces"]
            self.assertEqual((face["person"], face["nobody"], face["known"]), (None, False, True))
            did(self.c.post(f"{DRIVE}/faces/assign", json={"faces": ["nope"], "name": "Cat"}), 404)
            cat = self.c.post(f"{DRIVE}/faces/assign", json={"faces": [face["id"]], "name": "Cat"}).json()["person"]
            self.wait(settled)
            self.assertEqual({p["name"]: p["files"] for p in people()}, {"Annabel Lee": 3, None: 3, "Cat": 1})
            did(self.c.post(f"{DRIVE}/people/{cat}/merge", json={"ids": [ben["id"]]}))
            self.wait(settled)
            self.assertEqual({p["name"]: p["files"] for p in people()}, {"Annabel Lee": 3, "Cat": 4})
            did(self.c.post(f"{DRIVE}/faces/reject", json={"faces": [face["id"]]}))
            did(self.c.delete(f"{DRIVE}/people/{cat}"))
            self.wait(lambda: settled() and {p["name"]: p["files"] for p in people()} == {None: 3, "Annabel Lee": 3})
        did(self.c.get(f"{DRIVE}/people/nope"), 405)
        self.assertCountEqual(self.c.get(f"{DRIVE}/people?order=alike").json()["people"], people())
        did(self.c.get(f"{DRIVE}/people?order=nope"), 422)
        r = self.c.get(f"{DRIVE}/people/likeness", params={"of": people()[0]["id"]}).json()["likeness"]
        self.assertEqual(set(r), {p["id"] for p in people()})
        self.assertAlmostEqual(r[people()[0]["id"]], 1, places=3)
        did(self.c.get(f"{DRIVE}/people/likeness", params={"of": "nope"}), 404)

    def test_some_folders(self):
        def folder(name, parent=None):
            r = self.c.post(f"{DRIVE}/folders", json={"name": name, "parent_id": parent})
            self.assertEqual(r.status_code, 201, r.text)
            return r.json()["id"]
        trip = folder("trip")
        day = folder("day", trip)
        red = lambda i: picture("red", (400 + i, 300))
        out, in_, deep = self.upload("out.png", red(0)), self.upload("in.png", red(1), trip), self.upload("deep.png", red(2), day)
        looked = lambda *ids: [self.rows(i)[0] is not None for i in ids]
        put = lambda **body: self.c.put(f"{DRIVE}/faces", json={"enabled": True, **body})
        read = lambda **q: self.c.get(f"{DRIVE}/faces/photos", params=q).json()["files"]
        self.assertEqual((read(), read(folder=trip), read(folder=day)), (3, 2, 1))
        self.assertEqual((put(folders=["nope"]).status_code, put(folders=[out]).status_code), (404, 409))
        self.assertEqual((put(folders=[]).status_code, put(folder=trip).status_code), (422, 422))
        self.assertEqual(read(folder=[day, trip]), 2)
        self.assertFalse(self.status()["enabled"])

        self.assertEqual(put(folders=[trip, trip]).json()["folders"], [trip])
        self.settled()
        s = self.status()
        self.assertEqual((s["total"], s["with_faces"], s["photos"]["files"], looked(out, in_, deep)), (2, 2, 2, [False, True, True]))
        # What is new or read for something else, too.
        new, new_in = self.upload("new.png", red(3)), self.upload("new_in.png", red(4), day)
        self.wait(lambda: self.rows(new_in)[0] == (1, 0, 1))   # in full, as it passed by
        self.assertEqual(self.c.get(f"{DRIVE}/files/{out}").status_code, 200)
        self.settled()
        self.assertEqual(looked(out, new), [False, False])
        # Moved into it.
        self.assertEqual(self.c.post(f"{DRIVE}/nodes/move", json={"ids": [new], "parent_id": day}).status_code, 204)
        self.wait(lambda: looked(new) == [True])
        # Who is in a folder, and their photos there; one hidden from Gallery shows them too.
        self.finder.group_now(next(iter(self.finder.rough.jobs.values())).drive)
        self.wait(lambda: self.status()["people"] == 1 and not self.status()["grouping"])
        people = lambda **q: [(p["files"] + p["maybe"], p["cover"] is not None) for p in self.c.get(f"{DRIVE}/people", params=q).json()["people"]]
        [who] = self.c.get(f"{DRIVE}/people").json()["people"]
        theirs = lambda **q: {e["id"] for e in self.c.get(f"{DRIVE}/gallery", params={"person": who["id"], **q}).json()["entries"]}
        empty = folder("empty")
        self.assertEqual((people(), people(folder=trip), people(folder=day), people(folder=empty)), ([(4, True)], [(4, True)], [(3, True)], []))
        self.assertEqual((theirs(within=trip), theirs(within=day), theirs(within=empty)), ({in_, deep, new_in, new}, {deep, new_in, new}, set()))
        # The folders they are in, by their photos right in each; not those hidden from Gallery.
        in_folders = lambda **q: {f["id"]: f["count"] for f in self.c.get(f"{DRIVE}/gallery/folders", params=q).json()["folders"]}
        theirs_in = in_folders(person=who["id"])
        self.assertEqual((set(theirs_in), sum(theirs_in.values())), ({trip, day}, 4))
        for f, count in theirs_in.items():
            self.assertEqual(len(theirs(folder=f)), count)
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [day]})
        self.assertEqual(set(in_folders(person=who["id"])), {trip})
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": []})
        self.assertEqual(self.c.get(f"{DRIVE}/gallery/folders", params={"person": "nope"}).status_code, 404)
        self.assertEqual(self.c.get(f"{DRIVE}/people", params={"folder": day, "order": "alike"}).json()["people"][0]["maybe"], 2)
        self.assertEqual(self.c.get(f"{DRIVE}/people").json()["people"][0]["cover"], who["cover"])   # not a folder's
        library = lambda **q: self.c.get(f"{DRIVE}/search/library", params=q).json()
        self.assertEqual(library(q="ann")["totals"]["people"], 0)   # no name yet
        self.c.patch(f"{DRIVE}/people/{who['id']}", json={"name": "Ann"})
        got = library(q="ANN")
        self.assertEqual([(p["id"], p["name"], p["cover"]) for p in got["people"]], [(who["id"], "Ann", who["cover"])])
        self.assertEqual((got["totals"]["people"], got["photos"]), (1, True))
        # And by what else they go by.
        r = self.c.patch(f"{DRIVE}/people/{who['id']}", json={"other_names": ["Bunny", "@lee_a"]})
        self.assertEqual(r.status_code, 204, r.text)
        for q in ("bunny", "lee_a", "ann bunny"):
            self.assertEqual([(p["name"], p["other_names"]) for p in library(q=q)["people"]], [("Ann", ["Bunny", "@lee_a"])])
        self.assertEqual(library(q="buny", fuzzy=True)["totals"]["people"], 1)
        self.assertEqual(self.c.patch(f"{DRIVE}/people/{who['id']}", json={"other_names": ["a" * 101]}).status_code, 422)
        self.c.patch(f"{DRIVE}/people/{who['id']}", json={"hidden": True})
        self.assertEqual(library(q="ann")["people"], [])
        self.c.patch(f"{DRIVE}/people/{who['id']}", json={"hidden": False})
        # Every face there, of someone or not, a page at a time.
        green = self.upload("green.png", picture("green", (400, 300)), trip)
        self.wait(lambda: self.rows(green)[1] == 1)
        found = lambda **q: self.c.get(f"{DRIVE}/faces/found", params=q).json()
        got = found(folder=trip)
        self.assertEqual({f["file"] for f in found(unnamed=True)["faces"]}, {green})   # the others are Ann's
        self.c.patch(f"{DRIVE}/people/{who['id']}", json={"name": None})
        self.assertEqual((found(unnamed=True)["total"], found(loose=True)["total"]), (5, 1))   # grouped, but no name
        self.c.patch(f"{DRIVE}/people/{who['id']}", json={"name": "Ann"})
        self.assertEqual((got["total"], {f["file"] for f in got["faces"]}), (5, {in_, deep, new_in, new, green}))
        self.assertEqual(({f["id"] for f in got["files"]}, got["files"][0]["path"][0]["name"]), ({in_, deep, new_in, new, green}, "trip"))
        self.assertEqual({(f["name"], f["person"]) for f in got["faces"] if f["file"] != green}, {("Ann", who["id"])})
        pages = [found(folder=trip, offset=i, limit=2) for i in (0, 2, 4)]
        self.assertEqual([f for p in pages for f in p["faces"]], got["faces"])
        self.assertEqual((found(folder=day)["total"], found(folder=empty), found()["total"]), (3, {"total": 0, "faces": [], "files": []}, 5))
        [face] = found(folder=trip, loose=True)["faces"]
        self.assertEqual((face["file"], face["person"], face["nobody"]), (green, None, False))
        self.c.post(f"{DRIVE}/faces/assign", json={"faces": [face["id"]]})   # no one
        self.assertEqual((found(loose=True)["total"], found(unnamed=True)["total"], found(folder=trip)["total"]), (0, 0, 5))
        self.assertEqual(self.c.get(f"{DRIVE}/faces/found?folder=nope").status_code, 404)
        self.c.post(f"{DRIVE}/nodes/delete", json={"ids": [green]})
        self.assertEqual(found(folder=trip)["total"], 4)
        self.assertEqual(people(folder=empty), [])
        self.assertEqual([self.c.get(f"{DRIVE}/{u}").status_code for u in ("people?folder=nope", "gallery?within=nope")], [404, 404])
        self.assertEqual(self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [day]}).status_code, 200)
        self.assertEqual((people(), people(folder=day), theirs(within=day)), ([(1, True)], [(3, True)], {new_in}))   # named now: only where they are for sure
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": []})
        # Another folder keeps what was found; the whole drive looks at the rest; the folder gone, nothing is.
        put(folders=[day], full=True)
        self.settled()
        self.assertEqual((looked(out, in_), self.rows(in_)[0][0], self.rows(deep)[0][0]), ([False, True], 0, 1))
        put(folders=[day])
        self.assertEqual(self.c.post(f"{DRIVE}/nodes/delete", json={"ids": [day]}).status_code, 204)
        self.assertEqual((self.status()["total"], self.status()["folders"]), (0, [day]))
        self.assertEqual(put(folders=[day], full=True).status_code, 200)
        self.settled()
        self.assertEqual(looked(out), [False])
        # Another beside it, and what is moved there; not the rest of the drive.
        second, away = folder("second"), self.upload("away.png", red(6))
        other = self.upload("other.png", red(5), second)
        self.assertEqual(put(folders=[day, second]).json()["folders"], [day, second])
        self.settled()
        self.assertEqual(looked(other, away, out), [True, False, False])
        self.c.post(f"{DRIVE}/nodes/move", json={"ids": [away], "parent_id": second})
        self.wait(lambda: looked(away) == [True])
        self.settled()
        self.assertEqual(looked(out), [False])
        put()
        self.settled()
        self.assertEqual((looked(out), self.status()["folders"]), ([True], None))

    def again(self, *ids, full=False):
        r = self.c.post(f"{DRIVE}/faces/again", json={"files": ids, "full": full})
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def test_looking_again(self):
        red, green, text = self.upload("red.png", picture("red")), self.upload("green.png", picture("green")), self.upload("a.txt")
        video = self.upload("clip.mp4", b"not really a video")
        self.preview(video)
        self.assertEqual(self.c.post(f"{DRIVE}/faces/again", json={"files": [red]}).status_code, 409)   # off in the drive
        self.turn_on()
        self.wait(lambda: self.rows(video) == ((0, 8, 1), 1))
        self.looks.clear()
        self.assertEqual(self.again(red, red, text), {"queued": 1, "small": 0, "paused": False})
        self.wait(lambda: self.looks == [("red", True)])
        self.wait(lambda: self.status()["job"]["state"] == "done")
        self.assertEqual(self.rows(red), ((0, 0, 1), 1))
        self.looks.clear()
        # In full; a video only by its preview, as there is no ffmpeg here to get frames with.
        self.assertEqual(self.again(red, video, full=True), {"queued": 2, "small": 1, "paused": False})
        self.wait(lambda: self.rows(red) == ((1, 0, 1), 1) and len(self.looks) == 9)
        self.wait(lambda: self.status()["full_job"]["state"] == self.status()["job"]["state"] == "done")
        self.assertEqual(self.looks.count(("red", False)), 1)
        # Only what was asked for: the other photo isn't read because of it.
        self.assertEqual(self.rows(green), ((0, 0, 1), 1))
        # Again though it was read in full, and then as a thumbnail, which counts less.
        self.looks.clear()
        self.again(red, full=True)
        self.wait(lambda: self.looks == [("red", False)])
        self.wait(lambda: self.status()["full_job"]["state"] == "done")
        self.again(red)
        self.wait(lambda: self.rows(red) == ((0, 0, 1), 1))
        self.assertEqual(self.c.post(f"{DRIVE}/faces/again", json={"files": ["nope"]}).status_code, 404)

        # What was said to be no face doesn't come back with it, until that is taken back.
        [face] = self.c.get(f"{DRIVE}/files/{red}/faces").json()["faces"]
        found = lambda **q: [f["id"] for f in self.c.get(f"{DRIVE}/faces/found", params=q).json()["faces"]]
        self.assertEqual(self.c.post(f"{DRIVE}/faces/remove", json={"faces": [face["id"]]}).status_code, 204)
        self.assertEqual((face["id"] in found(), found(removed=True)), (False, [face["id"]]))
        self.looks.clear()
        self.again(red, full=True)
        self.wait(lambda: self.looks == [("red", False)] and self.status()["full_job"]["state"] == "done")
        self.assertEqual(self.c.get(f"{DRIVE}/files/{red}/faces").json()["faces"], [])
        self.assertEqual(self.c.post(f"{DRIVE}/faces/restore", json={"faces": [face["id"]]}).status_code, 204)
        self.assertEqual([f["id"] for f in self.c.get(f"{DRIVE}/files/{red}/faces").json()["faces"]], [face["id"]])
        for order in ("alike", "files_alike"):
            self.assertEqual(set(found(order=order)), set(found()))
        self.assertEqual(self.c.get(f"{DRIVE}/faces/found?order=nope").status_code, 422)

    def test_looking_again_leaves_the_rest_waiting(self):
        """Where new files wait to be asked for, asking for one asks for no other."""
        self.turn_on(full=True)
        self.c.patch(f"{DRIVE}/faces", json={"auto": False})
        one, other = self.upload("a.png", picture("red")), self.upload("b.png", picture("green"))
        self.again(one)
        self.wait(lambda: self.rows(one) == ((0, 0, 1), 1))
        time.sleep(0.4)
        self.assertEqual((self.rows(one), self.rows(other)), (((0, 0, 1), 1), (None, 0)))
        self.c.post(f"{DRIVE}/faces/look")
        self.wait(lambda: self.rows(one) == self.rows(other) == ((1, 0, 1), 1))

    def test_looking_again_at_frames_of_a_video(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg is not installed")
        self.stop()
        self.start(ffmpeg="on")
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        path = os.path.join(self.tmp.name, "clip.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:size=1920x1080:rate=1:duration=20",
                        "-c:v", "libx264", "-preset", "ultrafast", "-g", "2", path], check=True)
        with open(path, "rb") as f:
            video = self.upload("clip.mp4", f.read())
        broken = self.upload("broken.mp4", b"not really a video")
        self.preview(video, ["green"] * 8)
        self.preview(broken, ["blue"] * 8)
        self.turn_on()
        self.wait(lambda: self.rows(video) == self.rows(broken) == ((0, 8, 1), 1))
        info = lambda: self.c.get(f"{DRIVE}/files/{video}/info").json()["sheets"]
        before = info()
        self.looks.clear()
        self.assertEqual(self.again(video, broken, full=True), {"queued": 2, "small": 0, "paused": False})
        self.wait(lambda: self.rows(video) == ((1, 8, 1), 1), 40)
        self.assertEqual(self.looks, [("red", False)] * 9)                 # and the one a thumbnail is of
        [face] = self.c.get(f"{DRIVE}/files/{video}/faces").json()["faces"]
        self.assertEqual((face["seen"], face["maybe"]), ("video", False))
        self.assertEqual(info(), before)                                   # the preview is left alone
        self.wait(lambda: self.status()["full_job"]["state"] == "done", 20)
        self.assertEqual(self.status()["full_job"]["failed"], 1)
        self.assertEqual(self.rows(broken), ((0, 8, 1), 1))                # what was found before stays

    def test_checking_some_photos(self):
        """Thumbnails only, but for the few someone asked about."""
        red = [self.upload(f"red{i}.png", picture("red", (400 + i, 300), noise=True)) for i in range(3)]
        video, text = self.upload("clip.mp4", b"not really a video"), self.upload("a.txt")
        check = lambda *ids: self.c.post(f"{DRIVE}/faces/check", json={"files": ids})
        self.assertEqual(check(red[0]).status_code, 409)   # off in the drive
        self.turn_on()
        self.wait(lambda: self.status()["people"] == 1 and not self.status()["grouping"])
        [who] = self.c.get(f"{DRIVE}/people").json()["people"]
        self.assertEqual((who["files"], who["maybe"], who["sure"]), (0, 3, False))
        self.c.patch(f"{DRIVE}/people/{who['id']}", json={"name": "Ann"})
        shown = lambda **q: {e["id"] for e in self.c.get(f"{DRIVE}/gallery", params=q).json()["entries"]}
        found = lambda **q: self.c.get(f"{DRIVE}/faces/found", params={"person": who["id"], **q}).json()
        self.assertEqual((shown(person=who["id"]), found(maybe=True)["total"]), (set(), 3))
        self.assertEqual(self.c.get(f"{DRIVE}/faces/found?person=nope").status_code, 404)
        [named] = self.c.get(f"{DRIVE}/search/library?q=ann").json()["people"]   # found, if only maybe anywhere
        self.assertEqual((named["maybe"], named["cover"] is not None), (3, True))
        one = found(maybe=True)["faces"][0]["id"]
        named = self.c.post(f"{DRIVE}/faces/assign", json={"faces": [one], "name": " ann "})   # who is Ann already
        self.assertEqual((named.json()["person"], found(maybe=True)["total"]), (who["id"], 2))
        self.c.post(f"{DRIVE}/faces/maybe", json={"faces": [one], "person": who["id"]})
        for what in ("assign", "reject"):   # said, and taken back
            self.assertLess(self.c.post(f"{DRIVE}/faces/{what}", json={"faces": [one]} | ({"person": who["id"]} if what == "assign" else {})).status_code, 300)
            self.assertEqual(found(maybe=True)["total"], 2)
            self.assertEqual(self.c.post(f"{DRIVE}/faces/maybe", json={"faces": [one], "person": who["id"]}).status_code, 204)
            self.assertEqual(found(maybe=True)["total"], 3)
        self.looks.clear()
        r = check(red[0], red[0], red[1], video, text)
        self.assertEqual((r.status_code, r.json()), (202, {"queued": 2}))
        self.wait(lambda: [self.rows(i)[0][0] for i in red] == [1, 1, 0])
        self.assertEqual(self.looks, [("red", False)] * 2)
        self.wait(lambda: self.status()["full_job"]["state"] == "done")
        self.finder.group_now(self.finder.full.jobs[next(iter(self.finder.full.jobs))].drive)
        self.wait(lambda: not self.status()["grouping"] and shown(person=who["id"]) == set(red[:2]))
        self.assertEqual([(f["file"], f["maybe"], f["seen"]) for f in found(maybe=True)["faces"]], [(red[2], True, "thumbnail")])
        sure = next(f for f in found()["faces"] if not f["maybe"])
        r = self.c.put(f"{DRIVE}/people/{who['id']}/cover", json={"face": sure["id"]})
        self.assertEqual((r.status_code, r.json()), (200, {"sharp": False, "getting": True}))
        self.wait(lambda: not self.c.get(f"{DRIVE}/people").json()["people"][0]["getting"])
        [now] = self.c.get(f"{DRIVE}/people").json()["people"]
        self.assertEqual((now["cover"], now["chosen"], now["sharp"]), (sure["id"], True, True))
        self.assertEqual(self.c.get(f"{DRIVE}/faces/{sure['id']}/picture?sharp=true").headers["content-type"], "image/webp")
        self.assertEqual(self.c.put(f"{DRIVE}/people/{who['id']}/cover", json={"face": "nope"}).status_code, 404)
        self.c.patch(f"{DRIVE}/people/{who['id']}", json={"cover": None})
        self.assertFalse(self.c.get(f"{DRIVE}/people").json()["people"][0]["chosen"])
        self.assertEqual((check(red[0]).json(), check("nope").status_code, self.status()["full"]), ({"queued": 0}, 404, False))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is not installed")
    def test_a_picture_from_a_videos_frame(self):
        self.stop()
        self.start(ffmpeg="on")
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        path = os.path.join(self.tmp.name, "clip.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:size=640x360:rate=5:duration=20", "-f", "lavfi",
                        "-i", "color=blue:size=640x360:rate=5:duration=20", "-filter_complex", "concat=n=2:v=1", "-g", "10", path], check=True)
        self.turn_on()
        with open(path, "rb") as f:
            video = self.upload("clip.mp4", f.read())
        self.c.post(f"{DRIVE}/files/{video}/sheets/make", json={"levels": 1})
        self.wait(lambda: self.rows(video)[1] == 2, 30)
        faces = {round(f["moment"] or 0): f["id"] for f in self.c.get(f"{DRIVE}/files/{video}/faces").json()["faces"]}
        late = faces[max(faces)]
        self.assertGreaterEqual(max(faces), 20)
        ann = self.c.post(f"{DRIVE}/faces/assign", json={"faces": [late], "name": "Ann"}).json()["person"]
        choose = lambda **more: self.c.put(f"{DRIVE}/people/{ann}/cover", json={"face": late, **more})
        shown = lambda: Image.open(io.BytesIO(self.c.get(f"{DRIVE}/faces/{late}/picture?sharp=true").content)).convert("RGB")
        tasks = lambda: [t for t in self.c.get("/api/tasks").json()["tasks"] if t["kind"] == "cover"]
        act = lambda action: self.c.post("/api/tasks/action", json={"id": f"cover:{ann}", "action": action}).status_code
        none, getting = {"sharp": False, "getting": False}, {"sharp": False, "getting": True}
        self.assertEqual((choose().json(), shown().width, tasks()), (none, CUT, []))      # not asked for
        with mock.patch.object(self, "see", lambda data, small: []):                    # the face isn't in that frame
            self.assertEqual(choose(frame=True).json(), getting)
            self.wait(lambda: tasks() and tasks()[0]["state"] == "error", 30)
        [failed] = tasks()
        self.assertEqual((failed["name"], failed["drive"], failed["actions"]), ("Getting a sharper picture of Ann", "main", ["retry", "dismiss"]))
        self.assertIn("isn't clear", failed["error"])
        self.assertEqual((shown().width, self.c.get(f"{DRIVE}/people").json()["people"][0]["getting"]), (CUT, False))
        self.assertGreaterEqual(act("pause"), 400)
        self.assertEqual(act("retry"), 204)
        self.wait(lambda: not tasks(), 30)
        self.assertEqual(choose(frame=True).json(), {"sharp": True, "getting": False})
        self.assertGreater(shown().width, CUT)
        self.assertGreater(shown().getpixel((50, 50))[2], 200)                          # from its own moment
        self.assertEqual((choose().json(), shown().width), (none, CUT))                 # back to the small one
        with mock.patch.object(self.c.app.state, "server_sheets", None):
            self.assertEqual(choose(frame=True).status_code, 409)

    def test_getting_a_sharper_picture_of_someone(self):
        """In the background, one for each person: whichever face was chosen last."""
        one, two = self.upload("1.png", picture("red", noise=True)), self.upload("2.png", picture("green", noise=True))
        self.turn_on()
        red, green = (self.c.get(f"{DRIVE}/files/{i}/faces").json()["faces"][0]["id"] for i in (one, two))
        ann = self.c.post(f"{DRIVE}/faces/assign", json={"faces": [red, green], "name": "Ann"}).json()["person"]
        choose = lambda f: self.c.put(f"{DRIVE}/people/{ann}/cover", json={"face": f})
        who = lambda: next((p["cover"], p["sharp"], p["getting"]) for p in self.c.get(f"{DRIVE}/people").json()["people"] if p["id"] == ann)
        tasks = lambda: [(t["id"], t["state"], t["actions"]) for t in self.c.get("/api/tasks").json()["tasks"] if t["kind"] == "cover"]
        act = lambda action: self.c.post("/api/tasks/action", json={"id": f"cover:{ann}", "action": action}).status_code
        store = self.c.app.state.store
        download, slow, bad = store.download, set(), set()

        async def reading(drive, node_id, *more):
            import asyncio
            if node_id in slow:
                await asyncio.sleep(60)
            if node_id in bad:
                raise StorageError("no")
            async for piece in download(drive, node_id, *more):
                yield piece
        with mock.patch.object(store, "download", reading):
            slow.add(one)
            self.assertEqual(choose(red).json(), {"sharp": False, "getting": True})
            self.assertEqual(who(), (red, False, True))                           # chosen already
            self.wait(lambda: tasks() == [(f"cover:{ann}", "running", ["cancel"])])
            choose(green)                                                         # the other isn't waited for
            self.wait(lambda: who() == (green, True, False))
            self.assertEqual(tasks(), [])
            choose(red)
            self.assertEqual((act("cancel"), tasks(), who(), act("cancel")), (204, [], (red, False, False), 404))
            slow.clear()
            bad.add(one)
            choose(red)
            self.wait(lambda: tasks() == [(f"cover:{ann}", "error", ["retry", "dismiss"])])
            self.assertEqual(who(), (red, False, False))
            self.assertEqual((act("dismiss"), tasks()), (204, []))
            choose(red)
            self.wait(lambda: tasks() and tasks()[0][1] == "error")
            self.c.patch(f"{DRIVE}/people/{ann}", json={"cover": None})             # not shown by it any more
            self.assertEqual(tasks(), [])
            bad.clear()
            slow.add(one)
            choose(red)
            self.assertEqual(self.c.delete(f"{DRIVE}/people/{ann}").status_code, 204)
            self.assertEqual(tasks(), [])

    def test_the_full_look(self):
        """Photos with a face go first, each is fetched once, and that teaches the rest too."""
        ids = {c: self.upload(f"{i}.png", picture(c, noise=True)) for i, c in enumerate(("red", "green"))}
        ids["black"] = self.upload("last.png", picture("black", noise=True))   # the newest
        self.hashes_gone()
        self.turn_on()
        self.looks.clear(), self.fetched.clear()
        with mock.patch.object(self.finder.full, "parallel", 1):
            self.turn_on(full=True)
        self.assertEqual(self.looks[-1], ("black", False))
        self.assertEqual(len(self.looks), 3)
        self.assertEqual(len(self.fetched), len(set(self.fetched)))
        self.assertEqual({self.rows(i)[0] for i in ids.values()}, {(1, 0, 1)})
        self.assertEqual(self.c.get(f"{DRIVE}/hashes").json()["unhashed"]["files"], 0)
        # Without it from now on: nothing found is lost.
        self.turn_on(full=False)
        self.assertEqual((self.status()["with_faces"], self.rows(ids["red"])), (2, ((1, 0, 1), 1)))

    def test_new_photos_are_looked_at_as_they_come(self):
        self.turn_on()
        self.fetched.clear()
        small, large = self.upload("a.png", picture("red")), self.upload("b.bmp", picture("green", (1000, 700), "BMP"))
        self.settled()
        self.assertEqual(self.rows(small), ((1, 0, 1), 1))       # in full, though only thumbnails were asked for
        self.assertEqual(self.rows(large), ((1, 0, 1), 1))       # and this one came in pieces
        self.assertEqual(sorted(self.looks), [("green", False), ("red", False)])
        self.assertEqual(self.fetched, [])                       # neither was read back

    def test_new_photos_wait_when_not_automatic(self):
        self.assertEqual(self.c.patch(f"{DRIVE}/faces", json={"auto": False}).status_code, 409)   # off in the drive
        self.assertEqual(self.c.post(f"{DRIVE}/faces/look").status_code, 409)
        self.turn_on()
        self.assertEqual(self.c.patch(f"{DRIVE}/faces", json={"auto": False}).json()["auto"], False)
        node = self.upload("a.png", picture("red", noise=True))
        self.assertEqual(self.c.get(f"{DRIVE}/files/{node}").status_code, 200)   # nor when it is opened
        time.sleep(0.4)
        self.stop()
        self.start()
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        time.sleep(0.4)
        self.assertEqual((self.looks, self.rows(node), self.status()["missing"]), ([], (None, 0), 1))
        self.assertEqual(self.c.post(f"{DRIVE}/faces/look").json()["job"]["state"], "running")
        self.settled()
        self.assertEqual((self.looks, self.rows(node)), ([("red", True)], ((0, 0, 1), 1)))
        self.turn_on(full=True)   # asked for, so it is done; how new ones are treated stays
        self.assertEqual((self.rows(node), self.status()["auto"]), (((1, 0, 1), 1), False))
        late = self.upload("b.png", picture("green"))
        time.sleep(0.4)
        self.assertEqual(self.rows(late), (None, 0))
        self.assertEqual(self.c.patch(f"{DRIVE}/faces", json={"auto": True}).json()["auto"], True)
        self.wait(lambda: self.rows(late) == ((1, 0, 1), 1))

    def test_a_photo_read_for_something_else(self):
        """Hashed, or fetched for its thumbnail: never read again for its faces."""
        ids = [self.upload(f"{i}.png", picture("red", noise=True)) for i in range(3)]
        self.turn_on()
        self.hashes_gone()
        self.looks.clear(), self.fetched.clear()
        self.c.post(f"{DRIVE}/hashes", json={"all": True})
        self.wait(lambda: self.c.get(f"{DRIVE}/hashes").json()["unhashed"]["files"] == 0)
        self.settled()
        self.assertEqual(self.looks, [("red", False)] * 3)
        self.assertEqual([self.rows(i) for i in ids], [((1, 0, 1), 1)] * 3)
        once = len(self.fetched)
        self.turn_on(full=True)
        self.assertEqual((len(self.fetched), len(set(self.fetched))), (once, once))

    def test_a_photo_with_no_thumbnail(self):
        node = self.upload("a.png", picture("red", noise=True))
        self.c.delete(f"{DRIVE}/files/{node}/thumbnail")
        self.fetched.clear(), self.looks.clear()
        self.turn_on(full=True)
        self.assertEqual((self.looks, self.rows(node)), ([("red", False)], ((1, 0, 1), 1)))
        self.assertEqual(len(self.fetched), len(set(self.fetched)))

    def test_opening_a_photo(self):
        node = self.upload("a.png", picture("red", noise=True))
        self.turn_on()
        self.assertEqual(self.c.get(f"{DRIVE}/files/{node}").status_code, 200)
        self.wait(lambda: self.rows(node)[0] == (1, 0, 1))
        self.settled()
        self.assertEqual(self.rows(node), ((1, 0, 1), 1))

    def test_a_video(self):
        video = self.upload("clip.mp4", b"not really a video")
        self.turn_on()
        self.assertEqual((self.status()["blank"], self.rows(video)), (1, (None, 0)))
        self.c.put(f"{DRIVE}/files/{video}/thumbnail", content=picture("green"))
        self.wait(lambda: self.rows(video) == ((0, 0, 1), 1))
        self.c.put(f"{DRIVE}/files/{video}/sheets/0/0", content=sheet(["black", "blue", "blue"] + ["black"] * 3 + ["green", "red"]))
        self.c.put(f"{DRIVE}/files/{video}/info",
                   json={"sheets": {"base": 8, "levels": 1, "span": 16.0, "w": 64, "h": 36}})
        self.wait(lambda: self.rows(video)[0] == (0, 8, 1))
        # Everyone in it once, where they are largest: green in the thumbnail.
        people = self.finder.people
        self.assertEqual(self.rows(video)[1], 3)
        drive = next(iter(self.finder.rough.jobs.values())).drive
        moments = sorted((f.moment for f in people.of_file(drive, video)), key=lambda m: -1 if m is None else m)
        self.assertEqual((moments[0], len(set(moments))), (None, 3))
        self.assertTrue(all(0 < m < 16 for m in moments[1:]))
        self.assertEqual((self.status()["blank"], self.status()["photos"]["files"]), (0, 0))

    def test_a_model_that_stops_pauses_the_job(self):
        node = self.upload("a.png", picture("red"))
        self.wrong = WorkerError("the model stopped, probably for want of memory")
        self.c.put(f"{DRIVE}/faces", json={"enabled": True, "full": True})
        self.wait(lambda: (self.status()["job"] or {}).get("state") == "paused")
        self.assertIn("want of memory", self.status()["job"]["error"])
        self.wrong = None
        [task] = [t for t in self.c.get("/api/tasks").json()["tasks"] if t["kind"] == "faces"]
        self.assertEqual((task["id"], task["name"]), (self.status()["task"], "Looking for faces"))
        self.c.post("/api/tasks/action", json={"id": task["id"], "action": "resume"})
        self.settled()                                           # and then in full
        self.assertEqual(self.rows(node), ((1, 0, 1), 1))

    def test_a_photo_that_cannot_be_read(self):
        broken = self.upload("a.jpg", b"not a picture" * 10)
        self.turn_on(full=True)
        self.assertEqual((self.rows(broken), self.status()["photos"]["files"]), (((1, 0, 0), 0), 0))
        self.fetched.clear()
        self.upload("b.png", picture("red"))
        self.settled()
        self.assertEqual(self.fetched, [])                       # not tried again

    def test_a_full_look_that_fails_keeps_the_faces(self):
        node = self.upload("a.png", picture("red"))
        self.turn_on()
        see, self.see = self.see, lambda data, small: None
        self.turn_on(full=True)
        self.see = see
        self.assertEqual(self.rows(node), ((1, 0, 0), 1))

    def test_pausing_and_a_restart(self):
        for i in range(4):
            self.upload(f"{i}.png", picture("red", noise=True))
        self.turn_on()
        self.slow = 0.15
        self.c.put(f"{DRIVE}/faces", json={"enabled": True, "full": True})
        task = self.wait(lambda: next((t for t in self.c.get("/api/tasks").json()["tasks"] if t["kind"] == "fullfaces"), None))
        self.assertEqual(self.c.post("/api/tasks/action", json={"id": task["id"], "action": "pause"}).status_code, 204)
        self.wait(lambda: self.status()["full_job"]["state"] == "paused")
        left = self.status()["photos"]["files"]
        self.assertGreater(left, 0)
        self.slow = 0
        self.stop()
        self.start()
        self.looks.clear()
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        self.settled()
        self.assertEqual(self.looks, [("red", False)] * left)

    def test_turned_off_while_looking(self):
        for i in range(3):
            self.upload(f"{i}.png", picture("red"))
        self.slow = 0.2
        self.c.put(f"{DRIVE}/faces", json={"enabled": True})
        self.upload("new.png", picture("green"))
        self.c.put(f"{DRIVE}/faces", json={"enabled": False})
        time.sleep(0.6)
        conn = self.c.app.state.store.conn
        self.assertEqual([conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("faces", "face_scans", "sheets")], [0, 0, 0])
        self.assertEqual((self.finder._passed, self.finder._bytes), (set(), 0))
        self.assertEqual([n for n in os.listdir(os.path.join(self.tmp.name, "thumbs")) if ".s99." in n], [])

    def test_little_room(self):
        """Uploads don't wait for room, and the job looks at what was left out;
        a read of a stored file waits, so it isn't fetched twice."""
        self.turn_on()
        with mock.patch.object(finding, "WAITING_MAX", 1):
            self.slow = 0.05
            ids = [self.upload(f"{i}.png", picture("red", noise=True)) for i in range(4)]
            self.settled()
            self.assertEqual({self.rows(i)[1] for i in ids}, {1})
            with self.c.app.state.store.conn as conn:
                conn.execute("UPDATE face_scans SET full = 0")
            self.hashes_gone()
            self.looks.clear(), self.fetched.clear()
            self.c.post(f"{DRIVE}/hashes", json={"all": True})
            self.wait(lambda: self.c.get(f"{DRIVE}/hashes").json()["unhashed"]["files"] == 0)
            self.wait(lambda: not self.finder._passed)
        self.assertEqual({self.rows(i)[0][0] for i in ids}, {1})

    def test_turned_off_on_the_server(self):
        self.stop()
        self.start(vision="off")
        self.c.post("/api/vault/unlock", json={"password": "master-pw"})
        self.assertEqual(self.c.put(f"{DRIVE}/faces", json={"enabled": True}).status_code, 409)
        self.upload("a.png", picture("red"))
        self.assertEqual((self.status()["enabled"], self.looks), (False, []))


if __name__ == "__main__":
    unittest.main()
