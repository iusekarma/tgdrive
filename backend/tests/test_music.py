"""The music library: settings, the index built from tags, and reading tags
on the server. Through the API, on the local transport, with tiny chunks so
reading a song's tags spans many of them."""
import calendar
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
except ImportError:
    raise unittest.SkipTest("fastapi is not installed")

try:
    from mutagen.flac import FLAC
    from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK
except ImportError:
    raise unittest.SkipTest("mutagen is not installed")

from app import crypto, passing
from app.config import Config
from app.music import tags
from app.server import create_app

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only


def png(color=(200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(out, "PNG")
    return out.getvalue()


def mp3(seconds: float = 10.0, title=None, artist=None, album=None, album_artist=None, track=None,
        year=None, genre=None, cover: bytes | None = None) -> bytes:
    """Silent CBR MPEG-1 layer III frames (128 kb/s, 44.1 kHz) under an ID3v2 tag."""
    frame = b"\xff\xfb\x90\x00" + bytes(413)
    out = io.BytesIO(frame * int(seconds * 44100 / 1152))
    tag = ID3()
    for cls, value in ((TIT2, title), (TPE1, artist), (TALB, album), (TPE2, album_artist),
                       (TRCK, track), (TDRC, year), (TCON, genre)):
        if value is not None:
            tag.add(cls(encoding=3, text=str(value)))
    if cover:
        tag.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=cover))
    tag.save(out)
    return out.getvalue()


def flac(seconds: float = 10.0, **fields) -> bytes:
    """A FLAC stream header with no audio frames, and Vorbis comments."""
    rate, samples = 44100, int(seconds * 44100)
    bits = (rate << 44) | (1 << 41) | (15 << 36) | samples
    info = struct.pack(">HH", 4096, 4096) + bytes(6) + bits.to_bytes(8, "big") + bytes(16)
    out = io.BytesIO(b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + info + bytes(3000))
    f = FLAC(out)
    for key, value in fields.items():
        f[key] = value
    out.seek(0)
    f.save(out)
    return out.getvalue()


