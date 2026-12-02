"""The Subsonic API at /rest/<method> (and /rest/<method>.view), so music
apps (Namida, Symfonium, Feishin, DSub...) can use a drive as their server.

Version 1.16.1 with OpenSubsonic's extensions, replying in XML or, with
`f=json`, JSON, both from one structure: a dict's plain values are XML
attributes, its dicts and lists child elements, and a "value" key the
element's text (as Subsonic's JSON does it). Errors are Subsonic errors in
a 200 reply, as clients expect.

This module only translates. The library, history, favourites, playlists
and queues are the same ones the web UI uses, so plays, stars and playlists
made in an app show there too, and the other way round.

Signing in (see access.py): an API key as `apiKey`, or `u=<drive name>`
with `p=<key or password>` (or `p=enc:<hex>`). Token sign-in (`t` and `s`)
isn't supported: checking it would mean storing the credential where it
can be read back, and with it the drive key. Every request opens the drive
by itself, even while the web UI is locked.

Ids: a song is its file's node id, an album `al-...`, an artist `ar-...`,
a folder its node id, a playlist its own id; `pl-<id>` names a playlist's
cover. Music folders are numbered in the order the library's settings list
them.

Mixes (see mixes.py) are read-only playlists, "Mix · Recommended", whose
`changed` moves whenever they are made again, so apps fetch them anew; ids
`mix-...`. Supremacy is there while a player of the drive plays a song.

Smart playlists (see smart.py) are read-only too: their songs come from
their rules, so only their name and comment can change. Their `changed` is
when they were last edited or their songs last changed, whichever is later.

Lyrics (OpenSubsonic's `songLyrics`): `getLyricsBySongId` gives them as
structured lyrics, synced when they have times; the older `getLyrics`
finds the song by artist and title and gives the words alone.

Not included: users (one fixed user, the drive's name), podcasts, shares,
jukebox, radio, and transcoding (`maxBitRate` and `format` are ignored and
the file is sent as it is).
"""
from __future__ import annotations

import collections
import json
import logging
import mimetypes
import os
import random
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from fastapi import APIRouter, Request, Response

from .. import crypto
from ..sendfile import disposition, file_response
from ..storage import Drive, NotFound, Storage, StorageError, TransportUnavailable
from . import library as music
from . import lyrics, mixes, tags
from .access import MusicAccess, SignedIn, parse_key
from .history import History
from .playlists import Favourites, Playlist, Playlists
from .queues import Queues

log = logging.getLogger("tgdrive.subsonic")

VERSION = "1.16.1"
XMLNS = "http://subsonic.org/restapi"
ARTICLES = "The El La Los Las Le Les"
#: The size of the thumbnails; a larger cover means reading the one in the file.
THUMB_SIZE = 320
#: The most items one list or search page holds.
PAGE_MAX = 500
SEARCH_MAX = 5000

router = APIRouter(prefix="/rest", include_in_schema=False)


# --- errors and parameters ----------------------------------------------------------

class Fail(Exception):
    """A Subsonic error: 0 generic, 10 a parameter missing, 40 wrong user name
    or password, 42 sign-in method not supported, 43 conflicting sign-ins,
    44 bad API key, 70 not found."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Params:
    """The query's parameters, and a form body's. Lists (`id`, `songId`...)
    are the parameter given several times."""

    def __init__(self, items: list[tuple[str, str]]):
        self._items = items

    def get(self, name: str) -> str | None:
        return next((v for k, v in self._items if k == name), None)

    def list(self, name: str) -> list[str]:
        return [v for k, v in self._items if k == name and v != ""]

    def need(self, name: str) -> str:
        value = self.get(name)
        if value is None or value == "":
            raise Fail(10, f"required parameter is missing: {name}")
        return value

    def int(self, name: str, default: int | None = None, lo: int | None = None, hi: int | None = None) -> int | None:
        value = self.get(name)
        if value is None or value == "":
            return default
        try:
            n = int(value)
        except ValueError:
            raise Fail(0, f"{name} must be a number") from None
        if lo is not None:
            n = max(lo, n)
        if hi is not None:
            n = min(hi, n)
        return n

    def bool(self, name: str, default: bool) -> bool:
        value = self.get(name)
        return default if value is None or value == "" else value.lower() in ("true", "1", "yes")


async def _params(request: Request) -> Params:
    items = list(request.query_params.multi_items())
    if request.method == "POST" and request.headers.get("content-type", "").startswith(
            "application/x-www-form-urlencoded"):
        form = await request.form()
        items += [(k, v) for k, v in form.multi_items() if isinstance(v, str)]
    return Params(items)


# --- replies ------------------------------------------------------------------------

_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return _BAD_XML.sub("", str(value))


def _fill(el: ET.Element, data: dict) -> None:
    for k, v in data.items():
        if v is None:
            continue
        if isinstance(v, dict):
            _fill(ET.SubElement(el, k), v)
        elif isinstance(v, list):
            for item in v:
                child = ET.SubElement(el, k)
                if isinstance(item, dict):
                    _fill(child, item)
                else:
                    child.text = _text(item)
        elif k == "value":
            el.text = _text(v)
        else:
            el.set(k, _text(v))


def _clean(value):
    """Leaves out None, for JSON."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def _reply(params: Params, body: dict, status: str = "ok") -> Response:
    root = {"status": status, "version": VERSION, "type": "tgdrive", "serverVersion": "1",
            "openSubsonic": True, **body}
    fmt = params.get("f") or "xml"
    if fmt in ("json", "jsonp"):
        text = json.dumps({"subsonic-response": _clean(root)}, ensure_ascii=False, separators=(",", ":"))
        callback = params.get("callback")
        if fmt == "jsonp" and callback and re.fullmatch(r"[A-Za-z_$][\w$.]{0,100}", callback):
            return Response(f"{callback}({text});", media_type="application/javascript; charset=utf-8")
        return Response(text, media_type="application/json; charset=utf-8")
    el = ET.Element("subsonic-response", {"xmlns": XMLNS})
    _fill(el, root)
    body_xml = b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(el, encoding="utf-8", xml_declaration=False)
    return Response(body_xml, media_type="text/xml; charset=utf-8")


def _iso(t: float | None) -> str | None:
    if t is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"


# --- file types ----------------------------------------------------------------------

CONTENT_TYPES = {
    "mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4", "m4b": "audio/mp4", "alac": "audio/mp4",
    "aac": "audio/aac", "ogg": "audio/ogg", "oga": "audio/ogg", "opus": "audio/ogg", "wav": "audio/wav",
    "aif": "audio/aiff", "aiff": "audio/aiff", "wma": "audio/x-ms-wma", "ape": "audio/x-ape",
    "wv": "audio/x-wavpack", "mpc": "audio/x-musepack",
}


