"""Counting what goes to and from Telegram, for TGDRIVE_DEBUG."""
import asyncio
import os
import tempfile
import unittest

from app import crypto, db
from app.storage import Storage
from app.traffic import Meter, MeteredTransport, Traffic, job_meter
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
