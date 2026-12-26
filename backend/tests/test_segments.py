"""Chunks sealed in segments (format 2): streaming, range reads, files with
old (format 1) chunks, rewriting them, and the Telegram range stream."""
import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import crypto, db
from app.chunkcache import DiskCache
from app import reformat, storage
from app.reformat import Reformatter
from app.sendfile import file_response
from app.storage import Storage, StorageError
from app.transport import BlobRef
from app.transport.local import LocalTransport
from app.transport.telegram import TelegramTransport

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only
SEG = crypto.SEGMENT_SIZE
STRIDE = crypto.SEGMENT_STRIDE
CHUNK = 3 * SEG + 1000   # four segments, the last short


async def gen(data: bytes, block: int = 50_000):
    for i in range(0, len(data), block):
        yield data[i:i + block]


class RangedTransport(LocalTransport):
    """Takes ranges like Telegram's file server, in small pieces, and records what was asked."""
    ranges = True
    piece = 10_000

    def __init__(self, root):
        super().__init__(root)
        self.gets: list[int] = []
        self.streams: list[tuple[int, int, int]] = []   # (message id, start, end)
        self.gate: asyncio.Event | None = None          # when set up, holds back all but the first piece

    async def get(self, ref):
        self.gets.append(ref.message_id)
        return await super().get(ref)

    async def stream(self, ref, start, end):
        self.streams.append((ref.message_id, start, end))
        with open(self._path(ref.message_id), "rb") as f:
            f.seek(start)
            data = f.read(end - start)
        for i in range(0, len(data), self.piece):
            if i and self.gate is not None:
                await self.gate.wait()
            yield data[i:i + self.piece]


reformat.SEND_GAP = 0   # the real pause between sends would only slow the tests


class DiskCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "c")

    def tearDown(self):
        self.tmp.cleanup()

    def test_hard_limit_and_least_recently_used(self):
        cache = DiskCache(self.root, 250)
        k = [("chat", i, 0) for i in range(4)]
        self.assertTrue(cache.put(k[0], b"a" * 100))
        self.assertTrue(cache.put(k[1], b"b" * 100))
        self.assertEqual(cache.get(k[0]), b"a" * 100)          # used: now the newest
        self.assertTrue(cache.put(k[2], b"c" * 100))           # k[1] makes room
        self.assertEqual((k[1] in cache, cache.total), (False, 200))
        self.assertFalse(cache.put(k[3], b"d" * 251))          # never fits
        self.assertLessEqual(sum(os.path.getsize(os.path.join(self.root, f)) for f in os.listdir(self.root)), 250)
        # The names don't show message ids; a pack's chunks are told apart.
        self.assertTrue(all("chat" not in f for f in os.listdir(self.root)))
        cache.put(("chat", 2, 500), b"e" * 10)
        cache.forget({("chat", 2)})
        self.assertEqual((k[2] in cache, ("chat", 2, 500) in cache, cache.total), (False, False, 100))

    def test_survives_a_restart(self):
        cache = DiskCache(self.root, 1000)
        cache.put(("c", 1, 0), b"x" * 100)
        time.sleep(0.01)
        cache.put(("c", 2, 0), b"y" * 100)
        open(os.path.join(self.root, "half.tmp"), "wb").write(b"z")   # a write cut short
        again = DiskCache(self.root, 150)                              # and the limit lowered
        self.assertEqual((("c", 1, 0) in again, again.get(("c", 2, 0)), again.total), (False, b"y" * 100, 100))
        self.assertEqual(len(os.listdir(self.root)), 1)


class SegmentCryptoTest(unittest.TestCase):
    key = os.urandom(32)

    def test_roundtrip_and_size(self):
        for n in (0, 1, SEG - 1, SEG, SEG + 1, 3 * SEG + 5):
            data = os.urandom(n)
            blob = crypto.encrypt_segments(self.key, "n", 2, True, data)
            self.assertEqual(len(blob), crypto.sealed_size(2, n))
            self.assertEqual(crypto.decrypt_segments(self.key, "n", 2, True, blob), data)
            self.assertEqual(crypto.open_chunk(2, self.key, "n", 2, True, blob), data)
        self.assertEqual(crypto.sealed_size(1, 100), 100 + crypto.CHUNK_OVERHEAD)

    def test_tampering_is_detected(self):
        data = os.urandom(3 * SEG + 5)
        blob = crypto.encrypt_segments(self.key, "n", 0, True, data)
        segs = [blob[i:i + STRIDE] for i in range(0, len(blob), STRIDE)]
        bad = {
            "bit flip": blob[:100] + bytes([blob[100] ^ 1]) + blob[101:],
            "last segment dropped": b"".join(segs[:-1]),
            "segments swapped": segs[1] + segs[0] + b"".join(segs[2:]),
            "extra segment": blob + segs[0],
        }
        for what, tampered in bad.items():
            with self.assertRaises(crypto.BadKey, msg=what):
                crypto.decrypt_segments(self.key, "n", 0, True, tampered)
        for args in (("m", 0, True), ("n", 1, True), ("n", 0, False)):   # another file, place, or not last
            with self.assertRaises(crypto.BadKey):
                crypto.decrypt_segments(self.key, *args, blob)
        # The two formats can't be passed off as each other.
        with self.assertRaises(crypto.BadKey):
            crypto.decrypt_chunk(self.key, "n", 0, True, crypto.encrypt_segments(self.key, "n", 0, True, b"x"))
        with self.assertRaises(crypto.BadKey):
            crypto.decrypt_segments(self.key, "n", 0, True, crypto.encrypt_chunk(self.key, "n", 0, True, b"x"))


class StoreCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.blobs = os.path.join(self.tmp.name, "blobs")
        self.pending = os.path.join(self.tmp.name, "pending")
        self.db_path = os.path.join(self.tmp.name, "a.db")
        self.transport = RangedTransport(self.blobs)
        self.store = self.make_store(db.connect(self.db_path))
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", None)

    def make_store(self, conn, **kw):
        return Storage(conn, self.transport, chunk_size=CHUNK, **kw)

    async def asyncTearDown(self):
        await self.store.stop_reformatting()
        await self.store.stop_fetching()
        await self.store.stop_packing()
        self.store.conn.close()
        self.tmp.cleanup()

    def messages(self):
        return sorted(int(f[:-4]) for f in os.listdir(self.blobs) if f.endswith(".bin"))

    def rows(self, nid):
        return self.store.conn.execute("SELECT * FROM chunks WHERE node_id = ? ORDER BY idx", (nid,)).fetchall()

    async def read(self, nid, start=0, end=None):
        return b"".join([c async for c in self.store.download(self.drive, nid, start, end)])

    async def upload(self, name, data, parent=None):
        return await self.store.upload(self.drive, parent, name, gen(data))

    async def legacy_upload(self, name, data, parent=None):
        """A file as a version before segments would have stored it."""
        with mock.patch.object(crypto, "encrypt_segments", crypto.encrypt_chunk):
            nid = await self.upload(name, data, parent)
        with self.store.conn:
            self.store.conn.execute("UPDATE chunks SET format = 1 WHERE node_id = ?", (nid,))
        return nid