def _suffix(name: str) -> str:
    return os.path.splitext(name)[1][1:].lower()


def content_type(name: str) -> str:
    return CONTENT_TYPES.get(_suffix(name)) or mimetypes.guess_type(name)[0] or "application/octet-stream"


def _image_type(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"GIF8":
        return "image/gif"
    return "image/jpeg"


# --- what is playing ------------------------------------------------------------------

class NowPlaying:
    """What each player is playing, per drive: from Subsonic's
    `scrobble(submission=false)`, and the web player's reports. In memory;
    an entry goes once its song would have ended."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._drives: dict[str, dict[str, tuple[str, float, float | None]]] = {}

    def set(self, drive_id: str, player: str, song_id: str, duration: float | None) -> None:
        players = self._drives.setdefault(drive_id, {})
        current = players.get(player)
        since = current[1] if current and current[0] == song_id else self._clock()
        players[player] = (song_id, since, duration)

    def list(self, drive_id: str) -> list[tuple[str, str, float]]:
        """(player, song id, since when), newest first."""
        now = self._clock()
        players = self._drives.get(drive_id, {})
        for player in [p for p, (_, since, d) in players.items() if now - since > (d or 600) + 120]:
            del players[player]
        return sorted(((p, s, since) for p, (s, since, _) in players.items()), key=lambda x: -x[2])


# --- full-size covers -----------------------------------------------------------------

class Covers:
    """Covers read from inside songs, for apps asking for more than the
    thumbnail: a couple of ranged reads from Telegram each, so the last
    few are kept, in memory."""

    MAX_BYTES = 32 * 1024 * 1024

    def __init__(self, store: Storage):
        self.store = store
        self._cache: collections.OrderedDict[str, bytes | None] = collections.OrderedDict()
        self._bytes = 0

    async def full(self, drive: Drive, song: music.Song) -> bytes | None:
        if song.id in self._cache:
            self._cache.move_to_end(song.id)
            return self._cache[song.id]

        async def fetch(start: int, end: int) -> bytes:
            return b"".join([c async for c in self.store.download(drive, song.id, start, end)])

        try:
            _, picture = await tags.read(fetch, song.size, song.name)
        except (TransportUnavailable, StorageError):
            return None   # not kept: it may work next time
        self._cache[song.id] = picture
        self._bytes += len(picture or b"")
        while self._bytes > self.MAX_BYTES and self._cache:
            _, gone = self._cache.popitem(last=False)
            self._bytes -= len(gone or b"")
        return picture


# --- the request's context ---------------------------------------------------------------

@dataclass
class Ctx:
    request: Request
    p: Params
    signed: SignedIn | None
    client: str
    _index: music.Index | None = None
    _settings: dict | None = None
    _album_plays: dict | None = field(default=None)
    _facts: mixes.Facts | None = None

    @property
    def state(self):
        return self.request.app.state

    @property
    def drive(self) -> Drive:
        return self.signed.drive

    @property
    def store(self) -> Storage:
        return self.state.store

    @property
    def user(self) -> str:
        return self.drive.name

    def settings(self) -> dict:
        if self._settings is None:
            self._settings = self.state.library.settings(self.drive)
            if self._settings is None:
                raise Fail(0, "this drive has no music library: set one up in tgdrive first")
        return self._settings

    def index(self) -> music.Index:
        if self._index is None:
            self.settings()
            self._index = self.state.library.index(self.drive)
        return self._index

    def stats(self) -> dict:
        return self.state.history.song_stats(self.drive.id)

    def marks(self):
        return self.state.favourites.marks(self.drive.id)

    def song(self, song_id: str) -> music.Song:
        song = self.index().songs.get(song_id)
        if song is None:
            raise Fail(70, "no such song")
        return song

    def folder(self) -> str | None:
        """The library folder `musicFolderId` names, if given."""
        n = self.p.int("musicFolderId")
        if n is None:
            return None
        folders = self.settings()["folders"]
        if not 0 <= n < len(folders):
            raise Fail(70, "no such music folder")
        return folders[n]

    def songs(self) -> list[music.Song]:
        """The library's songs, in the music folder asked for."""
        folder = self.folder()
        songs = self.index().songs.values()
        return [s for s in songs if s.root == folder] if folder is not None else list(songs)

    def albums(self) -> list[music.Album]:
        folder = self.folder()
        index = self.index()
        if folder is None:
            return list(index.albums.values())
        return [a for a in index.albums.values() if any(index.songs[s].root == folder for s in a.songs)]

    def album_plays(self) -> dict[str, tuple[int, int]]:
        """Album id -> (listens, last listened)."""
        if self._album_plays is None:
            index, out = self.index(), {}
            for song_id, played in self.stats().items():
                song = index.songs.get(song_id)
                if song is None:
                    continue
                n, last = out.get(song.album_id, (0, 0))
                out[song.album_id] = (n + played.plays, max(last, played.last))
            self._album_plays = out
        return self._album_plays


# --- the items -----------------------------------------------------------------------------

def _artist_refs(index: music.Index, names: list[str]) -> list[dict]:
    return [{"id": index.artist_ids[music._norm(n)], "name": n} for n in names
            if music._norm(n) in index.artist_ids]


def _song_cover(index: music.Index, s: music.Song) -> str | None:
    if s.thumb:
        return s.id
    return s.album_id if index.albums[s.album_id].cover else None


def song_json(ctx: Ctx, s: music.Song) -> dict:
    index = ctx.index()
    album = index.albums[s.album_id]
    played = ctx.stats().get(s.id)
    marks = ctx.marks()
    artists = _artist_refs(index, s.artists)
    album_artists = [{"id": album.artist_id, "name": album.artist}] if album.artist_id else []
    return {
        "id": s.id, "parent": s.parent_id or s.album_id, "isDir": False, "title": s.title,
        "album": s.album, "artist": s.artist or ", ".join(s.artists) or music.UNKNOWN,
        "track": s.track or None, "year": s.year, "genre": index.genres[s.genres[0]].name if s.genres else None,
        "coverArt": _song_cover(index, s), "size": s.size, "contentType": content_type(s.name),
        "suffix": _suffix(s.name), "duration": round(s.duration) if s.duration else None,
        "bitRate": s.bitrate, "path": "/".join(s.folder + [s.name]), "isVideo": False,
        "playCount": played.plays if played else 0, "played": _iso(played and played.last),
        "discNumber": s.disc or None, "created": _iso(s.created_at), "albumId": s.album_id,
        "artistId": artists[0]["id"] if artists else None, "type": "music", "mediaType": "song",
        "starred": _iso(marks.starred("song", s.id)), "userRating": marks.ratings.get(s.id),
        # OpenSubsonic
        "artists": artists, "displayArtist": s.artist or ", ".join(s.artists),
        "albumArtists": album_artists, "displayAlbumArtist": album.artist,
        "genres": [{"name": index.genres[g].name} for g in s.genres],
    }


def album_json(ctx: Ctx, a: music.Album, songs: bool = False) -> dict:
    """An album as ID3 browsing has it (getAlbum, getAlbumList2)."""
    index = ctx.index()
    marks = ctx.marks()
    plays, last = ctx.album_plays().get(a.id, (0, 0))
    out = {
        "id": a.id, "name": a.name, "artist": a.artist, "artistId": a.artist_id,
        "coverArt": a.id if a.cover else None, "songCount": len(a.songs), "duration": round(a.duration),
        "playCount": plays, "played": _iso(last or None), "created": _iso(a.created_at), "year": a.year,
        "genre": index.genres[a.genres[0]].name if a.genres else None,
        "starred": _iso(marks.starred("album", a.id)), "userRating": marks.ratings.get(a.id),
        # OpenSubsonic
        "sortName": a.name, "isCompilation": a.artist == music.VARIOUS, "displayArtist": a.artist,
        "artists": [{"id": a.artist_id, "name": a.artist}] if a.artist_id else [],
        "genres": [{"name": index.genres[g].name} for g in a.genres],
    }
    if songs:
        out["song"] = [song_json(ctx, index.songs[s]) for s in a.songs]
    return out


def album_child(ctx: Ctx, a: music.Album) -> dict:
    """An album as folder browsing has it (getAlbumList, getMusicDirectory):
    the same id, so getAlbum works on it too."""
    return {**album_json(ctx, a), "parent": a.artist_id, "isDir": True, "title": a.name, "album": a.name}


def _artist_cover(index: music.Index, a: music.Artist) -> str | None:
    return a.id if any(index.albums[x].cover for x in a.albums + a.appears_on) else None


def artist_json(ctx: Ctx, a: music.Artist) -> dict:
    marks = ctx.marks()
    return {"id": a.id, "name": a.name, "albumCount": len(a.albums) + len(a.appears_on),
            "coverArt": _artist_cover(ctx.index(), a), "starred": _iso(marks.starred("artist", a.id)),
            "userRating": marks.ratings.get(a.id), "sortName": _sort_name(a.name)}


def _smart_songs(ctx: Ctx, p: Playlist) -> tuple[list[str], float]:
    """A smart playlist's songs, and since when they have been these."""
    index, state = ctx.index(), ctx.state
    return state.smart.songs(p.id, p.rules, _mix_facts(ctx),
                             (index.built_at, state.history.version, state.favourites.version))


def playlist_songs(ctx: Ctx, p: Playlist) -> list[str]:
    """The songs of the playlist in the library, in order."""
    if p.smart:
        return _smart_songs(ctx, p)[0]
    index = ctx.index()
    return [s for s, _ in p.items if s in index.songs]


def playlist_json(ctx: Ctx, p: Playlist, entries: bool = False) -> dict:
    index = ctx.index()
    changed = p.updated_at
    if p.smart:
        here, since = _smart_songs(ctx, p)
        changed = max(changed, since)
    else:
        here = playlist_songs(ctx, p)
    out = {
        "id": p.id, "name": p.name, "comment": p.comment, "owner": ctx.user, "public": False,
        "songCount": len(here), "duration": round(sum(index.songs[s].duration or 0 for s in here)),
        "created": _iso(p.created_at), "changed": _iso(changed),
        "coverArt": "pl-" + p.id if any(_song_cover(index, index.songs[s]) for s in here) else None,
        "readonly": p.smart,
    }
    if entries:
        out["entry"] = [song_json(ctx, index.songs[s]) for s in here]
    return out


def mix_json(ctx: Ctx, m: mixes.Mix, entries: bool = False) -> dict:
    """A mix, as a playlist apps can't change."""
    index = ctx.index()
    out = {
        "id": m.id, "name": f"Mix · {m.name}", "comment": m.description, "owner": ctx.user, "public": False,
        "songCount": len(m.songs), "duration": round(sum(index.songs[s].duration or 0 for s in m.songs)),
        "created": _iso(m.built_at), "changed": _iso(m.built_at),
        "coverArt": "pl-" + m.id if any(_song_cover(index, index.songs[s]) for s in m.songs) else None,
        "readonly": True,
    }
    if entries:
        out["entry"] = [song_json(ctx, index.songs[s]) for s in m.songs]
    return out


def _mix_facts(ctx: Ctx) -> mixes.Facts:
    """What mixes and smart playlists are made from, once per request."""
    if ctx._facts is None:
        now = time.time()
        ctx._facts = mixes.facts(ctx.index(), ctx.stats(), ctx.state.history.listens(ctx.drive.id), ctx.marks(),
                                 ctx.settings(), _server_tz(now), now)
    return ctx._facts


def _mixes(ctx: Ctx) -> list[mixes.Mix]:
    """The mixes with songs in them; Supremacy from what plays last."""
    index = ctx.index()
    seed = next((s for _, s, _ in ctx.state.now_playing.list(ctx.drive.id) if s in index.songs), None)
    return [m for m in ctx.state.mixes.all(ctx.drive.id, _mix_facts(ctx), seed=seed) if m.songs]


def _mix(ctx: Ctx, mix_id: str) -> mixes.Mix:
    mix = next((m for m in _mixes(ctx) if m.id == mix_id), None)
    if mix is None:
        raise Fail(70, "no such playlist")
    return mix


def _not_a_mix(playlist_id: str | None) -> None:
    if playlist_id and playlist_id.startswith(mixes.PREFIX):
        raise Fail(50, "a mix can't be changed")


def _not_smart(p: Playlist) -> None:
    if p.smart:
        raise Fail(50, "a smart playlist's songs come from its rules: change them in tgdrive")


def _sort_name(name: str) -> str:
    n = name.strip()
    for article in ARTICLES.split():
        if n.lower().startswith(article.lower() + " "):
            return n[len(article) + 1:].strip()
    return n


def _letter(name: str) -> str:
    c = _sort_name(name)[:1].upper()
    return c if c.isalpha() else "#"


def _by_letter(items: list, name: Callable, item: Callable, key: str) -> list[dict]:
    groups: dict[str, list] = {}
    for x in sorted(items, key=lambda x: music._norm(_sort_name(name(x)))):
        groups.setdefault(_letter(name(x)), []).append(item(x))
    return [{"name": letter, key: groups[letter]} for letter in sorted(groups, key=lambda g: (g != "#", g))]


# --- folders ---------------------------------------------------------------------------

@dataclass
class _Dirs:
    """The folders that have songs in them or below them, with a cover for each."""
    parents: dict[str, str | None]
    with_songs: set[str]
    covers: dict[str, str]


_dirs: dict[str, tuple[music.Index, _Dirs]] = {}


def _music_dirs(ctx: Ctx) -> _Dirs:
    index = ctx.index()
    cached = _dirs.get(ctx.drive.id)
    if cached and cached[0] is index:
        return cached[1]
    parents = {r["id"]: r["parent_id"] for r in ctx.store.conn.execute(
        "SELECT id, parent_id FROM nodes WHERE drive_id = ? AND kind = 'dir'", (ctx.drive.id,))}
    with_songs: set[str] = set()
    covers: dict[str, str] = {}
    for s in index.songs.values():
        cover = _song_cover(index, s)
        d = s.parent_id
        while d is not None and (d not in with_songs or (cover and d not in covers)):
            with_songs.add(d)
            if cover:
                covers.setdefault(d, cover)
            d = parents.get(d)
    dirs = _Dirs(parents, with_songs, covers)
    _dirs[ctx.drive.id] = (index, dirs)
    return dirs


def _dir_child(ctx: Ctx, dirs: _Dirs, entry, parent: str | None) -> dict:
    return {"id": entry.id, "parent": parent, "isDir": True, "title": entry.name, "name": entry.name,
            "created": _iso(entry.created_at), "coverArt": dirs.covers.get(entry.id)}


def _top_folders(ctx: Ctx) -> list[str | None]:
    folder = ctx.folder()
    folders = [folder] if folder is not None else ctx.settings()["folders"]
    return [None if f == music.ROOT else f for f in folders]


# --- methods ---------------------------------------------------------------------------------

Handler = Callable[[Ctx], Awaitable[dict | Response]]
METHODS: dict[str, Handler] = {}
#: Answered without signing in, as OpenSubsonic asks for this one.
PUBLIC = {"getOpenSubsonicExtensions"}


def method(*names: str):
    def register(fn: Handler) -> Handler:
        for name in names:
            METHODS[name] = fn
        return fn
    return register


@method("ping")
async def ping(ctx: Ctx) -> dict:
    return {}


@method("getLicense")
async def get_license(ctx: Ctx) -> dict:
    return {"license": {"valid": True}}


@method("getOpenSubsonicExtensions")
async def get_extensions(ctx: Ctx) -> dict:
    return {"openSubsonicExtensions": [{"name": "apiKeyAuthentication", "versions": [1]},
                                       {"name": "formPost", "versions": [1]},
                                       {"name": "songLyrics", "versions": [1]}]}


@method("getUser")
async def get_user(ctx: Ctx) -> dict:
    roles = {r: True for r in ("streamRole", "downloadRole", "playlistRole", "coverArtRole", "scrobblingEnabled")}
    roles |= {r: False for r in ("adminRole", "settingsRole", "uploadRole", "commentRole", "podcastRole",
                                 "jukeboxRole", "shareRole", "videoConversionRole")}
    folders = (ctx.state.library.settings(ctx.drive) or {}).get("folders", [])
    return {"user": {"username": ctx.user, **roles, "folder": list(range(len(folders)))}}


@method("getScanStatus", "startScan")
async def get_scan_status(ctx: Ctx) -> dict:
    """Tags are read only when asked in the web UI, so this only says how
    many songs there are."""
    job = ctx.state.scanner.status(ctx.drive)
    return {"scanStatus": {"scanning": bool(job and job["state"] in ("running", "waiting")),
                           "count": len(ctx.index().songs)}}


@method("getMusicFolders")
async def get_music_folders(ctx: Ctx) -> dict:
    out = []
    for n, folder_id in enumerate(ctx.settings()["folders"]):
        if folder_id == music.ROOT:
            name = ctx.drive.name
        else:
            try:
                name = ctx.store.stat(ctx.drive, folder_id).name
            except NotFound:
                continue
        out.append({"id": n, "name": name})
    return {"musicFolders": {"musicFolder": out}}


@method("getIndexes")
async def get_indexes(ctx: Ctx) -> dict:
    index, dirs = ctx.index(), _music_dirs(ctx)
    entries, child, seen = [], [], set()
    for parent in _top_folders(ctx):
        try:
            listing = ctx.store.list(ctx.drive, parent)
        except NotFound:
            continue
        for e in listing:
            if e.id in seen:
                continue
            seen.add(e.id)
            if e.kind == "dir" and e.id in dirs.with_songs:
                entries.append(e)
            elif e.id in index.songs:
                child.append(song_json(ctx, index.songs[e.id]))
    return {"indexes": {
        "lastModified": int(index.built_at * 1000), "ignoredArticles": ARTICLES,
        "index": _by_letter(entries, lambda e: e.name,
                            lambda e: {"id": e.id, "name": e.name, "coverArt": dirs.covers.get(e.id)}, "artist"),
        "child": child,
    }}


@method("getMusicDirectory")
async def get_music_directory(ctx: Ctx) -> dict:
    """A folder of the drive, or an album or artist as if it were one."""
    dir_id = ctx.p.need("id")
    index = ctx.index()
    if dir_id.startswith("al-"):
        album = index.albums.get(dir_id)
        if album is None:
            raise Fail(70, "no such album")
        return {"directory": {"id": album.id, "name": album.name, "parent": album.artist_id,
                              "playCount": ctx.album_plays().get(album.id, (0, 0))[0],
                              "child": [song_json(ctx, index.songs[s]) for s in album.songs]}}
    if dir_id.startswith("ar-"):
        artist = index.artists.get(dir_id)
        if artist is None:
            raise Fail(70, "no such artist")
        albums = sorted((index.albums[a] for a in artist.albums + artist.appears_on),
                        key=lambda a: (a.year or 0, music._norm(a.name)))
        return {"directory": {"id": artist.id, "name": artist.name,
                              "child": [album_child(ctx, a) for a in albums]}}
    dirs = _music_dirs(ctx)
    if dir_id not in dirs.with_songs:
        raise Fail(70, "no such folder")
    entry = ctx.store.stat(ctx.drive, dir_id)
    parent = dirs.parents.get(dir_id)
    children = []
    for e in ctx.store.list(ctx.drive, dir_id):
        if e.kind == "dir" and e.id in dirs.with_songs:
            children.append(_dir_child(ctx, dirs, e, dir_id))
    songs = sorted((index.songs[e.id] for e in ctx.store.list(ctx.drive, dir_id) if e.id in index.songs),
                   key=lambda s: s.sort_key())
    children += [song_json(ctx, s) for s in songs]
    return {"directory": {"id": entry.id, "name": entry.name,
                          "parent": parent if parent in dirs.with_songs else None, "child": children}}


@method("getArtists")
async def get_artists(ctx: Ctx) -> dict:
    index = ctx.index()
    folder = ctx.folder()
    artists = list(index.artists.values())
    if folder is not None:
        artists = [a for a in artists if any(index.songs[s].root == folder for s in a.songs)
                   or any(index.songs[s].root == folder for x in a.albums for s in index.albums[x].songs)]
    return {"artists": {"ignoredArticles": ARTICLES,
                        "index": _by_letter(artists, lambda a: a.name, lambda a: artist_json(ctx, a), "artist")}}


@method("getArtist")
async def get_artist(ctx: Ctx) -> dict:
    index = ctx.index()
    artist = index.artists.get(ctx.p.need("id"))
    if artist is None:
        raise Fail(70, "no such artist")
    albums = sorted((index.albums[a] for a in artist.albums + artist.appears_on),
                    key=lambda a: (a.year or 0, music._norm(a.name)))
    return {"artist": {**artist_json(ctx, artist), "album": [album_json(ctx, a) for a in albums]}}


@method("getAlbum")
async def get_album(ctx: Ctx) -> dict:
    album = ctx.index().albums.get(ctx.p.need("id"))
    if album is None:
        raise Fail(70, "no such album")
    return {"album": album_json(ctx, album, songs=True)}


@method("getSong")
async def get_song(ctx: Ctx) -> dict:
    return {"song": song_json(ctx, ctx.song(ctx.p.need("id")))}


@method("getArtistInfo", "getArtistInfo2", "getAlbumInfo", "getAlbumInfo2")
async def get_info(ctx: Ctx) -> dict:
    """Nothing to add from the outside world, but an answer, so apps don't show an error."""
    name = ctx.request.path_params["method"].removesuffix(".view")
    key = {"getArtistInfo": "artistInfo", "getArtistInfo2": "artistInfo2"}.get(name, "albumInfo")
    return {key: {}}


@method("getGenres")
async def get_genres(ctx: Ctx) -> dict:
    index = ctx.index()
    genres = sorted(index.genres.values(), key=lambda g: music._norm(g.name))
    return {"genres": {"genre": [{"value": g.name, "songCount": len(g.songs), "albumCount": len(g.albums)}
                                 for g in genres]}}


@method("getSongsByGenre")
async def get_songs_by_genre(ctx: Ctx) -> dict:
    genre = music._norm(ctx.p.need("genre"))
    count, offset = ctx.p.int("count", 10, 0, PAGE_MAX), ctx.p.int("offset", 0, 0)
    songs = [s for s in ctx.songs() if genre in s.genres]
    songs.sort(key=music.song_order(ctx.index(), "album"))
    return {"songsByGenre": {"song": [song_json(ctx, s) for s in songs[offset:offset + count]]}}


def _years(ctx: Ctx) -> tuple[int | None, int | None]:
    return ctx.p.int("fromYear"), ctx.p.int("toYear")


def _album_list(ctx: Ctx) -> list[music.Album]:
    kind = ctx.p.need("type")
    size, offset = ctx.p.int("size", 10, 0, PAGE_MAX), ctx.p.int("offset", 0, 0)
    albums = ctx.albums()
    by_name = music.ALBUM_SORTS["name"]
    if kind == "random":
        return random.sample(albums, min(size, len(albums)))
    if kind == "newest":
        albums.sort(key=lambda a: (-a.created_at, a.id))
    elif kind == "alphabeticalByName":
        albums.sort(key=lambda a: (by_name(a), a.id))
    elif kind == "alphabeticalByArtist":
        albums.sort(key=lambda a: (music.ALBUM_SORTS["artist"](a), a.id))
    elif kind in ("frequent", "recent"):
        plays = ctx.album_plays()
        albums = [a for a in albums if a.id in plays]
        at = 0 if kind == "frequent" else 1
        albums.sort(key=lambda a: (-plays[a.id][at], -plays[a.id][1 - at], a.id))
    elif kind == "highest":
        ratings = ctx.marks().ratings
        albums = [a for a in albums if a.id in ratings]
        albums.sort(key=lambda a: (-ratings[a.id], by_name(a), a.id))
    elif kind == "starred":
        stars = ctx.marks().stars["album"]
        albums = [a for a in albums if a.id in stars]
        albums.sort(key=lambda a: (-stars[a.id], a.id))
    elif kind == "byYear":
        lo, hi = ctx.p.int("fromYear"), ctx.p.int("toYear")
        if lo is None or hi is None:
            raise Fail(10, "required parameter is missing: fromYear and toYear")
        albums = [a for a in albums if a.year and min(lo, hi) <= a.year <= max(lo, hi)]
        albums.sort(key=lambda a: ((a.year if lo <= hi else -a.year), by_name(a), a.id))
    elif kind == "byGenre":
        genre = music._norm(ctx.p.need("genre"))
        albums = [a for a in albums if genre in a.genres]
        albums.sort(key=lambda a: (by_name(a), a.id))
    else:
        raise Fail(0, f"unknown list type: {kind}")
    return albums[offset:offset + size]


@method("getAlbumList")
async def get_album_list(ctx: Ctx) -> dict:
    return {"albumList": {"album": [album_child(ctx, a) for a in _album_list(ctx)]}}


@method("getAlbumList2")
async def get_album_list2(ctx: Ctx) -> dict:
    return {"albumList2": {"album": [album_json(ctx, a) for a in _album_list(ctx)]}}


@method("getRandomSongs")
async def get_random_songs(ctx: Ctx) -> dict:
    size = ctx.p.int("size", 10, 0, PAGE_MAX)
    genre = ctx.p.get("genre")
    lo, hi = _years(ctx)
    songs = ctx.songs()
    if genre:
        songs = [s for s in songs if music._norm(genre) in s.genres]
    if lo is not None:
        songs = [s for s in songs if s.year and s.year >= lo]
    if hi is not None:
        songs = [s for s in songs if s.year and s.year <= hi]
    return {"randomSongs": {"song": [song_json(ctx, s) for s in random.sample(songs, min(size, len(songs)))]}}


def _search(ctx: Ctx) -> tuple[list[music.Artist], list[music.Album], list[music.Song]]:
    # Apps send "" (or two quote marks) to list everything, a page at a time.
    q = (ctx.p.get("query") or "").strip().strip('"').strip() or None
    p = ctx.p
    index = ctx.index()
    folder = ctx.folder()
    artists = sorted(music.find_artists(index, q), key=lambda a: (music.ARTIST_SORTS["name"](a), a.id))
    albums = sorted(music.find_albums(index, q), key=lambda a: (music.ALBUM_SORTS["name"](a), a.id))
    songs = sorted(music.find_songs(index, q), key=lambda s: (music.SONG_SORTS["title"](s), s.id))
    if folder is not None:
        songs = [s for s in songs if s.root == folder]
        in_folder = {s.album_id for s in songs}
        albums = [a for a in albums if a.id in in_folder]
    page = lambda items, what: items[p.int(f"{what}Offset", 0, 0):][:p.int(f"{what}Count", 20, 0, SEARCH_MAX)]
    return page(artists, "artist"), page(albums, "album"), page(songs, "song")


@method("search3")
async def search3(ctx: Ctx) -> dict:
    artists, albums, songs = _search(ctx)
    return {"searchResult3": {"artist": [artist_json(ctx, a) for a in artists],
                              "album": [album_json(ctx, a) for a in albums],
                              "song": [song_json(ctx, s) for s in songs]}}


@method("search2")
async def search2(ctx: Ctx) -> dict:
    artists, albums, songs = _search(ctx)
    return {"searchResult2": {"artist": [{"id": a.id, "name": a.name} for a in artists],
                              "album": [album_child(ctx, a) for a in albums],
                              "song": [song_json(ctx, s) for s in songs]}}


# --- playback ----------------------------------------------------------------------------

async def _send(ctx: Ctx, attachment: bool) -> Response:
    song = ctx.song(ctx.p.need("id"))
    if not attachment:
        # As the web player does once a song plays: so seeking in it is quick.
        ctx.store.cache_file(ctx.drive, song.id)
    return await file_response(ctx.request, ctx.store, ctx.drive, song.id, size=song.size,
                               media_type=content_type(song.name),
                               disposition=disposition("attachment" if attachment else "inline", song.name))


@method("stream")
async def stream(ctx: Ctx) -> Response:
    return await _send(ctx, attachment=False)


@method("download")
async def download(ctx: Ctx) -> Response:
    return await _send(ctx, attachment=True)


@method("getCoverArt")
async def get_cover_art(ctx: Ctx) -> Response:
    """The 320 px thumbnail, or, when a larger `size` is asked for, the cover
    inside the song (read from it, and kept for a while)."""
    cover_id = ctx.p.need("id")
    size = ctx.p.int("size", None, 1)
    index = ctx.index()
    song_id = None   # the song whose thumbnail (or cover inside) it is
    if cover_id.startswith("al-"):
        album = index.albums.get(cover_id)
        song_id = album and album.cover
    elif cover_id.startswith("ar-"):
        artist = index.artists.get(cover_id)
        if artist:
            song_id = next((index.albums[a].cover for a in artist.albums + artist.appears_on
                            if index.albums[a].cover), None)
    elif cover_id.startswith("pl-"):
        if cover_id.startswith("pl-" + mixes.PREFIX):
            mix = next((m for m in _mixes(ctx) if m.id == cover_id[3:]), None)
            items = mix.songs if mix else []
        else:
            try:
                items = playlist_songs(ctx, ctx.state.playlists.get(ctx.drive, cover_id[3:]))
            except NotFound:
                items = []
        song_id = next((s if index.songs[s].thumb else index.albums[index.songs[s].album_id].cover
                        for s in items if s in index.songs and _song_cover(index, index.songs[s])), None)
    elif cover_id in index.songs:
        song = index.songs[cover_id]
        song_id = song.id if song.thumb else index.albums[song.album_id].cover
    if song_id is None:
        raise Fail(70, "no cover")
    headers = {"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}
    if size and size > THUMB_SIZE:
        data = await ctx.state.covers.full(ctx.drive, index.songs[song_id])
        if data:
            return Response(data, media_type=_image_type(data), headers=headers)
    data = await ctx.store.thumbnail(ctx.drive, song_id)
    if data is None:
        raise Fail(70, "no cover")
    return Response(data, media_type="image/webp", headers=headers)


def _server_tz(t: float) -> int:
    """Apps don't say their time zone: the server's local one decides which
    day a listen falls on."""
    return time.localtime(t).tm_gmtoff // 60


@method("scrobble")
async def scrobble(ctx: Ctx) -> dict:
    """`submission=false`: the song is playing now. Otherwise each `id`
    (with its `time`, in ms) is a listen."""
    ids = ctx.p.list("id")
    if not ids:
        raise Fail(10, "required parameter is missing: id")
    times = ctx.p.list("time")
    history: History = ctx.state.history
    now = time.time()
    added = False
    for n, song_id in enumerate(ids):
        song = ctx.song(song_id)
        if not ctx.p.bool("submission", True):
            ctx.state.now_playing.set(ctx.drive.id, ctx.client, song.id, song.duration)
            continue
        try:
            at = int(times[n]) / 1000 if n < len(times) else now - (song.duration or 0)
        except ValueError:
            raise Fail(0, "time must be a number") from None
        added |= history.scrobble(ctx.drive.id, song.id, int(at),
                                  int(song.duration * 1000) if song.duration else None,
                                  ctx.client, _server_tz(at))
    if added:
        _saved(ctx)
    return {}


@method("getNowPlaying")
async def get_now_playing(ctx: Ctx) -> dict:
    index = ctx.index()
    now = time.time()
    entries = []
    for n, (player, song_id, since) in enumerate(ctx.state.now_playing.list(ctx.drive.id)):
        song = index.songs.get(song_id)
        if song is not None:
            entries.append({**song_json(ctx, song), "username": ctx.user, "minutesAgo": int((now - since) // 60),
                            "playerId": n, "playerName": player})
    return {"nowPlaying": {"entry": entries}}


# --- stars and ratings -------------------------------------------------------------------

def _kind(target_id: str) -> str:
    return "album" if target_id.startswith("al-") else "artist" if target_id.startswith("ar-") else "song"


def _star_targets(ctx: Ctx) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"song": [], "album": [], "artist": []}
    for target in ctx.p.list("id"):
        out[_kind(target)].append(target)
    out["album"] += ctx.p.list("albumId")
    out["artist"] += ctx.p.list("artistId")
    return out


def _saved(ctx: Ctx) -> None:
    ctx.state.backup.mark_dirty(ctx.state.cfg.music_backup_debounce)


@method("star")
async def star(ctx: Ctx) -> dict:
    index = ctx.index()
    targets = _star_targets(ctx)
    pools = {"song": index.songs, "album": index.albums, "artist": index.artists}
    for kind, ids in targets.items():
        unknown = [i for i in ids if i not in pools[kind]]
        if unknown:
            raise Fail(70, f"no such {kind}: {unknown[0]}")
    favourites: Favourites = ctx.state.favourites
    for kind, ids in targets.items():
        if ids:
            favourites.star(ctx.drive.id, kind, ids)
    _saved(ctx)
    return {}


@method("unstar")
async def unstar(ctx: Ctx) -> dict:
    ctx.settings()
    favourites: Favourites = ctx.state.favourites
    for kind, ids in _star_targets(ctx).items():
        if ids:
            favourites.unstar(ctx.drive.id, kind, ids)
    _saved(ctx)
    return {}


@method("setRating")
async def set_rating(ctx: Ctx) -> dict:
    target = ctx.p.need("id")
    rating = ctx.p.int("rating")
    if rating is None:
        raise Fail(10, "required parameter is missing: rating")
    if not 0 <= rating <= 5:
        raise Fail(0, "a rating is 0 to 5")
    index = ctx.index()
    if rating and target not in index.songs and target not in index.albums and target not in index.artists:
        raise Fail(70, "no such song, album or artist")
    ctx.state.favourites.rate(ctx.drive.id, target, rating)
    _saved(ctx)
    return {}


def _starred(ctx: Ctx) -> tuple[list[music.Artist], list[music.Album], list[music.Song]]:
    index = ctx.index()
    stars = ctx.marks().stars
    newest = lambda kind: sorted(stars[kind], key=lambda i: -stars[kind][i])
    folder = ctx.folder()
    songs = [index.songs[i] for i in newest("song") if i in index.songs]
    albums = [index.albums[i] for i in newest("album") if i in index.albums]
    if folder is not None:
        songs = [s for s in songs if s.root == folder]
        albums = [a for a in albums if any(index.songs[s].root == folder for s in a.songs)]
    return [index.artists[i] for i in newest("artist") if i in index.artists], albums, songs


@method("getStarred2")
async def get_starred2(ctx: Ctx) -> dict:
    artists, albums, songs = _starred(ctx)
    return {"starred2": {"artist": [artist_json(ctx, a) for a in artists],
                         "album": [album_json(ctx, a) for a in albums],
                         "song": [song_json(ctx, s) for s in songs]}}


@method("getStarred")
async def get_starred(ctx: Ctx) -> dict:
    artists, albums, songs = _starred(ctx)
    marks = ctx.marks()
    return {"starred": {"artist": [{"id": a.id, "name": a.name, "starred": _iso(marks.starred("artist", a.id))}
                                   for a in artists],
                        "album": [album_child(ctx, a) for a in albums],
                        "song": [song_json(ctx, s) for s in songs]}}


# --- playlists -------------------------------------------------------------------------------

@method("getPlaylists")
async def get_playlists(ctx: Ctx) -> dict:
    ctx.index()
    return {"playlists": {"playlist": [playlist_json(ctx, p) for p in ctx.state.playlists.all(ctx.drive)]
                          + [mix_json(ctx, m) for m in _mixes(ctx)]}}


@method("getPlaylist")
async def get_playlist(ctx: Ctx) -> dict:
    ctx.index()
    playlist_id = ctx.p.need("id")
    if playlist_id.startswith(mixes.PREFIX):
        return {"playlist": mix_json(ctx, _mix(ctx, playlist_id), entries=True)}
    return {"playlist": playlist_json(ctx, ctx.state.playlists.get(ctx.drive, playlist_id), entries=True)}


def _song_ids(ctx: Ctx, name: str) -> list[str]:
    return [ctx.song(i).id for i in ctx.p.list(name)]


@method("createPlaylist")
async def create_playlist(ctx: Ctx) -> dict:
    """With `playlistId`, replaces that playlist's songs (songs in it that
    have left the library stay where they were), and renames it if `name`
    is given; otherwise a new playlist."""
    store: Playlists = ctx.state.playlists
    index = ctx.index()
    songs = _song_ids(ctx, "songId")
    playlist_id = ctx.p.get("playlistId")
    _not_a_mix(playlist_id)
    if playlist_id:
        old = store.get(ctx.drive, playlist_id)
        _not_smart(old)
        for at, (node_id, _) in enumerate(old.items):
            if node_id not in index.songs:
                songs.insert(min(at, len(songs)), node_id)
        if ctx.p.get("name"):
            store.update(ctx.drive, playlist_id, name=ctx.p.get("name"))
        playlist = store.set_songs(ctx.drive, playlist_id, songs)
    else:
        playlist = store.create(ctx.drive, ctx.p.need("name"), None, songs)
    _saved(ctx)
    return {"playlist": playlist_json(ctx, playlist, entries=True)}


@method("updatePlaylist")
async def update_playlist(ctx: Ctx) -> dict:
    """`songIndexToRemove` counts the songs as getPlaylist lists them."""
    store: Playlists = ctx.state.playlists
    index = ctx.index()
    playlist_id = ctx.p.need("playlistId")
    _not_a_mix(playlist_id)
    playlist = store.get(ctx.drive, playlist_id)
    if ctx.p.list("songIndexToRemove") or ctx.p.list("songIdToAdd"):
        _not_smart(playlist)
    name, comment = ctx.p.get("name"), ctx.p.get("comment")
    if name is not None or comment is not None:
        store.update(ctx.drive, playlist_id, name=name or None, comment=comment or None,
                     clear_comment=comment == "")
    shown = [n for n, (s, _) in enumerate(playlist.items) if s in index.songs]
    remove = set()
    for text in ctx.p.list("songIndexToRemove"):
        try:
            n = int(text)
        except ValueError:
            raise Fail(0, "songIndexToRemove must be a number") from None
        if 0 <= n < len(shown):
            remove.add(shown[n])
    add = _song_ids(ctx, "songIdToAdd")
    if remove or add:
        store.set_songs(ctx.drive, playlist_id,
                        [s for n, (s, _) in enumerate(playlist.items) if n not in remove] + add)
    _saved(ctx)
    return {}


@method("deletePlaylist")
async def delete_playlist(ctx: Ctx) -> dict:
    _not_a_mix(ctx.p.need("id"))
    ctx.state.playlists.delete(ctx.drive, ctx.p.need("id"))
    _saved(ctx)
    return {}


# --- lyrics ------------------------------------------------------------------------------------

async def _lyrics(ctx: Ctx, song: music.Song) -> list[dict]:
    try:
        return await ctx.state.lyrics.find(ctx.drive, song)
    except TransportUnavailable:
        return []   # as if it had none: an app would only show an error


@method("getLyricsBySongId")
async def get_lyrics_by_song_id(ctx: Ctx) -> dict:
    """OpenSubsonic's songLyrics: every set of lyrics found, synced first."""
    song = ctx.song(ctx.p.need("id"))
    found = await _lyrics(ctx, song)
    return {"lyricsList": {"structuredLyrics": [
        {"displayArtist": song.artist or ", ".join(song.artists) or None, "displayTitle": song.title, **x}
        for x in found]}}


@method("getLyrics")
async def get_lyrics(ctx: Ctx) -> dict:
    """The words of the song with this title by this artist (either may be
    left out), as plain text; an empty `lyrics` when none are found. Only
    the first few songs that match are looked in: each may be a read from
    Telegram."""
    artist, title = music._norm(ctx.p.get("artist") or ""), music._norm(ctx.p.get("title") or "")
    if not artist and not title:
        return {"lyrics": {}}
    tries = 3
    for song in sorted(ctx.index().songs.values(), key=lambda s: s.id):
        if title and music._norm(song.title) != title:
            continue
        if artist and artist not in {music._norm(a) for a in song.artists} | {music._norm(song.artist or "")}:
            continue
        found = await _lyrics(ctx, song)
        if found:
            return {"lyrics": {"artist": song.artist or ", ".join(song.artists) or None, "title": song.title,
                               "value": lyrics.plain_text(found[0])}}
        tries -= 1
        if not tries:
            break
    return {"lyrics": {}}


# --- the play queue -----------------------------------------------------------------------------

@method("getPlayQueue")
async def get_play_queue(ctx: Ctx) -> dict:
    """The queue used last, by any app or the web player."""
    index = ctx.index()
    q = ctx.state.queues.current(ctx.drive)
    if q is None:
        return {}
    kept = [n for n, s in enumerate(q.items) if s in index.songs]
    ids = [q.items[n] for n in kept]
    if not ids:
        return {}
    at = min(sum(1 for n in kept if n < q.position), len(ids) - 1)
    return {"playQueue": {
        "current": ids[at], "position": q.position_ms if q.position in kept else 0,
        "username": ctx.user, "changed": _iso(q.updated_at / 1000),
        "changedBy": q.label if q.source == "app" and q.label else "tgdrive",
        "entry": [song_json(ctx, index.songs[s]) for s in ids],
    }}


@method("savePlayQueue")
async def save_play_queue(ctx: Ctx) -> dict:
    """The app's queue becomes the current one (see queues.py): the same app
    saving again updates it, so another device can carry on from it."""
    index = ctx.index()
    ids = [i for i in ctx.p.list("id") if i in index.songs]
    if not ids:
        return {}
    current = ctx.p.get("current")
    store: Queues = ctx.state.queues
    store.start(ctx.drive, ids, position=ids.index(current) if current in ids else 0,
                position_ms=ctx.p.int("position", 0, 0), source="app", label=ctx.client)
    _saved(ctx)
    return {}


# --- similar and top songs -----------------------------------------------------------------------

def _similar(ctx: Ctx, seeds: list[music.Song], count: int) -> list[music.Song]:
    """Scored as Namida does (mixes.similar), within the music folder asked for."""
    index = ctx.index()
    folder = ctx.folder()
    found = [index.songs[s] for s in mixes.similar(_mix_facts(ctx), seeds, count if folder is None else 5 * count)]
    return [s for s in found if folder is None or s.root == folder][:count]


@method("getSimilarSongs", "getSimilarSongs2")
async def get_similar_songs(ctx: Ctx) -> dict:
    target = ctx.p.need("id")
    count = ctx.p.int("count", 50, 0, PAGE_MAX)
    index = ctx.index()
    if target.startswith("ar-"):
        artist = index.artists.get(target)
        seeds = [index.songs[s] for s in artist.songs] if artist else None
    elif target.startswith("al-"):
        album = index.albums.get(target)
        seeds = [index.songs[s] for s in album.songs] if album else None
    else:
        song = index.songs.get(target)
        seeds = [song] if song else None
    if seeds is None:
        raise Fail(70, "no such song, album or artist")
    key = "similarSongs2" if ctx.request.path_params["method"].startswith("getSimilarSongs2") else "similarSongs"
    return {key: {"song": [song_json(ctx, s) for s in _similar(ctx, seeds, count)]}}


@method("getTopSongs")
async def get_top_songs(ctx: Ctx) -> dict:
    """The artist's songs listened to most, from the history."""
    index = ctx.index()
    artist_id = index.artist_ids.get(music._norm(ctx.p.need("artist")))
    count = ctx.p.int("count", 50, 0, PAGE_MAX)
    if artist_id is None:
        return {"topSongs": {"song": []}}
    stats = ctx.stats()
    played = [index.songs[s] for s in index.artists[artist_id].songs if s in stats]
    played.sort(key=lambda s: (-stats[s.id].plays, -stats[s.id].last))
    return {"topSongs": {"song": [song_json(ctx, s) for s in played[:count]]}}


# --- signing in and the route ----------------------------------------------------------------------

async def _sign_in(request: Request, p: Params) -> SignedIn:
    state = request.app.state
    access: MusicAccess = state.music_access
    address = request.client.host if request.client else ""
    api_key, password, user = p.get("apiKey"), p.get("p"), p.get("u")
    if not api_key and not password:
        if p.get("t") or p.get("s"):
            raise Fail(42, "token sign-in isn't supported: use an API key, or turn on your app's "
                           "legacy (plain password) sign-in")
        raise Fail(10, "required parameter is missing: apiKey, or u and p")
    if api_key and password:
        raise Fail(43, "send an API key or a user name and password, not both")
    throttle = state.throttle
    key = ("subsonic", address)
    if throttle.retry_after(key) > 0:
        raise Fail(44 if api_key else 40, "too many failed sign-ins; try again shortly")
    try:
        if api_key:
            signed = access.open_key(api_key)
        else:
            if password.startswith("enc:"):
                try:
                    password = bytes.fromhex(password[4:]).decode("utf-8")
                except ValueError:
                    raise crypto.BadKey("bad enc: password") from None
            if not user:
                raise Fail(10, "required parameter is missing: u")
            if parse_key(password) is not None:
                signed = access.open_key(password)
                if signed.drive.name != user:
                    raise crypto.BadKey("a key of another drive")
            else:
                signed = await access.open_password(user, password)
    except crypto.BadKey:
        throttle.failed(key)
        if api_key:
            raise Fail(44, "invalid API key") from None
        raise Fail(40, "wrong user name or password: the user name is the drive's name") from None
    throttle.succeeded(key)
    if access.used(signed, address, p.get("c")):
        state.backup.mark_dirty(state.cfg.music_backup_debounce)
    return signed


def _client(p: Params) -> str:
    name = " ".join("".join(c for c in (p.get("c") or "") if c.isprintable()).split())
    return name[:60] or "app"


@router.api_route("/{method}", methods=["GET", "POST"])
async def rest(method: str, request: Request):
    name = method.removesuffix(".view")
    try:
        params = await _params(request)
    except Exception:
        params = Params(list(request.query_params.multi_items()))
    try:
        handler = METHODS.get(name)
        if handler is None:
            raise Fail(0, f"not supported: {name}")
        signed = None if name in PUBLIC else await _sign_in(request, params)
        result = await handler(Ctx(request, params, signed, _client(params)))
        if isinstance(result, Response):
            return result
        return _reply(params, result)
    except Fail as e:
        error = {"code": e.code, "message": e.message}
    except NotFound as e:
        error = {"code": 70, "message": str(e)}
    except crypto.BadKey:
        log.error("integrity check failed on %s", request.url.path)
        error = {"code": 0, "message": "stored data failed its integrity check"}
    except StorageError as e:   # TransportUnavailable, Conflict and the rest
        error = {"code": 0, "message": str(e)}
    return _reply(params, {"error": error}, status="failed")
