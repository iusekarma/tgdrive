"""Uploads, link downloads and torrents carry on after the server restarts."""
import asyncio
import os
import tempfile
import time
import unittest

import httpx

from app import crypto, db
from app.jobstore import JobStore
from app.storage import NotFound, Storage
from app.torrents import Torrents
from app.transport.local import LocalTransport
from app.urlimport import UrlImports, parse_paste
from tests.test_torrents import FakeAria2
from tests.test_urlimport import Site

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only
CHUNK = 1024


async def gen(*pieces):
    for p in pieces:
        yield p


async def until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while not check():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


class Restarts(unittest.IsolatedAsyncioTestCase):
    """A store that can be stopped and started again on the same database and channel."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "a.db")
        self.blobs = os.path.join(self.tmp.name, "blobs")
        self.store = self.make_store()
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", "hunter2")

    async def asyncTearDown(self):
        self.store.conn.close()
        self.tmp.cleanup()

    def make_store(self, chunk_size=CHUNK) -> Storage:
        return Storage(db.connect(self.db_path), LocalTransport(self.blobs), chunk_size=chunk_size)

    async def restart(self, chunk_size=CHUNK) -> Storage:
        """The server stops, and starts again: only what is on disk is left."""
        self.store.conn.close()
        self.store = self.make_store(chunk_size)
        await self.store.cleanup_incomplete()
        return self.store

    async def unlock(self):
        vault = await self.store.unlock_vault("master-pw")
        self.drive = await self.store.unlock(vault, "main", "hunter2")

    async def read(self, node_id) -> bytes:
        return b"".join([c async for c in self.store.download(self.drive, node_id)])


class UploadRestartTest(Restarts):
    async def test_upload_carries_on(self):
        data = os.urandom(3 * CHUNK + 10)
        nid = self.store.start_upload(self.drive, None, "a.bin", len(data), modified=7)
        self.assertFalse(await self.store.write_upload(self.drive, nid, 0, gen(data[:2 * CHUNK + 5])))
        store = await self.restart()
        await self.unlock()
        self.assertEqual(store.resumed_uploads, 1)
        [(uid, name, _, state)] = store.unfinished_uploads(self.drive)
        self.assertEqual((uid, name, state.stored, state.modified), (nid, "a.bin", 2 * CHUNK, 7))
        self.assertEqual(store.find_upload(self.drive, None, "a.bin", len(data), 7), nid)
        self.assertTrue(await store.write_upload(self.drive, nid, state.stored, gen(data[state.stored:])))
        self.assertEqual(await self.read(nid), data)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0], 0)
        # Its first chunks went by before the restart: no hash, rather than a wrong one.
        self.assertIsNone(store.conn.execute("SELECT content_hash FROM nodes WHERE id = ?", (nid,)).fetchone()[0])

    async def test_chunks_out_of_order(self):
        data = os.urandom(4 * CHUNK)
        nid = self.store.start_upload(self.drive, None, "a.bin", len(data))
        await self.store.write_upload(self.drive, nid, 0, gen(data))
        with self.store.conn:   # chunk 1 never made it; 2 and 3 did
            self.store.conn.execute("UPDATE nodes SET state = 'uploading' WHERE id = ?", (nid,))
            self.store.conn.execute("DELETE FROM chunks WHERE node_id = ? AND idx = 1", (nid,))
            self.store.conn.execute("INSERT INTO uploads (node_id, size) VALUES (?, ?)", (nid, len(data)))
        store = await self.restart()
        await self.unlock()
        state = store.upload_state(self.drive, nid)
        self.assertEqual((state.stored, state.ahead), (CHUNK, {2, 3}))
        sent = []
        put = store.transport.put

        async def counted(blob):
            sent.append(1)
            return await put(blob)
        store.transport.put = counted
        self.assertTrue(await store.write_upload(self.drive, nid, CHUNK, gen(data[CHUNK:])))
        self.assertEqual(len(sent), 1)
        self.assertEqual(await self.read(nid), data)

    async def test_every_chunk_stored_finishes_it(self):
        data = os.urandom(2 * CHUNK)
        nid = self.store.start_upload(self.drive, None, "a.bin", len(data))
        await self.store.write_upload(self.drive, nid, 0, gen(data))
        with self.store.conn:   # stopped between the last chunk and marking it done
            self.store.conn.execute("UPDATE nodes SET state = 'uploading' WHERE id = ?", (nid,))
            self.store.conn.execute("INSERT INTO uploads (node_id, size) VALUES (?, ?)", (nid, len(data)))
        await self.restart()
        await self.unlock()
        self.assertEqual(await self.read(nid), data)

    async def test_what_cannot_carry_on_goes(self):
        nid = self.store.start_upload(self.drive, None, "a.bin", 3 * CHUNK)
        await self.store.write_upload(self.drive, nid, 0, gen(os.urandom(CHUNK)))

        async def stuck():
            yield os.urandom(2 * CHUNK)   # the last chunk read is held back
            await asyncio.Event().wait()
        single = asyncio.create_task(self.store.upload(self.drive, None, "b.bin", stuck()))
        await until(lambda: len(os.listdir(self.blobs)) == 2)
        store = await self.restart(chunk_size=2 * CHUNK)   # and the chunk size changed
        single.cancel()
        await asyncio.gather(single, return_exceptions=True)
        self.assertEqual(store.resumed_uploads, 0)
        self.assertEqual(os.listdir(self.blobs), [])
        await self.unlock()
        self.assertEqual(store.unfinished_uploads(self.drive), [])

    async def test_a_jobs_upload_is_its_own(self):
        JobStore(self.store.conn, "import").add(self.drive, "j1", {}, {})
        nid = self.store.start_upload(self.drive, None, "a.bin", 3 * CHUNK, job="j1")
        mine = self.store.start_upload(self.drive, None, "b.bin", 3 * CHUNK)
        self.assertEqual([u[0] for u in self.store.unfinished_uploads(self.drive)], [mine])
        self.assertEqual(await self.store.expire_uploads(-1), 1)   # the browser's, idle
        self.store.upload_state(self.drive, nid)
        JobStore(self.store.conn, "import").remove("j1")
        self.assertEqual(await self.store.expire_uploads(-1), 1)   # no job keeps it now
        with self.assertRaises(NotFound):
            self.store.upload_state(self.drive, nid)

    async def test_snapshot_leaves_out_jobs(self):
        JobStore(self.store.conn, "import").add(self.drive, "j1", {}, {})
        restored = os.path.join(self.tmp.name, "restored.db")
        db.restore(restored, db.snapshot(self.store.conn))
        conn = db.connect(restored)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
        conn.close()


class ImportRestartTest(Restarts):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.spool = os.path.join(self.tmp.name, "spool")
        self.data = os.urandom(5 * CHUNK + 300)
        self.site = Site({"/files/big.bin": self.data})
        self.imports = self.make_imports(retry_base=30)   # a failure waits long before trying again

    async def asyncTearDown(self):
        await self.imports.stop()
        await super().asyncTearDown()

    def make_imports(self, retry_base=0.01) -> UrlImports:
        return UrlImports(self.store, retry_base=retry_base, spool_dir=self.spool,
                          client=lambda verify: httpx.AsyncClient(transport=httpx.MockTransport(self.site.handler),
                                                                  follow_redirects=True))

    def add(self, text, mode="auto"):
        sources, _ = parse_paste(text)
        [job] = self.imports.add(self.drive, "main", None, sources, mode=mode)
        return job

    async def restart_imports(self) -> UrlImports:
        await self.imports.stop()
        await self.restart()
        self.imports = self.make_imports()
        self.assertEqual(self.imports.list(), [])   # nothing until the drive is open
        await self.unlock()
        return self.imports

    async def finish(self, imports):
        [job] = imports._jobs.values()
        if job.task is not None:
            await job.task
        return job

    async def test_stream_carries_on_from_what_is_stored(self):
        self.site.cut_after = 3 * CHUNK + 100
        job = self.add("curl https://s.example/files/big.bin -H 'Cookie: s=1'", mode="stream")
        await until(lambda: job.status == "retrying")
        imports = await self.restart_imports()
        job = await self.finish(imports)
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(await self.read(job.entry_id), self.data)
        last = self.site.requests[-1]
        self.assertEqual((last.headers["range"], last.headers["cookie"]), (f"bytes={3 * CHUNK}-", "s=1"))
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
        self.assertEqual(self.store.unfinished_uploads(self.drive), [])

    async def test_disk_carries_on_from_what_is_on_disk(self):
        self.site.cut_after = 3 * CHUNK + 100
        job = self.add("https://s.example/files/big.bin", mode="disk")
        await until(lambda: job.note is not None and job.upload_id is not None and self.store.conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE node_id = ?", (job.upload_id,)).fetchone()[0] == 3)
        self.assertEqual(os.listdir(self.spool), [job.id + ".part"])
        imports = await self.restart_imports()
        job = await self.finish(imports)
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(await self.read(job.entry_id), self.data)
        self.assertEqual(self.site.requests[-1].headers["range"], f"bytes={3 * CHUNK + 100}-")
        self.assertEqual(os.listdir(self.spool), [])

    async def test_a_failed_download_stays_failed(self):
        job = self.add("https://s.example/nope")
        await job.task
        imports = await self.restart_imports()
        [described] = imports.list()
        self.assertEqual(described["status"], "error")
        self.assertIn("404", described["error"])
        await imports.dismiss(described["id"])
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)

    async def test_cancelled_is_not_kept(self):
        self.site.cut_after = CHUNK + 1
        job = self.add("https://s.example/files/big.bin")
        await until(lambda: job.status == "retrying")
        await self.imports.cancel(job.id)
        imports = await self.restart_imports()
        self.assertEqual(imports.list(), [])
        self.assertEqual(self.store.unfinished_uploads(self.drive), [])

    async def test_leftovers_of_other_jobs_go(self):
        os.makedirs(self.spool, exist_ok=True)
        stray = os.path.join(self.spool, "0123456789abcdef.part")
        open(stray, "wb").close()
        await self.imports.stop()
        self.imports = self.make_imports()
        self.assertFalse(os.path.exists(stray))


class TorrentRestartTest(Restarts):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.staging = os.path.join(self.tmp.name, "staging")

    async def test_storing_carries_on(self):
        layout = {"Show/ep1.mkv": os.urandom(3 * CHUNK), "Show/ep2.mkv": os.urandom(3 * CHUNK + 5)}
        put, sent = self.store.transport.put, []

        async def flaky(blob):   # Telegram stops taking files part-way through ep2
            sent.append(1)
            if len(sent) > 4:
                raise RuntimeError("telegram is down")
            return await put(blob)
        self.store.transport.put = flaky
        torrents = Torrents(self.store, FakeAria2(layout), self.staging, retry_base=30, poll=0.01)
        [job] = torrents.add_magnets(self.drive, "main", None, ["magnet:?xt=urn:btih:aa&dn=Show"])
        await until(lambda: job.status == "retrying")
        await torrents.stop()
        self.assertTrue(os.path.isfile(os.path.join(self.staging, job.id, "Show", "ep2.mkv")))
        await self.restart()
        sent.clear()
        put = self.store.transport.put

        async def counted(blob):
            sent.append(1)
            return await put(blob)
        self.store.transport.put = counted
        aria2 = FakeAria2({})   # it is all on disk: aria2 isn't asked again
        torrents = Torrents(self.store, aria2, self.staging, poll=0.01)
        await self.unlock()
        [job] = torrents._jobs.values()
        await job.task
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(aria2.calls, 0)
        self.assertEqual(len(sent), 4 - 1)   # ep2's chunks but the one stored before
        names = {e.name: e.id for e in self.store.list(self.drive, job.entry_id)}
        self.assertEqual(set(names), {"ep1.mkv", "ep2.mkv"})
        for name, nid in names.items():
            self.assertEqual(await self.read(nid), layout["Show/" + name])
        self.assertFalse(os.path.exists(os.path.join(self.staging, job.id)))
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
        await torrents.stop()

    async def test_download_carries_on(self):
        class Slow(FakeAria2):
            async def status(self, gid):
                return {"status": "active", "bittorrent": {}, "connections": "0"}
        torrents = Torrents(self.store, Slow({}), self.staging, poll=0.01)
        [job] = torrents.add_magnets(self.drive, "main", None, ["magnet:?xt=urn:btih:aa&dn=Show"])
        await until(lambda: job.note == "Looking for peers")
        open(os.path.join(self.staging, job.id, "part.aria2"), "wb").close()
        await torrents.stop()
        await self.restart()
        aria2 = FakeAria2({"film.mp4": b"x" * 2500})
        torrents = Torrents(self.store, aria2, self.staging, poll=0.01)
        folder = os.path.join(self.staging, job.id)
        self.assertTrue(os.path.exists(os.path.join(folder, "part.aria2")))   # kept, for aria2 to go on
        await self.unlock()
        [job] = torrents._jobs.values()
        await job.task
        self.assertEqual(aria2.folder, folder)
        self.assertEqual(job.status, "done", job.error)
        self.assertEqual(self.store.stat(self.drive, job.entry_id).name, "film.mp4")
        await torrents.stop()


if __name__ == "__main__":
    unittest.main()