class SegmentedReadTest(StoreCase):
    async def test_ranges_fetch_only_their_segments(self):
        data = os.urandom(2 * CHUNK + 7)
        nid = await self.upload("f", data)
        self.assertEqual([r["format"] for r in self.rows(nid)], [2, 2, 2])
        n = len(data)
        cases = [(0, n), (0, 1), (SEG - 1, SEG + 1), (SEG, 2 * SEG), (CHUNK - 3, CHUNK + 3),
                 (CHUNK + 3 * SEG, 2 * CHUNK), (n - 1, n), (5, 5), (n, n)]
        for start, end in cases:
            self.assertEqual(await self.read(nid, start, end), data[start:end], (start, end))

        msg = self.rows(nid)[0]["message_id"]
        self.transport.streams.clear()
        self.assertEqual(await self.read(nid, SEG + 10, SEG + 20), data[SEG + 10:SEG + 20])
        self.assertEqual(self.transport.streams, [(msg, STRIDE, 2 * STRIDE)])   # the second segment alone
        self.transport.streams.clear()
        await self.read(nid, SEG - 1, 2 * SEG + 1)                               # three segments
        self.assertEqual(self.transport.streams, [(msg, 0, 3 * STRIDE)])
        self.assertEqual(self.transport.gets, [])

    async def test_reads_ask_a_window_at_a_time(self):
        data = os.urandom(CHUNK)
        nid = await self.upload("f", data)
        msg = self.rows(nid)[0]["message_id"]
        length = crypto.sealed_size(2, CHUNK)
        with mock.patch("app.storage.RANGE_WINDOW", STRIDE):
            # A player that reads a little after a seek and goes away: one window asked, not the rest of the chunk.
            self.transport.streams.clear()
            self.transport.piece = STRIDE
            stream = self.store.download(self.drive, nid, 10)
            self.assertEqual(await anext(stream), data[10:SEG])
            await stream.aclose()
            self.assertEqual(self.transport.streams, [(msg, 0, STRIDE)])
            # Reading on: each window twice the last, to the chunk's end.
            self.transport.streams.clear()
            self.assertEqual(await self.read(nid, 10), data[10:])
            self.assertEqual(self.transport.streams, [(msg, 0, STRIDE), (msg, STRIDE, 3 * STRIDE), (msg, 3 * STRIDE, length)])

    async def test_a_range_wanted_whole_is_asked_for_at_once(self):
        data = os.urandom(CHUNK)
        nid = await self.upload("f", data)
        msg = self.rows(nid)[0]["message_id"]
        with mock.patch("app.storage.RANGE_WINDOW", STRIDE):
            self.transport.streams.clear()
            got = b"".join([c async for c in self.store.download(self.drive, nid, 10, 3 * SEG, through=True)])
            self.assertEqual(got, data[10:3 * SEG])
            self.assertEqual(self.transport.streams, [(msg, 0, 3 * STRIDE)])

    async def test_only_a_range_with_an_end_is_wanted_whole(self):
        data = os.urandom(CHUNK)
        nid = await self.upload("f", data)
        for header, through in (("bytes=10-99", True), ("bytes=-50", True), ("bytes=10-", False), (None, False)):
            request = mock.Mock(headers={"range": header} if header else {})
            with mock.patch.object(self.store, "download", wraps=self.store.download) as download:
                response = await file_response(request, self.store, self.drive, nid, size=CHUNK,
                                               media_type="video/mp4", disposition="inline")
                await response.body_iterator.aclose()
            self.assertEqual(download.call_args.kwargs["through"], through, header)

    async def test_pieces_go_out_before_the_chunk_has_arrived(self):
        data = os.urandom(CHUNK)
        nid = await self.upload("f", data)
        self.transport.gate = asyncio.Event()   # only the first 10 kB arrive for now
        self.transport.piece = STRIDE           # a segment per piece
        stream = self.store.download(self.drive, nid)
        first = await asyncio.wait_for(anext(stream), 1)
        self.assertEqual(first, data[:SEG])
        self.transport.gate.set()
        rest = b"".join([c async for c in stream])
        self.assertEqual(first + rest, data)

    async def test_whole_chunk_is_kept_for_the_next_reader(self):
        self.store.blob_cache_bytes = 2 * crypto.sealed_size(2, CHUNK)
        data = os.urandom(CHUNK)
        nid = await self.upload("f", data)
        await self.read(nid, 10, 20)                 # part: not kept
        await self.read(nid)                         # whole: kept
        self.transport.streams.clear()
        self.assertEqual(await self.read(nid, SEG, SEG + 5), data[SEG:SEG + 5])
        self.assertEqual(self.transport.streams, [])
        await self.store.delete(self.drive, nid)
        self.assertEqual((len(self.store._blobs), self.store._blob_total), (0, 0))

    async def test_fetch_ahead_is_shared_with_the_reader(self):
        self.store.blob_cache_bytes = 2 * crypto.sealed_size(2, CHUNK)
        data = os.urandom(2 * CHUNK)
        nid = await self.upload("f", data)
        self.store.fetch_ahead(self.drive, nid, CHUNK)
        self.assertEqual(await self.read(nid, CHUNK + 5, CHUNK + 9), data[CHUNK + 5:CHUNK + 9])
        second = self.rows(nid)[1]["message_id"]
        self.assertEqual(self.transport.streams, [(second, 0, crypto.sealed_size(2, CHUNK))])   # once, shared

    async def settle(self):
        """Waits for fetches started ahead to land."""
        fetches = [*(f.task for f in self.store._fetches.values()), *self.store._head_fetches.values()]
        await asyncio.gather(*fetches, return_exceptions=True)
        await asyncio.sleep(0)

    async def test_fetch_ahead_a_head(self):
        self.store.blob_cache_bytes = 8 * crypto.sealed_size(2, CHUNK)
        data = os.urandom(2 * CHUNK)
        nid = await self.upload("f", data)
        first = self.rows(nid)[0]["message_id"]
        sealed = crypto.sealed_size(2, CHUNK)
        # Only the segments covering the length, from the chunk's start.
        self.store.fetch_ahead(self.drive, nid, 0, SEG + 10)
        await self.settle()
        self.assertEqual(self.transport.streams, [(first, 0, 2 * STRIDE)])
        self.transport.streams.clear()
        self.store.fetch_ahead(self.drive, nid, 0, 100)           # already here
        self.assertEqual(await self.read(nid, 0, 2 * SEG), data[:2 * SEG])
        self.assertEqual(self.transport.streams, [])
        # Reading on: the head goes out first, the rest streams in behind, and the
        # whole chunk is kept in its place.
        self.assertEqual(await self.read(nid, 5, CHUNK), data[5:CHUNK])
        self.assertEqual(self.transport.streams, [(first, 2 * STRIDE, sealed)])
        self.assertEqual(await self.read(nid, 0, CHUNK), data[:CHUNK])
        self.assertEqual((len(self.transport.streams), self.transport.gets), (1, []))
        self.assertEqual((self.store._heads, self.store._head_total), ({}, 0))
        # A length that covers the chunk fetches it whole, as without one.
        self.store.fetch_ahead(self.drive, nid, CHUNK, CHUNK)
        await self.settle()
        self.assertEqual(self.transport.streams[1:], [(self.rows(nid)[1]["message_id"], 0, sealed)])
        self.assertEqual(self.store._heads, {})
        await self.store.delete(self.drive, nid)
        self.assertEqual((len(self.store._blobs), self.store._head_total), (0, 0))

    async def test_fetch_ahead_a_head_of_an_old_chunk(self):
        self.store.blob_cache_bytes = 8 * crypto.sealed_size(2, CHUNK)
        data = os.urandom(CHUNK)
        nid = await self.legacy_upload("f", data)
        self.store.fetch_ahead(self.drive, nid, 0, 100)   # sealed whole: all of it
        await self.settle()
        self.assertEqual((self.transport.streams, self.store._heads),
                         ([(self.rows(nid)[0]["message_id"], 0, crypto.sealed_size(1, CHUNK))], {}))

    async def test_cache_a_whole_file_on_disk(self):
        self.store.blob_cache_bytes = 8 * crypto.sealed_size(2, CHUNK)
        self.store.disk = DiskCache(os.path.join(self.tmp.name, "music"), 10 * CHUNK)
        data = os.urandom(2 * CHUNK + 100)
        nid = await self.upload("song.flac", data)
        sealed = [crypto.sealed_size(2, r["size"]) for r in self.rows(nid)]
        self.assertEqual(self.store.cached(self.drive, nid), [])
        # Played while it is being cached: one fetch per chunk, shared.
        self.transport.piece = STRIDE + 10   # the first piece, then the gate: one segment so far
        self.transport.gate = asyncio.Event()
        self.store.cache_file(self.drive, nid)
        self.store.cache_file(self.drive, nid)                 # already on it
        reading = asyncio.ensure_future(self.read(nid))
        await asyncio.sleep(0.01)
        self.assertEqual(self.store.cached(self.drive, nid), [(0, SEG)])
        self.transport.gate.set()
        self.assertEqual(await reading, data)
        await self.store._caching[1]
        self.assertEqual([st[1:] for st in self.transport.streams], [(0, n) for n in sealed])
        self.assertEqual(self.store.cached(self.drive, nid), [(0, len(data))])
        self.assertEqual(self.store.disk.total, sum(sealed))
        # Out of memory (a restart), it is still read from disk, and seeks too.
        self.store._blobs.clear()
        self.store._blob_total = 0
        self.store.disk = DiskCache(self.store.disk.root, 10 * CHUNK)
        self.transport.streams.clear()
        self.assertEqual(await self.read(nid, CHUNK + 7, 2 * CHUNK), data[CHUNK + 7:2 * CHUNK])
        self.assertEqual(await self.read(nid), data)
        self.assertEqual(self.transport.streams, [])
        await self.store.delete(self.drive, nid)
        self.assertEqual((self.store.disk.total, os.listdir(self.store.disk.root)), (0, []))

    async def test_caching_another_file_stops_the_last(self):
        self.store.blob_cache_bytes = 8 * crypto.sealed_size(2, CHUNK)
        self.store.disk = DiskCache(os.path.join(self.tmp.name, "music"), 10 * CHUNK)
        a = await self.upload("a", os.urandom(3 * CHUNK))
        b = await self.upload("b", os.urandom(CHUNK))
        self.transport.gate = asyncio.Event()
        self.store.cache_file(self.drive, a)
        await asyncio.sleep(0.01)
        self.store.cache_file(self.drive, b)
        self.transport.gate.set()
        await self.store._caching[1]
        await self.settle()
        self.assertEqual(self.store.cached(self.drive, a), [(0, CHUNK)])   # the chunk it was on still landed
        self.assertEqual(self.store.cached(self.drive, b), [(0, CHUNK)])

    async def test_damage_fails_where_it_is(self):
        data = os.urandom(CHUNK)
        nid = await self.upload("f", data)
        path = Path(self.blobs, f"{self.rows(nid)[0]['message_id']}.bin")
        blob = path.read_bytes()
        at = 2 * STRIDE + 100                        # inside the third segment
        path.write_bytes(blob[:at] + bytes([blob[at] ^ 1]) + blob[at + 1:])
        self.assertEqual(await self.read(nid, 0, 2 * SEG), data[:2 * SEG])   # the rest still reads
        with self.assertRaises(crypto.BadKey):
            await self.read(nid)
        path.write_bytes(blob[:-1])                  # cut short
        with self.assertRaises(crypto.BadKey):
            await self.read(nid, CHUNK - 10, CHUNK)

    async def test_packed_file_fetches_only_its_part(self):
        self.store = self.make_store(self.store.conn, pack_dir=self.pending, pack_max_file=5000, pack_wait=60)
        files = {f"f{i}": os.urandom(n) for i, n in enumerate((0, 10, 4000))}
        ids = {name: await self.upload(name, data) for name, data in files.items()}
        await self.store.flush_packs()
        rows = {name: self.rows(nid)[0] for name, nid in ids.items()}
        self.assertEqual(len({r["message_id"] for r in rows.values()}), 1)
        self.transport.streams.clear()
        for name, nid in ids.items():
            self.assertEqual(await self.read(nid), files[name])
        self.assertEqual(sorted(self.transport.streams),
                         sorted((r["message_id"], r["pack_offset"], r["pack_offset"] + r["pack_length"])
                                for r in rows.values()))
        self.assertEqual(self.transport.gets, [])

    async def test_old_waiting_file_from_before_segments(self):
        self.store = self.make_store(self.store.conn, pack_dir=self.pending, pack_max_file=5000, pack_wait=60)
        data = os.urandom(300)
        with mock.patch.object(crypto, "encrypt_segments", crypto.encrypt_chunk):
            nid = await self.upload("a", data)
        self.store.conn.close()   # a restart, into a version that names such files .chunk2
        (name,) = os.listdir(self.pending)
        os.rename(Path(self.pending, name), Path(self.pending, f"{nid}.chunk"))
        self.store = self.make_store(db.connect(self.db_path), pack_dir=self.pending, pack_max_file=5000)
        self.assertEqual(await self.store.resume_packs(), 1)
        self.assertEqual(await self.read(nid), data)
        await self.store.flush_packs()
        self.assertEqual([(r["format"], r["pack_offset"]) for r in self.rows(nid)], [(1, 0)])
        self.assertEqual(await self.read(nid), data)
        self.assertEqual(self.store.chunk_formats(self.drive, nid),
                         {"chunks": 1, "legacy": 1, "messages": 1, "packed": True, "waiting": False, "shared": 0})


