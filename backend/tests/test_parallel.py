"""Sending to Telegram several at a time: the shared send slots and flood
waits, chunks of one file going at once, and small files' packs going out
in the background."""
import asyncio
import os
import tempfile
import time
import unittest
from unittest import mock

import httpx

from app import crypto, db, storage
from app.storage import Storage, TransportUnavailable
from app.transport import BACKGROUND, IMPORT, UPLOAD, PriorityGate, prioritized, put_label
from app.transport.local import LocalTransport
from app.transport.telegram import TelegramTransport

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only
CHUNK = 1024


async def gen(data: bytes, block: int = 300):
    for i in range(0, len(data), block):
        yield data[i:i + block]


class PriorityGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_freed_slot_goes_to_the_most_urgent(self):
        gate = PriorityGate(1)
        order = []
        release = asyncio.Event()

        async def holder():
            async with gate.slot(UPLOAD):
                await release.wait()

        async def wants(name, level):
            async with gate.slot(level):
                order.append(name)

        first = asyncio.create_task(holder())
        await asyncio.sleep(0)
        waiting = [asyncio.create_task(wants(n, lvl)) for n, lvl in
                   (("thumbs", BACKGROUND), ("torrent", IMPORT), ("upload-a", UPLOAD), ("upload-b", UPLOAD))]
        await asyncio.sleep(0)
        self.assertEqual(gate.waiting(), {"background": 1, "import": 1, "upload": 2})
        release.set()
        await asyncio.gather(first, *waiting)
        self.assertEqual(order, ["upload-a", "upload-b", "torrent", "thumbs"])
        self.assertEqual(gate.busy, 0)

    async def test_a_cancelled_waiter_gives_up_its_turn(self):
        gate = PriorityGate(1)
        release = asyncio.Event()
        got = []

        async def holder():
            async with gate.slot():
                await release.wait()

        async def wants(name):
            async with gate.slot():
                got.append(name)

        first = asyncio.create_task(holder())
        await asyncio.sleep(0)
        gone = asyncio.create_task(wants("gone"))
        stays = asyncio.create_task(wants("stays"))
        await asyncio.sleep(0)
        gone.cancel()
        release.set()
        await asyncio.gather(first, stays, gone, return_exceptions=True)
        self.assertEqual((got, gate.busy), (["stays"], 0))

    async def test_priority_comes_from_the_task(self):
        gate = PriorityGate(1)
        order = []
        release = asyncio.Event()

        async def holder():
            async with gate.slot():
                await release.wait()

        async def wants(name):
            async with gate.slot():   # no level given: the task's own
                order.append(name)

        async def as_import():
            with prioritized(IMPORT):
                await wants("import")

        first = asyncio.create_task(holder())
        await asyncio.sleep(0)
        tasks = [asyncio.create_task(as_import()), asyncio.create_task(wants("upload"))]
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, *tasks)
        self.assertEqual(order, ["upload", "import"])


def telegram(handler, parallel_sends: int = 3) -> TelegramTransport:
    t = TelegramTransport("token", "-100", parallel_sends=parallel_sends)
    t._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return t


def sent(message_id: int) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": {
        "message_id": message_id, "chat": {"id": -100}, "document": {"file_id": f"f{message_id}"}}})


