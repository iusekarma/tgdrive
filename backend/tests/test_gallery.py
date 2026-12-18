"""The gallery and albums, through the API."""
import os
import tempfile
import unittest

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
