"""Smart playlists: playlists whose songs come from rules rather than from
being added one by one.

The rules are kept sealed with the playlist (`playlists.rules_enc`), as JSON:

    {"match": "all" | "any",
     "rules": [
        {"field": "genre", "op": "contains", "value": "rock"},
        {"field": "year", "min": 1990, "max": 1999},
        {"field": "plays", "min": 3, "days": 30},
        {"field": "not_played", "days": 90},
        {"field": "rating", "min": 4},
        {"field": "starred", "value": true},
        {"field": "added", "days": 30}],
     "sort": "random", "desc": false, "limit": 50}

Text fields (title, artist, album, album_artist, genre) are compared
without case, with `is`, `is_not`, `contains` or `not_contains`. A song's
artists and genres are each of the names it splits into: "artist is B"
finds "A feat. B". `plays` is listens in the last `days` (all time when
left out), at least `min` and at most `max`. `not_played` is no listen in
the last `days`, never-played songs included. `added` is in the library
for at most `days`. No rules at all is the whole library.

The songs are worked out on the server each time they are asked for (from
the index, the history and the stars, so the web UI and music apps see the
same), and kept until any of those change or the day does. `random` is the
same order all day, and a new one the next.
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from typing import TYPE_CHECKING, Callable

from ..storage import StorageError
from .library import Song, _norm

if TYPE_CHECKING:   # mixes imports playlists, which imports this
    from .mixes import Facts

DAY = 86400

TEXT_FIELDS = ("title", "artist", "album", "album_artist", "genre")
TEXT_OPS = ("is", "is_not", "contains", "not_contains")
FIELDS = TEXT_FIELDS + ("year", "plays", "not_played", "rating", "starred", "added")
SORTS = ("random", "title", "artist", "album", "year", "added", "plays", "last_played", "rating")

#: The most rules one playlist has, and the most songs it holds.
MAX_RULES = 30
MAX_SONGS = 5000
VALUE_MAX = 200
DAYS_MAX = 36500


def _int(rule: dict, key: str, lo: int, hi: int, required: bool = False) -> int | None:
    value = rule.get(key)
    if value is None:
        if required:
            raise StorageError(f"a {rule['field']} rule needs `{key}`")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise StorageError(f"`{key}` of a {rule['field']} rule must be a whole number from {lo} to {hi}")
    return value


def check(rules: dict) -> dict:
    """The rules as they are kept: checked, and with only the keys each
    rule uses. Raises StorageError for anything that doesn't make sense."""
    if not isinstance(rules, dict):
        raise StorageError("rules must be an object")
    match = rules.get("match", "all")
    if match not in ("all", "any"):
        raise StorageError("`match` is all or any")
    given = rules.get("rules", [])
    if not isinstance(given, list) or len(given) > MAX_RULES:
        raise StorageError(f"`rules` is a list of at most {MAX_RULES}")
    out = []
    for rule in given:
        if not isinstance(rule, dict) or rule.get("field") not in FIELDS:
            raise StorageError(f"each rule needs a `field`: one of {', '.join(FIELDS)}")
        field = rule["field"]
        kept: dict = {"field": field}
        if field in TEXT_FIELDS:
            op, value = rule.get("op", "is"), rule.get("value")
            if op not in TEXT_OPS:
                raise StorageError(f"a {field} rule's `op` is one of {', '.join(TEXT_OPS)}")
            if not isinstance(value, str) or not value.strip() or len(value) > VALUE_MAX:
                raise StorageError(f"a {field} rule needs a `value` of 1 to {VALUE_MAX} characters")
            kept |= {"op": op, "value": " ".join(value.split())}
        elif field == "year":
            lo, hi = _int(rule, "min", 1, 9999), _int(rule, "max", 1, 9999)
            if lo is None and hi is None:
                raise StorageError("a year rule needs `min`, `max` or both")
            if lo is not None and hi is not None and lo > hi:
                raise StorageError("a year rule's `min` is after its `max`")
            kept |= {"min": lo, "max": hi}
        elif field == "plays":
            lo, hi = _int(rule, "min", 0, 1_000_000), _int(rule, "max", 0, 1_000_000)
            if lo is None and hi is None:
                raise StorageError("a plays rule needs `min`, `max` or both")
            if lo is not None and hi is not None and lo > hi:
                raise StorageError("a plays rule's `min` is more than its `max`")
            kept |= {"min": lo, "max": hi, "days": _int(rule, "days", 1, DAYS_MAX)}
        elif field in ("not_played", "added"):
            kept["days"] = _int(rule, "days", 1, DAYS_MAX, required=True)
        elif field == "rating":
            kept["min"] = _int(rule, "min", 1, 5, required=True)
        elif field == "starred":
            value = rule.get("value", True)
            if not isinstance(value, bool):
                raise StorageError("a starred rule's `value` is true or false")
            kept["value"] = value
        out.append({k: v for k, v in kept.items() if v is not None})
    sort = rules.get("sort", "random")
    if sort not in SORTS:
        raise StorageError(f"`sort` is one of {', '.join(SORTS)}")
    desc = rules.get("desc", False)
    if not isinstance(desc, bool):
        raise StorageError("`desc` is true or false")
    limit = rules.get("limit")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_SONGS):
        raise StorageError(f"`limit` is from 1 to {MAX_SONGS}, or null for no limit")
    return {"match": match, "rules": out, "sort": sort, "desc": desc, "limit": limit}


