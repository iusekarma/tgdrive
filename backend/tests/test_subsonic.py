"""The Subsonic API at /rest: signing in with API keys and the password,
browsing, streaming, scrobbling, stars, playlists and the play queue. End to
end through FastAPI's TestClient on the local transport."""
import os
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

try:
    from fastapi.testclient import TestClient
except ImportError:
    raise unittest.SkipTest("fastapi is not installed")

from app import crypto
from app.config import Config
from app.music import access
from app.server import create_app

from .test_music import mp3, png

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only

NS = "{http://subsonic.org/restapi}"


class SubsonicTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(
            db_path=os.path.join(self.tmp.name, "db", "t.db"), transport="local",
            bot_token=None, chat_id=None, local_dir=os.path.join(self.tmp.name, "blobs"),
            backup_passphrase=None, chunk_size=4096, backup_debounce=0.05,
            thumb_dir=os.path.join(self.tmp.name, "thumbs"),
        )
        self._client = TestClient(create_app(cfg))
        self.c = self._client.__enter__()
        self.assertEqual(self.c.post("/api/vault/setup", json={"password": "master-pw"}).status_code, 201)
        self.assertEqual(self.c.post("/api/drives", json={"name": "main"}).status_code, 201)

    def tearDown(self):
        self._client.__exit__(None, None, None)
        self.tmp.cleanup()

    # helpers

    def put(self, name, data, parent=None):
        r = self.c.put("/api/drives/main/files",
                       params={"filename": name, **({"parent": parent} if parent else {})}, content=data)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def folder(self, name, parent=None):
        r = self.c.post("/api/drives/main/folders", json={"name": name, "parent_id": parent})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def scan(self):
        r = self.c.post("/api/drives/main/music/scan", json={})
        self.assertEqual(r.status_code, 200, r.text)
        for _ in range(200):
            job = self.c.get("/api/drives/main/music").json()["scan"]
            if job and job["state"] == "done":
                return
            time.sleep(0.02)
        self.fail("the tag scan never finished")

    def make_library(self):
        """Two albums by one artist, one with a cover, in Music/, plus a
        file that isn't music."""
        music = self.folder("Music")
        rock = self.folder("Rock", music)
        self.s1 = self.put("01.mp3", mp3(title="One", artist="Band", album="First", track=1, year=2001,
                                         genre="Rock", cover=png()), rock)
        self.s2 = self.put("02.mp3", mp3(title="Two", artist="Band; Guest", album="First", track=2,
                                         year=2001, genre="Rock"), rock)
        self.s3 = self.put("03.mp3", mp3(title="Three", artist="Band", album="Second", year=2005,
                                         genre="Pop"), music)
        self.put("notes.txt", b"not a song", music)
        self.music, self.rock = music, rock
        r = self.c.put("/api/drives/main/music", json={"folders": [music], "min_size": 0})
        self.assertEqual(r.status_code, 200, r.text)
        self.scan()

    def new_key(self, name="phone"):
        r = self.c.post("/api/drives/main/music/access/keys", json={"name": name, "password": "master-pw"})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def rest(self, method, key=None, f="json", **params):
        auth = {"apiKey": key} if key else {}
        r = self.c.get(f"/rest/{method}", params={"f": f, "c": "Tests", "v": "1.16.1", **auth, **params})
        self.assertEqual(r.status_code, 200, r.text)
        if f != "json":
            return r
        return r.json()["subsonic-response"]

    def ok(self, method, key=None, **params):
        body = self.rest(method, key, **params)
        self.assertEqual(body["status"], "ok", body)
        return body

    def error(self, method, key=None, **params):
        body = self.rest(method, key, **params)
        self.assertEqual(body["status"], "failed", body)
        return body["error"]["code"]

    # signing in

    def test_api_keys(self):
        self.make_library()
        made = self.new_key("Namida on phone")
        key = made["secret"]
        self.assertTrue(key.startswith("ts") and len(key) == access.KEY_LEN)
        body = self.ok("ping", key)
        self.assertEqual(body["version"], "1.16.1")
        self.assertTrue(body["openSubsonic"])
        # The key opens the drive by itself, while the web UI is locked.
        self.c.post("/api/logout")
        self.ok("ping", key)
        # Legacy sign-in with the key as the password, plain or encoded.
        self.ok("ping", u="main", p=key)
        self.ok("ping", u="main", p="enc:" + key.encode().hex())
        self.assertEqual(self.error("ping", u="other", p=key), 40)
        # Wrong ones.
        self.assertEqual(self.error("ping", key[:-1] + ("a" if key[-1] != "a" else "b")), 44)
        self.assertEqual(self.error("ping", "nonsense"), 44)
        self.assertEqual(self.error("ping"), 10)
        self.assertEqual(self.error("ping", u="main", t="abc", s="salt"), 42)
        self.assertEqual(self.error("ping", key, u="main", p=key), 43)
        # Extensions need no sign-in.
        exts = self.rest("getOpenSubsonicExtensions")["openSubsonicExtensions"]
        self.assertIn("apiKeyAuthentication", [e["name"] for e in exts])

    def test_managing_keys(self):
        self.make_library()
        r = self.c.post("/api/drives/main/music/access/keys", json={"name": "x", "password": "wrong-pw"})
        self.assertEqual(r.status_code, 401)
        made = self.new_key("phone")
        listed = self.c.get("/api/drives/main/music/access").json()
        self.assertEqual(listed["path"], "/rest")
        self.assertIsNone(listed["password"])
        self.assertEqual([k["name"] for k in listed["keys"]], ["phone"])
        self.assertIsNone(listed["keys"][0]["last_used_at"])
        # Used: the time, address and app show.
        self.ok("ping", made["secret"])
        used = self.c.get("/api/drives/main/music/access").json()["keys"][0]
        self.assertIsNotNone(used["first_used_at"])
        self.assertEqual(used["client"], "Tests")
        self.assertEqual(used["last_address"], "testclient")
        # Shown again only with the password.
        url = f"/api/drives/main/music/access/keys/{made['key']['id']}"
        self.assertEqual(self.c.post(url + "/show", json={"password": "nope"}).status_code, 401)
        r = self.c.post(url + "/show", json={"password": "master-pw"})
        self.assertEqual(r.json()["secret"], made["secret"])
        self.assertEqual(self.c.patch(url, json={"name": "tablet"}).json()["name"], "tablet")
        # Revoking one leaves the others working.
        other = self.new_key("desktop")
        self.assertEqual(self.c.delete(url).status_code, 204)
        self.assertEqual(self.error("ping", made["secret"]), 44)
        self.ok("ping", other["secret"])
        self.assertEqual(self.c.delete(url).status_code, 404)
        # The key and use are sealed: nothing in the row reads as the key or the app name.
        conn = self._client.app.state.store.conn
        for row in conn.execute("SELECT * FROM music_access"):
            for value in row:
                if isinstance(value, bytes):
                    self.assertNotIn(other["secret"].encode(), value)
                    self.assertNotIn(b"Tests", value)

    def test_password(self):
        self.make_library()
        r = self.c.put("/api/drives/main/music/access/password",
                       json={"password": "master-pw", "new_password": "music-pass"})
        self.assertEqual(r.status_code, 200, r.text)
        self.ok("ping", u="main", p="music-pass")
        self.ok("ping", u="main", p="music-pass")   # from the cache
        self.assertEqual(self.error("ping", u="main", p="music-pasx"), 40)
        self.assertIsNotNone(self.c.get("/api/drives/main/music/access").json()["password"]["last_used_at"])
        # A new password replaces the old, cached or not.
        self.c.put("/api/drives/main/music/access/password", json={"password": "master-pw", "new_password": "second-pw"})
        self.assertEqual(self.error("ping", u="main", p="music-pass"), 40)
        self.ok("ping", u="main", p="second-pw")
        self.assertEqual(self.c.delete("/api/drives/main/music/access/password").status_code, 204)
        self.assertEqual(self.error("ping", u="main", p="second-pw"), 40)

    def test_throttled(self):
        self.make_library()
        for _ in range(6):
            self.error("ping", u="main", p="wrong")
        made = self.new_key()
        body = self.rest("ping", made["secret"])
        self.assertEqual(body["status"], "failed")

    # browsing

    def test_browsing(self):
        self.make_library()
        key = self.new_key()["secret"]
        folders = self.ok("getMusicFolders", key)["musicFolders"]["musicFolder"]
        self.assertEqual(folders, [{"id": 0, "name": "Music"}])

        albums = self.ok("getAlbumList2", key, type="alphabeticalByName", size=500)["albumList2"]["album"]
        self.assertEqual([a["name"] for a in albums], ["First", "Second"])
        first = albums[0]
        self.assertEqual(first["artist"], "Band")
        self.assertEqual(first["songCount"], 2)
        self.assertEqual(first["coverArt"], first["id"])
        # getAlbumList (what Namida pages through) answers with the same albums.
        old = self.ok("getAlbumList", key, type="newest", size=1)["albumList"]["album"]
        self.assertEqual(len(old), 1)
        self.assertTrue(old[0]["isDir"])
        more = self.ok("getAlbumList", key, type="newest", size=1, offset=1)["albumList"]["album"]
        self.assertEqual({old[0]["id"], more[0]["id"]}, {a["id"] for a in albums})

        album = self.ok("getAlbum", key, id=first["id"])["album"]
        songs = album["song"]
        self.assertEqual([s["title"] for s in songs], ["One", "Two"])
        one = songs[0]
        self.assertEqual(one["size"], len(mp3(title="One", artist="Band", album="First", track=1, year=2001,
                                               genre="Rock", cover=png())))
        self.assertEqual((one["suffix"], one["contentType"]), ("mp3", "audio/mpeg"))
        self.assertEqual(one["path"], "Music/Rock/01.mp3")
        self.assertEqual(one["albumArtists"][0]["name"], "Band")
        self.assertEqual([a["name"] for a in songs[1]["artists"]], ["Band", "Guest"])
        self.assertEqual(self.ok("getSong", key, id=self.s1)["song"]["title"], "One")
        self.assertEqual(self.error("getSong", key, id="nope"), 70)

        artists = self.ok("getArtists", key)["artists"]["index"]
        self.assertEqual([(i["name"], [a["name"] for a in i["artist"]]) for i in artists],
                         [("B", ["Band"]), ("G", ["Guest"])])
        band = self.ok("getArtist", key, id=artists[0]["artist"][0]["id"])["artist"]
        self.assertEqual([a["name"] for a in band["album"]], ["First", "Second"])

        genres = self.ok("getGenres", key)["genres"]["genre"]
        self.assertEqual({g["value"]: g["songCount"] for g in genres}, {"Rock": 2, "Pop": 1})
        self.assertEqual(len(self.ok("getSongsByGenre", key, genre="rock")["songsByGenre"]["song"]), 2)
        self.assertEqual(len(self.ok("getAlbumList2", key, type="byGenre", genre="Pop")["albumList2"]["album"]), 1)
        by_year = self.ok("getAlbumList2", key, type="byYear", fromYear=2010, toYear=2000)["albumList2"]["album"]
        self.assertEqual([a["name"] for a in by_year], ["Second", "First"])
        self.assertEqual(len(self.ok("getRandomSongs", key, size=10)["randomSongs"]["song"]), 3)

        # search3 with an empty query lists everything, a page at a time.
        found = self.ok("search3", key, query='""', songCount=2, songOffset=0)["searchResult3"]
        self.assertEqual(len(found["song"]), 2)
        self.assertEqual(len(found["album"]), 2)
        rest = self.ok("search3", key, query="", songCount=2, songOffset=2)["searchResult3"]["song"]
        self.assertEqual(len(rest), 1)
        self.assertEqual([s["title"] for s in self.ok("search3", key, query="two")["searchResult3"]["song"]], ["Two"])

    def test_folders(self):
        self.make_library()
        key = self.new_key()["secret"]
        indexes = self.ok("getIndexes", key)["indexes"]
        self.assertEqual([(i["name"], [a["name"] for a in i["artist"]]) for i in indexes["index"]], [("R", ["Rock"])])
        self.assertEqual([c["title"] for c in indexes["child"]], ["Three"])
        rock = self.ok("getMusicDirectory", key, id=self.rock)["directory"]
        self.assertEqual([c["title"] for c in rock["child"]], ["One", "Two"])
        self.assertEqual(self.error("getMusicDirectory", key, id="no-such-folder"), 70)
        # An album id works as a folder too, for apps browsing by folder.
        album = self.ok("getAlbumList", key, type="alphabeticalByName")["albumList"]["album"][0]
        self.assertEqual(len(self.ok("getMusicDirectory", key, id=album["id"])["directory"]["child"]), 2)

    def test_xml(self):
        self.make_library()
        key = self.new_key()["secret"]
        r = self.rest("getGenres", key, f="xml")
        self.assertTrue(r.headers["content-type"].startswith("text/xml"))
        root = ET.fromstring(r.content)
        self.assertEqual(root.tag, NS + "subsonic-response")
        self.assertEqual(root.get("status"), "ok")
        genres = {g.text: g.get("songCount") for g in root.iter(NS + "genre")}
        self.assertEqual(genres, {"Rock": "2", "Pop": "1"})
        r = self.rest("getAlbum", key, f="xml", id="al-nope")
        error = ET.fromstring(r.content).find(NS + "error")
        self.assertEqual(error.get("code"), "70")
        r = self.rest("getSong", key, f="xml", id=self.s2)
        song = ET.fromstring(r.content).find(NS + "song")
        self.assertEqual(song.get("isDir"), "false")
        self.assertEqual([a.get("name") for a in song.findall(NS + "artists")], ["Band", "Guest"])

    # playback

    def test_stream_and_covers(self):
        self.make_library()
        key = self.new_key()["secret"]
        data = mp3(title="Three", artist="Band", album="Second", year=2005, genre="Pop")
        r = self.c.get("/rest/stream.view", params={"apiKey": key, "id": self.s3})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, data)
        self.assertEqual(r.headers["content-type"], "audio/mpeg")
        r = self.c.get("/rest/stream", params={"apiKey": key, "id": self.s3, "maxBitRate": 128},
                       headers={"Range": "bytes=100-199"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(r.content, data[100:200])
        r = self.c.get("/rest/download", params={"apiKey": key, "id": self.s3})
        self.assertIn("attachment", r.headers["content-disposition"])
        # Only songs of the library, not any file of the drive.
        notes = next(e["id"] for e in self.c.get("/api/drives/main/nodes", params={"parent": self.music}).json()["entries"]
                     if e["name"] == "notes.txt")
        self.assertEqual(self.error("stream", key, id=notes), 70)

        album = self.ok("getSong", key, id=self.s1)["song"]["albumId"]
        r = self.c.get("/rest/getCoverArt", params={"apiKey": key, "id": album})
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/webp"))
        r = self.c.get("/rest/getCoverArt", params={"apiKey": key, "id": album, "size": 1000})
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/png"))
        self.assertEqual(r.content, png())
        # A song without a cover of its own has its album's; the second album has none.
        self.assertEqual(self.c.get("/rest/getCoverArt", params={"apiKey": key, "id": self.s2}).status_code, 200)
        self.assertNotIn("coverArt", self.ok("getSong", key, id=self.s3)["song"])
        self.assertEqual(self.error("getCoverArt", key, id=self.s3), 70)

    def test_scrobble(self):
        self.make_library()
        key = self.new_key()["secret"]
        self.ok("scrobble", key, id=self.s1, submission="false")
        playing = self.ok("getNowPlaying", key)["nowPlaying"]["entry"]
        self.assertEqual([(e["title"], e["playerName"]) for e in playing], [("One", "Tests")])
        at = int(time.time() * 1000) - 60_000
        self.ok("scrobble", key, id=[self.s1, self.s2], time=[at, at + 20_000])
        self.ok("scrobble", key, id=self.s1, time=at)   # again: nothing new
        history = self.c.get("/api/drives/main/music/history").json()["plays"]
        self.assertEqual(sorted(p["song"]["title"] for p in history), ["One", "Two"])
        self.assertEqual({p["client"] for p in history}, {"Tests"})
        self.assertEqual({p["source"] for p in history}, {"app"})
        self.assertEqual(self.ok("getSong", key, id=self.s1)["song"]["playCount"], 1)
        frequent = self.ok("getAlbumList2", key, type="frequent")["albumList2"]["album"]
        self.assertEqual([(a["name"], a["playCount"]) for a in frequent], [("First", 2)])
        top = self.ok("getTopSongs", key, artist="band")["topSongs"]["song"]
        self.assertEqual(len(top), 2)

    def test_stars_and_ratings(self):
        self.make_library()
        key = self.new_key()["secret"]
        album = self.ok("getSong", key, id=self.s1)["song"]["albumId"]
        self.ok("star", key, id=self.s1, albumId=album)
        starred = self.ok("getStarred2", key)["starred2"]
        self.assertEqual([s["title"] for s in starred["song"]], ["One"])
        self.assertEqual([a["id"] for a in starred["album"]], [album])
        self.assertIn("starred", self.ok("getSong", key, id=self.s1)["song"])
        # The web UI sees the same stars.
        self.assertEqual([s["id"] for s in self.c.get("/api/drives/main/music/starred").json()["songs"]], [self.s1])
        self.ok("unstar", key, id=[self.s1, album])
        self.assertEqual(self.ok("getStarred2", key)["starred2"], {"artist": [], "album": [], "song": []})
        self.assertEqual(self.error("star", key, id="nope"), 70)
        self.ok("setRating", key, id=album, rating=5)
        highest = self.ok("getAlbumList2", key, type="highest")["albumList2"]["album"]
        self.assertEqual([(a["id"], a["userRating"]) for a in highest], [(album, 5)])
        self.ok("setRating", key, id=album, rating=0)
        self.assertEqual(self.ok("getAlbumList2", key, type="highest")["albumList2"]["album"], [])

    def test_playlists(self):
        self.make_library()
        key = self.new_key()["secret"]
        made = self.ok("createPlaylist", key, name="Mine", songId=[self.s1, self.s3])["playlist"]
        self.assertEqual([e["title"] for e in made["entry"]], ["One", "Three"])
        listed = self.ok("getPlaylists", key)["playlists"]["playlist"]
        self.assertEqual([(p["name"], p["songCount"]) for p in listed if not p["readonly"]], [("Mine", 2)])
        changed = listed[0]["changed"]
        # Mixes follow, as playlists apps can read but not change.
        mixes = [p for p in listed if p["readonly"]]
        self.assertEqual([p["name"] for p in mixes], ["Mix · Discover", "Mix · Random Picks"])
        mix = self.ok("getPlaylist", key, id=mixes[0]["id"])["playlist"]
        self.assertEqual({e["title"] for e in mix["entry"]}, {"One", "Two", "Three"})
        self.assertEqual(self.error("deletePlaylist", key, id=mixes[0]["id"]), 50)
        self.assertEqual(self.error("updatePlaylist", key, playlistId=mixes[0]["id"], name="x"), 50)
        self.assertEqual(self.c.get("/rest/getCoverArt", params={"apiKey": key, "id": mix["coverArt"]}).status_code,
                         200)
        self.ok("updatePlaylist", key, playlistId=made["id"], name="Ours", songIndexToRemove=0, songIdToAdd=self.s2)
        got = self.ok("getPlaylist", key, id=made["id"])["playlist"]
        self.assertEqual((got["name"], [e["title"] for e in got["entry"]]), ("Ours", ["Three", "Two"]))
        self.assertNotEqual(got["changed"], changed)
        self.ok("createPlaylist", key, playlistId=made["id"], songId=[self.s1])
        got = self.ok("getPlaylist", key, id=made["id"])["playlist"]
        self.assertEqual([e["title"] for e in got["entry"]], ["One"])
        # The playlist's cover comes from its songs.
        self.assertEqual(self.c.get("/rest/getCoverArt", params={"apiKey": key, "id": got["coverArt"]}).status_code, 200)
        # The web UI has it too.
        self.assertEqual([p["name"] for p in self.c.get("/api/drives/main/music/playlists").json()["playlists"]],
                         ["Ours"])
        self.ok("deletePlaylist", key, id=made["id"])
        self.assertEqual(self.error("getPlaylist", key, id=made["id"]), 70)

    def test_play_queue(self):
        self.make_library()
        key = self.new_key()["secret"]
        self.assertNotIn("playQueue", self.ok("getPlayQueue", key))
        self.ok("savePlayQueue", key, id=[self.s1, self.s2, self.s3], current=self.s2, position=12_345)
        q = self.ok("getPlayQueue", key)["playQueue"]
        self.assertEqual(([e["id"] for e in q["entry"]], q["current"], q["position"], q["changedBy"]),
                         ([self.s1, self.s2, self.s3], self.s2, 12_345, "Tests"))
        # The web player sees it as the current queue, and can carry on.
        web = self.c.get("/api/drives/main/music/queue").json()["queue"]
        self.assertEqual((web["index"], web["position"], web["source"]), (1, 12.345, "app"))
        # Saving again from the same app updates that queue rather than making another.
        self.ok("savePlayQueue", key, id=[self.s3], current=self.s3, position=0)
        self.assertEqual(self.c.get("/api/drives/main/music/queues").json()["total"], 1)

    def test_similar(self):
        self.make_library()
        key = self.new_key()["secret"]
        artist = self.ok("getSong", key, id=self.s1)["song"]["artistId"]
        similar = self.ok("getSimilarSongs2", key, id=artist, count=10)["similarSongs2"]["song"]
        self.assertEqual(len(similar), 0)   # every song of the library is by the seed artist
        similar = self.ok("getSimilarSongs", key, id=self.s1)["similarSongs"]["song"]
        # Two shares the genre, artist, album artist and year (7.5); Three the
        # artist, album artist and a year 4 apart (3.75): over a quarter of 7.5.
        self.assertEqual({s["title"] for s in similar}, {"Two", "Three"})

    def test_no_library(self):
        key = self.new_key()["secret"]
        self.ok("ping", key)
        self.assertEqual(self.error("getAlbumList2", key, type="newest"), 0)

    def test_deleting_the_drive_removes_its_keys(self):
        key = self.new_key()["secret"]
        self.assertEqual(self.c.post("/api/drives/main/delete", json={"password": "master-pw"}).status_code, 204)
        self.assertEqual(self.error("ping", key), 44)


class KeyFormatTest(unittest.TestCase):
    def test_parse(self):
        key = access.format_key("abcdefgh", bytes(range(20)))
        self.assertEqual(access.parse_key(key), ("abcdefgh", bytes(range(20))))
        self.assertEqual(access.parse_key(" " + key.upper() + " "), ("abcdefgh", bytes(range(20))))
        self.assertIsNone(access.parse_key("password"))
        self.assertIsNone(access.parse_key(key[:-1]))
        self.assertIsNone(access.parse_key("xx" + key[2:]))
