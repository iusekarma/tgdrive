"""Mixes: playlists made from the listening history, Namida's Home mixes in
Namida's order (its `home_page.dart` and `generator_base.dart`), and the
"similar songs" its fuller generator scores (`generators_controller.dart`).

Every mix is made on the server, so the web UI and music apps see the same
ones. They are kept until the Home page asks for new ones, the day changes,
or the history is imported; then made again. A song that left the library
since is dropped when a mix is served. Empty mixes go last, in their order.

Words used below:
- plays: a song's listens (counted plays), in some time range.
- top ratio: how a song's lifetime listens compare with those of the 20
  songs listened to most, on a log scale: about 0 for a song barely
  played, 1 for one played as much as those (and capped there).
- liked: starred, or rated 3 of 5 or more (Namida: a rating of 60 of 100).

Supremacy is the one mix that depends on what is playing: made each time
it is asked for, from the song playing then, and left out when nothing is.
"""
from __future__ import annotations

import bisect
import math
import random
import time
from collections import Counter
from dataclasses import dataclass

from .history import Played
from .library import UNKNOWN, VARIOUS, Index, Song, _norm
from .playlists import Marks

DAY = 86400

#: (id, name, what it is), in Namida's order.
KINDS = [
    ("recommended", "Recommended", "What you're into lately, and what you played around this time last year"),
    ("supremacy", "Supremacy", "The song playing and the songs you usually play with it"),
    ("top-recents", "Top Recents", "Most played of the last few days"),
    ("now-ago", "Now Ago", "Songs you usually play at this hour"),
    ("lost-partners", "Lost Partners", "Songs you used to play a lot but haven't heard in a long time"),
    ("underrated", "Underrated", "Played only a few times and not heard in a while"),
    ("discover", "Discover", "Never or barely played, leaving out favourites"),
    ("favourites", "Favourites", "A handful of your favourites"),
    ("random", "Random Picks", "Any songs of the library"),
]
NAMES = {k: (name, about) for k, name, about in KINDS}
PREFIX = "mix-"

#: How many songs the sampled mixes take.
SAMPLE = 100
SMALL_SAMPLE = 25
#: Plays either side of a play of the seed that count as heard with it.
NEAR = 10


@dataclass
class Mix:
    id: str              # "mix-" + kind
    name: str
    description: str
    songs: list[str]
    built_at: float


@dataclass
class Facts:
    """What a mix is made from."""
    index: Index
    stats: dict[str, Played]          # lifetime listens per song
    listens: list[tuple[int, str]]    # (started_at, node id), oldest first
    marks: Marks
    now: float
    tz_minutes: int                   # the listener's time zone, minutes east of UTC
    settings: dict

    def __post_init__(self):
        self.times = [t for t, _ in self.listens]
        top = sorted((p.plays for s, p in self.stats.items() if s in self.index.songs), reverse=True)[:20]
        self.top_average = sum(top) / len(top) if top else 0.0

    def plays(self, song_id: str) -> int:
        played = self.stats.get(song_id)
        return played.plays if played else 0

    def ratio(self, song_id: str) -> float:
        return top_ratio(self.plays(song_id), self.top_average)

    def between(self, since: float, until: float) -> Counter:
        """Listens per song in the library from `since` up to `until`."""
        lo, hi = bisect.bisect_left(self.times, since), bisect.bisect_left(self.times, until)
        return Counter(s for _, s in self.listens[lo:hi] if s in self.index.songs)


def top_ratio(plays: int, top_average: float) -> float:
    if plays <= 0 or top_average <= 0:
        return 0.0
    return min(1.0, math.log1p(plays) / math.log1p(top_average))


def _sample(rng: random.Random, songs: list[str], n: int) -> list[str]:
    return rng.sample(songs, n) if len(songs) > n else rng.sample(songs, len(songs))


def _weighted(rng: random.Random, weights: dict[str, float], n: int) -> list[str]:
    """`n` without repeats, each as likely as its weight (Efraimidis–Spirakis)."""
    keyed = [(rng.random() ** (1 / w), s) for s, w in weights.items() if w > 0]
    keyed.sort(reverse=True)
    return [s for _, s in keyed[:n]]


# --- the mixes ------------------------------------------------------------------------

def top_recents(f: Facts) -> list[str]:
    days = f.settings.get("top_recents_days", 3)
    counts = f.between(f.now - days * DAY, f.now + 1)
    last = lambda s: f.stats[s].last if s in f.stats else 0
    return sorted(counts, key=lambda s: (-counts[s], -last(s)))


