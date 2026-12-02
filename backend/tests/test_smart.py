"""Smart playlists: rules checked and kept, the songs they pick, and how the
web API and the Subsonic API show them. End to end through FastAPI's
TestClient on the local transport; the history is written straight into
the database, at chosen times."""
import time
import unittest

from app.music import smart
from app.storage import StorageError

from .test_mixes import DAY, Base


class RulesTest(unittest.TestCase):
    def test_check(self):
        kept = smart.check({"rules": [{"field": "genre", "op": "contains", "value": "  hip   hop "},
                                      {"field": "year", "min": 1990},
                                      {"field": "starred"}]})
        self.assertEqual(kept, {"match": "all", "sort": "random", "desc": False, "limit": None, "rules": [
            {"field": "genre", "op": "contains", "value": "hip hop"},
            {"field": "year", "min": 1990},
            {"field": "starred", "value": True}]})
        self.assertEqual(smart.check({})["rules"], [])
        for bad in (
            {"match": "some"},
            {"rules": [{"field": "mood"}]},
            {"rules": [{"field": "genre", "op": "is"}]},
            {"rules": [{"field": "genre", "op": "like", "value": "x"}]},
            {"rules": [{"field": "year"}]},
            {"rules": [{"field": "year", "min": 2000, "max": 1990}]},
            {"rules": [{"field": "plays", "min": 5, "max": 2}]},
            {"rules": [{"field": "not_played"}]},
            {"rules": [{"field": "rating", "min": 6}]},
            {"rules": [{"field": "rating", "min": True}]},
            {"rules": [{"field": "starred", "value": "yes"}]},
            {"sort": "mood"},
            {"limit": 0},
            {"rules": [{"field": "starred"}] * (smart.MAX_RULES + 1)},
        ):
            with self.subTest(bad=bad), self.assertRaises(StorageError):
                smart.check(bad)