class ReformatTest(StoreCase):
    async def test_mixed_formats_read_alike(self):
        data = os.urandom(3 * CHUNK)
        nid = await self.legacy_upload("f", data)
        key = self.store.file_key(self.drive, nid)
        self.assertTrue(await self.store.reformat_chunk(key, nid, 1))
        self.assertEqual([r["format"] for r in self.rows(nid)], [1, 2, 1])
        self.assertEqual(self.store.chunk_formats(self.drive, nid),
                         {"chunks": 3, "legacy": 2, "messages": 3, "packed": False, "waiting": False, "shared": 0})
        self.assertEqual(await self.read(nid), data)
        for start, end in [(CHUNK - 5, CHUNK + 5), (2 * CHUNK - 5, 2 * CHUNK + 5), (CHUNK + SEG, CHUNK + SEG + 1)]:
            self.assertEqual(await self.read(nid, start, end), data[start:end])
        self.assertFalse(await self.store.reformat_chunk(key, nid, 1))   # done already
        self.assertFalse(await self.store.reformat_chunk(key, nid, 9))   # no such chunk

    async def test_old_message_goes_after_the_next_snapshot(self):
        data = os.urandom(2 * CHUNK)
        nid = await self.legacy_upload("f", data)
        old = [r["message_id"] for r in self.rows(nid)]
        changes = []
        self.store.on_change = lambda: changes.append(1)
        key = self.store.file_key(self.drive, nid)
        for idx in (0, 1):
            self.assertTrue(await self.store.reformat_chunk(key, nid, idx))
        new = [r["message_id"] for r in self.rows(nid)]
        self.assertTrue(changes)
        self.assertTrue(set(old) <= set(self.messages()))     # still there: the snapshot may point at them
        self.assertEqual(self.store.retired_count(), 2)

        await self.store.backup()
        self.assertEqual(self.store.retired_count(), 0)
        self.assertFalse(set(old) & set(self.messages()))
        self.assertTrue(set(new) <= set(self.messages()))
        self.assertEqual(await self.read(nid), data)

        # The snapshot now in the channel reads the file from the new messages.
        restored = os.path.join(self.tmp.name, "restored.db")
        db.restore(restored, crypto.open_snapshot(await self.transport.get_snapshot(), None))
        fresh = Storage(db.connect(restored), self.transport, chunk_size=CHUNK)
        drive = fresh.open_drive(await fresh.unlock_vault("master-pw"), "main")
        self.assertEqual(b"".join([c async for c in fresh.download(drive, nid)]), data)
        fresh.conn.close()

    async def test_a_reader_that_held_the_old_message_carries_on(self):
        data = os.urandom(2 * CHUNK)
        nid = await self.legacy_upload("f", data)
        old = self.rows(nid)[1]["message_id"]
        real_stream = self.transport.stream
        swapped = False

        async def stream(ref, start, end):
            nonlocal swapped
            if ref.message_id == old and not swapped:
                # The reader has the old row in hand; the chunk is rewritten
                # and its old message deleted before the reader gets to it.
                swapped = True
                await self.store.reformat_chunk(self.store.file_key(self.drive, nid), nid, 1)
                await self.store.backup()
            async for piece in real_stream(ref, start, end):
                yield piece

        self.transport.stream = stream
        self.assertEqual(await self.read(nid), data)
        self.assertTrue(swapped)
        self.assertNotIn(old, self.messages())

    async def test_reformat_on_read(self):
        data = os.urandom(2 * CHUNK)
        nid = await self.legacy_upload("f", data)
        self.store.reformat_on_read = True
        self.assertEqual(await self.read(nid, 10, 20), data[10:20])   # chunk 0, read whole as it has to be
        await asyncio.gather(*self.store._background)
        self.assertEqual([r["format"] for r in self.rows(nid)], [2, 1])
        self.assertEqual(await self.read(nid), data)
        await asyncio.gather(*self.store._background)
        self.assertEqual([r["format"] for r in self.rows(nid)], [2, 2])
        self.assertEqual(self.store.retired_count(), 2)

    async def test_looking_into_an_old_chunk_fetches_only_that_chunk(self):
        # As a browser does for a video's thumbnail: asks for all of it, takes a little, hangs up.
        data = os.urandom(4 * CHUNK)
        nid = await self.legacy_upload("f", data)
        self.store.blob_cache_bytes = 10 * CHUNK
        messages = [r["message_id"] for r in self.rows(nid)]
        asked = []
        real_stream = self.transport.stream

        async def stream(ref, start, end):
            asked.append(ref.message_id)
            async for piece in real_stream(ref, start, end):
                yield piece

        self.transport.stream = stream
        with mock.patch.object(storage, "PIECE", 1000), mock.patch.object(storage, "READ_AHEAD_AFTER", CHUNK // 2):
            reader = self.store.download(self.drive, nid)
            self.assertEqual(await anext(reader), data[:1000])
            await reader.aclose()
            await asyncio.sleep(0.05)
            self.assertEqual(asked, messages[:1])
            self.assertEqual(await self.read(nid), data)   # one that reads on still gets all of it, once
        self.assertEqual(sorted(asked), sorted(messages))

    async def test_every_old_chunk_read_is_rewritten_however_slow_sending_is(self):
        data = os.urandom(6 * CHUNK)
        nid = await self.legacy_upload("f", data)
        old = [r["message_id"] for r in self.rows(nid)]
        self.store.blob_cache_bytes = 20 * CHUNK
        self.store.reformat_on_read = True
        real_put, go = self.transport.put, asyncio.Event()

        async def put(blob):
            await go.wait()
            return await real_put(blob)

        self.transport.put = put
        self.assertEqual(await self.read(nid), data)
        self.assertLessEqual(self.store._reformat_held, storage.REFORMAT_HELD)
        go.set()
        await asyncio.gather(*self.store._background)
        self.assertEqual({r["format"] for r in self.rows(nid)}, {2})
        self.assertEqual((self.store._reformat_held, self.store._reformat_pending), (0, set()))

        # What was in the cache still is, under the new messages.
        self.transport.stream = self.transport.get = None
        self.assertEqual(await self.read(nid), data)

        # And the debug panel can still say what the old messages were.
        chat = self.rows(nid)[0]["chat_id"]
        self.assertEqual(self.store.describe_messages({(chat, old[3])})[(chat, old[3])],
                         {"kind": "chunk", "nodes": [nid], "idx": 3})

    async def test_file_deleted_while_its_chunk_is_sent(self):
        data = os.urandom(CHUNK)
        nid = await self.legacy_upload("f", data)
        key = self.store.file_key(self.drive, nid)
        real_put = self.transport.put

        async def put(blob):
            ref = await real_put(blob)
            await self.store.delete(self.drive, nid)
            return ref

        self.transport.put = put
        self.assertFalse(await self.store.reformat_chunk(key, nid, 0))
        self.assertEqual((self.messages(), self.store.retired_count()), ([], 0))

    async def test_what_needs_rewriting(self):
        folder = self.store.mkdir(self.drive, None, "docs")
        a = await self.legacy_upload("a", os.urandom(2 * CHUNK), folder)
        b = await self.legacy_upload("b", os.urandom(10))
        c = await self.upload("c", os.urandom(CHUNK))
        self.assertEqual(self.store.legacy_count(self.drive), 3)
        self.assertEqual(self.store.legacy_chunks(self.drive), [(a, 0), (a, 1), (b, 0)])
        self.assertEqual(self.store.legacy_chunks(self.drive, [folder]), [(a, 0), (a, 1)])
        self.assertEqual(self.store.legacy_chunks(self.drive, [b, c, b]), [(b, 0)])
        self.assertEqual(self.store.chunk_formats(self.drive, c),
                         {"chunks": 1, "legacy": 0, "messages": 1, "packed": False, "waiting": False, "shared": 0})
        with self.assertRaises(StorageError):
            self.store.chunk_formats(self.drive, folder)

        # Summed over a selection, a folder (at any depth), or the whole drive.
        deep = self.store.mkdir(self.drive, folder, "deep")
        d = await self.legacy_upload("d", os.urandom(CHUNK + 1), deep)
        self.assertEqual(self.store.chunk_totals(self.drive, [folder]),
                         {"files": 2, "chunks": 4, "legacy": 4, "messages": 4, "packed": 0, "waiting": 0})
        self.assertEqual(self.store.chunk_totals(self.drive, [b, c, folder, d]),
                         {"files": 4, "chunks": 6, "legacy": 5, "messages": 6, "packed": 0, "waiting": 0})
        self.assertEqual(self.store.chunk_totals(self.drive), self.store.chunk_totals(self.drive, [folder, b, c]))
        self.assertEqual(self.store.legacy_chunks(self.drive, [folder]), [(a, 0), (a, 1), (d, 0), (d, 1)])
        self.assertEqual(self.store.chunk_totals(self.drive, [])["files"], 0)
        with self.assertRaises(StorageError):
            self.store.chunk_totals(self.drive, ["no-such-id"])

        # Sizes count every level, each item once however it was picked.
        self.assertEqual(self.store.tree_size(self.drive, [folder]),
                         {"files": 2, "folders": 2, "size": 3 * CHUNK + 1})
        self.assertEqual(self.store.tree_size(self.drive, [folder, deep, b, b]),
                         {"files": 3, "folders": 2, "size": 3 * CHUNK + 11})
        self.assertEqual(self.store.tree_size(self.drive, [c]), {"files": 1, "folders": 0, "size": CHUNK})
        with self.assertRaises(StorageError):
            self.store.tree_size(self.drive, ["no-such-id"])


class PackRewriteTest(StoreCase):
    """Small files uploaded before segments, sharing a message."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.store = self.make_store(self.store.conn, pack_dir=self.pending, pack_max_file=5000, pack_wait=60)

    async def legacy_pack(self, sizes, drive=None):
        drive = drive or self.drive
        files = {f"p{i}-{drive.name}": os.urandom(n) for i, n in enumerate(sizes)}
        with mock.patch.object(crypto, "encrypt_segments", crypto.encrypt_chunk):
            ids = {name: await self.store.upload(drive, None, name, gen(data)) for name, data in files.items()}
            await self.store.flush_packs()
        with self.store.conn:
            self.store.conn.execute("UPDATE chunks SET format = 1")
        return files, ids

    def pack_of(self, nid):
        r = self.rows(nid)[0]
        return r["chat_id"], r["message_id"]

    async def test_whole_pack_is_rewritten(self):
        files, ids = await self.legacy_pack((0, 10, 4000))
        old = self.pack_of(ids["p0-main"])
        self.assertEqual(self.store.chunk_totals(self.drive),
                         {"files": 3, "chunks": 3, "legacy": 3, "messages": 1, "packed": 3, "waiting": 0})
        self.assertEqual(self.store.chunk_formats(self.drive, ids["p1-main"])["shared"], 2)
        self.assertEqual(self.store.legacy_chunks(self.drive), [])
        self.assertEqual(self.store.legacy_packs(self.drive, [ids["p1-main"]]), [old])

        keys, pieces = self.store.pack_keys(self.drive, old)
        self.assertEqual((sorted(keys), pieces), (sorted(ids.values()), 3))
        self.assertEqual(await self.store.reformat_pack(old, keys), (3, 0))
        new = {self.pack_of(nid) for nid in ids.values()}
        self.assertEqual(len(new), 1)
        self.assertNotIn(old, new)
        self.assertEqual({r["format"] for nid in ids.values() for r in self.rows(nid)}, {2})
        for name, nid in ids.items():
            self.assertEqual(await self.read(nid), files[name])
        self.assertEqual(self.store.legacy_count(self.drive), 0)
        self.assertEqual(await self.store.reformat_pack(old, keys), (0, 0))   # nothing left there

        self.assertIn(old[1], self.messages())    # until the next snapshot
        await self.store.backup()
        self.assertNotIn(old[1], self.messages())

    async def test_files_of_another_drive_are_copied_as_they_are(self):
        other, _ = await self.store.create_drive(self.vault, "other", "pw-other")
        # One pack holding files of both drives.
        with mock.patch.object(crypto, "encrypt_segments", crypto.encrypt_chunk):
            mine = await self.store.upload(self.drive, None, "mine", gen(b"m" * 300))
            theirs = await self.store.upload(other, None, "theirs", gen(b"t" * 300))
            await self.store.flush_packs()
        with self.store.conn:
            self.store.conn.execute("UPDATE chunks SET format = 1")
        pack = self.pack_of(mine)
        self.assertEqual(pack, self.pack_of(theirs))

        keys, pieces = self.store.pack_keys(self.drive, pack)   # only this drive's
        self.assertEqual((list(keys), pieces), ([mine], 1))
        self.assertEqual(await self.store.reformat_pack(pack, keys), (1, 0))
        self.assertEqual([r["format"] for r in self.rows(mine)], [2])
        self.assertEqual([r["format"] for r in self.rows(theirs)], [1])
        self.assertEqual(self.pack_of(theirs), self.pack_of(mine))   # moved too, unchanged
        self.assertEqual(await self.read(mine), b"m" * 300)
        self.assertEqual(b"".join([c async for c in self.store.download(other, theirs)]), b"t" * 300)

        # Its own drive open, the other file is rewritten in a later pass.
        keys, _ = self.store.pack_keys(other, self.pack_of(theirs))
        self.assertEqual(await self.store.reformat_pack(self.pack_of(theirs), keys), (1, 0))
        self.assertEqual(b"".join([c async for c in self.store.download(other, theirs)]), b"t" * 300)

    async def test_reading_one_rewrites_its_pack(self):
        files, ids = await self.legacy_pack((100, 200))
        self.store.reformat_on_read = True
        self.assertEqual(await self.read(ids["p0-main"]), files["p0-main"])
        await asyncio.gather(*self.store._background)
        self.assertEqual({r["format"] for nid in ids.values() for r in self.rows(nid)}, {2})
        self.assertEqual(await self.read(ids["p1-main"]), files["p1-main"])

    async def test_file_deleted_while_its_pack_is_sent(self):
        files, ids = await self.legacy_pack((100, 200))
        pack = self.pack_of(ids["p0-main"])
        real_put = self.transport.put

        async def put(blob):
            ref = await real_put(blob)
            await self.store.delete(self.drive, ids["p0-main"])
            return ref

        self.transport.put = put
        keys, _ = self.store.pack_keys(self.drive, pack)
        self.assertEqual(await self.store.reformat_pack(pack, keys), (2, 0))
        self.assertEqual(await self.read(ids["p1-main"]), files["p1-main"])
        self.assertEqual(self.store.retired_count(), 1)

    async def test_job_counts_pieces(self):
        files, ids = await self.legacy_pack((100, 200, 300))
        big = await self.legacy_upload("big", os.urandom(CHUNK + 1))   # two chunks of its own
        jobs = Reformatter(self.store)
        status = jobs.add(self.drive, [ids["p0-main"]])               # one file brings its whole pack
        self.assertEqual((status["added"], status["total"]), (3, 3))
        self.assertEqual(jobs.add(self.drive, [ids["p1-main"]])["added"], 0)   # its pack is queued already
        status = jobs.add(self.drive)
        self.assertEqual((status["added"], status["total"]), (2, 5))
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["state"], status["done"], status["left"]), ("done", 5, 0))
        self.assertEqual(self.store.legacy_count(self.drive), 0)
        for name, nid in ids.items():
            self.assertEqual(await self.read(nid), files[name])
        self.assertEqual(len(await self.read(big)), CHUNK + 1)


class CombineSmallTest(StoreCase):
    """Small files stored before packing, each with a message of its own."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.old = {}   # name -> (id, data)

    async def make(self, sizes, parent=None, prefix="s"):
        """Uploaded with packing off; then it is turned on."""
        self.store.pack_max_file = 0
        for i, n in enumerate(sizes):
            data = os.urandom(n)
            self.old[f"{prefix}{i}"] = (await self.legacy_upload(f"{prefix}{i}", data, parent), data)
        self.store.pack_max_file = 60_000
        return [self.old[f"{prefix}{i}"][0] for i in range(len(sizes))]

    def message(self, nid):
        return self.rows(nid)[0]["message_id"]

    def keys(self, ids):
        return {n: self.store.file_key(self.drive, n) for n in ids}

    async def check_all(self, but=()):
        for nid, data in self.old.values():
            if nid not in but:
                self.assertEqual(await self.read(nid), data)

    async def test_the_job_puts_them_together(self):
        folder = self.store.mkdir(self.drive, None, "folder")
        ids = await self.make((0, 10, 50_000, 60_000, 60_000, 60_000, 60_001))
        inside = await self.make((20, 30), folder, "f")
        big = await self.legacy_upload("big", os.urandom(CHUNK + 5))   # its last chunk is small; the file isn't
        old = {self.message(n) for n in ids + inside}
        groups = self.store.legacy_small(self.drive)
        self.assertEqual(groups, [ids[:5], [ids[5], *inside]])
        self.assertEqual(self.store.legacy_small(self.drive, [folder]), [inside])

        jobs = Reformatter(self.store)
        before = len(self.messages())
        status = jobs.add(self.drive)
        self.assertEqual((status["added"], status["total"]), (11, 11))
        self.assertEqual(jobs.add(self.drive)["added"], 0)
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["state"], status["done"], status["skipped"], status["failed"]), ("done", 11, 0, 0))
        self.assertEqual(len(self.messages()) - before, 2 + 1 + 2)   # two packs, the file just too big, the big one
        self.assertEqual([len({self.message(n) for n in g}) for g in groups], [1, 1])
        self.assertEqual(self.store.legacy_count(self.drive), 0)
        await self.check_all()
        self.assertEqual(len(await self.read(big)), CHUNK + 5)
        self.assertEqual(await self.read(ids[2], 40_000, 40_010), self.old["s2"][1][40_000:40_010])

        await self.store.backup()   # the old messages go, and nothing needed them
        self.assertFalse(old & set(self.messages()))
        await self.check_all()

        # Deleting one leaves the others; the message goes with the last.
        pack = self.message(ids[0])
        for n in ids[:4]:
            await self.store.delete(self.drive, n)
        self.assertIn(pack, self.messages())
        self.assertEqual(await self.read(ids[4]), self.old["s4"][1])
        await self.store.delete(self.drive, ids[4])
        self.assertNotIn(pack, self.messages())

    async def test_groups_hold_only_so_many(self):
        ids = await self.make([5] * 7)
        with mock.patch.object(storage, "COMBINE_FILES", 3):
            self.assertEqual(self.store.legacy_small(self.drive), [ids[:3], ids[3:6], ids[6:]])

    async def test_with_packing_off_each_is_rewritten_alone(self):
        ids = await self.make((10, 20))
        self.store.pack_max_file = 0
        self.assertEqual(self.store.legacy_small(self.drive), [])
        jobs = Reformatter(self.store)
        jobs.add(self.drive)
        await jobs.jobs[self.drive.id].task
        self.assertEqual(len({self.message(n) for n in ids}), 2)
        self.assertEqual(self.store.legacy_count(self.drive), 0)

    async def test_damaged_and_deleted_files(self):
        ids = await self.make((100, 200, 300, 400))
        damaged, gone, going, fine = ids
        path = Path(self.blobs, f"{self.message(damaged)}.bin")
        path.write_bytes(path.read_bytes()[:-1] + bytes([path.read_bytes()[-1] ^ 1]))
        was = self.message(damaged)
        jobs = Reformatter(self.store)
        jobs.add(self.drive)
        await self.store.delete(self.drive, gone)   # before its turn
        real_put = self.transport.put

        async def put(blob):
            ref = await real_put(blob)
            if self.store._chunk_row(going, 0) is not None:
                await self.store.delete(self.drive, going)   # while it is sent
            return ref

        self.transport.put = put
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["state"], status["done"], status["failed"], status["skipped"]), ("done", 1, 1, 2))
        self.assertEqual((self.rows(damaged)[0]["format"], self.message(damaged)), (1, was))
        self.assertEqual(self.store.retired_count(), 1)
        await self.check_all(but=(damaged, gone, going))

        # All of them deleted while it is sent: nothing is left behind.
        a, b = await self.make((5, 6), prefix="t")

        async def put_all(blob):
            ref = await real_put(blob)
            await self.store.delete(self.drive, a)
            await self.store.delete(self.drive, b)
            return ref

        self.transport.put = put_all
        keys, before = self.keys([a, b]), set(self.messages()) - {self.message(a), self.message(b)}
        self.assertEqual(await self.store.reformat_small(keys), (0, 0))
        self.assertEqual(set(self.messages()), before)

    async def test_a_failed_send_changes_nothing_and_is_tried_again(self):
        ids = await self.make((10, 20, 30))
        old = [self.message(n) for n in ids]
        real_put = self.transport.put
        self.transport.put = mock.AsyncMock(side_effect=RuntimeError("telegram is down"))
        jobs = Reformatter(self.store)
        jobs.add(self.drive)
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["state"], status["done"], status["left"]), ("paused", 0, 3))
        self.assertEqual(([self.message(n) for n in ids], self.store.retired_count()), (old, 0))
        self.transport.put = real_put
        jobs.resume(self.drive)
        await jobs.jobs[self.drive.id].task
        self.assertEqual((jobs.status(self.drive)["state"], jobs.status(self.drive)["done"]), ("done", 3))
        await self.check_all()

    async def test_reading_one_leaves_it_for_the_job(self):
        small, other = await self.make((1000, 60_001))
        self.store.reformat_on_read = True
        await self.check_all()
        await asyncio.gather(*self.store._background)
        self.assertEqual([self.rows(n)[0]["format"] for n in (small, other)], [1, 2])

    async def test_what_was_cached_still_is(self):
        self.store.blob_cache_bytes = 20 * CHUNK
        ids = await self.make((1000, 2000))
        await self.check_all()
        self.assertEqual(await self.store.reformat_small(self.keys(ids)), (2, 0))
        self.transport.stream = self.transport.get = None
        await self.check_all()


