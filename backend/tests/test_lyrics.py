"""Lyrics: LRC and plain text parsed, found in a song's tags or an .lrc file
next to it, through the web API and the Subsonic API."""
import io
import os
import tempfile
import time
import unittest

try:
    from fastapi.testclient import TestClient
    from mutagen.id3 import ID3, SYLT, TIT2, TPE1, USLT
except ImportError:
    raise unittest.SkipTest("fastapi or mutagen is not installed")

from app import crypto
from app.config import Config
from app.music import lyrics
from app.server import create_app

from .test_music import flac, mp3

crypto.KDF_PARAMS = {"alg": "argon2id", "t": 1, "m_kib": 64, "p": 1}  # fast, tests only

LRC = """[ar:Band]
[ti:Song]
[offset:+250]
[00:01.00]First line
[00:05.5][00:20.25]Chorus <00:06.00>with <00:06.50>words
[00:10.123]Third
"""


def tagged_mp3(*frames, title="Song", artist="Band") -> bytes:
    """An MP3 whose ID3 tag has these frames as well as its title and artist."""
    out = io.BytesIO(mp3())
    tag = ID3(out)
    tag.add(TIT2(encoding=3, text=title))
    tag.add(TPE1(encoding=3, text=artist))
    for frame in frames:
        tag.add(frame)
    out.seek(0)
    tag.save(out)
    return out.getvalue()


class ParseTest(unittest.TestCase):
    def test_lrc(self):
        got = lyrics.parse(LRC)
        self.assertTrue(got["synced"])
        self.assertEqual(got["offset"], 250)
        self.assertEqual(got["lang"], "und")
        self.assertEqual((got["displayArtist"], got["displayTitle"]), ("Band", "Song"))
        self.assertEqual(got["line"], [
            {"start": 1000, "value": "First line"},
            {"start": 5500, "value": "Chorus with words"},
            {"start": 10123, "value": "Third"},
            {"start": 20250, "value": "Chorus with words"},
        ])

    def test_plain(self):
        got = lyrics.parse("\n\nOne\r\nTwo\n\nThree\n\n", "ENG")
        self.assertEqual(got, {"lang": "eng", "synced": False,
                               "line": [{"value": "One"}, {"value": "Two"}, {"value": ""}, {"value": "Three"}]})
        self.assertIsNone(lyrics.parse("  \n\n"))
        self.assertIsNone(lyrics.parse("[00:01.00]\n[00:02.00]"))
        self.assertEqual(lyrics.plain_text(lyrics.parse(LRC)), "First line\nChorus with words\nThird\nChorus with words")


class LyricsApiTest(unittest.TestCase):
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
        r = self.c.post("/api/drives/main/folders", json={"name": "Music", "parent_id": None})
        self.music = r.json()["id"]

    def tearDown(self):
        self._client.__exit__(None, None, None)
        self.tmp.cleanup()

    def put(self, name, data):
        r = self.c.put("/api/drives/main/files", params={"filename": name, "parent": self.music}, content=data)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def library(self):
        r = self.c.put("/api/drives/main/music", json={"folders": [self.music], "min_size": 0})
        self.assertEqual(r.status_code, 200, r.text)

    def lyrics(self, song):
        r = self.c.get(f"/api/drives/main/music/lyrics/{song}")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["lyrics"]

    def test_from_tags_and_files(self):
        plain = self.put("plain.mp3", tagged_mp3(USLT(encoding=3, lang="eng", desc="", text="Hello\nWorld")))
        synced = self.put("synced.mp3", tagged_mp3(
            SYLT(encoding=3, lang="eng", format=2, type=1, desc="", text=[("Hi", 1000), ("There", 2500)])))
        lrc_in_tag = self.put("lrc.mp3", tagged_mp3(USLT(encoding=3, lang="xxx", desc="", text=LRC)))
        vorbis = self.put("vorbis.flac", flac(title="F", lyrics="Line one\nLine two"))
        beside = self.put("01 Beside.mp3", tagged_mp3(USLT(encoding=3, lang="eng", desc="", text="From the tag")))
        self.put("01 beside.LRC", b"\xef\xbb\xbf[00:03.00]From the file")
        none = self.put("none.mp3", tagged_mp3())
        self.library()

        self.assertEqual(self.lyrics(plain), [{"lang": "eng", "synced": False,
                                               "line": [{"value": "Hello"}, {"value": "World"}]}])
        self.assertEqual(self.lyrics(synced), [{"lang": "eng", "synced": True, "offset": 0,
                                                "line": [{"start": 1000, "value": "Hi"},
                                                         {"start": 2500, "value": "There"}]}])
        got = self.lyrics(lrc_in_tag)[0]
        self.assertTrue(got["synced"])
        self.assertEqual(got["lang"], "und")
        self.assertEqual(self.lyrics(vorbis)[0]["line"], [{"value": "Line one"}, {"value": "Line two"}])
        # An .lrc file of the same name (case aside) comes before the tag's plain lyrics.
        both = self.lyrics(beside)
        self.assertEqual([x["synced"] for x in both], [True, False])
        self.assertEqual(both[0]["line"], [{"start": 3000, "value": "From the file"}])
        self.assertEqual(self.lyrics(none), [])
        self.assertEqual(self.c.get("/api/drives/main/music/lyrics/nope").status_code, 404)

    def test_subsonic(self):
        song = self.put("song.mp3", tagged_mp3(USLT(encoding=3, lang="eng", desc="", text="Hello\nWorld"),
                                                title="Song", artist="Band; Guest"))
        self.library()
        key = self.c.post("/api/drives/main/music/access/keys",
                          json={"name": "phone", "password": "master-pw"}).json()["secret"]
        # Read its tags, so getLyrics can find it by title and artist.
        self.c.post("/api/drives/main/music/scan", json={})
        for _ in range(200):
            job = self.c.get("/api/drives/main/music").json()["scan"]
            if job and job["state"] == "done":
                break
            time.sleep(0.02)

        def rest(method, **params):
            r = self.c.get(f"/rest/{method}", params={"f": "json", "c": "Tests", "apiKey": key, **params})
            body = r.json()["subsonic-response"]
            self.assertEqual(body["status"], "ok", body)
            return body

        names = [e["name"] for e in rest("getOpenSubsonicExtensions")["openSubsonicExtensions"]]
        self.assertIn("songLyrics", names)
        found = rest("getLyricsBySongId", id=song)["lyricsList"]["structuredLyrics"]
        self.assertEqual(found, [{"displayArtist": "Band; Guest", "displayTitle": "Song", "lang": "eng",
                                  "synced": False, "line": [{"value": "Hello"}, {"value": "World"}]}])
        self.assertEqual(rest("getLyrics", artist="guest", title="song")["lyrics"],
                         {"artist": "Band; Guest", "title": "Song", "value": "Hello\nWorld"})
        self.assertEqual(rest("getLyrics", artist="Nobody", title="Song")["lyrics"], {})
        xml = self.c.get("/rest/getLyricsBySongId", params={"c": "Tests", "apiKey": key, "id": song}).text
        self.assertIn('<structuredLyrics displayArtist="Band; Guest" displayTitle="Song" lang="eng" synced="false">', xml)
        self.assertIn("<line>Hello</line>", xml)


if __name__ == "__main__":
    unittest.main()
