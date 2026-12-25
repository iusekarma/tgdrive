"""A drive's music library: the songs in the folders chosen for it, and the
albums, artists and genres they make up.

The settings are stored sealed with the drive's music key (`music_library`).
The index is built from the tree and the files' details, in memory, and
rebuilt whenever anything in the tree has changed since (Storage.version)
or the settings have. Names and tags are encrypted in the database, so the
index can't be a query; building it decrypts every name and every song's
details under the library folders, about a second per 50,000 songs.

Ids: a song is its file's node id, so moving the file keeps its history. An
album is `al-` plus an HMAC (with a key of the drive's) of what makes it
that album, and an artist `ar-` plus one of their name: the same from one
build to the next, and giving nothing of the names away.

Grouping:
- An album is the album tag with the album artist tag, when there is one,
  so the same album in two folders is still one album. Without an album
  artist, it is the album tag within its folder: a compilation's songs by
  different artists stay together, and two artists' "Greatest Hits" don't
  merge. Songs with no album tag make an album of their folder.
- An album's artist is its album artist tag (the first name, when it
  splits: "A feat. B" is A's album, B appears on it), else the one artist all its
  songs share, else "Various Artists" (or "Unknown artist" when none of
  them names one).
- Artist, album artist and genre tags are split on separators the settings give ("A;
  B", "A feat. B"), except for names listed to keep whole ("AC/DC").
"""
from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from ..fuzzy import Fuzzy, fold
from ..storage import Drive, Entry, NotFound, Storage, StorageError

#: Files counted as songs, by extension. Some (WMA, APE...) don't play in
#: browsers but do in music apps.
AUDIO = {"mp3", "m4a", "m4b", "aac", "flac", "ogg", "oga", "opus", "wav", "aif", "aiff",
         "wma", "ape", "wv", "mpc", "alac"}

#: Stands for the whole drive in the library's folders: its top has no id.
ROOT = ""

DEFAULTS = {
    "folders": [],   # folder ids, or ROOT for the whole drive
    "artist_separators": [";", " feat. ", " ft. ", " feat ", " ft "],
    "artist_keep": [],
    "genre_separators": [";", ",", "/"],
    "min_duration": 5,
    "min_size": 100 * 1024,
    # A play counts as a listen after this many seconds or this share of the song, whichever is less.
    "listen_seconds": 40,
    "listen_percent": 40,
    # Mixes: the days Top Recents looks back over, and how long Supremacy is.
    "top_recents_days": 3,
    "mix_length": 50,
}

VARIOUS = "Various Artists"
UNKNOWN = "Unknown artist"


def is_audio(name: str) -> bool:
    return os.path.splitext(name)[1][1:].lower() in AUDIO


def needs_tags(info: dict) -> bool:
    """Whether the song's tags are still to be read. A browser that played it
    may have sent its tags and length already; the server's own reading
    marks `tags`, even when it found none."""
    if "tags" in info:
        return False
    return not (("title" in info or "artist" in info) and "duration" in info)


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def _split(text: str | None, separators: list[str], keep: set[str]) -> list[str]:
    """`text` split on any of `separators`; names in `keep` (casefolded) stay whole."""
    if not text:
        return []
    text = " ".join(text.split())   # odd spaces (non-breaking, doubled) as one plain space
    if _norm(text) in keep:
        return [text.strip()]
    parts = [text]
    for sep in separators:
        if not sep:
            continue
        nxt = []
        for part in parts:
            if _norm(part) in keep:
                nxt.append(part)
                continue
            lowered = part.casefold()
            s, at = sep.casefold(), 0
            while (i := lowered.find(s, at)) >= 0:
                nxt.append(part[at:i])
                at = i + len(s)
            nxt.append(part[at:])
        parts = nxt
    out = [p.strip() for p in parts]
    return list(dict.fromkeys(p for p in out if p))


def _position(text: str | None) -> tuple[int, int]:
    """"3/12" → (3, 12); missing parts are 0."""
    if not text:
        return 0, 0
    first, _, second = text.partition("/")
    return (int(first) if first.isdigit() else 0), (int(second) if second.isdigit() else 0)


