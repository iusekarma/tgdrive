"""HTTP API.

    uvicorn app.server:app --host 0.0.0.0 --port 8000

Interactive docs are served at /api/docs.
"""
import asyncio
import functools
import hmac
import logging
import math
import mimetypes
import os
import secrets
import time
from contextlib import asynccontextmanager
from collections import Counter
from dataclasses import asdict
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import ClientDisconnect

from . import crypto, db, passing, thumbs
from .backup import BackupScheduler
from .chunkcache import DiskCache
from .config import Config
from .drivestats import drive_stats
from .gallery import Gallery, Item as GalleryItem
from .hashing import HashScanner
from .lengths import LengthScanner
from .photodates import DateScanner
from .music import library as music
from .music import mixes, namida, playlists, queues, smart
from .music import year as music_year
from .music.access import MusicAccess
from .music.history import SOURCES, History
from .music.library import Library
from .music.lyrics import Lyrics
from .music.playlists import Favourites, Playlists
from .music.queues import Queues
from .music.scan import TagScanner
from .music.subsonic import Covers, NowPlaying
from .music.subsonic import router as subsonic_router
from .reformat import Reformatter
from .sendfile import disposition, file_response
from .sessions import LoginThrottle, Session, Sessions
from .traffic import LoopLag, MeteredTransport, Traffic
from .storage import (Conflict, Drive, Entry, Gone, NoSnapshot, NotFound, NoVault, Storage, StorageError,
                      TransportUnavailable, UploadState, catch_up, restore_database)
from .transport import BlobRef
from .uploadqueue import UploadQueue
from .tasks import Tasks
from .torrents import MAX_TORRENT_FILE, Aria2, TorrentError, Torrents, find_magnets
from .urlimport import PasteError, UrlImports, parse_paste
from .livesheets import LiveSheets
from .videosheets import FIRST_LEVELS, THUMBNAIL, FFmpeg, ServerSheets, clear_local
from .vision.client import Worker, WorkerError
from .vision.faces import FaceReader
from .vision.finding import FaceFinder
from .vision.sharp import SharpFrames
from .vision.models import FACES, Models
from .vision.people import OTHER_NAMES_MAX, People, Person
from .vision.search import VisionSearch
from .vision.similar import SimilarPhotos
from .webdav import router as webdav_router
from .zipstream import Member, ZipStream

log = logging.getLogger("tgdrive")

COOKIE = "tgdrive_session"
#: Set by the web UI on what it asks for on its own while nobody is there, which doesn't put off the idle lock.
AUTOMATIC = "X-Tgdrive-Automatic"

#: An unfinished upload nobody has sent to for this long is discarded.
UPLOAD_IDLE_SECONDS = 3600
#: Backups wait while at least this much is still to be uploaded, as they would
#: slow it down: the database's for so many seconds past its time, and that of
#: what photos are searched by, which can be made again, for longer.
BIG_UPLOAD = 512 * 1024 * 1024
BACKUP_HOLD = 30 * 60.0
VECTOR_BACKUP_HOLD = 6 * 3600.0

# Only these are ever rendered by the browser on our origin. Anything else
# (HTML, SVG, ...) could run script against the session, so it is always
# sent as a download.
INLINE_TYPES = {
    "application/pdf", "text/plain",
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/bmp",
}


# --- request bodies ----------------------------------------------------------

DriveName = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]*$")]
NewPassword = Annotated[str, Field(min_length=8, max_length=1024)]
Password = Annotated[str, Field(max_length=1024)]
NodeIds = Annotated[list[str], Field(min_length=1, max_length=10_000)]


class VaultSetup(BaseModel):
    password: NewPassword
    admin_password: str | None = None


class DriveCreate(BaseModel):
    """Leave out `password` for a drive that opens with the master password."""
    name: DriveName
    password: NewPassword | None = None


class DriveRename(BaseModel):
    name: DriveName


class Unlock(BaseModel):
    password: Password


class Recover(BaseModel):
    recovery_key: str = Field(max_length=200)
    new_password: NewPassword


class PasswordChange(BaseModel):
    current_password: Password
    new_password: NewPassword


class DrivePassword(BaseModel):
    """Add, change or remove a drive's own password. `current_password` is
    needed only if it has one; a null `new_password` removes it."""
    current_password: Password | None = None
    new_password: NewPassword | None = None


class WebDavEnable(BaseModel):
    """Confirm with the drive's password, or the master password if it has none."""
    password: Password
    read_only: bool = False


class FolderCreate(BaseModel):
    """With `exist_ok`, a folder already of that name is returned instead of a 409."""
    name: str
    parent_id: str | None = None
    exist_ok: bool = False


class NodeUpdate(BaseModel):
    """Send `name` to rename, `parent_id` to move (null moves to the drive root)."""
    name: str | None = None
    parent_id: str | None = None


class UploadStart(BaseModel):
    """`modified` is the file's last-modified time (any unit, as long as it is
    the same each time). With it, an unfinished upload of the same file is
    resumed instead of refused."""
    filename: str
    parent_id: str | None = None
    size: int = Field(ge=0)
    modified: int | None = None


class QueueGroup(BaseModel):
    """The files a tab was given together: `id` is the tab's own, `name` the folder they are in, if one."""
    id: int
    name: str | None = Field(None, max_length=4096)


class QueueItem(BaseModel):
    """One upload as a tab shows it. The server only checks what it needs to
    keep the line in order; the rest is passed on for other devices to show."""
    id: int
    status: Literal["queued", "uploading", "finishing", "retrying", "offline", "done", "error", "cancelled"]
    name: str = Field(max_length=4096)
    size: int = Field(ge=0)
    sent: int = 0
    stored: int = 0
    moved: int = 0
    speed: float | None = None
    upload: str | None = Field(None, max_length=64)
    note: str | None = Field(None, max_length=1000)
    until: float | None = None
    wait: dict[str, Any] | None = None
    error: str | None = Field(None, max_length=1000)
    group: QueueGroup | None = None


ClientId = Annotated[str, Field(min_length=8, max_length=64)]


class QueueSync(BaseModel):
    """`items` are only those that changed since the last sync, and `removed`
    the ids of those dismissed; `cancel` lists other tabs' items (by key) to
    stop. `epoch` and `since` come from the previous answer."""
    client: ClientId
    items: list[QueueItem] = Field(default=[], max_length=100_000)
    removed: list[int] = Field(default=[], max_length=100_000)
    cancel: list[str] = Field(default=[], max_length=100_000)
    epoch: str | None = None
    since: int = 0


class QueueLeave(BaseModel):
    client: ClientId


class ImportMode(BaseModel):
    """How the file gets to Telegram: `disk` downloads it to the server's disk
    first, at full speed; `stream` sends it on as it arrives; `auto` lets the
    server choose."""
    mode: Literal["auto", "disk", "stream"]


class ImportLink(BaseModel):
    """A new link or curl command for the same file."""
    text: str = Field(min_length=1, max_length=1_000_000)


class ImportStart(BaseModel):
    """`text` holds links, or curl commands (as a browser's "Copy as cURL"
    gives them), any number of each; the files go in the folder `parent_id`."""
    text: str = Field(min_length=1, max_length=4_000_000)
    parent_id: str | None = None
    mode: Literal["auto", "disk", "stream"] = "auto"