class SmartPlaylistsTest(Base):
    def setUp(self):
        super().setUp()
        music = self.folder("Music")
        self.a = self.put("a.mp3", music, title="Alpha", artist="Ann feat. Bo", album="One", genre="Rock; Pop", year=1994)
        self.b = self.put("b.mp3", music, title="Beta", artist="Ann", album="One", genre="Rock", year=1999)
        self.c_ = self.put("c.mp3", music, title="Gamma", artist="Cal", album="Two", genre="Jazz", year=1960)
        self.d = self.put("d.mp3", music, title="Delta", artist="Dee", album="Three", genre="Hard Rock", year=2010)
        self.library([music])
        self.now = time.time()

    def make(self, rules, name="Smart", status=201):
        r = self.c.post("/api/drives/main/music/playlists", json={"name": name, "rules": rules})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def ids(self, playlist):
        return [t["id"] for t in playlist["tracks"]]

    def picked(self, rules):
        return self.ids(self.make(rules))

    def test_text_rules(self):
        by_title = {"sort": "title"}
        self.assertEqual(self.picked({**by_title, "rules": [{"field": "genre", "op": "is", "value": "rock"}]}),
                         [self.a, self.b])
        self.assertEqual(self.picked({**by_title, "rules": [{"field": "genre", "op": "contains", "value": "ROCK"}]}),
                         [self.a, self.b, self.d])
        self.assertEqual(self.picked({**by_title, "rules": [{"field": "genre", "op": "not_contains", "value": "rock"}]}),
                         [self.c_])
        # Artists are each name a tag splits into.
        self.assertEqual(self.picked({**by_title, "rules": [{"field": "artist", "op": "is", "value": "bo"}]}), [self.a])
        self.assertEqual(self.picked({**by_title, "rules": [{"field": "artist", "op": "is_not", "value": "ann"}]}),
                         [self.d, self.c_])
        self.assertEqual(self.picked({**by_title, "rules": [{"field": "album_artist", "op": "is", "value": "ann"}]}),
                         [self.a, self.b])
        self.assertEqual(self.picked({**by_title, "rules": [{"field": "title", "op": "contains", "value": "ta"}]}),
                         [self.b, self.d])

    def test_match_any_all_sort_and_limit(self):
        rules = [{"field": "year", "max": 1970}, {"field": "genre", "op": "is", "value": "pop"}]
        self.assertEqual(self.picked({"match": "any", "rules": rules, "sort": "year"}), [self.c_, self.a])
        self.assertEqual(self.picked({"match": "all", "rules": rules}), [])
        self.assertEqual(self.picked({"rules": [{"field": "year", "min": 1990, "max": 1999}], "sort": "year",
                                      "desc": True}), [self.b, self.a])
        everything = self.picked({"sort": "year", "limit": 3})
        self.assertEqual(everything, [self.c_, self.a, self.b])
        # Random: every song, in the same order each time on one day.
        p = self.make({"sort": "random"})
        self.assertEqual(sorted(self.ids(p)), sorted([self.a, self.b, self.c_, self.d]))
        again = self.get(f"playlists/{p['id']}")
        self.assertEqual(self.ids(again), self.ids(p))

    def test_history_and_marks(self):
        now = self.now
        for k in range(3):
            self.listen(self.a, now - k * DAY - 60)
        self.listen(self.b, now - 40 * DAY)
        self.listen(self.b, now - 41 * DAY)
        self.listen(self.b, now - 42 * DAY)
        self.c.post("/api/drives/main/music/star", json={"songs": [self.c_]})
        self.c.put(f"/api/drives/main/music/ratings/{self.d}", json={"rating": 4})
        title = {"sort": "title"}
        self.assertEqual(self.picked({**title, "rules": [{"field": "plays", "min": 3, "days": 7}]}), [self.a])
        self.assertEqual(self.picked({**title, "rules": [{"field": "plays", "min": 3}]}), [self.a, self.b])
        self.assertEqual(self.picked({**title, "rules": [{"field": "plays", "max": 0}]}), [self.d, self.c_])
        self.assertEqual(self.picked({**title, "rules": [{"field": "not_played", "days": 30}]}),
                         [self.b, self.d, self.c_])
        self.assertEqual(self.picked({**title, "rules": [{"field": "starred"}]}), [self.c_])
        self.assertEqual(self.picked({**title, "rules": [{"field": "starred", "value": False}]}),
                         [self.a, self.b, self.d])
        self.assertEqual(self.picked({**title, "rules": [{"field": "rating", "min": 4}]}), [self.d])
        self.assertEqual(self.picked({**title, "rules": [{"field": "added", "days": 1}]}),
                         [self.a, self.b, self.d, self.c_])
        self.assertEqual(self.picked({"sort": "plays", "desc": True, "limit": 2}), [self.a, self.b])
        self.assertEqual(self.picked({"sort": "last_played", "desc": True, "limit": 2}), [self.a, self.b])

    def test_follows_changes(self):
        p = self.make({"rules": [{"field": "starred"}]})
        self.assertEqual(p["songs"], 0)
        self.assertEqual(p["kind"], "smart")
        self.assertEqual(p["rules"]["rules"], [{"field": "starred", "value": True}])
        self.c.post("/api/drives/main/music/star", json={"songs": [self.b]})
        p = self.get(f"playlists/{p['id']}")
        self.assertEqual(self.ids(p), [self.b])
        self.assertIsNone(p["tracks"][0]["added_at"])
        # Its rules change; the list of playlists shows its count.
        r = self.c.patch(f"/api/drives/main/music/playlists/{p['id']}",
                         json={"rules": {"rules": [{"field": "artist", "op": "is", "value": "ann"}], "sort": "title"}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.ids(r.json()), [self.a, self.b])
        listed = {x["id"]: x for x in self.get("playlists")["playlists"]}
        self.assertEqual(listed[p["id"]]["songs"], 2)
        # Exported as M3U like any playlist.
        text = self.c.get(f"/api/drives/main/music/playlists/{p['id']}/m3u").text
        self.assertEqual([line for line in text.splitlines() if not line.startswith("#")], ["a.mp3", "b.mp3"])

    def test_songs_come_from_the_rules(self):
        p = self.make({})
        base = f"/api/drives/main/music/playlists/{p['id']}/songs"
        self.assertEqual(self.c.put(base, json={"songs": [self.a]}).status_code, 400)
        self.assertEqual(self.c.post(base, json={"songs": [self.a]}).status_code, 400)
        r = self.c.post("/api/drives/main/music/playlists", json={"name": "X", "songs": [self.a], "rules": {}})
        self.assertEqual(r.status_code, 400)
        # A manual playlist has no rules to change.
        manual = self.c.post("/api/drives/main/music/playlists", json={"name": "M", "songs": [self.a]}).json()
        r = self.c.patch(f"/api/drives/main/music/playlists/{manual['id']}", json={"rules": {}})
        self.assertEqual(r.status_code, 400)
        # Rules that don't make sense.
        self.make({"rules": [{"field": "year", "min": 2000, "max": 1000}]}, status=400)
        self.make({"rules": [{"field": "mood"}]}, status=422)

    def test_preview(self):
        r = self.c.post("/api/drives/main/music/playlists/preview",
                        json={"rules": [{"field": "genre", "op": "contains", "value": "rock"}], "sort": "title"})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["songs"], 3)
        self.assertEqual(body["duration"], 600)
        self.assertEqual([t["id"] for t in body["tracks"]], [self.a, self.b, self.d])
        self.assertEqual(self.get("playlists")["playlists"], [])

    def test_subsonic(self):
        key = self.c.post("/api/drives/main/music/access/keys",
                          json={"name": "phone", "password": "master-pw"}).json()["secret"]

        def rest(method, **params):
            r = self.c.get(f"/rest/{method}", params={"f": "json", "c": "Tests", "apiKey": key, **params})
            return r.json()["subsonic-response"]

        p = self.make({"rules": [{"field": "starred"}]}, name="Loved")
        listed = next(x for x in rest("getPlaylists")["playlists"]["playlist"] if x["id"] == p["id"])
        self.assertTrue(listed["readonly"])
        self.assertEqual(listed["songCount"], 0)
        changed = listed["changed"]
        time.sleep(1.1)
        rest("star", id=self.c_)
        got = rest("getPlaylist", id=p["id"])["playlist"]
        self.assertEqual([e["id"] for e in got["entry"]], [self.c_])
        self.assertGreater(got["changed"], changed)   # the app knows to fetch it again
        # Its songs can't be changed from an app; its name can.
        self.assertEqual(rest("updatePlaylist", playlistId=p["id"], songIdToAdd=self.a)["error"]["code"], 50)
        self.assertEqual(rest("createPlaylist", playlistId=p["id"], songId=self.a)["error"]["code"], 50)
        self.assertEqual(rest("updatePlaylist", playlistId=p["id"], name="Loved most")["status"], "ok")
        self.assertEqual(rest("getPlaylist", id=p["id"])["playlist"]["name"], "Loved most")


if __name__ == "__main__":
    unittest.main()