@dataclass
class Song:
    id: str
    name: str            # file name
    size: int
    created_at: int
    parent_id: str | None
    folder: list[str]    # folder names from the library folder down to the song's own
    root: str            # the library folder it was found in (ROOT for the whole drive)
    thumb: bool
    title: str
    artist: str | None   # as tagged, for showing
    artists: list[str]   # split, each a name in `Index.artists`
    album: str
    album_id: str
    album_artist: str | None
    track: int
    track_total: int
    disc: int
    disc_total: int
    year: int | None
    genre: str | None
    genres: list[str]    # split, each a key in `Index.genres`
    duration: float | None
    bitrate: int | None
    tagged: bool         # tags have been read (by a browser or the server)

    def sort_key(self) -> tuple:
        return (self.disc, self.track, _norm(self.title), self.name)


@dataclass
class Album:
    id: str
    name: str
    artist: str          # album artist, the one shared artist, VARIOUS or UNKNOWN
    artist_id: str | None
    from_folder: bool    # no album tag: named after its folder
    songs: list[str] = field(default_factory=list)   # in track order
    year: int | None = None
    genres: list[str] = field(default_factory=list)
    duration: float = 0.0
    created_at: int = 0  # the newest song's
    cover: str | None = None   # a song id with a thumbnail


@dataclass
class Artist:
    id: str
    name: str
    songs: list[str] = field(default_factory=list)
    albums: list[str] = field(default_factory=list)       # as album artist
    appears_on: list[str] = field(default_factory=list)   # on songs of others' albums


@dataclass
class Genre:
    name: str
    songs: list[str] = field(default_factory=list)
    albums: list[str] = field(default_factory=list)


@dataclass
class Index:
    songs: dict[str, Song]
    albums: dict[str, Album]
    artists: dict[str, Artist]   # by id
    genres: dict[str, Genre]     # by casefolded name
    artist_ids: dict[str, str]   # casefolded name -> id
    untagged: list[str]          # songs whose tags are still to be read
    built_at: float


class Library:
    """Each drive's settings and index. Settings are read from the database
    each time (one small row), the index only rebuilt when stale."""

    def __init__(self, store: Storage):
        self.store = store
        self._cache: dict[str, tuple[int, str, Index]] = {}   # drive id -> (tree version, settings, index)

    # --- settings ---------------------------------------------------------------

    def settings(self, drive: Drive) -> dict | None:
        row = self.store.conn.execute(
            "SELECT settings_enc FROM music_library WHERE drive_id = ?", (drive.id,)).fetchone()
        if row is None:
            return None
        saved = json.loads(drive.keys.open_music("library|" + drive.id, row["settings_enc"]))
        return {**DEFAULTS, **saved}

    def save(self, drive: Drive, settings: dict) -> dict:
        """Replaces the settings. Folders must be folders in the drive, or
        ROOT for the whole drive; the same folder twice, or one inside
        another chosen too, count once."""
        merged = {**DEFAULTS, **settings}
        folders = []
        for folder_id in dict.fromkeys(merged["folders"]):
            if folder_id == ROOT:
                folders.append(folder_id)
                continue
            row = self.store.conn.execute(
                "SELECT kind FROM nodes WHERE id = ? AND drive_id = ?", (folder_id, drive.id)).fetchone()
            if row is None:
                raise NotFound("no such folder")
            if row["kind"] != "dir":
                raise StorageError("music folders must be folders")
            folders.append(folder_id)
        merged["folders"] = folders
        blob = drive.keys.seal_music("library|" + drive.id, json.dumps(merged, separators=(",", ":")).encode())
        with self.store.conn:
            self.store.conn.execute(
                "INSERT OR REPLACE INTO music_library (drive_id, settings_enc, updated_at) VALUES (?, ?, ?)",
                (drive.id, blob, int(time.time())))
        self._cache.pop(drive.id, None)
        return merged

    def remove(self, drive: Drive) -> None:
        """Turns the library off. The songs themselves are untouched."""
        with self.store.conn:
            self.store.conn.execute("DELETE FROM music_library WHERE drive_id = ?", (drive.id,))
        self._cache.pop(drive.id, None)

    # --- the index --------------------------------------------------------------

    def index(self, drive: Drive) -> Index | None:
        """None when the drive has no library."""
        settings = self.settings(drive)
        if settings is None:
            return None
        signature = json.dumps(settings, sort_keys=True)
        cached = self._cache.get(drive.id)
        if cached and cached[0] == self.store.version and cached[1] == signature:
            return cached[2]
        version = self.store.version
        index = build(self.store, drive, settings)
        self._cache[drive.id] = (version, signature, index)
        return index

    def song_ids(self, drive: Drive) -> set[str]:
        index = self.index(drive)
        return set(index.songs) if index else set()