class SheetsInfo(BaseModel):
    """How a video's preview sheets are laid out, so a browser can tell which
    frame is where without fetching them. Level 0 has `base` frames spread
    evenly over `span` seconds, and level k > 0 base * 2^(k-1) frames halfway
    between those of the levels before; `levels` of them are complete. Each
    frame is `w` by `h` pixels, 4 to a row, at most 16 to a part. With
    `keyframes`, frames may be the keyframe nearest their moment instead."""
    model_config = {"extra": "forbid"}
    base: int = Field(ge=1, le=64)
    levels: int = Field(ge=0, le=thumbs.SHEET_LEVELS)
    span: float = Field(gt=0, le=10_000_000)
    w: int = Field(ge=1, le=thumbs.SHEET_SIDE // 4)
    h: int = Field(ge=1, le=thumbs.SHEET_SIDE // 4)
    keyframes: bool | None = None


class SheetsMake(BaseModel):
    """`levels`: make the sheets up to this many levels (all the video gets
    when left out). `exact`: each frame at its very moment, which costs
    more from Telegram than the keyframe nearest it."""
    model_config = {"extra": "forbid"}
    levels: int | None = Field(None, ge=1, le=thumbs.SHEET_LEVELS)
    exact: bool = False


class SheetsMakeMany(SheetsMake):
    """`again`: those ffmpeg could make none of before too."""
    ids: NodeIds
    again: bool = False


class SheetsClaim(BaseModel):
    model_config = {"extra": "forbid"}
    ids: list[str] = Field(max_length=1000)


class FileInfo(BaseModel):
    """Details a browser read from a file it had in hand: while uploading it,
    or while showing it. Only what is sent is changed. `modified` is the
    file's own last-modified time and `taken` (EXIF, camera-local, no time
    zone) is "YYYY-MM-DD HH:MM:SS"."""
    model_config = {"extra": "forbid"}
    width: int | None = Field(None, ge=1, le=1_000_000)
    height: int | None = Field(None, ge=1, le=1_000_000)
    duration: float | None = Field(None, ge=0, le=10_000_000)
    modified: int | None = Field(None, ge=0, le=100_000_000_000)
    taken: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
    camera: str | None = Field(None, max_length=200)
    # A song's own tags. `track` and `disc` are "3" or "3/12".
    title: str | None = Field(None, max_length=200)
    artist: str | None = Field(None, max_length=200)
    album: str | None = Field(None, max_length=200)
    album_artist: str | None = Field(None, max_length=200)
    track: str | None = Field(None, pattern=r"^\d{1,4}(/\d{1,4})?$")
    disc: str | None = Field(None, pattern=r"^\d{1,4}(/\d{1,4})?$")
    year: int | None = Field(None, ge=1, le=9999)
    genre: str | None = Field(None, max_length=200)
    sheets: SheetsInfo | None = None


class NodeList(BaseModel):
    ids: NodeIds


class NodesMove(BaseModel):
    ids: NodeIds
    parent_id: str | None = None


class NodesDelete(BaseModel):
    ids: NodeIds


class SetApart(BaseModel):
    # Every one is paired with every other.
    ids: Annotated[list[str], Field(min_length=1, max_length=200)]
    others: Annotated[list[str], Field(min_length=1, max_length=200)] | None = None
    #: False takes it back.
    apart: bool = True


class FoldersMerge(BaseModel):
    """`source` goes into `target`; null is the top of the drive. Without
    `move`, only the copies in `source` go, and its other files stay."""
    model_config = {"extra": "forbid"}
    source: str | None
    target: str | None
    move: bool = True


class MovedFile(BaseModel):
    id: str
    parent_id: str | None
    name: str


class MergeUndo(BaseModel):
    """What the merge answered with."""
    trashed: list[str] = Field(max_length=1_000_000)
    moved: list[MovedFile] = Field(max_length=1_000_000)
    made: list[str] = Field(max_length=1_000_000)


class NodesStar(BaseModel):
    ids: NodeIds
    starred: bool = True


class AlbumCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    ids: list[str] = Field(default_factory=list, max_length=100_000)


class AlbumUpdate(BaseModel):
    """`cover_id` null goes back to the newest file."""
    model_config = {"extra": "forbid"}
    name: str | None = Field(None, min_length=1, max_length=200)
    cover_id: str | None = None


class HiddenFolders(BaseModel):
    ids: list[str] = Field(max_length=10_000)


class FeedSettings(BaseModel):
    """The feed in Gallery (see gallery.py); those left out stay as they are.
    `max_length`: seconds a video may last at most, or null for any."""
    enabled: bool | None = None
    photos: bool | None = None
    videos: bool | None = None
    vertical_only: bool | None = None
    max_length: Annotated[int | None, Field(ge=1, le=86_400)] = None
    include: list[str] | None = Field(None, max_length=1000)
    exclude: list[str] | None = Field(None, max_length=1000)


class DatesStart(BaseModel):
    """`ids` none: every photo and video not dated yet. `again` reads them even if read before."""
    ids: list[str] | None = Field(None, max_length=100_000)
    again: bool = False


class AlbumItems(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=100_000)


class VisionModel(BaseModel):
    model: str = Field(max_length=64)


#: How many folders finding faces can be limited to.
MAX_FACE_FOLDERS = 100


class DriveFaces(BaseModel):
    """`folders`: only what is in these, at any depth; null: the whole drive."""
    # A page from before there could be several sends `folder`, which mustn't pass for the whole drive.
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    full: bool = False
    folders: list[str] | None = Field(None, min_length=1, max_length=MAX_FACE_FOLDERS)


class PersonUpdate(BaseModel):
    """`name` null (or blank) takes the name off, and the others with it; `other_names`,
    in place of those there were, only find them; `cover` is one of their
    faces' ids, null for the server to pick one."""
    model_config = {"extra": "forbid"}
    name: str | None = Field(None, max_length=100)
    other_names: list[Annotated[str, Field(max_length=100)]] | None = Field(None, max_length=OTHER_NAMES_MAX)
    hidden: bool | None = None
    cover: str | None = None


class PersonCover(BaseModel):
    """`frame`: for a face in a video, get the frame it is in from the video."""
    face: str
    frame: bool = False


class PeopleIds(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)


class FacesAssign(BaseModel):
    """`person` is whose the faces are; or `name` that of someone new; neither: nobody's."""
    model_config = {"extra": "forbid"}
    faces: list[str] = Field(min_length=1, max_length=1000)
    person: str | None = None
    name: str | None = Field(None, min_length=1, max_length=100)


class FacesMaybe(BaseModel):
    faces: list[str] = Field(min_length=1, max_length=1000)
    person: str


class FacesCheck(BaseModel):
    files: list[str] = Field(min_length=1, max_length=1000)


class FacesAgain(BaseModel):
    """`full`: at the photos themselves and larger frames of the videos, not thumbnails and previews."""
    files: list[str] = Field(min_length=1, max_length=1000)
    full: bool = False


class FacesReject(BaseModel):
    faces: list[str] = Field(min_length=1, max_length=1000)


class VisionDrive(BaseModel):
    enabled: bool


class LookAuto(BaseModel):
    """`auto`: whether new files are looked at by themselves, or wait for POST .../look."""
    model_config = ConfigDict(extra="forbid")
    auto: bool


class NodeRename(BaseModel):
    id: str
    name: str


class NodesRename(BaseModel):
    items: Annotated[list[NodeRename], Field(min_length=1, max_length=10_000)]


class ReformatStart(BaseModel):
    #: Files and folders (everything under them); none means the whole drive.
    ids: list[str] | None = Field(default=None, max_length=10000)


class HashStart(BaseModel):
    #: Every file with no hash, not only those that share their size with another.
    all: bool = False


class ReadMissing(BaseModel):
    what: Literal["dates", "songs", "lengths"]


class ChunkCount(BaseModel):
    ids: list[str] | None = Field(default=None, max_length=10000)


class ZipCreate(BaseModel):
    ids: NodeIds
    name: str | None = Field(None, max_length=255)


Separator = Annotated[str, Field(min_length=1, max_length=20)]
KeptName = Annotated[str, Field(min_length=1, max_length=200)]


class MusicSettings(BaseModel):
    """A drive's music library. `folders` are the folders it covers, all
    their subfolders included. Artist and genre tags are split on the
    separators ("A; B", "A feat. B"), except names in `artist_keep`
    ("AC/DC"). Files shorter than `min_duration` seconds (when known) or
    smaller than `min_size` bytes aren't songs. A play counts as a listen
    after `listen_seconds`, or `listen_percent` of the song, whichever is
    less. Top Recents looks back `top_recents_days`; Supremacy holds
    `mix_length` songs."""
    model_config = {"extra": "forbid"}
    folders: list[str] = Field(max_length=200)
    artist_separators: list[Separator] = Field(default=music.DEFAULTS["artist_separators"], max_length=30)
    artist_keep: list[KeptName] = Field(default=[], max_length=1000)
    genre_separators: list[Separator] = Field(default=music.DEFAULTS["genre_separators"], max_length=30)
    min_duration: int = Field(default=music.DEFAULTS["min_duration"], ge=0, le=3600)
    min_size: int = Field(default=music.DEFAULTS["min_size"], ge=0, le=100 * 1024 * 1024)
    listen_seconds: int = Field(default=music.DEFAULTS["listen_seconds"], ge=1, le=3600)
    listen_percent: int = Field(default=music.DEFAULTS["listen_percent"], ge=1, le=100)
    top_recents_days: int = Field(default=music.DEFAULTS["top_recents_days"], ge=1, le=60)
    mix_length: int = Field(default=music.DEFAULTS["mix_length"], ge=10, le=500)


class SongsAmong(BaseModel):
    ids: list[str] = Field(max_length=100_000)


class ScanStart(BaseModel):
    """Songs to read the tags of; none means every song in the library that
    has none yet. With `again`, songs already read are read again."""
    ids: list[str] | None = Field(default=None, max_length=100_000)
    again: bool = False


PlayId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")]
TzMinutes = Annotated[int, Field(ge=-16 * 60, le=16 * 60)]
MusicId = Annotated[str, Field(min_length=1, max_length=64)]


class Stars(BaseModel):
    """What to star or unstar: songs, albums and artists, by id."""
    model_config = {"extra": "forbid"}
    songs: list[MusicId] = Field(default=[], max_length=5000)
    albums: list[MusicId] = Field(default=[], max_length=5000)
    artists: list[MusicId] = Field(default=[], max_length=5000)


class Rating(BaseModel):
    """1 to 5; 0 takes the rating away."""
    rating: int = Field(ge=0, le=5)


class SmartRule(BaseModel):
    """One rule of a smart playlist; which keys it takes depends on its
    `field` (see music/smart.py)."""
    model_config = {"extra": "forbid"}
    field: Literal[smart.FIELDS]
    op: Literal[smart.TEXT_OPS] | None = None
    value: Annotated[str, Field(max_length=smart.VALUE_MAX)] | bool | None = None
    min: int | None = None
    max: int | None = None
    days: int | None = None


class SmartRules(BaseModel):
    """A smart playlist's rules: songs that match `all` of them (or `any`),
    in `sort` order, at most `limit` (null for no limit)."""
    model_config = {"extra": "forbid"}
    match: Literal["all", "any"] = "all"
    rules: list[SmartRule] = Field(default=[], max_length=smart.MAX_RULES)
    sort: Literal[smart.SORTS] = "random"
    desc: bool = False
    limit: int | None = Field(default=None, ge=1, le=smart.MAX_SONGS)

    def plain(self) -> dict:
        return self.model_dump(exclude_none=True)


class PlaylistCreate(BaseModel):
    """A playlist of `songs`, or with `rules` a smart one."""
    model_config = {"extra": "forbid"}
    name: str = Field(min_length=1, max_length=playlists.NAME_MAX)
    comment: str | None = Field(default=None, max_length=playlists.COMMENT_MAX)
    songs: list[MusicId] = Field(default=[], max_length=playlists.MAX_ITEMS)
    rules: SmartRules | None = None


class PlaylistEdit(BaseModel):
    """What is given changes; an empty or null comment removes it. `rules`
    only for a smart playlist."""
    model_config = {"extra": "forbid"}
    name: str | None = Field(default=None, min_length=1, max_length=playlists.NAME_MAX)
    comment: str | None = Field(default=None, max_length=playlists.COMMENT_MAX)
    rules: SmartRules | None = None


class PlaylistSongs(BaseModel):
    model_config = {"extra": "forbid"}
    songs: list[MusicId] = Field(max_length=playlists.MAX_ITEMS)


class PlaylistAdd(PlaylistSongs):
    #: Where in the playlist they go; the end when left out.
    position: int | None = Field(default=None, ge=0)


class PlaylistImport(BaseModel):
    """An M3U or M3U8 playlist's text, to make a playlist from."""
    model_config = {"extra": "forbid"}
    name: str = Field(min_length=1, max_length=playlists.NAME_MAX)
    text: str = Field(max_length=4_000_000)


class QueueStart(BaseModel):
    """A queue started from a source. `songs` in playing order; `original`,
    while shuffled, the order it was made in. `index` is the song playing,
    `position` the seconds into it. `source` is the kind ("album"), `label`
    the name shown ("album Record")."""
    model_config = {"extra": "forbid"}
    songs: list[MusicId] = Field(max_length=queues.MAX_ITEMS)
    original: list[MusicId] | None = Field(default=None, max_length=queues.MAX_ITEMS)
    index: int = Field(default=0, ge=0)
    position: float = Field(default=0, ge=0, le=7 * 24 * 3600)
    source: str | None = Field(default=None, max_length=20)
    label: str | None = Field(default=None, max_length=queues.LABEL_MAX)


class QueueEdit(BaseModel):
    """What is given changes. `original` null turns shuffle off."""
    model_config = {"extra": "forbid"}
    songs: list[MusicId] | None = Field(default=None, max_length=queues.MAX_ITEMS)
    original: list[MusicId] | None = Field(default=None, max_length=queues.MAX_ITEMS)
    index: int | None = Field(default=None, ge=0)
    position: float | None = Field(default=None, ge=0, le=7 * 24 * 3600)
    starred: bool | None = None


class MusicKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    password: Password   # the drive's, or the master password: to confirm it's you


class MusicKeyRename(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class MusicPassword(BaseModel):
    password: Password   # to confirm it's you
    new_password: NewPassword


class PlayReport(BaseModel):
    """How far a play has got. The client makes `id` when the song starts
    and sends it again with each report; `listened` is the seconds actually
    heard so far (not the position: seeking doesn't count). `tz` is the
    listener's offset from UTC in minutes east, for which day it was."""
    model_config = {"extra": "forbid"}
    id: PlayId
    song: str = Field(max_length=64)
    started_at: int = Field(ge=0)
    listened: float | None = Field(default=None, ge=0, le=7 * 24 * 3600)
    duration: float | None = Field(default=None, ge=0, le=7 * 24 * 3600)
    source: str | None = Field(default=None, max_length=20)
    tz: TzMinutes = 0


# --- dependencies ------------------------------------------------------------

class Locked(Exception):
    """401 that tells the UI what to ask for: the master password ("vault")
    or a drive's own password ("drive")."""

    def __init__(self, scope: str):
        super().__init__(scope)
        self.scope = scope


# Every dependency is async, as every endpoint is. FastAPI runs a plain `def`
# one in a worker thread, and the database connection is shared: two first
# requests opening a drive at once then read each other's rows ("no such
# drive", "this drive has a password", a failed integrity check). Async ones
# run on the event loop, one at a time between awaits; tests check it.

async def get_store(request: Request) -> Storage:
    return request.app.state.store


async def get_session(request: Request) -> Session | None:
    return request.app.state.sessions.get(request.cookies.get(COOKIE), automatic=AUTOMATIC in request.headers)


async def unlocked_vault(session: Session | None = Depends(get_session)) -> Session:
    if session is None or session.vault is None:
        raise Locked("vault")
    return session


async def unlocked_drive(name: str, session: Session = Depends(unlocked_vault),
                   store: Storage = Depends(get_store)) -> Drive:
    drive = session.drives.get(name)
    if drive is None:
        if store.drive_info(name).protected:
            raise Locked("drive")
        # No password of its own: the vault opens it.
        drive = store.open_drive(session.vault, name)
        session.drives[name] = drive
    return drive


def _session_for(request: Request, response: Response) -> Session:
    """The caller's session, created (and its cookie set) if there is none."""
    state = request.app.state
    session = state.sessions.get(request.cookies.get(COOKIE))
    if session is None:
        token, session = state.sessions.create()
        response.set_cookie(
            COOKIE, token, httponly=True, samesite="strict",
            secure=state.cfg.cookie_secure, path="/",
        )
    return session


async def _throttled(request: Request, scope: str, attempt):
    """Runs a password check under the per-client backoff."""
    throttle: LoginThrottle = request.app.state.throttle
    key = (scope, request.client.host if request.client else "")
    wait = throttle.retry_after(key)
    if wait > 0:
        raise HTTPException(429, "too many attempts; try again shortly",
                            headers={"Retry-After": str(math.ceil(wait))})
    try:
        result = await attempt()
    except crypto.BadKey:
        throttle.failed(key)
        raise HTTPException(401, "wrong password") from None
    throttle.succeeded(key)
    return result


def _changed(request: Request) -> None:
    request.app.state.backup.mark_dirty()


def _uploaded(request: Request, drive: Drive, entry: Entry) -> None:
    """A file was uploaded: a video gets preview sheets made on the server if
    no browser makes them, and a photo or video its date read if none sends it."""
    request.app.state.dates.after_upload(drive, entry)
    sheets: ServerSheets | None = request.app.state.server_sheets
    if sheets is not None:
        sheets.after_upload(drive, entry)
    _look_at_new(request.app, drive)


def _look_at_new(app: FastAPI, drive: Drive) -> None:
    """There is a new file, or a new picture of one, for the models to look at."""
    app.state.vision.nudge(drive)
    app.state.faces.nudge(drive)


def _discard_later(request: Request, refs: list[BlobRef]) -> None:
    """The rows are already gone, so the UI can move on; Telegram catches up
    in the background. Shutdown waits for these."""
    if not refs:
        return
    tasks: set = request.app.state.discards
    task = asyncio.create_task(request.app.state.store.discard(refs))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


# --- routes ------------------------------------------------------------------

router = APIRouter(prefix="/api")


@router.get("/health")
async def health():
    return {"ok": True}


#: How long a check of the pinned snapshot is reused: every open tab asks.
SNAPSHOT_CHECK_SECONDS = 30.0


@router.get("/snapshot")
async def snapshot_status(request: Request, _: Session = Depends(unlocked_vault)):
    """Whether this server's database is still the one in the channel. When
    another server has stored a snapshot since, `conflict` says so, and
    `unsaved` whether this one has changes that would be lost by taking it."""
    store: Storage = request.app.state.store
    state = request.app.state
    now = time.monotonic()
    if now - getattr(state, "snapshot_checked", -SNAPSHOT_CHECK_SECONDS) >= SNAPSHOT_CHECK_SECONDS:
        state.snapshot_checked = now
        try:
            await store.snapshot_conflict()
        except Exception:
            log.warning("could not check the snapshot in the channel", exc_info=True)
    c = store.conflict
    return {"conflict": c is not None, "unsaved": store.has_unsaved,
            "mine": c.mine if c else None, "pinned": c.pinned if c else None}


@router.get("/features")
async def features(request: Request):
    """Switches the UI reads from the server's settings. `debug` (TGDRIVE_DEBUG)
    shows storage internals: chunk counts in Details, and a page of them.
    `ffmpeg` says the server makes video previews (TGDRIVE_FFMPEG).
    `small_file`: files up to this many bytes are packed together (0: none
    are), so they wait on the server's disk, not on Telegram, and a browser
    sends a few of them at once."""
    return {"debug": request.app.state.cfg.debug, "ffmpeg": request.app.state.server_sheets is not None,
            "small_file": request.app.state.store.pack_max_file}


@router.get("/vault")
async def vault_status(request: Request, store: Storage = Depends(get_store),
                       session: Session | None = Depends(get_session)):
    return {
        "initialized": store.vault_exists(),
        "unlocked": session is not None and session.vault is not None,
        "setup_needs_admin": bool(request.app.state.cfg.admin_password),
    }


@router.post("/vault/setup", status_code=201)
async def setup_vault(body: VaultSetup, request: Request, response: Response,
                      store: Storage = Depends(get_store)):
    """First run only: sets the master password. Returns the master recovery key once."""
    admin = request.app.state.cfg.admin_password
    if admin and not hmac.compare_digest(admin.encode(), (body.admin_password or "").encode()):
        raise HTTPException(403, "admin password required to set up tgdrive")
    vault, recovery_key = await store.setup_vault(body.password)
    _session_for(request, response).vault = vault
    _changed(request)
    return {"recovery_key": recovery_key}


@router.post("/vault/unlock")
async def unlock_vault(body: Unlock, request: Request, response: Response,
                       store: Storage = Depends(get_store)):
    vault = await _throttled(request, "vault", lambda: store.unlock_vault(body.password))
    session = _session_for(request, response)
    session.vault = vault
    _carry_on(request, session)
    return {"unlocked": True}


def _carry_on(request: Request, session: Session) -> None:
    """Opens the drives without a password that have downloads from before a
    restart, so those carry on. A drive with a password does when unlocked."""
    state, store = request.app.state, request.app.state.store
    for name in store.drives_opened_by_vault(state.imports.kept_drives | state.torrents.kept_drives):
        try:
            session.drives.setdefault(name, store.open_drive(session.vault, name))
        except Exception:
            log.warning("could not open drive %s to carry on with its downloads", name, exc_info=True)


@router.post("/vault/recover")
async def recover_vault(body: Recover, request: Request, response: Response,
                        store: Storage = Depends(get_store)):
    try:
        vault = store.unlock_vault_with_recovery(body.recovery_key)
    except crypto.BadKey:
        raise HTTPException(401, "wrong recovery key") from None
    await store.set_vault_password(vault, body.new_password)
    session = _session_for(request, response)
    session.vault = vault
    _carry_on(request, session)
    _changed(request)
    return {"unlocked": True}


@router.post("/vault/password")
async def change_vault_password(body: PasswordChange, request: Request,
                                session: Session = Depends(unlocked_vault), store: Storage = Depends(get_store)):
    await _throttled(request, "vault", lambda: store.unlock_vault(body.current_password))
    await store.set_vault_password(session.vault, body.new_password)
    _changed(request)
    return Response(status_code=204)


@router.post("/logout")
async def logout(request: Request):
    """Locks the vault and every drive, on every device."""
    request.app.state.sessions.end()
    response = Response(status_code=204)
    response.delete_cookie(COOKIE, path="/")
    return response


@router.get("/drives")
async def list_drives(session: Session = Depends(unlocked_vault), store: Storage = Depends(get_store)):
    return [
        {"name": d.name, "protected": d.protected, "unlocked": not d.protected or d.name in session.drives,
         "webdav": d.webdav}
        for d in store.list_drives()
    ]


@router.post("/drives", status_code=201)
async def create_drive(body: DriveCreate, request: Request, session: Session = Depends(unlocked_vault),
                       store: Storage = Depends(get_store)):
    drive, recovery_key = await store.create_drive(session.vault, body.name, body.password)
    session.drives[drive.name] = drive
    _changed(request)
    return {"name": drive.name, "protected": drive.protected, "recovery_key": recovery_key}


@router.post("/drives/{name}/unlock")
async def unlock_drive(name: str, body: Unlock, request: Request, session: Session = Depends(unlocked_vault),
                       store: Storage = Depends(get_store)):
    drive = await _throttled(request, name, lambda: store.unlock(session.vault, name, body.password))
    session.drives[name] = drive
    return {"name": name, "unlocked": True}


@router.post("/drives/{name}/lock")
async def lock_drive(name: str, request: Request, session: Session | None = Depends(get_session)):
    if session:
        drive = session.drives.pop(name, None)
        if drive is not None:
            request.app.state.vision.forget(drive.id)   # opened again if another device searches it
    return Response(status_code=204)


@router.post("/drives/{name}/recover")
async def recover_drive(name: str, body: Recover, request: Request, session: Session = Depends(unlocked_vault),
                        store: Storage = Depends(get_store)):
    try:
        drive = store.unlock_with_recovery(name, body.recovery_key)
    except crypto.BadKey:
        raise HTTPException(401, "wrong recovery key") from None
    await store.set_password(session.vault, drive, body.new_password)
    session.drives[name] = drive
    _changed(request)
    return {"name": name, "unlocked": True}


@router.post("/drives/{name}/password")
async def set_drive_password(name: str, body: DrivePassword, request: Request,
                             session: Session = Depends(unlocked_vault), store: Storage = Depends(get_store)):
    """Re-wraps the drive key only: no file is re-encrypted. Returns a recovery
    key, once, when a drive without a password gets one."""
    if store.drive_info(name).protected:
        if body.current_password is None:
            raise HTTPException(400, "current password required")
        drive = await _throttled(request, name, lambda: store.unlock(session.vault, name, body.current_password))
    else:
        drive = store.open_drive(session.vault, name)
        if body.new_password is None:
            return {"protected": False, "recovery_key": None}
    recovery_key = await store.set_password(session.vault, drive, body.new_password)
    # Other sessions holding this drive must now go through its new lock.
    request.app.state.sessions.forget_drive(name)
    session.drives[name] = drive
    _changed(request)
    return {"protected": drive.protected, "recovery_key": recovery_key}


@router.post("/drives/{name}/rename")
async def rename_drive(name: str, body: DriveRename, request: Request, drive: Drive = Depends(unlocked_drive),
                       store: Storage = Depends(get_store)):
    """Renames the drive. A drive with a password must be unlocked first."""
    store.rename_drive(drive, body.name)
    request.app.state.sessions.rename_drive(name, body.name)
    request.app.state.imports.rename_drive(name, body.name)
    request.app.state.torrents.rename_drive(name, body.name)
    _changed(request)
    return {"name": body.name}


async def _confirm(request: Request, session: Session, store: Storage, name: str, password: str) -> Drive:
    """Opens the drive with its password, or with the master password if it has none."""
    if store.drive_info(name).protected:
        return await _throttled(request, name, lambda: store.unlock(session.vault, name, password))
    await _throttled(request, "vault", lambda: store.unlock_vault(password))
    return store.open_drive(session.vault, name)


def _webdav_status(store: Storage, name: str) -> dict:
    access = store.webdav_access(name)
    return {
        "enabled": access is not None,
        "read_only": access.read_only if access else False,
        "created_at": access.created_at if access else None,
        "path": f"/dav/{quote(name)}/",
    }


@router.get("/drives/{name}/webdav")
async def webdav_status(name: str, session: Session = Depends(unlocked_vault), store: Storage = Depends(get_store)):
    """Whether the drive can be mounted over WebDAV at `path`."""
    return _webdav_status(store, name)


@router.post("/drives/{name}/webdav")
async def enable_webdav(name: str, body: WebDavEnable, request: Request, session: Session = Depends(unlocked_vault),
                        store: Storage = Depends(get_store)):
    """Turns on WebDAV, or replaces its password (the old one stops working).
    Returns the new password once. It opens this drive on its own, without
    the master password, so it is only given out after confirming one."""
    drive = await _confirm(request, session, store, name, body.password)
    password = store.enable_webdav(drive, body.read_only)
    _changed(request)
    return {**_webdav_status(store, name), "password": password}


@router.delete("/drives/{name}/webdav", status_code=204)
async def disable_webdav(name: str, request: Request, session: Session = Depends(unlocked_vault),
                         store: Storage = Depends(get_store)):
    store.disable_webdav(name)
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/delete")
async def delete_drive(name: str, body: Unlock, request: Request, session: Session = Depends(unlocked_vault),
                       store: Storage = Depends(get_store)):
    """Permanently deletes the drive and every file in it. Confirm with the
    drive's password, or the master password if it has none."""
    drive = await _confirm(request, session, store, name, body.password)
    _discard_later(request, store.detach_drive(drive))
    request.app.state.sessions.forget_drive(name)
    request.app.state.music_access.forget_drive(drive.id)
    request.app.state.dates.cancel(drive)
    request.app.state.hashes.cancel(drive)
    request.app.state.lengths.cancel(drive)
    request.app.state.similar.scanner.cancel(drive)
    request.app.state.vision.cancel(drive)
    request.app.state.faces.cancel(drive)
    _changed(request)
    return Response(status_code=204)


@router.get("/drives/{name}/nodes")
async def list_nodes(parent: str | None = None, drive: Drive = Depends(unlocked_drive),
                     store: Storage = Depends(get_store)):
    """What is in a folder (the top of the drive without `parent`), the folders
    down to it (`path`) and whether it is starred."""
    path = store.path(drive, parent)
    return {
        "path": [{"id": e.id, "name": e.name} for e in path],
        "starred": bool(path) and path[-1].starred,
        "entries": [asdict(e) for e in store.list(drive, parent)],
    }


@router.get("/drives/{name}/tree")
async def list_tree(parent: str | None = None, drive: Drive = Depends(unlocked_drive),
                    store: Storage = Depends(get_store)):
    """Every file under the folder `parent` (or the whole drive), in its
    subfolders too. Folders themselves are left out."""
    return {"entries": [asdict(e) for e in store.files_under(drive, parent)]}


@router.get("/drives/{name}/search")
async def search(q: Annotated[str, Query(max_length=200)], parent: str | None = None,
                 limit: Annotated[int, Query(ge=1, le=1000)] = 200, fuzzy: bool = False, folders: bool = False,
                 drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """Searches file and folder names under the folder `parent`, or across the
    whole drive; with `fuzzy`, also finds names close to what was typed (typos,
    letters left out), and with `folders`, only folders. `total` counts every match; at most `limit` are returned,
    best first."""
    results, total = store.search(drive, q, limit, parent, fuzzy, folders)
    return {
        "total": total,
        "results": [
            {**asdict(e), "path": [{"id": i, "name": n} for i, n in crumbs]} for e, crumbs in results
        ],
    }


async def get_gallery(request: Request) -> Gallery:
    return request.app.state.gallery


async def get_faces(request: Request) -> FaceFinder:
    return request.app.state.faces


@router.get("/drives/{name}/search/library")
async def search_library(request: Request, q: Annotated[str, Query(max_length=200)], fuzzy: bool = False,
                         limit: Annotated[int, Query(ge=1, le=200)] = 4,
                         drive: Drive = Depends(unlocked_drive), gallery: Gallery = Depends(get_gallery),
                         faces: FaceFinder = Depends(get_faces)):
    """What else in the drive goes by the words of `q`, besides files and
    folders: people (named, not hidden, and in some photo, or maybe in one), by any of their names, photo albums, and
    the music library's artists, albums and songs. Up to `limit` of each;
    `totals` counts them all. `photos`: whether there are any to search in
    the gallery; counting those that match would mean opening every name in
    the drive again. `fuzzy` as in /search."""
    if not q.strip():
        raise HTTPException(422, "nothing to search for")
    among = _shown(gallery, drive)
    named = music.search([p for p in faces.people.people(drive, among) if p.name and (p.files or p.maybe) and not p.hidden],
                         q, lambda p: (p.name, *p.other_names), fuzzy)
    # Picking a face to show someone by can mean opening several, so only for those shown.
    covers = {}
    if named:
        theirs = set().union(*(faces.people.files_of(drive, p.id, maybe=True) for p in named[:limit]))
        covers = await faces.people.covers(drive, among & theirs)
    photo_albums = music.search(gallery.albums(drive), q, lambda a: (a["name"],), fuzzy)
    index = request.app.state.library.index(drive)
    songs = albums = artists = []
    if index is not None:
        songs = music.find_songs(index, q, fuzzy=fuzzy, order=music.SONG_SORTS["title"])
        albums = music.find_albums(index, q, fuzzy=fuzzy, order=music.ALBUM_SORTS["name"])
        artists = music.find_artists(index, q, fuzzy=fuzzy, order=music.ARTIST_SORTS["name"])
    return {
        "totals": {
            "people": len(named), "photo_albums": len(photo_albums),
            "songs": len(songs), "albums": len(albums), "artists": len(artists),
        },
        "photos": bool(among),
        "people": [_person_json(p, covers.get(p.id))
                   for p in named[:limit]],
        "photo_albums": photo_albums[:limit],
        "songs": _songs_json(request, drive, index, songs[:limit]) if index is not None else [],
        "albums": [music.album_json(a) for a in albums[:limit]],
        "artists": [music.artist_json(index, a) for a in artists[:limit]],
    }


@router.post("/drives/{name}/folders", status_code=201)
async def create_folder(body: FolderCreate, request: Request, drive: Drive = Depends(unlocked_drive),
                        store: Storage = Depends(get_store)):
    node_id = store.mkdir(drive, body.parent_id, body.name, body.exist_ok)
    _changed(request)
    return asdict(store.stat(drive, node_id))


@router.patch("/drives/{name}/nodes/{node_id}")
async def update_node(node_id: str, body: NodeUpdate, request: Request,
                      drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    if "parent_id" in body.model_fields_set:
        store.move(drive, node_id, body.parent_id)
        request.app.state.faces.nudge(drive)   # it may be in the folder looked through now
    if body.name is not None:
        store.rename(drive, node_id, body.name)
    _changed(request)
    return asdict(store.stat(drive, node_id))


@router.delete("/drives/{name}/nodes/{node_id}")
async def delete_node(node_id: str, request: Request, drive: Drive = Depends(unlocked_drive),
                      store: Storage = Depends(get_store)):
    _discard_later(request, store.delete_nodes(drive, [node_id]))
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/nodes/move")
async def move_nodes(body: NodesMove, request: Request, drive: Drive = Depends(unlocked_drive),
                     store: Storage = Depends(get_store)):
    """Moves every item or none of them."""
    store.move_many(drive, body.ids, body.parent_id)
    request.app.state.faces.nudge(drive)   # they may be in the folder looked through now
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/nodes/rename")
async def rename_nodes(body: NodesRename, request: Request, drive: Drive = Depends(unlocked_drive),
                       store: Storage = Depends(get_store)):
    """Renames every item or none of them. Items may swap names with each other."""
    store.rename_many(drive, [(i.id, i.name) for i in body.items])
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/nodes/delete")
async def delete_nodes(body: NodesDelete, request: Request, drive: Drive = Depends(unlocked_drive),
                       store: Storage = Depends(get_store)):
    """Deletes the items for good, in the trash or not."""
    _discard_later(request, store.delete_nodes(drive, body.ids))
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/nodes/trash")
async def trash_nodes(body: NodesDelete, request: Request, drive: Drive = Depends(unlocked_drive),
                      store: Storage = Depends(get_store)):
    """Puts the items in the trash, from where they can be restored."""
    store.trash(drive, body.ids)
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/nodes/star")
async def star_nodes(body: NodesStar, request: Request, drive: Drive = Depends(unlocked_drive),
                     store: Storage = Depends(get_store)):
    """Stars the items (`starred` true) or takes their stars off."""
    store.star(drive, body.ids, body.starred)
    _changed(request)
    return Response(status_code=204)


@router.get("/drives/{name}/starred")
async def list_starred(drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """What is starred, newest star first, with where each item is. Items in
    the trash are left out until they are restored."""
    return {
        "entries": [
            {**asdict(e), "starred_at": at, "path": [{"id": p.id, "name": p.name} for p in path]}
            for e, at, path in store.starred(drive)
        ],
    }


async def get_vision(request: Request) -> VisionSearch:
    return request.app.state.vision


@router.get("/drives/{name}/gallery")
async def gallery(kind: Annotated[str | None, Query(pattern="^(image|video)$")] = None,
                  album: str | None = None, folder: str | None = None, person: str | None = None, within: str | None = None,
                  starred: bool = False,
                  q: Annotated[str, Query(max_length=200)] = "", fuzzy: bool = False,
                  content: Annotated[str, Query(max_length=300)] = "", like: str | None = None,
                  match: Annotated[float, Query(ge=-1, le=1)] = 0,
                  order: Annotated[str, Query(pattern="^(newest|oldest)$")] = "newest",
                  offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=1000)] = 200,
                  drive: Drive = Depends(unlocked_drive), gallery: Gallery = Depends(get_gallery),
                  vision: VisionSearch = Depends(get_vision), faces: FaceFinder = Depends(get_faces)):
    """Photos and videos, newest first (or `order` "oldest" first), `limit` from `offset`: the timeline
    (folders hidden from the gallery left out), of it those a `person` is in (those they are only maybe in left out, unless
    all of them is a maybe: `sure` in /people), one album's, or those right
    in one folder (`folder` "root" for the top of the drive), or what is in the
    folder `within` at any depth, hidden or not; of one `kind`
    or both; with `starred`, only what is starred or in a starred folder; with `q`, only
    those with every word of it in their name or (except with `folder`) in a folder's they are in, or a person's in them (`fuzzy`: or something close to it). `total`, `months` (how many in each, in the same order) and
    `undated` (not dated by when taken, nor read for it yet) count every one. `at` is when it was
    taken, last modified or added (`source`); a time taken is the camera's
    own, given as UTC (`local`), so show it in UTC.

    With `content`, those that words describe, or with `like` (a file's id),
    those like it, of the ones above: the best match first, whatever `order`,
    at most a few hundred, and `months` null. Each has a `score`, and in a
    video `moment`, where in it that is (seconds). `match`, from -1 to 1, has
    weaker matches too, or only closer ones. 409 when that isn't set up
    (see /vision)."""
    items = gallery.select(drive, kind, album, folder, starred, q, fuzzy,
                           only=None if person is None else faces.people.files_of(drive, person),
                           also=faces.people.names(drive) if q.strip() else None, within=within)
    ranked = None
    if content.strip() or like is not None:
        found = await vision.find(drive, items, words=content, like=like, match=match)
        items, ranked = [item for item, _ in found], {m.id: m for _, m in found}
    elif order == "oldest":
        items = items[::-1]   # a copy: `select` may hand back the cached list
    first = offset == 0
    return {
        "total": len(items),
        "months": [{"month": m, "count": n} for m, n in gallery.months(items)] if first and ranked is None else None,
        # Of these, how many have no date taken and weren't read for one yet.
        "undated": sum(i.undated for i in items) if first else None,
        "entries": [
            {**_gallery_entry(e, item, path),
             **({"score": ranked[e.id].score, "moment": ranked[e.id].moment} if ranked is not None else {})}
            for e, item, path in gallery.page(drive, items, offset, limit)
        ],
    }


def _gallery_entry(e: Entry, item: GalleryItem, path: list[Entry]) -> dict:
    return {**asdict(e), "media": item.kind, "at": item.at, "source": item.source, "local": item.source == "taken",
            "path": [{"id": p.id, "name": p.name} for p in path]}


@router.get("/drives/{name}/gallery/feed")
async def gallery_feed(seed: Annotated[int, Query(ge=0, le=2**53)] = 0, folder: str | None = None, person: str | None = None,
                       starred: bool = False,
                       order: Annotated[str, Query(pattern="^(shuffle|date|name|size)$")] = "shuffle",
                       desc: bool = False, by_folder: bool = False,
                       offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=200)] = 20,
                       drive: Drive = Depends(unlocked_drive), gallery: Gallery = Depends(get_gallery),
                       faces: FaceFinder = Depends(get_faces)):
    """The feed: photos and videos as its settings choose (see
    /gallery/feed/settings), shuffled by `seed`, `limit` from `offset`. The
    same seed gives the same order while the drive doesn't change, so pages
    follow on; a new one, a new shuffle. With `folder`, only what is in that
    folder ("root": all of the drive), at any depth, hidden or not, whatever
    the settings' folders. With `person`, only what they are in, as their
    page in Gallery shows (of `folder`, with it), whatever the settings' folders.
    With `starred`, only what is starred or in a starred folder, hidden or not,
    again whatever the settings' folders. With an `order` other than "shuffle",
    by "date" (`at`), "name" or "size" instead, the other way round with `desc`;
    `by_folder` goes through one folder after another, each one's own files
    first, then the folders in it by name.
    Entries are as in /gallery, with a video's `duration`, `width` and
    `height` where known (0 for not known)."""
    items = gallery.feed(drive, seed, within=folder,
                         only=None if person is None else faces.people.files_of(drive, person),
                         starred=starred, order=order, desc=desc, by_folder=by_folder)
    return {
        "total": len(items),
        "entries": [
            {**_gallery_entry(e, item, path), "duration": item.duration, "width": item.width, "height": item.height}
            for e, item, path in gallery.page(drive, items, offset, limit)
        ],
    }


@router.get("/drives/{name}/gallery/feed/settings")
async def gallery_feed_settings(request: Request, drive: Drive = Depends(unlocked_drive), gallery: Gallery = Depends(get_gallery)):
    """Whether the feed is on (`enabled`: Gallery offers it), whether it shows
    `photos` and `videos`, only upright videos (`vertical_only`), none longer
    than `max_length` seconds (null: any), only from folders in `include`
    (none: all of the drive) and never from those in `exclude`, at any depth.
    Folders hidden from Gallery stay out unless chosen in `include`. `count`:
    how many it shows; `unread`: how many videos of the drive have no length
    or size read yet, which those two settings leave out until they have."""
    return _feed_settings(request, drive, gallery, gallery.feed_settings(drive))


@router.put("/drives/{name}/gallery/feed/settings")
async def set_gallery_feed_settings(body: FeedSettings, request: Request, drive: Drive = Depends(unlocked_drive),
                                    gallery: Gallery = Depends(get_gallery)):
    """Changes the feed's settings given (a `max_length` given as null: any
    length). With `vertical_only` or a `max_length`, the videos of no known
    length or size are read for them, on the server, in the background."""
    given = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k == "max_length"}
    settings = gallery.set_feed(drive, given)
    if settings["videos"] and (settings["vertical_only"] or settings["max_length"]):
        lengths = request.app.state.lengths
        ids = lengths.missing(drive)
        if ids:
            lengths.add(drive, ids)
            lengths.resume(drive)
    return _feed_settings(request, drive, gallery, settings)


def _feed_settings(request: Request, drive: Drive, gallery: Gallery, settings: dict) -> dict:
    return {**settings, "count": len(gallery.feed(drive, 0)), "unread": len(request.app.state.lengths.missing(drive))}


# Searching photos and videos by what is in them: see app/vision/search.py.

@router.get("/vision")
async def vision_status(vision: VisionSearch = Depends(get_vision), _: Session = Depends(unlocked_vault)):
    """Whether this server can search photos by content (`available`; if not,
    `lacking` are the packages it needs, none when it is turned off), the
    `model` chosen, whether it is downloaded (`ready`), and the `models` there
    are, with how far a `download` is."""
    return vision.status()


@router.put("/vision")
async def choose_vision_model(body: VisionModel, vision: VisionSearch = Depends(get_vision),
                              _: Session = Depends(unlocked_vault)):
    """Chooses the model for every drive, downloading it if it isn't here.
    After a change, each drive's files are looked at again with the new one."""
    vision.use(body.model)
    return vision.status()


@router.delete("/vision/models/{model_id}")
async def remove_vision_model(model_id: str, vision: VisionSearch = Depends(get_vision),
                              _: Session = Depends(unlocked_vault)):
    """Deletes a downloaded model from the server's disk, or stops its download."""
    await vision.remove_model(model_id)
    return vision.status()


@router.get("/faces")
async def faces_status(faces: FaceFinder = Depends(get_faces), _: Session = Depends(unlocked_vault)):
    """Finding faces on this server: whether it can (`available`), the packages
    `lacking`, the `model` and its download, and whether that is here (`ready`)."""
    return faces.reader.status()


@router.put("/faces")
async def download_faces_model(faces: FaceFinder = Depends(get_faces), _: Session = Depends(unlocked_vault)):
    """Downloads the model, unless it is here."""
    faces.reader.download()
    return faces.reader.status()


@router.delete("/faces/model")
async def remove_faces_model(faces: FaceFinder = Depends(get_faces), _: Session = Depends(unlocked_vault)):
    """Deletes the model from the server's disk. What was found with it stays."""
    await faces.remove_model()
    return faces.reader.status()


@router.get("/drives/{name}/faces")
async def drive_faces(drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Whether the drive's photos and videos are looked through for faces
    (`enabled`), new ones by themselves (`auto`),
    and the photos themselves too, not only thumbnails (`full`),
    and the only `folders` looked in, null for the whole drive.
    Of `total` files, how many are still to be looked at (`missing`), have no
    picture to look at (`blank`), are videos without preview frames that could have them (`unframed`) and have faces (`with_faces`); the `photos` a
    full look has still to read, and their size, on or not; how many `people`
    the faces were put together into, and whether more are about to be
    (`grouping`); and the jobs doing each look, with their ids in /tasks."""
    return faces.status(drive)


@router.put("/drives/{name}/faces")
async def set_drive_faces(body: DriveFaces, drive: Drive = Depends(unlocked_drive),
                          faces: FaceFinder = Depends(get_faces)):
    """Turns it on in the drive, which looks through every photo and video in
    it (or in some `folders`) and each new one, or off, which deletes every face
    and person found. Choosing folders later keeps those found elsewhere."""
    if body.enabled:
        faces.enable(drive, body.full, body.folders)
    else:
        await faces.disable(drive)
    return faces.status(drive)


@router.patch("/drives/{name}/faces")
async def set_faces_auto(body: LookAuto, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Whether new files are looked through by themselves. Off, they wait until asked for."""
    faces.set_auto(drive, body.auto)
    return faces.status(drive)


@router.post("/drives/{name}/faces/look", status_code=202)
async def look_for_faces(drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Looks through every file still to be (`missing`, and the `photos` if `full`) now."""
    faces.look_now(drive)
    return faces.status(drive)


@router.get("/drives/{name}/faces/photos")
async def photos_for_faces(folder: Annotated[list[str] | None, Query(max_length=MAX_FACE_FOLDERS)] = None, drive: Drive = Depends(unlocked_drive),
                           faces: FaceFinder = Depends(get_faces)):
    """How many photos (`files`) a full look would have to read in the folder,
    or the whole drive, and their `size`: what choosing it would download."""
    return faces.photos(drive, folder)


@router.get("/drives/{name}/faces/found")
async def found_faces(folder: str | None = None, loose: bool = False, person: str | None = None, maybe: bool = False, removed: bool = False, unnamed: bool = False,
                      order: Literal["files", "alike", "files_alike"] = "files", offset: Annotated[int, Query(ge=0)] = 0,
                      limit: Annotated[int, Query(ge=1, le=1000)] = 200, drive: Drive = Depends(unlocked_drive),
                      faces: FaceFinder = Depends(get_faces), gallery: Gallery = Depends(get_gallery)):
    """Every face found in the photos and videos people are shown of (see
    /people), or in a `folder`, at any depth: as in /files/{id}/faces, each
    with the `file` it is in, those of the newest file first. With `loose`,
    only those of no one yet; with `unnamed`, also those of someone without a name; with `person`, only theirs; with `maybe`, only
    those that are maybe of who they are with; with `removed`, only those said
    not to be faces, which are left out otherwise. `order` "alike" has those that
    look alike next to each other instead, and "files_alike" only within each file.
    `total` counts them all; `files` are the entries
    of the files these are in, as in /gallery."""
    items = gallery.select(drive, within=folder)
    order = order if faces.reader.available else "files"
    total, some = await faces.people.listed(drive, [i.id for i in items], loose, offset, limit, person, maybe, removed, order, unnamed)
    theirs = {f["file"] for f in some}
    shown = [i for i in items if i.id in theirs]
    return {"total": total, "faces": some, "files": [
        {**asdict(e), "media": item.kind, "path": [{"id": p.id, "name": p.name} for p in path]}
        for e, item, path in gallery.page(drive, shown, 0, len(shown))]}


@router.post("/drives/{name}/faces/previews", status_code=202)
async def make_previews_for_faces(request: Request, drive: Drive = Depends(unlocked_drive),
                                  faces: FaceFinder = Depends(get_faces)):
    """Has the server make previews of the videos without one (`unframed`),
    whose frames are then looked through. Each takes a few reads of the video from Telegram."""
    sheets = _server_sheets(request)
    ids = faces.without_frames(drive)
    sheets.ask_many(drive, ids, FIRST_LEVELS, False)
    return {"queued": len(ids)}


def _person_json(p: Person, cover: str | None, getting: bool = False) -> dict:
    return {"id": p.id, "name": p.name, "other_names": p.other_names, "hidden": p.hidden, "files": p.files, "maybe": p.maybe, "sure": p.sure,
            "cover": cover, "chosen": p.cover is not None, "sharp": p.sharp and cover == p.cover, "getting": getting}


def _shown(gallery: Gallery, drive: Drive, folder: str | None = None) -> set[str]:
    """What the timeline shows, or all there is in a folder, at any depth:
    people are counted, and shown, by it."""
    return {item.id for item in gallery.select(drive, within=folder)}


@router.get("/drives/{name}/people")
async def list_people(order: Literal["files", "alike"] = "files", folder: str | None = None,
                      drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces),
                      gallery: Gallery = Depends(get_gallery)):
    """Everyone in the drive's photos and videos (folders hidden from the
    gallery left out), those in the most first: `name` (null: none given), `other_names` they are found by too,
    `hidden`, how many `files` they are in, how many more they are `maybe` in (only blurry
    faces there, from thumbnails and videos), and `cover`, the id of a face to show them by.
    `chosen`: someone chose a face to show them by, `sharp`: it has a larger picture too
    (?sharp=true), and `getting`: that is being got now.
    `sure` is false for someone less certain: made of blurry faces mostly, and nothing was said of them.
    With `order=alike`, each is followed by whoever left looks most like them.
    With `folder`, only who is in it, at any depth, and in how many files there."""
    among = _shown(gallery, drive, folder)
    covers = await faces.people.covers(drive, among, keep=folder is None)
    people = [p for p in faces.people.people(drive, among) if p.files or p.maybe or folder is None]
    if order == "alike" and faces.reader.available:
        people = await faces.people.alike(drive, people, among)
    return {"people": [_person_json(p, covers.get(p.id), faces.covers.getting(p.id))
                       for p in people]}


@router.get("/drives/{name}/people/likeness")
async def people_likeness(of: str, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces),
                          gallery: Gallery = Depends(get_gallery)):
    """How much each person looks like `of`, the id of a face or a person: up to 1, by
    their ids. Whoever has no face large enough to compare is left out."""
    if not faces.reader.available:
        return {"likeness": {}}
    return {"likeness": await faces.people.likeness(drive, of, _shown(gallery, drive))}


@router.patch("/drives/{name}/people/{person_id}", status_code=204)
async def update_person(person_id: str, body: PersonUpdate, drive: Drive = Depends(unlocked_drive),
                        faces: FaceFinder = Depends(get_faces)):
    """Changes what is given. Someone with a name is never made one with another who has one."""
    if "name" in body.model_fields_set:
        faces.people.rename(drive, person_id, body.name)
    if body.other_names is not None:
        faces.people.call_also(drive, person_id, body.other_names)
    if body.hidden is not None:
        faces.people.hide(drive, person_id, body.hidden)
    if "cover" in body.model_fields_set:
        faces.people.set_cover(drive, person_id, body.cover)
        faces.covers.drop(person_id)
    return Response(status_code=204)


@router.put("/drives/{name}/people/{person_id}/cover")
async def choose_cover(person_id: str, body: PersonCover, request: Request, drive: Drive = Depends(unlocked_drive),
                       faces: FaceFinder = Depends(get_faces)):
    """Shows them by this face of theirs, at once, and has the photo it is in read for a sharper picture of it.
    For one in a video, that takes `frame`, and TGDRIVE_FFMPEG (409 without it): part of the video is read.
    `sharp`: whether there is one already; `getting`: whether it is being got, as a task. The small one shows until then."""
    still = functools.partial(faces.still, _server_sheets(request), drive) if body.frame else None
    found = faces.covers.choose(drive, person_id, body.face, still)
    faces.corrected(drive)
    return {"sharp": found == "sharp", "getting": found == "wanted"}


@router.delete("/drives/{name}/people/{person_id}", status_code=204)
async def forget_person(person_id: str, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Forgets the person, their name and what was said of their faces, which are put together afresh."""
    faces.people.delete(drive, person_id)
    faces.corrected(drive)
    return Response(status_code=204)


@router.post("/drives/{name}/people/{person_id}/merge", status_code=204)
async def merge_people(person_id: str, body: PeopleIds, drive: Drive = Depends(unlocked_drive),
                       faces: FaceFinder = Depends(get_faces)):
    """`ids` are the same person as this one, whose name stays (or who gets theirs, if without).
    Any other name one of them had stays as one of `other_names`."""
    faces.people.merge(drive, person_id, body.ids)
    faces.corrected(drive)
    return Response(status_code=204)


@router.post("/drives/{name}/people/{person_id}/remove")
async def not_in_files(person_id: str, body: AlbumItems, drive: Drive = Depends(unlocked_drive),
                       faces: FaceFinder = Depends(get_faces)):
    """The person isn't in the files `ids`. Their faces there may be put with someone else."""
    removed = faces.people.reject_in(drive, person_id, body.ids)
    faces.corrected(drive)
    return {"removed": removed}


@router.get("/drives/{name}/files/{node_id}/faces")
async def file_faces(node_id: str, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """The faces found in a file: whose each is (`person`, null for no one, and
    their `name`), whether someone said it is `nobody`, whether it is large
    enough to be `known` by, and in a video the `moment` it is at, in seconds.
    `maybe`: it is only maybe of that person, as it is blurry and no one said so;
    `seen`: where it was, the "photo" itself, its "thumbnail" or a "video"."""
    return {"faces": faces.people.in_file(drive, node_id)}


@router.get("/drives/{name}/faces/{face_id}/picture")
async def face_picture(face_id: str, sharp: bool = False, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """The face, cut out of its photo or video, as a small square WebP; 404 if there is no picture of it.
    `sharp`: the larger one, if someone is shown by this face and it has one."""
    data = await faces.people.picture(drive, face_id, sharp)
    if data is None:
        raise HTTPException(404, "no picture of this face")
    return Response(data, media_type="image/webp", headers={
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })


@router.post("/drives/{name}/faces/assign")
async def assign_faces(body: FacesAssign, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Says whose these faces are, which grouping then keeps to. A `name` someone goes by already is theirs.
    Answers with the person's id."""
    if body.person is not None and body.name is not None:
        raise HTTPException(422, "either a person or a name")
    person = body.person
    if body.name is not None:
        faces.people.check_faces(drive, body.faces)
        person = faces.people.named(drive, body.name) or faces.people.create(drive, body.name)
    faces.people.assign(drive, body.faces, person)
    faces.corrected(drive)
    return {"person": person}


@router.post("/drives/{name}/faces/maybe", status_code=204)
async def unsay_faces(body: FacesMaybe, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Takes back what /faces/assign or /faces/reject said of these faces: they are only maybe `person`'s again."""
    faces.people.unsay(drive, body.faces, body.person)
    faces.corrected(drive)
    return Response(status_code=204)


@router.post("/drives/{name}/faces/check", status_code=202)
async def check_faces(body: FacesCheck, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Reads these photos in full now, to see the faces in them better, even where only thumbnails
    are looked at. `queued`: how many; videos and photos read in full before are left out."""
    return {"queued": faces.check(drive, body.files)}


@router.post("/drives/{name}/faces/again", status_code=202)
async def look_again_for_faces(body: FacesAgain, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Looks for faces in these photos and videos afresh, however they were looked at before. What is found takes
    the place of what was there; what was said by hand stays. `queued`: how many; `small`: how many of them only by
    their thumbnail or preview, though `full` was asked for; `paused`: they wait, as that job is paused."""
    return faces.look_again(drive, body.files, body.full)


@router.post("/drives/{name}/faces/remove", status_code=204)
async def remove_faces(body: FacesReject, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """These aren't faces at all: they show nowhere any more, even once their files are looked at again."""
    faces.people.remove(drive, body.faces)
    faces.corrected(drive)
    return Response(status_code=204)


@router.post("/drives/{name}/faces/restore", status_code=204)
async def restore_faces(body: FacesReject, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """Takes back /faces/remove: they are faces, of no one yet."""
    faces.people.restore(drive, body.faces)
    faces.corrected(drive)
    return Response(status_code=204)


@router.post("/drives/{name}/faces/reject", status_code=204)
async def reject_faces(body: FacesReject, drive: Drive = Depends(unlocked_drive), faces: FaceFinder = Depends(get_faces)):
    """These faces aren't of the person they are with; they may be put with anyone else."""
    faces.people.reject(drive, body.faces)
    faces.corrected(drive)
    return Response(status_code=204)


@router.get("/drives/{name}/vision")
async def drive_vision(request: Request, drive: Drive = Depends(unlocked_drive),
                       vision: VisionSearch = Depends(get_vision)):
    """Whether the drive can be searched by content (`enabled`), whether new
    files are looked at by themselves (`auto`), how many
    photos and videos it has (`total`), are still to be looked at (`missing`)
    and have no picture to look at (`blank`), and the job doing it (`task`: its id in /tasks)."""
    return vision.drive_status(drive)


@router.put("/drives/{name}/vision")
async def set_drive_vision(body: VisionDrive, request: Request, drive: Drive = Depends(unlocked_drive),
                           vision: VisionSearch = Depends(get_vision)):
    """Turns it on in the drive, which looks at every photo and video in it
    and each new one, or off, which deletes all that was made of them."""
    if body.enabled:
        vision.enable(drive)
    else:
        request.app.state.similar.forget(drive)
        vision.disable(drive)
    return vision.drive_status(drive)


@router.patch("/drives/{name}/vision")
async def set_vision_auto(body: LookAuto, drive: Drive = Depends(unlocked_drive),
                          vision: VisionSearch = Depends(get_vision)):
    """Whether new files are looked at by themselves. Off, they wait until asked for."""
    vision.set_auto(drive, body.auto)
    return vision.drive_status(drive)


@router.post("/drives/{name}/vision/look", status_code=202)
async def look_at_missing(drive: Drive = Depends(unlocked_drive), vision: VisionSearch = Depends(get_vision)):
    """Looks at every file still to be (`missing`) now."""
    vision.look_now(drive)
    return vision.drive_status(drive)


@router.post("/drives/{name}/vision/previews", status_code=202)
async def make_missing_previews(request: Request, drive: Drive = Depends(unlocked_drive),
                                vision: VisionSearch = Depends(get_vision)):
    """Has the server make previews of the videos it has no picture of, which
    are then looked at. Each takes a few reads of the video from Telegram."""
    sheets = _server_sheets(request)
    ids = vision.without_picture(drive)
    sheets.ask_many(drive, ids, 1, False)
    return {"queued": len(ids)}


@router.get("/drives/{name}/gallery/folders")
async def gallery_folders(person: str | None = None, within: str | None = None, drive: Drive = Depends(unlocked_drive),
                          gallery: Gallery = Depends(get_gallery), faces: FaceFinder = Depends(get_faces)):
    """Every folder with photos or videos right in it, the newest first: its
    id ("root" for the top of the drive), name, the folders it is in, how
    many, its newest's id (`cover`) and whether it is hidden from the gallery.
    With `person`, only those with photos or videos they are in (as in /gallery), by
    these alone; those hidden are left out. With `within`, only the folders in
    that one, at any depth, hidden or not."""
    return {"folders": gallery.folders(drive, None if person is None else faces.people.files_of(drive, person), within)}


@router.get("/drives/{name}/gallery/hidden")
async def gallery_hidden(drive: Drive = Depends(unlocked_drive), gallery: Gallery = Depends(get_gallery)):
    """The folders hidden from the gallery: what is in them, at any depth, is
    left out of the timeline and the folder list, though not out of albums."""
    return {"folders": gallery.hidden_folders(drive)}


@router.put("/drives/{name}/gallery/hidden")
async def set_gallery_hidden(body: HiddenFolders, request: Request, drive: Drive = Depends(unlocked_drive),
                             gallery: Gallery = Depends(get_gallery)):
    gallery.set_hidden(drive, body.ids)
    _changed(request)
    return {"folders": gallery.hidden_folders(drive)}


@router.get("/drives/{name}/gallery/dates")
async def gallery_dates(request: Request, drive: Drive = Depends(unlocked_drive),
                        gallery: Gallery = Depends(get_gallery)):
    """The job reading dates, if there is one (see photodates.py), and how
    many photos and videos in the drive, hidden ones included, are still undated."""
    return {"job": request.app.state.dates.status(drive), "undated": len(gallery.undated(drive))}


@router.post("/drives/{name}/gallery/dates")
async def start_gallery_dates(body: DatesStart, request: Request, drive: Drive = Depends(unlocked_drive),
                              gallery: Gallery = Depends(get_gallery)):
    """Reads when photos and videos were taken, on the server, in the
    background: the start of each from Telegram, or the whole of a photo
    that doesn't say there. Adds to a job already running; `added` says how
    many that was."""
    ids = gallery.undated(drive) if body.ids is None else body.ids
    job = request.app.state.dates.add(drive, ids, again=body.again)
    added = job.pop("added")
    return {"job": job, "added": added}


@router.delete("/drives/{name}/gallery/dates", status_code=204)
async def cancel_gallery_dates(request: Request, drive: Drive = Depends(unlocked_drive)):
    request.app.state.dates.cancel(drive)
    return Response(status_code=204)


@router.get("/drives/{name}/albums")
async def list_albums(within: str | None = None, drive: Drive = Depends(unlocked_drive), gallery: Gallery = Depends(get_gallery)):
    """Every album, newest change first, with how many photos and videos it
    shows (none in the trash) and its cover's id (null when empty). With `within`,
    only those with something from that folder, at any depth, by that alone."""
    return {"albums": gallery.albums(drive, within)}


@router.post("/drives/{name}/albums", status_code=201)
async def create_album(body: AlbumCreate, request: Request, drive: Drive = Depends(unlocked_drive),
                       gallery: Gallery = Depends(get_gallery)):
    """A new album, with the photos and videos among `ids` in it (`added` of them)."""
    album_id, added = gallery.create(drive, body.name, body.ids)
    _changed(request)
    return {**gallery.album(drive, album_id), "added": added}


@router.get("/drives/{name}/albums/{album_id}")
async def get_album(album_id: str, drive: Drive = Depends(unlocked_drive), gallery: Gallery = Depends(get_gallery)):
    return gallery.album(drive, album_id)


@router.patch("/drives/{name}/albums/{album_id}")
async def update_album(album_id: str, body: AlbumUpdate, request: Request, drive: Drive = Depends(unlocked_drive),
                       gallery: Gallery = Depends(get_gallery)):
    gallery.update(drive, album_id, name=body.name, cover_id=body.cover_id,
                   clear_cover="cover_id" in body.model_fields_set and body.cover_id is None)
    _changed(request)
    return gallery.album(drive, album_id)


@router.delete("/drives/{name}/albums/{album_id}")
async def delete_album(album_id: str, request: Request, drive: Drive = Depends(unlocked_drive),
                       gallery: Gallery = Depends(get_gallery)):
    """The album goes; its photos and videos stay in the drive."""
    gallery.delete(drive, album_id)
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/albums/{album_id}/add")
async def add_to_album(album_id: str, body: AlbumItems, request: Request, drive: Drive = Depends(unlocked_drive),
                       gallery: Gallery = Depends(get_gallery)):
    """Adds the photos and videos among `ids`; anything else is left out.
    `added` counts those that weren't in it already."""
    added = gallery.add(drive, album_id, body.ids)
    _changed(request)
    return {**gallery.album(drive, album_id), "added": added}


@router.post("/drives/{name}/albums/{album_id}/remove")
async def remove_from_album(album_id: str, body: AlbumItems, request: Request, drive: Drive = Depends(unlocked_drive),
                            gallery: Gallery = Depends(get_gallery)):
    gallery.remove(drive, album_id, body.ids)
    _changed(request)
    return gallery.album(drive, album_id)


@router.get("/drives/{name}/trash")
async def list_trash(request: Request, limit: Annotated[int | None, Query(ge=1, le=10_000)] = None,
                     offset: Annotated[int, Query(ge=0)] = 0, drive: Drive = Depends(unlocked_drive),
                     store: Storage = Depends(get_store)):
    """What is in the trash, newest first, with where each item was and when
    it is deleted for good (`expires_at`, null if never): all of it, or `limit`
    items from `offset` on. `total` counts every item."""
    days = request.app.state.cfg.trash_days
    return {
        "days": days,
        "total": store.trashed_count(drive),
        "entries": [
            {**asdict(e), "trashed_at": at, "expires_at": at + int(days * 86400) if days else None,
             "path": [{"id": p.id, "name": p.name} for p in path]}
            for e, at, path in store.trashed(drive, limit, offset)
        ],
    }


@router.post("/drives/{name}/trash/restore")
async def restore_nodes(body: NodesDelete, request: Request, drive: Drive = Depends(unlocked_drive),
                        store: Storage = Depends(get_store)):
    store.restore(drive, body.ids)
    request.app.state.faces.nudge(drive)
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/trash/empty")
async def empty_trash(request: Request, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    _discard_later(request, store.empty_trash(drive))
    _changed(request)
    return Response(status_code=204)


@router.put("/drives/{name}/files", status_code=201)
async def upload_file(request: Request, filename: str, parent: str | None = None,
                      drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """The request body is the raw file. It is encrypted and forwarded chunk
    by chunk as it arrives, so it is never held in full (a small file waits on
    disk, encrypted, for its pack; see Storage)."""
    try:
        node_id = await store.upload(drive, parent, filename, request.stream())
    except ClientDisconnect:
        return Response(status_code=400)  # nobody is listening; the partial upload is already purged
    _changed(request)
    entry = store.stat(drive, node_id)
    _uploaded(request, drive, entry)
    return asdict(entry)


def _upload_status(state: UploadState) -> dict:
    wait = state.wait
    return {
        "done": False,
        "size": state.size,
        "stored": state.stored,
        "phase": state.phase,
        "wait": wait and {
            "reason": wait.reason,
            "attempt": wait.attempt,
            "attempts": wait.attempts,
            "retry_in": round(state.retry_in, 1),
        },
    }


@router.post("/drives/{name}/uploads", status_code=201)
async def start_upload(body: UploadStart, drive: Drive = Depends(unlocked_drive),
                       store: Storage = Depends(get_store)):
    """Starts a resumable upload and reserves its name. Send the file with
    PUT .../uploads/{id}; if that is cut off, ask GET .../uploads/{id} how
    much is stored and send the rest from there. `stored` is more than 0 when
    an unfinished upload of the same file was picked up again."""
    node_id = None
    if body.modified is not None:
        node_id = store.find_upload(drive, body.parent_id, body.filename, body.size, body.modified)
    if node_id is None:
        node_id = store.start_upload(drive, body.parent_id, body.filename, body.size, body.modified)
    return {"id": node_id, "chunk_size": store.chunk_size, "stored": store.upload_state(drive, node_id).stored}


@router.get("/drives/{name}/uploads")
async def list_uploads(request: Request, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """Unfinished uploads, such as those left by a closed tab. Each holds its
    name until resumed (by starting the same file again), cancelled, or idle
    for an hour. `active` means a request is sending to it right now."""
    return [
        {
            "id": node_id,
            "name": name,
            "path": [{"id": c.id, "name": c.name} for c in path],
            "size": state.size,
            "stored": state.stored,
            "modified": state.modified,
            "active": state.lock.locked(),
        }
        for node_id, name, path, state in store.unfinished_uploads(drive)
        if not request.app.state.imports.owns(node_id)   # the server is fetching these itself
    ]


@router.get("/drives/{name}/uploads/{node_id}")
async def upload_status(node_id: str, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """`stored` bytes are safe in Telegram; resume from there. `phase` says
    what the server is doing, and `wait`, when set, why it is waiting to
    retry Telegram. A finished upload answers with `done` and its entry."""
    try:
        return _upload_status(store.upload_state(drive, node_id))
    except NotFound:
        entry = store.stat(drive, node_id)   # 404 if it is gone, not finished
        return {"done": True, "entry": asdict(entry)}


@router.put("/drives/{name}/uploads/{node_id}")
async def write_upload(node_id: str, request: Request, offset: Annotated[int, Query(ge=0)] = 0,
                       drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """The body is the file from `offset` on. 201 with the entry once the file
    is complete; 200 with the upload's status if the body ended early. 503
    means Telegram gave up for now: what was stored so far is kept."""
    try:
        done = await store.write_upload(drive, node_id, offset, request.stream())
    except ClientDisconnect:
        return Response(status_code=400)   # nobody is listening; resume picks up from what was stored
    if not done:
        return _upload_status(store.upload_state(drive, node_id))
    _changed(request)
    entry = store.stat(drive, node_id)
    _uploaded(request, drive, entry)
    return JSONResponse({"done": True, "entry": asdict(entry)}, status_code=201)


@router.delete("/drives/{name}/uploads/{node_id}", status_code=204)
async def cancel_upload(node_id: str, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    await store.cancel_upload(drive, node_id)
    return Response(status_code=204)


@router.post("/uploads/sync")
async def sync_uploads(body: QueueSync, request: Request, session: Session = Depends(unlocked_vault)):
    """The upload line every device shares; see app/uploadqueue.py. A tab
    sends the next file only when nothing ahead of it in `order` is still
    going, and stops any of its items marked `cancel`."""
    line = request.app.state.uploads.sync(
        body.client, [i.model_dump() for i in body.items], body.removed, body.cancel, body.epoch, body.since)
    # Files the server is fetching from links and torrents: few, so all of them each time.
    torrents: Torrents = request.app.state.torrents
    return {**line, "imports": request.app.state.imports.list() + torrents.list(), "torrents": torrents.available}


@router.post("/uploads/leave", status_code=204)
async def leave_uploads(body: QueueLeave, request: Request, session: Session = Depends(unlocked_vault)):
    """Sent by a closing tab, so the next device need not wait for it to time out."""
    request.app.state.uploads.leave(body.client)
    return Response(status_code=204)


@router.post("/drives/{name}/imports", status_code=201)
async def start_imports(body: ImportStart, request: Request, name: str,
                        drive: Drive = Depends(unlocked_drive)):
    """The server downloads each link (or curl command) and stores the file,
    named as the site names it, in the folder; a name already taken gets a
    number. Magnet links are downloaded as torrents. Progress comes with
    POST /uploads/sync, under `imports`. `skipped` says why any line was
    left out."""
    imports: UrlImports = request.app.state.imports
    torrents: Torrents = request.app.state.torrents
    magnets, rest = find_magnets(body.text)
    sources, skipped = [], []
    if rest.strip():
        try:
            sources, skipped = parse_paste(rest)
        except PasteError as e:
            raise HTTPException(400, str(e)) from None
    if magnets and not torrents.available:
        skipped.append("torrents need aria2c on the server (see TGDRIVE_TORRENTS)")
        magnets = []
    if not sources and not magnets:
        raise HTTPException(400, skipped[0] if len(skipped) == 1 else "no links or curl commands found")
    batch = secrets.token_hex(8) if len(sources) + len(magnets) > 1 else None
    started = [imports.describe(j) for j in imports.add(drive, name, body.parent_id, sources, body.mode, batch)]
    started += [torrents.describe(j) for j in torrents.add_magnets(drive, name, body.parent_id, magnets, batch)]
    return {"imports": started, "skipped": skipped}


@router.put("/drives/{name}/torrents", status_code=201)
async def start_torrent(request: Request, name: str, filename: str = "torrent", parent: str | None = None,
                        drive: Drive = Depends(unlocked_drive)):
    """The body is a .torrent file. The server downloads what it describes
    (without seeding it afterwards) and stores it in the folder `parent`."""
    data = bytearray()
    async for piece in request.stream():
        data += piece
        if len(data) > MAX_TORRENT_FILE:
            raise HTTPException(413, "that .torrent file is too big")
    torrents: Torrents = request.app.state.torrents
    try:
        job = torrents.add_file(drive, name, parent, bytes(data), filename)
    except TorrentError as e:
        raise HTTPException(400, str(e)) from None
    return {"imports": [torrents.describe(job)], "skipped": []}


def _jobs_for(request: Request, job_id: str):
    """Which of the two keeps this download: links or torrents."""
    torrents: Torrents = request.app.state.torrents
    return torrents if torrents.has(job_id) else request.app.state.imports


@router.post("/imports/{job_id}/cancel", status_code=204)
async def cancel_import(job_id: str, request: Request, session: Session = Depends(unlocked_vault)):
    await _jobs_for(request, job_id).cancel(job_id)
    return Response(status_code=204)


@router.post("/imports/{job_id}/retry", status_code=204)
async def retry_import(job_id: str, request: Request, session: Session = Depends(unlocked_vault)):
    """Tries a failed or cancelled download again, from what is stored if any of it still is."""
    _jobs_for(request, job_id).retry(job_id)
    return Response(status_code=204)


@router.post("/imports/{job_id}/mode", status_code=204)
async def set_import_mode(job_id: str, body: ImportMode, request: Request,
                          session: Session = Depends(unlocked_vault)):
    """Changes how a download from a link gets to Telegram. One that is
    running starts over the new way, from what is already stored."""
    imports: UrlImports = request.app.state.imports
    imports.set_mode(job_id, body.mode)
    return Response(status_code=204)


@router.post("/imports/{job_id}/link", status_code=204)
async def relink_import(job_id: str, body: ImportLink, request: Request,
                        session: Session = Depends(unlocked_vault)):
    """Goes on with a new link for the same file, from what is already on
    the server's disk and in Telegram: for a link that expired."""
    try:
        sources, _ = parse_paste(body.text)
    except PasteError as e:
        raise HTTPException(400, str(e)) from None
    if len(sources) != 1:
        raise HTTPException(400, "give one link or curl command")
    imports: UrlImports = request.app.state.imports
    imports.relink(job_id, sources[0])
    return Response(status_code=204)


@router.delete("/imports/{job_id}", status_code=204)
async def dismiss_import(job_id: str, request: Request, session: Session = Depends(unlocked_vault)):
    await _jobs_for(request, job_id).dismiss(job_id)
    return Response(status_code=204)


@router.delete("/imports", status_code=204)
async def dismiss_imports(request: Request, session: Session = Depends(unlocked_vault)):
    """Forgets every download that has stopped."""
    await request.app.state.imports.dismiss()
    await request.app.state.torrents.dismiss()
    return Response(status_code=204)


@router.post("/drives/{name}/files/{node_id}/ahead", status_code=204)
async def fetch_ahead(node_id: str, offset: Annotated[int, Query(ge=0)] = 0,
                      length: Annotated[int | None, Query(ge=1)] = None,
                      drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)) -> None:
    """Starts bringing the file's bytes from `offset` into the server's chunk
    cache, for a download that will start there soon (the next songs in a
    queue), and returns at once. With `length`, only about that much of the
    chunk is fetched when it can be (a format 2 chunk, a transport with
    ranges); otherwise the whole chunk."""
    store.fetch_ahead(drive, node_id, offset, length)


class CacheState(BaseModel):
    size: int
    #: Byte ranges [start, end) that can be read without waiting on Telegram.
    cached: list[tuple[int, int]]


def _cache_state(store: Storage, drive: Drive, node_id: str) -> CacheState:
    return CacheState(size=store.stat(drive, node_id).size, cached=store.cached(drive, node_id))


@router.post("/drives/{name}/files/{node_id}/cache")
async def cache_file(node_id: str, drive: Drive = Depends(unlocked_drive),
                     store: Storage = Depends(get_store)) -> CacheState:
    """Starts bringing the whole file into the server's cache, onto disk when
    there is a music cache (a song once it starts playing, so seeking in it
    is quick), and says how much is there already. One file at a time."""
    state = _cache_state(store, drive, node_id)
    store.cache_file(drive, node_id)
    return state


@router.get("/drives/{name}/files/{node_id}/cache")
async def file_cache_state(node_id: str, drive: Drive = Depends(unlocked_drive),
                           store: Storage = Depends(get_store)) -> CacheState:
    """How much of the file is in the server's cache."""
    return _cache_state(store, drive, node_id)


@router.get("/drives/{name}/files/{node_id}")
async def download_file(node_id: str, request: Request, inline: bool = False,
                        offset: Annotated[int | None, Query(ge=0)] = None,
                        length: Annotated[int | None, Query(ge=0)] = None,
                        filename: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
                        ahead: Annotated[int | None, Query(ge=0)] = None,
                        drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """`offset`, `length` and `filename` serve part of the file as a file of its
    own (a file stored uncompressed inside a zip), ranges and all, so a video
    in an archive can be played and seeked without unpacking it. `ahead` is
    where in the file the client will read next: its chunk is fetched
    alongside, so the two downloads from Telegram overlap."""
    entry = store.stat(drive, node_id)
    if entry.kind != "file":
        raise HTTPException(400, "not a file")
    base, size, shown_name = 0, entry.size, entry.name
    if offset is not None or length is not None:
        if offset is None or length is None or offset + length > entry.size:
            raise HTTPException(400, "offset and length must both be given, within the file")
        base, size = offset, length
        shown_name = filename or shown_name
    if ahead is not None:
        store.fetch_ahead(drive, node_id, ahead)
    media = mimetypes.guess_type(shown_name)[0] or "application/octet-stream"
    show = inline and (media in INLINE_TYPES or media.startswith(("video/", "audio/")))
    return await file_response(request, store, drive, node_id, size=size, media_type=media, base=base,
                               disposition=disposition("inline" if show else "attachment", shown_name))


@router.get("/drives/{name}/files/{node_id}/chunks")
async def chunk_formats(node_id: str, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """How the file is stored: `chunks` in all, and `legacy` of them still in
    the old format, which can be rewritten."""
    return store.chunk_formats(drive, node_id)


@router.get("/drives/{name}/nodes/{node_id}/debug")
async def debug_details(node_id: str, request: Request, drive: Drive = Depends(unlocked_drive),
                        store: Storage = Depends(get_store)):
    """Everything stored about a file or folder, for testing. Only when
    TGDRIVE_DEBUG is on; reads the database and local caches, not Telegram."""
    if not request.app.state.cfg.debug:
        raise HTTPException(404, "debug details are off; set TGDRIVE_DEBUG=true")
    details = store.debug_details(drive, node_id)
    details["drive"] = {"id": drive.id, "name": drive.name, "protected": drive.protected}
    details["reformat"] = request.app.state.reformat.status(drive)
    details["vision"] = request.app.state.vision.debug_details(drive, node_id)
    return details


@router.get("/drives/{name}/debug")
async def debug_drive(request: Request, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """What the whole drive is made of; see app/drivestats.py. Only when
    TGDRIVE_DEBUG is on; reads the database and local disk, not Telegram."""
    if not request.app.state.cfg.debug:
        raise HTTPException(404, "debug details are off; set TGDRIVE_DEBUG=true")
    traffic: Traffic = request.app.state.traffic
    ids, messages = store.chunk_messages(drive, None)
    return {
        "drive": {"id": drive.id, "name": drive.name, "protected": drive.protected},
        **await drive_stats(store, drive),
        "traffic": {"since": traffic.started, **traffic.of_messages(messages).as_dict(),
                    "served": sum(traffic.served.get(i, 0) for i in ids)},
        "reformat": request.app.state.reformat.status(drive),
    }


@router.post("/drives/{name}/debug/read")
async def read_missing(body: ReadMissing, request: Request, drive: Drive = Depends(unlocked_drive),
                       store: Storage = Depends(get_store), gallery: Gallery = Depends(get_gallery)):
    """Reads what isn't known yet of every file in the drive that could have
    it, in the background: `dates` taken, `songs`' details (with or without a
    music library) or videos' `lengths`. `added` says how many files that
    queued; a paused job goes on. Only when TGDRIVE_DEBUG is on."""
    state = request.app.state
    if not state.cfg.debug:
        raise HTTPException(404, "debug details are off; set TGDRIVE_DEBUG=true")
    if body.what == "dates":
        scanner, ids = state.dates, gallery.undated(drive)
    elif body.what == "songs":
        songs = [e.id for e in store.files_under(drive) if music.is_audio(e.name)]
        scanner, ids = state.scanner, [i for i, info in store.infos(drive, songs).items() if music.needs_tags(info)]
    else:
        scanner, ids = state.lengths, state.lengths.missing(drive)
    added = scanner.add(drive, ids)["added"]
    scanner.resume(drive)
    return {"added": added}


@router.post("/drives/{name}/traffic")
async def traffic_of(body: NodeList, request: Request, drive: Drive = Depends(unlocked_drive),
                     store: Storage = Depends(get_store)):
    """What has gone to and from Telegram since the server started: in all,
    and of the messages the given files' chunks are in (and the files under
    given folders), with what was served of those files to browsers. Counts
    only go up: take them before and after something, and subtract. Only
    when TGDRIVE_DEBUG is on."""
    if not request.app.state.cfg.debug:
        raise HTTPException(404, "debug details are off; set TGDRIVE_DEBUG=true")
    traffic: Traffic = request.app.state.traffic
    ids, messages = store.chunk_messages(drive, body.ids)
    return {"total": traffic.total.as_dict(),
            "files": {**traffic.of_messages(messages).as_dict(),
                      "served": sum(traffic.served.get(i, 0) for i in ids)}}


class TaskAction(BaseModel):
    id: str
    action: Literal["cancel", "pause", "resume", "retry", "dismiss", "first", "now"]


class TaskHold(BaseModel):
    held: bool


def _drive_visible(request: Request, session: Session):
    """Whether a drive (by id) is open to this session: it has no password, or it was unlocked."""
    store: Storage = request.app.state.store
    protected = {d.name: d.protected for d in store.list_drives()}
    open_ids = {i for i, name in store.drive_names().items()
                if not protected.get(name, True) or name in session.drives}
    return open_ids.__contains__


@router.get("/tasks")
async def list_tasks(request: Request, session: Session = Depends(unlocked_vault)):
    """Every task going on, in one list; see app/tasks.py. Tasks in locked
    drives are only counted (`hidden`). `held` says background work is paused."""
    # Plain values already. Asked for every second with a row for each file of an
    # upload, FastAPI's own encoding of thousands would hold up everything else.
    return JSONResponse(request.app.state.tasks.list(_drive_visible(request, session)))


@router.post("/tasks/action", status_code=204)
async def task_action(body: TaskAction, request: Request, session: Session = Depends(unlocked_vault)):
    """One of the actions a task lists for itself. With a group's id: that, for each of its tasks that takes it now."""
    await request.app.state.tasks.act(body.id, body.action, _drive_visible(request, session))
    return Response(status_code=204)


@router.post("/tasks/hold")
async def hold_tasks(body: TaskHold, request: Request, session: Session = Depends(unlocked_vault)):
    """Pauses background work (rewriting, tag reading, video previews and
    their sends to Telegram), or lets it go on."""
    request.app.state.tasks.hold(body.held)
    return {"held": body.held}


@router.get("/debug/activity")
async def debug_activity(request: Request, session: Session = Depends(unlocked_vault)):
    """Everything going on right now, for the debug panel: what is being sent
    to and read from Telegram, the last few that finished and the retries
    Telegram asked for, the caches, the small files waiting for their pack,
    uploads in progress, the jobs, the snapshot, and how late the event loop
    runs. Names are given for files in drives this device has unlocked. Only
    when TGDRIVE_DEBUG is on."""
    state = request.app.state
    if not state.cfg.debug:
        raise HTTPException(404, "debug details are off; set TGDRIVE_DEBUG=true")
    store: Storage = state.store
    traffic: Traffic = state.traffic
    active = [t.as_dict() for t in traffic.active.values()]
    recent = [t.as_dict() for t in reversed(traffic.recent)]
    stats = store.debug_stats()

    # What each message is of, and the names of the files involved.
    messages = {(t["chat_id"], t["message_id"]) for t in active + recent if t["message_id"] is not None}
    held = store.describe_messages(messages)
    node_ids: set[str] = {u["id"] for u in stats["uploads"]}
    for t in active + recent:
        if t["what"] is None and t["message_id"] is not None:
            t["what"] = held.get((t["chat_id"], t["message_id"]))
        what = t["what"] or {}
        node_ids.update(what.get("nodes", [])[:5])
        if what.get("node"):
            node_ids.add(what["node"])
    sheets = state.server_sheets.debug_stats() if state.server_sheets is not None else None
    if sheets and sheets["current"]:
        node_ids.add(sheets["current"]["node"])
    if stats["caching_file"]:
        node_ids.add(stats["caching_file"])

    def statuses(jobs: list[dict]) -> dict:
        out: dict[str, int] = {}
        for j in jobs:
            out[j["status"]] = out.get(j["status"], 0) + 1
        return out

    backup: BackupScheduler = state.backup
    lag: LoopLag | None = getattr(state, "loop_lag", None)
    imports, torrents = state.imports.list(), state.torrents.list()
    return {
        "now": time.time(),
        "started": traffic.started,
        "total": traffic.total.as_dict(),
        "failed": traffic.failed,
        "active": active,
        "recent": recent,
        "waits": list(reversed(traffic.waits)),
        "loop": lag.as_dict() if lag is not None else None,
        "telegram": state.store.transport.debug_stats() if hasattr(state.store.transport, "debug_stats") else None,
        "storage": stats,
        "backup": backup.debug_stats(),
        "vector_backup": state.vector_backup.debug_stats(),
        "jobs": {"imports": statuses(imports), "torrents": statuses(torrents), "sheets": sheets,
                 "line": state.uploads.debug_stats()},
        "nodes": store.describe_nodes(list(session.drives.values()), node_ids),
    }


@router.post("/drives/{name}/sizes")
async def tree_size(body: NodeList, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """How many files and folders the given items and everything under them
    come to, and the files' size in bytes. Reads only the database."""
    return store.tree_size(drive, body.ids)


@router.post("/drives/{name}/chunks")
async def chunk_totals(body: ChunkCount, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """The same as a file's /chunks, summed over the given files and
    everything under the given folders (or the whole drive), with `files`,
    how many files that covers. Reads only the database."""
    return store.chunk_totals(drive, body.ids)


@router.get("/drives/{name}/reformat")
async def reformat_status(request: Request, drive: Drive = Depends(unlocked_drive),
                          store: Storage = Depends(get_store)):
    """`legacy` is how many chunks in the drive are still in the old format
    and can be rewritten; `job` the rewriting in progress, or the last one."""
    return {"legacy": store.legacy_count(drive), "job": request.app.state.reformat.status(drive)}


@router.post("/drives/{name}/reformat")
async def start_reformat(body: ReformatStart, request: Request, drive: Drive = Depends(unlocked_drive),
                         store: Storage = Depends(get_store)):
    """Rewrites the old-format chunks of the given items, or the whole drive,
    in the background. Adds to a job already running; `added` says how many
    chunks that was (none when everything there is new already)."""
    job = request.app.state.reformat.add(drive, body.ids)
    added = job.pop("added")
    return {"legacy": store.legacy_count(drive), "job": job, "added": added}


@router.post("/drives/{name}/reformat/pause")
async def pause_reformat(request: Request, drive: Drive = Depends(unlocked_drive),
                         store: Storage = Depends(get_store)):
    return {"legacy": store.legacy_count(drive), "job": request.app.state.reformat.pause(drive)}


@router.post("/drives/{name}/reformat/resume")
async def resume_reformat(request: Request, drive: Drive = Depends(unlocked_drive),
                          store: Storage = Depends(get_store)):
    return {"legacy": store.legacy_count(drive), "job": request.app.state.reformat.resume(drive)}


@router.delete("/drives/{name}/reformat", status_code=204)
async def cancel_reformat(request: Request, drive: Drive = Depends(unlocked_drive)):
    request.app.state.reformat.cancel(drive)
    return Response(status_code=204)


def _hash_status(request: Request, drive: Drive) -> dict:
    hashes: HashScanner = request.app.state.hashes
    return {**hashes.counts(drive), "job": hashes.status(drive)}


@router.get("/drives/{name}/hashes")
async def hash_status(request: Request, drive: Drive = Depends(unlocked_drive)):
    """`unhashed` is how many files (trash left out) have no content hash,
    and their bytes; `twins` those of them that share their size with another
    file, the only ones that can be copies; `job` the hashing going on, or the last."""
    return _hash_status(request, drive)


@router.post("/drives/{name}/hashes")
async def start_hashes(body: HashStart, request: Request, drive: Drive = Depends(unlocked_drive),
                       store: Storage = Depends(get_store)):
    """Hashes files stored without one, in the background: the `twins`, or
    with `all` every one. Each is downloaded whole from Telegram, and what
    else isn't known of it is learned on the way. Goes on with a paused job."""
    hashes: HashScanner = request.app.state.hashes
    added = hashes.add(drive, [i for i, _, twin in store.unhashed(drive) if twin or body.all])["added"]
    hashes.resume(drive)
    return {**_hash_status(request, drive), "added": added}


@router.post("/drives/{name}/hashes/pause")
async def pause_hashes(request: Request, drive: Drive = Depends(unlocked_drive)):
    request.app.state.hashes.pause(drive)
    return _hash_status(request, drive)


@router.post("/drives/{name}/hashes/resume")
async def resume_hashes(request: Request, drive: Drive = Depends(unlocked_drive)):
    request.app.state.hashes.resume(drive)
    return _hash_status(request, drive)


@router.delete("/drives/{name}/hashes", status_code=204)
async def cancel_hashes(request: Request, drive: Drive = Depends(unlocked_drive)):
    request.app.state.hashes.cancel(drive)
    return Response(status_code=204)


@router.get("/drives/{name}/duplicates")
async def list_duplicates(limit: Annotated[int, Query(ge=1, le=10_000)] = 100, offset: Annotated[int, Query(ge=0)] = 0,
                          folder: str | None = None, elsewhere: bool = False, drive: Drive = Depends(unlocked_drive),
                          store: Storage = Depends(get_store)):
    """Files with the same contents as another in the drive, by content hash:
    `groups` of them, those that waste the most first and the first uploaded
    first in each, with where each file is, `limit` of them from `offset` on. `total` counts every group,
    `copies` the files that could go with one of each kept, `wasted` their
    bytes. A file with no hash yet isn't looked at (see /hashes). With
    `folder`, only files in it, subfolders included, count; with `elsewhere`
    too, those in it that have a copy anywhere in the drive, and that copy."""
    found = store.duplicates(drive, limit, folder, elsewhere, offset)
    return {**found, "groups": [
        {"size": size, "entries": [{**asdict(e), "path": [{"id": p.id, "name": p.name} for p in path]}
                                   for e, path in files]}
        for size, files in found["groups"]]}


@router.post("/drives/{name}/duplicates/trash", status_code=204)
async def trash_duplicates(body: NodesDelete, request: Request, drive: Drive = Depends(unlocked_drive),
                           store: Storage = Depends(get_store)):
    """Puts copies in the trash. 409, and nothing is moved, if that would
    leave no copy of one of them outside it."""
    store.trash_copies(drive, body.ids)
    _changed(request)
    return Response(status_code=204)


async def get_similar(request: Request) -> SimilarPhotos:
    return request.app.state.similar


Closeness = Annotated[float, Query(ge=-1, le=1)]


@router.get("/drives/{name}/similar")
async def list_similar(limit: Annotated[int, Query(ge=1, le=10_000)] = 100, offset: Annotated[int, Query(ge=0)] = 0,
                       closeness: Closeness = 0,
                       folder: str | None = None, elsewhere: bool = False,
                       drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store),
                       gallery: Gallery = Depends(get_gallery), similar: SimilarPhotos = Depends(get_similar)):
    """Photos and videos that are alike, as found so far (see POST
    /similar/look), those with the most to gain first. In a `checked` group they
    are one picture at another size, quality or crop, by their pixels; in any
    other they look alike, at least as much as `closeness` asks: from -1,
    looser, to 1. Photos are checked if the server `checks` (OpenCV is
    installed), videos never. The best of each group is its first entry, and
    `pairs` are those found alike. `total` counts every group and `wasted` the
    bytes of all but the best. A checked group of many is given as its pairs, so
    a file can be in several. `lacking` names what the server hasn't got to
    search by content, `ready` is false while that is off in the drive, `listing`
    is true while what looks alike is worked out, and `job` is the checking.
    `offset`, `folder` and `elsewhere` are as for /duplicates."""
    groups = similar.groups(drive, closeness, folder, elsewhere)
    items = {i.id: i for i in gallery.items(drive)}
    return {**similar.status(drive), "total": len(groups), "wasted": sum(g.wasted for g in groups), "groups": [
        {"wasted": g.wasted, "checked": g.checked, "pairs": g.pairs, "entries": [
            {**asdict(store.stat(drive, i)), "path": [{"id": p.id, "name": p.name} for p in store.path(drive, i)[:-1]],
             "width": items[i].width or None, "height": items[i].height or None, "duration": items[i].duration}
            for i in g.ids]}
        for g in groups[offset:offset + limit]]}


@router.post("/drives/{name}/similar/look", status_code=202)
async def look_for_similar(drive: Drive = Depends(unlocked_drive), similar: SimilarPhotos = Depends(get_similar)):
    """Lists photos and videos that look alike afresh and, where the server
    checks photos, compares those that weren't yet, or goes on with it. 409 if
    the drive can't be searched by content."""
    similar.look(drive)
    return similar.status(drive)


@router.post("/drives/{name}/similar/trash", status_code=204)
async def trash_similar(body: NodesDelete, request: Request, closeness: Closeness = 0,
                        drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store),
                        similar: SimilarPhotos = Depends(get_similar)):
    """Puts similar files in the trash. 409, and nothing is moved, if that
    would leave none of a group, as GET /similar with that `closeness` has them."""
    similar.check_trash(drive, body.ids, closeness)
    store.trash(drive, body.ids)
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/similar/apart", status_code=204)
async def set_similar_apart(body: SetApart, request: Request, drive: Drive = Depends(unlocked_drive),
                            similar: SimilarPhotos = Depends(get_similar)):
    """Says that the files `ids` aren't like each other or, if given, like
    `others`: they aren't listed together again. `apart` false takes that back."""
    similar.set_apart(drive, body.ids, body.others, body.apart)
    _changed(request)
    return Response(status_code=204)


@router.get("/drives/{name}/duplicates/folders")
async def list_duplicate_folders(limit: Annotated[int, Query(ge=1, le=1000)] = 50, offset: Annotated[int, Query(ge=0)] = 0,
                                 folder: str | None = None, elsewhere: bool = False,
                                 drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """Pairs of folders with files in common, by content hash, those that
    share the most first, `limit` of them from `offset` on. `total` counts every pair; `common` the contents
    left out for being in too many folders to say anything about them. With
    `folder`, only pairs in it (or of it and one in it); with `elsewhere` too,
    those with one of the two in it."""
    found = store.folder_pairs(drive, limit, folder, elsewhere, offset)
    return {**found, "pairs": [
        {**pair, "folders": [{**f, "path": [{"id": p.id, "name": p.name} for p in f["path"]]} for f in pair["folders"]]}
        for pair in found["pairs"]]}


@router.post("/drives/{name}/duplicates/folders/plan")
async def plan_merge(body: FoldersMerge, limit: Annotated[int, Query(ge=0, le=10_000)] = 200,
                     drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """What merging the folders would do, changing nothing: the `copies` that
    go to the trash, the files that move (`moves`, `renamed` counting those
    whose name is taken there) and those that stay (`rest`), each with its
    first `limit` `entries`: `place` is where in the folder the file is,
    `new_name` the name it gets if it can't keep its own, and `kept` where the
    file is that a copy is a copy of, from the top of the drive. `unhashed` of the files that aren't copies
    have no hash yet, so could be."""
    plan = store.merge_plan(drive, body.source, body.target, body.move)

    def part(rows):
        return {"files": len(rows), "size": sum(r["size"] for r in rows)}

    def entries(rows):
        return [{**asdict(store.stat(drive, r["id"])), "place": plan.names[r["id"]]} for r in rows[:limit]]
    moved = [r for r, _, _ in plan.moves]
    new_names = [None if plan.names[r["id"]].rpartition("/")[2] == name else name for r, _, name in plan.moves]
    return {
        "copies": {**part(plan.copies), "entries": [
            {**e, "kept": "/".join(p.name for p in store.path(drive, plan.kept[e["id"]]))} for e in entries(plan.copies)]},
        "moves": {**part(moved), "renamed": sum(n is not None for n in new_names),
                  "entries": [{**e, "new_name": new} for e, new in zip(entries(moved), new_names)]},
        "rest": {**part(plan.rest), "entries": entries(plan.rest)},
        "unhashed": sum(r["content_hash"] is None and r["size"] > 0 for r in moved + plan.rest),
        "empties": body.source is not None and body.source in plan.trash,
    }


@router.post("/drives/{name}/duplicates/folders/merge")
async def merge_folders(body: FoldersMerge, request: Request, drive: Drive = Depends(unlocked_drive),
                        store: Storage = Depends(get_store)):
    """Merges `source` into `target`, all or nothing: files `target` has too
    go to the trash, the others move there. Answers with what /undo takes."""
    done = store.merge(drive, body.source, body.target, body.move)
    _changed(request)
    return done


@router.post("/drives/{name}/duplicates/folders/undo", status_code=204)
async def undo_merge(body: MergeUndo, request: Request, drive: Drive = Depends(unlocked_drive),
                     store: Storage = Depends(get_store)):
    """Puts everything a merge moved back where it was."""
    store.undo_merge(drive, body.trashed, [(m.id, m.parent_id, m.name) for m in body.moved], body.made)
    _changed(request)
    return Response(status_code=204)


def _unique(name: str, taken: set[str]) -> str:
    """`name`, or "name (2).ext" and so on if the zip already has it."""
    stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
    n, out = 2, name
    while out in taken:
        out, n = f"{stem} ({n}){dot}{ext}", n + 1
    taken.add(out)
    return out


@router.post("/drives/{name}/zips", status_code=201)
async def create_zip(body: ZipCreate, session: Session = Depends(unlocked_vault),
                     drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """Step one of downloading several items, or a folder, as one zip: send
    the selection, then fetch `url` with a plain link so the browser
    downloads it. A single folder is named after itself, anything else
    after `name` (or the drive)."""
    first = store.stat(drive, body.ids[0])
    for node_id in body.ids[1:]:
        store.stat(drive, node_id)
    base = first.name if len(body.ids) == 1 else (body.name or drive.name)
    base = base.replace("/", "_").removesuffix(".zip") or "download"
    zip_id = session.add_zip(drive.name, body.ids, base + ".zip")
    return {"id": zip_id, "url": f"/api/drives/{quote(drive.name)}/zips/{zip_id}"}


@router.get("/drives/{name}/zips/{zip_id}")
async def download_zip(zip_id: str, session: Session = Depends(unlocked_vault),
                       drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """Files are stored uncompressed, so the length is known up front; the
    download can't be resumed partway, but asking again starts it over."""
    pending = session.zips.get(zip_id)
    if pending is None or pending[0] != drive.name:
        raise HTTPException(404, "this download has expired; start it again")
    _, ids, filename = pending
    members, taken = [], set()
    for node_id in ids:
        items = store.walk(drive, node_id)
        top = _unique(items[0][0].rstrip("/"), taken)
        for path, entry in items:
            path = top + path[len(items[0][0].rstrip("/")):]
            if entry.kind == "dir":
                members.append(Member(path, mtime=entry.created_at))
                continue
            try:
                mtime = int(store.info(drive, entry.id).get("modified") or entry.created_at)
            except (crypto.BadKey, ValueError, TypeError):
                mtime = entry.created_at
            members.append(Member(path, entry.size, mtime,
                                  lambda node=entry.id: store.download(drive, node)))
    archive = ZipStream(members)
    return StreamingResponse(aiter(archive), media_type="application/zip", headers={
        "Content-Length": str(archive.size),
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })


# Decoding a large photo takes a lot of memory; two at a time is plenty.
_converting = asyncio.Semaphore(2)


@router.get("/drives/{name}/files/{node_id}/preview")
async def preview_image(node_id: str, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """An image browsers can't show (HEIC), converted to JPEG for viewing.
    Nothing is kept: each request converts it again."""
    entry = store.stat(drive, node_id)
    if entry.kind != "file" or not thumbs.needs_conversion(entry.name):
        raise HTTPException(400, "this file is shown as it is")
    if entry.size > thumbs.SOURCE_MAX:
        raise HTTPException(413, "image is too large to convert")
    async with _converting:
        data = b"".join([c async for c in store.download(drive, node_id)])
        jpeg = await asyncio.to_thread(thumbs.to_jpeg, data)
        # The whole image is here anyway, so its details cost nothing extra.
        details = await asyncio.to_thread(thumbs.describe, data)
    if details:
        store.set_info(drive, node_id, details)
    return Response(jpeg, media_type="image/jpeg", headers={
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(os.path.splitext(entry.name)[0] + '.jpg')}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })


@router.get("/drives/{name}/files/{node_id}/thumbnail")
async def get_thumbnail(node_id: str, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """A 320px WebP. Small images get one made on first request; anything
    else has one only if a browser sent it. 404 means show an icon; 503
    means it is only in Telegram and Telegram failed, so try again later."""
    data = await store.thumbnail(drive, node_id)
    if data is None:
        raise HTTPException(404, "no thumbnail")
    return Response(data, media_type="image/webp", headers={
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })


@router.post("/drives/{name}/files/info")
async def get_files_info(body: NodeList, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """The details of many files at once, by id; folders and ids not found are
    left out. Never fetches the files themselves."""
    return store.infos(drive, body.ids)


@router.get("/drives/{name}/files/{node_id}/info")
async def get_file_info(node_id: str, drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """Details known about the file; any field may be missing. Never fetches
    the file itself."""
    return store.info(drive, node_id)


@router.put("/drives/{name}/files/{node_id}/info")
async def put_file_info(node_id: str, body: FileInfo, request: Request, drive: Drive = Depends(unlocked_drive),
                        store: Storage = Depends(get_store)):
    """Merges the fields sent into the file's details and returns them all."""
    info = store.set_info(drive, node_id, body.model_dump(exclude_none=True))
    if body.sheets is not None:
        if request.app.state.server_sheets is not None and body.sheets.levels > 0:
            request.app.state.server_sheets.made(drive, node_id)
        _look_at_new(request.app, drive)
    return info


@router.put("/drives/{name}/files/{node_id}/thumbnail", status_code=204)
async def put_thumbnail(node_id: str, request: Request, drive: Drive = Depends(unlocked_drive),
                        store: Storage = Depends(get_store)):
    """The body is any image (browsers send a frame or a scaled copy). It is
    decoded and re-encoded before it is stored."""
    data = bytearray()
    async for piece in request.stream():
        data += piece
        if len(data) > thumbs.UPLOAD_MAX:
            raise HTTPException(413, "thumbnail is too large")
    await store.set_thumbnail(drive, node_id, bytes(data))
    request.app.state.vision.new_picture(drive, node_id)
    request.app.state.faces.new_picture(drive, node_id)
    return Response(status_code=204)


@router.delete("/drives/{name}/files/{node_id}/thumbnail", status_code=204)
async def delete_thumbnail(node_id: str, drive: Drive = Depends(unlocked_drive),
                           store: Storage = Depends(get_store)):
    """Forgets the thumbnail, to make a new one: the browser sends it, or for
    an image the next GET makes it."""
    await store.remove_thumbnail(drive, node_id)
    return Response(status_code=204)


@router.post("/drives/{name}/files/{node_id}/thumbnail/failed", status_code=204)
async def thumbnail_failed(node_id: str, drive: Drive = Depends(unlocked_drive),
                           store: Storage = Depends(get_store)):
    """A browser could read the file but not make a thumbnail of it: runs over
    many files leave it out from now on. Nothing, if it has one."""
    if store.stat(drive, node_id).kind != "file":
        raise HTTPException(400, "not a file")
    if not store.has_thumbnail(node_id):
        store.mark_unmakeable(node_id, "thumb")
    return Response(status_code=204)


SheetLevel = Annotated[int, Path(ge=0, lt=thumbs.SHEET_LEVELS)]
SheetPart = Annotated[int, Path(ge=0, lt=thumbs.SHEET_PARTS)]


@router.get("/drives/{name}/files/{node_id}/sheets/{level}/{part}")
async def get_sheet(node_id: str, level: SheetLevel, part: SheetPart, drive: Drive = Depends(unlocked_drive),
                    store: Storage = Depends(get_store)):
    """One part of a video's preview sheet, a WebP (see SheetsInfo). 404
    when it has none; 503 when it is only in Telegram and Telegram failed."""
    data = await store.sheet(drive, node_id, level, part)
    if data is None:
        raise HTTPException(404, "no preview sheet")
    return Response(data, media_type="image/webp", headers={
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    })


@router.put("/drives/{name}/files/{node_id}/sheets/{level}/{part}", status_code=204)
async def put_sheet(node_id: str, level: SheetLevel, part: SheetPart, request: Request,
                    drive: Drive = Depends(unlocked_drive), store: Storage = Depends(get_store)):
    """The body is the grid of frames the browser drew, as any image. It is
    decoded and re-encoded before it is stored."""
    data = bytearray()
    async for piece in request.stream():
        data += piece
        if len(data) > thumbs.UPLOAD_MAX:
            raise HTTPException(413, "preview sheet is too large")
    await store.set_sheet(drive, node_id, level, part, bytes(data))
    return Response(status_code=204)


async def get_sharp(request: Request) -> SharpFrames:
    return request.app.state.sharp


@router.post("/drives/{name}/files/{node_id}/frames")
async def begin_frames(node_id: str, drive: Drive = Depends(unlocked_drive), sharp: SharpFrames = Depends(get_sharp)):
    """For a browser about to make a video's preview: which of its frames to
    send larger too, to find faces and search by content with. Those of the
    first `levels` levels (0: none), at most `side` pixels on their longest side, never enlarged;
    with `thumbnail`, also the one the video's thumbnail is of."""
    return sharp.begin(drive, node_id)


@router.put("/drives/{name}/files/{node_id}/frames/thumbnail", status_code=204)
async def put_thumbnail_frame(node_id: str, request: Request, at: float = Query(ge=0, allow_inf_nan=False),
                              drive: Drive = Depends(unlocked_drive), sharp: SharpFrames = Depends(get_sharp)):
    """The frame the video's thumbnail is of, `at` seconds into it, as put_frame has the others."""
    return await put_frame(node_id, THUMBNAIL, 0, request, at, drive, sharp)


@router.put("/drives/{name}/files/{node_id}/frames/{level}/{m}", status_code=204)
async def put_frame(node_id: str, level: SheetLevel, m: Annotated[int, Path(ge=0)], request: Request,
                    at: float = Query(ge=0, allow_inf_nan=False), drive: Drive = Depends(unlocked_drive),
                    sharp: SharpFrames = Depends(get_sharp)):
    """The body is frame `m` of a level, as any image; `at` is its place in the
    video by the preview's plan, in seconds. It is looked at and never
    stored. 503: there is no room, and 409: none are expected (any more). Send no more of this video after either."""
    data = bytearray()
    async for piece in request.stream():
        data += piece
        if len(data) > thumbs.UPLOAD_MAX:
            raise HTTPException(413, "frame is too large")
    if not sharp.add(drive, node_id, level, m, at, bytes(data)):
        raise HTTPException(503, "too many frames are waiting")
    return Response(status_code=204)


@router.post("/drives/{name}/files/{node_id}/frames/done", status_code=202)
async def end_frames(node_id: str, drive: Drive = Depends(unlocked_drive), sharp: SharpFrames = Depends(get_sharp)):
    """All the frames were sent. Without this they count for nothing, and the preview is looked at."""
    sharp.done(drive, node_id)
    return Response(status_code=202)


@router.delete("/drives/{name}/files/{node_id}/sheets", status_code=204)
async def delete_sheets(node_id: str, request: Request, drive: Drive = Depends(unlocked_drive),
                        store: Storage = Depends(get_store)):
    """Forgets the video's preview sheets, and what the details say of them, to make them afresh."""
    sheets: ServerSheets | None = request.app.state.server_sheets
    if sheets is not None:
        sheets.cancel(drive, node_id)   # it would carry on with the old plan
    await store.remove_sheets(drive, node_id)
    info = store.stored_info(drive, node_id)
    if "sheets" in info:
        del info["sheets"]
        store.replace_info(drive, node_id, info)
    return Response(status_code=204)


def _server_sheets(request: Request) -> ServerSheets:
    sheets: ServerSheets | None = request.app.state.server_sheets
    if sheets is None:
        raise HTTPException(409, "video previews aren't made on the server: TGDRIVE_FFMPEG is off or ffmpeg isn't installed")
    return sheets


@router.post("/drives/{name}/files/{node_id}/sheets/make", status_code=202)
async def make_sheets(node_id: str, body: SheetsMake, request: Request, drive: Drive = Depends(unlocked_drive),
                      store: Storage = Depends(get_store)):
    """Has the server make the video's preview sheets with ffmpeg, up to
    `levels` (all it gets when left out), going on from any it has. Answers
    as GET does; ask that until the state is done, failed or cancelled."""
    sheets = _server_sheets(request)
    if store.stat(drive, node_id).kind != "file":
        raise HTTPException(400, "not a file")
    return sheets.ask(drive, node_id, body.levels, body.exact)


@router.post("/drives/{name}/sheets/make", status_code=202)
async def make_many_sheets(body: SheetsMakeMany, request: Request, drive: Drive = Depends(unlocked_drive),
                           store: Storage = Depends(get_store)):
    """The same for many videos, listed in /tasks as one group (`group`: its
    id there). Leaves out ids not found, those stored in the old format
    (`legacy`), of which each frame would cost a whole piece from Telegram,
    and, unless asked for `again`, those ffmpeg could make none of before (`failed`)."""
    sheets = _server_sheets(request)
    ids, legacy, failed = [], [], []
    hopeless = set() if body.again else store.without_sheet_for_good(drive)
    for node_id in dict.fromkeys(body.ids):
        try:
            formats = store.chunk_formats(drive, node_id)
        except (NotFound, StorageError):
            continue
        (failed if node_id in hopeless else legacy if formats["legacy"] else ids).append(node_id)
    batch = sheets.ask_many(drive, ids, body.levels, body.exact)
    return {"group": f"group:preview:{batch}", "queued": len(ids), "legacy": legacy, "failed": failed}


@router.post("/drives/{name}/sheets/claim", status_code=204)
async def claim_sheets(body: SheetsClaim, request: Request, drive: Drive = Depends(unlocked_drive)):
    """A browser is still to make these newly uploaded videos' sheets from
    its own copies: the server leaves them to it for three more minutes."""
    sheets: ServerSheets | None = request.app.state.server_sheets
    if sheets is not None:
        sheets.claim(drive, body.ids)
    return Response(status_code=204)


@router.get("/drives/{name}/files/{node_id}/sheets/make")
async def sheets_job(node_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    """The server's work on the video's sheets: `state` is queued, working,
    done, failed, cancelled, or none (nothing lately); `progress` is 0 to 1,
    and `info` the file's details as they now are."""
    return _server_sheets(request).status(drive, node_id)


@router.delete("/drives/{name}/files/{node_id}/sheets/make", status_code=204)
async def cancel_sheets_job(node_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Stops the server's work on the video's sheets; levels already made stay."""
    _server_sheets(request).cancel(drive, node_id)
    return Response(status_code=204)


# --- music ---------------------------------------------------------------------

def _library(request: Request, drive: Drive) -> music.Index:
    index = request.app.state.library.index(drive)
    if index is None:
        raise HTTPException(404, "this drive has no music library")
    return index


def _music_overview(request: Request, drive: Drive) -> dict:
    lib: Library = request.app.state.library
    settings = lib.settings(drive)
    index = lib.index(drive) if settings else None
    return {
        "settings": settings,
        "counts": index and {
            "songs": len(index.songs), "albums": len(index.albums), "artists": len(index.artists),
            "genres": len(index.genres), "untagged": len(index.untagged),
            "duration": round(sum(s.duration or 0 for s in index.songs.values())),
        },
        "scan": request.app.state.scanner.status(drive),
    }


def _song_extras(song_id: str, stats: dict, marks: playlists.Marks) -> dict:
    """How often a song has been listened to (`plays`), when first and last
    (`first_played`, `last_played`), when it was starred and its rating."""
    played = stats.get(song_id)
    return {"plays": played.plays if played else 0,
            "first_played": played and played.first, "last_played": played and played.last,
            "starred": marks.starred("song", song_id), "rating": marks.ratings.get(song_id)}


def _songs_json(request: Request, drive: Drive, index: music.Index, songs) -> list[dict]:
    """Songs as JSON, each with its plays, star and rating (_song_extras)."""
    stats = request.app.state.history.song_stats(drive.id)
    marks = request.app.state.favourites.marks(drive.id)
    return [{**music.song_json(index, s), **_song_extras(s.id, stats, marks)} for s in songs]


def _marked(request: Request, drive: Drive, kind: str, item: dict) -> dict:
    """An album or artist as JSON, with when it was starred and its rating."""
    marks = request.app.state.favourites.marks(drive.id)
    return {**item, "starred": marks.starred(kind, item["id"]), "rating": marks.ratings.get(item["id"])}


PLAY_SORTS = {
    "plays": lambda p: (p.plays, p.last) if p else (0, 0),
    "last_played": lambda p: p.last if p else 0,
    "first_played": lambda p: p.first if p else 0,
}
SongSort = Literal[tuple(music.SONG_SORTS) + tuple(PLAY_SORTS)]


def _page(items: list, offset: int, limit: int) -> tuple[int, list]:
    return len(items), items[offset:offset + limit]


Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=2000)]
Text = Annotated[str | None, Query(max_length=200)]


@router.get("/drives/{name}/music")
async def music_overview(request: Request, drive: Drive = Depends(unlocked_drive)):
    """The library's settings (null when the drive has none), how many songs,
    albums, artists and genres it has, how many songs still have no tags
    (`untagged`), and the tag reading in progress, or the last one."""
    return _music_overview(request, drive)


@router.put("/drives/{name}/music")
async def save_music_settings(body: MusicSettings, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Creates the library, or replaces its settings."""
    request.app.state.library.save(drive, body.model_dump())
    _changed(request)
    return _music_overview(request, drive)


@router.delete("/drives/{name}/music", status_code=204)
async def remove_music_library(request: Request, drive: Drive = Depends(unlocked_drive)):
    """Turns the library off. The songs themselves stay where they are."""
    request.app.state.scanner.cancel(drive)
    request.app.state.library.remove(drive)
    _changed(request)
    return Response(status_code=204)


@router.get("/drives/{name}/music/songs")
async def music_songs(request: Request, q: Text = None, artist: str | None = None, album: str | None = None,
                      genre: Text = None, fuzzy: bool = False, sort: SongSort = "album", desc: bool = False,
                      offset: Offset = 0, limit: Limit = 500, drive: Drive = Depends(unlocked_drive)):
    """Songs, filtered by words in their tags (`q`, loosely with `fuzzy`), by `artist` or `album`
    id, or by `genre` name, and sorted: by their tags, or by how often or
    how lately they were listened to. `total` counts them all."""
    index = _library(request, drive)
    found = music.find_songs(index, q, artist, album, genre, fuzzy)
    if sort in PLAY_SORTS:
        stats, by = request.app.state.history.song_stats(drive.id), PLAY_SORTS[sort]
        title = music.SONG_SORTS["title"]
        # Ties (never played, most often) in title order, whichever way the sort goes.
        found = sorted(found, key=title)
        songs = sorted(found, key=lambda s: by(stats.get(s.id)), reverse=desc)
    else:
        songs = sorted(found, key=music.song_order(index, sort), reverse=desc)
    total, page = _page(songs, offset, limit)
    return {"total": total, "songs": _songs_json(request, drive, index, page)}


@router.post("/drives/{name}/music/songs/among")
async def songs_among(body: SongsAmong, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Which of these files are songs in the library, in the order asked for;
    none when the drive has no library."""
    index = request.app.state.library.index(drive)
    found = [] if index is None else [index.songs[i] for i in dict.fromkeys(body.ids) if i in index.songs]
    return {"songs": _songs_json(request, drive, index, found)}


@router.get("/drives/{name}/music/albums")
async def music_albums(request: Request, q: Text = None, artist: str | None = None, genre: Text = None,
                       sort: Literal[tuple(music.ALBUM_SORTS)] = "name", desc: bool = False,
                       offset: Offset = 0, limit: Limit = 500, drive: Drive = Depends(unlocked_drive)):
    index = _library(request, drive)
    albums = sorted(music.find_albums(index, q, artist, genre), key=music.ALBUM_SORTS[sort], reverse=desc)
    total, page = _page(albums, offset, limit)
    return {"total": total, "albums": [music.album_json(a) for a in page]}


@router.get("/drives/{name}/music/albums/{album_id}")
async def music_album(album_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    """The album and its songs, in track order."""
    index = _library(request, drive)
    album = index.albums.get(album_id)
    if album is None:
        raise HTTPException(404, "no such album")
    return {**_marked(request, drive, "album", music.album_json(album)),
            "tracks": _songs_json(request, drive, index, (index.songs[s] for s in album.songs))}


@router.get("/drives/{name}/music/artists")
async def music_artists(request: Request, q: Text = None, sort: Literal[tuple(music.ARTIST_SORTS)] = "name",
                        desc: bool = False, offset: Offset = 0, limit: Limit = 500,
                        drive: Drive = Depends(unlocked_drive)):
    index = _library(request, drive)
    artists = sorted(music.find_artists(index, q), key=music.ARTIST_SORTS[sort], reverse=desc)
    total, page = _page(artists, offset, limit)
    return {"total": total, "artists": [music.artist_json(index, a) for a in page]}


@router.get("/drives/{name}/music/artists/{artist_id}")
async def music_artist(artist_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    """The artist, their albums (as album artist), the albums of others they
    appear on, and all their songs."""
    index = _library(request, drive)
    artist = index.artists.get(artist_id)
    if artist is None:
        raise HTTPException(404, "no such artist")
    by_year = lambda ids: sorted((index.albums[a] for a in ids), key=lambda a: (a.year or 0, music._norm(a.name)))
    return {
        **_marked(request, drive, "artist", music.artist_json(index, artist)),
        "album_list": [music.album_json(a) for a in by_year(artist.albums)],
        "appears_on_list": [music.album_json(a) for a in by_year(artist.appears_on)],
        "tracks": _songs_json(request, drive, index, sorted(
            (index.songs[s] for s in artist.songs), key=music.song_order(index, "album"))),
    }


@router.get("/drives/{name}/music/genres")
async def music_genres(request: Request, drive: Drive = Depends(unlocked_drive)):
    """Every genre, most songs first."""
    index = _library(request, drive)
    genres = sorted(index.genres.values(), key=lambda g: (-len(g.songs), music._norm(g.name)))
    return {"genres": [music.genre_json(index, g) for g in genres]}


@router.get("/drives/{name}/music/search")
async def music_search(request: Request, q: Annotated[str, Query(max_length=200)], fuzzy: bool = False,
                       limit: Annotated[int, Query(ge=1, le=200)] = 20, drive: Drive = Depends(unlocked_drive)):
    """Songs, albums and artists whose tags hold every word of `q`, up to
    `limit` of each; `totals` counts all the matches. With `fuzzy`, something
    close to a word will do, and the closest come first."""
    index = _library(request, drive)
    songs = music.find_songs(index, q, fuzzy=fuzzy, order=music.SONG_SORTS["title"])
    albums = music.find_albums(index, q, fuzzy=fuzzy, order=music.ALBUM_SORTS["name"])
    artists = music.find_artists(index, q, fuzzy=fuzzy, order=music.ARTIST_SORTS["name"])
    return {
        "totals": {"songs": len(songs), "albums": len(albums), "artists": len(artists)},
        "songs": _songs_json(request, drive, index, songs[:limit]),
        "albums": [music.album_json(a) for a in albums[:limit]],
        "artists": [music.artist_json(index, a) for a in artists[:limit]],
    }


# --- listening history --------------------------------------------------------------

Tz = Annotated[int, Query(ge=-16 * 60, le=16 * 60)]
Since = Annotated[int | None, Query(ge=0)]


def _music_settings(request: Request, drive: Drive) -> dict:
    settings = request.app.state.library.settings(drive)
    if settings is None:
        raise HTTPException(404, "this drive has no music library")
    return settings


def _played_song(request: Request, drive: Drive, index: music.Index, node_id: str | None,
                 stats: dict, names: dict) -> dict | None:
    """The song a play was of: from the library, or, for a file no longer in
    it, just its id and name. None once the file is deleted."""
    if node_id is None:
        return None
    song = index.songs.get(node_id)
    if song is not None:
        marks = request.app.state.favourites.marks(drive.id)
        return {**music.song_json(index, song), **_song_extras(node_id, stats, marks)}
    if node_id not in names:
        try:
            names[node_id] = request.app.state.store.stat(drive, node_id).name
        except NotFound:
            names[node_id] = None
    name = names[node_id]
    return name and {"id": node_id, "name": name, "title": os.path.splitext(name)[0], "missing": True}


def _orphan_song(drive: Drive, row) -> dict:
    """A play imported from Namida that matched no song: what Namida knew of it."""
    o = namida.open_orphan(drive, row["id"], row["orphan_enc"])
    name = os.path.basename(o.get("path") or "") or "?"
    return {"id": None, "name": name, "title": o.get("title") or os.path.splitext(name)[0],
            "artist": o.get("artist"), "missing": True, "path": o.get("path")}


@router.post("/drives/{name}/music/plays")
async def report_play(body: PlayReport, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Records a play, or updates it with a later report: the player sends
    one every 30 s, and when the song is skipped or ends or the page closes.
    `counted` says whether it is a listen yet. Saved to the channel within
    the music snapshot delay rather than the usual one."""
    settings = _music_settings(request, drive)
    to_ms = lambda seconds: None if seconds is None else int(seconds * 1000)
    duration = body.duration
    if not duration:   # the player may not know it yet; the library may
        song = request.app.state.library.index(drive).songs.get(body.song)
        duration = song and song.duration
    result = request.app.state.history.record(
        drive.id, body.id, body.song, body.started_at, to_ms(body.listened), to_ms(duration),
        body.source, "web", body.tz, settings)
    request.app.state.now_playing.set(drive.id, "tgdrive", body.song, duration)
    request.app.state.backup.mark_dirty(request.app.state.cfg.music_backup_debounce)
    return result


@router.delete("/drives/{name}/music/plays/{play_id}", status_code=204)
async def remove_play(play_id: str, request: Request, tz: Tz = 0, drive: Drive = Depends(unlocked_drive)):
    """Takes a play out of the history."""
    request.app.state.history.remove(drive.id, play_id, tz)
    request.app.state.backup.mark_dirty(request.app.state.cfg.music_backup_debounce)
    return Response(status_code=204)


@router.get("/drives/{name}/music/history")
async def music_history(request: Request, since: Since = None, until: Since = None,
                        after: Annotated[str | None, Query(max_length=100)] = None,
                        order: Literal["newest", "oldest"] = "newest", every: bool = False,
                        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
                        drive: Drive = Depends(unlocked_drive)):
    """Listens, newest first (or oldest), from `since` up to `until` (unix
    seconds). With `every`, plays too short to count as well. A page ends
    with `next`, to pass as `after` for the one after it. `song` is null for
    a file since deleted, and has `missing` for one no longer in the library."""
    index = _library(request, drive)
    cursor = None
    if after:
        at, _, play_id = after.partition(":")
        if not at.isdigit() or not play_id:
            raise HTTPException(400, "bad cursor")
        cursor = (int(at), play_id)
    history: History = request.app.state.history
    rows = history.plays(drive.id, since=since, until=until, after=cursor, oldest_first=order == "oldest",
                         every=every, limit=limit)
    stats, names = history.song_stats(drive.id), {}
    plays = [{
        "id": r["id"], "started_at": r["started_at"], "listened": r["listened_ms"] and r["listened_ms"] / 1000,
        "duration": r["duration_ms"] and r["duration_ms"] / 1000, "counted": bool(r["counted"]),
        "source": r["source"], "client": r["client"],
        "song": (_orphan_song(drive, r) if r["node_id"] is None and r["orphan_enc"]
                 else _played_song(request, drive, index, r["node_id"], stats, names)),
    } for r in rows]
    last = rows[-1] if len(rows) == limit else None
    return {"plays": plays, "next": last and f"{last['started_at']}:{last['id']}"}


@router.get("/drives/{name}/music/days")
async def music_days(request: Request, since: Since = None, until: Since = None, tz: Tz = 0,
                     drive: Drive = Depends(unlocked_drive)):
    """Listens and seconds heard per day (the listener's days, `tz` minutes
    east of UTC), oldest first, leaving out days with none."""
    _music_settings(request, drive)
    return {"days": request.app.state.history.days(drive.id, tz, since, until)}


@router.get("/drives/{name}/music/stats")
async def music_stats(request: Request, since: Since = None, until: Since = None, tz: Tz = 0,
                      limit: Annotated[int, Query(ge=1, le=500)] = 50, drive: Drive = Depends(unlocked_drive)):
    """The songs, albums, artists and genres listened to most from `since`
    up to `until` (all time when left out), up to `limit` of each, with the
    listens and seconds heard per day. An album or genre's listens are its
    songs'; a song by two artists counts for both."""
    index = _library(request, drive)
    history: History = request.app.state.history
    totals = history.totals(drive.id, since, until)
    days = history.days(drive.id, tz, since, until)
    songs, albums, artists, genres = [], {}, {}, {}

    def add(table: dict, key, plays: int, ms: int):
        n, t = table.get(key, (0, 0))
        table[key] = (n + plays, t + ms)

    for node_id, (plays, ms) in totals.items():
        song = index.songs.get(node_id) if node_id else None
        if song is None:
            continue
        songs.append((song, plays, ms))
        add(albums, song.album_id, plays, ms)
        for name in song.artists:
            artist_id = index.artist_ids.get(music._norm(name))
            if artist_id:
                add(artists, artist_id, plays, ms)
        for g in song.genres:
            add(genres, g, plays, ms)

    def top(table: dict) -> list:
        return sorted(table.items(), key=lambda kv: (-kv[1][0], -kv[1][1]))[:limit]

    songs.sort(key=lambda x: (-x[1], -x[2], music._norm(x[0].title)))
    song_list = _songs_json(request, drive, index, [s for s, _, _ in songs[:limit]])
    return {
        "plays": sum(n for n, _ in totals.values()),
        "seconds": sum(d["seconds"] for d in days),
        "songs": [{"song": j, "plays": n, "seconds": round(ms / 1000)}
                  for j, (_, n, ms) in zip(song_list, songs)],
        "albums": [{"album": music.album_json(index.albums[a]), "plays": n, "seconds": round(ms / 1000)}
                   for a, (n, ms) in top(albums)],
        "artists": [{"artist": music.artist_json(index, index.artists[a]), "plays": n, "seconds": round(ms / 1000)}
                    for a, (n, ms) in top(artists)],
        "genres": [{"genre": music.genre_json(index, index.genres[g]), "plays": n, "seconds": round(ms / 1000)}
                   for g, (n, ms) in top(genres)],
        "days": days,
    }


# --- favourites, ratings, playlists, queues ------------------------------------------

def _music_saved(request: Request) -> None:
    """A music write: saved to the channel within the music snapshot delay."""
    request.app.state.backup.mark_dirty(request.app.state.cfg.music_backup_debounce)


def _check_songs(index: music.Index, ids: list[str]) -> list[str]:
    missing = [i for i in ids if i not in index.songs]
    if missing:
        raise HTTPException(400, f"not a song in the library: {missing[0]}")
    return ids


def _covers(index: music.Index, song_ids, count: int = 4) -> list[str]:
    """Up to `count` covers of the songs' albums, in the order they come."""
    out: list[str] = []
    for song_id in song_ids:
        cover = index.albums[index.songs[song_id].album_id].cover
        if cover and cover not in out:
            out.append(cover)
            if len(out) == count:
                break
    return out


@router.get("/drives/{name}/music/starred")
async def music_starred(request: Request, drive: Drive = Depends(unlocked_drive)):
    """Starred songs, albums and artists in the library, the newest star first."""
    index = _library(request, drive)
    stars = request.app.state.favourites.marks(drive.id).stars
    newest = lambda kind, pool: sorted((i for i in stars[kind] if i in pool), key=lambda i: -stars[kind][i])
    return {
        "songs": _songs_json(request, drive, index, (index.songs[i] for i in newest("song", index.songs))),
        "albums": [_marked(request, drive, "album", music.album_json(index.albums[i]))
                   for i in newest("album", index.albums)],
        "artists": [_marked(request, drive, "artist", music.artist_json(index, index.artists[i]))
                    for i in newest("artist", index.artists)],
    }


@router.post("/drives/{name}/music/star", status_code=204)
async def star_music(body: Stars, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Stars songs, albums and artists of the library. Those already starred keep their time."""
    index = _library(request, drive)
    favourites: Favourites = request.app.state.favourites
    for kind, ids, pool in (("song", body.songs, index.songs), ("album", body.albums, index.albums),
                            ("artist", body.artists, index.artists)):
        unknown = [i for i in ids if i not in pool]
        if unknown:
            raise HTTPException(404, f"no such {kind}: {unknown[0]}")
    for kind, ids in (("song", body.songs), ("album", body.albums), ("artist", body.artists)):
        if ids:
            favourites.star(drive.id, kind, ids)
    _music_saved(request)
    return Response(status_code=204)


@router.post("/drives/{name}/music/unstar", status_code=204)
async def unstar_music(body: Stars, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Takes the stars away; ids not starred are fine."""
    _music_settings(request, drive)
    favourites: Favourites = request.app.state.favourites
    for kind, ids in (("song", body.songs), ("album", body.albums), ("artist", body.artists)):
        if ids:
            favourites.unstar(drive.id, kind, ids)
    _music_saved(request)
    return Response(status_code=204)


@router.put("/drives/{name}/music/ratings/{target_id}", status_code=204)
async def rate_music(target_id: str, body: Rating, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Rates a song, album or artist 1 to 5, or takes its rating away (0)."""
    index = _library(request, drive)
    if body.rating and target_id not in index.songs and target_id not in index.albums \
            and target_id not in index.artists:
        raise HTTPException(404, "no such song, album or artist")
    request.app.state.favourites.rate(drive.id, target_id, body.rating)
    _music_saved(request)
    return Response(status_code=204)


def _facts(request: Request, drive: Drive, index: music.Index) -> mixes.Facts:
    """What mixes and smart playlists are made from, once per request."""
    f = getattr(request.state, "music_facts", None)
    if f is None:
        f = request.state.music_facts = _mix_facts(request, drive, index, 0)
    return f


def _smart_songs(request: Request, drive: Drive, index: music.Index, p: playlists.Playlist) -> list[str]:
    state = request.app.state
    songs, _ = state.smart.songs(p.id, p.rules, _facts(request, drive, index),
                                 (index.built_at, state.history.version, state.favourites.version))
    return songs


def _playlist_json(request: Request, drive: Drive, index: music.Index, p: playlists.Playlist,
                   tracks: bool = False) -> dict:
    """A playlist; `songs` counts the songs in it that are in the library now,
    `missing` the ones that aren't. With `tracks`, the songs, each with when
    it was added (`added_at`). A smart playlist's songs are the ones its
    `rules` pick now (and `added_at` is null)."""
    if p.smart:
        here = [(s, None) for s in _smart_songs(request, drive, index, p)]
    else:
        here = [(s, at) for s, at in p.items if s in index.songs]
    out = {
        "id": p.id, "name": p.name, "comment": p.comment, "kind": p.kind, "rules": p.rules,
        "created_at": p.created_at, "updated_at": p.updated_at,
        "songs": len(here), "missing": len(p.items) - len(here),
        "duration": round(sum(index.songs[s].duration or 0 for s, _ in here)),
        "covers": _covers(index, (s for s, _ in here)),
    }
    if tracks:
        songs = _songs_json(request, drive, index, (index.songs[s] for s, _ in here))
        out["tracks"] = [{**j, "added_at": at} for j, (_, at) in zip(songs, here)]
    return out


@router.get("/drives/{name}/music/playlists")
async def music_playlists(request: Request, drive: Drive = Depends(unlocked_drive)):
    """Every playlist, the one changed last first."""
    index = _library(request, drive)
    return {"playlists": [_playlist_json(request, drive, index, p) for p in request.app.state.playlists.all(drive)]}


@router.post("/drives/{name}/music/playlists", status_code=201)
async def create_playlist(body: PlaylistCreate, request: Request, drive: Drive = Depends(unlocked_drive)):
    index = _library(request, drive)
    p = request.app.state.playlists.create(drive, body.name, body.comment, _check_songs(index, body.songs),
                                           rules=body.rules and body.rules.plain())
    _music_saved(request)
    return _playlist_json(request, drive, index, p, tracks=True)


@router.post("/drives/{name}/music/playlists/preview")
async def preview_smart_playlist(body: SmartRules, request: Request, drive: Drive = Depends(unlocked_drive)):
    """The songs these rules would pick, for a smart playlist being made:
    how many, and the first 100."""
    index = _library(request, drive)
    found = smart.evaluate(smart.check(body.plain()), _facts(request, drive, index), seed="preview")
    return {"songs": len(found), "duration": round(sum(index.songs[s].duration or 0 for s in found)),
            "covers": _covers(index, found),
            "tracks": _songs_json(request, drive, index, (index.songs[s] for s in found[:100]))}


@router.get("/drives/{name}/music/playlists/{playlist_id}")
async def music_playlist(playlist_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    """The playlist and its songs, in order."""
    index = _library(request, drive)
    return _playlist_json(request, drive, index, request.app.state.playlists.get(drive, playlist_id), tracks=True)


@router.patch("/drives/{name}/music/playlists/{playlist_id}")
async def edit_playlist(playlist_id: str, body: PlaylistEdit, request: Request,
                        drive: Drive = Depends(unlocked_drive)):
    """Renames it, changes its comment, or a smart playlist's rules."""
    index = _library(request, drive)
    p = request.app.state.playlists.update(drive, playlist_id, name=body.name, comment=body.comment,
                                           clear_comment="comment" in body.model_fields_set and not body.comment,
                                           rules=body.rules and body.rules.plain())
    _music_saved(request)
    return _playlist_json(request, drive, index, p, tracks=True)


@router.put("/drives/{name}/music/playlists/{playlist_id}/songs")
async def set_playlist_songs(playlist_id: str, body: PlaylistSongs, request: Request,
                             drive: Drive = Depends(unlocked_drive)):
    """Replaces its songs with these, in this order: to move songs or take
    them out. Songs in it that aren't in the library now (and so weren't
    listed) stay, where they were."""
    index = _library(request, drive)
    store: Playlists = request.app.state.playlists
    songs = list(_check_songs(index, body.songs))
    for at, (node_id, _) in enumerate(store.get(drive, playlist_id).items):
        if node_id not in index.songs:
            songs.insert(min(at, len(songs)), node_id)
    p = store.set_songs(drive, playlist_id, songs)
    _music_saved(request)
    return _playlist_json(request, drive, index, p, tracks=True)


@router.post("/drives/{name}/music/playlists/{playlist_id}/songs")
async def add_to_playlist(playlist_id: str, body: PlaylistAdd, request: Request,
                          drive: Drive = Depends(unlocked_drive)):
    """Adds songs, at `position` or at the end."""
    index = _library(request, drive)
    p = request.app.state.playlists.add(drive, playlist_id, _check_songs(index, body.songs), body.position)
    _music_saved(request)
    return _playlist_json(request, drive, index, p)


@router.delete("/drives/{name}/music/playlists/{playlist_id}", status_code=204)
async def delete_playlist(playlist_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    request.app.state.playlists.delete(drive, playlist_id)
    _music_saved(request)
    return Response(status_code=204)


def _drive_paths(request: Request, drive: Drive, songs: list[music.Song]) -> dict[str, list[str]]:
    """Each song's path from the top of the drive, as names."""
    store: Storage = request.app.state.store
    folders: dict[str | None, list[str]] = {}
    out = {}
    for s in songs:
        if s.parent_id not in folders:
            folders[s.parent_id] = [e.name for e in store.path(drive, s.parent_id)]
        out[s.id] = folders[s.parent_id] + [s.name]
    return out


@router.get("/drives/{name}/music/playlists/{playlist_id}/m3u")
async def export_playlist(playlist_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    """The playlist as an M3U8 file, each song's path relative to the folder
    they are all in: put it in that folder and a music app finds them."""
    index = _library(request, drive)
    p = request.app.state.playlists.get(drive, playlist_id)
    ids = _smart_songs(request, drive, index, p) if p.smart else [s for s, _ in p.items]
    songs = [index.songs[s] for s in ids if s in index.songs]
    paths = _drive_paths(request, drive, songs)
    text = playlists.export_m3u([(paths[s.id], s.duration, s.artist, s.title) for s in songs])
    filename = "".join(c if c not in '/\\\0' else "_" for c in p.name) + ".m3u8"
    return Response(text.encode(), media_type="audio/x-mpegurl; charset=utf-8", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
    })


@router.post("/drives/{name}/music/playlists/import", status_code=201)
async def import_playlist(body: PlaylistImport, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Makes a playlist of an M3U file's songs, matched to the library by
    their paths (see music/playlists.py). Says which entries matched no song
    (`missing`) and which matched several equally well (`ambiguous`)."""
    index = _library(request, drive)
    entries = playlists.parse_m3u(body.text)
    if not entries:
        raise HTTPException(400, "that isn't an M3U playlist, or it is empty")
    paths = _drive_paths(request, drive, list(index.songs.values()))
    found = playlists.resolve_m3u(entries, paths)
    if not found.songs:
        raise HTTPException(400, f"none of its {len(entries)} songs are in the library")
    p = request.app.state.playlists.create(drive, body.name, None, found.songs[:playlists.MAX_ITEMS])
    _music_saved(request)
    return {"playlist": _playlist_json(request, drive, index, p), "entries": len(entries),
            "missing": found.missing, "ambiguous": found.ambiguous}


def _queue_json(request: Request, drive: Drive, index: music.Index, q: queues.Queue, current: str | None,
                songs: bool = False) -> dict:
    """A queue, leaving out songs no longer in the library; `index` and
    `position` (seconds into it) say where it is. `revision` changes with
    every change, for a device to tell whether its copy is behind. With
    `songs`, the songs, and while shuffled `original`, their ids in the
    order the queue was made in."""
    kept = [i for i, s in enumerate(q.items) if s in index.songs]
    before = sum(1 for i in kept if i < q.position)
    at = min(before, max(0, len(kept) - 1))
    position = q.position_ms / 1000 if q.position in kept else 0
    ids = [q.items[i] for i in kept]
    out = {
        "id": q.id, "source": q.source, "label": q.label, "starred": q.starred, "current": q.id == current,
        "created_at": q.created_at, "updated_at": q.updated_at // 1000, "revision": q.updated_at,
        "used_at": q.used_at // 1000, "count": len(ids), "index": at, "position": position,
        "duration": round(sum(index.songs[s].duration or 0 for s in ids)),
        "covers": _covers(index, ids),
    }
    if songs:
        out["songs"] = _songs_json(request, drive, index, (index.songs[s] for s in ids))
        out["original"] = q.original and [s for s in q.original if s in index.songs]
    return out


def _queue_source(source: str | None) -> str | None:
    return None if source is None else source if source in SOURCES else "other"


def _in_library(index: music.Index, ids: list[str] | None) -> list[str] | None:
    """A queue's songs, leaving out any that left the library meanwhile."""
    return None if ids is None else [i for i in ids if i in index.songs]


@router.get("/drives/{name}/music/queue")
async def current_queue(request: Request, drive: Drive = Depends(unlocked_drive)):
    """The queue used last, with its songs: to carry on where another device
    left off. Null when there is none."""
    index = _library(request, drive)
    q = request.app.state.queues.current(drive)
    return {"queue": q and _queue_json(request, drive, index, q, q.id, songs=True)}


@router.post("/drives/{name}/music/queues", status_code=201)
async def start_queue(body: QueueStart, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Playback started from a source (an album, a playlist, a search...): a
    new current queue, or, from the same source as the current queue (the
    same `source` and `label`), the current queue with these songs."""
    index = _library(request, drive)
    store: Queues = request.app.state.queues
    q = store.start(drive, _in_library(index, body.songs), original=_in_library(index, body.original),
                    position=body.index, position_ms=int(body.position * 1000),
                    source=_queue_source(body.source), label=body.label)
    _music_saved(request)
    return _queue_json(request, drive, index, q, q.id)


@router.get("/drives/{name}/music/queues")
async def music_queues(request: Request, offset: Offset = 0, limit: Annotated[int, Query(ge=1, le=200)] = 50,
                       drive: Drive = Depends(unlocked_drive)):
    """Queues, the one used last (the current one) first."""
    index = _library(request, drive)
    store: Queues = request.app.state.queues
    total, page = store.list(drive, offset, limit)
    current = store.current(drive)
    return {"total": total,
            "queues": [_queue_json(request, drive, index, q, current and current.id) for q in page]}


@router.get("/drives/{name}/music/queues/{queue_id}")
async def music_queue(queue_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    index = _library(request, drive)
    store: Queues = request.app.state.queues
    current = store.current(drive)
    return _queue_json(request, drive, index, store.get(drive, queue_id), current and current.id, songs=True)


@router.patch("/drives/{name}/music/queues/{queue_id}")
async def edit_queue(queue_id: str, body: QueueEdit, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Saves changes to a queue: its songs, where in it playback is, or its
    star. Any change but the star makes it the current queue."""
    index = _library(request, drive)
    store: Queues = request.app.state.queues
    q = store.update(drive, queue_id, items=_in_library(index, body.songs),
                     original=_in_library(index, body.original),
                     clear_original="original" in body.model_fields_set and body.original is None,
                     position=body.index,
                     position_ms=None if body.position is None else int(body.position * 1000),
                     starred=body.starred)
    _music_saved(request)
    current = store.current(drive)
    return _queue_json(request, drive, index, q, current and current.id)


@router.post("/drives/{name}/music/queues/{queue_id}/resume")
async def resume_queue(queue_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Makes a past queue the current one, and returns it with its songs."""
    index = _library(request, drive)
    q = request.app.state.queues.use(drive, queue_id)
    _music_saved(request)
    return _queue_json(request, drive, index, q, q.id, songs=True)


@router.delete("/drives/{name}/music/queues/{queue_id}", status_code=204)
async def delete_queue(queue_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    request.app.state.queues.delete(drive, queue_id)
    _music_saved(request)
    return Response(status_code=204)


# --- home, mixes, similar songs ----------------------------------------------------------

def _mix_facts(request: Request, drive: Drive, index: music.Index, tz: int) -> mixes.Facts:
    state = request.app.state
    _rematch(request, drive, index)
    return mixes.facts(index, state.history.song_stats(drive.id), state.history.listens(drive.id),
                       state.favourites.marks(drive.id), _music_settings(request, drive), tz)


def _seed(request: Request, drive: Drive, index: music.Index, playing: str | None) -> str | None:
    """The song Supremacy starts from: the one the asking player plays, else
    the one any player of the drive played last."""
    if playing in index.songs:
        return playing
    for _, song_id, _ in request.app.state.now_playing.list(drive.id):
        if song_id in index.songs:
            return song_id
    return None


def _mix_json(request: Request, drive: Drive, index: music.Index, m: mixes.Mix, tracks: bool = False) -> dict:
    out = {"id": m.id, "name": m.name, "description": m.description, "songs": len(m.songs),
           "duration": round(sum(index.songs[s].duration or 0 for s in m.songs)),
           "covers": _covers(index, m.songs), "built_at": int(m.built_at)}
    if tracks:
        out["tracks"] = _songs_json(request, drive, index, (index.songs[s] for s in m.songs))
    return out


Playing = Annotated[str | None, Query(max_length=64)]


@router.get("/drives/{name}/music/home")
async def music_home(request: Request, tz: Tz = 0, playing: Playing = None, refresh: bool = False,
                     drive: Drive = Depends(unlocked_drive)):
    """The Home page: the mixes (see music/mixes.py; made again with
    `refresh`, and Supremacy from `playing`), the songs listened to last,
    the queues used last, the albums and artists listened to most in the
    last 30 days, and the albums added last."""
    index = _library(request, drive)
    state = request.app.state
    f = _mix_facts(request, drive, index, tz)
    made = state.mixes.all(drive.id, f, seed=_seed(request, drive, index, playing), refresh=refresh)
    recent: list[str] = []
    for r in state.history.plays(drive.id, limit=200):
        if r["node_id"] in index.songs and r["node_id"] not in recent:
            recent.append(r["node_id"])
            if len(recent) == 12:
                break
    albums, artists = Counter(), Counter()
    for node_id, (plays, _) in state.history.totals(drive.id, int(f.now) - 30 * 86400, None).items():
        song = index.songs.get(node_id) if node_id else None
        if song is None:
            continue
        albums[song.album_id] += plays
        for artist_name in song.artists:
            if (artist_id := index.artist_ids.get(music._norm(artist_name))):
                artists[artist_id] += plays
    total, page = state.queues.list(drive, 0, 6)
    current = state.queues.current(drive)
    newest = sorted(index.albums.values(), key=lambda a: -a.created_at)[:12]
    return {
        "mixes": [_mix_json(request, drive, index, m) for m in made],
        "recent": _songs_json(request, drive, index, (index.songs[s] for s in recent)),
        "queues": [_queue_json(request, drive, index, q, current and current.id) for q in page],
        "top_albums": [{"album": music.album_json(index.albums[a]), "plays": n} for a, n in albums.most_common(12)],
        "top_artists": [{"artist": music.artist_json(index, index.artists[a]), "plays": n}
                        for a, n in artists.most_common(12)],
        "new_albums": [music.album_json(a) for a in newest],
        "listened": bool(f.listens),
        "unmatched": namida.orphans(state.store.conn, drive.id),
    }


@router.get("/drives/{name}/music/mixes/{mix_id}")
async def music_mix(mix_id: str, request: Request, tz: Tz = 0, playing: Playing = None,
                    drive: Drive = Depends(unlocked_drive)):
    """A mix and its songs."""
    index = _library(request, drive)
    f = _mix_facts(request, drive, index, tz)
    mix = request.app.state.mixes.get(drive.id, mix_id, f, _seed(request, drive, index, playing))
    if mix is None:
        raise HTTPException(404, "no such mix" if mix_id not in {mixes.PREFIX + k for k, _, _ in mixes.KINDS}
                            else "nothing is playing, so there is no Supremacy mix")
    return _mix_json(request, drive, index, mix, tracks=True)


@router.get("/drives/{name}/music/similar/{song_id}")
async def music_similar(song_id: str, request: Request, count: Annotated[int, Query(ge=1, le=500)] = 50,
                        drive: Drive = Depends(unlocked_drive)):
    """Songs like this one (see mixes.similar), drawn afresh each time."""
    index = _library(request, drive)
    song = index.songs.get(song_id)
    if song is None:
        raise HTTPException(404, "no such song")
    f = _mix_facts(request, drive, index, 0)
    found = mixes.similar(f, [song], count)
    return {"song": _songs_json(request, drive, index, [song])[0],
            "songs": _songs_json(request, drive, index, (index.songs[s] for s in found))}


# --- lyrics, your year -------------------------------------------------------------------------

@router.get("/drives/{name}/music/lyrics/{song_id}")
async def music_lyrics(song_id: str, request: Request, drive: Drive = Depends(unlocked_drive)):
    """The song's lyrics, from an .lrc file next to it or its own tags (see
    music/lyrics.py): a list, synced ones first, empty when it has none."""
    index = _library(request, drive)
    song = index.songs.get(song_id)
    if song is None:
        raise HTTPException(404, "no such song")
    return {"lyrics": await request.app.state.lyrics.find(drive, song)}


@router.get("/drives/{name}/music/year/{year}")
async def music_your_year(request: Request, year: Annotated[int, Path(ge=1970, le=9999)], tz: Tz = 0,
                          drive: Drive = Depends(unlocked_drive)):
    """A year of listening in the listener's calendar (see music/year.py):
    totals, each month, the hours and weekdays, the busiest day and the
    longest run of days, what was listened to most, and the songs first
    heard that year. `years` are the years with any listens."""
    index = _library(request, drive)
    _rematch(request, drive, index)
    history: History = request.app.state.history
    since, until = music_year.bounds(year, tz)
    plays = sum(n for n, _ in history.totals(drive.id, since, until).values())
    s = music_year.summary(index, history.listens(drive.id), history.days(drive.id, tz, since, until),
                           plays, year, tz)
    span = history.span(drive.id)
    ids = ({sid for sid, _ in s["top_songs"]} | {sid for sid, _ in s["discoveries"]}
           | {m["song"] for m in s["months"] if m["song"]} | ({s["first"]["song"]} if s["first"] else set()))
    songs = {j["id"]: j for j in _songs_json(request, drive, index, (index.songs[i] for i in ids))}
    return {
        **s,
        "years": list(range(music_year.local_year(span[0], tz), music_year.local_year(span[1], tz) + 1))
        if span else [],
        "months": [{**m, "song": songs.get(m["song"])} for m in s["months"]],
        "first": s["first"] and {"song": songs[s["first"]["song"]], "at": s["first"]["at"]},
        "top_songs": [{"song": songs[i], "plays": n} for i, n in s["top_songs"]],
        "discoveries": [{"song": songs[i], "plays": n} for i, n in s["discoveries"]],
        "top_albums": [{"album": music.album_json(index.albums[i]), "plays": n} for i, n in s["top_albums"]],
        "top_artists": [{"artist": music.artist_json(index, index.artists[i]), "plays": n}
                        for i, n in s["top_artists"]],
        "top_genres": [{"genre": music.genre_json(index, index.genres[g]), "plays": n} for g, n in s["top_genres"]],
    }


# --- importing a Namida backup ---------------------------------------------------------------

#: The largest Namida backup taken.
NAMIDA_MAX = 512 * 1024 * 1024


def _rematch(request: Request, drive: Drive, index: music.Index) -> None:
    """Imported plays that matched no song are tried again whenever the
    library's index is new."""
    seen = request.app.state.rematched
    if seen.get(drive.id) == index.built_at:
        return
    seen[drive.id] = index.built_at
    conn = request.app.state.store.conn
    if not namida.orphans(conn, drive.id):
        return
    if namida.rematch(conn, drive, index, _drive_paths(request, drive, list(index.songs.values()))):
        request.app.state.history.version += 1
        request.app.state.mixes.forget(drive.id)
        _music_saved(request)


@router.post("/drives/{name}/music/import/namida")
async def import_namida(request: Request, commit: bool = False,
                        prefix: Annotated[str, Query(max_length=1000)] = "", settings: bool = True,
                        drive: Drive = Depends(unlocked_drive)):
    """Imports a Namida backup (the zip, as the body): its listening history,
    queues, favourites, playlists, daily listening time and, with
    `settings`, its separators, listen rule and minimum song length and
    size (see music/namida.py). Without `commit`, only says what it would
    do: how many plays matched a song (by path, file name or details),
    which paths matched none or several, and so on. `prefix` is folders the
    drive has above the paths Namida knew ("Music" for /storage/X/Songs/a.mp3
    in Music/Songs/a.mp3). Importing again adds nothing twice."""
    lib: Library = request.app.state.library
    current = _music_settings(request, drive)
    data = bytearray()
    async for piece in request.stream():
        data += piece
        if len(data) > NAMIDA_MAX:
            raise HTTPException(413, "that backup is too large")
    backup = await asyncio.to_thread(namida.read, bytes(data))
    del data
    store: Storage = request.app.state.store
    merged = {**current, **backup.settings} if settings else current
    # On the event loop, as Library.index() builds it: the database isn't safe to use from another thread.
    index = lib.index(drive) if merged == current else music.build(store, drive, merged)
    matcher = namida.Matcher(index, _drive_paths(request, drive, list(index.songs.values())), prefix)
    report = namida.plan(store.conn, drive, backup, matcher, current)
    if not settings:
        report["settings_changes"] = {}
    if not commit:
        return report
    if merged != current:
        lib.save(drive, merged)
        _changed(request)
    report["imported"] = namida.commit(store.conn, drive, backup, matcher)
    state = request.app.state
    state.history.version += 1
    state.favourites.version += 1
    state.mixes.forget(drive.id)
    state.rematched.pop(drive.id, None)
    _music_saved(request)
    return report


# --- sign-ins for music apps (the Subsonic API) -----------------------------------

def _music_access(request: Request, drive: Drive) -> dict:
    keys, password = request.app.state.music_access.list(drive)
    return {"keys": keys, "password": password, "path": "/rest"}


@router.get("/drives/{name}/music/access")
async def music_access(request: Request, drive: Drive = Depends(unlocked_drive)):
    """The drive's API keys for music apps, and its password for them
    (null when it has none), each with when it was first and last used, from
    which address, and by which app (`client`). Apps reach the Subsonic API
    at `path` on this server."""
    return _music_access(request, drive)


@router.post("/drives/{name}/music/access/keys", status_code=201)
async def create_music_key(name: str, body: MusicKeyCreate, request: Request,
                           session: Session = Depends(unlocked_vault), store: Storage = Depends(get_store)):
    """A new API key (`secret`). It opens this drive's music on its own,
    without the master password, so it is only made after confirming one."""
    drive = await _confirm(request, session, store, name, body.password)
    entry, secret = request.app.state.music_access.create_key(drive, body.name)
    _changed(request)
    return {"key": entry, "secret": secret}


@router.post("/drives/{name}/music/access/keys/{key_id}/show")
async def show_music_key(name: str, key_id: str, body: Unlock, request: Request,
                         session: Session = Depends(unlocked_vault), store: Storage = Depends(get_store)):
    """The key again, after its password is entered again: someone at an
    unlocked session can't copy it."""
    drive = await _confirm(request, session, store, name, body.password)
    return {"secret": request.app.state.music_access.reveal(drive, key_id)}


@router.patch("/drives/{name}/music/access/keys/{key_id}")
async def rename_music_key(key_id: str, body: MusicKeyRename, request: Request,
                           drive: Drive = Depends(unlocked_drive)):
    entry = request.app.state.music_access.rename(drive, key_id, body.name)
    _changed(request)
    return entry


@router.delete("/drives/{name}/music/access/keys/{key_id}", status_code=204)
async def revoke_music_key(name: str, key_id: str, request: Request, session: Session = Depends(unlocked_vault),
                           store: Storage = Depends(get_store)):
    """Revokes a key; every other way in stays as it is. Needs no drive key."""
    request.app.state.music_access.revoke(store._drive_row(name)["id"], key_id)
    _changed(request)
    return Response(status_code=204)


@router.put("/drives/{name}/music/access/password")
async def set_music_password(name: str, body: MusicPassword, request: Request,
                             session: Session = Depends(unlocked_vault), store: Storage = Depends(get_store)):
    """Sets the password music apps can sign in with (user name: the
    drive's name), replacing the one before."""
    drive = await _confirm(request, session, store, name, body.password)
    entry = await request.app.state.music_access.set_password(drive, body.new_password)
    _changed(request)
    return entry


@router.delete("/drives/{name}/music/access/password", status_code=204)
async def remove_music_password(name: str, request: Request, session: Session = Depends(unlocked_vault),
                                store: Storage = Depends(get_store)):
    request.app.state.music_access.remove_password(store._drive_row(name)["id"])
    _changed(request)
    return Response(status_code=204)


@router.post("/drives/{name}/music/scan")
async def start_music_scan(body: ScanStart, request: Request, drive: Drive = Depends(unlocked_drive)):
    """Reads songs' tags, length and cover on the server, in the background:
    a couple of ranged reads of each from Telegram. Adds to a job already
    running; `added` says how many songs that was."""
    index = _library(request, drive)
    if body.ids is None:
        ids = list(index.songs) if body.again else list(index.untagged)
    else:
        ids = [i for i in body.ids if i in index.songs]
    scanner: TagScanner = request.app.state.scanner
    job = scanner.add(drive, ids, again=body.again)
    added = job.pop("added")
    return {"job": job, "added": added}


@router.post("/drives/{name}/music/scan/pause")
async def pause_music_scan(request: Request, drive: Drive = Depends(unlocked_drive)):
    return {"job": request.app.state.scanner.pause(drive)}


@router.post("/drives/{name}/music/scan/resume")
async def resume_music_scan(request: Request, drive: Drive = Depends(unlocked_drive)):
    return {"job": request.app.state.scanner.resume(drive)}


@router.delete("/drives/{name}/music/scan", status_code=204)
async def cancel_music_scan(request: Request, drive: Drive = Depends(unlocked_drive)):
    request.app.state.scanner.cancel(drive)
    return Response(status_code=204)


# --- web UI ------------------------------------------------------------------

# For the page itself. The app needs no inline script, no third-party origin,
# and blob: only for what it has fetched or decrypted itself.
UI_CSP = "; ".join([
    "default-src 'self'",
    # WebAssembly and workers made from a blob: the player's AC-3, DTS and TrueHD decoders.
    "script-src 'self' 'wasm-unsafe-eval'",
    "worker-src 'self' blob:",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' blob: data:",
    "media-src 'self' blob:",
    "font-src 'self' data:",
    "connect-src 'self'",
    # blob: for a PDF the viewer has fetched whole.
    "frame-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
UI_HEADERS = {
    "Content-Security-Policy": UI_CSP,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",
}


class ImmutableFiles(StaticFiles):
    """Vite puts a content hash in every asset name, so they never change."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def _serve_ui(app: FastAPI, static_dir: str) -> None:
    """Serves the built frontend. Every path that isn't a file or under /api
    gets index.html, so the app's own routes (/d/...) survive a reload."""
    root = os.path.realpath(static_dir)
    index = os.path.join(root, "index.html")
    if not os.path.isfile(index):
        raise RuntimeError(f"TGDRIVE_STATIC_DIR has no index.html: {static_dir}")
    if os.path.isdir(os.path.join(root, "assets")):
        app.mount("/assets", ImmutableFiles(directory=os.path.join(root, "assets")), name="assets")

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def ui(path: str):
        if path in ("api", "dav", "rest") or path.startswith(("api/", "dav/", "rest/")):
            raise HTTPException(404, "not found")
        file = os.path.realpath(os.path.join(root, path))
        if path and file.startswith(root + os.sep) and os.path.isfile(file):
            return FileResponse(file, headers={"X-Content-Type-Options": "nosniff"})
        return FileResponse(index, headers=UI_HEADERS)


# --- app ---------------------------------------------------------------------

def conflict_banner(conflict, unsaved: bool) -> str:
    """The console's account of a snapshot conflict: what happened, and the
    two ways out."""
    rule = "=" * 72
    if unsaved:
        what = ("This server has changes that aren't in any snapshot, so it did not\n"
                "load the other one. Its changes stay here until you choose:")
    else:
        what = ("Nothing here is unsaved: restart this server to load the newer one.\n"
                "Or choose now:")
    return (f"\n{rule}\nSNAPSHOT CONFLICT: another server has stored a snapshot in the channel\n"
            f"(snapshot {conflict.pinned or 'none'}) since this one stored its last ({conflict.mine}).\n"
            f"{what}\n"
            "  python -m app.cli restore --overwrite   take the channel's (loses changes here)\n"
            "  python -m app.cli backup --force        replace it with this database\n"
            "Stop this server before either. Until then nothing here is backed up.\n"
            f"{rule}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg: Config = app.state.cfg
    traffic = Traffic()
    transport = MeteredTransport(cfg.make_transport(), traffic)
    os.makedirs(os.path.dirname(os.path.abspath(cfg.db_path)), exist_ok=True)
    if not os.path.exists(cfg.db_path):
        # Any failure other than "there is no snapshot" stops startup here.
        # Carrying on with an empty database would later replace the good
        # snapshot in the channel with an empty one.
        try:
            await restore_database(transport, cfg.db_path, cfg.backup_passphrase,
                                   snapshot_mark=cfg.snapshot_mark)
            log.info("database restored from the channel snapshot")
        except NoSnapshot:
            log.info("no snapshot in the channel; starting with an empty database")
    else:
        # Another server may have stored a newer snapshot since this one
        # stopped. Taken only if nothing here would be lost.
        try:
            outcome, _ = await catch_up(transport, cfg.db_path, cfg.backup_passphrase, cfg.snapshot_mark)
            if outcome == "restored":
                log.warning("another server stored a newer snapshot; this database had nothing unsaved, "
                            "so it was replaced with that one")
        except Exception:
            log.warning("could not compare with the snapshot in the channel", exc_info=True)

    store = Storage(db.connect(cfg.db_path), transport, chunk_size=cfg.chunk_size,
                    backup_passphrase=cfg.backup_passphrase, thumb_dir=cfg.thumb_dir,
                    thumb_cache_bytes=cfg.thumb_cache_mb * 1024 * 1024 if cfg.thumb_cache_mb else None,
                    blob_cache_bytes=cfg.chunk_cache_mb * 1024 * 1024,
                    pack_dir=cfg.pack_dir, pack_max_file=cfg.pack_max_file, pack_wait=cfg.pack_wait,
                    thumb_pack_wait=cfg.thumb_pack_wait, reformat_on_read=cfg.reformat_on_read,
                    disk_cache=(DiskCache(cfg.music_cache_dir, cfg.music_cache_mb * 1024 * 1024)
                                if cfg.music_cache_dir and cfg.music_cache_mb > 0 else None),
                    snapshot_mark=cfg.snapshot_mark, upload_parallel=cfg.upload_parallel)
    try:
        conflict = await store.snapshot_conflict()
    except Exception:
        conflict = None   # the channel is unreachable: backup() checks again
        log.warning("could not check the snapshot in the channel", exc_info=True)
    if conflict:
        log.error(conflict_banner(conflict, store.has_unsaved))
    removed = await store.cleanup_incomplete()
    if removed:
        log.info("removed %d interrupted upload(s)", removed)
    if store.resumed_uploads:
        log.info("%d unfinished upload(s) from before the restart can be resumed", store.resumed_uploads)
    waiting = await store.resume_packs()
    if waiting:
        log.info("%d small file(s) from before the restart are waiting to be sent", waiting)
    store.sweep_thumbnails()
    queued = store.resume_thumbnails()
    if queued:
        log.info("%d cached thumbnail(s) are waiting to be sent to the channel", queued)
    if not store.vault_exists():
        log.warning("tgdrive is not set up yet: open the web UI or run `python -m app.cli init`")
    uploads = app.state.uploads = UploadQueue()

    def uploading() -> bool:   # the line and the store know of the same files, mostly: not added up
        return max(uploads.left(), store.upload_left()) >= BIG_UPLOAD
    backup = BackupScheduler(store.backup, debounce=cfg.backup_debounce, on_change=store.note_unsaved,
                             busy=uploading, hold_max=BACKUP_HOLD)
    backup.start()
    store.on_change = backup.mark_dirty
    if store.retired_count():
        backup.mark_dirty()   # replaced messages left over: they go after the next snapshot
    vector_backup = BackupScheduler(store.backup_vectors, debounce=cfg.vector_backup_debounce,
                                    on_change=store.note_vectors, busy=uploading, hold_max=VECTOR_BACKUP_HOLD)
    vector_backup.start()
    changed_at = store.vectors_changed_at()
    if changed_at is not None:   # before the restart: only what is left of the wait
        left = changed_at + cfg.vector_backup_debounce - time.time()
        vector_backup.mark_dirty(min(max(left, 0.0), cfg.vector_backup_debounce))

    async def expire_uploads():
        while True:
            await asyncio.sleep(UPLOAD_IDLE_SECONDS / 6)
            try:
                if await store.expire_uploads(UPLOAD_IDLE_SECONDS):
                    log.info("discarded abandoned upload(s)")
            except Exception:
                log.warning("could not discard abandoned uploads", exc_info=True)
            try:
                if cfg.trash_days and await store.expire_trash(cfg.trash_days * 86400):
                    log.info("deleted old item(s) from the trash")
                    backup.mark_dirty()
            except Exception:
                log.warning("could not empty old items from the trash", exc_info=True)
    expiry = asyncio.create_task(expire_uploads())

    app.state.store = store
    app.state.traffic = traffic
    app.state.loop_lag = None
    if cfg.debug:
        traffic.watch_waits()
        app.state.loop_lag = LoopLag()
        app.state.loop_lag.start()
    app.state.backup = backup
    app.state.vector_backup = vector_backup
    app.state.sessions = Sessions(idle_seconds=cfg.session_idle)
    app.state.throttle = LoginThrottle()
    app.state.discards = set()
    app.state.reformat = Reformatter(store)
    app.state.library = Library(store)
    app.state.gallery = Gallery(store)
    app.state.dates = DateScanner(store)
    app.state.hashes = HashScanner(store)
    app.state.lengths = LengthScanner(store)
    store.watch = functools.partial(passing.watcher, store)
    store.watch_stored = functools.partial(passing.stored_watcher, store)
    app.state.history = History(store.conn)
    app.state.favourites = Favourites(store.conn)
    app.state.playlists = Playlists(store.conn)
    app.state.queues = Queues(store.conn)
    app.state.scanner = TagScanner(store)
    app.state.music_access = MusicAccess(store, idle_seconds=cfg.session_idle)
    app.state.now_playing = NowPlaying()
    app.state.mixes = mixes.Mixes()
    app.state.rematched = {}   # drive id -> the index build its imported plays were last matched against
    app.state.covers = Covers(store)
    app.state.smart = smart.Smart()
    app.state.lyrics = Lyrics(store)
    app.state.server_sheets = None
    live: LiveSheets | None = None
    app.state.vision = VisionSearch(
        store, app.state.gallery, Models(cfg.model_dir), Worker(cfg.vision_threads), on=cfg.vision != "off",
        changed=functools.partial(backup.mark_dirty, cfg.music_backup_debounce),
        vectors_changed=vector_backup.mark_dirty)
    app.state.similar = SimilarPhotos(app.state.vision, Worker(1))
    app.state.faces = FaceFinder(
        store, app.state.gallery,
        FaceReader(Models(cfg.model_dir, catalogue=FACES), Worker(cfg.vision_threads), on=cfg.vision != "off"),
        People(store, changed=functools.partial(backup.mark_dirty, cfg.music_backup_debounce)))
    app.state.sharp = SharpFrames(app.state.faces, app.state.vision)
    if cfg.vision == "on" and app.state.vision.lacking:
        log.warning("TGDRIVE_VISION is on, but %s aren't installed (requirements-search.txt): "
                    "photos can't be searched by content", ", ".join(app.state.vision.lacking))
    clear_local([d for d in (cfg.download_dir, cfg.torrent_dir) if d])
    if cfg.ffmpeg != "off":
        ffmpeg = FFmpeg.find()
        if ffmpeg is not None:
            app.state.server_sheets = ServerSheets(store, ffmpeg, auto=cfg.ffmpeg_after_upload)
            app.state.server_sheets.sharp = app.state.sharp
            app.state.lengths.sheets = app.state.server_sheets
            app.state.faces.sheets = app.state.server_sheets
            app.state.server_sheets.on_made = functools.partial(_look_at_new, app)
            await app.state.server_sheets.start()
            live = store.live_video = LiveSheets(store, app.state.server_sheets)
            log.info("video previews are made on the server with %s", ffmpeg.ffmpeg)
        elif cfg.ffmpeg == "on":
            log.warning("TGDRIVE_FFMPEG is on, but ffmpeg and ffprobe aren't installed: "
                        "video previews come from browsers only")

    def imported(folder: str | None, drive: Drive, entry: Entry, path: str | None = None) -> None:
        backup.mark_dirty()
        app.state.dates.after_upload(drive, entry, delay=0)   # no browser has it, so nothing to wait for
        sheets: ServerSheets | None = app.state.server_sheets
        if sheets is not None and folder and path:
            sheets.after_import(drive, entry, path, folder)
        elif sheets is not None:
            sheets.after_upload(drive, entry)
        _look_at_new(app, drive)
    make_room = app.state.server_sheets.make_room if app.state.server_sheets is not None else None
    app.state.imports = UrlImports(store, on_done=functools.partial(imported, cfg.download_dir),
                                   spool_dir=cfg.download_dir, make_room=make_room, live=live)
    aria2 = None if cfg.torrents == "off" else Aria2.find(cfg.torrent_dir, cfg.torrent_upload_limit)
    if aria2 is not None:
        log.info("torrents are downloaded with %s", aria2.binary)
    elif cfg.torrents == "on":
        log.warning("TGDRIVE_TORRENTS is on, but aria2c isn't installed: torrents are turned off")
    app.state.torrents = Torrents(store, aria2, cfg.torrent_dir, on_done=functools.partial(imported, cfg.torrent_dir),
                                  make_room=make_room, live=live)
    app.state.tasks = Tasks(store, app.state.uploads, app.state.imports, app.state.torrents, app.state.reformat,
                            app.state.scanner, app.state.server_sheets, backup, dates=app.state.dates,
                            hashes=app.state.hashes, vision=app.state.vision, faces=app.state.faces,
                            similar=app.state.similar,
                            vector_backup=vector_backup, lengths=app.state.lengths)
    try:
        yield
    finally:
        expiry.cancel()
        if app.state.loop_lag is not None:
            await app.state.loop_lag.stop()
        traffic.unwatch_waits()
        await app.state.imports.stop()
        await app.state.torrents.stop()
        if live is not None:
            await live.stop()
        await app.state.lengths.stop()   # before what serves files to its ffprobe
        if app.state.server_sheets is not None:
            await app.state.server_sheets.stop()
        await app.state.sharp.stop()
        await app.state.similar.stop()
        await app.state.vision.stop()
        await app.state.faces.stop()
        await app.state.scanner.stop()
        await app.state.dates.stop()
        await app.state.hashes.stop()
        await app.state.reformat.stop()
        await store.stop_reformatting()
        await store.stop_fetching()
        if app.state.discards:
            await asyncio.gather(*app.state.discards, return_exceptions=True)
        await store.stop_packing()
        if app.state.music_access.flush():
            backup.mark_dirty()
        # Big, so stopping doesn't wait for it: it is taken up after the restart.
        await vector_backup.stop(flush=False)
        await backup.stop()
        store.conn.close()
        await transport.close()


def create_app(cfg: Config | None = None) -> FastAPI:
    app = FastAPI(title="tgdrive", lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.state.cfg = cfg or Config.from_env()
    app.include_router(router)
    app.include_router(webdav_router)
    app.include_router(subsonic_router)
    if app.state.cfg.static_dir:
        _serve_ui(app, app.state.cfg.static_dir)  # after the API, so /api routes match first

    def error(status: int):
        async def handler(request: Request, exc: Exception):
            return JSONResponse({"detail": str(exc)}, status_code=status)
        return handler

    app.add_exception_handler(NotFound, error(404))
    app.add_exception_handler(Conflict, error(409))
    app.add_exception_handler(NoVault, error(409))
    app.add_exception_handler(Gone, error(410))
    app.add_exception_handler(TransportUnavailable, error(503))
    app.add_exception_handler(StorageError, error(400))
    app.add_exception_handler(WorkerError, error(503))
    app.add_exception_handler(thumbs.BadImage, error(400))

    @app.exception_handler(Locked)
    async def locked(request: Request, exc: Locked):
        what = "tgdrive is locked" if exc.scope == "vault" else "drive is locked"
        return JSONResponse({"detail": what, "locked": exc.scope}, status_code=401)

    @app.exception_handler(crypto.BadKey)
    async def integrity_failure(request: Request, exc: crypto.BadKey):
        log.error("integrity check failed on %s", request.url.path)
        return JSONResponse({"detail": "stored data failed its integrity check"}, status_code=500)

    return app


app = create_app()
