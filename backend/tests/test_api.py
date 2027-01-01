"""End-to-end API tests through FastAPI's TestClient, on the local transport."""
import os
import struct
import tempfile
import time
import unittest
import zipfile
from io import BytesIO
from unittest import mock

import httpx
from PIL import Image

try:
    from fastapi.testclient import TestClient
except ImportError:
    raise unittest.SkipTest("fastapi is not installed")

from app import crypto, thumbs, zipstream
from app.config import Config
from app.server import COOKIE, create_app

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local",
            bot_token=None, chat_id=None, local_dir=os.path.join(self.tmp.name, "blobs"),
            backup_passphrase=None, chunk_size=1024, backup_debounce=0.05,
            thumb_dir=os.path.join(self.tmp.name, "thumbs"),
        )
        self._client = TestClient(create_app(cfg))
        self.c = self._client.__enter__()          # runs startup
        r = self.c.post("/api/vault/setup", json={"password": "master-pw"})
        self.assertEqual(r.status_code, 201, r.text)
        self.master_recovery = r.json()["recovery_key"]
        r = self.c.post("/api/drives", json={"name": "main", "password": "password1"})
        self.assertEqual(r.status_code, 201, r.text)
        self.recovery = r.json()["recovery_key"]

    def tearDown(self):
        self._client.__exit__(None, None, None)    # runs shutdown
        self.tmp.cleanup()

    def test_files_and_folders(self):
        c = self.c
        self.assertEqual(c.get("/api/drives").json(),
                         [{"name": "main", "protected": True, "unlocked": True, "webdav": False}])

        folder = c.post("/api/drives/main/folders", json={"name": "docs"}).json()
        data = os.urandom(5000)
        r = c.put("/api/drives/main/files", params={"filename": "a.pdf", "parent": folder["id"]}, content=data)
        self.assertEqual(r.status_code, 201, r.text)
        node = r.json()
        self.assertEqual((node["name"], node["size"]), ("a.pdf", 5000))

        listing = c.get("/api/drives/main/nodes", params={"parent": folder["id"]}).json()
        self.assertEqual([p["name"] for p in listing["path"]], ["docs"])
        self.assertEqual([e["id"] for e in listing["entries"]], [node["id"]])
        self.assertFalse(listing["starred"])
        c.post("/api/drives/main/nodes/star", json={"ids": [folder["id"]], "starred": True})
        self.assertTrue(c.get("/api/drives/main/nodes", params={"parent": folder["id"]}).json()["starred"])
        self.assertFalse(c.get("/api/drives/main/nodes").json()["starred"])
        c.post("/api/drives/main/nodes/star", json={"ids": [folder["id"]], "starred": False})

        url = f"/api/drives/main/files/{node['id']}"
        r = c.get(url)
        self.assertEqual((r.status_code, r.content), (200, data))
        self.assertTrue(r.headers["content-disposition"].startswith("attachment"))
        r = c.get(url, headers={"Range": "bytes=1000-2999"})
        self.assertEqual((r.status_code, r.content), (206, data[1000:3000]))
        self.assertEqual(r.headers["content-range"], "bytes 1000-2999/5000")
        self.assertEqual(c.get(url, headers={"Range": "bytes=9999-"}).status_code, 416)
        self.assertTrue(c.get(url, params={"inline": "true"}).headers["content-disposition"].startswith("inline"))

        # A slice served as a file of its own, named for its type.
        part = {"offset": 1000, "length": 2000, "filename": "clip.mp4", "inline": "true"}
        r = c.get(url, params=part)
        self.assertEqual((r.status_code, r.content, r.headers["content-type"]), (200, data[1000:3000], "video/mp4"))
        self.assertTrue(r.headers["content-disposition"].startswith("inline"))
        r = c.get(url, params=part, headers={"Range": "bytes=100-199"})
        self.assertEqual((r.status_code, r.content), (206, data[1100:1200]))
        self.assertEqual(r.headers["content-range"], "bytes 100-199/2000")
        self.assertEqual(c.get(url, params={**part, "filename": "x.html"}).headers["content-disposition"][:10], "attachment")
        self.assertEqual(c.get(url, params={"offset": 4000, "length": 2000}).status_code, 400)
        self.assertEqual(c.get(url, params={"offset": 10}).status_code, 400)

        r = c.put("/api/drives/main/files", params={"filename": "a.pdf", "parent": folder["id"]}, content=b"x")
        self.assertEqual(r.status_code, 409)

        r = c.patch(f"/api/drives/main/nodes/{node['id']}", json={"name": "b.pdf", "parent_id": None})
        self.assertEqual((r.status_code, r.json()["name"]), (200, "b.pdf"))
        self.assertEqual([e["name"] for e in c.get("/api/drives/main/nodes").json()["entries"]], ["docs", "b.pdf"])

        self.assertEqual(c.delete(f"/api/drives/main/nodes/{folder['id']}").status_code, 204)
        self.assertEqual(c.get("/api/drives/main/nodes", params={"parent": folder["id"]}).status_code, 404)

    def test_locking_and_passwords(self):
        c = self.c
        self.assertEqual(c.post("/api/drives/main/lock").status_code, 204)
        self.assertEqual(c.get("/api/drives/main/nodes").status_code, 401)
        self.assertEqual(c.post("/api/drives/main/unlock", json={"password": "wrong-one"}).status_code, 401)
        self.assertEqual(c.post("/api/drives/main/unlock", json={"password": "password1"}).status_code, 200)
        self.assertEqual(c.get("/api/drives/main/nodes").status_code, 200)

        r = c.post("/api/drives/main/password", json={"current_password": "password1", "new_password": "password2"})
        self.assertEqual(r.json(), {"protected": True, "recovery_key": None})
        r = c.post("/api/drives/main/recover", json={"recovery_key": self.recovery, "new_password": "password3"})
        self.assertEqual(r.status_code, 200)

        self.assertEqual(c.post("/api/logout").status_code, 204)
        self.assertEqual(c.get("/api/drives/main/nodes").json()["locked"], "vault")
        self.assertEqual(c.post("/api/vault/unlock", json={"password": "master-pw"}).status_code, 200)
        self.assertEqual(c.get("/api/drives/main/nodes").json()["locked"], "drive")
        self.assertEqual(c.post("/api/drives/main/unlock", json={"password": "password2"}).status_code, 401)
        self.assertEqual(c.post("/api/drives/main/unlock", json={"password": "password3"}).status_code, 200)

        self.assertEqual(c.post("/api/drives/main/delete", json={"password": "password3"}).status_code, 204)
        self.assertEqual(c.get("/api/drives").json(), [])

    def test_debug_details_only_with_the_flag(self):
        c = self.c
        folder = c.post("/api/drives/main/folders", json={"name": "docs"}).json()
        node = c.put("/api/drives/main/files", params={"filename": "a.bin", "parent": folder["id"]},
                     content=os.urandom(5000)).json()
        url = f"/api/drives/main/nodes/{node['id']}/debug"
        self.assertEqual(c.get("/api/features").json(), {"debug": False, "ffmpeg": False, "small_file": 1024})
        self.assertEqual(c.get(url).status_code, 404)

        self._client.app.state.cfg.debug = True
        self.assertEqual(c.get("/api/features").json(), {"debug": True, "ffmpeg": False, "small_file": 1024})
        r = c.get(url)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["node"]["name"], d["node"]["size"], d["node"]["chunk_size"]), ("a.bin", 5000, 1024))
        self.assertEqual([p["name"] for p in d["path"]], ["docs"])
        self.assertEqual([ch["idx"] for ch in d["chunks"]], [0, 1, 2, 3, 4])
        self.assertEqual(sum(ch["size"] for ch in d["chunks"]), 5000)
        self.assertEqual(d["formats"]["chunks"], 5)
        self.assertEqual((d["thumbnail"]["telegram"], d["sheets"]), (None, []))
        self.assertEqual(c.get(f"/api/drives/main/nodes/{folder['id']}/debug").json()["children"], 1)

    def test_debug_drive(self):
        c = self.c
        url = "/api/drives/main/debug"
        self.assertEqual(c.get(url).status_code, 404)
        self._client.app.state.cfg.debug = True
        d = c.get(url).json()   # nothing in it yet
        self.assertEqual((d["totals"]["files"], d["kinds"], d["telegram"]["messages"]), (0, [], 0))

        def put(name, data, parent=None):
            params = {"filename": name, **({"parent": parent} if parent else {})}
            r = c.put("/api/drives/main/files", params=params, content=data)
            self.assertEqual(r.status_code, 201, r.text)
            return r.json()["id"]
        docs, old = (c.post("/api/drives/main/folders", json={"name": n}).json()["id"] for n in ("docs", "old"))
        big = os.urandom(5000)
        lost = put("a.bin", big)
        put("b.BIN", big, docs)
        put("gone.bin", big, old)
        c.post("/api/drives/main/nodes/trash", json={"ids": [old]})
        png = BytesIO()
        Image.new("RGB", (20, 10), "red").save(png, "PNG")
        one, two = put("one.png", png.getvalue()), put("two.png", b"not a picture")
        self.assertEqual(c.put(f"/api/drives/main/files/{one}/thumbnail", content=png.getvalue()).status_code, 204)
        put("small.ts", b"let x = 1")
        put("noext", b"")
        store = self._client.app.state.store
        with store.conn:
            store.conn.execute("DELETE FROM chunks WHERE node_id = ? AND idx = 4", (lost,))

        r = c.get(url)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        t = d["totals"]
        self.assertEqual((t["files"], t["folders"], t["trashed_files"], t["trashed_folders"]), (6, 1, 1, 1))
        self.assertEqual((t["bytes"], t["trashed_bytes"], t["deepest"]),
                         (10000 + len(png.getvalue()) + 13 + 9, 5000, 2))
        kinds = {k["ext"]: k for k in d["kinds"]}
        self.assertEqual({e: k["files"] for e, k in kinds.items()}, {"bin": 2, "png": 2, "ts": 1, "": 1})
        self.assertEqual((kinds["png"]["thumbs"], kinds["png"]["previews"]), (1, 0))
        self.assertEqual((kinds["png"]["thumbs_failed"], kinds["bin"]["thumbs_failed"]), (1, 0))
        self.assertEqual(d["copies"], {"contents": 1, "files": 1, "bytes": 5000})
        self.assertEqual(sum(s["files"] for s in d["sizes"]), 6)
        self.assertEqual(sum(m["files"] for m in d["months"]), 6)
        # The big files' chunks but the one lost. A snapshot may have sent the small files' pack by now, or not.
        self.assertEqual(d["telegram"]["single"], 14)
        self.assertEqual(d["here"]["waiting_files"] + d["telegram"]["packed_files"], 4)
        self.assertEqual(d["trouble"]["broken"], 1)
        self.assertEqual([(f["id"], f["stored"]) for f in d["trouble"]["files"]], [(lost, 4096)])
        self.assertGreaterEqual(d["traffic"]["sent"], 14)

        self.assertEqual(c.post("/api/drives/main/lock").status_code, 204)
        self.assertEqual(c.get(url).status_code, 401)

    def test_debug_read_missing(self):
        c, url = self.c, "/api/drives/main/debug/read"
        self.assertEqual(c.post(url, json={"what": "lengths"}).status_code, 404)
        self._client.app.state.cfg.debug = True
        self.assertEqual(c.post(url, json={"what": "names"}).status_code, 422)

        def box(kind, data):
            return struct.pack(">I", len(data) + 8) + kind + data

        def movie(mvhd, *traks):
            return (box(b"ftyp", b"isom" + bytes(4)) + box(b"mdat", os.urandom(3000))
                    + box(b"moov", box(b"mvhd", mvhd) + b"".join(traks)))

        def trak(w, h, turned=False, version=0):
            """A track's tkhd: a phone holding a video upright stores it wide, turned a quarter."""
            one = 1 << 16
            matrix = (0, one, 0, -one, 0, 0, 0, 0, 1 << 30) if turned else (one, 0, 0, 0, one, 0, 0, 0, 1 << 30)
            times = bytes(32) if version else bytes(20)
            tkhd = bytes([version]) + bytes(3) + times + bytes(16) + struct.pack(">9i", *matrix) + struct.pack(">II", w << 16, h << 16)
            return box(b"trak", box(b"tkhd", tkhd) + box(b"mdia", bytes(40)))

        def put(name, data):
            return c.put("/api/drives/main/files", params={"filename": name}, content=data).json()["id"]

        def read(what):
            r = c.post(url, json={"what": what})
            self.assertEqual(r.status_code, 200, r.text)
            state, end = self._client.app.state, time.monotonic() + 10
            scanner = {"lengths": state.lengths, "songs": state.scanner, "dates": state.dates}[what]
            while time.monotonic() < end:
                job = next(iter(scanner.jobs.values())).status()
                if job["state"] == "done":
                    return r.json()["added"], job["done"], job["failed"]
                time.sleep(0.02)
            self.fail("the job never finished")
        info = lambda i: c.get(f"/api/drives/main/files/{i}/info").json()

        short = put("a.mp4", movie(bytes(12) + struct.pack(">II", 1000, 12500) + bytes(80),
                                   trak(0, 0), trak(1920, 1080, turned=True)))   # sound first, which has no picture
        long = put("b.mov", movie(b"\1" + bytes(19) + struct.pack(">IQ", 600, 600 * 7200) + bytes(80), trak(640, 480, version=1)))
        unsized = put("e.mp4", movie(bytes(12) + struct.pack(">II", 1000, 3000) + bytes(80)))
        unsaid = put("c.mp4", movie(bytes(12) + struct.pack(">II", 1000, 0) + bytes(80)))
        put("d.mkv", b"needs ffprobe, which isn't there")
        self.assertEqual(read("lengths"), (4, 3, 1))
        self.assertEqual((info(short)["duration"], info(long)["duration"]), (12.5, 7200))
        self.assertEqual((info(short)["width"], info(short)["height"]), (1080, 1920))
        self.assertEqual((info(long)["width"], info(long)["height"]), (640, 480))
        self.assertNotIn("width", info(unsized))
        self.assertNotIn("duration", info(unsaid))
        self.assertEqual(read("lengths")[0], 1)   # only the one without a length: a size not found isn't looked for again
        # One read before sizes were: its size is read once, its length kept.
        store = self._client.app.state.store
        drive = next(iter(self._client.app.state.lengths.jobs.values())).drive
        store.replace_info(drive, long, {"duration": 7000})
        self.assertEqual(read("lengths")[:2], (2, 1))
        self.assertEqual((info(long)["duration"], info(long)["width"]), (7200, 640))

        # Songs need no music library.
        song = put("song.mp3", os.urandom(3000))
        store.replace_info(drive, song, {})
        self.assertEqual(read("songs")[:2], (1, 1))
        self.assertEqual(read("songs")[0], 0)
        store.replace_info(drive, short, {})
        self.assertEqual(read("dates")[0], 3)   # and the .mkv and e.mp4, never read for one
        self.assertEqual(read("dates")[0], 0)

    def test_debug_activity(self):
        c = self.c
        self.assertEqual(c.get("/api/debug/activity").status_code, 404)
        self._client.app.state.cfg.debug = True
        node = c.put("/api/drives/main/files", params={"filename": "a.bin"}, content=os.urandom(5000)).json()
        r = c.get("/api/debug/activity")
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d["active"], [])
        sends = [t for t in d["recent"] if t["op"] == "send" and t["what"]["kind"] == "chunk"]
        self.assertEqual(len(sends), 5)
        self.assertEqual(d["nodes"][node["id"]]["name"], "a.bin")
        self.assertEqual(d["total"]["sent"], 5)
        self.assertEqual(d["storage"]["chunk_size"], 1024)
        self.assertIn("states", d["jobs"]["line"])
        c.cookies.clear()
        self.assertEqual(c.get("/api/debug/activity").status_code, 401)

    def test_session_cookie_and_errors(self):
        c = self.c
        self.assertIn(COOKIE, c.cookies)
        c.cookies.clear()
        self.assertEqual(c.get("/api/vault").json(),
                         {"initialized": True, "unlocked": False, "setup_needs_admin": False})
        r = c.get("/api/drives")
        self.assertEqual((r.status_code, r.json()["locked"]), (401, "vault"))
        self.assertEqual(c.post("/api/drives", json={"name": "x"}).status_code, 401)
        self.assertEqual(c.post("/api/vault/setup", json={"password": "another-pw"}).status_code, 409)
        self.assertEqual(c.post("/api/vault/unlock", json={"password": "master-pw"}).status_code, 200)
        # A second device shares the vault, but a drive with a password must be unlocked here too.
        self.assertEqual(c.get("/api/drives").json(),
                         [{"name": "main", "protected": True, "unlocked": False, "webdav": False}])
        self.assertEqual(c.post("/api/drives/main/lock").status_code, 204)
        self.assertEqual(c.get("/api/drives/main/nodes").status_code, 401)
        self.assertEqual(c.post("/api/drives", json={"name": "main", "password": "password1"}).status_code, 409)
        self.assertEqual(c.post("/api/drives", json={"name": "two", "password": "short"}).status_code, 422)
        self.assertEqual(c.post("/api/drives", json={"name": "bad/name", "password": "password1"}).status_code, 422)
        self.assertEqual(c.post("/api/drives/nope/unlock", json={"password": "password1"}).status_code, 404)


    def test_drives_unlock_per_device(self):
        other = TestClient(self._client.app)
        self.assertEqual(other.get("/api/drives").status_code, 401)   # a password is still needed
        self.assertEqual(other.post("/api/vault/unlock", json={"password": "master-pw"}).status_code, 200)
        self.assertNotEqual(other.cookies[COOKIE], self.c.cookies[COOKIE])
        self.assertEqual(other.get("/api/drives/main/nodes").json()["locked"], "drive")
        self.assertEqual(other.post("/api/drives/main/unlock", json={"password": "password1"}).status_code, 200)
        self.assertEqual(other.get("/api/drives/main/nodes").status_code, 200)
        self.c.post("/api/drives/main/lock")                          # locks it only on that device
        self.assertEqual(self.c.get("/api/drives/main/nodes").json()["locked"], "drive")
        self.assertEqual(other.get("/api/drives/main/nodes").status_code, 200)
        other.post("/api/logout")
        self.assertEqual(self.c.get("/api/drives").json()["locked"], "vault")

    def test_upload_line_is_shared(self):
        c = self.c
        other = TestClient(self._client.app)
        other.post("/api/vault/unlock", json={"password": "master-pw"})
        item = {"id": 1, "status": "uploading", "name": "a.bin", "size": 10, "sent": 4, "stored": 0}
        r = c.post("/api/uploads/sync", json={"client": "tab-one-1", "items": [item]}).json()
        self.assertEqual(r["order"], ["tab-one-1:1"])
        r = other.post("/api/uploads/sync", json={
            "client": "tab-two-2", "items": [{**item, "status": "queued", "name": "b.bin"}],
            "cancel": ["tab-one-1:1"]}).json()
        self.assertEqual(r["order"], ["tab-one-1:1", "tab-two-2:1"])
        self.assertEqual(r["items"][0]["sent"], 4)
        since = r["rev"]
        r = c.post("/api/uploads/sync", json={"client": "tab-one-1", "epoch": r["epoch"], "since": 0}).json()
        self.assertTrue(r["items"][0]["cancel"])
        self.assertEqual(c.post("/api/uploads/leave", json={"client": "tab-one-1"}).status_code, 204)
        r = other.post("/api/uploads/sync", json={"client": "tab-two-2", "epoch": r["epoch"], "since": since}).json()
        self.assertEqual(r["order"], ["tab-two-2:1"])
        c.cookies.clear()
        self.assertEqual(c.post("/api/uploads/sync", json={"client": "tab-one-1"}).status_code, 401)

    def test_imports_from_links(self):
        c = self.c
        data = os.urandom(3000)

        def site(request):
            return httpx.Response(200, stream=httpx.ByteStream(data), headers={"Content-Disposition": 'attachment; filename="got.bin"'})
        imports = self._client.app.state.imports
        imports._client = lambda verify: httpx.AsyncClient(transport=httpx.MockTransport(site))

        r = c.post("/api/drives/main/imports", json={"text": "nothing to see"})
        self.assertEqual(r.status_code, 400)
        r = c.post("/api/drives/main/imports", json={"text": "curl -F a=b https://e.example"})
        self.assertEqual(r.json()["detail"], "curl commands that upload a form or a file can't be used")
        r = c.post("/api/drives/main/imports", json={"text": "https://e.example/x\nnot a link"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(len(r.json()["skipped"]), 1)
        job = r.json()["imports"][0]
        for _ in range(100):
            [job] = c.post("/api/uploads/sync", json={"client": "tab-one-1"}).json()["imports"]
            if job["status"] == "done":
                break
            time.sleep(0.02)
        self.assertEqual((job["status"], job["name"]), ("done", "got.bin"), job)
        self.assertEqual(c.get(f"/api/drives/main/files/{job['entry']}").content, data)
        self.assertEqual(job["mode"], "auto")
        self.assertEqual(job["using"], "stream")   # no download folder in these tests
        r = c.post(f"/api/imports/{job['id']}/mode", json={"mode": "disk"})
        self.assertEqual(r.status_code, 400)   # it finished
        self.assertEqual(c.post(f"/api/imports/{job['id']}/mode", json={"mode": "fast"}).status_code, 422)
        r = c.post(f"/api/imports/{job['id']}/link", json={"text": "https://a.example/1 https://a.example/2"})
        self.assertEqual(r.json()["detail"], "give one link or curl command")
        self.assertEqual(c.delete("/api/imports").status_code, 204)
        self.assertEqual(c.post("/api/uploads/sync", json={"client": "tab-one-1"}).json()["imports"], [])
        self.assertEqual(c.post(f"/api/imports/{job['id']}/retry").status_code, 404)

    def test_downloads_carry_on_after_a_restart(self):
        c = self.c
        self.assertEqual(c.post("/api/drives", json={"name": "open"}).status_code, 201)
        self._client.app.state.imports._client = lambda verify: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(404)))
        for drive in ("main", "open"):
            r = c.post(f"/api/drives/{drive}/imports", json={"text": f"https://e.example/{drive}"})
            self.assertEqual(r.status_code, 201, r.text)

        def listed():
            return sorted((j["drive"], j["status"]) for j in
                          c.post("/api/uploads/sync", json={"client": "tab-one-1"}).json()["imports"])
        for _ in range(100):
            if listed() == [("main", "error"), ("open", "error")]:
                break
            time.sleep(0.02)
        app = self._client.app
        self._client.__exit__(None, None, None)    # the server stops, and starts again
        self._client = TestClient(create_app(app.state.cfg))
        c = self.c = self._client.__enter__()
        self.assertEqual(c.post("/api/vault/unlock", json={"password": "master-pw"}).status_code, 200)
        self.assertEqual(listed(), [("open", "error")])   # the drive without a password opened with the vault
        self.assertEqual(c.post("/api/drives/main/unlock", json={"password": "password1"}).status_code, 200)
        self.assertEqual(listed(), [("main", "error"), ("open", "error")])

    def test_torrents_need_aria2c(self):
        c = self.c
        self.assertFalse(c.post("/api/uploads/sync", json={"client": "tab-one-1"}).json()["torrents"])
        r = c.put("/api/drives/main/torrents", params={"filename": "x.torrent"}, content=b"d4:infod...")
        self.assertEqual(r.status_code, 400)
        self.assertIn("aria2c", r.json()["detail"])
        r = c.post("/api/drives/main/imports", json={"text": "magnet:?xt=urn:btih:abc"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("aria2c", r.json()["detail"])

    def test_open_drives_and_drive_passwords(self):
        c = self.c
        r = c.post("/api/drives", json={"name": "open"})
        self.assertEqual(r.json(), {"name": "open", "protected": False, "recovery_key": None})
        c.post("/api/logout")
        c.post("/api/vault/unlock", json={"password": "master-pw"})
        self.assertEqual(c.get("/api/drives/open/nodes").status_code, 200)   # no second password

        r = c.post("/api/drives/open/password", json={"new_password": "drive-pw1"})
        recovery = r.json()["recovery_key"]
        self.assertTrue(recovery)
        self.assertEqual(c.post("/api/drives/open/lock").status_code, 204)
        self.assertEqual(c.get("/api/drives/open/nodes").json()["locked"], "drive")
        r = c.post("/api/drives/open/password", json={"current_password": "wrong-pw", "new_password": None})
        self.assertEqual(r.status_code, 401)
        r = c.post("/api/drives/open/password", json={"current_password": "drive-pw1", "new_password": None})
        self.assertEqual(r.json(), {"protected": False, "recovery_key": None})
        self.assertEqual(c.get("/api/drives/open/nodes").status_code, 200)

        self.assertEqual(c.post("/api/drives/open/delete", json={"password": "drive-pw1"}).status_code, 401)
        self.assertEqual(c.post("/api/drives/open/delete", json={"password": "master-pw"}).status_code, 204)
        self.assertEqual([d["name"] for d in c.get("/api/drives").json()], ["main"])

    def test_rename_drive(self):
        c = self.c
        data = os.urandom(3000)
        node = c.put("/api/drives/main/files", params={"filename": "a.bin"}, content=data).json()
        c.post("/api/drives", json={"name": "other"})

        self.assertEqual(c.post("/api/drives/main/rename", json={"name": "other"}).status_code, 409)
        self.assertEqual(c.post("/api/drives/main/rename", json={"name": "bad/name"}).status_code, 422)
        r = c.post("/api/drives/main/rename", json={"name": "renamed"})
        self.assertEqual(r.json(), {"name": "renamed"})
        self.assertEqual([d["name"] for d in c.get("/api/drives").json()], ["other", "renamed"])
        self.assertEqual(c.get("/api/drives/main/nodes").status_code, 404)
        # Still unlocked under the new name, and the files still decrypt.
        self.assertEqual(c.get(f"/api/drives/renamed/files/{node['id']}").content, data)

        # A drive with a password must be unlocked to be renamed; the password still works after.
        c.post("/api/drives/renamed/lock")
        self.assertEqual(c.post("/api/drives/renamed/rename", json={"name": "x"}).json()["locked"], "drive")
        self.assertEqual(c.post("/api/drives/renamed/unlock", json={"password": "password1"}).status_code, 200)
        self.assertEqual(c.post("/api/drives/other/rename", json={"name": "open one"}).status_code, 200)

    def test_resumable_upload(self):
        c = self.c
        data = os.urandom(1024 * 3 + 7)   # chunk_size is 1024 here
        r = c.post("/api/drives/main/uploads", json={"filename": "big.bin", "size": len(data)})
        self.assertEqual(r.status_code, 201, r.text)
        url = f"/api/drives/main/uploads/{r.json()['id']}"

        # The body ends early, as a dropped connection would: whole chunks are kept.
        r = c.put(url, content=data[:1500])
        self.assertEqual(r.json(), {"done": False, "size": len(data), "stored": 1024, "phase": "idle", "wait": None})
        self.assertEqual(c.get(url).json()["stored"], 1024)
        self.assertEqual(c.put(url, params={"offset": 2048}, content=data[2048:]).status_code, 409)

        r = c.put(url, params={"offset": 1024}, content=data[1024:])
        self.assertEqual(r.status_code, 201, r.text)
        entry = r.json()["entry"]
        self.assertEqual((entry["name"], entry["size"]), ("big.bin", len(data)))
        self.assertEqual(c.get(url).json(), {"done": True, "entry": entry})
        self.assertEqual(c.get(f"/api/drives/main/files/{entry['id']}").content, data)

        r = c.post("/api/drives/main/uploads", json={"filename": "big.bin", "size": 1})
        self.assertEqual(r.status_code, 409)
        nid = c.post("/api/drives/main/uploads", json={"filename": "other", "size": 5000}).json()["id"]
        self.assertEqual(c.delete(f"/api/drives/main/uploads/{nid}").status_code, 204)
        self.assertEqual(c.get(f"/api/drives/main/uploads/{nid}").status_code, 404)

    def test_unfinished_upload_is_listed_and_resumed(self):
        c = self.c
        data = os.urandom(1024 * 2 + 5)
        folder = c.post("/api/drives/main/folders", json={"name": "docs"}).json()
        start = {"filename": "a.bin", "parent_id": folder["id"], "size": len(data), "modified": 1700}
        r = c.post("/api/drives/main/uploads", json=start)
        self.assertEqual(r.json()["stored"], 0)
        nid = r.json()["id"]
        c.put(f"/api/drives/main/uploads/{nid}", content=data[:1500])   # the tab closes

        listed = c.get("/api/drives/main/uploads").json()
        self.assertEqual(listed, [{"id": nid, "name": "a.bin", "path": [{"id": folder["id"], "name": "docs"}],
                                   "size": len(data), "stored": 1024, "modified": 1700, "active": False}])

        # Not the same file: a different size or time is still a name clash.
        for change in ({"size": len(data) + 1}, {"modified": 1701}, {"modified": None}):
            self.assertEqual(c.post("/api/drives/main/uploads", json={**start, **change}).status_code, 409)

        # The same file again picks up where it stopped.
        r = c.post("/api/drives/main/uploads", json=start)
        self.assertEqual((r.status_code, r.json()["id"], r.json()["stored"]), (201, nid, 1024))
        r = c.put(f"/api/drives/main/uploads/{nid}", params={"offset": 1024}, content=data[1024:])
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(c.get(f"/api/drives/main/files/{nid}").content, data)
        self.assertEqual(c.get("/api/drives/main/uploads").json(), [])

    def test_create_folder_exist_ok(self):
        c = self.c
        first = c.post("/api/drives/main/folders", json={"name": "docs"}).json()
        self.assertEqual(c.post("/api/drives/main/folders", json={"name": "docs"}).status_code, 409)
        again = c.post("/api/drives/main/folders", json={"name": "docs", "exist_ok": True})
        self.assertEqual((again.status_code, again.json()["id"]), (201, first["id"]))
        c.put("/api/drives/main/files", params={"filename": "f"}, content=b"x")
        r = c.post("/api/drives/main/folders", json={"name": "f", "exist_ok": True})
        self.assertEqual(r.status_code, 409)

    def test_master_password_change_and_recovery(self):
        c = self.c
        r = c.post("/api/vault/password", json={"current_password": "master-pw", "new_password": "master-pw2"})
        self.assertEqual(r.status_code, 204)
        c.post("/api/logout")
        self.assertEqual(c.post("/api/vault/unlock", json={"password": "master-pw"}).status_code, 401)
        r = c.post("/api/vault/recover", json={"recovery_key": "AAAA", "new_password": "master-pw3"})
        self.assertEqual(r.status_code, 401)
        r = c.post("/api/vault/recover", json={"recovery_key": self.master_recovery, "new_password": "master-pw3"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c.post("/api/drives/main/unlock", json={"password": "password1"}).status_code, 200)

    def test_bulk_move_and_delete(self):
        c = self.c
        dest = c.post("/api/drives/main/folders", json={"name": "dest"}).json()["id"]
        ids = [c.put("/api/drives/main/files", params={"filename": f"f{i}"}, content=b"x" * 3000).json()["id"]
               for i in range(3)]
        r = c.post("/api/drives/main/nodes/move", json={"ids": ids[:2], "parent_id": dest})
        self.assertEqual(r.status_code, 204)
        names = lambda parent=None: [e["name"] for e in c.get(
            "/api/drives/main/nodes", params={"parent": parent} if parent else {}).json()["entries"]]
        self.assertEqual(names(dest), ["f0", "f1"])
        r = c.post("/api/drives/main/nodes/move", json={"ids": [dest], "parent_id": dest})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(c.post("/api/drives/main/nodes/delete", json={"ids": [dest, ids[2]]}).status_code, 204)
        self.assertEqual(names(), [])
        self.assertEqual(c.post("/api/drives/main/nodes/delete", json={"ids": []}).status_code, 422)

    def test_trash(self):
        c = self.c
        names = lambda parent=None: [e["name"] for e in c.get(
            "/api/drives/main/nodes", params={"parent": parent} if parent else {}).json()["entries"]]
        trash = lambda: c.get("/api/drives/main/trash").json()["entries"]
        docs = c.post("/api/drives/main/folders", json={"name": "docs"}).json()["id"]
        a = c.put("/api/drives/main/files", params={"filename": "a.txt", "parent": docs}, content=b"a" * 3000).json()["id"]
        b = c.put("/api/drives/main/files", params={"filename": "b.txt"}, content=b"b").json()["id"]

        self.assertEqual(c.post("/api/drives/main/nodes/trash", json={"ids": [a, b]}).status_code, 204)
        self.assertEqual((names(), names(docs)), (["docs"], []))
        self.assertEqual(c.get("/api/drives/main/search", params={"q": "txt"}).json()["total"], 0)
        self.assertEqual(c.post("/api/drives/main/sizes", json={"ids": [docs]}).json()["files"], 0)
        items = trash()
        self.assertEqual({e["name"] for e in items}, {"a.txt", "b.txt"})
        self.assertEqual(next(e for e in items if e["id"] == a)["path"], [{"id": docs, "name": "docs"}])
        self.assertIsNotNone(items[0]["expires_at"])
        pages = [c.get("/api/drives/main/trash", params={"limit": 1, "offset": n}).json() for n in range(3)]
        self.assertEqual([p["total"] for p in pages], [2, 2, 2])
        self.assertEqual([p["entries"] for p in pages], [items[:1], items[1:], []])

        # Its name is free meanwhile; restoring then picks another.
        c.put("/api/drives/main/files", params={"filename": "b.txt"}, content=b"new")
        # A file whose folder went to the trash comes back at the top.
        c.post("/api/drives/main/nodes/trash", json={"ids": [docs]})
        self.assertEqual(c.post("/api/drives/main/trash/restore", json={"ids": [a, b]}).status_code, 204)
        self.assertEqual(sorted(names()), ["a.txt", "b (2).txt", "b.txt"])
        self.assertEqual(c.get(f"/api/drives/main/files/{a}").content, b"a" * 3000)
        self.assertEqual([e["id"] for e in trash()], [docs])

        self.assertEqual(c.post("/api/drives/main/trash/empty").status_code, 204)
        self.assertEqual(trash(), [])
        self.assertEqual(c.get("/api/drives/main/nodes", params={"parent": docs}).status_code, 404)
        # Deleting for good skips the trash.
        c.post("/api/drives/main/nodes/delete", json={"ids": [a]})
        self.assertEqual((sorted(names()), trash()), (["b (2).txt", "b.txt"], []))

    def test_stars(self):
        c = self.c
        starred = lambda: c.get("/api/drives/main/starred").json()["entries"]
        docs = c.post("/api/drives/main/folders", json={"name": "docs"}).json()["id"]
        a = c.put("/api/drives/main/files", params={"filename": "a.txt", "parent": docs}, content=b"a").json()["id"]
        b = c.put("/api/drives/main/files", params={"filename": "b.txt"}, content=b"b").json()["id"]
        self.assertEqual(starred(), [])

        self.assertEqual(c.post("/api/drives/main/nodes/star", json={"ids": [a, docs]}).status_code, 204)
        items = starred()
        self.assertEqual({e["id"] for e in items}, {a, docs})
        self.assertEqual(next(e for e in items if e["id"] == a)["path"], [{"id": docs, "name": "docs"}])
        self.assertTrue(all(e["starred"] for e in items))
        # Listings and search say which are starred.
        top = {e["id"]: e["starred"] for e in c.get("/api/drives/main/nodes").json()["entries"]}
        self.assertEqual(top, {docs: True, b: False})
        hit = c.get("/api/drives/main/search", params={"q": "a.txt"}).json()["results"][0]
        self.assertTrue(hit["starred"])
        # Starring again keeps the first time.
        at = next(e for e in items if e["id"] == a)["starred_at"]
        c.post("/api/drives/main/nodes/star", json={"ids": [a]})
        self.assertEqual(next(e for e in starred() if e["id"] == a)["starred_at"], at)

        # Hidden while its folder is in the trash, back when restored.
        c.post("/api/drives/main/nodes/trash", json={"ids": [docs]})
        self.assertEqual(starred(), [])
        c.post("/api/drives/main/trash/restore", json={"ids": [docs]})
        self.assertEqual(len(starred()), 2)

        self.assertEqual(c.post("/api/drives/main/nodes/star", json={"ids": [docs], "starred": False}).status_code, 204)
        self.assertEqual([e["id"] for e in starred()], [a])
        # Deleting the file takes its star with it.
        c.post("/api/drives/main/nodes/delete", json={"ids": [docs]})
        self.assertEqual(starred(), [])
        self.assertIsNone(c.app.state.store.conn.execute("SELECT 1 FROM node_stars").fetchone())
        self.assertEqual(c.post("/api/drives/main/nodes/star", json={"ids": ["nope"]}).status_code, 404)

    def test_bulk_rename(self):
        c = self.c
        ids = [c.put("/api/drives/main/files", params={"filename": f"f{i}"}, content=b"x").json()["id"]
               for i in range(2)]
        names = lambda: [e["name"] for e in c.get("/api/drives/main/nodes").json()["entries"]]
        r = c.post("/api/drives/main/nodes/rename",
                   json={"items": [{"id": ids[0], "name": "f1"}, {"id": ids[1], "name": "f0"}]})
        self.assertEqual(r.status_code, 204)
        self.assertEqual({e["id"]: e["name"] for e in c.get("/api/drives/main/nodes").json()["entries"]},
                         {ids[0]: "f1", ids[1]: "f0"})
        r = c.post("/api/drives/main/nodes/rename",
                   json={"items": [{"id": ids[0], "name": "g"}, {"id": ids[1], "name": "g"}]})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(sorted(names()), ["f0", "f1"])
        self.assertEqual(c.post("/api/drives/main/nodes/rename", json={"items": []}).status_code, 422)

    def test_thumbnails(self):
        c = self.c
        buf = BytesIO()
        Image.new("RGB", (900, 600), (10, 120, 90)).save(buf, "JPEG")
        photo = c.put("/api/drives/main/files", params={"filename": "p.jpg"}, content=buf.getvalue()).json()
        self.assertTrue(photo["thumb"])   # made as it was uploaded, though in several chunks
        self.assertEqual(c.delete(f"/api/drives/main/files/{photo['id']}/thumbnail").status_code, 204)
        self.assertFalse(c.get("/api/drives/main/nodes").json()["entries"][0]["thumb"])
        r = c.get(f"/api/drives/main/files/{photo['id']}/thumbnail")   # made again when asked for
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/webp"))
        self.assertTrue(c.get("/api/drives/main/nodes").json()["entries"][0]["thumb"])

        video = c.put("/api/drives/main/files", params={"filename": "v.mp4"}, content=b"\0" * 2000).json()
        url = f"/api/drives/main/files/{video['id']}/thumbnail"
        self.assertEqual(c.get(url).status_code, 404)
        self.assertEqual(c.put(url, content=b"<svg/>").status_code, 400)
        self.assertEqual(c.put(url, content=buf.getvalue()).status_code, 204)
        self.assertEqual(c.get(url).status_code, 200)
        self.assertEqual(c.put(url, content=b"x" * (4 * 1024 * 1024 + 1)).status_code, 413)
        self.assertEqual(c.delete(url).status_code, 204)          # to make a new one
        self.assertEqual(c.get(url).status_code, 404)
        self.assertFalse(c.get("/api/drives/main/nodes").json()["entries"][1]["thumb"])

    def test_thumbnails_that_cant_be_made_are_marked(self):
        c = self.c

        def entry(node):
            return next(e for e in c.get("/api/drives/main/nodes").json()["entries"] if e["id"] == node["id"])

        def url(node):
            return f"/api/drives/main/files/{node['id']}/thumbnail"
        # An image, by the server.
        photo = c.put("/api/drives/main/files", params={"filename": "p.jpg"}, content=b"not a photo").json()
        self.assertEqual(c.get(url(photo)).status_code, 404)
        self.assertTrue(entry(photo)["thumb_failed"])
        self.assertEqual(c.delete(url(photo)).status_code, 204)   # to try again
        self.assertFalse(entry(photo)["thumb_failed"])
        self.assertEqual(c.get(url(photo)).status_code, 404)
        self.assertTrue(entry(photo)["thumb_failed"])

        # Anything else, by the browser.
        pdf = c.put("/api/drives/main/files", params={"filename": "a.pdf"}, content=b"not a pdf").json()
        self.assertFalse(entry(pdf)["thumb_failed"])
        self.assertEqual(c.post(url(pdf) + "/failed").status_code, 204)
        self.assertTrue(entry(pdf)["thumb_failed"])
        picture = BytesIO()
        Image.new("RGB", (90, 60)).save(picture, "PNG")
        self.assertEqual(c.put(url(pdf), content=picture.getvalue()).status_code, 204)
        self.assertEqual(c.post(url(pdf) + "/failed").status_code, 204)   # it has one: nothing to mark
        self.assertEqual((entry(pdf)["thumb"], entry(pdf)["thumb_failed"]), (True, False))
        self.assertEqual(c.post("/api/drives/main/files/nope/thumbnail/failed").status_code, 404)

    def test_sheets(self):
        c = self.c
        sheet = BytesIO()
        Image.new("RGB", (960, 540), (30, 60, 90)).save(sheet, "PNG")
        video = c.put("/api/drives/main/files", params={"filename": "v.mp4"}, content=b"\0" * 2000).json()
        self.assertFalse(video["sheet"])
        base = f"/api/drives/main/files/{video['id']}/sheets"
        self.assertEqual(c.get(f"{base}/0/0").status_code, 404)
        self.assertEqual(c.put(f"{base}/0/0", content=b"<svg/>").status_code, 400)
        big = BytesIO()
        Image.new("RGB", (1100, 300)).save(big, "PNG")
        self.assertEqual(c.put(f"{base}/0/0", content=big.getvalue()).status_code, 400)   # never scaled
        self.assertEqual(c.put(f"{base}/8/0", content=sheet.getvalue()).status_code, 422)
        for level, part in ((0, 0), (1, 0), (2, 1)):
            self.assertEqual(c.put(f"{base}/{level}/{part}", content=sheet.getvalue()).status_code, 204)
        r = c.get(f"{base}/2/1")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/webp"))
        self.assertEqual(Image.open(BytesIO(r.content)).size, (960, 540))
        self.assertTrue(c.get("/api/drives/main/nodes").json()["entries"][0]["sheet"])

        layout = {"base": 16, "levels": 2, "span": 61.5, "w": 240, "h": 135}
        r = c.put(f"/api/drives/main/files/{video['id']}/info", json={"duration": 61.5, "sheets": layout})
        self.assertEqual(r.json()["sheets"], layout)
        r = c.put(f"/api/drives/main/files/{video['id']}/info", json={"sheets": {**layout, "w": 300}})
        self.assertEqual(r.status_code, 422)   # four to a row must fit a sheet
        r = c.put(f"/api/drives/main/files/{video['id']}/info", json={"sheets": {**layout, "keyframes": True}})
        self.assertEqual(r.json()["sheets"], {**layout, "keyframes": True})   # made at keyframes

        # Sent to Telegram with the thumbnails, and back from there once the cache is gone.
        store = self._client.app.state.store
        self._client.portal.call(store.flush_thumbnails)
        for name in os.listdir(store.thumb_dir):
            os.remove(os.path.join(store.thumb_dir, name))
        self.assertEqual(c.get(f"{base}/1/0").status_code, 200)
        self.assertTrue(c.get("/api/drives/main/nodes").json()["entries"][0]["sheet"])

        self.assertEqual(c.delete(base).status_code, 204)
        self.assertEqual(c.get(f"{base}/0/0").status_code, 404)
        self.assertFalse(c.get("/api/drives/main/nodes").json()["entries"][0]["sheet"])
        info = c.get(f"/api/drives/main/files/{video['id']}/info").json()
        self.assertEqual(info, {"duration": 61.5, "dated": 1})

        # Deleting the file takes its sheets with it.
        self.assertEqual(c.put(f"{base}/0/0", content=sheet.getvalue()).status_code, 204)
        self._client.portal.call(store.flush_thumbnails)
        self.assertEqual(c.delete(f"/api/drives/main/nodes/{video['id']}").status_code, 204)
        self.assertEqual(store.conn.execute("SELECT COUNT(*) FROM sheets").fetchone()[0], 0)
        self.assertEqual([n for n in os.listdir(store.thumb_dir) if ".s" in n], [])

    @unittest.skipUnless(thumbs.HEIF, "pillow-heif is not installed")
    def test_heic_preview_and_thumbnail(self):
        c = self.c
        buf = BytesIO()
        exif = Image.Exif()
        exif[0x0110] = "iPhone 15"
        Image.new("RGB", (640, 480), (200, 40, 40)).save(buf, "HEIF", exif=exif.tobytes())
        photo = c.put("/api/drives/main/files", params={"filename": "IMG_1.HEIC"}, content=buf.getvalue()).json()
        r = c.get(f"/api/drives/main/files/{photo['id']}/preview")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/jpeg"))
        with Image.open(BytesIO(r.content)) as im:
            self.assertEqual((im.format, im.size), ("JPEG", (640, 480)))
        info = c.get(f"/api/drives/main/files/{photo['id']}/info").json()
        self.assertEqual((info["width"], info["height"], info["camera"]), (640, 480, "iPhone 15"))
        r = c.get(f"/api/drives/main/files/{photo['id']}/thumbnail")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/webp"))
        plain = c.put("/api/drives/main/files", params={"filename": "a.jpg"}, content=b"x").json()
        self.assertEqual(c.get(f"/api/drives/main/files/{plain['id']}/preview").status_code, 400)
        fake = c.put("/api/drives/main/files", params={"filename": "b.heic"}, content=b"not an image").json()
        self.assertEqual(c.get(f"/api/drives/main/files/{fake['id']}/preview").status_code, 400)

    def test_fetch_ahead(self):
        c = self.c
        f = c.put("/api/drives/main/files", params={"filename": "s.mp3"}, content=b"x" * 3000).json()
        url = f"/api/drives/main/files/{f['id']}/ahead"
        self.assertEqual(c.post(url).status_code, 204)
        self.assertEqual(c.post(url, params={"length": 1000}).status_code, 204)
        self.assertEqual(c.post(url, params={"length": 0}).status_code, 422)
        self.assertEqual(c.post("/api/drives/main/files/nope/ahead").status_code, 404)
        self.assertEqual(c.get(f"/api/drives/main/files/{f['id']}").content, b"x" * 3000)
        state = c.post(f"/api/drives/main/files/{f['id']}/cache").json()
        self.assertEqual(state["size"], 3000)
        self.assertIn(c.get(f"/api/drives/main/files/{f['id']}/cache").json()["cached"], ([], [[0, 3000]]))
        folder = c.post("/api/drives/main/folders", json={"name": "F"}).json()["id"]
        self.assertEqual(c.post(f"/api/drives/main/files/{folder}/cache").status_code, 400)

    def test_file_info(self):
        c = self.c
        f = c.put("/api/drives/main/files", params={"filename": "v.mp4"}, content=b"\0" * 100).json()
        url = f"/api/drives/main/files/{f['id']}/info"
        self.assertEqual(c.get(url).json(), {"dated": 1})   # read for a date on the way in
        size = {"width": 1920, "height": 1080, "dated": 1}
        self.assertEqual(c.put(url, json={"width": 1920, "height": 1080}).json(), size)
        self.assertEqual(c.put(url, json={"duration": 12.5}).json(), {**size, "duration": 12.5})
        self.assertEqual(c.put(url, json={"secret": 1}).status_code, 422)
        self.assertEqual(c.put(url, json={"taken": "yesterday"}).status_code, 422)
        folder = c.post("/api/drives/main/folders", json={"name": "F"}).json()["id"]
        self.assertEqual(c.get(f"/api/drives/main/files/{folder}/info").status_code, 400)

    def test_song_info(self):
        c = self.c
        f = c.put("/api/drives/main/files", params={"filename": "s.mp3"}, content=b"\0" * 100).json()
        url = f"/api/drives/main/files/{f['id']}/info"
        song = {"title": "Song", "artist": "Band", "album": "Record", "album_artist": "Band",
                "track": "3/12", "disc": "1", "year": 2019, "genre": "Rock"}
        song["tags"] = 1   # read for tags on the way in
        self.assertEqual(c.put(url, json={k: v for k, v in song.items() if k != "tags"}).json(), song)
        self.assertEqual(c.put(url, json={"duration": 200.5}).json(), {**song, "duration": 200.5})
        other = c.put("/api/drives/main/files", params={"filename": "t.mp3"}, content=b"\0").json()["id"]
        folder = c.post("/api/drives/main/folders", json={"name": "F"}).json()["id"]
        r = c.post("/api/drives/main/files/info", json={"ids": [f["id"], other, folder, "gone"]})
        self.assertEqual(r.json(), {f["id"]: {**song, "duration": 200.5}, other: {"tags": 1}})
        self.assertEqual(c.post("/api/drives/main/files/info", json={"ids": []}).status_code, 422)
        for bad in ({"title": "x" * 201}, {"track": "three"}, {"disc": "1/2/3"}, {"year": 0}, {"year": 10000}):
            self.assertEqual(c.put(url, json=bad).status_code, 422, bad)

    def test_tree(self):
        c = self.c
        top = c.post("/api/drives/main/folders", json={"name": "Music"}).json()["id"]
        sub = c.post("/api/drives/main/folders", json={"name": "Album", "parent_id": top}).json()["id"]
        c.post("/api/drives/main/folders", json={"name": "Empty", "parent_id": sub})
        a = c.put("/api/drives/main/files", params={"filename": "a.mp3", "parent": top}, content=b"a").json()["id"]
        b = c.put("/api/drives/main/files", params={"filename": "b.mp3", "parent": sub}, content=b"b").json()["id"]
        out = c.put("/api/drives/main/files", params={"filename": "c.mp3"}, content=b"c").json()["id"]
        ids = lambda r: sorted(e["id"] for e in r.json()["entries"])
        self.assertEqual(ids(c.get("/api/drives/main/tree", params={"parent": top})), sorted([a, b]))
        self.assertEqual(ids(c.get("/api/drives/main/tree")), sorted([a, b, out]))
        self.assertEqual(c.get("/api/drives/main/tree", params={"parent": a}).status_code, 400)

    def test_search(self):
        c = self.c
        folder = c.post("/api/drives/main/folders", json={"name": "Trips"}).json()["id"]
        c.put("/api/drives/main/files", params={"filename": "beach.jpg", "parent": folder}, content=b"x")
        r = c.get("/api/drives/main/search", params={"q": "BEA"}).json()
        self.assertEqual(r["total"], 1)
        self.assertEqual((r["results"][0]["name"], r["results"][0]["path"]), ("beach.jpg", [{"id": folder, "name": "Trips"}]))
        for fuzzy, total in (("false", 0), ("true", 1)):
            r = c.get("/api/drives/main/search", params={"q": "baech", "fuzzy": fuzzy})
            self.assertEqual(r.json()["total"], total)
        empty = c.post("/api/drives/main/folders", json={"name": "Empty"}).json()["id"]
        for parent, total in ((folder, 1), (empty, 0)):
            r = c.get("/api/drives/main/search", params={"q": "beach", "parent": parent})
            self.assertEqual(r.json()["total"], total)
        for q, total in (("beach", 0), ("trips", 1)):
            r = c.get("/api/drives/main/search", params={"q": q, "folders": "true"})
            self.assertEqual(r.json()["total"], total)
        self.assertEqual(c.get("/api/drives/main/search", params={"q": "b", "parent": "gone"}).status_code, 404)
        self.assertEqual(c.get("/api/drives/main/search", params={"q": "x" * 201}).status_code, 422)
        c.post("/api/drives/main/lock")
        self.assertEqual(c.get("/api/drives/main/search", params={"q": "b"}).status_code, 401)

    def _zip(self, ids, **body):
        r = self.c.post("/api/drives/main/zips", json={"ids": ids, **body})
        self.assertEqual(r.status_code, 201, r.text)
        r = self.c.get(r.json()["url"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(int(r.headers["content-length"]), len(r.content))
        zf = zipfile.ZipFile(BytesIO(r.content))
        self.assertIsNone(zf.testzip())
        return r, zf

    def test_zip_download(self):
        c = self.c
        trip = c.post("/api/drives/main/folders", json={"name": "Trip"}).json()["id"]
        sub = c.post("/api/drives/main/folders", json={"name": "Día 1", "parent_id": trip}).json()["id"]
        c.post("/api/drives/main/folders", json={"name": "empty", "parent_id": trip})
        a, b = os.urandom(5000), os.urandom(1024)
        fa = c.put("/api/drives/main/files", params={"filename": "a.bin", "parent": sub}, content=a).json()["id"]
        c.put("/api/drives/main/files", params={"filename": "b.txt", "parent": trip}, content=b)
        c.put(f"/api/drives/main/files/{fa}/info", json={"modified": 1700000000})

        r, zf = self._zip([trip])
        self.assertIn("filename*=UTF-8''Trip.zip", r.headers["content-disposition"])
        self.assertEqual(zf.namelist(), ["Trip/", "Trip/Día 1/", "Trip/Día 1/a.bin", "Trip/empty/", "Trip/b.txt"])
        self.assertEqual(zf.read("Trip/Día 1/a.bin"), a)
        self.assertEqual(zf.read("Trip/b.txt"), b)
        self.assertEqual(zf.getinfo("Trip/Día 1/a.bin").date_time,
                         time.localtime(1700000000)[:6])

        # Several items; a name used twice gets a number.
        other = c.post("/api/drives/main/folders", json={"name": "other"}).json()["id"]
        dup = c.put("/api/drives/main/files", params={"filename": "b.txt", "parent": other}, content=b"!").json()["id"]
        top = c.put("/api/drives/main/files", params={"filename": "b.txt"}, content=b"?").json()["id"]
        r, zf = self._zip([top, dup, sub], name="picked")
        self.assertIn("picked.zip", r.headers["content-disposition"])
        self.assertEqual(zf.namelist(), ["b.txt", "b (2).txt", "Día 1/", "Día 1/a.bin"])
        self.assertEqual((zf.read("b.txt"), zf.read("b (2).txt")), (b"?", b"!"))

        # ZIP64 sizes, offsets and entry counts, with the limits lowered.
        with mock.patch.object(zipstream, "BIG_SIZE", 2000), mock.patch.object(zipstream, "MANY", 3):
            _, zf = self._zip([trip])
            self.assertEqual(zf.read("Trip/Día 1/a.bin"), a)
            self.assertEqual(zf.read("Trip/b.txt"), b)

        self.assertEqual(c.post("/api/drives/main/zips", json={"ids": ["nope"]}).status_code, 404)
        self.assertEqual(c.get("/api/drives/main/zips/nope").status_code, 404)
        c.post("/api/drives/main/lock")
        self.assertEqual(c.post("/api/drives/main/zips", json={"ids": [trip]}).status_code, 401)


class SharedChannelApiTest(unittest.TestCase):
    """Another server stores a snapshot: shown in /api/snapshot, and taken
    at the next startup when nothing here is unsaved."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local",
            bot_token=None, chat_id=None, local_dir=os.path.join(self.tmp.name, "blobs"),
            backup_passphrase=None, chunk_size=1024, backup_debounce=0.05,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def start(self):
        client = TestClient(create_app(self.cfg))
        return client, client.__enter__()

    def other_server_adds(self, drive: str):
        """What a second server on the channel does: start from its snapshot, change, store."""
        import asyncio

        from app import db
        from app.storage import Storage, restore_database
        from app.transport.local import LocalTransport

        async def run():
            transport = LocalTransport(self.cfg.local_dir)
            path = os.path.join(self.tmp.name, "other.db")
            await restore_database(transport, path, overwrite=True, snapshot_mark=path + ".snapshot-id")
            store = Storage(db.connect(path), transport, chunk_size=1024, snapshot_mark=path + ".snapshot-id")
            vault = await store.unlock_vault("master-pw")
            await store.create_drive(vault, drive, None)
            await store.backup()
            store.conn.close()
        asyncio.run(run())

    def wait_for_snapshot(self):
        from app.storage import read_snapshot_mark
        for _ in range(200):
            sid, unsaved = read_snapshot_mark(self.cfg.snapshot_mark)
            if sid and not unsaved:
                return
            time.sleep(0.02)
        self.fail("no snapshot stored")

    def test_conflict_shown_then_restored_at_startup(self):
        client, c = self.start()
        self.assertEqual(c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        self.assertEqual(c.post("/api/drives", json={"name": "main", "password": None}).status_code, 201)
        self.wait_for_snapshot()
        self.assertEqual(c.get("/api/snapshot").json(),
                         {"conflict": False, "unsaved": False, "mine": None, "pinned": None})

        self.other_server_adds("other")
        client.app.state.snapshot_checked = -1e9          # past the cached check
        status = c.get("/api/snapshot").json()
        self.assertTrue(status["conflict"])
        self.assertFalse(status["unsaved"])
        client.__exit__(None, None, None)                 # nothing to save: no snapshot on the way out

        client, c = self.start()                          # takes the other server's snapshot
        try:
            self.assertEqual(c.post("/api/vault/unlock", json={"password": "master-pw"}).status_code, 200)
            self.assertEqual(sorted(d["name"] for d in c.get("/api/drives").json()), ["main", "other"])
            self.assertFalse(c.get("/api/snapshot").json()["conflict"])
        finally:
            client.__exit__(None, None, None)

    def test_unsaved_changes_are_not_restored_over(self):
        client, c = self.start()
        c.post("/api/vault/setup", json={"password": "master-pw"})
        self.wait_for_snapshot()
        self.other_server_adds("other")
        client.app.state.backup.debounce = 3600           # this change stays unsaved
        self.assertEqual(c.post("/api/drives", json={"name": "mine", "password": None}).status_code, 201)
        self.assertTrue(c.get("/api/snapshot").json()["unsaved"])
        client.__exit__(None, None, None)                 # its last snapshot is refused

        client, c = self.start()
        try:
            c.post("/api/vault/unlock", json={"password": "master-pw"})
            self.assertEqual([d["name"] for d in c.get("/api/drives").json()], ["mine"])
            client.app.state.snapshot_checked = -1e9
            self.assertEqual(c.get("/api/snapshot").json()["conflict"], True)
        finally:
            client.__exit__(None, None, None)


class SetupTest(unittest.TestCase):
    def test_first_run_needs_the_admin_password_when_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(
                db_path=os.path.join(tmp, "t.db"), transport="local", bot_token=None, chat_id=None,
                local_dir=os.path.join(tmp, "blobs"), backup_passphrase=None, chunk_size=1024,
                backup_debounce=0.05, admin_password="admin-secret", thumb_dir=os.path.join(tmp, "thumbs"),
            )
            with TestClient(create_app(cfg)) as c:
                self.assertEqual(c.get("/api/vault").json(),
                                 {"initialized": False, "unlocked": False, "setup_needs_admin": True})
                self.assertEqual(c.post("/api/vault/unlock", json={"password": "x"}).status_code, 409)
                self.assertEqual(c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 403)
                r = c.post("/api/vault/setup", json={"password": "master-pw", "admin_password": "admin-secret"})
                self.assertEqual(r.status_code, 201)
                self.assertEqual(c.get("/api/drives").json(), [])


class StaticUiTest(unittest.TestCase):
    def test_serves_the_ui_and_falls_back_to_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            ui = os.path.join(tmp, "ui")
            os.makedirs(os.path.join(ui, "assets"))
            for name, body in (("index.html", "<html>app</html>"), ("favicon.svg", "<svg/>"),
                               ("assets/index-abc.js", "js")):
                with open(os.path.join(ui, name), "w") as f:
                    f.write(body)
            with open(os.path.join(tmp, "secret.txt"), "w") as f:
                f.write("secret")
            cfg = Config(
                db_path=os.path.join(tmp, "t.db"), transport="local", bot_token=None, chat_id=None,
                local_dir=os.path.join(tmp, "blobs"), backup_passphrase=None, chunk_size=1024,
                thumb_dir=os.path.join(tmp, "thumbs"), static_dir=ui,
            )
            with TestClient(create_app(cfg)) as c:
                r = c.get("/")
                self.assertEqual(r.text, "<html>app</html>")
                self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
                # The viewer shows a PDF it has fetched from a blob: URL.
                self.assertIn("frame-src 'self' blob:", r.headers["content-security-policy"])
                self.assertEqual(c.get("/d/Photos/abc123").text, "<html>app</html>")
                self.assertEqual(c.head("/d/Photos/abc123").status_code, 200)
                r = c.get("/assets/index-abc.js")
                self.assertEqual((r.text, r.headers["cache-control"]), ("js", "public, max-age=31536000, immutable"))
                self.assertEqual(c.get("/favicon.svg").text, "<svg/>")
                self.assertEqual(c.get("/%2e%2e/secret.txt").text, "<html>app</html>")
                self.assertEqual(c.get("/api/health").json(), {"ok": True})
                r = c.get("/api/nope")
                self.assertEqual((r.status_code, r.json()), (404, {"detail": "not found"}))


if __name__ == "__main__":
    unittest.main()