def _files(store: Storage, drive: Drive, folders: list[str]) -> list[tuple[Entry, str | None, list[str], str]]:
    """Every audio file under the folders, with its parent, folder path
    (names from the library folder down) and the library folder it is in.
    Each file once, even when one chosen folder is inside another."""
    seen_dirs: set[str | None] = set()
    found: dict[str, tuple[Entry, str | None, list[str], str]] = {}
    # The whole drive first, so every file's path starts from the top.
    for folder_id in sorted(folders, key=lambda f: f != ROOT):
        if folder_id == ROOT:
            parent, name = None, drive.name
        else:
            try:
                parent, name = folder_id, store.stat(drive, folder_id).name
            except NotFound:
                continue   # deleted since it was chosen
        todo: list[tuple[str | None, list[str]]] = [(parent, [name])]
        while todo:
            parent, path = todo.pop(0)
            if parent in seen_dirs:
                continue
            seen_dirs.add(parent)
            for entry in store.list(drive, parent):
                if entry.kind == "dir":
                    todo.append((entry.id, path + [entry.name]))
                elif is_audio(entry.name):
                    found.setdefault(entry.id, (entry, parent, path, folder_id))
    return list(found.values())


def build(store: Storage, drive: Drive, settings: dict) -> Index:
    files = _files(store, drive, settings["folders"])
    infos = store.infos(drive, [e.id for e, _, _, _ in files])
    artist_seps = settings["artist_separators"]
    genre_seps = settings["genre_separators"]
    keep = {_norm(k) for k in settings["artist_keep"]}
    min_duration, min_size = settings["min_duration"], settings["min_size"]

    songs: dict[str, Song] = {}
    untagged: list[str] = []
    artist_names: dict[str, Counter] = {}    # normalised -> how each spelling is written
    genre_names: dict[str, Counter] = {}
    album_keys: dict[str, tuple[str, dict]] = {}   # album id -> (name, facts)

    for entry, parent, path, root in files:
        info = infos.get(entry.id, {})
        duration = info.get("duration")
        if entry.size < min_size or (duration is not None and duration < min_duration):
            continue
        title = info.get("title") or os.path.splitext(entry.name)[0]
        artists = _split(info.get("artist"), artist_seps, keep)
        album_artist = info.get("album_artist")
        genres = _split(info.get("genre"), genre_seps, set())
        for name in artists + _split(album_artist, artist_seps, keep):
            artist_names.setdefault(_norm(name), Counter())[name] += 1
        for name in genres:
            genre_names.setdefault(_norm(name), Counter())[name] += 1
        if info.get("album"):
            album_name, from_folder = info["album"], False
            key = (f"aa\0{_norm(album_artist)}\0{_norm(album_name)}" if album_artist
                   else f"af\0{parent}\0{_norm(album_name)}")
        else:
            album_name, from_folder = path[-1], True
            key = f"f\0{parent}"
        album_id = "al-" + drive.keys.music_id("album", key)
        album_keys.setdefault(album_id, (album_name, {"from_folder": from_folder}))
        track, track_total = _position(info.get("track"))
        disc, disc_total = _position(info.get("disc"))
        tagged = not needs_tags(info)
        if not tagged:
            untagged.append(entry.id)
        songs[entry.id] = Song(
            id=entry.id, name=entry.name, size=entry.size, created_at=entry.created_at, parent_id=parent,
            folder=path, root=root, thumb=entry.thumb, title=title, artist=info.get("artist"), artists=artists,
            album=album_name, album_id=album_id, album_artist=album_artist,
            track=track, track_total=track_total, disc=disc, disc_total=disc_total,
            year=info.get("year"), genre=info.get("genre"), genres=[_norm(g) for g in genres],
            duration=duration, bitrate=info.get("bitrate"), tagged=tagged,
        )

    # One spelling per artist and genre: the one used most.
    def display(counter: Counter) -> str:
        return counter.most_common(1)[0][0]

    artists: dict[str, Artist] = {}
    by_name: dict[str, str] = {}
    for normed, counter in artist_names.items():
        artist_id = "ar-" + drive.keys.music_id("artist", normed)
        artists[artist_id] = Artist(artist_id, display(counter))
        by_name[normed] = artist_id
    genres: dict[str, Genre] = {n: Genre(display(c)) for n, c in genre_names.items()}

    albums: dict[str, Album] = {}
    for song in songs.values():
        song.artists = [artists[by_name[_norm(a)]].name for a in song.artists]
        name, facts = album_keys[song.album_id]
        album = albums.get(song.album_id)
        if album is None:
            album = albums[song.album_id] = Album(song.album_id, name, "", None, facts["from_folder"])
        album.songs.append(song.id)
        album.duration += song.duration or 0
        album.created_at = max(album.created_at, song.created_at)
        for artist_name in song.artists:
            artists[by_name[_norm(artist_name)]].songs.append(song.id)
        for g in song.genres:
            genres[g].songs.append(song.id)

    for album in albums.values():
        album.songs.sort(key=lambda s: songs[s].sort_key())
        members = [songs[s] for s in album.songs]
        tagged_artist = Counter(s.album_artist for s in members if s.album_artist).most_common(1)
        primary = {s.artists[0] for s in members if s.artists}
        # "A feat. B" as the album artist: the album is A's, and B appears on it.
        album_artists = _split(tagged_artist[0][0], artist_seps, keep) if tagged_artist else []
        if album_artists:
            album.artist = artists[by_name[_norm(album_artists[0])]].name
        elif len(primary) == 1:
            album.artist = next(iter(primary))
        else:
            album.artist = VARIOUS if primary else UNKNOWN
        album.artist_id = by_name.get(_norm(album.artist)) if album.artist not in (VARIOUS, UNKNOWN) else None
        years = Counter(s.year for s in members if s.year)
        album.year = years.most_common(1)[0][0] if years else None
        album.genres = list(dict.fromkeys(g for s in members for g in s.genres))
        album.cover = next((s.id for s in members if s.thumb), None)
        if album.artist_id:
            artists[album.artist_id].albums.append(album.id)
        for artist_id in {by_name[_norm(a)] for s in members for a in s.artists} | {by_name[_norm(a)] for a in album_artists[1:]}:
            if artist_id != album.artist_id:
                artists[artist_id].appears_on.append(album.id)
        for g in album.genres:
            genres[g].albums.append(album.id)

    # Artists named only as an album artist of albums that ended up "Various"
    # still have songs through those albums' tags; any left with nothing go.
    artists = {i: a for i, a in artists.items() if a.songs or a.albums or a.appears_on}
    return Index(songs, albums, artists, genres, {n: i for n, i in by_name.items() if i in artists},
                 untagged, time.time())


