"""One list of every task, and holding background work back."""
import asyncio
import os
import tempfile
import time
import unittest

import httpx

from app import crypto, db
from app.music.scan import TagScanner
from app.storage import Storage
from app.transport import BACKGROUND, IMPORT, UPLOAD, PriorityGate
from app.transport.local import LocalTransport
from app.uploadqueue import UploadQueue

try:
    from fastapi.testclient import TestClient
except ImportError:   # pragma: no cover
    TestClient = None

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only


class HoldTest(unittest.IsolatedAsyncioTestCase):
    async def test_held_sends_wait_and_others_pass(self):
        gate = PriorityGate(2)
        gate.hold(BACKGROUND)
        order = []

        async def wants(name, level):
            async with gate.slot(level):
                order.append(name)

        thumbs = asyncio.create_task(wants("thumbs", BACKGROUND))
        await asyncio.sleep(0)
        self.assertEqual(gate.waiting(), {"background": 1})
        await wants("upload", UPLOAD)   # free slots, and only a held send waiting: it goes at once
        await wants("torrent", IMPORT)
        self.assertEqual((order, gate.busy), (["upload", "torrent"], 0))
        gate.hold(None)
        await thumbs
        self.assertEqual((order[-1], gate.busy), ("thumbs", 0))

    async def test_a_held_send_never_takes_a_freed_slot(self):
        gate = PriorityGate(1)
        release = asyncio.Event()
        order = []

        async def holder():
            async with gate.slot(UPLOAD):
                await release.wait()

        async def wants(name, level):
            async with gate.slot(level):
                order.append(name)

        first = asyncio.create_task(holder())
        await asyncio.sleep(0)
        thumbs = asyncio.create_task(wants("thumbs", BACKGROUND))
        await asyncio.sleep(0)
        gate.hold(BACKGROUND)
        release.set()
        await first
        await asyncio.sleep(0)
        self.assertEqual((order, gate.busy), ([], 0))
        gate.hold(None)
        await thumbs
        self.assertEqual(order, ["thumbs"])


class LineTest(unittest.TestCase):
    def test_cancel_and_first(self):
        line = UploadQueue()
        items = [{"id": i, "status": s, "name": f"f{i}", "size": 1} for i, s in
                 ((1, "uploading"), (2, "queued"), (3, "queued"), (4, "done"))]
        line.sync("tab-aaaa", items, [], [], None, 0)
        self.assertTrue(line.first("tab-aaaa:3"))
        self.assertFalse(line.first("tab-aaaa:1"))   # already going
        self.assertEqual([e["id"] for e in line.entries()], [1, 3, 2, 4])
        self.assertTrue(line.cancel("tab-aaaa:1"))
        self.assertFalse(line.cancel("tab-aaaa:4"))   # finished
        r = line.sync("tab-aaaa", [], [], [], line.epoch, 0)
        self.assertEqual([(i["id"], i["cancel"]) for i in r["items"]][:2], [(1, True), (3, False)])


