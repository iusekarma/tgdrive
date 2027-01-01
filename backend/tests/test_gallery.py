"""The gallery and albums, through the API."""
import asyncio
import io
import os
import struct
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    raise unittest.SkipTest("fastapi not installed")

from app import passing, photodates, thumbs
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
            thumb_dir=os.path.join(self.tmp.name, "thumbs"),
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

    def test_dates_that_cant_be_true(self):
        fine = {"modified": 1_600_000_000}
        for taken in ("4501-01-01 00:00:00", "1601-01-01 00:00:00", "1904-01-01 00:00:00", "1970-01-01 00:00:00",
                      time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 3 * 86400))):
            node = self.upload(f"junk {taken[:10]}.jpg", info={"taken": taken, **fine})
            entry = next(e for e in self.gallery()["entries"] if e["id"] == node)
            self.assertEqual((entry["source"], entry["at"]), ("added", entry["created_at"]), taken)
            info = self.c.get(f"{DRIVE}/files/{node}/info").json()
            self.assertNotIn("taken", info)
            # Other details saved later don't bring another date back.
            self.c.put(f"{DRIVE}/files/{node}/info", json={"width": 10})
            self.assertEqual(self.source(node), "added")
            # Nor does it count as not read yet.
            self.assertEqual(self.gallery()["undated"], 0)
            # A true date read later is used.
            self.c.put(f"{DRIVE}/files/{node}/info", json={"taken": "1965-06-01 12:00:00"})
            self.assertEqual(self.source(node), "taken")
        late = self.upload("late.jpg", info={"modified": 80_000_000_000})
        self.assertEqual(self.source(late), "added")
        # A camera some hours ahead of the server's time zone is right.
        ahead = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 12 * 3600))
        self.assertEqual(self.source(self.upload("ahead.jpg", info={"taken": ahead})), "taken")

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
        # A hidden folder in the trash drops out of the list, and out of what is
        # sent back to change it, but is hidden still once restored.
        other = self.c.post(f"{DRIVE}/folders", json={"name": "Other"}).json()["id"]
        self.c.post(f"{DRIVE}/nodes/trash", json={"ids": [shots]})
        self.assertEqual(self.c.get(f"{DRIVE}/gallery/hidden").json(), {"folders": []})
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [other]})
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": []})
        self.c.post(f"{DRIVE}/trash/restore", json={"ids": [shots]})
        self.assertEqual([f["id"] for f in self.c.get(f"{DRIVE}/gallery/hidden").json()["folders"]], [shots])
        # A hidden folder deleted drops out of the list.
        self.c.post(f"{DRIVE}/nodes/delete", json={"ids": [shots]})
        self.assertEqual(self.c.get(f"{DRIVE}/gallery/hidden").json(), {"folders": []})

    def test_inside_a_folder(self):
        """All there is to a drive in Gallery, of one folder: photos, folders and albums, at any depth."""
        trip = self.c.post(f"{DRIVE}/folders", json={"name": "Trip"}).json()["id"]
        day = self.c.post(f"{DRIVE}/folders", json={"name": "Day one", "parent_id": trip}).json()["id"]
        night = self.c.post(f"{DRIVE}/folders", json={"name": "Night", "parent_id": day}).json()["id"]
        out = self.upload("out trip.jpg", info={"taken": "2024-05-01 10:00:00"})
        in_ = self.upload("in.jpg", trip, {"taken": "2024-04-01 10:00:00"})
        noon = self.upload("noon.jpg", day, {"taken": "2024-03-01 10:00:00"})
        late = self.upload("late.jpg", night, {"taken": "2024-02-01 10:00:00"})
        ids = lambda **q: [e["id"] for e in self.gallery(**q)["entries"]]
        self.assertEqual((ids(within=trip), ids(within=day), ids(folder=trip)), ([in_, noon, late], [noon, late], [in_]))
        # A folder's name finds what is in it, but not the name of the one everything is in.
        self.assertEqual((ids(within=trip, q="day"), ids(within=trip, q="trip"), ids(q="trip")), ([noon, late], [], [out, in_, noon, late]))

        folders = lambda **q: [(f["id"], f["count"]) for f in self.c.get(f"{DRIVE}/gallery/folders", params=q).json()["folders"]]
        self.assertEqual((folders(within=trip), folders(within=night)), ([(day, 1), (night, 1)], []))
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [day]})
        self.assertEqual(folders(within=trip), [(day, 1), (night, 1)])

        make = lambda name, *files: self.c.post(f"{DRIVE}/albums", json={"name": name, "ids": files}).json()["id"]
        best, away = make("Best", out, noon, late), make("Away", out)
        self.c.patch(f"{DRIVE}/albums/{best}", json={"cover_id": out})
        albums = lambda **q: {a["id"]: (a["count"], a["cover"]) for a in self.c.get(f"{DRIVE}/albums", params=q).json()["albums"]}
        self.assertEqual(albums(), {best: (3, out), away: (1, out)})
        self.assertEqual((albums(within=trip), albums(within=night)), ({best: (2, noon)}, {best: (1, late)}))
        self.assertEqual(ids(album=best, within=night), [late])
        for path in ("gallery/folders", "albums"):
            self.assertEqual(self.c.get(f"{DRIVE}/{path}", params={"within": "nope"}).status_code, 404)

    def test_feed(self):
        trip = self.c.post(f"{DRIVE}/folders", json={"name": "Trip"}).json()["id"]
        shots = self.c.post(f"{DRIVE}/folders", json={"name": "Shots", "parent_id": trip}).json()["id"]
        hidden = self.c.post(f"{DRIVE}/folders", json={"name": "Hidden"}).json()["id"]
        photo = self.upload("a.jpg", trip)
        upright = self.upload("up.mp4", trip, {"duration": 20, "width": 1080, "height": 1920})
        wide = self.upload("wide.mp4", None, {"duration": 30, "width": 1920, "height": 1080})
        long = self.upload("long.mp4", shots, {"duration": 3600, "width": 720, "height": 1280})
        unknown = self.upload("unknown.mp4", None)
        secret = self.upload("secret.jpg", hidden)
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [hidden]})
        url = f"{DRIVE}/gallery/feed"

        def feed(seed=1, **settings):
            if settings:
                r = self.c.put(f"{url}/settings", json=settings)
                self.assertEqual(r.status_code, 200, r.text)
            r = self.c.get(url, params={"seed": seed, "limit": 200})
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()

        r = self.c.get(f"{url}/settings").json()
        self.assertEqual(r, {"enabled": False, "photos": True, "videos": True, "vertical_only": False,
                             "max_length": None, "include": [], "exclude": [], "count": 5, "unread": 1})
        everything = {photo, upright, wide, long, unknown}
        self.assertEqual({e["id"] for e in feed()["entries"]}, everything)   # the hidden folder left out
        # The same seed, the same order, page after page; another, another order.
        orders = {tuple(e["id"] for e in feed(seed)["entries"]) for seed in range(20)}
        self.assertGreater(len(orders), 1)
        paged = [e["id"] for o in (0, 2, 4) for e in self.c.get(url, params={"seed": 7, "offset": o, "limit": 2}).json()["entries"]]
        self.assertEqual(paged, [e["id"] for e in feed(7)["entries"]])
        self.assertEqual(next(e for e in feed()["entries"] if e["id"] == upright)["height"], 1920)

        self.assertEqual({e["id"] for e in feed(photos=False)["entries"]}, {upright, wide, long, unknown})
        # Unknown sizes and lengths are left out when they matter.
        self.assertEqual({e["id"] for e in feed(vertical_only=True)["entries"]}, {upright, long})
        self.assertEqual({e["id"] for e in feed(max_length=60)["entries"]}, {upright})
        # Those two read the videos not read yet: here, one that isn't an MP4 at all.
        end = time.monotonic() + 10
        while (job := self._client.app.state.lengths.status(next(iter(self._client.app.state.lengths.jobs.values())).drive))["state"] != "done" and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual((job["done"], job["failed"]), (0, 1))
        self.assertEqual(feed(max_length=None, vertical_only=False, photos=True)["total"], 5)
        # Settings not given stay as they are.
        self.assertTrue(self.c.put(f"{url}/settings", json={"enabled": True}).json()["photos"])

        self.assertEqual({e["id"] for e in feed(include=[trip])["entries"]}, {photo, upright, long})
        self.assertEqual({e["id"] for e in feed(exclude=[shots])["entries"]}, {photo, upright})
        # One in both is only excluded; a hidden folder shows when chosen.
        r = self.c.put(f"{url}/settings", json={"include": [trip, hidden], "exclude": [trip]}).json()
        self.assertEqual((r["include"], r["exclude"]), ([hidden], [trip]))
        self.assertEqual({e["id"] for e in feed()["entries"]}, {secret})
        # A folder's own feed: all in it, at any depth, whatever the folders chosen; what shows, as set.
        own = lambda folder: {e["id"] for e in self.c.get(url, params={"seed": 1, "folder": folder}).json()["entries"]}
        self.assertEqual(own(trip), {photo, upright, long})
        self.assertEqual(own(shots), {long})
        self.c.put(f"{url}/settings", json={"vertical_only": True, "max_length": 60})
        self.assertEqual(own(trip), {photo, upright})
        self.c.put(f"{url}/settings", json={"vertical_only": False, "max_length": None})
        self.assertEqual(own("root"), {photo, upright, wide, long, unknown, secret})
        self.assertEqual(self.c.get(url, params={"seed": 1, "folder": photo}).status_code, 400)
        # A person's own feed: what they are in, from the timeline or one folder, whatever the folders chosen.
        people = self._client.app.state.faces.people
        with mock.patch.object(people, "files_of", return_value={photo, wide, long, secret}):
            theirs = lambda **p: {e["id"] for e in self.c.get(url, params={"seed": 1, "person": "p", **p}).json()["entries"]}
            self.assertEqual(theirs(), {photo, wide, long})   # the hidden folder left out
            self.assertEqual(theirs(folder=trip), {photo, long})
            self.assertEqual(theirs(folder=hidden), {secret})
        self.assertEqual(self.c.put(f"{url}/settings", json={"include": [photo]}).status_code, 400)
        # A folder deleted drops out of the settings.
        self.c.post(f"{DRIVE}/nodes/delete", json={"ids": [hidden]})
        r = self.c.get(f"{url}/settings").json()
        self.assertEqual((r["include"], r["exclude"]), ([], [trip]))
        # Changing the feed leaves the hidden folders as they were, and the other way round.
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [shots]})
        self.assertEqual(self.c.get(f"{url}/settings").json()["exclude"], [trip])
        self.assertEqual([f["id"] for f in self.c.get(f"{DRIVE}/gallery/hidden").json()["folders"]], [shots])

    def test_feed_in_order(self):
        def folder(name, parent=None):
            return self.c.post(f"{DRIVE}/folders", json={"name": name, "parent_id": parent}).json()["id"]

        b = folder("b")
        a10, a2 = folder("A10"), folder("a2")
        deep = folder("deep", a2)
        names = {}
        for name, parent, day in (("z.jpg", None, 1), ("img10.jpg", a2, 6), ("IMG2.jpg", a2, 5), ("c.jpg", deep, 2),
                                  ("d.jpg", a10, 4), ("e.jpg", b, 3)):
            names[self.upload(name, parent, {"taken": f"2024-01-0{day} 10:00:00"})] = name[:-4]
        url = f"{DRIVE}/gallery/feed"

        def feed(**params):
            r = self.c.get(url, params=params)
            self.assertEqual(r.status_code, 200, r.text)
            return " ".join(names[e["id"]] for e in r.json()["entries"])

        self.assertEqual(feed(order="name"), "c d e IMG2 img10 z")
        self.assertEqual(feed(order="name", desc=True), "z img10 IMG2 e d c")
        self.assertEqual(feed(order="date"), "z c e d IMG2 img10")
        self.assertEqual(feed(order="date", desc=True, offset=1, limit=2), "IMG2 d")
        # Folder by folder: a folder's own first, then those in it, by name.
        self.assertEqual(feed(order="name", by_folder=True), "z IMG2 img10 c d e")
        self.assertEqual(feed(order="date", desc=True, by_folder=True), "z img10 IMG2 c d e")
        self.assertEqual(feed(order="name", desc=True, by_folder=True), "z e d img10 IMG2 c")
        self.assertEqual(feed(order="name", by_folder=True, folder=a2), "IMG2 img10 c")
        self.assertEqual(self.c.get(url, params={"order": "best"}).status_code, 422)
        # A rename shows at once.
        self.c.patch(f"{DRIVE}/nodes/{b}", json={"name": "a1"})
        self.assertEqual(feed(order="name", by_folder=True), "z e IMG2 img10 c d")

        # What is starred, and in starred folders, hidden or not, whatever folders the settings choose.
        self.assertEqual(feed(starred=True), "")
        z = next(i for i, n in names.items() if n == "z")
        self.c.post(f"{DRIVE}/nodes/star", json={"ids": [a2, z]})
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [a2]})
        self.c.put(f"{url}/settings", json={"include": [a10]})
        self.assertEqual(feed(starred=True, order="name"), "c IMG2 img10 z")
        self.assertEqual(feed(starred=True, order="name", folder=deep), "c")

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

    def test_search(self):
        trip = self.c.post(f"{DRIVE}/folders", json={"name": "Italy Trip"}).json()["id"]
        day = self.c.post(f"{DRIVE}/folders", json={"name": "Rome", "parent_id": trip}).json()["id"]
        hid = self.c.post(f"{DRIVE}/folders", json={"name": "Hidden"}).json()["id"]
        beach = self.upload("Beach_01.jpg", day, {"taken": "2024-03-01 10:00:00"})
        clip = self.upload("clip.mp4", day, {"taken": "2024-02-01 10:00:00"})
        loose = self.upload("beach.png", None, {"taken": "2024-01-01 10:00:00"})
        secret = self.upload("beach secret.jpg", hid, {"taken": "2023-12-01 10:00:00"})
        self.upload("beach.txt")
        self.c.put(f"{DRIVE}/gallery/hidden", json={"ids": [hid]})

        def found(q, **params):
            return [e["id"] for e in self.gallery(q=q, **params)["entries"]]

        # Any case, by date; hidden folders and other files stay out.
        self.assertEqual(found("BEACH"), [beach, loose])
        self.assertEqual(found("beach", order="oldest"), [loose, beach])
        # The names of the folders above count too, and the words can be spread over them.
        self.assertEqual(found("italy"), [beach, clip])
        self.assertEqual(found("rome beach trip"), [beach])
        self.assertEqual(found("italy", kind="video"), [clip])
        self.assertEqual(found("nowhere"), [])
        # Loosely when asked: typos and letters left out, in folders' names too.
        self.assertEqual(found("itlay beahc"), [])
        self.assertEqual(found("itlay beahc", fuzzy="true"), [beach])
        self.assertEqual(found("bch", fuzzy="true"), [beach, loose])
        self.assertEqual(found("  ", fuzzy="true"), [beach, clip, loose])
        self.assertEqual(found("  "), [beach, clip, loose])
        # Inside a folder only the files' own names do.
        self.assertEqual(found("rome", folder=day), [])
        self.assertEqual(found("clip", folder=day), [clip])
        self.assertEqual(found("beach", folder=hid), [secret])
        # In an album, with counts and pages of what matches.
        album = self.c.post(f"{DRIVE}/albums", json={"name": "A", "ids": [beach, clip, secret]}).json()["id"]
        self.assertEqual(found("beach", album=album), [beach, secret])
        page = self.gallery(q="beach", limit=1)
        self.assertEqual((page["total"], len(page["entries"])), (2, 1))
        self.assertEqual(page["months"], [{"month": "2024-03", "count": 1}, {"month": "2024-01", "count": 1}])
        # What is in the trash is left out.
        self.c.post(f"{DRIVE}/nodes/trash", json={"ids": [trip]})
        self.assertEqual(found("beach"), [loose])

    def no_passing(self):
        """Leaves dates to the job, as for files from before they were read on the way in."""
        self._client.app.state.store.watch = lambda name: None

    def test_dates_are_read_as_files_pass_through(self):
        photo = _photo()
        self.assertLess(len(photo), 1024)   # one chunk here
        jpg = self.upload("cam.jpg", data=photo)
        mp4 = self.upload("clip.mp4", data=_mp4(created=1_700_000_000))   # its moov is chunks in
        bare = self.upload("bare.mp4", data=_mp4(created=0))
        junk = self.upload("junk.mov", data=os.urandom(3000))
        # Resumable, cut off mid-chunk and gone on with.
        data = _mp4(created=1_600_000_000)
        up = self.c.post(f"{DRIVE}/uploads", json={"filename": "b.mp4", "size": len(data)}).json()["id"]
        stored = self.c.put(f"{DRIVE}/uploads/{up}", content=data[:2500]).json()["stored"]
        self.assertEqual(stored, 2048)
        r = self.c.put(f"{DRIVE}/uploads/{up}", params={"offset": stored}, content=data[stored:])
        self.assertEqual(r.status_code, 201, r.text)
        dav = self.c.post(f"{DRIVE}/webdav", json={"password": "master-pw", "read_only": False}).json()["password"]
        for _ in range(2):   # new, then replaced through a temporary name
            self.c.put("/dav/main/dav.mp4", content=_mp4(created=1_500_000_000), auth=("x", dav))

        got = {e["name"]: (e["source"], e["at"]) for e in self.gallery()["entries"]}
        self.assertEqual(got["cam.jpg"], ("taken", 1680674828))
        self.assertEqual(got["clip.mp4"], ("taken", 1_700_000_000))
        self.assertEqual(got["b.mp4"], ("taken", 1_600_000_000))
        self.assertEqual(got["dav.mp4"], ("taken", 1_500_000_000))
        self.assertEqual((got["bare.mp4"][0], got["junk.mov"][0]), ("added", "added"))
        self.assertEqual(self.c.get(f"{DRIVE}/files/{jpg}/info").json()["camera"], "Pixel 9")
        # All settled without the job, and what was stored is what was sent.
        self.assertEqual(self.c.get(f"{DRIVE}/gallery/dates").json(), {"job": None, "undated": 0})
        self.assertEqual(self._client.app.state.dates._waiting, {})
        self.assertEqual(self.c.get(f"{DRIVE}/files/{up}").content, data)

    def test_passing_date_is_the_same_however_it_is_cut(self):
        data = _mp4(created=1_700_000_000)

        async def read(size, skip=0):
            reader = passing.PassingVideo()
            for start in range(skip, len(data), size):
                reader.feed(start, data[start:start + size], start + size >= len(data))
                reader.feed(start, data[start:start + size], start + size >= len(data))   # sent again
            learned = await reader.result()
            return learned and learned.info
        for size in (1, 7, 16, 100, 5023, 10_000):
            self.assertEqual(asyncio.run(read(size)), {"taken": "2023-11-14 22:13:20", "dated": 1}, size)
        self.assertIsNone(asyncio.run(read(100, skip=100)))   # its start went by before a restart

    def test_thumbnails_are_made_as_photos_pass_through(self):
        store = self._client.app.state.store
        jpg = self.upload("cam.jpg", data=_photo())
        bad = self.upload("bad.png", data=b"not a png")
        entries = {e["id"]: e for e in self.gallery()["entries"]}
        self.assertTrue(entries[jpg]["thumb"])
        self.assertFalse(entries[bad]["thumb"])

        def fetched(*a, **kw):
            raise AssertionError("the file was read back")
        with mock.patch.object(store, "download", fetched):
            r = self.c.get(f"{DRIVE}/files/{jpg}/thumbnail")
            self.assertEqual(Image.open(io.BytesIO(r.content)).size, (64, 48))
            self.assertEqual(self.c.get(f"{DRIVE}/files/{bad}/thumbnail").status_code, 404)

    def test_a_thumbnail_that_cant_be_saved_does_not_fail_the_upload(self):
        store = self._client.app.state.store
        with mock.patch.object(store, "_write_thumb", side_effect=OSError("disk full")):
            jpg = self.upload("cam.jpg", data=_photo())
        self.assertEqual(self.c.get(f"{DRIVE}/files/{jpg}").content, _photo())
        self.assertEqual(self.source(jpg), "taken")

    def test_a_photo_with_no_date_in_its_first_chunk_is_left_to_the_job(self):
        noise = Image.frombytes("RGB", (64, 64), os.urandom(64 * 64 * 3))
        buf = io.BytesIO()
        noise.save(buf, "PNG")
        with mock.patch.object(passing, "UPLOADS_KEPT", 2048):   # no room to keep it whole
            png = self.upload("big.png", data=buf.getvalue())
        self.assertIn(png, self._client.app.state.dates._waiting)

    def test_photos_of_several_chunks_get_thumbnails_as_they_pass_through(self):
        buf = io.BytesIO()
        Image.frombytes("RGB", (64, 64), os.urandom(64 * 64 * 3)).save(buf, "PNG")
        data = buf.getvalue()
        self.assertGreater(len(data), 5 * 1024)   # chunks are 1 KB here
        whole = self.upload("whole.png", data=data)
        up = self.c.post(f"{DRIVE}/uploads", json={"filename": "cut.png", "size": len(data)}).json()["id"]
        stored = self.c.put(f"{DRIVE}/uploads/{up}", content=data[:2500]).json()["stored"]
        r = self.c.put(f"{DRIVE}/uploads/{up}", params={"offset": stored}, content=data[stored:])
        self.assertEqual(r.status_code, 201, r.text)
        with mock.patch.object(thumbs, "SOURCE_MAX", 2048):
            large = self.upload("large.png", data=data)
        entries = {e["id"]: e for e in self.gallery()["entries"]}
        self.assertEqual([bool(entries[i]["thumb"]) for i in (whole, up, large)], [True, True, False])
        self.assertNotIn(whole, self._client.app.state.dates._waiting)
        self.assertEqual(self.c.get(f"{DRIVE}/files/{up}").content, data)

    def test_uploading_photos_share_the_room_there_is(self):
        store = self._client.app.state.store
        buf = io.BytesIO()
        Image.frombytes("RGB", (64, 64), os.urandom(64 * 64 * 3)).save(buf, "PNG")
        data = buf.getvalue()
        half = len(data) // 2 + 1   # two of them are too much

        async def go():
            a, b = passing.watcher(store, "a.png"), passing.watcher(store, "b.png")
            for reader in (a, b):
                reader.feed(0, data[:half], False)
            self.assertEqual((a.holds, b.holds), (half, 0))   # no room for the second
            for reader in (a, b):
                reader.feed(half, data[half:], True)
            first, second = await a.result(), await b.result()
            self.assertIsNotNone(first.thumb)
            self.assertIsNone(second.thumb)
            self.assertEqual(a.holds, 0)   # given back
            c = passing.watcher(store, "c.png")
            c.feed(0, data[:half], False)
            self.assertEqual(c.holds, half)
        with mock.patch.object(passing, "UPLOADS_KEPT", len(data)):
            asyncio.run(go())

    def test_reading_dates(self):
        self.no_passing()
        jpg = self.upload("cam.jpg", data=_photo())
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

    def until(self, check):
        for _ in range(100):
            if check():
                return
            time.sleep(0.05)
        self.fail("timed out")

    def source(self, node_id):
        return {e["id"]: e["source"] for e in self.gallery()["entries"]}[node_id]

    def test_dates_are_read_after_an_upload(self):
        self.no_passing()
        with mock.patch.object(photodates, "AFTER_UPLOAD", 0.05):
            clip = self.upload("clip.mp4", data=_mp4(created=1_700_000_000))
            self.until(lambda: self.source(clip) == "taken")
            # The browser's upload route, and a file with no date in it.
            data = _mp4(created=0)
            up = self.c.post(f"{DRIVE}/uploads", json={"filename": "b.mp4", "size": len(data)}).json()["id"]
            self.assertEqual(self.c.put(f"{DRIVE}/uploads/{up}", content=data).status_code, 201)
            self.until(lambda: self.c.get(f"{DRIVE}/gallery/dates").json()["undated"] == 0)
            self.assertEqual(self.source(up), "added")

    def test_dates_are_read_after_webdav_and_imports(self):
        self.no_passing()
        dav = self.c.post(f"{DRIVE}/webdav", json={"password": "master-pw", "read_only": False}).json()["password"]
        with mock.patch.object(photodates, "AFTER_UPLOAD", 0.05):
            r = self.c.put("/dav/main/dav.mp4", content=_mp4(created=1_700_000_000), auth=("x", dav))
            self.assertEqual(r.status_code, 201, r.text)
            self.until(lambda: [e["source"] for e in self.gallery()["entries"]] == ["taken"])
        # An import is told of by on_done, on the server's loop, and isn't waited for.
        node = self.upload("fetched.mp4", data=_mp4(created=1_600_000_000))
        state = self._client.app.state

        async def done():
            drive = state.dates.jobs[next(iter(state.dates.jobs))].drive
            state.imports.on_done(drive, state.store.stat(drive, node))
        self._client.portal.call(done)
        self.until(lambda: self.source(node) == "taken")

    def test_a_date_the_browser_sent_is_not_read_again(self):
        self.no_passing()
        with mock.patch.object(photodates, "AFTER_UPLOAD", 0.3):
            self.upload("cam.jpg", info={"taken": "2019-07-04 21:30:00"})
            gone = self.upload("gone.jpg")
            self.c.request("POST", f"{DRIVE}/nodes/delete", json={"ids": [gone]})
            self.upload("notes.txt")
            time.sleep(0.6)
        self.assertIsNone(self.c.get(f"{DRIVE}/gallery/dates").json()["job"])

    def test_stopping_dates_forgets_what_is_waiting(self):
        self.no_passing()
        self.upload("a.mp4", data=_mp4(created=1_700_000_000))
        dates = self._client.app.state.dates
        self.assertEqual(len(dates._waiting), 1)
        self.c.delete(f"{DRIVE}/gallery/dates")
        self.assertEqual(len(dates._waiting), 0)


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", 8 + len(body)) + kind + body


def _photo() -> bytes:
    exif = Image.Exif()
    exif[0x0110] = "Pixel 9"
    exif.get_ifd(0x8769)[0x9003] = "2023:04:05 06:07:08"
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (10, 120, 200)).save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def _mp4(created: int) -> bytes:
    """ftyp, a big mdat, then moov with an mvhd: the layout of a camera's file."""
    mvhd = _box(b"mvhd", bytes(4) + struct.pack(">II", created + 2_082_844_800, created + 2_082_844_800) + bytes(88))
    return _box(b"ftyp", b"isom" + bytes(4)) + _box(b"mdat", os.urandom(5000)) + _box(b"moov", mvhd)
