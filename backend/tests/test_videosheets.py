"""Video preview sheets made on the server with ffmpeg. The end-to-end tests
make real videos with ffmpeg, and are skipped where it isn't installed."""
import asyncio
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from io import BytesIO
from unittest import mock

from PIL import Image

from app import crypto, videosheets
from app.videosheets import BLOCK, Source, _Served, new_plan, sheet_levels

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class LayoutTest(unittest.TestCase):
    def test_as_the_browser_plans_it(self):
        self.assertEqual(new_plan(20, 1920, 1080), {"base": 8, "levels": 0, "span": 20, "w": 240, "h": 135})
        self.assertEqual(new_plan(3600, 1080, 1920)["base"], 16)
        self.assertEqual(new_plan(3600, 1080, 1920)["w"], 135)
        self.assertEqual(sheet_levels(8, 20), 1)
        self.assertEqual(sheet_levels(16, 100), 1)      # 16 frames are close enough
        self.assertEqual(sheet_levels(16, 300), 2)
        self.assertEqual(sheet_levels(16, 600), 3)
        self.assertEqual(sheet_levels(16, 7200), 5)     # and no more than five levels


class ServedTest(unittest.IsolatedAsyncioTestCase):
    async def test_ranges_and_reads_kept(self):
        data = os.urandom(5 * BLOCK + 1234)
        opened = []

        async def opener(a, b):
            opened.append((a, b))
            for i in range(a, b, 10_000):
                yield data[i:min(i + 10_000, b)]

        served = _Served(len(data), opener)

        async def read(a, b):
            return b"".join([p async for p in served.read(a, b)])

        self.assertEqual(await read(100, 200), data[100:200])
        self.assertEqual(opened, [(0, BLOCK)])
        self.assertEqual(await read(BLOCK - 10, 3 * BLOCK + 5), data[BLOCK - 10:3 * BLOCK + 5])
        self.assertEqual(opened[1:], [(BLOCK, 4 * BLOCK)])   # the first block was kept
        opened.clear()
        self.assertEqual(await read(0, 4 * BLOCK), data[:4 * BLOCK])
        self.assertEqual(opened, [])
        self.assertEqual(await read(4 * BLOCK, len(data)), data[4 * BLOCK:])   # the short last block
        self.assertEqual(opened, [(4 * BLOCK, len(data))])

    async def test_cache_is_bounded(self):
        data = os.urandom(8 * BLOCK)

        async def opener(a, b):
            yield data[a:b]

        served = _Served(len(data), opener)
        with mock.patch.object(videosheets, "BLOCK_CACHE", 3 * BLOCK):
            self.assertEqual(b"".join([p async for p in served.read(0, len(data))]), data)
        self.assertEqual(sorted(served.blocks), [5, 6, 7])

    async def test_source_serves_ranges_and_nothing_else(self):
        data = os.urandom(300_000)

        async def opener(a, b):
            yield data[a:b]

        source = Source()
        await source.start()
        try:
            async def get(path, headers=""):
                reader, writer = await asyncio.open_connection("127.0.0.1", source.port)
                writer.write(f"GET {path} HTTP/1.1\r\nHost: x\r\n{headers}\r\n".encode())
                await writer.drain()
                raw = await reader.read()
                writer.close()
                head, _, body = raw.partition(b"\r\n\r\n")
                return head.decode(), body

            with source.serve(len(data), opener) as url:
                path = url.split(str(source.port), 1)[1]
                head, body = await get(path)
                self.assertTrue(head.startswith("HTTP/1.1 200"))
                self.assertEqual(body, data)
                head, body = await get(path, "Range: bytes=1000-\r\n")
                self.assertIn("206", head.splitlines()[0])
                self.assertIn(f"Content-Range: bytes 1000-{len(data) - 1}/{len(data)}", head)
                self.assertEqual(body, data[1000:])
                head, body = await get(path, "Range: bytes=10-19\r\n")
                self.assertEqual(body, data[10:20])
                head, _ = await get(path, f"Range: bytes={len(data)}-\r\n")
                self.assertIn("416", head.splitlines()[0])
                head, _ = await get("/somewhere-else")
                self.assertIn("404", head.splitlines()[0])
            head, _ = await get(path)   # not served once the job is over
            self.assertIn("404", head.splitlines()[0])
        finally:
            await source.stop()