class ReformatJobTest(StoreCase):
    async def test_whole_drive(self):
        files = {name: os.urandom(n) for name, n in (("a", 2 * CHUNK), ("b", 100))}
        ids = {name: await self.legacy_upload(name, data) for name, data in files.items()}
        jobs = Reformatter(self.store)
        self.assertIsNone(jobs.status(self.drive))
        status = jobs.add(self.drive)
        self.assertEqual((status["total"], status["added"], status["state"]), (3, 3, "running"))
        again = jobs.add(self.drive)
        self.assertEqual((again["total"], again["added"]), (3, 0))   # nothing new to add
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["state"], status["done"], status["left"]), ("done", 3, 0))
        self.assertEqual(self.store.legacy_count(self.drive), 0)
        self.assertEqual(jobs.jobs[self.drive.id].keys, {})
        for name, nid in ids.items():
            self.assertEqual(await self.read(nid), files[name])

    async def test_pauses_when_telegram_fails_and_resumes(self):
        nid = await self.legacy_upload("a", os.urandom(2 * CHUNK))
        real_put = self.transport.put
        self.transport.put = mock.AsyncMock(side_effect=RuntimeError("telegram is down"))
        jobs = Reformatter(self.store)
        jobs.add(self.drive, [nid])
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["state"], status["done"], status["left"]), ("paused", 0, 2))
        self.assertIn("telegram is down", status["error"])

        self.transport.put = real_put
        jobs.resume(self.drive)
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["state"], status["done"], status["error"]), ("done", 2, None))

    async def test_pause_cancel_and_damaged_chunks(self):
        a = await self.legacy_upload("a", os.urandom(3 * CHUNK))
        jobs = Reformatter(self.store)
        jobs.add(self.drive)
        jobs.pause(self.drive)                     # before it got to the first chunk
        await jobs.jobs[self.drive.id].task
        self.assertEqual(jobs.status(self.drive)["state"], "paused")
        self.assertEqual(self.store.legacy_count(self.drive), 3)

        path = Path(self.blobs, f"{self.rows(a)[1]['message_id']}.bin")
        blob = path.read_bytes()
        path.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
        jobs.resume(self.drive)
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["done"], status["failed"], status["state"]), (2, 1, "done"))
        self.assertEqual([r["format"] for r in self.rows(a)], [2, 1, 2])   # the damaged one is left

        jobs.cancel(self.drive)
        self.assertIsNone(jobs.status(self.drive))

    async def test_adding_to_a_paused_job_resumes_it(self):
        a = await self.legacy_upload("a", os.urandom(2 * CHUNK))
        b = await self.legacy_upload("b", os.urandom(100))
        jobs = Reformatter(self.store)
        jobs.add(self.drive, [a])
        jobs.pause(self.drive)
        await jobs.jobs[self.drive.id].task
        self.assertEqual(jobs.status(self.drive)["state"], "paused")

        status = jobs.add(self.drive, [b])          # Rewrite pressed on another folder
        self.assertEqual((status["added"], status["total"], status["state"]), (1, 3, "running"))
        await jobs.jobs[self.drive.id].task
        status = jobs.status(self.drive)
        self.assertEqual((status["state"], status["done"]), ("done", 3))
        self.assertEqual(self.store.legacy_count(self.drive), 0)