def recommended(f: Facts, rng: random.Random) -> list[str]:
    recents = top_recents(f)
    by_plays = sorted(recents, key=lambda s: -f.plays(s))
    starred = [s for s in recents if f.marks.starred("song", s)]
    last_30: list[str] = []
    for _, s in reversed(f.listens):
        if s in f.index.songs and s not in last_30:
            last_30.append(s)
            if len(last_30) == 30:
                break
    fortnight = f.between(f.now - 14 * DAY, f.now + 1)
    last_30.sort(key=lambda s: -fortnight[s])
    year_ago = f.now - 365 * DAY
    then = f.between(year_ago - 9 * DAY, year_ago + 9 * DAY)
    around_then = [s for s, _ in then.most_common(40)]
    out = list(dict.fromkeys(by_plays + starred + last_30 + around_then))
    rng.shuffle(out)
    return out


def supremacy(f: Facts, seed: str) -> list[str]:
    """The seed, then the songs most often heard within NEAR plays of it.
    Plays of the seed under two hours old don't count: the ones around
    them are still being played."""
    if seed not in f.index.songs:
        return []
    near = Counter()
    for i, (at, s) in enumerate(f.listens):
        if s != seed or at > f.now - 2 * 3600:
            continue
        for _, other in f.listens[max(0, i - NEAR):i + NEAR + 1]:
            if other != seed and other in f.index.songs:
                near[other] += 1
    if not near:
        return []
    length = max(10, f.settings.get("mix_length", 50))
    ranked = sorted(near, key=lambda s: (-near[s], -f.plays(s)))
    return [seed] + ranked[:length - 1]


def now_ago(f: Facts, rng: random.Random) -> list[str]:
    """Within two hours either side of this time of day, on any day: songs
    with 3 or more listens, 2 or more of them in the window, and at least a
    third of them in it. Weighted by listens in the window times that
    share."""
    offset = f.tz_minutes * 60
    minute = lambda t: ((t + offset) % DAY) // 60
    now = minute(f.now)
    total, inside = Counter(), Counter()
    for at, s in f.listens:
        if s not in f.index.songs:
            continue
        total[s] += 1
        gap = abs(minute(at) - now)
        if min(gap, 1440 - gap) <= 120:
            inside[s] += 1
    weights = {}
    for s, n in inside.items():
        share = n / total[s]
        if total[s] >= 3 and n >= 2 and share >= 1 / 3:
            weights[s] = n * share
    return _weighted(rng, weights, SAMPLE)


def lost_partners(f: Facts, rng: random.Random) -> list[str]:
    """Songs with 3 or more listens and a top ratio of at least 0.5, heard at
    most once lately: "lately" is four times the song's usual gap between
    listens, at least a month and at most a year."""
    if not f.listens:
        return []
    times: dict[str, list[int]] = {}
    for at, s in f.listens:
        times.setdefault(s, []).append(at)
    out = []
    for s, played in f.stats.items():
        if s not in f.index.songs or played.plays < 3 or f.ratio(s) < 0.5:
            continue
        gap = (played.last - played.first) / (played.plays - 1)
        look = min(365 * DAY, max(30 * DAY, 4 * gap))
        at = times.get(s, [])
        if len(at) - bisect.bisect_left(at, f.now - look) <= 1:
            out.append(s)
    return _sample(rng, out, SAMPLE)


def underrated(f: Facts, rng: random.Random) -> list[str]:
    """Songs heard, but not in the last two weeks, with a top ratio under
    0.5, in the library for a week or more, and with 3 or more listens
    unless liked. Oldest last listen first."""
    out = []
    for s, played in f.stats.items():
        song = f.index.songs.get(s)
        if song is None or played.last >= f.now - 14 * DAY or f.ratio(s) >= 0.5:
            continue
        if song.created_at >= f.now - 7 * DAY:
            continue
        if played.plays < 3 and not f.marks.liked(s):
            continue
        out.append(s)
    return sorted(_sample(rng, out, SAMPLE), key=lambda s: f.stats[s].last)


def discover(f: Facts, rng: random.Random) -> list[str]:
    out = [s for s in f.index.songs if f.plays(s) <= 2 and not f.marks.liked(s)]
    return _sample(rng, out, SAMPLE)


def favourites(f: Facts, rng: random.Random) -> list[str]:
    return _sample(rng, [s for s in f.marks.stars["song"] if s in f.index.songs], SMALL_SAMPLE)


def random_picks(f: Facts, rng: random.Random) -> list[str]:
    return _sample(rng, list(f.index.songs), SMALL_SAMPLE)


MADE = {
    "recommended": recommended, "top-recents": lambda f, rng: top_recents(f), "now-ago": now_ago,
    "lost-partners": lost_partners, "underrated": underrated, "discover": discover,
    "favourites": favourites, "random": random_picks,
}