class FloodWaitTest(unittest.IsolatedAsyncioTestCase):
    async def test_one_flood_wait_holds_every_sender_but_not_reads(self):
        calls: list[tuple[str, float]] = []
        limited = []

        async def handler(request: httpx.Request) -> httpx.Response:
            method = request.url.path.rsplit("/", 1)[1]
            calls.append((method, time.monotonic()))
            if method == "sendDocument" and not limited:
                limited.append(time.monotonic())
                return httpx.Response(429, json={"ok": False, "description": "Too Many Requests: retry after 0",
                                                 "parameters": {"retry_after": 0}})
            if method == "getFile":
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "x"}})
            await asyncio.sleep(0.05)
            return sent(len(calls))

        t = telegram(handler)
        try:
            first = asyncio.create_task(t.put(b"a"))
            await asyncio.sleep(0.01)   # its 429 is in
            others = [asyncio.create_task(t.put(b"b")), asyncio.create_task(t.put(b"c"))]
            await asyncio.sleep(0.01)
            # A read isn't held up by a limit on posting.
            await t._call("getFile", data={"file_id": "f"})
            self.assertLess(calls[-1][1] - limited[0], 0.3)
            await asyncio.gather(first, *others)
        finally:
            await t.close()
        posts = [at for m, at in calls if m == "sendDocument"]
        self.assertEqual(len(posts), 4)   # the limited one, and three that went through
        # Nobody asked again before the 0.5 s it was told (retry_after + 0.5).
        self.assertTrue(all(at - limited[0] >= 0.45 for at in posts[1:]), [at - limited[0] for at in posts])

    async def test_slots_cap_sends_at_once(self):
        going = peak = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal going, peak
            going += 1
            peak = max(peak, going)
            await asyncio.sleep(0.02)
            going -= 1
            return sent(1)

        t = telegram(handler, parallel_sends=2)
        try:
            await asyncio.gather(*[t.put(b"x") for _ in range(6)])
        finally:
            await t.close()
        self.assertEqual(peak, 2)
        self.assertEqual(t.debug_stats()["sending"], 0)


class SlowTransport(LocalTransport):
    """Puts that take a while, can be held, and can fail; counts how many go at once."""

    def __init__(self, root):
        super().__init__(root)
        self.going = self.peak = 0
        self.fail: set[int] = set()   # puts that fail, by count from 1
        self.fail_chunks: set[int] = set()   # chunks (by index) whose first try fails
        self.puts = 0
        self.gate: asyncio.Event | None = None
        self.delay = 0.0
        self.order: list[str] = []

    async def put(self, data):
        self.puts += 1
        n = self.puts
        self.going += 1
        self.peak = max(self.peak, self.going)
        try:
            if self.gate is not None:
                await self.gate.wait()
            await asyncio.sleep(self.delay)
            self.order.append(f"put {n}")
            idx = (put_label.get() or {}).get("idx")
            if n in self.fail or idx in self.fail_chunks:
                self.fail_chunks.discard(idx)
                raise RuntimeError("telegram is down")
            return await super().put(data)
        finally:
            self.going -= 1


class PipelineTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.transport = SlowTransport(os.path.join(self.tmp.name, "blobs"))
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")), self.transport,
                             chunk_size=CHUNK, upload_parallel=3)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", None)

    async def asyncTearDown(self):
        await self.store.stop_packing()
        self.store.conn.close()
        self.tmp.cleanup()

    async def read(self, node_id) -> bytes:
        return b"".join([c async for c in self.store.download(self.drive, node_id)])

    async def test_chunks_go_several_at_once(self):
        self.transport.delay = 0.02
        data = os.urandom(8 * CHUNK + 5)
        nid = self.store.start_upload(self.drive, None, "f", len(data))
        self.assertTrue(await self.store.write_upload(self.drive, nid, 0, gen(data)))
        self.assertEqual(self.transport.peak, 3)
        self.assertEqual(await self.read(nid), data)
        nid = await self.store.upload(self.drive, None, "g", gen(data))   # the single-request way too
        self.assertEqual(await self.read(nid), data)

    async def test_reading_goes_on_while_a_chunk_is_sent(self):
        self.store.upload_parallel = 1
        self.transport.gate = asyncio.Event()
        data = os.urandom(3 * CHUNK)
        read = []

        async def source():
            for i in range(3):
                read.append(i)
                yield data[i * CHUNK:(i + 1) * CHUNK]

        nid = self.store.start_upload(self.drive, None, "f", len(data))
        task = asyncio.create_task(self.store.write_upload(self.drive, nid, 0, source()))
        for _ in range(50):
            await asyncio.sleep(0.01)
            if len(read) >= 2:
                break
        # The first chunk is still on its way, and the second has been read meanwhile.
        self.assertEqual((self.transport.puts, read), (1, [0, 1]))
        self.transport.gate.set()
        self.assertTrue(await task)
        self.assertEqual(await self.read(nid), data)

    async def test_a_failure_keeps_chunks_that_finished_out_of_order(self):
        data = os.urandom(5 * CHUNK)
        nid = self.store.start_upload(self.drive, None, "f", len(data))
        self.transport.fail_chunks = {1}   # the second chunk; the third goes alongside it and lands
        with self.assertRaises(TransportUnavailable):
            await self.store.write_upload(self.drive, nid, 0, gen(data))
        state = self.store.upload_state(self.drive, nid)
        self.assertEqual(state.stored, CHUNK)   # only the first, without a gap
        self.assertIn(2, state.ahead)           # the third is kept
        kept = len(state.ahead)
        puts = self.transport.puts
        self.assertTrue(await self.store.write_upload(self.drive, nid, state.stored, gen(data[state.stored:])))
        self.assertEqual(await self.read(nid), data)
        self.assertEqual(self.transport.puts - puts, 5 - 1 - kept)   # what landed wasn't sent again
        rows = self.store.conn.execute("SELECT COUNT(*) FROM chunks WHERE node_id = ?", (nid,)).fetchone()[0]
        self.assertEqual(rows, 5)

    async def test_a_client_that_goes_away_keeps_what_is_being_sent(self):
        self.transport.delay = 0.05
        data = os.urandom(4 * CHUNK)

        async def cut_off():
            yield data[:3 * CHUNK]
            await asyncio.sleep(0.01)
            raise ConnectionResetError("the browser went away")

        nid = self.store.start_upload(self.drive, None, "f", len(data))
        with self.assertRaises(ConnectionResetError):
            await self.store.write_upload(self.drive, nid, 0, cut_off())
        # The three whole chunks were on their way: they were let finish.
        self.assertEqual(self.store.upload_state(self.drive, nid).stored, 3 * CHUNK)


class BackgroundPackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.transport = SlowTransport(os.path.join(self.tmp.name, "blobs"))
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")), self.transport, chunk_size=CHUNK,
                             pack_dir=os.path.join(self.tmp.name, "pending"), pack_max_file=600, pack_wait=60)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", None)

    async def asyncTearDown(self):
        if self.transport.gate is not None:
            self.transport.gate.set()
        self.transport.fail = set()
        await self.store.stop_packing()
        self.store.conn.close()
        self.tmp.cleanup()

    async def test_a_full_pack_does_not_hold_up_the_upload_that_filled_it(self):
        self.transport.gate = asyncio.Event()   # Telegram is slow
        files = {}
        for i in range(6):   # 500 bytes each: a pack holds two
            data = os.urandom(500)
            files[await asyncio.wait_for(self.store.upload(self.drive, None, f"f{i}", gen(data)), 2)] = data
        self.assertGreaterEqual(self.transport.puts, 1)   # a full pack is on its way...
        self.assertTrue(self.store._waiting)    # ...and the files wait for it, the uploads didn't
        for nid, data in files.items():   # readable all along, from pack_dir
            self.assertEqual(b"".join([c async for c in self.store.download(self.drive, nid)]), data)
        self.transport.gate.set()
        await self.store.flush_packs()
        await asyncio.sleep(0)
        self.assertEqual(self.store._waiting, {})
        for nid, data in files.items():
            self.assertEqual(b"".join([c async for c in self.store.download(self.drive, nid)]), data)

    async def test_too_many_waiting_while_telegram_is_down_is_refused(self):
        self.transport.fail = set(range(1, 1000))
        old = storage.PACK_BACKLOG
        storage.PACK_BACKLOG = 2
        try:
            with self.assertRaises(TransportUnavailable):
                for i in range(40):
                    await self.store.upload(self.drive, None, f"f{i}", gen(os.urandom(500)))
        finally:
            storage.PACK_BACKLOG = old
        stored = len(self.store._waiting)
        self.assertGreater(stored, 2)   # those accepted are kept, on disk, for later
        self.transport.fail = set()
        await self.store.flush_packs()
        self.assertEqual(self.store._waiting, {})