def make_video(path: str, *args: str, seconds: int = 40) -> bytes:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=size=320x180:rate=10:duration={seconds}", *args, path], check=True)
    with open(path, "rb") as f:
        return f.read()


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is not installed")
class ServerSheetsTest(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient

        from app.config import Config
        from app.server import create_app

        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local",
            bot_token=None, chat_id=None, local_dir=os.path.join(self.tmp.name, "blobs"),
            backup_passphrase=None, chunk_size=64 * 1024, backup_debounce=0.05,
            thumb_dir=os.path.join(self.tmp.name, "thumbs"), ffmpeg="on",
        )
        self._client = TestClient(create_app(cfg))
        self.c = self._client.__enter__()
        self.assertEqual(self.c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        self.assertEqual(self.c.post("/api/drives", json={"name": "main", "password": "password1"}).status_code, 201)

    def tearDown(self):
        self._client.__exit__(None, None, None)
        self.tmp.cleanup()

    def upload(self, name: str, data: bytes) -> dict:
        r = self.c.put("/api/drives/main/files", params={"filename": name}, content=data)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def wait(self, node_id: str, timeout: float = 120) -> dict:
        url = f"/api/drives/main/files/{node_id}/sheets/make"
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            job = self.c.get(url).json()
            if job["state"] not in ("queued", "working"):
                return job
            time.sleep(0.2)
        self.fail("the job never finished")

    def test_videos_a_browser_cant_play(self):
        cases = [
            ("old.avi", ["-c:v", "mpeg4", "-g", "50"]),
            ("hevc.mkv", ["-c:v", "libx265", "-x265-params", "log-level=none:keyint=50"]),
            ("broadcast.ts", ["-c:v", "mpeg2video", "-g", "50"]),
        ]
        for name, args in cases:
            with self.subTest(name):
                data = make_video(os.path.join(self.tmp.name, name), *args)
                node = self.upload(name, data)
                r = self.c.post(f"/api/drives/main/files/{node['id']}/sheets/make", json={})
                self.assertEqual(r.status_code, 202, r.text)
                job = self.wait(node["id"])
                self.assertEqual(job["state"], "done", job)
                info = job["info"]
                self.assertEqual((info["width"], info["height"]), (320, 180))
                self.assertAlmostEqual(info["duration"], 40, delta=0.5)
                self.assertEqual(info["sheets"], {"base": 16, "levels": 1, "span": info["sheets"]["span"],
                                                  "w": 240, "h": 135, "keyframes": True})
                r = self.c.get(f"/api/drives/main/files/{node['id']}/sheets/0/0")
                self.assertEqual(r.status_code, 200)
                sheet = Image.open(BytesIO(r.content))
                self.assertEqual(sheet.size, (960, 540))
                # Frames differ: testsrc counts up, so the first and last frames aren't alike.
                first, last = sheet.crop((0, 0, 240, 135)), sheet.crop((720, 405, 960, 540))
                self.assertNotEqual(first.tobytes(), last.tobytes())
                self.assertEqual(self.c.get(f"/api/drives/main/files/{node['id']}/thumbnail").status_code, 200)

    def test_exact_and_more_levels(self):
        data = make_video(os.path.join(self.tmp.name, "long.mp4"), "-c:v", "libx264", "-g", "100", seconds=600)
        node = self.upload("long.mp4", data)
        url = f"/api/drives/main/files/{node['id']}/sheets/make"
        self.c.post(url, json={"levels": 1, "exact": True})
        job = self.wait(node["id"])
        self.assertEqual(job["info"]["sheets"]["levels"], 1)
        self.assertNotIn("keyframes", job["info"]["sheets"])
        self.c.post(url, json={})   # the rest, from where it got to
        job = self.wait(node["id"])
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["info"]["sheets"]["levels"], 3)
        r = self.c.get(f"/api/drives/main/files/{node['id']}/sheets/1/0")
        self.assertEqual(Image.open(BytesIO(r.content)).size, (960, 540))

    def test_after_upload_only_without_a_browser_sheet(self):
        with mock.patch.object(videosheets, "AFTER_UPLOAD", 0.5):
            done_by_browser = self.upload("a.mp4", make_video(os.path.join(self.tmp.name, "a.mp4")))
            sheet = BytesIO()
            Image.new("RGB", (960, 540), (1, 2, 3)).save(sheet, "PNG")
            self.c.put(f"/api/drives/main/files/{done_by_browser['id']}/sheets/0/0", content=sheet.getvalue())
            left = self.upload("b.mkv", make_video(os.path.join(self.tmp.name, "b.mkv"), "-c:v", "libx265",
                                                   "-x265-params", "log-level=none"))
            not_video = self.upload("notes.txt", b"hello")
            job = self.wait(left["id"])
            self.assertEqual(job["state"], "done", job)
            self.assertEqual(self.wait(done_by_browser["id"])["state"], "done")
        nodes = {e["name"]: e for e in self.c.get("/api/drives/main/nodes").json()["entries"]}
        self.assertTrue(nodes["b.mkv"]["sheet"])
        self.assertNotIn("sheets", self.c.get(f"/api/drives/main/files/{done_by_browser['id']}/info").json())
        self.assertEqual(self.c.get(f"/api/drives/main/files/{not_video['id']}/sheets/make").json(), {"state": "none"})

    def test_left_to_a_browser_that_claims_it(self):
        claim = "/api/drives/main/sheets/claim"
        with mock.patch.object(videosheets, "AFTER_UPLOAD", 1.0), mock.patch.object(videosheets, "CLAIM", 2.5):
            node = self.upload("a.mp4", make_video(os.path.join(self.tmp.name, "a.mp4")))
            url = f"/api/drives/main/files/{node['id']}/sheets/make"
            for _ in range(3):
                self.assertEqual(self.c.post(claim, json={"ids": [node["id"], "gone"]}).status_code, 204)
                time.sleep(1.2)
                self.assertEqual(self.c.get(url).json()["state"], "queued")
            job = self.wait(node["id"])   # the browser has gone quiet
            self.assertEqual((job["state"], job["info"]["sheets"]["levels"]), ("done", 1), job)

    def test_a_claim_doesnt_hold_back_what_was_asked_for(self):
        node = self.upload("a.mp4", make_video(os.path.join(self.tmp.name, "a.mp4")))
        sheets = self._client.app.state.server_sheets
        self._client.portal.call(sheets.hold, True)
        self.c.post(f"/api/drives/main/files/{node['id']}/sheets/make", json={})
        self.c.post("/api/drives/main/sheets/claim", json={"ids": [node["id"]]})
        self.assertEqual(sheets._jobs[node["id"]].after, 0.0)

    def imported(self, name: str, data: bytes) -> tuple[dict, str]:
        """A download just stored, handed over as torrents and links do; it can't be read back."""
        state = self._client.app.state
        node = self.upload(name, data)
        folder = os.path.join(self.tmp.name, "downloads")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "0123.part")
        with open(path, "wb") as f:
            f.write(data)
        drive = state.server_sheets._jobs[node["id"]].drive
        state.server_sheets._jobs.clear()

        async def hand_over():
            state.server_sheets.after_import(drive, state.store.stat(drive, node["id"]), path, folder)
        self._client.portal.call(hand_over)
        return node, folder

    def test_a_download_is_read_from_disk_then_deleted(self):
        data = make_video(os.path.join(self.tmp.name, "v.mp4"), "-c:v", "libx264", "-g", "50")

        def read_back(*args, **kw):
            raise AssertionError("the video was read back")
        with (mock.patch.object(self._client.app.state.store, "download", read_back),
              mock.patch.object(videosheets, "GAP", 2)):   # two levels, even for a short one
            node, folder = self.imported("v.mp4", data)
            job = self.wait(node["id"])
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["info"]["sheets"]["levels"], 2)   # all it gets
        self.assertEqual(self.c.get(f"/api/drives/main/files/{node['id']}/thumbnail").status_code, 200)
        self.assertEqual(os.listdir(folder), [])

    def test_downloads_waiting_give_way(self):
        sheets = self._client.app.state.server_sheets
        self._client.portal.call(sheets.hold, True)
        node, folder = self.imported("v.mp4", b"\0" * 5000)
        self.assertEqual(os.listdir(folder), [f"preview-{node['id']}.video"])
        usage = mock.Mock(free=10)
        with mock.patch.object(videosheets.shutil, "disk_usage", return_value=usage):
            self.assertEqual(sheets.make_room(folder, 10), 10)
            self.assertEqual(len(os.listdir(folder)), 1)   # there was room already
            sheets.make_room(folder, 11)
        self.assertEqual(os.listdir(folder), [])
        job = sheets._jobs[node["id"]]
        self.assertEqual((job.state, job.local, job.levels), ("queued", None, videosheets.FIRST_LEVELS))

        # Cancelled, and left by a restart: gone too. Nothing else is touched.
        other, _ = self.imported("w.mp4", b"\0" * 4000)
        self.assertEqual(len(os.listdir(folder)), 1)
        self.c.delete(f"/api/drives/main/files/{other['id']}/sheets/make")
        self.assertEqual(os.listdir(folder), [])
        for name in (f"preview-{'a' * 32}.video", "preview-mine.video"):
            open(os.path.join(folder, name), "w").close()
        videosheets.clear_local([folder, os.path.join(folder, "missing")])
        self.assertEqual(os.listdir(folder), ["preview-mine.video"])

    def test_playlists_arent_opened(self):
        # A playlist named as a video could have ffmpeg fetch anything it lists.
        node = self.upload("trick.mp4", b"#EXTM3U\n#EXTINF:10,\nhttp://example.invalid/x.ts\n" * 10)
        self.c.post(f"/api/drives/main/files/{node['id']}/sheets/make", json={})
        self.assertEqual(self.wait(node["id"])["state"], "failed")

    def test_off(self):
        self._client.app.state.server_sheets = None
        node = self.upload("a.mp4", b"\0" * 2000)
        r = self.c.post(f"/api/drives/main/files/{node['id']}/sheets/make", json={})
        self.assertEqual(r.status_code, 409)