# --- queries ------------------------------------------------------------------

def _words(q: str | None) -> list[str]:
    return _norm(q).split() if q else []


def _matches(words: list[str], *texts: str | None) -> bool:
    hay = _norm(" ".join(t for t in texts if t))
    return all(w in hay for w in words)


def _song_texts(s: Song) -> tuple[str | None, ...]:
    """What a search looks for its words in."""
    return s.title, s.artist, s.album, s.album_artist, s.genre, s.name


def _album_texts(a: Album) -> tuple[str | None, ...]:
    return a.name, a.artist


def _artist_texts(a: Artist) -> tuple[str | None, ...]:
    return (a.name,)


def search(pool: list, q: str | None, texts: Callable, fuzzy: bool = False, order: Callable | None = None) -> list:
    """Those of `pool` with every word of `q` in their `texts`; with `fuzzy`
    something close to it will do (see fuzzy.py), and the closest come first.
    `order` is a sort key (with `fuzzy`, among those equally close)."""
    words = _words(q)
    if order is not None:
        pool = sorted(pool, key=order)
    if not words:
        return pool
    if not fuzzy:
        return [x for x in pool if _matches(words, *texts(x))]
    close = Fuzzy(q)
    costs = ((close.cost(fold(" ".join(t for t in texts(x) if t))), x) for x in pool)
    return [x for _, x in sorted(((c, x) for c, x in costs if c is not None), key=lambda found: found[0])]