class ScannerHoldTest(unittest.IsolatedAsyncioTestCase):
    async def test_held_jobs_wait(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Storage(db.connect(os.path.join(tmp.name, "a.db")), LocalTransport(os.path.join(tmp.name, "b")))
        self.addCleanup(store.conn.close)
        vault, _ = await store.setup_vault("master-pw")
        drive, _ = await store.create_drive(vault, "main", None)
        scanner = TagScanner(store)
        scanner.hold(True)
        scanner.add(drive, ["nope1", "nope2"])
        await asyncio.sleep(0.01)
        self.assertEqual(scanner.status(drive)["state"], "paused")
        scanner.hold(False)
        await scanner.jobs[drive.id].task
        self.assertEqual(scanner.status(drive)["skipped"], 2)


@unittest.skipIf(TestClient is None, "needs fastapi")
class TasksApiTest(unittest.TestCase):
    def setUp(self):
        from app.config import Config
        from app.server import create_app
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local",
            bot_token=None, chat_id=None, local_dir=os.path.join(self.tmp.name, "blobs"),
            backup_passphrase=None, chunk_size=1024, backup_debounce=0.05,
            thumb_dir=os.path.join(self.tmp.name, "thumbs"),
        )
        self._client = TestClient(create_app(cfg))
        self.c = self._client.__enter__()
        self.assertEqual(self.c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        self.assertEqual(self.c.post("/api/drives", json={"name": "main", "password": "password1"}).status_code, 201)

    def tearDown(self):
        self._client.__exit__(None, None, None)
        self.tmp.cleanup()

    def tasks(self):
        r = self.c.get("/api/tasks")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def act(self, task_id, action):
        return self.c.post("/api/tasks/action", json={"id": task_id, "action": action})

    def test_one_list(self):
        c = self.c
        self._client.app.state.imports._client = lambda verify: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(404)))
        c.post("/api/drives/main/imports", json={"text": "https://e.example/gone.bin"})
        items = [{"id": 1, "status": "uploading", "name": "a.mkv", "size": 100, "stored": 40},
                 {"id": 2, "status": "queued", "name": "b.mkv", "size": 100},
                 {"id": 3, "status": "queued", "name": "c.mkv", "size": 100}]
        c.post("/api/uploads/sync", json={"client": "tab-aaaa", "items": items})
        for _ in range(100):
            listed = {t["id"]: t for t in self.tasks()["tasks"]}
            if any(t["kind"] == "import" and t["state"] == "error" for t in listed.values()):
                break
            time.sleep(0.02)
        [imp] = [t for t in listed.values() if t["kind"] == "import"]
        self.assertEqual((imp["drive"], imp["actions"]), ("main", ["retry", "dismiss"]))
        up = listed["upload:tab-aaaa:1"]
        self.assertEqual((up["state"], up["progress"], up["actions"]),
                         ("running", {"done": 40, "total": 100, "unit": "bytes"}, ["cancel"]))
        self.assertEqual(listed["upload:tab-aaaa:3"]["actions"], ["pause", "cancel", "first"])
        self.assertEqual([t["id"] for t in self.tasks()["tasks"]][:3],
                         ["upload:tab-aaaa:1", "upload:tab-aaaa:2", "upload:tab-aaaa:3"])

        self.assertEqual(self.act("upload:tab-aaaa:3", "first").status_code, 204)
        r = c.post("/api/uploads/sync", json={"client": "tab-aaaa"}).json()
        self.assertEqual(r["order"], ["tab-aaaa:1", "tab-aaaa:3", "tab-aaaa:2"])
        self.assertEqual(self.act("upload:tab-aaaa:1", "cancel").status_code, 204)
        self.assertEqual(self.tasks()["tasks"][0]["note"], "Stopping")
        self.assertEqual(self.act("upload:tab-aaaa:1", "pause").status_code, 400)

        c.post("/api/drives/main/lock")
        listed = self.tasks()
        self.assertEqual((listed["hidden"], [t for t in listed["tasks"] if t["kind"] == "import"]), (1, []))
        self.assertEqual(self.act(imp["id"], "dismiss").status_code, 404)
        c.post("/api/drives/main/unlock", json={"password": "password1"})
        self.assertEqual(self.act(imp["id"], "dismiss").status_code, 204)
        self.assertEqual([t for t in self.tasks()["tasks"] if t["kind"] == "import"], [])
        self.assertEqual(self.act("nothing:1", "cancel").status_code, 404)

    def test_a_snapshot_now(self):
        backup = self._client.app.state.backup
        backup.debounce = 60
        find = lambda: next((t for t in self.tasks()["tasks"] if t["id"] == "backup"), None)
        for _ in range(100):   # the ones from setting up
            if find() is None:
                break
            time.sleep(0.02)
        self.assertEqual(self.act("backup", "now").status_code, 400)   # nothing to save
        self.assertEqual(self.c.post("/api/drives", json={"name": "two", "password": "password2"}).status_code, 201)
        self.assertEqual((find()["state"], find()["actions"]), ("queued", ["now"]))
        self.assertEqual(self.act("backup", "cancel").status_code, 400)
        self.assertEqual(self.act("backup", "now").status_code, 204)
        for _ in range(100):
            if find() is None:
                break
            time.sleep(0.02)
        self.assertIsNone(find())
        self.assertIsNone(backup.last_error)

    def test_uploads_picked_together(self):
        c = self.c
        group = {"id": 7, "name": "Trip"}
        items = [{"id": 1, "status": "uploading", "name": "Trip/a", "size": 9, "group": group},
                 {"id": 2, "status": "queued", "name": "Trip/b", "size": 9, "group": group},
                 {"id": 3, "status": "queued", "name": "Trip/c", "size": 9, "group": group},
                 {"id": 4, "status": "queued", "name": "alone", "size": 9}]
        sync = lambda **kw: c.post("/api/uploads/sync", json={"client": "tab-aaaa", **kw}).json()
        sync(items=items)
        listed = {t["name"]: t for t in self.tasks()["tasks"]}
        gid = listed["Trip/a"]["group"]["id"]
        self.assertEqual(listed["Trip/c"]["group"], {"id": gid, "name": "Trip"})
        self.assertIsNone(listed["alone"]["group"])

        self.assertEqual(self.act(gid, "pause").status_code, 204)
        states = lambda: {t["name"]: t["state"] for t in self.tasks()["tasks"] if t["kind"] == "upload"}
        self.assertEqual(states(), {"Trip/a": "running", "Trip/b": "paused", "Trip/c": "paused", "alone": "queued"})
        self.assertEqual([i["paused"] for i in sync()["items"]], [False, True, True, False])
        self.assertEqual(self.act(gid, "pause").status_code, 404)   # none left that takes it
        self.assertEqual(self.act(gid, "resume").status_code, 204)
        self.assertEqual(states()["Trip/b"], "queued")

        sync(items=[{"id": 5, "status": "queued", "name": "early", "size": 9}])
        self.act("upload:tab-aaaa:5", "first")
        self.act(gid, "first")   # before it, in their own order
        self.assertEqual(sync()["order"], [f"tab-aaaa:{i}" for i in (1, 2, 3, 5, 4)])
        self.act(gid, "cancel")
        self.assertEqual([i["id"] for i in sync()["items"] if i["cancel"]], [1, 2, 3])

    def test_links_pasted_together(self):
        c = self.c
        gone = asyncio.Event()

        async def answer(request):
            if "slow" in str(request.url):
                await gone.wait()
            return httpx.Response(404)

        self._client.app.state.imports._client = lambda verify: httpx.AsyncClient(transport=httpx.MockTransport(answer))
        text = "\n".join(f"https://e.example/{n}" for n in ("slow1.bin", "slow2.bin", "c.bin", "d.bin"))
        self.assertEqual(c.post("/api/drives/main/imports", json={"text": text}).status_code, 201)
        states = lambda: {t["name"]: t["state"] for t in self.tasks()["tasks"] if t["kind"] == "import"}

        def until(want):
            for _ in range(250):
                if states() == want:
                    return
                time.sleep(0.02)
            self.assertEqual(states(), want)

        until({"slow1.bin": "running", "slow2.bin": "running", "c.bin": "queued", "d.bin": "queued"})   # two at a time
        [gid] = {t["group"]["id"] for t in self.tasks()["tasks"] if t["kind"] == "import"}
        self.act(gid, "pause")
        self._client.portal.call(gone.set)
        until({"slow1.bin": "error", "slow2.bin": "error", "c.bin": "paused", "d.bin": "paused"})
        time.sleep(0.1)
        self.assertEqual(states()["c.bin"], "paused")   # though there is room for it
        self.act(gid, "resume")
        until(dict.fromkeys(("slow1.bin", "slow2.bin", "c.bin", "d.bin"), "error"))
        self.act(gid, "dismiss")
        self.assertEqual(states(), {})

    def test_hold(self):
        state = self._client.app.state
        self.assertEqual(self.c.post("/api/tasks/hold", json={"held": True}).json(), {"held": True})
        self.assertTrue(self.tasks()["held"])
        self.assertTrue(state.reformat.held and state.scanner.held)
        self.c.post("/api/tasks/hold", json={"held": False})
        self.assertFalse(state.reformat.held or state.scanner.held or self.tasks()["held"])


if __name__ == "__main__":
    unittest.main()
