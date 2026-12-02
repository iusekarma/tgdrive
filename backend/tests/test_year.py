"""Your year: a calendar year of listening summed up, in the listener's
time zone."""
import calendar
import unittest

from app.music import year

from .test_mixes import Base


def at(y, m, d, hour=12, minute=0, tz=0):
    """Unix time of a local time `tz` minutes east of UTC."""
    return calendar.timegm((y, m, d, hour, minute, 0)) - tz * 60


class StreakTest(unittest.TestCase):
    def test_streak(self):
        self.assertIsNone(year._streak([]))
        self.assertEqual(year._streak(["2026-01-01", "2026-01-02", "2026-01-04", "2026-01-05", "2026-01-06"]),
                         {"days": 3, "from": "2026-01-04", "to": "2026-01-06"})
        self.assertEqual(year._streak(["2025-12-31", "2026-01-01"])["days"], 2)


class YearTest(Base):
    def setUp(self):
        super().setUp()
        music = self.folder("Music")
        self.a = self.put("a.mp3", music, artist="Ann", album="One", genre="Rock", duration=200)
        self.b = self.put("b.mp3", music, artist="Ann; Bo", album="One", genre="Rock", duration=200)
        self.c_ = self.put("c.mp3", music, artist="Cal", album="Two", genre="Jazz", duration=200)
        self.library([music])

    def year(self, y, **params):
        return self.get(f"year/{y}", **params)

    def test_a_year(self):
        # 2025: a once. 2026: a 3 times over 3 days in a row, b twice in March, c in the first
        # minutes of 1 January in UTC+2 (still 2025 in UTC).
        self.listen(self.a, at(2025, 6, 1))
        for d in (10, 11, 12):
            self.listen(self.a, at(2026, 2, d, hour=20))
        self.listen(self.b, at(2026, 3, 1, hour=9))
        self.listen(self.b, at(2026, 3, 1, hour=10))
        self.listen(self.c_, at(2026, 1, 1, 0, 30, tz=120))
        for day, seconds in (("2026-02-10", 200), ("2026-02-11", 200), ("2026-02-12", 200),
                             ("2026-03-01", 400), ("2026-01-01", 200)):
            self.conn.execute("INSERT INTO listen_days (drive_id, day, seconds) VALUES (?, ?, ?)",
                              (self.drive_id, day, seconds))
        self.conn.commit()

        y = self.year(2026, tz=120)
        self.assertEqual(y["years"], [2025, 2026])
        self.assertEqual((y["plays"], y["seconds"], y["days"]), (6, 1200, 5))
        self.assertEqual((y["songs"], y["albums"], y["artists"]), (3, 2, 3))
        # a was heard in 2025; b and c, and the artists Bo and Cal, are new.
        self.assertEqual((y["new_songs"], y["new_artists"]), (2, 2))
        self.assertEqual([(x["song"]["id"], x["plays"]) for x in y["top_songs"]], [(self.a, 3), (self.b, 2), (self.c_, 1)])
        self.assertEqual([(x["song"]["id"], x["plays"]) for x in y["discoveries"]], [(self.b, 2), (self.c_, 1)])
        self.assertEqual([x["plays"] for x in y["top_artists"]], [5, 2, 1])
        self.assertEqual(y["top_artists"][0]["artist"]["name"], "Ann")
        self.assertEqual(y["top_genres"][0]["genre"]["name"], "Rock")
        self.assertEqual(y["first"]["song"]["id"], self.c_)
        self.assertEqual(y["streak"], {"days": 3, "from": "2026-02-10", "to": "2026-02-12"})
        self.assertEqual(y["busiest_day"], {"day": "2026-03-01", "plays": 2, "seconds": 400})
        months = {m["month"]: m for m in y["months"]}
        self.assertEqual(len(y["months"]), 12)
        self.assertEqual((months[2]["plays"], months[2]["seconds"], months[2]["song"]["id"], months[2]["song_plays"]),
                         (3, 600, self.a, 3))
        self.assertIsNone(months[4]["song"])
        # Hours and weekdays in the listener's clock: 20:00 UTC is 22:00 in UTC+2.
        self.assertEqual((y["hours"][22], y["hours"][11], y["hours"][0]), (3, 1, 1))
        self.assertEqual(sum(y["weekdays"]), 6)

        # In UTC, c's listen falls in 2025.
        self.assertEqual(self.year(2026)["plays"], 5)
        self.assertEqual(self.year(2025)["plays"], 2)

    def test_empty(self):
        y = self.year(2026)
        self.assertEqual((y["plays"], y["years"], y["top_songs"], y["first"], y["streak"], y["busiest_day"]),
                         (0, [], [], None, None, None))
        self.assertEqual(self.c.get("/api/drives/main/music/year/1900").status_code, 422)


if __name__ == "__main__":
    unittest.main()
