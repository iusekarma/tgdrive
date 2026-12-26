"""The vectors photos are searched by, backed up apart from the snapshot."""
import asyncio
import os
import sqlite3
import tempfile
import time
import unittest

from app import crypto, db
from app.backup import BackupScheduler
from app.storage import SnapshotConflict, Storage, restore_database
from app.transport.local import LocalTransport

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only


async def gen(data: bytes):
    yield data


class Transport(LocalTransport):
    max_blob_size = 4096
    puts = 0
    fail_at = None
    on_put = None

    async def put(self, data):
        self.puts += 1
        if self.puts == self.fail_at:
            raise RuntimeError("telegram is down")
        if self.on_put:
            self.on_put()
        return await super().put(data)


class VectorBackupTest(unittest.IsolatedAsyncioTestCase):
    passphrase = "snap-pw"

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.transport = Transport(self.path("blobs"))
        self.store = self.open("a.db")
        self.vault, _ = await self.store.setup_vault("master-pw")
        self.drive, _ = await self.store.create_drive(self.vault, "main", None)
        self.store.conn.execute("INSERT INTO vision_drives (drive_id, created_at) VALUES (?, 0)", (self.drive.id,))
        self.ids = [await self.store.upload(self.drive, None, f"{i}.jpg", gen(b"x")) for i in range(12)]
        for node_id in self.ids:
            self.look_at(node_id)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def open(self, name):
        store = Storage(db.connect(self.path(name)), self.transport, chunk_size=1024,
                        backup_passphrase=self.passphrase, snapshot_mark=self.path(name + ".snapshot-id"))
        self.addCleanup(store.conn.close)
        return store

    def look_at(self, node_id, blob=None):
        with self.store.conn:
            self.store.conn.execute("INSERT OR REPLACE INTO vectors VALUES (?, 'one', 0, ?)",
                                    (node_id, blob or os.urandom(1000)))
        self.store.note_vectors()

    def messages(self):
        return {int(n[:-4]) for n in os.listdir(self.transport.root) if n.endswith(".bin")}

    def parts(self, store=None, live=1):
        return {r[0] for r in (store or self.store).conn.execute(
            "SELECT message_id FROM vector_parts WHERE live = ?", (live,))}

    def vectors(self, store):
        return {r[0]: r[1] for r in store.conn.execute("SELECT node_id, vectors_enc FROM vectors")}

    async def restore(self, name="b.db"):
        await restore_database(self.transport, self.path(name), self.passphrase, overwrite=True)
        return self.open(name)

    def in_snapshot(self):
        """How many vectors the snapshot itself holds."""
        path = self.path("trimmed.db")
        db.restore(path, db.snapshot(self.store.conn), overwrite=True)
        conn = sqlite3.connect(path)
        try:
            return conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0], os.path.getsize(path)
        finally:
            conn.close()

    async def test_the_snapshot_holds_them_until_they_have_a_backup(self):
        count, whole = self.in_snapshot()
        self.assertEqual(count, 12)
        await self.store.backup()
        restored = await self.restore()
        self.assertEqual(self.vectors(restored), self.vectors(self.store))
        await self.store.backup_vectors()
        count, trimmed = self.in_snapshot()
        self.assertEqual(count, 0)
        self.assertLess(trimmed, whole - 10_000)   # their pages went too

    async def test_restored_from_their_own_backup(self):
        await self.store.backup_vectors()
        self.assertGreater(len(self.parts()), 1)
        self.assertIsNone(self.store.vectors_changed_at())
        await self.store.backup()
        restored = await self.restore()
        self.assertEqual(self.vectors(restored), self.vectors(self.store))
        self.assertEqual(self.parts(restored), self.parts())
        self.assertIsNone(restored.vectors_changed_at())

    async def test_only_those_of_files_and_drives_still_there(self):
        await self.store.backup_vectors()
        await self.store.delete(self.drive, self.ids[0])
        await self.store.backup()
        self.assertEqual(set(self.vectors(await self.restore())), set(self.ids[1:]))
        with self.store.conn:
            self.store.conn.execute("DELETE FROM vision_drives")
        await self.store.backup()
        self.assertEqual(self.vectors(await self.restore("c.db")), {})

    async def test_the_old_ones_stay_until_the_next_snapshot(self):
        await self.store.backup_vectors()
        await self.store.backup()
        old = self.parts()
        self.look_at(self.ids[0])
        asked = []
        self.store.on_change = lambda: asked.append(1)
        await self.store.backup_vectors()
        self.assertEqual(asked, [1])                 # a snapshot that points at the new ones
        self.assertFalse(old & self.parts())
        self.assertTrue(old <= self.messages())      # the snapshot in the channel still needs them
        self.assertEqual(len(self.vectors(await self.restore())), 12)
        await self.store.backup()
        self.assertFalse(old & self.messages())
        self.assertEqual(self.vectors(await self.restore("c.db")), self.vectors(self.store))

    async def test_one_that_fails_halfway_changes_nothing(self):
        await self.store.backup_vectors()
        good = self.parts()
        self.look_at(self.ids[0])
        self.transport.fail_at = self.transport.puts + 2
        with self.assertRaises(RuntimeError):
            await self.store.backup_vectors()
        stray = self.parts(live=0)
        self.assertEqual((self.parts(), len(stray)), (good, 1))
        self.assertIsNotNone(self.store.vectors_changed_at())
        await self.store.backup()                    # a snapshot meanwhile leaves both alone
        self.assertTrue(good | stray <= self.messages())
        self.assertEqual(len(self.vectors(await self.restore())), 12)
        await self.store.backup_vectors()
        await self.store.backup()
        self.assertFalse((good | stray) & self.messages())
        self.assertEqual(self.vectors(await self.restore("c.db")), self.vectors(self.store))

    async def test_a_snapshot_while_they_are_sent_keeps_the_parts(self):
        """Its own deleting of retired messages must not reach the new parts."""
        half = asyncio.Event()
        go = asyncio.Event()
        put = self.transport.put

        async def slow(data):
            ref = await put(data)
            if not half.is_set():
                half.set()
                await go.wait()
            return ref
        self.transport.put = slow
        sending = asyncio.create_task(self.store.backup_vectors())
        await half.wait()
        await self.store.backup()
        go.set()
        await sending
        self.assertTrue(self.parts() <= self.messages())
        await self.store.backup()
        self.assertEqual(self.vectors(await self.restore()), self.vectors(self.store))

    async def test_a_change_while_they_are_sent_is_still_to_save(self):
        self.transport.on_put = lambda: self.look_at(self.ids[0])
        await self.store.backup_vectors()
        self.assertIsNotNone(self.store.vectors_changed_at())

    async def test_missing_or_damaged_ones_dont_stop_a_restore(self):
        await self.store.backup_vectors()
        await self.store.backup()
        part = self.transport._path(min(self.parts()))
        with open(part, "r+b") as f:
            f.write(b"\0\0\0\0")
        for name in ("b.db", "c.db"):
            with self.assertLogs("tgdrive.storage", "WARNING"):
                restored = await self.restore(name)
            self.assertEqual(self.vectors(restored), {})
            self.assertEqual(len(restored.list(restored.open_drive(self.vault, "main"))), 12)
            if os.path.exists(part):
                os.remove(part)

    async def test_none_left(self):
        await self.store.backup_vectors()
        await self.store.backup()
        old = self.parts()
        with self.store.conn:
            self.store.conn.execute("DELETE FROM vectors")
        self.store.note_vectors()
        self.assertEqual(await self.store.backup_vectors(), 0)
        await self.store.backup()
        self.assertEqual(self.parts(), set())
        self.assertFalse(old & self.messages())
        self.assertIsNone(self.store.vectors_changed_at())

    async def test_another_servers_snapshot(self):
        await self.store.backup()
        await self.transport.put_snapshot(b"another server's")
        before = self.messages()
        with self.assertRaises(SnapshotConflict):
            await self.store.backup_vectors()
        self.assertEqual(self.messages(), before)
        self.assertGreater(await self.store.backup_vectors(force=True), 0)

    async def test_a_restart_knows_of_changes(self):
        with self.store.conn:
            self.store.conn.execute("UPDATE vector_backup SET changed_at = 1000")
        self.look_at(self.ids[0])
        self.assertEqual(self.open("a.db").vectors_changed_at(), 1000)   # the first change, not the last
        with self.store.conn:   # a database from before they were kept apart
            self.store.conn.execute("DELETE FROM vector_backup")
        self.assertAlmostEqual(self.open("a.db").vectors_changed_at(), time.time(), delta=5)

    async def test_a_snapshot_from_before(self):
        self.store.conn.executescript("DROP TABLE vector_parts; DROP TABLE vector_backup;")
        path = self.path("old.db")
        self.store.conn.execute("VACUUM INTO ?", (path,))
        with open(path, "rb") as f:
            await self.transport.put_snapshot(crypto.seal_snapshot(db.compress_snapshot(f.read()), self.passphrase))
        self.assertEqual(self.vectors(await self.restore()), self.vectors(self.store))

    async def test_stopping_without_a_flush(self):
        sent = []

        async def backup():
            sent.append(1)
        for flush, expected in ((False, []), (True, [1])):
            b = BackupScheduler(backup, debounce=60)
            b.start()
            b.mark_dirty()
            await b.stop(flush=flush)
            self.assertEqual(sent, expected)


class NoPassphrase(VectorBackupTest):
    passphrase = None


if __name__ == "__main__":
    unittest.main()