def find_songs(index: Index, q: str | None = None, artist_id: str | None = None,
               album_id: str | None = None, genre: str | None = None, fuzzy: bool = False,
               order: Callable | None = None) -> list[Song]:
    if album_id is not None:
        album = index.albums.get(album_id)
        pool = [index.songs[s] for s in album.songs] if album else []
    elif artist_id is not None:
        artist = index.artists.get(artist_id)
        pool = [index.songs[s] for s in artist.songs] if artist else []
    elif genre is not None:
        g = index.genres.get(_norm(genre))
        pool = [index.songs[s] for s in g.songs] if g else []
    else:
        pool = list(index.songs.values())
    return search(pool, q, _song_texts, fuzzy, order)


def find_albums(index: Index, q: str | None = None, artist_id: str | None = None,
                genre: str | None = None, fuzzy: bool = False,
                order: Callable | None = None) -> list[Album]:
    if artist_id is not None:
        artist = index.artists.get(artist_id)
        pool = [index.albums[a] for a in artist.albums + artist.appears_on] if artist else []
    elif genre is not None:
        g = index.genres.get(_norm(genre))
        pool = [index.albums[a] for a in g.albums] if g else []
    else:
        pool = list(index.albums.values())
    return search(pool, q, _album_texts, fuzzy, order)


def find_artists(index: Index, q: str | None = None, fuzzy: bool = False,
                 order: Callable | None = None) -> list[Artist]:
    return search(list(index.artists.values()), q, _artist_texts, fuzzy, order)


SONG_SORTS = {
    "album": None,   # by the album's artist, which needs the index: see song_order
    "title": lambda s: (_norm(s.title), s.name),
    "artist": lambda s: (_norm(s.artist or ""), _norm(s.album), s.sort_key()),
    "year": lambda s: (s.year or 0, _norm(s.album), s.sort_key()),
    "added": lambda s: (s.created_at, s.name),
    "duration": lambda s: (s.duration or 0, _norm(s.title)),
}
def song_order(index: Index, sort: str):
    """The sort key for songs: "album" keeps each album's songs together, in
    track order, with albums ordered by their artist."""
    if sort == "album":
        return lambda s: (_norm(index.albums[s.album_id].artist), _norm(s.album), s.album_id, s.sort_key())
    return SONG_SORTS[sort]


ALBUM_SORTS = {
    "name": lambda a: (_norm(a.name), _norm(a.artist)),
    "artist": lambda a: (_norm(a.artist), a.year or 0, _norm(a.name)),
    "year": lambda a: (a.year or 0, _norm(a.name)),
    "added": lambda a: (a.created_at, _norm(a.name)),
}
ARTIST_SORTS = {
    "name": lambda a: _norm(a.name),
    "songs": lambda a: (len(a.songs), _norm(a.name)),
    "albums": lambda a: (len(a.albums), _norm(a.name)),
}


def song_json(index: Index, s: Song) -> dict:
    return {
        "id": s.id, "name": s.name, "size": s.size, "created_at": s.created_at, "thumb": s.thumb,
        "parent_id": s.parent_id, "folder": s.folder,
        "title": s.title, "artist": s.artist,
        "artists": [{"id": index.artist_ids[_norm(a)], "name": a} for a in s.artists
                    if _norm(a) in index.artist_ids],
        "album": s.album, "album_id": s.album_id, "album_artist": s.album_artist,
        "track": s.track or None, "disc": s.disc or None, "year": s.year,
        "genre": s.genre, "genres": [index.genres[g].name for g in s.genres],
        "duration": s.duration, "bitrate": s.bitrate, "tagged": s.tagged,
    }


def album_json(a: Album) -> dict:
    return {
        "id": a.id, "name": a.name, "artist": a.artist, "artist_id": a.artist_id,
        "from_folder": a.from_folder, "songs": len(a.songs), "year": a.year,
        "genres": a.genres, "duration": round(a.duration, 2), "created_at": a.created_at, "cover": a.cover,
    }


def artist_json(index: Index, a: Artist) -> dict:
    cover = next((index.albums[x].cover for x in a.albums + a.appears_on if index.albums[x].cover), None)
    return {"id": a.id, "name": a.name, "songs": len(a.songs), "albums": len(a.albums),
            "appears_on": len(a.appears_on), "cover": cover}


def genre_json(index: Index, g: Genre) -> dict:
    cover = next((index.albums[x].cover for x in g.albums if index.albums[x].cover), None)
    return {"name": g.name, "songs": len(g.songs), "albums": len(g.albums), "cover": cover}