def make(kind: str, f: Facts, rng: random.Random | None = None, seed: str | None = None) -> Mix:
    name, about = NAMES[kind]
    if kind == "supremacy":
        songs = supremacy(f, seed) if seed else []
        if songs:
            name = f"{f.index.songs[seed].title} Supremacy"
    else:
        songs = MADE[kind](f, rng or random.Random())
    return Mix(PREFIX + kind, name, about, songs, f.now)


class Mixes:
    """Each drive's mixes, kept until asked for afresh, the listener's day
    changes, the settings change, or `forget`."""

    def __init__(self):
        self._cache: dict[str, tuple[tuple, list[Mix]]] = {}

    def all(self, drive_id: str, facts: Facts, *, seed: str | None = None, refresh: bool = False) -> list[Mix]:
        """Every mix, in Namida's order with the empty ones last; Supremacy
        only while `seed` is playing. Songs no longer in the library are
        left out."""
        day = int((facts.now + facts.tz_minutes * 60) // DAY)
        key = (day, facts.tz_minutes, facts.settings.get("top_recents_days"), facts.settings.get("mix_length"))
        cached = self._cache.get(drive_id)
        if refresh or cached is None or cached[0] != key:
            rng = random.Random()
            made = [make(kind, facts, rng) for kind, _, _ in KINDS if kind != "supremacy"]
            self._cache[drive_id] = (key, made)
        else:
            made = cached[1]
        out = []
        for kind, _, _ in KINDS:
            if kind == "supremacy":
                if seed:
                    out.append(make(kind, facts, seed=seed))
                continue
            mix = next(m for m in made if m.id == PREFIX + kind)
            out.append(Mix(mix.id, mix.name, mix.description,
                           [s for s in mix.songs if s in facts.index.songs], mix.built_at))
        return [m for m in out if m.songs] + [m for m in out if not m.songs]

    def get(self, drive_id: str, mix_id: str, facts: Facts, seed: str | None = None) -> Mix | None:
        if mix_id == PREFIX + "supremacy":
            return make("supremacy", facts, seed=seed) if seed else None
        return next((m for m in self.all(drive_id, facts) if m.id == mix_id), None)

    def forget(self, drive_id: str) -> None:
        self._cache.pop(drive_id, None)


# --- similar songs -----------------------------------------------------------------------

def similar(f: Facts, seeds: list[Song], count: int, rng: random.Random | None = None) -> list[str]:
    """Songs like the seeds, scored as Namida's generator does: heard near
    them (up to 3, on a log scale), the same genre (3), artist (2) or
    album artist (1), and a close year (up to 1.5, nothing at 8 years
    apart). Scores under a quarter of the best are dropped, at most 3 songs
    of one album kept, and the rest drawn at random, likelier the higher
    they scored."""
    rng = rng or random.Random()
    index = f.index
    seed_ids = {s.id for s in seeds}
    near = Counter()
    for i, (_, s) in enumerate(f.listens):
        if s in seed_ids:
            for _, other in f.listens[max(0, i - NEAR):i + NEAR + 1]:
                if other not in seed_ids and other in index.songs:
                    near[other] += 1
    top_near = max(near.values(), default=0)
    genres = {g for s in seeds for g in s.genres}
    artists = {_norm(a) for s in seeds for a in s.artists}
    album_artists = {index.albums[s.album_id].artist for s in seeds} - {VARIOUS, UNKNOWN}
    years = [s.year for s in seeds if s.year]

    scores: dict[str, float] = {}
    for song in index.songs.values():
        if song.id in seed_ids:
            continue
        score = 0.0
        if near[song.id]:
            score += 3 * math.log1p(near[song.id]) / math.log1p(top_near)
        if genres & set(song.genres):
            score += 3
        if artists & {_norm(a) for a in song.artists}:
            score += 2
        if index.albums[song.album_id].artist in album_artists:
            score += 1
        if years and song.year:
            gap = min(abs(song.year - y) for y in years)
            if gap < 8:
                score += 1.5 * (1 - gap / 8)
        if score > 0:
            scores[song.id] = score
    if not scores:
        return []
    floor = max(scores.values()) / 4
    drawn = sorted(((rng.random() ** (1 / sc), s) for s, sc in scores.items() if sc >= floor), reverse=True)
    out, per_album = [], Counter()
    for _, s in drawn:
        album = index.songs[s].album_id
        if per_album[album] >= 3:
            continue
        per_album[album] += 1
        out.append(s)
        if len(out) == count:
            break
    return out


def facts(index: Index, stats: dict, listens: list, marks: Marks, settings: dict,
          tz_minutes: int = 0, now: float | None = None) -> Facts:
    return Facts(index, stats, listens, marks, time.time() if now is None else now, tz_minutes, settings)