# --- working out the songs --------------------------------------------------------------

def _text_test(rule: dict, f: Facts) -> Callable[[Song], bool]:
    field, op, want = rule["field"], rule["op"], _norm(rule["value"])
    index = f.index
    if field == "artist":
        names = lambda s: [_norm(a) for a in s.artists] or ([_norm(s.artist)] if s.artist else [])
    elif field == "genre":
        names = lambda s: s.genres   # already casefolded
    elif field == "album_artist":
        names = lambda s: [_norm(index.albums[s.album_id].artist)]
    else:
        names = lambda s: [_norm(getattr(s, field) or "")]
    if op == "is":
        return lambda s: want in names(s)
    if op == "is_not":
        return lambda s: want not in names(s)
    if op == "contains":
        return lambda s: any(want in n for n in names(s))
    return lambda s: not any(want in n for n in names(s))


def _test(rule: dict, f: Facts) -> Callable[[Song], bool]:
    field = rule["field"]
    if field in TEXT_FIELDS:
        return _text_test(rule, f)
    if field == "year":
        lo, hi = rule.get("min"), rule.get("max")
        return lambda s: s.year is not None and (lo is None or s.year >= lo) and (hi is None or s.year <= hi)
    if field == "plays":
        lo, hi, days = rule.get("min"), rule.get("max"), rule.get("days")
        if days is None:
            count = f.plays
        else:
            counts = f.between(f.now - days * DAY, f.now + 1)
            count = lambda song_id: counts[song_id]
        return lambda s: (lo is None or count(s.id) >= lo) and (hi is None or count(s.id) <= hi)
    if field == "not_played":
        since = f.now - rule["days"] * DAY
        return lambda s: s.id not in f.stats or f.stats[s.id].last < since
    if field == "added":
        since = f.now - rule["days"] * DAY
        return lambda s: s.created_at >= since
    if field == "rating":
        return lambda s: f.marks.ratings.get(s.id, 0) >= rule["min"]
    if field == "starred":
        want = rule["value"]
        return lambda s: (f.marks.starred("song", s.id) is not None) == want
    raise StorageError(f"unknown rule: {field}")


def _order(sort: str, f: Facts):
    index = f.index
    last = lambda s: f.stats[s.id].last if s.id in f.stats else 0
    return {
        "title": lambda s: (_norm(s.title), s.name),
        "artist": lambda s: (_norm(s.artist or ""), _norm(s.album), s.sort_key()),
        "album": lambda s: (_norm(index.albums[s.album_id].artist), _norm(s.album), s.album_id, s.sort_key()),
        "year": lambda s: (s.year or 0, _norm(s.album), s.sort_key()),
        "added": lambda s: (s.created_at, s.name),
        "plays": lambda s: (f.plays(s.id), last(s)),
        "last_played": last,
        "rating": lambda s: (f.marks.ratings.get(s.id, 0), f.plays(s.id)),
    }[sort]


def evaluate(rules: dict, f: Facts, seed: str = "") -> list[str]:
    """The ids of the songs the rules pick, in their order. `seed` makes a
    random order: the same seed, the same order."""
    tests = [_test(r, f) for r in rules["rules"]]
    if not tests:
        songs = list(f.index.songs.values())
    elif rules["match"] == "all":
        songs = [s for s in f.index.songs.values() if all(t(s) for t in tests)]
    else:
        songs = [s for s in f.index.songs.values() if any(t(s) for t in tests)]
    if rules["sort"] == "random":
        songs.sort(key=lambda s: s.id)
        random.Random(seed).shuffle(songs)
    else:
        songs.sort(key=_order(rules["sort"], f), reverse=rules["desc"])
    limit = rules.get("limit") or MAX_SONGS
    return [s.id for s in songs[:limit]]


class Smart:
    """Each smart playlist's songs, kept until the library, the history,
    the stars, the rules or the day change, and when they last changed:
    music apps fetch a playlist again only when its `changed` moves."""

    def __init__(self, clock=time.time):
        self._clock = clock
        # playlist id -> (what it was worked out from, songs, when they last changed)
        self._cache: dict[str, tuple[tuple, list[str], float]] = {}

    def songs(self, playlist_id: str, rules: dict, f: Facts, versions: tuple) -> tuple[list[str], float]:
        """The songs, and since when they have been these."""
        day = int(f.now // DAY)
        key = (versions, day, json.dumps(rules, sort_keys=True))
        cached = self._cache.get(playlist_id)
        if cached and cached[0] == key:
            return cached[1], cached[2]
        seed = hashlib.sha256(f"{playlist_id}\0{day}".encode()).hexdigest()
        songs = evaluate(rules, f, seed)
        since = cached[2] if cached and cached[1] == songs else self._clock()
        self._cache[playlist_id] = (key, songs, since)
        return songs, since

    def forget(self, playlist_id: str) -> None:
        self._cache.pop(playlist_id, None)
