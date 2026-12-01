"""Mixes, the Home page, similar songs and importing a Namida backup. End to
end through FastAPI's TestClient on the local transport; the history is
written straight into the database, at chosen times."""
import io
import json
import os
import sqlite3
import struct
import tempfile
import time
import unittest
import uuid
import zipfile

try:
    from fastapi.testclient import TestClient
except ImportError:
    raise unittest.SkipTest("fastapi is not installed")

from app import crypto
from app.config import Config
from app.music import namida
from app.server import create_app

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only

DAY = 86400


class Base(unittest.TestCase):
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
        self.conn = self.c.app.state.store.conn
        self.drive_id = self.conn.execute("SELECT id FROM drives WHERE name = 'main'").fetchone()[0]

    def tearDown(self):
        self._client.__exit__(None, None, None)
        self.tmp.cleanup()

    def folder(self, name, parent=None):
        r = self.c.post("/api/drives/main/folders", json={"name": name, "parent_id": parent})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def put(self, name, parent=None, size=2000, **info):
        r = self.c.put("/api/drives/main/files", params={"filename": name, **({"parent": parent} if parent else {})},
                       content=b"x" * size)
        self.assertEqual(r.status_code, 201, r.text)
        node = r.json()["id"]
        info.setdefault("title", os.path.splitext(name)[0].upper())
        info.setdefault("duration", 200)
        r = self.c.put(f"/api/drives/main/files/{node}/info", json=info)
        self.assertEqual(r.status_code, 200, r.text)
        return node

    def library(self, folders, **settings):
        r = self.c.put("/api/drives/main/music", json={"folders": folders, "min_size": 0, **settings})
        self.assertEqual(r.status_code, 200, r.text)

    def listen(self, song, at):
        with self.conn:
            self.conn.execute(
                "INSERT INTO plays (id, drive_id, node_id, started_at, listened_ms, duration_ms, counted, source, "
                "client) VALUES (?, ?, ?, ?, 200000, 200000, 1, 'album', 'web')",
                (uuid.uuid4().hex, self.drive_id, song, int(at)))
        self.c.app.state.history.version += 1

    def get(self, path, **params):
        r = self.c.get(f"/api/drives/main/music/{path}", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class MixesTest(Base):
    def setUp(self):
        super().setUp()
        music = self.folder("Music")
        self.a = self.put("a.mp3", music, artist="Ann", album="One", genre="Rock", year=2000)
        self.b = self.put("b.mp3", music, artist="Ann", album="One", genre="Rock", year=2000)
        self.c_ = self.put("c.mp3", music, artist="Cal", album="Two", genre="Jazz", year=1960)
        self.d = self.put("d.mp3", music, artist="Dee", album="Three", genre="Pop", year=2010)
        self.e = self.put("e.mp3", music, artist="Eve", album="Four", genre="Pop", year=2011)
        self.library([music])
        self.now = time.time()

    def mixes(self, **params):
        return {m["id"]: m for m in self.get("home", **params)["mixes"]}

    def songs(self, mix_id, **params):
        return [s["id"] for s in self.get(f"mixes/{mix_id}", **params)["tracks"]]

    def test_with_no_history(self):
        home = self.get("home")
        self.assertFalse(home["listened"])
        order = [m["id"] for m in home["mixes"]]
        # Supremacy only while something plays; empty mixes go last, in their order.
        self.assertNotIn("mix-supremacy", order)
        self.assertEqual(order, ["mix-discover", "mix-random", "mix-recommended", "mix-top-recents", "mix-now-ago",
                                 "mix-lost-partners", "mix-underrated", "mix-favourites"])
        self.assertEqual(home["mixes"][0]["songs"], 5)
        self.assertEqual(self.c.get("/api/drives/main/music/mixes/mix-nope").status_code, 404)
        self.assertEqual(self.c.get("/api/drives/main/music/mixes/mix-supremacy").status_code, 404)

    def test_mixes_from_history(self):
        now = self.now
        # a: five listens in the last two days, each with b just after: Top Recents.
        for k in range(5):
            self.listen(self.a, now - 3 * 3600 - k * 30000)
            self.listen(self.b, now - 3 * 3600 - k * 30000 + 200)
        # d: four listens a year ago, ten days apart: a lost partner.
        for k in range(4):
            self.listen(self.d, now - (370 + 10 * k) * DAY)
        # e: three listens at this time of day, on other days.
        for k in (20, 40, 60):
            self.listen(self.e, now - k * DAY + 600)
        self.c.post("/api/drives/main/music/star", json={"songs": [self.c_]})

        got = self.mixes(playing=self.a)
        self.assertEqual(got["mix-supremacy"]["name"], "A Supremacy")
        # The seed, then the songs within ten listens of its listens, most often first.
        self.assertEqual(self.songs("mix-supremacy", playing=self.a)[:2], [self.a, self.b])
        # Five listens each: the one heard last comes first.
        self.assertEqual(self.songs("mix-top-recents"), [self.b, self.a])
        self.assertEqual(self.songs("mix-lost-partners"), [self.d])
        self.assertIn(self.e, self.songs("mix-now-ago"))
        self.assertEqual(self.songs("mix-favourites"), [self.c_])
        # Discover: two listens or fewer, and not a favourite: c is a favourite, e has three.
        self.assertEqual(got["mix-discover"]["songs"], 0)
        # Underrated leaves out songs added in the last week: all of them here.
        self.assertEqual(got["mix-underrated"]["songs"], 0)
        self.assertTrue({self.a, self.b} <= set(self.songs("mix-recommended")))

        # Kept until asked for afresh.
        built = got["mix-random"]["built_at"]
        self.assertEqual(self.songs("mix-random"), self.songs("mix-random"))
        self.assertEqual(self.mixes()["mix-random"]["built_at"], built)
        time.sleep(1.01)
        self.assertGreater(self.mixes(refresh=True)["mix-random"]["built_at"], built)

        home = self.get("home")
        self.assertEqual([s["id"] for s in home["recent"][:2]], [self.b, self.a])
        self.assertEqual(home["top_albums"][0]["album"]["name"], "One")
        self.assertEqual(home["top_albums"][0]["plays"], 10)
        self.assertEqual(home["top_artists"][0]["artist"]["name"], "Ann")

    def test_similar(self):
        self.listen(self.c_, self.now - DAY)
        self.listen(self.d, self.now - DAY + 100)
        got = self.get(f"similar/{self.a}")
        # b: same genre, artist, album artist and year; nothing else comes close.
        self.assertEqual([s["id"] for s in got["songs"]], [self.b])
        # d is heard next to c: that counts, with e's genre and year.
        self.assertIn(self.d, [s["id"] for s in self.get(f"similar/{self.c_}")["songs"]])
        self.assertEqual(self.c.get("/api/drives/main/music/similar/nope").status_code, 404)


# --- a Namida backup ------------------------------------------------------------------------

def zipped(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def kv_db(table: str, rows: dict[str, str]) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "db")
        conn = sqlite3.connect(path)
        conn.execute(f"CREATE TABLE {table} (key TEXT NOT NULL UNIQUE, value TEXT, PRIMARY KEY (key))")
        conn.executemany(f"INSERT INTO {table} VALUES (?, ?)", rows.items())
        conn.commit()
        conn.close()
        return open(path, "rb").read()


def binary_queue(paths, meta=None, places=None) -> bytes:
    m = json.dumps(meta).encode() if meta else b""
    out = bytes([1, 1 if places else 0]) + struct.pack("<I", len(m)) + m + struct.pack("<I", len(paths))
    for i, p in enumerate(paths):
        out += b"\x00" + (struct.pack("<I", places[i]) if places else b"")
        out += struct.pack("<I", len(p.encode())) + p.encode()
    return out


SD = "/storage/26A0-1213"


class NamidaTest(Base):
    def setUp(self):
        super().setUp()
        music = self.folder("Music")
        songs, other = self.folder("Songs", music), self.folder("Other", music)
        a, b = self.folder("A", music), self.folder("B", music)
        self.x = self.put("x.mp3", songs, artist="Ann")
        self.y = self.put("y.mp3", songs)
        self.z = self.put("z.mp3", other)
        self.w_a = self.put("w.mp3", a, size=3000)
        self.put("w.mp3", b, size=4000)
        self.put("q.mp3", a)
        self.put("q.mp3", b)
        self.music = music
        self.library([music])
        self.t0 = int(time.time() * 1000) - 10 * DAY * 1000

    def backup(self, history=None, settings=None) -> bytes:
        t0 = self.t0
        history = history or [
            (t0, f"{SD}/Songs/x.mp3"), (t0 + 1000, f"{SD}/Songs/x.mp3"),     # by path
            (t0 + 2000, "/storage/emulated/0/Download/z.mp3"),               # by file name
            (t0 + 3000, f"{SD}/C/w.mp3"),                                    # by size, from tracks.db
            (t0 + 4000, f"{SD}/C/q.mp3"),                                    # two songs match equally
            (t0 + 5000, f"{SD}/Gone/later.mp3"),                             # nothing yet
        ]
        by_day: dict[int, list] = {}
        for ms, path in history:
            by_day.setdefault(ms // (DAY * 1000), []).append({"dateAdded": ms, "track": path, "source": "local"})
        local = {
            "favs.json": json.dumps({"name": "_FAVOURITES_", "tracks": [
                {"dateAdded": t0, "track": f"{SD}/Songs/y.mp3"}, {"dateAdded": t0, "track": f"{SD}/nope.mp3"}]}),
            "latest_queue.json": binary_queue([f"{SD}/Songs/y.mp3", f"{SD}/Songs/x.mp3", f"{SD}/nope.mp3"],
                                              places=[2, 0, 1]),
            "namida_settings_extra.json": json.dumps({"lastPlayedIndex": 1}),
            "tracks.db": kv_db("tracks", {
                f"{SD}/C/w.mp3": json.dumps({"size": 3000, "durationMS": 200000}),
                f"{SD}/Gone/later.mp3": json.dumps({"title": "Later On", "originalArtist": "Lee", "size": 5000}),
            }),
            "listen_time_daily.db": kv_db("listen_time_daily", {str(t0 // (DAY * 1000)): json.dumps({"tr": 600})}),
            "total_listen.txt": json.dumps({"tr": 9000}),
            "namida_settings.json": json.dumps(settings or {
                "isTrackPlayedSecondsCount": 30, "isTrackPlayedPercentageCount": 50,
                "trackArtistsSeparators": ["&", ";"], "trackArtistsSeparatorsBlacklist": ["Simon & Garfunkel"],
                "indexMinDurationInSec": 5, "indexMinFileSizeInB": 0, "themeMode": "dark"}),
        }
        return zipped({
            "TEMPDIR_History.zip": zipped({f"{d}.json": json.dumps(v[::-1]) for d, v in by_day.items()}),
            "TEMPDIR_Queues.zip": zipped({
                f"{t0}.json": json.dumps({"source": "album", "homePageItem": None, "date": t0, "isFav": True,
                                          "tracks": [f"{SD}/Songs/x.mp3", f"{SD}/nope.mp3"]}),
                f"{t0 + 1}.json": binary_queue([f"{SD}/Other/z.mp3"], meta={
                    "source": {"s": "playlist", "t": "Road"}, "homePageItem": None, "date": t0 + 1, "isFav": False}),
                f"{t0 + 2}.json": json.dumps({"source": "search", "date": t0 + 2, "tracks": [f"{SD}/nope.mp3"]}),
            }),
            "TEMPDIR_Playlists.zip": zipped({"Road.json": json.dumps({
                "name": "Road", "creationDate": t0, "modifiedDate": t0 + 5000,
                "tracks": [{"dateAdded": t0, "track": f"{SD}/Other/z.mp3"},
                           {"dateAdded": t0, "track": f"{SD}/Songs/x.mp3"}]})}),
            "LOCAL_FILES.zip": zipped(local),
            "YOUTUBE_FILES.zip": zipped({"Youtube/yt_likes.json": b"[]"}),
        })

    def send(self, data, **params):
        return self.c.post("/api/drives/main/music/import/namida", params=params, content=data,
                           headers={"Content-Type": "application/zip"})

    def test_preview_then_import(self):
        data = self.backup()
        r = self.send(data)
        self.assertEqual(r.status_code, 200, r.text)
        report = r.json()
        self.assertEqual(report["plays"]["total"], 6)
        self.assertEqual(report["plays"]["matched"], 4)
        self.assertEqual(report["songs"]["by"], {"path": 1, "name": 1, "details": 1})
        self.assertEqual(report["plays"]["new"], 6)
        self.assertEqual([m["path"] for m in report["ambiguous"]], [f"{SD}/C/q.mp3"])
        self.assertEqual([m["path"] for m in report["missing"]], [f"{SD}/Gone/later.mp3"])
        # Two with songs here, and Namida's current queue: its newest has other songs.
        self.assertEqual(report["queues"], {"total": 4, "kept": 3, "new": 3, "latest": True})
        self.assertEqual(report["favourites"], {"total": 2, "matched": 1, "new": 1})
        self.assertEqual(report["playlists"], [{"name": "Road", "songs": 2, "matched": 2, "exists": False}])
        self.assertEqual(report["listen_time"], {"days": 1, "seconds": 600, "total": 9000})
        self.assertEqual(report["settings_changes"]["listen_seconds"], 30)
        self.assertEqual(report["settings_changes"]["artist_keep"], ["Simon & Garfunkel"])
        self.assertNotIn("themeMode", report["settings"])
        # A preview writes nothing.
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0], 0)
        self.assertEqual(self.get("")["settings"]["listen_seconds"], 40)

        r = self.send(data, commit="true")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["imported"], {"plays": 6, "queues": 3, "favourites": 1, "playlists": 1, "days": 1})
        settings = self.get("")["settings"]
        self.assertEqual((settings["listen_seconds"], settings["artist_separators"]), (30, ["&", ";"]))

        history = self.get("history", order="oldest")["plays"]
        self.assertEqual([p["song"] and p["song"]["id"] for p in history[:4]], [self.x, self.x, self.z, self.w_a])
        self.assertEqual(history[0]["client"], "namida")
        # The one that matched nothing shows what Namida knew of it.
        self.assertEqual((history[5]["song"]["title"], history[5]["song"]["missing"]), ("Later On", True))
        self.assertEqual(self.get("songs", sort="plays", desc="true")["songs"][0]["plays"], 2)

        queues = self.get("queues")["queues"]
        # Namida's current queue is the newest, and the current one here.
        current = self.get("queue")["queue"]
        self.assertEqual([s["id"] for s in current["songs"]], [self.y, self.x])
        self.assertEqual(current["original"], [self.x, self.y])   # unshuffled order, from each song's place
        self.assertEqual(current["index"], 1)
        labels = {q["label"]: q for q in queues}
        self.assertEqual(set(labels), {"queue", "playlist Road", "album"})
        self.assertTrue(labels["album"]["starred"])
        self.assertEqual(labels["playlist Road"]["source"], "playlist")

        self.assertEqual([s["id"] for s in self.get("starred")["songs"]], [self.y])
        road = self.get("playlists")["playlists"][0]
        self.assertEqual((road["name"], road["songs"]), ("Road", 2))
        day = time.strftime("%Y-%m-%d", time.gmtime(self.t0 // 1000))
        self.assertEqual([d["seconds"] for d in self.get("days")["days"] if d["day"] == day], [600])

        # Again: nothing twice, and the day's time replaced, not added to.
        r = self.send(data, commit="true")
        self.assertEqual(r.json()["plays"]["new"], 0)
        self.assertEqual(r.json()["imported"], {"plays": 0, "queues": 0, "favourites": 0, "playlists": 0, "days": 1})
        self.assertEqual([d["seconds"] for d in self.get("days")["days"] if d["day"] == day], [600])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0], 6)

        # The play that matched nothing matches once its song is in the library.
        self.assertEqual(self.get("home")["unmatched"], 2)   # later.mp3, and the ambiguous q.mp3
        gone = self.folder("Gone", self.music)
        later = self.put("later.mp3", gone)
        self.assertEqual(self.get("home")["unmatched"], 1)
        self.assertEqual(self.get("history")["plays"][0]["song"]["id"], later)
        raw = self.conn.execute("SELECT orphan_enc FROM plays WHERE node_id = ?", (later,)).fetchone()[0]
        self.assertIsNone(raw)

    def test_prefix_and_no_settings(self):
        # Two x.mp3 in different places: only the prefix tells them apart.
        elsewhere = self.folder("Backup")
        self.folder("Songs", elsewhere)
        self.library([""])
        r = self.send(self.backup(history=[(self.t0, f"{SD}/Songs/y.mp3")]), commit="true", settings="false",
                      prefix="Music")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["songs"]["by"]["path"], 1)
        self.assertEqual(r.json()["settings_changes"], {})
        self.assertEqual(self.get("")["settings"]["listen_seconds"], 40)

    def test_orphan_paths_are_sealed(self):
        self.send(self.backup(), commit="true")
        raw = self.conn.execute("SELECT orphan_enc FROM plays WHERE node_id IS NULL").fetchone()[0]
        self.assertNotIn(b"later", raw)

    def test_not_a_backup(self):
        self.assertEqual(self.send(b"not a zip").status_code, 400)
        self.assertEqual(self.send(zipped({"readme.txt": b"hi"})).status_code, 400)
        bad = zipped({"TEMPDIR_History.zip": zipped({"1.json": b"{nope"})})
        self.assertEqual(self.send(bad).status_code, 400)


class BinaryQueueTest(unittest.TestCase):
    def test_round_trip(self):
        meta, paths, places = namida.parse_binary_queue(binary_queue(["/a", "/ü"], meta={"date": 5}, places=[1, 0]))
        self.assertEqual((meta, paths, places), ({"date": 5}, ["/a", "/ü"], [1, 0]))
        self.assertEqual(namida.parse_binary_queue(binary_queue(["/a"]))[2], None)
        with self.assertRaises(namida.BadBackup):
            namida.parse_binary_queue(binary_queue(["/abc"])[:-2])

    def test_storage_roots(self):
        for path in ("/storage/emulated/0/Music/a.mp3", "/storage/26A0-1213/Music/a.mp3", "/sdcard/Music/a.mp3"):
            self.assertEqual(namida.strip_root(path), "Music/a.mp3")
