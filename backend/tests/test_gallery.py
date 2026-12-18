"""The gallery and albums, through the API."""
import io
import os
import struct
import tempfile
import time
import unittest

from PIL import Image

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    raise unittest.SkipTest("fastapi not installed")

from app.config import Config
from app.server import create_app

DRIVE = "/api/drives/main"


class GalleryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local",
            bot_token=None, chat_id=None, local_dir=os.path.join(self.tmp.name, "blobs"),
            backup_passphrase=None, chunk_size=1024, backup_debounce=0.05,
        )
        self._client = TestClient(create_app(cfg))
        self.c = self._client.__enter__()
        self.assertEqual(self.c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        self.assertEqual(self.c.post("/api/drives", json={"name": "main"}).status_code, 201)

    def tearDown(self):
        self._client.__exit__(None, None, None)
        self.tmp.cleanup()

    def upload(self, name, parent=None, info=None, data=b"x"):
        params = {"filename": name, **({"parent": parent} if parent else {})}
        node = self.c.put(f"{DRIVE}/files", params=params, content=data).json()
        if info:
            r = self.c.put(f"{DRIVE}/files/{node['id']}/info", json=info)
            self.assertEqual(r.status_code, 200, r.text)
        return node["id"]

    def gallery(self, **params):
        r = self.c.get(f"{DRIVE}/gallery", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_gallery_order_and_filters(self):
        trip = self.c.post(f"{DRIVE}/folders", json={"name": "Trip"}).json()["id"]
        old = self.upload("old.jpg", trip, {"taken": "2019-07-04 21:30:00"})
        mod = self.upload("mod.png", None, {"modified": 1_600_000_000})   # Sept 2020
        new = self.upload("clip.mp4", trip)                                # added now
        self.upload("notes.txt")
        self.upload("song.mp3")

        g = self.gallery()
        self.assertEqual([e["id"] for e in g["entries"]], [new, mod, old])
        self.assertEqual(g["total"], 3)
        self.assertEqual([e["source"] for e in g["entries"]], ["added", "modified", "taken"])
        first = g["entries"][-1]
        # The camera's own time, as if UTC.
        self.assertEqual((first["media"], first["at"], first["local"]), ("image", 1562275800, True))
        self.assertEqual(first["path"], [{"id": trip, "name": "Trip"}])
        self.assertEqual([m["month"] for m in g["months"]][1:], ["2020-09", "2019-07"])

        oldest = self.gallery(order="oldest")
        self.assertEqual([e["id"] for e in oldest["entries"]], [old, mod, new])
        self.assertEqual([m["month"] for m in oldest["months"]][:2], ["2019-07", "2020-09"])
        self.assertEqual([e["id"] for e in self.gallery(order="oldest", offset=1, limit=1)["entries"]], [mod])
        self.assertEqual(self.c.get(f"{DRIVE}/gallery", params={"order": "up"}).status_code, 422)

        self.assertEqual([e["id"] for e in self.gallery(kind="video")["entries"]], [new])
        self.assertEqual([e["id"] for e in self.gallery(folder=trip)["entries"]], [new, old])
        page = self.gallery(offset=1, limit=1)
        self.assertEqual(([e["id"] for e in page["entries"]], page["total"], page["months"]), ([mod], 3, None))

        # The trash hides a file, and everything under a folder.
        self.c.post(f"{DRIVE}/nodes/trash", json={"ids": [trip]})
        self.assertEqual([e["id"] for e in self.gallery()["entries"]], [mod])
        self.c.post(f"{DRIVE}/trash/restore", json={"ids": [trip]})
        # A rename shows at once.
        self.c.patch(f"{DRIVE}/nodes/{mod}", json={"name": "renamed.png"})
        self.assertIn("renamed.png", [e["name"] for e in self.gallery()["entries"]])

    def test_albums(self):
        a = self.upload("a.jpg", info={"taken": "2021-01-01 10:00:00"})
        b = self.upload("b.jpg", info={"taken": "2022-01-01 10:00:00"})
        txt = self.upload("c.txt")
        self.assertEqual(self.c.get(f"{DRIVE}/albums").json(), {"albums": []})

        r = self.c.post(f"{DRIVE}/albums", json={"name": " Holidays ", "ids": [a, txt]})
        self.assertEqual(r.status_code, 201, r.text)
        album = r.json()
        self.assertEqual((album["name"], album["count"], album["added"], album["cover"]), ("Holidays", 1, 1, a))
        aid = album["id"]
        # The name is sealed.
        row = self._client.app.state.store.conn.execute("SELECT name_enc FROM albums").fetchone()
        self.assertNotIn(b"Holidays", row["name_enc"])

        r = self.c.post(f"{DRIVE}/albums/{aid}/add", json={"ids": [a, b]})
        self.assertEqual((r.json()["added"], r.json()["count"], r.json()["cover"]), (1, 2, b))
        self.assertEqual([e["id"] for e in self.gallery(album=aid)["entries"]], [b, a])

        r = self.c.patch(f"{DRIVE}/albums/{aid}", json={"name": "Trips", "cover_id": a})
        self.assertEqual((r.json()["name"], r.json()["cover"]), ("Trips", a))
        self.assertEqual(self.c.patch(f"{DRIVE}/albums/{aid}", json={"cover_id": txt}).status_code, 400)
        r = self.c.post(f"{DRIVE}/albums/{aid}/remove", json={"ids": [a]})
        self.assertEqual((r.json()["count"], r.json()["cover"]), (1, b))

        # In the trash it isn't counted; deleted, it leaves the album.
        self.c.post(f"{DRIVE}/nodes/trash", json={"ids": [b]})
        self.assertEqual(self.c.get(f"{DRIVE}/albums/{aid}").json()["count"], 0)
        self.c.post(f"{DRIVE}/trash/restore", json={"ids": [b]})
        self.assertEqual(self.c.get(f"{DRIVE}/albums/{aid}").json()["count"], 1)
        self.c.post(f"{DRIVE}/nodes/delete", json={"ids": [b]})
        conn = self._client.app.state.store.conn
        self.assertIsNone(conn.execute("SELECT 1 FROM album_items").fetchone())

        self.assertEqual(self.c.delete(f"{DRIVE}/albums/{aid}").status_code, 204)
        self.assertEqual(self.c.get(f"{DRIVE}/albums/{aid}").status_code, 404)
        self.assertEqual(self.c.get(f"{DRIVE}/gallery", params={"album": aid}).status_code, 404)
        self.assertEqual([e["id"] for e in self.gallery()["entries"]], [a])   # the files stay

    def test_hidden_folders_and_folder_list(self):
        shots = self.c.post(f"{DRIVE}/folders", json={"name": "Screenshots"}).json()["id"]
        deep = self.c.post(f"{DRIVE}/folders", json={"name": "2024", "parent_id": shots}).json()["id"]
        top = self.upload("top.jpg", info={"taken": "2024-05-01 10:00:00"})
        shot = self.upload("s.png", shots, {"taken": "2024-06-01 10:00:00"})
        old = self.upload("old.png", deep, {"taken": "2024-01-01 10:00:00"})

        folders = self.c.get(f"{DRIVE}/gallery/folders").json()["folders"]
        self.assertEqual([(f["id"], f["name"], f["count"], f["cover"]) for f in folders],
                         [(shots, "Screenshots", 1, shot), ("root", "main", 1, top), (deep, "2024", 1, old)])
        self.assertEqual(folders[2]["path"], [{"id": shots, "name": "Screenshots"}])
        # A folder's page has only what is right in it.
        self.assertEqual([e["id"] for e in self.gallery(folder=shots)["entries"]], [shot])
        self.assertEqual([e["id"] for e in self.gallery(folder="root")["entries"]], [top])

        album = self.c.post(f"{DRIVE}/albums", json={"name": "Keep", "ids": [old]}).json()["id"]
        r = self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [shots]})
        self.assertEqual(r.json()["folders"], [{"id": shots, "name": "Screenshots", "path": []}])
        # Hidden from the timeline, at any depth; still in albums and on its own page.
        self.assertEqual([e["id"] for e in self.gallery()["entries"]], [top])
        self.assertEqual([e["id"] for e in self.gallery(album=album)["entries"]], [old])
        self.assertEqual([e["id"] for e in self.gallery(folder=deep)["entries"]], [old])
        self.assertTrue(all(f["hidden"] for f in self.c.get(f"{DRIVE}/gallery/folders").json()["folders"]
                            if f["id"] != "root"))
        self.assertEqual(self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [top]}).status_code, 400)
        # A hidden folder deleted drops out of the list.
        self.c.post(f"{DRIVE}/nodes/delete", json={"ids": [shots]})
        self.assertEqual(self.c.get(f"{DRIVE}/gallery/hidden").json(), {"folders": []})

    def test_starred_filter(self):
        trip = self.c.post(f"{DRIVE}/folders", json={"name": "Trip"}).json()["id"]
        day = self.c.post(f"{DRIVE}/folders", json={"name": "Day 1", "parent_id": trip}).json()["id"]
        hid = self.c.post(f"{DRIVE}/folders", json={"name": "Hidden"}).json()["id"]
        deep = self.upload("deep.jpg", day, {"taken": "2024-03-01 10:00:00"})
        loose = self.upload("loose.jpg", None, {"taken": "2024-02-01 10:00:00"})
        self.upload("other.jpg", None, {"taken": "2024-01-01 10:00:00"})
        secret = self.upload("secret.jpg", hid, {"taken": "2023-12-01 10:00:00"})
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [hid]})
        self.assertEqual(self.gallery(starred="true")["total"], 0)

        # A starred file, everything in a starred folder at any depth, and a
        # starred file in a hidden folder: a star is chosen, as an album is.
        self.c.post(f"{DRIVE}/nodes/star", json={"ids": [trip, loose, secret]})
        self.assertEqual([e["id"] for e in self.gallery(starred="true")["entries"]], [deep, loose, secret])
        self.assertEqual([e["id"] for e in self.gallery(starred="true", folder="root")["entries"]], [loose])
        self.assertEqual(self.gallery(starred="true", kind="video")["total"], 0)
        self.c.post(f"{DRIVE}/nodes/star", json={"ids": [trip], "starred": False})
        self.assertEqual([e["id"] for e in self.gallery(starred="true")["entries"]], [loose, secret])

    def test_reading_dates(self):
        exif = Image.Exif()
        exif[0x0110] = "Pixel 9"
        exif.get_ifd(0x8769)[0x9003] = "2023:04:05 06:07:08"
        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (10, 120, 200)).save(buf, "JPEG", exif=exif)
        jpg = self.upload("cam.jpg", data=buf.getvalue())
        buf = io.BytesIO()
        Image.new("RGB", (32, 32)).save(buf, "PNG")
        png = self.upload("plain.png", data=buf.getvalue())
        mp4 = self.upload("clip.mp4", data=_mp4(created=1_700_000_000))
        self.upload("notes.txt")
        self.assertEqual(self.gallery()["undated"], 3)

        r = self.c.post(f"{DRIVE}/gallery/dates", json={})
        self.assertEqual(r.json()["added"], 3)
        for _ in range(100):
            job = self.c.get(f"{DRIVE}/gallery/dates").json()["job"]
            if job["state"] == "done":
                break
            time.sleep(0.05)
        self.assertEqual((job["done"], job["failed"]), (3, 0))

        got = {e["id"]: e for e in self.gallery()["entries"]}
        self.assertEqual((got[jpg]["source"], got[jpg]["at"]), ("taken", 1680674828))
        self.assertEqual((got[mp4]["source"], got[mp4]["at"]), ("taken", 1_700_000_000))
        self.assertEqual(got[png]["source"], "added")
        self.assertEqual(self.c.get(f"{DRIVE}/files/{jpg}/info").json()["camera"], "Pixel 9")
        # Read once: nothing is left to read, the PNG included.
        self.assertEqual(self.gallery()["undated"], 0)
        self.assertEqual(self.c.post(f"{DRIVE}/gallery/dates", json={}).json()["added"], 0)
        tasks = self.c.get("/api/tasks").json()
        self.assertNotIn("dates", [t["kind"] for t in tasks.get("tasks", [])])


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", 8 + len(body)) + kind + body


def _mp4(created: int) -> bytes:
    """ftyp, a big mdat, then moov with an mvhd: the layout of a camera's file."""
    mvhd = _box(b"mvhd", bytes(4) + struct.pack(">II", created + 2_082_844_800, created + 2_082_844_800) + bytes(88))
    return _box(b"ftyp", b"isom" + bytes(4)) + _box(b"mdat", os.urandom(5000)) + _box(b"moov", mvhd)
