"""Video previews made while the video passes through: rewritten, streamed from
a link, or stored from a torrent. Real videos, made with ffmpeg."""
import asyncio
import functools
import io
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import httpx
from PIL import Image

from app import crypto, db, livesheets, passing
from app.livesheets import LiveSheets
from app.reformat import Reformatter
from app.storage import Storage
from app.torrents import Torrents
from app.transport.local import LocalTransport
from app.urlimport import UrlImports, parse_paste
from app.videosheets import FFmpeg, ServerSheets, _Job
from tests.test_torrents import FakeAria2
from tests.test_urlimport import Site

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only
CHUNK = 512 * 1024
KB = 1024
FORMATS = {   # by name: how the one video is put in each
    "end.mp4": [], "start.mp4": ["-movflags", "+faststart"], "film.mkv": [],
    "parts.mp4": ["-movflags", "+frag_keyframe+empty_moov"],
}


async def gen(data):
    for i in range(0, len(data), 100_000):
        yield data[i:i + 100_000]


@unittest.skipUnless(FFmpeg.find(), "ffmpeg is not installed")
class LiveTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.made = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.made.cleanup)
        first = os.path.join(cls.made.name, "first.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10:duration=300",
                        "-vf", "noise=alls=20:allf=t", "-c:v", "libx264", "-preset", "ultrafast", "-g", "20",
                        "-b:v", "400k", first], check=True)
        cls.videos = {}
        for name, args in FORMATS.items():
            path = os.path.join(cls.made.name, name)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", first, "-c", "copy", *args, path], check=True)
            with open(path, "rb") as f:
                cls.videos[name] = f.read()
        assert len(cls.videos["end.mp4"]) > 10 * 1024 * 1024

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.transport = LocalTransport(os.path.join(self.tmp.name, "blobs"))
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")), self.transport, chunk_size=CHUNK,
                             thumb_dir=os.path.join(self.tmp.name, "thumbs"), blob_cache_bytes=0)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", None)
        self.store.watch_stored = functools.partial(passing.stored_watcher, self.store)
        self.sheets = ServerSheets(self.store, FFmpeg.find())
        await self.sheets.source.start()   # not its queue: nothing is made but as it passes
        self.live = self.store.live_video = LiveSheets(self.store, self.sheets)
        # As with real sizes, only a part of the video is here at a time.
        for name, value in {"WINDOW": 2048 * KB, "BACK": 768 * KB, "START": 768 * KB, "HEAD": 256 * KB}.items():
            patch = mock.patch.object(livesheets, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    async def asyncTearDown(self):
        await self.live.stop()
        await self.store.stop_reformatting()
        await self.sheets.source.stop()
        self.store.conn.close()
        self.tmp.cleanup()

    async def old(self, name: str, data: bytes) -> str:
        with mock.patch.object(crypto, "encrypt_segments", crypto.encrypt_chunk):
            nid = await self.store.upload(self.drive, None, name, gen(data))
        with self.store.conn:
            self.store.conn.execute("UPDATE chunks SET format = 1 WHERE node_id = ?", (nid,))
            self.store.conn.execute("UPDATE nodes SET content_hash = NULL WHERE id = ?", (nid,))
        return nid

    def count_gets(self) -> list[int]:
        got, get = [], self.transport.get

        async def counted(ref, *args, **kw):
            got.append(ref.message_id)
            return await get(ref, *args, **kw)
        self.transport.get = counted
        return got

    async def rewrite(self) -> dict:
        jobs = Reformatter(self.store)
        with mock.patch("app.reformat.SEND_GAP", 0):
            jobs.add(self.drive)
            await asyncio.wait_for(jobs.jobs[self.drive.id].task, 90)
        await self.settled()
        return jobs.status(self.drive)

    async def settled(self):
        while pending := [*self.live._tasks, *self.store._background]:
            await asyncio.wait(pending)
        self.assertEqual(self.live._lives, set())   # none is left holding memory
        self.assertEqual(self.store._peeked, {})

    async def pictures(self, nid: str) -> list[bytes]:
        plan = self.store.info(self.drive, nid)["sheets"]
        self.assertEqual(plan["levels"], 2)   # all that five minutes get
        return [await self.store.sheet(self.drive, nid, level, 0) for level in range(2)]

    async def test_a_rewritten_video_is_downloaded_once(self):
        usual = await self.store.upload(self.drive, None, "usual.mp4", gen(self.videos["start.mp4"]))
        await self.sheets._make(_Job(self.drive, usual, None, False, True, 0.0))
        expected = await self.pictures(usual)
        for name in ("end.mp4", "start.mp4", "film.mkv"):
            with self.subTest(name):
                data = self.videos[name]
                nid = await self.old(name, data)
                got = self.count_gets()
                status = await self.rewrite()
                self.assertEqual((status["done"], status["failed"]), (-(-len(data) // CHUNK), 0))
                self.assertEqual(len(got), len(set(got)))   # no old chunk came twice, the index's included
                self.assertTrue(self.store.has_thumbnail(nid))
                if name != "film.mkv":   # its times are rounded, so a frame may be the next one
                    self.assertEqual(await self.pictures(nid), expected)
                else:
                    self.assertTrue(all(await self.pictures(nid)))
                info = self.store.info(self.drive, nid)
                self.assertEqual((info["width"], info["height"], round(info["duration"])), (320, 180, 300))
                self.assertIsNotNone(self.store.conn.execute(
                    "SELECT content_hash FROM nodes WHERE id = ?", (nid,)).fetchone()[0])
                self.assertEqual(b"".join([p async for p in self.store.download(self.drive, nid)]), data)

    async def test_small_clips_put_together(self):
        path = os.path.join(self.tmp.name, "clip.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10:duration=8",
                        "-c:v", "libx264", "-preset", "ultrafast", path], check=True)
        with open(path, "rb") as f:
            data = f.read()
        self.assertLess(len(data), CHUNK)
        clips = [await self.old(f"{n}.mp4", data) for n in range(5)]
        self.store.pack_max_file = CHUNK
        self.assertTrue(self.store.legacy_small(self.drive))   # they go out in one message
        got = self.count_gets()
        await self.rewrite()
        self.assertEqual(len(got), len(clips))
        for nid in clips:
            self.assertTrue(self.store.has_thumbnail(nid))
            self.assertIsNotNone(await self.store.sheet(self.drive, nid, 0, 0))

    async def test_asked_for_as_the_rewrite_ends(self):
        """The web UI asks for the previews of rewritten videos that have none once the rewrite is over."""
        data = self.videos["end.mp4"]
        self.store.chunk_size = 16 * 1024 * KB   # all in one chunk: made once it is here, while it is sent
        queue = asyncio.create_task(self.sheets._loop())
        self.addAsyncCleanup(asyncio.gather, queue, return_exceptions=True)
        self.addCleanup(queue.cancel)
        with mock.patch.multiple(livesheets, WINDOW=32 * 1024 * KB):
            nid = await self.old("a.mp4", data)
            got = self.count_gets()
            jobs = Reformatter(self.store)
            jobs.add(self.drive)
            await asyncio.wait_for(jobs.jobs[self.drive.id].task, 90)
            self.assertTrue(self.store.has_sheet(nid))   # so it finds nothing to ask for
            self.assertEqual(jobs.status(self.drive)["state"], "done")
            self.assertEqual(len(got), 1)

            # Asked for sooner, by opening the video: those on their way will do.
            nid = await self.old("b.mp4", data)
            got.clear()
            jobs.add(self.drive)
            while not self.live._tasks:
                await asyncio.sleep(0.01)
            self.assertFalse(self.store.has_sheet(nid))
            self.sheets.ask(self.drive, nid, None, False)
            while self.sheets.status(self.drive, nid)["state"] in ("queued", "working"):
                await asyncio.sleep(0.01)
            self.assertEqual(self.sheets.status(self.drive, nid)["state"], "done")
            self.assertTrue(all(await self.pictures(nid)))
            self.assertEqual(len(got), 1)
            await jobs.jobs[self.drive.id].task
        await self.settled()

    async def test_files_added_as_a_rewrite_ends(self):
        await self.old("a.mp4", self.videos["end.mp4"])
        jobs, more, keep = Reformatter(self.store), [], self.live.keep

        async def slow(*args):
            if not more:
                more.append(await self.old("b.bin", os.urandom(CHUNK)))
                jobs.add(self.drive)
            return await keep(*args)
        with mock.patch.object(self.live, "keep", slow), mock.patch("app.reformat.SEND_GAP", 0):
            jobs.add(self.drive)
            await asyncio.wait_for(jobs.jobs[self.drive.id].task, 90)
        self.assertEqual((jobs.status(self.drive)["state"], self.store.legacy_count(self.drive)), ("done", 0))
        await self.settled()

    async def test_a_video_partly_rewritten(self):
        nid = await self.old("a.mp4", self.videos["end.mp4"])
        key = self.store.file_key(self.drive, nid)
        for idx in (5, 6, 7):
            self.assertTrue(await self.store.reformat_chunk(key, nid, idx))
        await self.rewrite()
        self.assertTrue(all(await self.pictures(nid)))

    async def test_what_cant_be_made_is_still_rewritten(self):
        for name, data in (("cut.mp4", self.videos["end.mp4"][:6_000_000]), ("bad.mp4", os.urandom(4 * 1024 * KB)),
                           ("small.mp4", b"\0" * 5000)):
            with self.subTest(name):
                nid = await self.old(name, data)
                status = await self.rewrite()
                self.assertEqual((status["failed"], status["left"], status["error"]), (0, 0, None))
                self.assertFalse(self.store.has_sheet(nid))
                self.assertEqual(b"".join([p async for p in self.store.download(self.drive, nid)]), data)

    async def test_cancelling_a_rewrite_lets_go(self):
        await self.old("a.mp4", self.videos["end.mp4"])
        jobs = Reformatter(self.store)
        with mock.patch.object(FFmpeg, "frame", lambda *a: asyncio.sleep(3600)):   # it holds the rewrite up
            jobs.add(self.drive)
            task = jobs.jobs[self.drive.id].task
            while not any(live.received > livesheets.START for live in self.live._lives):
                await asyncio.sleep(0.05)
            jobs.cancel(self.drive)
            await asyncio.wait_for(task, 10)
        await self.settled()

    async def test_a_slow_ffmpeg_holds_nothing_up_for_long(self):
        nid = await self.old("a.mp4", self.videos["end.mp4"])
        before = time.monotonic()
        with (mock.patch.object(FFmpeg, "frame", lambda *a: asyncio.sleep(3600)),
              mock.patch("app.reformat.PATIENCE_REWRITE", 1.0), mock.patch("app.reformat.SEND_GAP", 0)):
            jobs = Reformatter(self.store)
            jobs.add(self.drive)
            await asyncio.wait_for(jobs.jobs[self.drive.id].task, 30)
        self.assertLess(time.monotonic() - before, 20)
        self.assertEqual(jobs.status(self.drive)["left"], 0)
        await self.live.stop()
        self.assertFalse(self.store.has_sheet(nid))

    async def test_a_full_house_leaves_the_rest(self):
        with mock.patch.object(livesheets, "MEMORY", 1024):
            self.assertIsNone(self.live.start("a.mp4", 10_000_000, None))
        self.sheets.auto = False
        self.assertIsNone(self.live.start("a.mp4", 10_000_000, None))
        self.sheets.auto = True
        self.assertIsNone(self.live.start("a.ts", 10_000_000, None))
        self.assertIsNone(self.live.start("a.zip", 10_000_000, None))

    def imports(self, site: Site) -> UrlImports:
        return UrlImports(self.store, retry_base=0.01, live=self.live, client=lambda verify: httpx.AsyncClient(
            transport=httpx.MockTransport(site.handler), follow_redirects=True))

    async def test_a_link_streamed(self):
        for name, cut, ranges in (("end.mp4", None, True), ("film.mkv", 5_000_000, True), ("start.mp4", None, False)):
            with self.subTest(name):
                data = self.videos[name]
                site = Site({f"/{name}": data})
                site.cut_after, site.ranges = cut, ranges   # a dropped connection doesn't lose what was made
                imports = self.imports(site)
                [job] = imports.add(self.drive, "main", None, parse_paste(f"https://s.example/{name}")[0], "stream")
                await asyncio.wait_for(job.task, 90)
                self.assertEqual(job.status, "done", job.error)
                await self.settled()
                self.assertTrue(all(await self.pictures(job.entry_id)))
                self.assertLessEqual(len(site.requests), 4)
                self.assertEqual(b"".join([p async for p in self.store.download(self.drive, job.entry_id)]), data)
                await imports.stop()
        self.assertEqual(self.sheets._jobs, {})   # nothing left for later

    async def test_a_link_whose_index_cant_be_had(self):
        site = Site({"/end.mp4": self.videos["end.mp4"]})
        site.ranges = False
        imports = self.imports(site)
        [job] = imports.add(self.drive, "main", None, parse_paste("https://s.example/end.mp4")[0], "stream")
        await asyncio.wait_for(job.task, 90)
        self.assertEqual(job.status, "done", job.error)
        await self.settled()
        self.assertFalse(self.store.has_sheet(job.entry_id))
        self.assertEqual(list(self.sheets._jobs), [job.entry_id])   # made later, as before
        await imports.stop()

    async def test_larger_frames_of_what_passes(self):
        """They are handed over once the video is stored: see vision/sharp.py, played here by a stub."""
        class Sharp:
            levels, thumbnail, fed = 3, True, {}

            def wanted(self, drive):
                return self.levels, 1280, True

            def feed(self, drive, node_id):
                self.now = self.fed[node_id] = []
                return self

            async def send(self, level, m, at, picture):
                self.now.append((level, m, at, Image.open(io.BytesIO(picture)).size))

            def done(self):
                self.now.append("done")

            def close(self):
                self.now.append("closed")
        sharp = self.sheets.sharp = Sharp()
        usual = await self.store.upload(self.drive, None, "usual.mp4", gen(self.videos["start.mp4"]))
        with mock.patch.object(self.sheets, "sharp", None):
            await self.sheets._make(_Job(self.drive, usual, None, False, True, 0.0))
        self.assertEqual(sharp.fed, {})

        def check(nid):
            *frames, done, closed = sharp.fed.pop(nid)
            self.assertEqual((done, closed), ("done", "closed"))
            self.assertEqual({(level, m) for level, m, _, _ in frames}, {(level, m) for level in range(2) for m in range(16)} | {(-1, 0)})
            self.assertEqual({size for *_, size in frames}, {(320, 180)})   # no larger than the video
            self.assertIn((0, 4, 75.0, (320, 180)), frames)
        nid = await self.old("a.mp4", self.videos["end.mp4"])
        await self.rewrite()
        check(nid)
        for made, expected in zip(await self.pictures(nid), await self.pictures(usual)):   # the preview is laid out as ever
            sizes = [Image.open(io.BytesIO(p)).size for p in (made, expected)]
            self.assertEqual(sizes[0], sizes[1])

        site = Site({"/end.mp4": self.videos["end.mp4"]})
        imports = self.imports(site)
        [job] = imports.add(self.drive, "main", None, parse_paste("https://s.example/end.mp4")[0], "stream")
        await asyncio.wait_for(job.task, 90)
        await self.settled()
        await imports.stop()
        check(job.entry_id)

        # Too much to keep, no room for them, or not wanted: the preview alone.
        for name, patch in (("kept", mock.patch.object(livesheets, "FRAMES_KEPT", 50_000)),
                            ("room", mock.patch.object(livesheets, "FRAMES_KEPT", livesheets.MEMORY)),
                            ("off", mock.patch.object(sharp, "wanted", lambda drive: (0, 0, False)))):
            with self.subTest(name), patch:
                nid = await self.old(f"{name}.mp4", self.videos["end.mp4"])
                await self.rewrite()
                self.assertTrue(all(await self.pictures(nid)))
                self.assertEqual(sharp.fed, {})

    async def test_a_torrent(self):
        layout = {"Show/a.mp4": self.videos["end.mp4"], "Show/parts.mp4": self.videos["parts.mp4"], "Show/n.txt": b"hi"}
        staging = os.path.join(self.tmp.name, "staging")
        os.makedirs(staging)
        got = self.count_gets()
        torrents = Torrents(self.store, FakeAria2(layout), staging, poll=0.01, live=self.live,
                            on_done=lambda d, e, path: self.sheets.after_import(d, e, path, staging))
        [job] = torrents.add_magnets(self.drive, "main", None, ["magnet:?xt=urn:btih:aa"])
        await asyncio.wait_for(job.task, 90)
        self.assertEqual(job.status, "done", job.error)
        await self.settled()
        found = {e.name: e for e in self.store.list(self.drive, job.entry_id)}
        for name in ("a.mp4", "parts.mp4"):   # all of it is on disk, so any kind will do
            self.assertTrue(all(await self.pictures(found[name].id)))
        self.assertEqual((got, os.listdir(staging), self.sheets._jobs), ([], [], {}))


if __name__ == "__main__":
    unittest.main()
