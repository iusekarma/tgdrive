"""Your year: a calendar year of listening, summed up.

Made from the listens (counted plays) of songs still in the library, and
the time listened per day (which includes a Namida backup's daily totals).
The year is the listener's: from 1 January to 1 January in their time zone,
taken at its offset now (a summer-time change moves it by an hour at most).

Totals count every listen, songs since deleted included; what was listened
to most counts only songs still in the library, which can be shown.
"""
from __future__ import annotations

import bisect
import calendar
import time
from collections import Counter
from datetime import date, timedelta

from .library import Index, _norm

DAY = 86400
TOP_SONGS = 100
TOP = 12


def bounds(year: int, tz_minutes: int) -> tuple[int, int]:
    """The year's first second, and the next year's, in unix time."""
    offset = tz_minutes * 60
    return calendar.timegm((year, 1, 1, 0, 0, 0)) - offset, calendar.timegm((year + 1, 1, 1, 0, 0, 0)) - offset


def local_year(t: float, tz_minutes: int) -> int:
    return time.gmtime(t + tz_minutes * 60).tm_year


def _streak(days: list[str]) -> dict | None:
    """The longest run of days in a row, of these (sorted) days."""
    best, run_start, prev = None, None, None
    for key in days:
        d = date.fromisoformat(key)
        if prev is None or d != prev + timedelta(days=1):
            run_start = d
        prev = d
        length = (d - run_start).days + 1
        if best is None or length > best[0]:
            best = (length, run_start, d)
    return best and {"days": best[0], "from": best[1].isoformat(), "to": best[2].isoformat()}


def summary(index: Index, listens: list[tuple[int, str]], days: list[dict], plays: int,
            year: int, tz_minutes: int) -> dict:
    """The year in numbers. `listens` are every listen of a file still in
    the drive, oldest first (History.listens), `days` the year's days
    (History.days) and `plays` how many listens it had in all."""
    since, until = bounds(year, tz_minutes)
    offset = tz_minutes * 60
    times = [t for t, _ in listens]
    lo, hi = bisect.bisect_left(times, since), bisect.bisect_left(times, until)
    before, during = listens[:lo], [(t, s) for t, s in listens[lo:hi] if s in index.songs]

    def artist_ids(song_id: str) -> list[str]:
        song = index.songs[song_id]
        return [a for a in (index.artist_ids.get(_norm(n)) for n in song.artists) if a]

    songs, albums, artists, genres = Counter(), Counter(), Counter(), Counter()
    hours, weekdays = [0] * 24, [0] * 7
    month_songs: dict[int, Counter] = {}
    for t, s in during:
        song = index.songs[s]
        songs[s] += 1
        albums[song.album_id] += 1
        for a in artist_ids(s):
            artists[a] += 1
        for g in song.genres:
            genres[g] += 1
        when = time.gmtime(t + offset)
        month_songs.setdefault(when.tm_mon, Counter())[s] += 1
        hours[when.tm_hour] += 1
        weekdays[when.tm_wday] += 1

    heard_before = {s for _, s in before}
    artists_before = {a for s in heard_before if s in index.songs for a in artist_ids(s)}
    new_songs = [s for s in songs if s not in heard_before]
    new_artists = [a for a in artists if a not in artists_before]

    month_list = []
    for m in range(1, 13):
        in_month = [d for d in days if int(d["day"][5:7]) == m]
        top = month_songs.get(m, Counter()).most_common(1)
        month_list.append({
            "month": m,
            "plays": sum(d["plays"] for d in in_month),
            "seconds": sum(d["seconds"] for d in in_month),
            "song": top[0][0] if top else None,
            "song_plays": top[0][1] if top else 0,
        })
    busiest = max(days, key=lambda d: (d["plays"], d["seconds"]), default=None)
    ranked = lambda counter, n: sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
    first = during[0] if during else None
    return {
        "year": year,
        "plays": plays,
        "seconds": sum(d["seconds"] for d in days),
        "days": sum(1 for d in days if d["plays"] or d["seconds"]),
        "songs": len(songs),
        "albums": len(albums),
        "artists": len(artists),
        "new_songs": len(new_songs),
        "new_artists": len(new_artists),
        "months": month_list,
        "hours": hours,
        "weekdays": weekdays,
        "busiest_day": busiest and (busiest["plays"] or busiest["seconds"]) and busiest or None,
        "streak": _streak([d["day"] for d in days if d["plays"]]),
        "first": first and {"song": first[1], "at": first[0]},
        "top_songs": ranked(songs, TOP_SONGS),
        "top_albums": ranked(albums, TOP),
        "top_artists": ranked(artists, TOP),
        "top_genres": ranked(genres, 10),
        "discoveries": ranked(Counter({s: songs[s] for s in new_songs}), 20),
    }
