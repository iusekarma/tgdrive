"""Sends that fail after Telegram may have posted them leave no copies behind,
and a backup's own new snapshot is never taken for another server's."""
import asyncio
import os
import re
import tempfile
import unittest

import httpx

from app import crypto, db
from app.storage import Storage, newer_snapshot
from app.transport import telegram as tg
from app.transport.local import LocalTransport
from app.transport.telegram import TelegramTransport

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only


class Channel:
    """A fake channel behind a fake Bot API: messages by id, each with its file name."""

    def __init__(self):
        self.messages: dict[int, str | None] = {}
        self.next_id = 1
        self.fail_sends: list[type[Exception] | int] = []   # what the next sends do after posting (or before)
        self.calls: list[str] = []

    def post(self, name: str | None) -> int:
        mid = self.next_id
        self.next_id += 1
        self.messages[mid] = name
        return mid

    @staticmethod
    def reply(mid: int, name: str | None) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": {
            "message_id": mid, "chat": {"id": -100}, "document": {"file_id": f"f{mid}", "file_name": name}}})

    async def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[1]
        self.calls.append(method)
        body = request.content.decode("latin-1")
        if method == "sendDocument":
            name = re.search(r'filename="([^"]+)"', body).group(1)
            what = self.fail_sends.pop(0) if self.fail_sends else None
            if what is httpx.ConnectError:
                raise httpx.ConnectError("refused")
            mid = self.post(name)
            if isinstance(what, type):
                raise what("lost")
            if isinstance(what, int):
                return httpx.Response(what, json={"ok": False, "description": "Bad Gateway"})
            return self.reply(mid, name)
        fields = dict(re.findall(r"(\w+)=([^&]*)", body))
        mid = int(fields.get("message_id", 0))
        if method == "forwardMessage":
            if mid not in self.messages:
                return httpx.Response(400, json={"ok": False, "description": "message to forward not found"})
            name = self.messages[mid]
            return self.reply(self.post(name), name)
        if method == "deleteMessage":
            self.messages.pop(mid, None)
            return httpx.Response(200, json={"ok": True, "result": True})
        return httpx.Response(400, json={"ok": False, "description": "unexpected"})


class DuplicateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patch("DUPLICATE_DELAY", 0.0)
        self.ch = Channel()
        self.t = TelegramTransport("token", "-100")
        self.t._http = httpx.AsyncClient(transport=httpx.MockTransport(self.ch.handler))
        self.addAsyncCleanup(self.t.close)

    def patch(self, name, value):
        old = getattr(tg, name)
        setattr(tg, name, value)
        self.addCleanup(setattr, tg, name, old)

    async def settle(self):
        while self.t._looking:
            await asyncio.gather(*self.t._looking, return_exceptions=True)

    async def test_a_copy_left_by_a_lost_answer_is_deleted(self):
        first = await self.t.put(b"a")                       # message 1: the newest seen
        self.ch.post("someone-elses.bin")                     # 2: not ours, left alone
        self.ch.fail_sends = [httpx.ReadTimeout]              # 3: posted, but the answer was lost
        ref = await self.t.put(b"b")                          # 4: the try that worked
        await self.settle()
        self.assertEqual(sorted(self.ch.messages), [first.message_id, 2, ref.message_id])
        self.assertEqual(self.t.duplicates_deleted, 1)

    async def test_a_gateway_error_counts_too(self):
        await self.t.put(b"a")
        self.ch.fail_sends = [502]
        ref = await self.t.put(b"b")
        await self.settle()
        self.assertEqual(sorted(self.ch.messages), [1, ref.message_id])

    async def test_a_connection_that_never_opened_is_not_looked_into(self):
        await self.t.put(b"a")
        self.ch.fail_sends = [httpx.ConnectError]
        await self.t.put(b"b")
        await self.settle()
        self.assertNotIn("forwardMessage", self.ch.calls)

    async def test_copies_are_found_when_every_try_failed(self):
        self.patch("MAX_ATTEMPTS", 2)
        await self.t.put(b"a")
        self.ch.fail_sends = [httpx.ReadError, httpx.ReadError]
        with self.assertRaises(tg.TelegramError):
            await self.t.put(b"b")
        await self.settle()
        self.assertEqual(sorted(self.ch.messages), [1])
        self.assertEqual(self.t.duplicates_deleted, 2)


class SnapshotRaceTest(unittest.IsolatedAsyncioTestCase):
    def test_only_a_newer_pin_is_another_servers(self):
        self.assertTrue(newer_snapshot("12", "9"))
        self.assertFalse(newer_snapshot("9", "12"))   # a stale view of the channel
        self.assertFalse(newer_snapshot(None, "12"))
        self.assertFalse(newer_snapshot("12", "12"))
        self.assertTrue(newer_snapshot("b0c1", "a9f2"))

    async def test_a_check_during_a_backup_doesnt_see_a_conflict(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        transport = LocalTransport(os.path.join(tmp.name, "blobs"))
        store = Storage(db.connect(os.path.join(tmp.name, "a.db")), transport,
                        snapshot_mark=os.path.join(tmp.name, "a.db.snapshot-id"))
        self.addCleanup(store.conn.close)
        await store.setup_vault("master-pw")
        await store.backup()
        put = transport.put_snapshot
        pinned = asyncio.Event()
        go_on = asyncio.Event()

        async def slow_put(data):   # pinned in the channel, but the mark isn't written yet
            sid = await put(data)
            pinned.set()
            await go_on.wait()
            return sid
        transport.put_snapshot = slow_put
        backup = asyncio.create_task(store.backup())
        await pinned.wait()
        self.assertIsNone(await store.snapshot_conflict())
        go_on.set()
        await backup
        self.assertIsNone(await store.snapshot_conflict())


if __name__ == "__main__":
    unittest.main()
