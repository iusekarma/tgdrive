"""Counting what goes to and from Telegram, for TGDRIVE_DEBUG."""
import asyncio
import os
import tempfile
import time
import unittest

from app import crypto, db
from app.storage import Storage
from app.traffic import LoopLag, Meter, MeteredTransport, Traffic, job_meter
from app.transport.base import Wait, report_wait
from app.transport.local import LocalTransport

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only
CHUNK = 100_000


async def gen(data: bytes):
    yield data


class TrafficTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.traffic = Traffic()
        self.transport = MeteredTransport(LocalTransport(os.path.join(self.tmp.name, "blobs")), self.traffic)
        self.store = Storage(db.connect(os.path.join(self.tmp.name, "a.db")), self.transport, chunk_size=CHUNK)
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", None)

    async def asyncTearDown(self):
        await self.store.stop_fetching()
        await self.store.stop_packing()
        self.store.conn.close()
        self.tmp.cleanup()

    async def test_keeps_transfers_for_the_debug_panel(self):
        data = os.urandom(CHUNK + 10)
        nid = await self.store.upload(self.drive, None, "f", gen(data))
        sends = sorted((t for t in self.traffic.recent if t.op == "send"), key=lambda t: t.what["idx"])   # sent at once
        self.assertEqual([t.what for t in sends], [{"kind": "chunk", "node": nid, "idx": 0},
                                                    {"kind": "chunk", "node": nid, "idx": 1}])
        self.assertTrue(all(t.message_id is not None and t.done == t.size and t.error is None for t in sends))
        self.assertEqual(self.traffic.active, {})

        # A reader that stops early is "stopped", not a failure.
        stream = self.store.download(self.drive, nid)
        await anext(stream)
        await stream.aclose()
        read = self.traffic.recent[-1]
        self.assertEqual((read.op, read.error if read.done < read.size else "stopped"), ("read", "stopped"))
        self.assertEqual(self.traffic.failed, 0)
        held = self.store.describe_messages({(read.chat_id, read.message_id)})
        self.assertEqual(held[(read.chat_id, read.message_id)]["nodes"], [nid])
        self.assertEqual(self.store.describe_nodes([self.drive], {nid})[nid]["name"], "f")
        self.assertIsNone(self.store.describe_nodes([], {nid})[nid]["name"])   # its drive isn't unlocked

        # Failures are kept with what went wrong.
        put = self.transport._inner.put

        async def broken(blob):
            raise RuntimeError("telegram is down")
        self.transport._inner.put = broken
        with self.assertRaises(Exception):
            await self.store.upload(self.drive, None, "g", gen(os.urandom(CHUNK - 10)))   # one chunk: one failure
        self.transport._inner.put = put
        self.assertEqual((self.traffic.recent[-1].error, self.traffic.failed), ("telegram is down", 1))

        self.traffic.watch_waits()
        try:
            report_wait(Wait("rate_limited", 3, 1, 6))
        finally:
            self.traffic.unwatch_waits()
        report_wait(Wait("rate_limited", 3, 2, 6))   # not watched any more
        self.assertEqual([w["attempt"] for w in self.traffic.waits], [1])

    async def test_loop_lag_sees_a_blocked_loop(self):
        lag = LoopLag(interval=0.01)
        lag.start()
        await asyncio.sleep(0.05)
        time.sleep(0.2)   # holds the loop, as a big compress on it would
        await asyncio.sleep(0.05)
        await lag.stop()
        self.assertGreater(lag.as_dict()["worst_minute"], 0.1)

    async def test_counts_in_all_by_file_and_by_job(self):
        data = os.urandom(2 * CHUNK + 10)
        nid = await self.store.upload(self.drive, None, "f", gen(data))
        other = await self.store.upload(self.drive, None, "g", gen(os.urandom(CHUNK + 10)))
        self.assertEqual(self.traffic.total.sent, 5)   # a message per chunk: three, then two
        self.assertGreater(self.traffic.total.up, len(data))

        before = Meter(**self.traffic.total.as_dict())
        ids, messages = self.store.chunk_messages(self.drive, [nid])
        self.assertEqual((ids, len(messages)), ([nid], 3))
        self.assertEqual(self.traffic.of_messages(messages).as_dict(), {"down": 0, "requests": 0, "up": sum(
            crypto.sealed_size(2, n) for n in (CHUNK, CHUNK, 10)), "sent": 3})

        job = Meter()

        async def in_a_job():
            job_meter.set(job)
            return b"".join([c async for c in self.store.download(self.drive, nid, 0, 10)])

        self.assertEqual(await asyncio.create_task(in_a_job()), data[:10])
        read = self.traffic.of_messages(messages)
        self.assertGreater(read.down, 0)
        self.assertEqual(read.requests, 1)                     # only the first chunk was asked for
        self.assertEqual((job.down, job.requests, job.up), (read.down, 1, 0))   # all of it in the job
        self.assertEqual(self.traffic.total.down - before.down, read.down)
        _, theirs = self.store.chunk_messages(self.drive, [other])
        self.assertEqual(self.traffic.of_messages(theirs).down, 0)

        # Outside the job, nothing more goes to it.
        await self.store.download(self.drive, nid, CHUNK, CHUNK + 5).__anext__()
        self.assertEqual(job.requests, 1)
        self.assertEqual(self.traffic.of_messages(messages).requests, 2)