class TelegramStreamTest(unittest.IsolatedAsyncioTestCase):
    """The range stream against a fake Bot API."""

    def make(self, handler):
        t = TelegramTransport("123:abc", "-100")
        t._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return t

    async def test_ranges_resume_and_link_reuse(self):
        blob = os.urandom(50_000)
        calls = {"getFile": 0, "ranges": []}
        short = {"once": True}

        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                calls["getFile"] += 1
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "documents/x.bin"}})
            rng = request.headers["range"].removeprefix("bytes=")
            start, end = (int(x) for x in rng.split("-"))
            calls["ranges"].append((start, end))
            body = blob[start:end + 1]
            if short["once"]:            # the connection drops part-way, once
                short["once"] = False
                body = body[:1000]
            return httpx.Response(206, content=body)

        t = self.make(handler)
        ref = BlobRef("-100", 1, "file-1")
        with mock.patch("app.transport.telegram.asyncio.sleep", mock.AsyncMock()):
            got = b"".join([p async for p in t.stream(ref, 100, 20_100)])
        self.assertEqual(got, blob[100:20_100])
        self.assertEqual(calls["ranges"], [(100, 20_099), (1100, 20_099)])   # picked up where it stopped
        self.assertEqual(await t.get_range(ref, 0, 10), blob[:10])
        self.assertEqual(calls["getFile"], 1)   # a dropped connection keeps the link, and it is reused
        await t.close()

    async def _run(self, handler, start=0, end=4000):
        """Streams [start, end) with sleeps recorded, not slept, and the waits reported."""
        from app.transport import base
        t = self.make(handler)
        waits, sleeps = [], []
        base.wait_watchers.append(waits.append)

        async def sleep(s):
            sleeps.append(s)
        try:
            with mock.patch("app.transport.telegram.asyncio.sleep", sleep):
                got = b"".join([p async for p in t.stream(BlobRef("-100", 1, "f"), start, end)])
        finally:
            base.wait_watchers.remove(waits.append)
            await t.close()
        return got, waits, sleeps

    @staticmethod
    def _get_file(request, calls=None):
        if calls is not None:
            calls["getFile"] += 1
        return httpx.Response(200, json={"ok": True, "result": {"file_path": "documents/x.bin"}})

    async def test_dropped_connection_retries_at_once(self):
        blob = os.urandom(5000)
        tries = {"n": 0}

        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                return self._get_file(request)
            tries["n"] += 1
            if tries["n"] <= 2:   # a stale kept-alive connection, then once more at the same place
                raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
            return httpx.Response(206, content=blob[:4000])

        got, waits, sleeps = await self._run(handler)
        self.assertEqual(got, blob[:4000])
        self.assertEqual([(w.reason, w.seconds) for w in waits], [("unreachable", 0.0), ("unreachable", 1.0)])
        self.assertIn("RemoteProtocolError", waits[0].error)
        self.assertEqual(sleeps, [1.0])   # the first retry didn't wait

    async def test_429_waits_as_told_and_holds_others(self):
        blob = os.urandom(5000)
        tries = {"n": 0}

        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                return self._get_file(request)
            tries["n"] += 1
            if tries["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "7"})
            return httpx.Response(206, content=blob[:4000])

        got, waits, sleeps = await self._run(handler)
        self.assertEqual(got, blob[:4000])
        self.assertEqual([(w.reason, w.seconds, w.error) for w in waits], [("rate_limited", 7.5, "HTTP 429")])
        self.assertEqual(sleeps, [7.5])

    async def test_429_retry_after_in_body(self):
        tries = {"n": 0}

        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                return self._get_file(request)
            tries["n"] += 1
            if tries["n"] == 1:
                return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 3}})
            return httpx.Response(206, content=b"x" * 10)

        _, waits, _ = await self._run(handler, 0, 10)
        self.assertEqual(waits[0].seconds, 3.5)

    async def test_http_error_gets_a_fresh_link(self):
        calls = {"getFile": 0}
        tries = {"n": 0}

        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                return self._get_file(request, calls)
            tries["n"] += 1
            if tries["n"] == 1:
                return httpx.Response(404)
            if tries["n"] == 2:
                return httpx.Response(502)
            return httpx.Response(206, content=b"y" * 10)

        got, waits, sleeps = await self._run(handler, 0, 10)
        self.assertEqual(got, b"y" * 10)
        self.assertEqual([(w.reason, w.error) for w in waits], [("server_error", "HTTP 404"), ("server_error", "HTTP 502")])
        self.assertEqual(sleeps, [1.0, 2.0])
        self.assertEqual(calls["getFile"], 2)   # a new link after the 404, not after the 502

    async def _get_whole(self, handler, t=None):
        """get() of a whole message, with sleeps recorded and waits reported."""
        from app.transport import base
        t = t or self.make(handler)
        waits, sleeps = [], []
        base.wait_watchers.append(waits.append)

        async def sleep(s):
            sleeps.append(s)
        try:
            with mock.patch("app.transport.telegram.asyncio.sleep", sleep):
                got = await t.get(BlobRef("-100", 1, "f"))
        finally:
            base.wait_watchers.remove(waits.append)
            await t.close()
        return got, waits, sleeps

    async def test_whole_download_dropped_connection(self):
        blob = os.urandom(3000)
        calls = {"getFile": 0}
        tries = {"n": 0}

        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                return self._get_file(request, calls)
            tries["n"] += 1
            if tries["n"] <= 2:
                raise httpx.ReadError("connection reset")
            return httpx.Response(200, content=blob)

        got, waits, sleeps = await self._get_whole(handler)
        self.assertEqual(got, blob)
        self.assertEqual([(w.reason, w.seconds) for w in waits], [("unreachable", 0.0), ("unreachable", 1.0)])
        self.assertIn("ReadError", waits[0].error)
        self.assertEqual(sleeps, [1.0])
        self.assertEqual(calls["getFile"], 1)   # the link is kept through dropped connections

    async def test_whole_download_429_and_404(self):
        blob = os.urandom(3000)
        calls = {"getFile": 0}
        tries = {"n": 0}

        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                return self._get_file(request, calls)
            tries["n"] += 1
            if tries["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "4"})
            if tries["n"] == 2:
                return httpx.Response(404)
            return httpx.Response(200, content=blob)

        got, waits, sleeps = await self._get_whole(handler)
        self.assertEqual(got, blob)
        self.assertEqual([(w.reason, w.seconds, w.error) for w in waits],
                         [("rate_limited", 4.5, "HTTP 429"), ("server_error", 1.0, "HTTP 404")])
        self.assertEqual(sleeps, [4.5, 1.0])
        self.assertEqual(calls["getFile"], 2)   # a new link after the 404 only

    async def test_429_holds_other_downloads(self):
        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                return self._get_file(request)
            return httpx.Response(200, content=b"z" * 10)

        t = self.make(handler)
        t._files_after = time.monotonic() + 30   # another download got a 429
        got, waits, sleeps = await self._get_whole(handler, t)
        self.assertEqual(got, b"z" * 10)
        self.assertEqual([(w.reason, w.error) for w in waits], [("rate_limited", "held by another 429")])
        self.assertEqual(len(sleeps), 1)
        self.assertGreater(sleeps[0], 29)

    async def test_range_ignored(self):
        blob = os.urandom(5000)

        def handler(request: httpx.Request):
            if request.url.path.endswith("/getFile"):
                return httpx.Response(200, json={"ok": True, "result": {"file_path": "documents/x.bin"}})
            return httpx.Response(200, content=blob)   # a server that sends it all

        t = self.make(handler)
        self.assertEqual(await t.get_range(BlobRef("-100", 1, "f"), 1234, 4000), blob[1234:4000])
        await t.close()


try:
    from fastapi.testclient import TestClient
except ImportError:   # pragma: no cover
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi is not installed")
class ReformatApiTest(unittest.TestCase):
    def setUp(self):
        from app.config import Config
        from app.server import create_app
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local",
            bot_token=None, chat_id=None, local_dir=os.path.join(self.tmp.name, "blobs"),
            backup_passphrase=None, chunk_size=CHUNK, backup_debounce=0.05, reformat_on_read=False,
        )
        self._client = TestClient(create_app(cfg))
        self.c = self._client.__enter__()
        self.assertEqual(self.c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        self.assertEqual(self.c.post("/api/drives", json={"name": "main", "password": None}).status_code, 201)

    def tearDown(self):
        self._client.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_status_and_rewrite(self):
        c = self.c
        data = os.urandom(2 * CHUNK)
        with mock.patch.object(crypto, "encrypt_segments", crypto.encrypt_chunk):
            node = c.put("/api/drives/main/files", params={"filename": "a.bin"}, content=data).json()
        store = c.app.state.store
        with store.conn:
            store.conn.execute("UPDATE chunks SET format = 1")

        self.assertEqual(c.get(f"/api/drives/main/files/{node['id']}/chunks").json(),
                         {"chunks": 2, "legacy": 2, "messages": 2, "packed": False, "waiting": False, "shared": 0})
        self.assertEqual(c.get("/api/drives/main/reformat").json(), {"legacy": 2, "job": None})
        self.assertEqual(c.post("/api/drives/main/chunks", json={"ids": [node["id"]]}).json(),
                         {"files": 1, "chunks": 2, "legacy": 2, "messages": 2, "packed": 0, "waiting": 0})
        self.assertEqual(c.post("/api/drives/main/chunks", json={"ids": ["nope"]}).status_code, 404)
        self.assertEqual(c.post("/api/drives/main/sizes", json={"ids": [node["id"]]}).json(),
                         {"files": 1, "folders": 0, "size": 2 * CHUNK})
        self.assertEqual(c.post("/api/drives/main/sizes", json={"ids": ["nope"]}).status_code, 404)
        r = c.post("/api/drives/main/reformat", json={"ids": [node["id"]]})
        self.assertEqual((r.status_code, r.json()["job"]["total"], r.json()["added"]), (200, 2, 2))
        for _ in range(100):
            body = c.get("/api/drives/main/reformat").json()
            if body["job"]["state"] == "done":
                break
            time.sleep(0.02)
        self.assertEqual((body["legacy"], body["job"]["done"]), (0, 2))
        self.assertEqual(c.get(f"/api/drives/main/files/{node['id']}").content, data)
        self.assertEqual(c.delete("/api/drives/main/reformat").status_code, 204)
        self.assertIsNone(c.get("/api/drives/main/reformat").json()["job"])
        self.assertEqual(c.post("/api/drives/main/reformat/pause").json()["job"], None)


if __name__ == "__main__":
    unittest.main()