class MusicApiTest(unittest.TestCase):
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

    # helpers

    def folder(self, name, parent=None):
        r = self.c.post("/api/drives/main/folders", json={"name": name, "parent_id": parent})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def folder_id(self, name):
        entries = self.c.get("/api/drives/main/nodes").json()["entries"]
        return next(e["id"] for e in entries if e["name"] == name)

    def put(self, name, data, parent=None, **info):
        r = self.c.put("/api/drives/main/files", params={"filename": name, **({"parent": parent} if parent else {})}, content=data)
        self.assertEqual(r.status_code, 201, r.text)
        node = r.json()["id"]
        if info:
            r = self.c.put(f"/api/drives/main/files/{node}/info", json=info)
            self.assertEqual(r.status_code, 200, r.text)
        return node

    def library(self, folders, **settings):
        r = self.c.put("/api/drives/main/music", json={"folders": folders, "min_size": 0, **settings})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def songs(self, **params):
        r = self.c.get("/api/drives/main/music/songs", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def albums(self, **params):
        r = self.c.get("/api/drives/main/music/albums", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["albums"]

    def scan(self, **body):
        r = self.c.post("/api/drives/main/music/scan", json=body)
        self.assertEqual(r.status_code, 200, r.text)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = self.c.get("/api/drives/main/music").json()["scan"]
            if job and job["state"] in ("done", "paused"):
                return job
            time.sleep(0.05)
        self.fail("tag reading did not finish")

    # tests

    def test_settings(self):
        self.no_passing()
        c = self.c
        self.assertEqual(c.get("/api/drives/main/music").json(), {"settings": None, "counts": None, "scan": None})
        self.assertEqual(c.get("/api/drives/main/music/songs").status_code, 404)
        music = self.folder("Music")
        song = self.put("a.mp3", b"x" * 10, music)
        self.assertEqual(c.put("/api/drives/main/music", json={"folders": [song]}).status_code, 400)
        self.assertEqual(c.put("/api/drives/main/music", json={"folders": ["nope"]}).status_code, 404)
        self.assertEqual(c.put("/api/drives/main/music", json={"folders": [], "colour": 1}).status_code, 422)

        overview = self.library([music, music])
        self.assertEqual(overview["settings"]["folders"], [music])
        self.assertEqual(overview["counts"]["songs"], 1)
        self.assertEqual(overview["counts"]["untagged"], 1)
        # The settings are sealed: nothing readable in the database.
        raw = c.app.state.store.conn.execute("SELECT settings_enc FROM music_library").fetchone()[0]
        self.assertNotIn(music.encode(), raw)

        self.assertEqual(c.delete("/api/drives/main/music").status_code, 204)
        self.assertIsNone(c.get("/api/drives/main/music").json()["settings"])

    def test_which_files_count(self):
        music = self.folder("Music")
        inner = self.folder("Inner", music)
        elsewhere = self.folder("Other")
        self.put("a.mp3", b"x" * 2000, music)
        self.put("b.FLAC", b"x" * 2000, inner)
        self.put("notes.txt", b"x" * 2000, music)
        self.put("small.mp3", b"x" * 10, music)
        self.put("short.mp3", b"x" * 2000, music, duration=2)
        self.put("c.mp3", b"x" * 2000, elsewhere)
        # A folder inside another chosen one adds nothing twice.
        self.library([music, inner], min_size=100)
        names = sorted(s["name"] for s in self.songs()["songs"])
        self.assertEqual(names, ["a.mp3", "b.FLAC"])
        song = next(s for s in self.songs()["songs"] if s["name"] == "b.FLAC")
        self.assertEqual(song["folder"], ["Music", "Inner"])
        self.assertEqual(song["title"], "b")   # no tags: the file name

    def test_whole_drive(self):
        music = self.folder("Music")
        self.put("top.mp3", b"x", None)
        self.put("a.mp3", b"x", music)
        # The top of the drive is "", and a folder inside it adds nothing twice.
        overview = self.library(["", music, ""])
        self.assertEqual(overview["settings"]["folders"], ["", music])
        songs = {s["name"]: s for s in self.songs()["songs"]}
        self.assertEqual(sorted(songs), ["a.mp3", "top.mp3"])
        self.assertEqual(songs["a.mp3"]["folder"], ["main", "Music"])
        self.assertEqual(songs["top.mp3"]["folder"], ["main"])
        self.assertIsNone(songs["top.mp3"]["parent_id"])

    def test_grouping(self):
        a = self.folder("Disc A")
        b = self.folder("Disc B")
        comp = self.folder("Mix")
        loose = self.folder("Loose")
        # One album over two folders: the album artist tag holds it together.
        self.put("1.mp3", b"x", a, title="One", artist="Band", album="Record", album_artist="Band", track="1/2", year=2020, genre="Rock")
        self.put("2.mp3", b"x", b, title="Two", artist="Band feat. Guest", album="Record", album_artist="band", track="2/2", genre="Rock; Pop")
        # A compilation with no album artist stays one album, by Various Artists.
        self.put("x.mp3", b"x", comp, title="X", artist="Solo", album="Hits")
        self.put("y.mp3", b"x", comp, title="Y", artist="AC/DC", album="Hits")
        # The same album name in another folder, no album artist: another album.
        self.put("z.mp3", b"x", loose, title="Z", artist="Solo", album="Hits")
        # No album tag: the folder is the album.
        self.put("w.mp3", b"x", loose, title="W", artist="Solo")
        # No artist either, in a folder of its own.
        self.put("v.mp3", b"x", self.folder("Voice"), title="V")
        self.library([a, b, comp, loose, self.folder_id("Voice")], artist_separators=["/", " feat. "], artist_keep=["ac/dc"],
                     genre_separators=[";"])

        albums = {(x["name"], x["artist"]): x for x in self.albums()}
        self.assertEqual(sorted(albums), [("Hits", "Solo"), ("Hits", "Various Artists"),
                                          ("Loose", "Solo"), ("Record", "Band"), ("Voice", "Unknown artist")])
        record = albums[("Record", "Band")]
        self.assertEqual((record["songs"], record["year"], record["genres"]), (2, 2020, ["rock", "pop"]))
        self.assertTrue(albums[("Loose", "Solo")]["from_folder"])
        self.assertIsNone(albums[("Hits", "Various Artists")]["artist_id"])

        r = self.c.get(f"/api/drives/main/music/albums/{record['id']}").json()
        self.assertEqual([t["title"] for t in r["tracks"]], ["One", "Two"])
        self.assertEqual([x["name"] for x in r["tracks"][1]["artists"]], ["Band", "Guest"])

        artists = {x["name"]: x for x in self.c.get("/api/drives/main/music/artists").json()["artists"]}
        self.assertEqual(sorted(artists), ["AC/DC", "Band", "Guest", "Solo"])
        self.assertEqual((artists["Band"]["songs"], artists["Band"]["albums"]), (2, 1))
        self.assertEqual(artists["Guest"]["appears_on"], 1)
        solo = self.c.get(f"/api/drives/main/music/artists/{artists['Solo']['id']}").json()
        self.assertEqual(sorted(a["name"] for a in solo["album_list"]), ["Hits", "Loose"])
        self.assertEqual([a["name"] for a in solo["appears_on_list"]], ["Hits"])
        self.assertEqual(len(solo["tracks"]), 3)

        genres = self.c.get("/api/drives/main/music/genres").json()["genres"]
        self.assertEqual([(g["name"], g["songs"]) for g in genres], [("Rock", 2), ("Pop", 1)])
        self.assertEqual(self.songs(genre="pop")["total"], 1)
        self.assertEqual(self.songs(artist=artists["Solo"]["id"])["total"], 3)
        # By album: an album's songs together, in track order, albums by their artist.
        order = [s["title"] for s in self.songs(sort="album")["songs"]]
        self.assertEqual(order, ["One", "Two", "Z", "W", "V", "X", "Y"])

        # Words from any tag, in any order; ids stay put from one build to the next.
        found = self.c.get("/api/drives/main/music/search", params={"q": "record band"}).json()
        self.assertEqual((found["totals"]["songs"], found["albums"][0]["id"]), (2, record["id"]))
        typo = {"q": "recrod bnad"}
        self.assertEqual(self.c.get("/api/drives/main/music/search", params=typo).json()["totals"]["songs"], 0)
        loose = self.c.get("/api/drives/main/music/search", params={**typo, "fuzzy": "true"}).json()
        self.assertEqual((loose["totals"], loose["albums"][0]["id"]), (found["totals"], record["id"]))
        self.assertEqual(self.songs(**typo, fuzzy="true")["total"], 2)
        self.assertEqual([s["title"] for s in self.songs(sort="title", desc="true")["songs"]][:2], ["Z", "Y"])
        page = self.songs(sort="title", offset=1, limit=2)
        self.assertEqual((page["total"], [s["title"] for s in page["songs"]]), (7, ["Two", "V"]))

    def test_album_artist_split(self):
        m = self.folder("M")
        # The album artist is split too, and odd spaces count as spaces.
        self.put("1.mp3", b"x", m, title="One", artist="Aastha Gill\u00a0feat. Badshah", album="Single",
                 album_artist="Aastha Gill feat. Badshah")
        self.library([m])
        artists = {x["name"]: x for x in self.c.get("/api/drives/main/music/artists").json()["artists"]}
        self.assertEqual(sorted(artists), ["Aastha Gill", "Badshah"])
        album = self.albums()[0]
        self.assertEqual((album["artist"], album["artist_id"]), ("Aastha Gill", artists["Aastha Gill"]["id"]))
        self.assertEqual((artists["Aastha Gill"]["albums"], artists["Badshah"]["appears_on"]), (1, 1))

    def test_index_follows_the_tree(self):
        music = self.folder("Music")
        song = self.put("a.mp3", b"x", music, title="Before", album="LP")
        self.library([music])
        self.assertEqual(self.songs()["songs"][0]["title"], "Before")
        self.c.put(f"/api/drives/main/files/{song}/info", json={"title": "After"})
        self.assertEqual(self.songs()["songs"][0]["title"], "After")
        self.c.patch(f"/api/drives/main/nodes/{song}", json={"name": "b.mp3"})
        self.assertEqual(self.songs()["songs"][0]["name"], "b.mp3")
        self.c.patch(f"/api/drives/main/nodes/{song}", json={"parent_id": None})
        self.assertEqual(self.songs()["total"], 0)
        self.c.patch(f"/api/drives/main/nodes/{song}", json={"parent_id": music})
        self.assertEqual(self.songs()["total"], 1)
        self.c.delete(f"/api/drives/main/nodes/{song}")
        self.assertEqual(self.songs()["total"], 0)

    def no_passing(self):
        """Leaves tags to the scan, as for songs from before they were read on the way in."""
        self._client.app.state.store.watch = lambda name: None

    def test_tags_are_read_as_songs_pass_through(self):
        music = self.folder("Music")
        cover = png()
        one = self.put("one.mp3", mp3(title="Server Song", artist="Tone", album="Tests", cover=cover), music)
        two = self.put("two.flac", flac(title="Lossless", artist="Tone", album="Tests"), music)
        junk = self.put("junk.mp3", os.urandom(3000), music)
        info = self.c.get(f"/api/drives/main/files/{one}/info").json()
        self.assertEqual((info["title"], info["artist"], info["tags"]), ("Server Song", "Tone", 1))
        self.assertAlmostEqual(info["duration"], 10.0, delta=0.1)
        self.assertEqual(self.c.get(f"/api/drives/main/files/{one}/thumbnail").status_code, 200)
        self.assertEqual(self.c.get(f"/api/drives/main/files/{two}/info").json()["title"], "Lossless")
        self.assertEqual(self.c.get(f"/api/drives/main/files/{junk}/info").json(), {"tags": 1})
        self.assertEqual(self.library([music])["counts"]["untagged"], 0)

    def test_tags_from_a_songs_start_and_end(self):
        # One too long to keep whole: as read from the start and end, or left to the scan.
        def pass_by(data, head, tail):
            async def run():
                reader = passing.PassingSong(self._client.app.state.store, "a.mp3")
                for at in range(0, len(data), 100_000):
                    reader.feed(at, data[at:at + 100_000], at + 100_000 >= len(data))
                return await reader.result()
            with mock.patch.multiple(passing, SONG_HEAD=head, SONG_TAIL=tail):
                return self._client.portal.call(run)
        song = mp3(seconds=60, title="Long")
        self.assertGreater(len(song), 900_000)
        learned = pass_by(song, 300_000, 150_000)
        self.assertEqual((learned.info["title"], learned.info["tags"]), ("Long", 1))
        self.assertAlmostEqual(learned.info["duration"], 60, delta=0.5)
        self.assertIsNone(pass_by(song, 50_000, 150_000))
        # The last chunk is shorter than the end that is read: it reaches into the one before.
        self.assertLess(len(song) % 100_000, tags.TAIL)

    def test_reading_tags(self):
        self.no_passing()
        music = self.folder("Music")
        cover = png()
        one = self.put("one.mp3", mp3(title="Server Song", artist="Tone; Guest", album="Tests",
                                      album_artist="Tone", track="03", year="2021-05-01",
                                      genre="Electronic", cover=cover), music)
        two = self.put("two.flac", flac(title="Lossless", artist="Tone", album="Tests",
                                        albumartist="Tone", tracknumber="4/9"), music)
        junk = self.put("junk.mp3", os.urandom(3000), music)
        # A browser already sent this one's tags and length: nothing to read.
        known = self.put("known.mp3", b"x" * 3000, music, title="Known", duration=12)
        overview = self.library([music])
        self.assertEqual(overview["counts"]["untagged"], 3)

        job = self.scan()
        self.assertEqual((job["state"], job["total"], job["done"], job["failed"]), ("done", 3, 3, 0))
        info = self.c.get(f"/api/drives/main/files/{one}/info").json()
        self.assertEqual(
            {k: info.get(k) for k in ("title", "artist", "album", "album_artist", "track", "year", "genre", "tags")},
            {"title": "Server Song", "artist": "Tone; Guest", "album": "Tests", "album_artist": "Tone",
             "track": "3", "year": 2021, "genre": "Electronic", "tags": 1})
        self.assertAlmostEqual(info["duration"], 10.0, delta=0.1)
        self.assertEqual(info["bitrate"], 128)
        # Its cover became its thumbnail.
        self.assertEqual(self.c.get(f"/api/drives/main/files/{one}/thumbnail").status_code, 200)
        info = self.c.get(f"/api/drives/main/files/{two}/info").json()
        self.assertEqual((info["title"], info["track"], round(info["duration"])), ("Lossless", "4/9", 10))
        # Not a song after all: marked as read, so it isn't read again.
        self.assertEqual(self.c.get(f"/api/drives/main/files/{junk}/info").json(), {"tags": 1})
        self.assertNotIn("tags", self.c.get(f"/api/drives/main/files/{known}/info").json())

        overview = self.c.get("/api/drives/main/music").json()
        self.assertEqual(overview["counts"]["untagged"], 0)
        album = next(a for a in self.albums() if a["name"] == "Tests")
        self.assertEqual((album["songs"], album["artist"], album["cover"]), (2, "Tone", one))
        r = self.c.post("/api/drives/main/music/scan", json={})
        self.assertEqual(r.json()["added"], 0)

        # Read again on request, even with its tags known.
        job = self.scan(ids=[known], again=True)
        self.assertEqual((job["total"], job["done"]), (1, 1))
        self.assertEqual(self.c.get(f"/api/drives/main/files/{known}/info").json()["tags"], 1)

    def test_locked_drive(self):
        self.assertEqual(self.c.post("/api/drives", json={"name": "safe", "password": "password1"}).status_code, 201)
        self.c.post("/api/drives/safe/lock")
        r = self.c.get("/api/drives/safe/music")
        self.assertEqual((r.status_code, r.json().get("locked")), (401, "drive"))


    # listening history

    def report(self, play_id, song, listened=None, started_at=None, **more):
        body = {"id": play_id, "song": song, "started_at": started_at or int(time.time()) - 3600,
                "listened": listened, **more}
        r = self.c.post("/api/drives/main/music/plays", json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def history(self, **params):
        r = self.c.get("/api/drives/main/music/history", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_listens(self):
        music = self.folder("Music")
        long = self.put("long.mp3", b"x", music, title="Long", artist="Band", album="LP", duration=600)
        short = self.put("short.mp3", b"x", music, title="Short", artist="Band", album="LP", duration=60)
        self.library([music])
        self.assertEqual(self.c.post("/api/drives/main/music/plays", json={
            "id": "play-none-1", "song": long, "started_at": 0}).status_code, 200)

        # 40 s, or 40 % of the song, whichever is less.
        self.assertFalse(self.report("play-long-1", long, 30, duration=600)["counted"])
        self.assertEqual(self.history()["plays"], [])
        self.assertEqual(len(self.history(every=True)["plays"]), 2)
        self.assertTrue(self.report("play-long-1", long, 41)["counted"])
        self.assertTrue(self.report("play-short1", short, 25, duration=60)["counted"])   # 40 % is 24 s
        # The time heard only grows, and a listen stays one.
        r = self.report("play-long-1", long, 5)
        self.assertEqual((r["counted"], r["listened_ms"]), (True, 41000))
        # No more than the time since it started.
        recent = int(time.time()) - 10
        self.assertLess(self.report("play-short2", short, 5000, started_at=recent)["listened_ms"], 200_000)

        plays = self.history()["plays"]
        self.assertEqual({p["id"] for p in plays}, {"play-long-1", "play-short1", "play-short2"})
        songs = {s["title"]: s for s in self.songs()["songs"]}
        self.assertEqual((songs["Long"]["plays"], songs["Short"]["plays"]), (1, 2))
        self.assertEqual([s["title"] for s in self.songs(sort="plays", desc=True)["songs"]], ["Short", "Long"])

        # Other songs' ids, unknown files and folders are refused.
        r = self.c.post("/api/drives/main/music/plays", json={"id": "play-long-1", "song": short, "started_at": 1})
        self.assertEqual(r.status_code, 409)
        r = self.c.post("/api/drives/main/music/plays", json={"id": "play-x-0001", "song": "nope", "started_at": 1})
        self.assertEqual(r.status_code, 404)
        r = self.c.post("/api/drives/main/music/plays", json={"id": "play-x-0001", "song": music, "started_at": 1})
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/drives/main/music/plays", json={"id": "bad", "song": long, "started_at": 1})
        self.assertEqual(r.status_code, 422)

    def test_history_pages_and_removal(self):
        music = self.folder("Music")
        song = self.put("a.mp3", b"x", music, title="A", duration=100)
        self.library([music])
        base = int(time.time()) - 10 * 86400
        for i in range(5):
            self.report(f"play-page-{i}", song, 60, started_at=base + i * 3600, duration=100)
        first = self.history(limit=2)
        self.assertEqual([p["id"] for p in first["plays"]], ["play-page-4", "play-page-3"])
        second = self.history(limit=2, after=first["next"])
        self.assertEqual([p["id"] for p in second["plays"]], ["play-page-2", "play-page-1"])
        oldest = self.history(order="oldest", limit=10)
        self.assertEqual([p["id"] for p in oldest["plays"]], [f"play-page-{i}" for i in range(5)])
        self.assertIsNone(oldest["next"])
        self.assertEqual(len(self.history(since=base + 3600, until=base + 3 * 3600)["plays"]), 2)
        self.assertEqual(self.c.get("/api/drives/main/music/history", params={"after": "x"}).status_code, 400)

        days = self.c.get("/api/drives/main/music/days").json()["days"]
        self.assertEqual(sum(d["plays"] for d in days), 5)
        self.assertEqual(sum(d["seconds"] for d in days), 300)
        self.assertEqual(self.c.delete("/api/drives/main/music/plays/play-page-0").status_code, 204)
        self.assertEqual(self.c.delete("/api/drives/main/music/plays/play-page-0").status_code, 404)
        days = self.c.get("/api/drives/main/music/days").json()["days"]
        self.assertEqual((sum(d["plays"] for d in days), sum(d["seconds"] for d in days)), (4, 240))

        # A deleted file's plays stay, with no song.
        self.assertEqual(self.c.delete(f"/api/drives/main/nodes/{song}").status_code, 204)
        plays = self.history()["plays"]
        self.assertEqual(len(plays), 4)
        self.assertTrue(all(p["song"] is None for p in plays))

    def test_days_follow_the_listeners_clock(self):
        music = self.folder("Music")
        song = self.put("a.mp3", b"x", music, title="A", duration=100)
        self.library([music])
        # 23:30 UTC is the next day two hours east.
        at = calendar.timegm(time.strptime("2026-01-10 23:30", "%Y-%m-%d %H:%M"))
        self.report("play-tz-0001", song, 50, started_at=at, tz=120)
        days = self.c.get("/api/drives/main/music/days", params={"tz": 120}).json()["days"]
        self.assertEqual(days, [{"day": "2026-01-11", "plays": 1, "seconds": 50}])

    def test_stats(self):
        music = self.folder("Music")
        a = self.put("a.mp3", b"x", music, title="A", artist="One; Two", album="First", album_artist="One",
                     genre="Rock", duration=100)
        b = self.put("b.mp3", b"x", music, title="B", artist="Two", album="Second", album_artist="Two",
                     genre="Pop", duration=100)
        self.library([music])
        now = int(time.time())
        self.report("play-st-0001", a, 50, started_at=now - 3600)
        self.report("play-st-0002", b, 50, started_at=now - 3000)
        self.report("play-st-0003", b, 50, started_at=now - 2000)
        self.report("play-st-0004", a, 50, started_at=now - 40 * 86400)
        stats = self.c.get("/api/drives/main/music/stats", params={"since": now - 7 * 86400}).json()
        self.assertEqual((stats["plays"], stats["seconds"]), (3, 150))
        self.assertEqual([(x["song"]["title"], x["plays"]) for x in stats["songs"]], [("B", 2), ("A", 1)])
        self.assertEqual([(x["album"]["name"], x["plays"]) for x in stats["albums"]], [("Second", 2), ("First", 1)])
        self.assertEqual([(x["artist"]["name"], x["plays"]) for x in stats["artists"]], [("Two", 3), ("One", 1)])
        self.assertEqual([(x["genre"]["name"], x["plays"]) for x in stats["genres"]], [("Pop", 2), ("Rock", 1)])
        everything = self.c.get("/api/drives/main/music/stats").json()
        self.assertEqual(everything["plays"], 4)
        self.assertEqual([x["plays"] for x in everything["songs"]], [2, 2])

    def test_listen_rule_is_a_setting(self):
        music = self.folder("Music")
        song = self.put("a.mp3", b"x", music, title="A", duration=1000)
        self.library([music], listen_seconds=10)
        self.assertTrue(self.report("play-rule-01", song, 11)["counted"])
        self.library([music], listen_seconds=100, listen_percent=1)
        self.assertTrue(self.report("play-rule-02", song, 11)["counted"])   # 1 % is 10 s


    # --- favourites, playlists, queues ---------------------------------------------

    def three_songs(self):
        music = self.folder("Music")
        lp = self.folder("LP", music)
        a = self.put("a.mp3", b"x", lp, title="A", artist="Band", album="LP", track="1", duration=100)
        b = self.put("b.mp3", b"x", lp, title="B", artist="Band", album="LP", track="2", duration=200)
        c = self.put("c.mp3", b"x", music, title="C", artist="Solo", album="Single", duration=50)
        self.library([music])
        return music, lp, (a, b, c)

    def test_stars_and_ratings(self):
        c = self.c
        _, _, (a, b, _) = self.three_songs()
        album = self.albums(q="LP")[0]["id"]
        artist = c.get("/api/drives/main/music/artists", params={"q": "Band"}).json()["artists"][0]["id"]

        r = c.post("/api/drives/main/music/star", json={"songs": [a, b], "albums": [album], "artists": [artist]})
        self.assertEqual(r.status_code, 204, r.text)
        self.assertEqual(c.post("/api/drives/main/music/star", json={"songs": ["nope"]}).status_code, 404)
        self.assertEqual(c.put(f"/api/drives/main/music/ratings/{b}", json={"rating": 4}).status_code, 204)
        self.assertEqual(c.put(f"/api/drives/main/music/ratings/{album}", json={"rating": 5}).status_code, 204)
        self.assertEqual(c.put("/api/drives/main/music/ratings/nope", json={"rating": 5}).status_code, 404)
        self.assertEqual(c.put(f"/api/drives/main/music/ratings/{b}", json={"rating": 6}).status_code, 422)

        songs = {s["title"]: s for s in self.songs()["songs"]}
        self.assertIsNotNone(songs["A"]["starred"])
        self.assertEqual((songs["B"]["rating"], songs["C"]["starred"], songs["C"]["rating"]), (4, None, None))
        detail = c.get(f"/api/drives/main/music/albums/{album}").json()
        self.assertEqual(detail["rating"], 5)
        self.assertIsNotNone(detail["starred"])
        self.assertIsNotNone(c.get(f"/api/drives/main/music/artists/{artist}").json()["starred"])

        starred = c.get("/api/drives/main/music/starred").json()
        self.assertEqual({s["title"] for s in starred["songs"]}, {"A", "B"})
        self.assertEqual([x["id"] for x in starred["albums"]], [album])
        self.assertEqual([x["id"] for x in starred["artists"]], [artist])

        # A song leaving the library leaves the list, and comes back starred.
        c.patch(f"/api/drives/main/nodes/{a}", json={"parent_id": None})
        self.assertEqual([s["title"] for s in c.get("/api/drives/main/music/starred").json()["songs"]], ["B"])
        music = self.folder_id("Music")
        c.patch(f"/api/drives/main/nodes/{a}", json={"parent_id": music})
        self.assertEqual(len(c.get("/api/drives/main/music/starred").json()["songs"]), 2)

        c.post("/api/drives/main/music/unstar", json={"songs": [a, "never-starred"], "albums": [album]})
        c.put(f"/api/drives/main/music/ratings/{b}", json={"rating": 0})
        songs = {s["title"]: s for s in self.songs()["songs"]}
        self.assertEqual((songs["A"]["starred"], songs["B"]["rating"]), (None, None))
        self.assertEqual(c.get("/api/drives/main/music/starred").json()["albums"], [])

    def test_playlists(self):
        c = self.c
        _, _, (a, b, s3) = self.three_songs()
        base = "/api/drives/main/music/playlists"
        r = c.post(base, json={"name": "  Road   trip ", "comment": "for the car", "songs": [a, b]})
        self.assertEqual(r.status_code, 201, r.text)
        p = r.json()
        self.assertEqual((p["name"], p["comment"], p["songs"], p["duration"]), ("Road trip", "for the car", 2, 300))
        self.assertEqual([t["title"] for t in p["tracks"]], ["A", "B"])
        self.assertEqual(c.post(base, json={"name": "x", "songs": ["nope"]}).status_code, 400)
        self.assertEqual(c.post(base, json={"name": "   "}).status_code, 400)

        # Added at a place, and the same song twice.
        r = c.post(f"{base}/{p['id']}/songs", json={"songs": [s3, a], "position": 1})
        self.assertEqual(r.json()["songs"], 4)
        detail = c.get(f"{base}/{p['id']}").json()
        self.assertEqual([t["title"] for t in detail["tracks"]], ["A", "C", "A", "B"])
        first_added = detail["tracks"][0]["added_at"]

        # Reordered and one taken out; songs kept keep when they were added.
        changed = detail["updated_at"]
        r = c.put(f"{base}/{p['id']}/songs", json={"songs": [b, a, s3]})
        self.assertEqual([t["title"] for t in r.json()["tracks"]], ["B", "A", "C"])
        self.assertEqual(r.json()["tracks"][1]["added_at"], first_added)
        self.assertGreater(r.json()["updated_at"], changed)

        r = c.patch(f"{base}/{p['id']}", json={"name": "Trip", "comment": ""})
        self.assertEqual((r.json()["name"], r.json()["comment"]), ("Trip", None))
        self.assertEqual(c.patch(f"{base}/{p['id']}", json={"comment": "again"}).json()["name"], "Trip")

        # A song that leaves the library is counted missing, and kept through edits.
        c.patch(f"/api/drives/main/nodes/{s3}", json={"parent_id": None})
        detail = c.get(f"{base}/{p['id']}").json()
        self.assertEqual((detail["songs"], detail["missing"]), (2, 1))
        c.put(f"{base}/{p['id']}/songs", json={"songs": [a, b]})
        c.patch(f"/api/drives/main/nodes/{s3}", json={"parent_id": self.folder_id("Music")})
        self.assertEqual([t["title"] for t in c.get(f"{base}/{p['id']}").json()["tracks"]], ["A", "B", "C"])
        # Deleting the file takes it out for good.
        c.delete(f"/api/drives/main/nodes/{s3}")
        self.assertEqual(c.get(f"{base}/{p['id']}").json()["missing"], 0)

        lists = c.get(base).json()["playlists"]
        self.assertEqual([x["name"] for x in lists], ["Trip"])
        self.assertNotIn("tracks", lists[0])
        self.assertEqual(c.delete(f"{base}/{p['id']}").status_code, 204)
        self.assertEqual(c.get(f"{base}/{p['id']}").status_code, 404)
        self.assertEqual(c.get(base).json()["playlists"], [])

    def test_m3u(self):
        c = self.c
        _, _, (a, b, s3) = self.three_songs()
        base = "/api/drives/main/music/playlists"
        p = c.post(base, json={"name": "Mix/1", "songs": [b, s3, a]}).json()
        r = c.get(f"{base}/{p['id']}/m3u")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Mix_1.m3u8", r.headers["content-disposition"])
        self.assertEqual(r.text.splitlines(), [
            "#EXTM3U", "#EXTINF:200,Band - B", "LP/b.mp3", "#EXTINF:50,Solo - C", "c.mp3",
            "#EXTINF:100,Band - A", "LP/a.mp3"])

        text = "\n".join([
            "#EXTM3U",
            "/storage/26A0-1213/Music/LP/a.mp3",      # a phone's path: matched from the end
            "file:///home/me/LP/b.mp3",
            "..\\Music\\c.flac",                     # re-encoded since
            "missing.mp3",
            "http://radio.example/stream",
        ])
        r = c.post(f"{base}/import", json={"name": "Imported", "text": text})
        self.assertEqual(r.status_code, 201, r.text)
        out = r.json()
        self.assertEqual((out["entries"], out["missing"], out["ambiguous"]), (4, ["missing.mp3"], []))
        tracks = c.get(f"{base}/{out['playlist']['id']}").json()["tracks"]
        self.assertEqual([t["title"] for t in tracks], ["A", "B", "C"])

        # Two songs of one name: the path decides, and where it can't, neither is taken.
        other = self.folder("Other", self.folder_id("Music"))
        twin = self.put("a.mp3", b"x", other, title="A2", duration=10)
        out = c.post(f"{base}/import", json={"name": "Twins", "text": "Other/a.mp3\nLP/a.mp3\nx/a.mp3\n"}).json()
        tracks = c.get(f"{base}/{out['playlist']['id']}").json()["tracks"]
        self.assertEqual([t["id"] for t in tracks], [twin, a])
        self.assertEqual(out["ambiguous"], ["x/a.mp3"])

        self.assertEqual(c.post(f"{base}/import", json={"name": "x", "text": "#EXTM3U\n"}).status_code, 400)
        self.assertEqual(c.post(f"{base}/import", json={"name": "x", "text": "nothing.mp3"}).status_code, 400)

    def test_queues(self):
        c = self.c
        _, _, (a, b, s3) = self.three_songs()
        base = "/api/drives/main/music/queues"
        self.assertEqual(c.get("/api/drives/main/music/queue").json(), {"queue": None})

        r = c.post(base, json={"songs": [a, b], "index": 1, "position": 12.5, "source": "album", "label": "album LP"})
        self.assertEqual(r.status_code, 201, r.text)
        first = r.json()
        self.assertEqual((first["count"], first["index"], first["position"], first["current"]), (2, 1, 12.5, True))

        # The same source again replaces it; another source starts a new one.
        again = c.post(base, json={"songs": [b, a, s3], "source": "album", "label": "album LP"}).json()
        self.assertEqual((again["id"], again["count"]), (first["id"], 3))
        self.assertGreater(again["revision"], first["revision"])
        second = c.post(base, json={"songs": [s3], "source": "search", "label": "search “c”"}).json()
        self.assertNotEqual(second["id"], first["id"])
        listed = c.get(base).json()
        self.assertEqual(listed["total"], 2)
        self.assertEqual([(q["id"], q["current"]) for q in listed["queues"]],
                         [(second["id"], True), (first["id"], False)])
        self.assertEqual(listed["queues"][1]["label"], "album LP")

        # Starring an old queue leaves the current one current; editing it makes it current.
        r = c.patch(f"{base}/{first['id']}", json={"starred": True})
        self.assertEqual((r.json()["starred"], r.json()["current"]), (True, False))
        r = c.patch(f"{base}/{first['id']}", json={"index": 2, "position": 3})
        self.assertTrue(r.json()["current"])
        cur = c.get("/api/drives/main/music/queue").json()["queue"]
        self.assertEqual((cur["id"], cur["index"], cur["position"]), (first["id"], 2, 3))
        self.assertEqual([s["title"] for s in cur["songs"]], ["B", "A", "C"])

        # Shuffled: the order it was made in comes back with it, until shuffle is off.
        c.patch(f"{base}/{first['id']}", json={"songs": [s3, b, a], "original": [b, a, s3], "index": 0})
        cur = c.get("/api/drives/main/music/queue").json()["queue"]
        self.assertEqual(cur["original"], [b, a, s3])
        c.patch(f"{base}/{first['id']}", json={"original": None})
        self.assertIsNone(c.get(f"{base}/{first['id']}").json()["original"])

        # Resuming a past queue makes it current.
        r = c.post(f"{base}/{second['id']}/resume")
        self.assertEqual((r.json()["current"], [s["title"] for s in r.json()["songs"]]), (True, ["C"]))
        self.assertEqual(c.get("/api/drives/main/music/queue").json()["queue"]["id"], second["id"])

        # A song that leaves the library drops out, and where playback is moves with it.
        c.patch(f"{base}/{first['id']}", json={"songs": [a, b, s3], "index": 2, "position": 9})
        c.patch(f"/api/drives/main/nodes/{a}", json={"parent_id": None})
        q = c.get(f"{base}/{first['id']}").json()
        self.assertEqual((q["count"], q["index"], q["position"]), (2, 1, 9))
        c.patch(f"{base}/{first['id']}", json={"index": 0, "position": 9})
        q = c.get(f"{base}/{first['id']}").json()
        self.assertEqual((q["index"], q["position"]), (0, 0))   # what was playing is gone

        self.assertEqual(c.delete(f"{base}/{second['id']}").status_code, 204)
        self.assertEqual(c.get(f"{base}/{second['id']}").status_code, 404)
        self.assertEqual(c.post(base, json={"songs": [b] * 2001}).status_code, 422)

    def test_old_queues_are_pruned(self):
        from app.music import queues
        _, _, (a, _, _) = self.three_songs()
        base = "/api/drives/main/music/queues"
        keep, queues.KEEP = queues.KEEP, 3
        try:
            starred = self.c.post(base, json={"songs": [a], "source": "album", "label": "starred"}).json()["id"]
            self.c.patch(f"{base}/{starred}", json={"starred": True})
            made = [self.c.post(base, json={"songs": [a], "source": "album", "label": f"q{i}"}).json()["id"]
                    for i in range(5)]
            left = [q["id"] for q in self.c.get(base).json()["queues"]]
            self.assertEqual(left, made[:1:-1] + [starred])
        finally:
            queues.KEEP = keep



    def test_searching_the_whole_drive(self):
        get = lambda **q: self.c.get("/api/drives/main/search/library", params=q)
        music, trips = self.folder("Songs"), self.folder("Coast")
        for i in range(3):
            self.put(f"{i}.mp3", bytes([i]) * 50, music, title=f"Wave {i}", artist="Coast Band", album="Sea")
        beach = self.put("beach.png", png(), trips)
        self.c.post("/api/drives/main/albums", json={"name": "Coast days", "ids": [beach]})
        found = get(q="coast").json()   # no music library yet
        self.assertEqual(found["totals"], {"people": 0, "photo_albums": 1, "songs": 0, "albums": 0, "artists": 0})
        self.assertEqual((found["photo_albums"][0]["name"], found["photo_albums"][0]["count"], found["songs"]), ("Coast days", 1, []))
        self.assertTrue(found["photos"])
        self.library([music])
        found = get(q="COAST", limit=2).json()
        self.assertEqual((found["totals"]["songs"], [s["title"] for s in found["songs"]]), (3, ["Wave 0", "Wave 1"]))
        self.assertEqual((found["artists"][0]["name"], found["albums"][0]["name"]), ("Coast Band", "Sea"))
        self.assertEqual(sum(get(q="caost").json()["totals"].values()), 0)
        self.assertEqual(get(q="caost", fuzzy="true").json()["totals"], found["totals"])
        self.assertEqual((get(q=" ").status_code, get(q="x", limit=0).status_code), (422, 422))

    def test_which_files_are_songs(self):
        among = lambda ids: [x["id"] for x in self.c.post("/api/drives/main/music/songs/among", json={"ids": ids}).json()["songs"]]
        inside, outside = self.folder("Music"), self.folder("Voice notes")
        a, b = self.put("a.mp3", b"a" * 50, inside, title="A"), self.put("b.mp3", b"b" * 50, inside)
        c, text = self.put("c.mp3", b"c" * 50, outside), self.put("d.txt", b"d", inside)
        self.assertEqual(among([a]), [])   # no library
        self.library([inside])
        self.assertEqual(among([b, c, text, "gone", a, b]), [b, a])

    def test_automatic_requests_dont_put_off_the_idle_lock(self):
        sessions = self._client.app.state.sessions
        now = [sessions._clock()]
        sessions._clock = lambda: now[0]
        self.assertEqual(self.c.get("/api/drives").status_code, 200)
        for headers, step, status in (({}, 1000, 200), ({"X-Tgdrive-Automatic": "1"}, 1000, 200),
                                      ({"X-Tgdrive-Automatic": "1"}, 1000, 401)):
            now[0] += step
            self.assertEqual(self.c.get("/api/drives", headers=headers).status_code, status)

class TagReaderTest(unittest.IsolatedAsyncioTestCase):
    async def read(self, data: bytes, name="x.mp3"):
        calls = []

        async def fetch(start, end):
            calls.append((start, end))
            return data[start:end]

        result = await tags.read(fetch, len(data), name)
        return result, calls

    async def test_large_file_reads_only_its_ends(self):
        data = mp3(seconds=600, title="Long", cover=png())
        (fields, picture), calls = await self.read(data)
        self.assertEqual(fields["title"], "Long")
        self.assertAlmostEqual(fields["duration"], 600, delta=6)   # estimated from the bitrate
        self.assertTrue(picture.startswith(b"\x89PNG"))
        self.assertLessEqual(sum(e - s for s, e in calls), tags.HEAD + tags.TAIL)

    async def test_tags_far_from_the_ends(self):
        # A cover larger than what is read first: fetched in further rounds.
        big = os.urandom(600 * 1024)
        data = mp3(seconds=30, title="Big cover", cover=b"\x89PNG" + big)
        (fields, picture), calls = await self.read(data)
        self.assertEqual(fields["title"], "Big cover")
        self.assertEqual(len(picture), len(big) + 4)
        self.assertGreater(len(calls), 2)

    async def test_not_audio(self):
        (fields, picture), _ = await self.read(os.urandom(5000), "x.flac")
        self.assertEqual((fields, picture), ({}, None))

    def test_positions_and_years(self):
        self.assertEqual(tags._position("03"), "3")
        self.assertEqual(tags._position(" 3 / 12"), "3/12")
        self.assertIsNone(tags._position("0"))
        self.assertIsNone(tags._position("side A"))
        self.assertEqual(tags._year("2021-05-01T00:00:00Z"), 2021)
        self.assertIsNone(tags._year("unknown"))


if __name__ == "__main__":
    unittest.main()


class M3uTest(unittest.TestCase):
    def test_parse(self):
        from app.music.playlists import parse_m3u
        text = "﻿#EXTM3U\r\n#EXTINF:10,X\r\n  a b.mp3  \r\n\r\nfile:///x/%C3%A9.flac\r\nhttps://x/y\r\n"
        self.assertEqual(parse_m3u(text), ["a b.mp3", "/x/é.flac"])

    def test_export_relative_to_the_shared_folder(self):
        from app.music.playlists import export_m3u
        one = export_m3u([(["Music", "x.mp3"], None, None, "X")])
        self.assertEqual(one.splitlines()[1:], ["#EXTINF:-1,X", "x.mp3"])
        two = export_m3u([(["M", "A", "1.mp3"], 1.4, "a", "1"), (["M", "A", "B", "2.mp3"], 2.6, None, "2")])
        self.assertEqual(two.splitlines()[1:], ["#EXTINF:1,a - 1", "1.mp3", "#EXTINF:3,2", "B/2.mp3"])