class ReadAheadTest(unittest.IsolatedAsyncioTestCase):
    """A download that reads on fetches the next chunk alongside; one that
    looks around after a seek doesn't."""

    async def asyncSetUp(self):
        from tests.test_segments import CHUNK as SEG_CHUNK, RangedTransport
        self.chunk = SEG_CHUNK
        self.tmp = tempfile.TemporaryDirectory()
        self.transport = RangedTransport(os.path.join(self.tmp.name, "blobs"))
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")), self.transport,
                             chunk_size=self.chunk, blob_cache_bytes=10 * self.chunk + 100_000)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", None)
        self.data = os.urandom(5 * self.chunk + 123)
        self.nid = await self.store.upload(self.drive, None, "f", gen(self.data, 50_000))
        self.messages = [r[0] for r in self.store.conn.execute(
            "SELECT message_id FROM chunks WHERE node_id = ? ORDER BY idx", (self.nid,))]
        self.patch = mock.patch.object(storage, "READ_AHEAD_AFTER", self.chunk // 2)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        await self.store.stop_fetching()
        self.store.conn.close()
        self.tmp.cleanup()

    def asked(self, idx: int) -> list[tuple[int, int]]:
        return [(a, b) for m, a, b in self.transport.streams if m == self.messages[idx]]

    async def test_a_reader_that_reads_on_has_the_next_chunk_fetched_whole(self):
        got = b"".join([c async for c in self.store.download(self.drive, self.nid)])
        self.assertEqual(got, self.data)
        for idx in range(1, 5):   # each fetched in one request, ahead of the reader
            sealed = crypto.sealed_size(2, len(self.data[idx * self.chunk:(idx + 1) * self.chunk]))
            self.assertEqual(self.asked(idx), [(0, sealed)], idx)

    async def test_the_next_chunk_is_on_its_way_before_the_reader_gets_there(self):
        stream = self.store.download(self.drive, self.nid)
        got, seen_ahead = 0, False
        async for piece in stream:
            got += len(piece)
            if got < self.chunk and any(key[1] == self.messages[1] for key in self.store._fetches):
                seen_ahead = True   # still in the first chunk, and the second is being fetched
                break
        await stream.aclose()
        self.assertTrue(seen_ahead)

    async def test_a_short_read_after_a_seek_fetches_nothing_ahead(self):
        stream = self.store.download(self.drive, self.nid, self.chunk - 5000, 3 * self.chunk)
        await anext(stream)   # a player takes a little, then seeks again
        await stream.aclose()
        await asyncio.sleep(0)
        self.assertEqual(self.asked(1), [])
        self.assertEqual(self.asked(2), [])

    async def test_the_window_carries_on_when_nothing_can_be_fetched_ahead(self):
        self.store.blob_cache_bytes = 0   # no room: read-ahead is off
        with mock.patch.object(storage, "RANGE_WINDOW", crypto.SEGMENT_STRIDE):
            got = b"".join([c async for c in self.store.download(self.drive, self.nid)])
        self.assertEqual(got, self.data)
        first = self.asked(0)
        self.assertEqual(first[0][1] - first[0][0], crypto.SEGMENT_STRIDE)   # starts small
        second = self.asked(1)
        self.assertGreater(second[0][1] - second[0][0], crypto.SEGMENT_STRIDE)   # and doesn't start again


if __name__ == "__main__":
    unittest.main()
