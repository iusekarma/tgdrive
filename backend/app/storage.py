"""The vault, drives, folders and the chunked, encrypted upload/download pipeline."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import hashlib
import itertools
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
import uuid
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import AsyncIterator, Awaitable, Callable, Iterable, Protocol

from . import crypto, db, thumbs
from .chunkcache import DiskCache
from .dates import believable
from .fuzzy import Fuzzy, fold
from .transport import BACKGROUND, UPLOAD, BlobRef, Transport, Wait, labelled, on_wait, prioritized

CHUNK_SIZE = 16 * 1024 * 1024  # plaintext bytes per Telegram message
THUMB_PACK_BYTES = 4 * 1024 * 1024   # a pack of thumbnails: a few hundred, cheap to fetch whole
#: Full packs of small files go out in the background; past this many packs'
#: worth waiting, a new small file waits for them, and is refused while
#: Telegram can't take them, rather than filling the disk.
PACK_BACKLOG = 4
THUMB_BACKLOG_GAP = 10.0       # seconds between full thumbnail packs, leaving Telegram's limit to uploads

log = logging.getLogger("tgdrive.storage")


class StorageError(Exception):
    pass


class NotFound(StorageError):
    pass


class Conflict(StorageError):
    pass


class NoSnapshot(StorageError):
    pass


class NoVault(StorageError):
    pass


class SnapshotConflict(StorageError):
    """The snapshot in the channel isn't the last one this server stored:
    another server, sharing the channel, has stored one since."""

    def __init__(self, mine: str, pinned: str | None):
        self.mine, self.pinned = mine, pinned
        super().__init__(
            f"the snapshot in the channel ({pinned or 'none'}) is not the last one this server "
            f"stored ({mine}): another server has written to it. Not replacing it. Run "
            "`python -m app.cli restore --overwrite` to take that one, or "
            "`python -m app.cli backup --force` to replace it with this database")


def read_snapshot_mark(path: str | None) -> tuple[str | None, bool]:
    """(the id of the last snapshot this database stored or was restored
    from, whether it has changes since that aren't in a snapshot). The file
    is the id on its first line, and `unsaved` on a second while there are."""
    if not path:
        return None, False
    try:
        with open(path) as f:
            lines = f.read().split("\n")
    except FileNotFoundError:
        return None, False
    return lines[0].strip() or None, "unsaved" in lines[1:]


def newer_snapshot(pinned: str | None, mine: str) -> bool:
    """Whether the pinned snapshot was stored after this database's own last
    one, so by another server. Telegram's message ids only go up, so a
    pinned one older than ours, or none, is a stale or tidied-up view of
    the channel (Telegram can answer with the pin as it was a moment ago),
    not another server's work. Ids that aren't numbers can only be told
    apart."""
    if pinned is None or pinned == mine:
        return False
    if pinned.isdigit() and mine.isdigit():
        return int(pinned) > int(mine)
    return True


def write_snapshot_mark(path: str | None, sid: str | None, unsaved: bool = False) -> None:
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write((sid or "") + "\n" + ("unsaved\n" if unsaved else ""))
    os.replace(tmp, path)


class TransportUnavailable(StorageError):
    """The transport gave up on a call. What was stored before it is kept."""


class Gone(StorageError):
    """An upload was cancelled or expired while it was being written."""


@dataclass
class Drive:
    """An unlocked drive. Holding this object is what 'logged in' means."""
    id: str
    name: str
    keys: crypto.DriveKeys
    protected: bool = True


@dataclass
class DriveSummary:
    name: str
    protected: bool
    webdav: bool = False


@dataclass
class WebDavAccess:
    read_only: bool
    created_at: int


@dataclass
class Entry:
    id: str
    kind: str
    name: str
    size: int
    created_at: int
    thumb: bool = False
    #: A video with a preview sheet (level 0 of one, at least).
    sheet: bool = False
    #: Starred by the user (see node_stars).
    starred: bool = False
    #: One couldn't be made of the file (see Storage.mark_unmakeable): not to be tried again unasked.
    thumb_failed: bool = False
    sheet_failed: bool = False


@dataclass
class UploadState:
    """A resumable upload in progress. Lives in memory; the uploads table
    keeps its size, so after a restart cleanup_incomplete builds it again
    from the chunks stored, and the upload carries on from there.

    phase: 'idle'      nobody is sending
           'receiving' reading the next chunk from the client
           'storing'   handing a chunk to the transport
           'waiting'   the transport is waiting to retry (see `wait`)"""
    size: int
    chunks: int            # how many the finished file has
    modified: int | None = None   # the client's last-modified time, to know the file again
    job: str | None = None        # the server's own download sending it, if one is
    stored: int = 0        # bytes safely in the transport; resume from here
    next_idx: int = 0      # chunks safely in the transport, from the start (all of `stored`)
    #: Chunks stored past next_idx: several go at once, and one can finish
    #: before an earlier one. A resumed upload skips them.
    ahead: set[int] = field(default_factory=set)
    phase: str = "idle"
    wait: Wait | None = None
    wait_until: float = 0.0
    touched: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    gone: bool = False
    watcher: Watcher | None = None   # set once its first request comes; lost in a restart
    watched: bool = False
    hasher: _ContentHash | None = None   # likewise

    def waiting(self, wait: Wait) -> None:
        self.phase, self.wait = "waiting", wait
        self.wait_until = time.monotonic() + wait.seconds

    @property
    def retry_in(self) -> float:
        return max(0.0, self.wait_until - time.monotonic())


@dataclass
class Learned:
    """What was read from a file while it was being stored."""
    info: dict                     # for set_info
    thumb: bytes | None = None     # its thumbnail, from make_thumbnail
    unreadable: bool = False       # an image no thumbnail can be made of
    photo: bytes | None = None     # all of a photo, shrunk, if it was wanted (see Storage.wants_photo)


class Watcher(Protocol):
    """Reads a file while it is being stored (see Storage.watch and passing.py).
    Neither method raises: the upload matters more."""
    wants_photo: bool   # set before the first piece; see Storage.wants_photo
    def feed(self, start: int, data: bytes, final: bool) -> None: ...
    async def result(self) -> Learned | None: ...


class LiveVideo(Protocol):
    """Makes a video's previews while it is read (livesheets.Live). Neither method raises."""
    async def feed(self, start: int, data: bytes) -> None: ...
    def close(self) -> None: ...


class LiveVideos(Protocol):
    """See Storage.live_video, and livesheets.LiveSheets."""
    def start(self, name: str, size: int, fetch: Callable[[int, int], AsyncIterator[bytes]],
              patience: float, drive: Drive | None = None) -> LiveVideo | None: ...
    def settle(self, live: LiveVideo, drive: Drive, node_id: str) -> None: ...
    async def rewritten(self, drive: Drive, within: float) -> None: ...


class _ContentHash:
    """Hashes a file as its chunks are stored (nodes.content_hash). Chunks are
    hashed in order in worker threads, alongside their sending. Never raises:
    a file that can't be hashed is stored without one."""

    def __init__(self, keys: crypto.DriveKeys):
        self._mac = keys.content_hasher()
        self._passed = 0
        self._lost = False   # a chunk was missed, or couldn't be hashed
        self._last: asyncio.Task[None] | None = None

    def feed(self, start: int, data: bytes) -> None:
        """The file's bytes from `start` on. A chunk seen already (sent again) is let by."""
        if self._lost or start < self._passed:
            return
        if start > self._passed:   # an upload begun before a restart
            self._lost = True
            return
        self._passed += len(data)
        self._last = asyncio.create_task(self._update(self._last, data))

    async def _update(self, before: asyncio.Task[None] | None, data: bytes) -> None:
        if before is not None:
            await before
        try:
            await asyncio.to_thread(self._mac.update, data)
        except Exception:
            log.warning("could not hash a file being uploaded", exc_info=True)
            self._lost = True

    async def caught_up(self) -> None:
        """Waits until all that was fed is hashed, so no more is held than needed."""
        if self._last is not None:
            await asyncio.shield(self._last)   # a request cut off here may come again

    async def result(self, size: int) -> bytes | None:
        """The hash, or None if not all `size` bytes of the file were seen."""
        await self.caught_up()
        return None if self._lost or self._passed != size else self._mac.digest()


#: A stored file being read is studied in pieces of this size.
STUDY_BLOCK = 1024 * 1024
#: Seconds a rewrite may be held up by one video's previews (see livesheets.py): nobody waits for it.
PATIENCE_REWRITE = 600.0


class _Study:
    """Learns all that isn't known yet of a stored file (its hash, date, tags,
    thumbnail) from one read of the whole of it, whatever that is for, so it
    isn't fetched again for each. See Storage.study. Never raises, and a read
    that stops early leaves nothing."""

    def __init__(self, store: Storage, drive: Drive, node_id: str, size: int,
                 hasher: _ContentHash | None, watcher: Watcher | None, live: LiveVideo | None = None):
        self._live = live
        self.store, self.drive, self.node_id, self.size = store, drive, node_id, size
        self._hasher, self._watcher = hasher, watcher
        self._buf = bytearray()
        self._read = 0
        self._saving: asyncio.Task[None] | None = None

    async def take(self, piece: bytes) -> None:
        """The next bytes of the file. With the last, saving begins."""
        self._buf += piece
        self._read += len(piece)
        final = self._read >= self.size
        if self._saving is None and (final or len(self._buf) >= STUDY_BLOCK):
            data = bytes(self._buf)
            self._buf.clear()
            await self.feed(self._read - len(data), data, final)

    async def feed(self, start: int, data: bytes, final: bool) -> None:
        if self._live is not None:
            await self._live.feed(start, data)
            if final:
                self.store.live_video.settle(self._live, self.drive, self.node_id)
        if self._watcher is not None:
            self._watcher.feed(start, data, final)
        if self._hasher is not None:
            self._hasher.feed(start, data)
            await self._hasher.caught_up()
        if final and self._saving is None:
            # A task of its own: a reader may leave as soon as it has the last byte.
            self._saving = asyncio.create_task(self._save())
            self.store._background.add(self._saving)
            self._saving.add_done_callback(self.store._background.discard)

    def close(self) -> None:
        """The read is over, perhaps before its end."""
        if self._live is not None:
            self._live.close()
            peeked = self.store._peeked
            for message in [m for m, (node_id, _) in peeked.items() if node_id == self.node_id]:
                del peeked[message]

    async def saved(self) -> None:
        if self._saving is not None:
            await asyncio.shield(self._saving)

    async def _save(self) -> None:
        store, node_id = self.store, self.node_id
        try:
            learned = await self._watcher.result() if self._watcher is not None else None
            content_hash = await self._hasher.result(self.size) if self._hasher is not None else None
            if content_hash is not None:
                with store.conn:
                    store.conn.execute("UPDATE nodes SET content_hash = ? WHERE id = ?", (content_hash, node_id))
            if learned is not None:
                known = store.info(self.drive, node_id)   # by now; what is there stays
                learned.info = {k: v for k, v in learned.info.items() if k not in known}
                if learned.thumb is not None and store.has_thumbnail(node_id):
                    learned.thumb = None
                if learned.photo is not None and store.photo_room is not None:
                    await store.photo_room()
                store._keep_learned(self.drive, node_id, learned)
            if content_hash is not None or learned is not None:
                store.on_change()
        except NotFound:
            pass   # deleted meanwhile
        except Exception:
            log.warning("could not save what was read from %s", node_id, exc_info=True)


@dataclass(eq=False)
class _Waiting:
    """A small file's only chunk, encrypted, kept on local disk until it goes
    out in a pack with others."""
    node_id: str
    size: int     # plaintext bytes
    blob: bytes
    format: int = 2   # 1 only for files left waiting by a version before segments


#: How a waiting chunk's file in pack_dir is named, by its format.
_WAITING_EXT = {1: ".chunk", 2: ".chunk2"}


def _write_durably(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _new_id() -> str:
    return uuid.uuid4().hex


def _unused_name(name: str, taken: set[str]) -> str:
    """`name`, or "name (2).ext" and so on if it is taken."""
    stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
    n, out = 2, name
    while out in taken:
        out, n = f"{stem} ({n}){dot}{ext}", n + 1
    return out


async def _rechunk(source: AsyncIterator[bytes], size: int) -> AsyncIterator[tuple[bytes, bool]]:
    """Regroup arbitrary-sized pieces into fixed-size chunks, flagging the last.
    Always yields at least one chunk, so an empty file is still authenticated."""
    buf = bytearray()
    pending: bytes | None = None
    async for piece in source:
        buf += piece
        while len(buf) >= size:
            if pending is not None:
                yield pending, False
            pending = bytes(buf[:size])
            del buf[:size]
    if buf or pending is None:
        if pending is not None:
            yield pending, False
        yield bytes(buf), True
    else:
        yield pending, True


#: A reader this far past what a shared fetch has brought waits for it rather
#: than asking Telegram for its own range: a shorter wait than a new request.
FETCH_NEAR = 2 * 1024 * 1024

#: A ranged read asks the transport for this much at first, and twice as much
#: each time the reader gets through it. Asking for the rest of the chunk at
#: once cost whole chunks: a player reads a little after each seek and goes
#: away, and by then Telegram has sent much of what was asked.
RANGE_WINDOW = 512 * 1024
#: The largest window: a reader that stops early leaves at most this unread.
RANGE_WINDOW_MAX = 8 * 1024 * 1024

#: A download that has read this much in one request reads on, not around
#: (a file being saved, a video playing): from then on the chunk after the
#: one it is reading is fetched alongside, into the chunk cache, so the two
#: downloads from Telegram overlap and there is no wait at the boundary.
#: Less than this is a player looking around after a seek, which would
#: waste the chunk ahead.
READ_AHEAD_AFTER = 4 * 1024 * 1024

#: A format 1 chunk, which arrives whole, is handed to its reader in pieces
#: of this size, so that how far the reader really got can be told.
PIECE = 1024 * 1024

#: Chunks read and waiting to be rewritten (see _reformat_soon), and how many
#: of those are held in memory decrypted; the rest are taken from the chunk
#: cache when their turn comes.
REFORMAT_WAITING = 32
REFORMAT_HELD = 2

#: Old chunks kept from `peek` for their rewrite: a video's index can be over two.
PEEKED_KEPT = 4
#: Small files put together in one message when rewritten: at most this many,
#: so a group of tiny ones doesn't take minutes to fetch, and this many
#: fetched at once.
COMBINE_FILES = 100
COMBINE_FETCHES = 3

#: Rewritten messages whose former contents are remembered, for the debug panel.
REPLACED_KEPT = 500


class _Window:
    """How much a ranged read asks for next, carried from one chunk to the
    next by a reader going through them in order, so each chunk doesn't
    start again at RANGE_WINDOW."""

    def __init__(self, size: int) -> None:
        self.size = size


class _Fetch:
    """One chunk's encrypted bytes on their way from the transport, shared:
    each reader takes the pieces as they arrive."""

    def __init__(self, length: int, start: bytes = b""):
        self.length = length
        self.buf = bytearray(start)
        self.done = False
        self.error: BaseException | None = None
        self.persist = False
        self.task: asyncio.Future | None = None
        self._changed = asyncio.Event()

    def _notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def add(self, piece: bytes) -> None:
        self.buf += piece
        self._notify()

    def finish(self) -> None:
        self.done = True
        self._notify()

    def fail(self, error: BaseException) -> None:
        self.error = error
        self._notify()

    async def _wait(self) -> None:
        changed = self._changed
        await changed.wait()

    async def whole(self) -> bytes:
        while not self.done:
            if self.error is not None:
                raise StorageError("the chunk could not be fetched") from self.error
            await self._wait()
        return bytes(self.buf)

    async def read(self, a: int, b: int) -> AsyncIterator[bytes]:
        """Bytes [a, b), each piece as soon as it is here."""
        at = a
        while at < b:
            have = len(self.buf)
            if have > at:
                end = min(have, b)
                yield bytes(self.buf[at:end])
                at = end
            elif self.error is not None:
                raise StorageError("the chunk could not be fetched") from self.error
            elif self.done:
                raise crypto.BadKey("chunk is shorter than recorded")
            else:
                await self._wait()


async def _chain(*parts: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    for part in parts:
        async with contextlib.aclosing(part):
            async for piece in part:
                yield piece


async def _just(data: bytes) -> AsyncIterator[bytes]:
    yield data


#: Format 1 chunks, all of which can be rewritten: on their own, or with their pack.
_LEGACY = "c.format = 1"
#: Those with a message to themselves.
_LEGACY_ALONE = "c.format = 1 AND c.pack_offset IS NULL"


async def iter_file(path: str, block: int = 1024 * 1024) -> AsyncIterator[bytes]:
    with open(path, "rb") as f:
        while data := f.read(block):
            yield data


class _Sends:
    """The chunks of one file being stored at once, each its own task: at
    most `window`, so the next chunk is read (and encrypted) while earlier
    ones are still on their way to Telegram. Holds window + 1 chunks in
    memory at most, counting the one being read."""

    def __init__(self, window: int):
        self.window = max(1, window)
        self.running: dict[asyncio.Future, int] = {}

    def start(self, idx: int, send: Awaitable[None]) -> None:
        self.running[asyncio.ensure_future(send)] = idx

    @property
    def full(self) -> bool:
        return len(self.running) >= self.window

    def collect(self) -> list[tuple[int, BaseException | None]]:
        """The sends that have finished, as (chunk, its error or None)."""
        out = []
        for task in [t for t in self.running if t.done()]:
            idx = self.running.pop(task)
            out.append((idx, asyncio.CancelledError() if task.cancelled() else task.exception()))
        return out

    async def room(self) -> list[tuple[int, BaseException | None]]:
        """Waits until another send can start; returns those that finished."""
        if self.full:
            await asyncio.wait(self.running, return_when=asyncio.FIRST_COMPLETED)
        return self.collect()

    async def settle(self) -> list[tuple[int, BaseException | None]]:
        """Waits for every send still going, however each ends. If this
        is cancelled meanwhile, so are they."""
        try:
            if self.running:
                await asyncio.wait(self.running)
        except BaseException:
            await self.cancel()
            raise
        return self.collect()

    async def cancel(self) -> None:
        for task in self.running:
            task.cancel()
        await asyncio.gather(*self.running, return_exceptions=True)
        self.running.clear()


#: Picks a drive's (?1) files that are neither in the trash nor under a folder in it.
_LIVE_DIRS = (
    "WITH RECURSIVE dirs(id) AS ("
    "SELECT id FROM nodes WHERE drive_id = ?1 AND parent_id IS NULL AND kind = 'dir' AND trashed_at IS NULL "
    "UNION ALL SELECT c.id FROM dirs CROSS JOIN nodes c ON c.drive_id = ?1 AND c.parent_id = dirs.id "
    "WHERE c.kind = 'dir' AND c.trashed_at IS NULL) ")
_LIVE_FILE = ("drive_id = ?1 AND kind = 'file' AND state = 'ready' AND trashed_at IS NULL "
              "AND (parent_id IS NULL OR parent_id IN (SELECT id FROM dirs))")


class _Tree:
    """A drive's files and folders that aren't in the trash themselves, to
    walk without a query for each folder. Names stay encrypted."""

    def __init__(self, conn: sqlite3.Connection, drive: Drive):
        self.rows: dict[str, sqlite3.Row] = {}
        self.children: dict[str | None, list[sqlite3.Row]] = {}
        for r in conn.execute(
                "SELECT id, parent_id, kind, name_enc, size, state, created_at, content_hash FROM nodes "
                "WHERE drive_id = ? AND trashed_at IS NULL ORDER BY rowid", (drive.id,)):
            self.rows[r["id"]] = r
            self.children.setdefault(r["parent_id"], []).append(r)

    def above(self, folder: str | None) -> list[str | None]:
        """The folder and those it is in, up to the top of the drive (None)."""
        out = [folder]
        while folder is not None:
            folder = self.rows[folder]["parent_id"]
            out.append(folder)
        return out

    def folders(self, folder: str | None, other: str | None) -> list[str | None]:
        """The folders that count as `folder` beside `other`: it and all those
        in it, each before what it holds. Only itself if `other` is in it, or
        the two would share files."""
        return [folder] if folder in self.above(other) else self.under(folder)

    def under(self, folder: str | None) -> list[str | None]:
        """The folder and all those in it, each before what it holds."""
        out = [folder]
        for f in out:   # grows as it goes
            out += [r["id"] for r in self.children.get(f, ()) if r["kind"] == "dir"]
        return out

    def files(self, folders: list[str | None]) -> list[sqlite3.Row]:
        return [r for f in folders for r in self.children.get(f, ()) if r["kind"] == "file" and r["state"] == "ready"]


def _contents(files: list[sqlite3.Row]) -> dict[bytes, int]:
    """The size of each different content among the files, by hash; empty files
    and those with no hash left out."""
    return {r["content_hash"]: r["size"] for r in files if r["size"] and r["content_hash"] is not None}


@dataclass
class MergePlan:
    """What merging a folder into another does (see Storage.merge_plan)."""
    copies: list[sqlite3.Row]                         # files the other folder has too
    moves: list[tuple[sqlite3.Row, str | None, str]]  # each file, the folder it goes to, and its name there
    made: list[tuple[str, str | None, str]]           # folders to make for them: id, parent, name
    trash: list[str]                                  # what goes to the trash: copies, or folders left with nothing else
    rest: list[sqlite3.Row]                           # files with no copy that stay, as they aren't to be moved
    names: dict[str, str]                             # each file's path in the folder, by id
    kept: dict[str, str]                              # for each copy, the file in the other folder that stays


#: Contents in more folders than this don't pair them up: every two of them
#: would be a pair, over a file that is simply everywhere.
PAIR_FOLDERS = 50
#: Files shown of each part of a pair, and how many are looked at to find some with a thumbnail.
PAIR_SAMPLE = 5
PAIR_SAMPLE_FROM = 50


class Storage:
    """All database access happens on the event loop thread. Only pure crypto
    is pushed to worker threads, so the SQLite connection is never shared.

    Thumbnails are kept in Telegram, in packs of their own of up to
    THUMB_PACK_BYTES, and cached encrypted in thumb_dir on local disk, which
    is where they are read from. A new one goes in the cache at once and
    waits there for its pack: sent thumb_pack_wait seconds after the first
    of them, so a few hundred cost one message. Past thumb_cache_bytes the
    least recently shown are evicted, never one still waiting; a miss
    fetches its pack and puts every thumbnail in it back in the cache.
    Images with no thumbnail at all get one made on demand.

    Chunks are sealed in 64 KiB segments (format 2; see crypto.py), so a
    read releases each segment as soon as it has arrived and been checked,
    and when the transport takes ranges, a read of part of a chunk fetches
    only the segments it covers. Chunks written before that (format 1) are
    sealed whole and have to arrive whole; a file can hold both kinds.

    Chunks read whole are kept in memory, still encrypted, up to
    blob_cache_bytes (0 turns this off), and so are those fetch_ahead brings.
    Readers that ask for many small ranges of one chunk then fetch it once.

    Format 1 chunks can be rewritten as format 2 (reformat_chunk, and with
    reformat_on_read whenever one is read whole anyway). The new message
    replaces the old one in a single transaction, so readers never see a
    gap; the old message is deleted after the next snapshot has gone up,
    so the snapshot in the channel never points at a deleted message.

    Small files can share a message (pack_max_file > 0, which needs
    pack_dir). Telegram limits messages per minute, not bytes, so many small
    files would otherwise take one message each. A file up to pack_max_file
    is encrypted as usual, kept in pack_dir, and counts as stored at once;
    the waiting files go out together when they fill a chunk, or pack_wait
    seconds after the first of them. A pack's message is deleted with the
    last file in it. Files still in pack_dir after a restart are sent by
    resume_packs, even with packing since turned off."""

    def __init__(self, conn: sqlite3.Connection, transport: Transport,
                 chunk_size: int = CHUNK_SIZE, backup_passphrase: str | None = None,
                 thumb_dir: str | None = None, thumb_cache_bytes: int | None = None,
                 blob_cache_bytes: int = 0, pack_dir: str | None = None,
                 pack_max_file: int = 0, pack_wait: float = 5.0, thumb_pack_wait: float = 60.0,
                 reformat_on_read: bool = False, disk_cache: DiskCache | None = None,
                 snapshot_mark: str | None = None, upload_parallel: int = 2):
        if crypto.sealed_size(2, chunk_size) > transport.max_blob_size:
            raise ValueError("chunk_size too large for this transport")
        self.conn = conn
        self.transport = transport
        self.chunk_size = chunk_size
        #: Chunks of one file being sent at once (see _Sends).
        self.upload_parallel = max(1, upload_parallel)
        self.backup_passphrase = backup_passphrase
        #: File holding the id of the last snapshot stored from this
        #: database. None: no check (tests, and a transport of its own).
        self.snapshot_mark = snapshot_mark
        #: Counts changes not yet in a snapshot; the mark says `unsaved`
        #: while any are, so a restart knows not to restore over them.
        self._unsaved = 0
        self._unsaved_noted = read_snapshot_mark(snapshot_mark)[1]
        #: The last conflict found, for the UI; None once a snapshot is stored.
        self.conflict: SnapshotConflict | None = None
        #: Held while a snapshot is stored, until its id is in the mark: a
        #: check then would see this server's own new snapshot as another's.
        self._snapshotting = asyncio.Lock()
        self.thumb_dir = thumb_dir
        self.thumb_cache_bytes = thumb_cache_bytes
        self._thumb_total = 0
        if thumb_dir:
            os.makedirs(thumb_dir, exist_ok=True)
            self._thumb_total = sum(size for _, size, _ in self._thumb_files())
        #: Called after a change the caller did not ask for (a legacy drive
        #: being upgraded on unlock), so it can be backed up.
        self.on_change: Callable[[], None] = lambda: None
        #: Given a new file's name, what reads its chunks as they pass through on
        #: their way to the transport, or None for nothing.
        self.watch: Callable[[str], Watcher | None] = lambda name: None
        #: Gives a stored file being read whole a reader for what isn't known of
        #: it yet: (name, size, details, whether it wants a thumbnail, and the
        #: photo itself) -> one, or None. While this is unset, reads teach
        #: nothing, hashes included (see study).
        self.watch_stored: Callable[[str, int, dict, bool, bool], Watcher | None] | None = None
        #: Makes previews of videos read whole in the background (see study), if anything does.
        self.live_video: LiveVideos | None = None
        #: Chunks `peek` had to fetch whole, for the rewrite that will want them.
        self._peeked: dict[tuple[str, int], tuple[str, bytes]] = {}
        #: Whether a photo about to be read whole, or stored, is wanted for more
        #: than its details; it is then given to `on_photo` once it is here.
        #: `photo_room` waits until it has room for another: what is
        #: downloaded isn't wasted, though an upload doesn't wait.
        self.wants_photo: Callable[[Drive, str], bool] = lambda drive, node_id: False
        self.on_photo: Callable[[Drive, str, bytes], None] = lambda drive, node_id, photo: None
        self.photo_room: Callable[[], Awaitable[None]] | None = None
        #: Goes up whenever a file or folder is added, renamed, moved, deleted,
        #: or has its details or thumbnail changed, in any drive; what is
        #: built from the tree (the music library) is rebuilt when it moves.
        self.version = 0
        self._kdf_gate = asyncio.Semaphore(2)  # each Argon2id run holds 64 MiB
        self._thumb_fetch_gate = asyncio.Semaphore(3)
        self._thumb_gate = asyncio.Semaphore(2)  # decoding a large image takes a lot of memory
        self._thumb_locks: dict[str, asyncio.Lock] = {}
        self._uploads: dict[str, UploadState] = {}
        self.resumed_uploads = 0   # how many cleanup_incomplete picked up again
        #: Called with each drive opened (by password, recovery key or the vault).
        self.on_drive_opened: list[Callable[[Drive], None]] = []
        self.blob_cache_bytes = blob_cache_bytes
        #: Keyed by (chat id, message id, where the chunk starts in the message).
        self._blobs: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
        self._blob_total = 0
        self._fetches: dict[tuple[str, int, int], _Fetch] = {}
        #: Whole chunks of songs played, on disk and still encrypted; see chunkcache.py.
        self.disk = disk_cache
        self._caching: tuple[str, asyncio.Future] | None = None   # cache_file's file and task
        #: The opening segments of format 2 chunks, fetched ahead for a reader
        #: that will start there (the next songs in a queue), by the same keys.
        #: Kept apart from whole chunks, in a quarter of their room.
        self._heads: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
        self._head_total = 0
        self._head_fetches: dict[tuple[str, int, int], asyncio.Future[bytes]] = {}
        self.reformat_on_read = reformat_on_read
        self._reformat_gate = asyncio.Semaphore(1)   # one chunk rewritten at a time
        self._reformat_turn = asyncio.Semaphore(1)   # chunks read, rewritten in the order they were
        self._reformat_held = 0                      # those waiting with their plaintext in memory
        #: What messages held before they were rewritten, as describe_messages has it.
        self._replaced: OrderedDict[tuple[str, int], dict] = OrderedDict()
        self._reformat_pending: set[tuple] = set()   # (node id, idx) or ("pack", chat, message), queued by reads
        self._background: set[asyncio.Task] = set()
        self.pack_dir = pack_dir
        if pack_dir:
            os.makedirs(pack_dir, exist_ok=True)
        self.pack_max_file = min(pack_max_file, chunk_size) if pack_dir else 0
        self.pack_wait = pack_wait
        self._pack_limit = crypto.sealed_size(2, chunk_size)
        self._pack: list[_Waiting] = []           # waiting to be sent, oldest first
        self._pack_bytes = 0
        self._waiting: dict[str, _Waiting] = {}   # those, and any being sent right now
        self._pack_lock = asyncio.Lock()
        self._pack_timer: asyncio.Task | None = None
        self._pack_drain: asyncio.Task | None = None
        self.thumb_pack_wait = thumb_pack_wait
        self._thumb_pack_limit = min(THUMB_PACK_BYTES, transport.max_blob_size)
        #: Cached thumbnails not in Telegram yet, oldest first: node id -> (generation, bytes).
        #: The generation changes when a thumbnail is replaced, so a pack sent
        #: meanwhile doesn't claim the new one.
        self._thumb_queue: dict[str, tuple[int, int]] = {}
        self._thumb_generation = 0
        self._thumb_send_lock = asyncio.Lock()
        self._thumb_timer: asyncio.Task | None = None
        self._thumb_pack_fetches: dict[tuple[str, int], asyncio.Lock] = {}
        #: The last snapshot stored, for the debug panel: when, how big, how long it took.
        self.last_snapshot: dict | None = None
        self._vector_changes = 0   # counts them, to see whether any came while their backup was sent

    async def _kdf(self, fn, *args):
        async with self._kdf_gate:
            return await asyncio.to_thread(fn, *args)

    # --- vault --------------------------------------------------------------

    def vault_exists(self) -> bool:
        return self.conn.execute("SELECT 1 FROM vault WHERE id = 1").fetchone() is not None

    def _vault_row(self) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM vault WHERE id = 1").fetchone()
        if row is None:
            raise NoVault("tgdrive has not been set up yet")
        return row

    async def setup_vault(self, password: str) -> tuple[crypto.VaultKeys, str]:
        """Returns the unlocked vault and its recovery key. The recovery key is
        not stored anywhere: show it to the user once."""
        if self.vault_exists():
            raise Conflict("tgdrive is already set up")
        vault_key = crypto.new_vault_key()
        salt, params, wrapped = await self._kdf(crypto.wrap_vault_with_password, vault_key, password)
        recovery_key, recovery_wrapped = crypto.wrap_vault_with_recovery(vault_key)
        try:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO vault VALUES (1, ?, ?, ?, ?, ?)",
                    (salt, json.dumps(params), wrapped, recovery_wrapped, int(time.time())),
                )
        except sqlite3.IntegrityError:
            raise Conflict("tgdrive is already set up") from None
        return crypto.VaultKeys(vault_key), recovery_key

    async def unlock_vault(self, password: str) -> crypto.VaultKeys:
        row = self._vault_row()
        vault_key = await self._kdf(
            crypto.unwrap_vault_with_password,
            password, row["kdf_salt"], json.loads(row["kdf_params"]), row["wrapped_key"])
        return crypto.VaultKeys(vault_key)

    def unlock_vault_with_recovery(self, recovery_key: str) -> crypto.VaultKeys:
        row = self._vault_row()
        return crypto.VaultKeys(crypto.unwrap_vault_with_recovery(recovery_key, row["recovery_wrapped_key"]))

    async def set_vault_password(self, vault: crypto.VaultKeys, new_password: str) -> None:
        """Re-wraps the vault key only; no drive is touched."""
        salt, params, wrapped = await self._kdf(crypto.wrap_vault_with_password, vault.vault_key, new_password)
        with self.conn:
            self.conn.execute(
                "UPDATE vault SET kdf_salt = ?, kdf_params = ?, wrapped_key = ? WHERE id = 1",
                (salt, json.dumps(params), wrapped),
            )

    # --- drives -------------------------------------------------------------

    def list_drives(self) -> list[DriveSummary]:
        return [DriveSummary(r["name"], r["mode"] != "open", bool(r["webdav"]))
                for r in self.conn.execute(
                    "SELECT name, mode, EXISTS (SELECT 1 FROM webdav w WHERE w.drive_id = d.id) AS webdav "
                    "FROM drives d ORDER BY name")]

    def drive_info(self, name: str) -> DriveSummary:
        row = self._drive_row(name)
        return DriveSummary(row["name"], row["mode"] != "open", self.webdav_access(name) is not None)

    def _drive_row(self, name: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM drives WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise NotFound(f"no such drive: {name}")
        return row

    async def create_drive(self, vault: crypto.VaultKeys, name: str,
                           password: str | None) -> tuple[Drive, str | None]:
        """Without a password the drive opens with the vault. With one, returns
        the drive's recovery key too: it is not stored, show it to the user once."""
        if self.conn.execute("SELECT 1 FROM drives WHERE name = ?", (name,)).fetchone():
            raise Conflict(f"drive already exists: {name}")
        drive_id = _new_id()
        master = crypto.new_master_key()
        if password is None:
            recovery_key = None
            row = ("open", None, None, vault.wrap_open(drive_id, master), None)
        else:
            salt, params, wrapped = await self._kdf(
                crypto.wrap_with_password, drive_id, master, password, vault)
            recovery_key, recovery_wrapped = crypto.wrap_with_recovery(drive_id, master)
            row = ("password", salt, json.dumps(params), wrapped, recovery_wrapped)
        try:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO drives (id, name, mode, kdf_salt, kdf_params, wrapped_key, "
                    "recovery_wrapped_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (drive_id, name, *row, int(time.time())),
                )
        except sqlite3.IntegrityError:
            raise Conflict(f"drive already exists: {name}") from None
        return Drive(drive_id, name, crypto.DriveKeys(master), password is not None), recovery_key

    def drives_opened_by_vault(self, ids: set[str]) -> list[str]:
        """The names of those of these drives that have no password of their own."""
        return [r["name"] for r in self.conn.execute("SELECT id, name FROM drives WHERE mode = 'open'")
                if r["id"] in ids]

    def open_drive(self, vault: crypto.VaultKeys, name: str) -> Drive:
        """Open a drive that has no password of its own."""
        row = self._drive_row(name)
        if row["mode"] != "open":
            raise StorageError("this drive has a password")
        master = vault.unwrap_open(row["id"], row["wrapped_key"])
        return self._opened(Drive(row["id"], row["name"], crypto.DriveKeys(master), protected=False))

    async def unlock(self, vault: crypto.VaultKeys, name: str, password: str) -> Drive:
        row = self._drive_row(name)
        if row["mode"] == "open":
            raise StorageError("this drive has no password")
        legacy = row["mode"] == "legacy"
        master = await self._kdf(
            crypto.unwrap_with_password,
            row["id"], password, row["kdf_salt"], json.loads(row["kdf_params"]), row["wrapped_key"],
            None if legacy else vault)
        drive = Drive(row["id"], row["name"], crypto.DriveKeys(master))
        if legacy:
            # Made before the vault existed: from now on it also needs the vault.
            await self.set_password(vault, drive, password)
            self.on_change()
        return self._opened(drive)

    def unlock_with_recovery(self, name: str, recovery_key: str) -> Drive:
        row = self._drive_row(name)
        if row["recovery_wrapped_key"] is None:
            raise StorageError("this drive has no password, so it has no recovery key")
        master = crypto.unwrap_with_recovery(row["id"], recovery_key, row["recovery_wrapped_key"])
        return self._opened(Drive(row["id"], row["name"], crypto.DriveKeys(master)))

    def _opened(self, drive: Drive) -> Drive:
        """Tells those watching that a drive's key is at hand: the server's
        own downloads in it carry on from before a restart."""
        for watch in list(self.on_drive_opened):
            try:
                watch(drive)
            except Exception:
                log.warning("after opening drive %s", drive.name, exc_info=True)
        return drive

    async def set_password(self, vault: crypto.VaultKeys, drive: Drive, new_password: str | None) -> str | None:
        """Adds, changes or (with None) removes the drive's password. Only the
        master key is re-wrapped; no file data is touched. Returns a new
        recovery key when a drive without a password gets one."""
        master = drive.keys.master_key
        if new_password is None:
            with self.conn:
                self.conn.execute(
                    "UPDATE drives SET mode = 'open', kdf_salt = NULL, kdf_params = NULL, "
                    "wrapped_key = ?, recovery_wrapped_key = NULL WHERE id = ?",
                    (vault.wrap_open(drive.id, master), drive.id),
                )
            drive.protected = False
            return None
        salt, params, wrapped = await self._kdf(crypto.wrap_with_password, drive.id, master, new_password, vault)
        row = self.conn.execute("SELECT recovery_wrapped_key FROM drives WHERE id = ?", (drive.id,)).fetchone()
        recovery_key, recovery_wrapped = None, row["recovery_wrapped_key"] if row else None
        if recovery_wrapped is None:
            recovery_key, recovery_wrapped = crypto.wrap_with_recovery(drive.id, master)
        with self.conn:
            self.conn.execute(
                "UPDATE drives SET mode = 'password', kdf_salt = ?, kdf_params = ?, wrapped_key = ?, "
                "recovery_wrapped_key = ? WHERE id = ?",
                (salt, json.dumps(params), wrapped, recovery_wrapped, drive.id),
            )
        drive.protected = True
        return recovery_key

    def rename_drive(self, drive: Drive, new_name: str) -> None:
        """Only the label changes: every key is bound to the drive's id."""
        if new_name == drive.name:
            return
        try:
            with self.conn:
                self.conn.execute("UPDATE drives SET name = ? WHERE id = ?", (new_name, drive.id))
        except sqlite3.IntegrityError:
            raise Conflict(f"drive already exists: {new_name}") from None
        drive.name = new_name

    # --- WebDAV access ------------------------------------------------------

    def webdav_access(self, name: str) -> WebDavAccess | None:
        row = self.conn.execute(
            "SELECT w.read_only, w.created_at FROM webdav w JOIN drives d ON d.id = w.drive_id WHERE d.name = ?",
            (name,)).fetchone()
        return WebDavAccess(bool(row["read_only"]), row["created_at"]) if row else None

    def enable_webdav(self, drive: Drive, read_only: bool) -> str:
        """Turns on WebDAV for the drive, or replaces its password. Returns the
        new password: it is not stored, show it to the user once. Anyone with
        it can open this drive without the master password."""
        password, wrapped = crypto.wrap_with_access(drive.id, drive.keys.master_key, read_only)
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO webdav (drive_id, read_only, wrapped_key, created_at) VALUES (?, ?, ?, ?)",
                (drive.id, int(read_only), wrapped, int(time.time())))
        return password

    def disable_webdav(self, name: str) -> None:
        """Needs no key: taking access away is always allowed."""
        row = self._drive_row(name)
        with self.conn:
            self.conn.execute("DELETE FROM webdav WHERE drive_id = ?", (row["id"],))

    def open_webdav(self, name: str, password: str) -> tuple[Drive, bool]:
        """The drive and whether the password is read-only. Raises BadKey for a
        wrong password and NotFound when the drive has no WebDAV access."""
        row = self.conn.execute(
            "SELECT d.id, d.name, d.mode, w.read_only, w.wrapped_key FROM drives d "
            "JOIN webdav w ON w.drive_id = d.id WHERE d.name = ?", (name,)).fetchone()
        if row is None:
            raise NotFound(f"no WebDAV access to: {name}")
        read_only = bool(row["read_only"])
        master = crypto.unwrap_with_access(row["id"], password, read_only, row["wrapped_key"])
        return Drive(row["id"], row["name"], crypto.DriveKeys(master), row["mode"] != "open"), read_only

    def detach_drive(self, drive: Drive) -> list[BlobRef]:
        """Removes the drive from the database; returns its blobs to discard."""
        roots = self.conn.execute(
            "SELECT id FROM nodes WHERE drive_id = ? AND parent_id IS NULL", (drive.id,)).fetchall()
        refs = self._detach([r["id"] for r in roots])
        with self.conn:
            self.conn.execute("DELETE FROM drives WHERE id = ?", (drive.id,))
        return refs

    async def delete_drive(self, drive: Drive) -> None:
        await self.discard(self.detach_drive(drive))

    # --- tree ---------------------------------------------------------------

    def _node(self, drive: Drive, node_id: str) -> sqlite3.Row:
        row = self.conn.execute(
            "SELECT * FROM nodes WHERE id = ? AND drive_id = ?", (node_id, drive.id)).fetchone()
        if row is None:
            raise NotFound("no such file or folder")
        return row

    def _dir(self, drive: Drive, node_id: str | None) -> None:
        if node_id is not None and self._node(drive, node_id)["kind"] != "dir":
            raise StorageError("not a folder")

    def _entry(self, drive: Drive, r: sqlite3.Row, starred: set[str] | None = None) -> Entry:
        """`starred`, the drive's starred ids, saves a query per entry when there are many."""
        star = r["id"] in starred if starred is not None else self.conn.execute(
            "SELECT 1 FROM node_stars WHERE node_id = ?", (r["id"],)).fetchone() is not None
        return self._made_entry(r, drive.keys.decrypt_name(r["id"], r["name_enc"]), star)

    def _made_entry(self, r: sqlite3.Row, name: str, starred: bool) -> Entry:
        """The entry of a node, with what has been made of it."""
        file = r["kind"] == "file"
        thumb, sheet = file and self.has_thumbnail(r["id"]), file and self.has_sheet(r["id"])
        failed = self._unmakeable(r["id"]) if file and not (thumb and sheet) else set()
        return Entry(r["id"], r["kind"], name, r["size"], r["created_at"], thumb, sheet, starred,
                     not thumb and "thumb" in failed, not sheet and "sheet" in failed)

    def stat(self, drive: Drive, node_id: str) -> Entry:
        row = self._node(drive, node_id)
        if row["state"] != "ready":
            raise NotFound("no such file or folder")
        return self._entry(drive, row)

    def list(self, drive: Drive, parent_id: str | None = None) -> list[Entry]:
        self._dir(drive, parent_id)
        rows = self.conn.execute(
            "SELECT * FROM nodes WHERE drive_id = ? AND parent_id IS ? AND state = 'ready' AND trashed_at IS NULL",
            (drive.id, parent_id),
        ).fetchall()
        starred = self._starred_ids(drive)
        return sorted((self._entry(drive, r, starred) for r in rows), key=lambda e: (e.kind != "dir", e.name.lower()))

    def find(self, drive: Drive, parent_id: str | None, name: str) -> Entry | None:
        return next((e for e in self.list(drive, parent_id) if e.name == name), None)

    def walk(self, drive: Drive, node_id: str, prefix: str = "") -> list[tuple[str, Entry]]:
        """The item and, for a folder, everything under it, each with its path
        from `prefix`; folders' paths end in "/" and come before their contents."""
        entry = self.stat(drive, node_id)
        path = prefix + entry.name
        if entry.kind != "dir":
            return [(path, entry)]
        out = [(path + "/", entry)]
        for child in self.list(drive, node_id):
            out += self.walk(drive, child.id, path + "/")
        return out

    def files_under(self, drive: Drive, parent_id: str | None = None) -> list[Entry]:
        """Every file in the folder (or the whole drive) and all its subfolders,
        folder by folder."""
        out: list[Entry] = []
        todo = [parent_id]
        while todo:
            for entry in self.list(drive, todo.pop(0)):
                if entry.kind == "dir":
                    todo.append(entry.id)
                else:
                    out.append(entry)
        return out

    def search(self, drive: Drive, query: str, limit: int = 200,
               parent_id: str | None = None, fuzzy: bool = False,
               folders: bool = False) -> tuple[list[tuple[Entry, list[tuple[str, str]]]], int]:
        """Case-insensitive; every word must appear in the name, or with `fuzzy`
        something close to it (see fuzzy.py), closest first. Looks through
        everything under `parent_id`, at any depth, or the whole drive; with
        `folders`, only at folders, not files. Names
        are encrypted, so this decrypts those it looks through in memory: about
        half a second per 100,000 items. Returns up to `limit` (entry, path)
        pairs, best first, where path is the (id, name) folders above the
        entry, from the top of the drive, and the total number of matches."""
        self._dir(drive, parent_id)
        terms = query.casefold().split()
        if not terms:
            return [], 0
        rows = self.conn.execute(
            "SELECT id, parent_id, kind, name_enc, size, created_at FROM nodes "
            "WHERE drive_id = ? AND state = 'ready' AND trashed_at IS NULL"
            + (" AND kind = 'dir'" if folders else ""), (drive.id,)).fetchall()
        # Down from parent_id (or the top), so what is under a trashed folder is left out.
        children: dict[str | None, list[sqlite3.Row]] = {}
        for r in rows:
            children.setdefault(r["parent_id"], []).append(r)
        rows = list(children.get(parent_id, ()))
        for r in rows:  # grows as it goes, down to the last folder
            rows += children.get(r["id"], ())
        names = {r["id"]: drive.keys.decrypt_name(r["id"], r["name_enc"]) for r in rows}
        parents = {r["id"]: r["parent_id"] for r in rows}
        above = [(e.id, e.name) for e in self.path(drive, parent_id)]
        whole = " ".join(terms)

        close = Fuzzy(query) if fuzzy else None
        costs: dict[str, int] = {}   # of what matches

        def matches(r: sqlite3.Row) -> bool:
            if close is None:
                name = names[r["id"]].casefold()
                return all(t in name for t in terms)
            cost = close.cost(fold(names[r["id"]]))
            if cost is not None:
                costs[r["id"]] = cost
            return cost is not None

        def rank(r: sqlite3.Row) -> tuple:
            name = names[r["id"]].casefold()
            stem = os.path.splitext(name)[0]
            closeness = 0 if whole in (name, stem) else 1 if name.startswith(terms[0]) else 2
            return costs.get(r["id"], 0), closeness, r["kind"] != "dir", name

        hits = sorted((r for r in rows if matches(r)), key=rank)
        results = []
        starred = self._starred_ids(drive)
        for r in hits[:limit]:
            crumbs: list[tuple[str, str]] = []
            parent = r["parent_id"]
            while parent is not None and parent in names:  # stops at parent_id, which isn't among them
                crumbs.append((parent, names[parent]))
                parent = parents[parent]
            entry = self._made_entry(r, names[r["id"]], r["id"] in starred)
            results.append((entry, above + crumbs[::-1]))
        return results, len(hits)

    def path(self, drive: Drive, node_id: str | None) -> list[Entry]:
        """Breadcrumb from the drive root down to node_id."""
        crumbs: list[Entry] = []
        while node_id is not None:
            row = self._node(drive, node_id)
            crumbs.append(self._entry(drive, row))
            node_id = row["parent_id"]
        return crumbs[::-1]

    def _names_in(self, drive: Drive, parent_id: str | None) -> set[str]:
        # In-flight uploads count too, so two uploads can't claim one name.
        # Trashed items don't: their names are free until they are restored.
        rows = self.conn.execute(
            "SELECT id, name_enc FROM nodes WHERE drive_id = ? AND parent_id IS ? AND trashed_at IS NULL",
            (drive.id, parent_id))
        return {drive.keys.decrypt_name(r["id"], r["name_enc"]) for r in rows}

    def free_name(self, drive: Drive, parent_id: str | None, name: str) -> str:
        """`name`, or "name (2).ext" and so on if the folder already has it."""
        return _unused_name(name, self._names_in(drive, parent_id))

    @staticmethod
    def _check_name(name: str) -> None:
        if not name or "/" in name or name in (".", "..") or len(name) > 255:
            raise StorageError("invalid name")

    def _check_target(self, drive: Drive, parent_id: str | None, name: str) -> None:
        self._check_name(name)
        self._dir(drive, parent_id)
        if name in self._names_in(drive, parent_id):
            raise Conflict(f"already exists: {name}")

    def mkdir(self, drive: Drive, parent_id: str | None, name: str, exist_ok: bool = False) -> str:
        """With exist_ok, a folder already of that name is returned instead
        (a file of that name is still a conflict)."""
        if exist_ok:
            self._check_name(name)
            existing = self.find(drive, parent_id, name)
            if existing is not None and existing.kind == "dir":
                return existing.id
        self._check_target(drive, parent_id, name)
        node_id = _new_id()
        with self.conn:
            self.conn.execute(
                "INSERT INTO nodes (id, drive_id, parent_id, kind, name_enc, created_at) "
                "VALUES (?, ?, ?, 'dir', ?, ?)",
                (node_id, drive.id, parent_id, drive.keys.encrypt_name(node_id, name), int(time.time())),
            )
        self.version += 1
        return node_id

    def rename(self, drive: Drive, node_id: str, new_name: str) -> None:
        entry = self.stat(drive, node_id)
        if entry.name == new_name:
            return
        self._check_target(drive, self._node(drive, node_id)["parent_id"], new_name)
        with self.conn:
            self.conn.execute(
                "UPDATE nodes SET name_enc = ? WHERE id = ?",
                (drive.keys.encrypt_name(node_id, new_name), node_id),
            )
        self.version += 1

    def rename_many(self, drive: Drive, renames: list[tuple[str, str]]) -> None:
        """All or nothing. Names are checked as they will be once every rename
        is done, so items can swap or cycle names (a→b, b→a) in one go."""
        wanted = dict(renames)   # the last name given for an id wins
        by_parent: dict[str | None, dict[str, str]] = {}
        for node_id, new_name in wanted.items():
            self._check_name(new_name)
            entry = self.stat(drive, node_id)
            if entry.name != new_name:
                by_parent.setdefault(self._node(drive, node_id)["parent_id"], {})[node_id] = new_name
        for parent_id, group in by_parent.items():
            old = {self.stat(drive, n).name for n in group}
            taken = self._names_in(drive, parent_id) - old
            for new_name in group.values():
                if new_name in taken:
                    raise Conflict(f"already exists: {new_name}")
                taken.add(new_name)
        with self.conn:
            self.conn.executemany(
                "UPDATE nodes SET name_enc = ? WHERE id = ?",
                [(drive.keys.encrypt_name(n, name), n) for group in by_parent.values() for n, name in group.items()])
        self.version += 1

    def relocate(self, drive: Drive, node_id: str, new_parent_id: str | None, new_name: str) -> None:
        """Moves and renames in one step, so the name is only checked where it lands."""
        node = self._node(drive, node_id)
        entry = self.stat(drive, node_id)
        if node["parent_id"] == new_parent_id and entry.name == new_name:
            return
        self._check_name(new_name)
        self._dir(drive, new_parent_id)
        if node_id in {c.id for c in self.path(drive, new_parent_id)}:
            raise StorageError("cannot move a folder into itself")
        taken = self._names_in(drive, new_parent_id)
        if node["parent_id"] == new_parent_id:
            taken.discard(entry.name)   # its own name, about to change
        if new_name in taken:
            raise Conflict(f"already exists: {new_name}")
        with self.conn:
            self.conn.execute(
                "UPDATE nodes SET parent_id = ?, name_enc = ? WHERE id = ?",
                (new_parent_id, drive.keys.encrypt_name(node_id, new_name), node_id))
        self.version += 1

    def move(self, drive: Drive, node_id: str, new_parent_id: str | None) -> None:
        self.move_many(drive, [node_id], new_parent_id)

    def move_many(self, drive: Drive, node_ids: list[str], new_parent_id: str | None) -> None:
        """All or nothing: every item is checked before any of them moves."""
        self._dir(drive, new_parent_id)
        inside = {c.id for c in self.path(drive, new_parent_id)}
        taken = self._names_in(drive, new_parent_id)
        moving: list[str] = []
        for node_id in dict.fromkeys(node_ids):
            entry = self.stat(drive, node_id)
            if self._node(drive, node_id)["parent_id"] == new_parent_id:
                continue
            if node_id in inside:
                raise StorageError("cannot move a folder into itself")
            if entry.name in taken:
                raise Conflict(f"already exists: {entry.name}")
            taken.add(entry.name)
            moving.append(node_id)
        with self.conn:
            self.conn.executemany(
                "UPDATE nodes SET parent_id = ? WHERE id = ?", [(new_parent_id, n) for n in moving])
        self.version += 1

    # --- files --------------------------------------------------------------

    async def upload(self, drive: Drive, parent_id: str | None, name: str,
                     source: AsyncIterator[bytes], real_name: str | None = None) -> str:
        """`real_name` is what the file will be called, when `name` is only for now."""
        self._check_target(drive, parent_id, name)
        node_id = _new_id()
        file_key, wrapped = drive.keys.new_file_key(node_id)
        with self.conn:
            self.conn.execute(
                "INSERT INTO nodes (id, drive_id, parent_id, kind, name_enc, wrapped_key, chunk_size, state, created_at) "
                "VALUES (?, ?, ?, 'file', ?, ?, ?, 'uploading', ?)",
                (node_id, drive.id, parent_id, drive.keys.encrypt_name(node_id, name),
                 wrapped, self.chunk_size, int(time.time())),
            )
        total = 0
        idx = 0
        sends = _Sends(self.upload_parallel)
        watcher = self._watch(drive, node_id, real_name or name)
        hasher = _ContentHash(drive.keys)
        try:
            async for data, final in _rechunk(source, self.chunk_size):
                for _, error in await sends.room():
                    if error is not None:
                        raise error
                if watcher is not None:
                    watcher.feed(total, data, final)
                hasher.feed(total, data)
                sends.start(idx, self._send_chunk(file_key, node_id, idx, final, data))
                total += len(data)
                idx += 1
            for _, error in await sends.settle():
                if error is not None:
                    raise error
            learned = await watcher.result() if watcher is not None else None
            content_hash = await hasher.result(total)
        except BaseException:
            await sends.cancel()
            await self._purge(node_id)
            raise
        self._finish(node_id, total, content_hash)
        self._keep_learned(drive, node_id, learned)
        return node_id

    def _watch(self, drive: Drive, node_id: str, name: str) -> Watcher | None:
        watcher = self.watch(name)
        if watcher is not None:
            watcher.wants_photo = self.wants_photo(drive, node_id)
        return watcher

    def _keep_learned(self, drive: Drive, node_id: str, learned: Learned | None) -> None:
        """Saves what was read from a file just stored. The file is safe by
        now, so a failure here (a full disk) is only logged."""
        if learned is None:
            return
        try:
            if learned.info:
                self.set_info(drive, node_id, learned.info)
            if learned.thumb is not None:
                self._put_thumbnail(self._file_key(drive, node_id), node_id, learned.thumb)
            elif learned.unreadable:
                self.mark_unmakeable(node_id, "thumb")
            if learned.photo is not None:
                self.on_photo(drive, node_id, learned.photo)
        except Exception:
            log.warning("could not save what was read from %s", node_id, exc_info=True)

    async def _send_chunk(self, file_key: bytes, node_id: str, idx: int, final: bool, data: bytes) -> None:
        """_store_chunk, with its failures in the words callers act on:
        Gone when the file was deleted meanwhile, TransportUnavailable
        when Telegram gave up (try again later)."""
        try:
            await self._store_chunk(file_key, node_id, idx, final, data)
        except sqlite3.IntegrityError:
            raise Gone("upload was cancelled") from None   # the node was deleted under us
        except StorageError:
            raise
        except Exception as e:
            log.warning("storing chunk %d of %s failed", idx, node_id, exc_info=True)
            raise TransportUnavailable(f"could not store the file in Telegram: {e}") from e

    async def _store_chunk(self, file_key: bytes, node_id: str, idx: int, final: bool, data: bytes) -> None:
        blob = await asyncio.to_thread(crypto.encrypt_segments, file_key, node_id, idx, final, data)
        if self.pack_max_file and idx == 0 and final and len(data) <= self.pack_max_file:
            await self._wait_for_pack(_Waiting(node_id, len(data), blob))
            return
        with labelled(kind="chunk", node=node_id, idx=idx):
            ref = await self.transport.put(blob)
        # Recorded immediately, so a crash never leaves a blob we can't find.
        with self.conn:
            self.conn.execute(
                "INSERT INTO chunks (node_id, idx, chat_id, message_id, file_id, size, format) "
                "VALUES (?, ?, ?, ?, ?, ?, 2)",
                (node_id, idx, ref.chat_id, ref.message_id, ref.file_id, len(data)),
            )

    def _finish(self, node_id: str, size: int, content_hash: bytes | None = None) -> None:
        with self.conn:
            self.conn.execute("UPDATE nodes SET size = ?, state = 'ready', content_hash = ? WHERE id = ?",
                              (size, content_hash, node_id))
            self.conn.execute("DELETE FROM uploads WHERE node_id = ?", (node_id,))
        self.version += 1

    # --- packs --------------------------------------------------------------

    def _waiting_path(self, node_id: str, fmt: int = 2) -> str:
        return os.path.join(self.pack_dir, node_id + _WAITING_EXT[fmt])

    async def _wait_for_pack(self, item: _Waiting) -> None:
        """Keeps a small file on local disk until it goes out in a pack. It
        counts as stored from here on. A full pack is sent in the background,
        so the upload that filled it doesn't wait for Telegram."""
        backlog = PACK_BACKLOG * self._pack_limit
        if self._pack_bytes > backlog:
            self._drain_packs()
            await asyncio.shield(self._pack_drain)
            if self._pack_bytes > backlog:
                raise TransportUnavailable("small files are waiting for Telegram, which isn't taking them")
        await asyncio.to_thread(_write_durably, self._waiting_path(item.node_id, item.format), item.blob)
        if not self.conn.execute("SELECT 1 FROM nodes WHERE id = ?", (item.node_id,)).fetchone():
            self._unlink_waiting(item.node_id)
            raise sqlite3.IntegrityError("the file was deleted")   # as a chunk row for it would
        self._pack.append(item)
        self._pack_bytes += len(item.blob)
        self._waiting[item.node_id] = item
        if self._pack_bytes > self._pack_limit:
            self._drain_packs()
        self._arm_pack_timer()

    def _drain_packs(self) -> None:
        """Starts sending full packs in the background, if that isn't going already."""
        if self._pack_drain is None or self._pack_drain.done():
            # A context of its own: not the upload's that happened to fill it,
            # whose retries it would report.
            self._pack_drain = asyncio.get_running_loop().create_task(
                self._drain_full_packs(), context=contextvars.Context())

    async def _drain_full_packs(self) -> None:
        try:
            while self._pack_bytes > self._pack_limit:
                await self._send_pack()
        except Exception:
            log.warning("could not send a full pack of small files; will retry", exc_info=True)

    async def _send_pack(self) -> None:
        """Sends the oldest waiting files that fit in one message. When the
        transport gives up, they keep waiting and this raises."""
        async with self._pack_lock:
            take = total = 0
            for item in self._pack:
                if take and total + len(item.blob) > self._pack_limit:
                    break
                take, total = take + 1, total + len(item.blob)
            if not take:
                return
            items = self._pack[:take]
            del self._pack[:take]
            self._pack_bytes -= total
            try:
                with labelled(kind="pack", nodes=[i.node_id for i in items]), prioritized(UPLOAD):
                    ref = await self.transport.put(b"".join(i.blob for i in items))
            except BaseException:
                # Back to the front, less any deleted meanwhile.
                self._pack[:0] = [i for i in items if self._waiting.get(i.node_id) is i]
                self._pack_bytes = sum(len(i.blob) for i in self._pack)
                raise
            rows, offset = [], 0
            for i in items:
                if self._waiting.get(i.node_id) is i:   # not deleted while it was sent
                    rows.append((i.node_id, 0, ref.chat_id, ref.message_id, ref.file_id, i.size,
                                 offset, len(i.blob), i.format))
                offset += len(i.blob)
            if rows:
                with self.conn:
                    self.conn.executemany(
                        "INSERT INTO chunks (node_id, idx, chat_id, message_id, file_id, size, "
                        "pack_offset, pack_length, format) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            for i in items:
                if self._waiting.get(i.node_id) is i:
                    del self._waiting[i.node_id]
                self._unlink_waiting(i.node_id)
            if rows:
                self.on_change()
            else:
                await self.discard([ref])

    async def flush_packs(self) -> None:
        """Sends every file waiting now, however few; not those arriving
        meanwhile. Raises when the transport gives up."""
        due = {i.node_id for i in self._pack}
        while any(i.node_id in due for i in self._pack):
            await self._send_pack()

    def _arm_pack_timer(self) -> None:
        if self._pack_timer is None or self._pack_timer.done():
            self._pack_timer = asyncio.create_task(self._pack_timer_loop())

    async def _pack_timer_loop(self) -> None:
        """Sends a pack that isn't full pack_wait seconds after it started,
        and keeps trying a minute apart while the transport is down."""
        delay = self.pack_wait
        while self._pack:
            await asyncio.sleep(delay)
            try:
                await self.flush_packs()
                delay = self.pack_wait
            except Exception:
                log.warning("could not send %d small file(s); will retry", len(self._pack), exc_info=True)
                delay = max(self.pack_wait, 60.0)

    async def stop_packing(self) -> None:
        """Before shutting down: sends what is waiting. Anything that can't be
        sent stays in pack_dir (or the thumbnail cache) for resume_packs
        (or resume_thumbnails)."""
        for timer in (self._pack_timer, self._thumb_timer, self._pack_drain):
            if timer is not None:
                timer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await timer
        try:
            await self.flush_packs()
        except Exception:
            log.warning("%d small file(s) not sent yet; they go at the next start",
                        len(self._pack), exc_info=True)
        try:
            await self.flush_thumbnails()
        except Exception:
            log.warning("%d thumbnail(s) not sent yet; they go at the next start",
                        len(self._thumb_queue), exc_info=True)

    async def resume_packs(self) -> int:
        """After a restart, queues the files still waiting in pack_dir. Run
        it after cleanup_incomplete, which removes the unfinished ones."""
        if not self.pack_dir:
            return 0
        found = 0
        formats = {ext: fmt for fmt, ext in _WAITING_EXT.items()}
        for name in sorted(os.listdir(self.pack_dir)):
            node_id, ext = os.path.splitext(name)
            row = ext in formats and self.conn.execute(
                f"SELECT size FROM nodes WHERE id = ? AND {db.UNSENT}", (node_id,)).fetchone()
            path = os.path.join(self.pack_dir, name)
            if not row:
                os.remove(path)   # deleted, sent, or a half-written .tmp
                continue
            with open(path, "rb") as f:
                item = _Waiting(node_id, row["size"], f.read(), formats[ext])
            self._pack.append(item)
            self._pack_bytes += len(item.blob)
            self._waiting[node_id] = item
            found += 1
        if found:
            self._arm_pack_timer()
        return found

    def _unwait(self, node_id: str) -> None:
        item = self._waiting.pop(node_id, None)
        if item is None:
            return
        if item in self._pack:   # not being sent right now
            self._pack.remove(item)
            self._pack_bytes -= len(item.blob)
        self._unlink_waiting(node_id)

    def _unlink_waiting(self, node_id: str) -> None:
        for fmt in _WAITING_EXT:
            with contextlib.suppress(FileNotFoundError):
                os.remove(self._waiting_path(node_id, fmt))

    # --- resumable uploads --------------------------------------------------
    #
    # start_upload reserves the name; write_upload takes the file from any
    # offset up to what is already stored, so a client that lost its
    # connection (or got a 503 when Telegram gave up) sends the rest again
    # from upload_state().stored. At most one chunk is ever sent twice.

    def start_upload(self, drive: Drive, parent_id: str | None, name: str, size: int,
                     modified: int | None = None, job: str | None = None) -> str:
        """`job` is the id of the server's own download sending it, if one is."""
        if size < 0:
            raise StorageError("invalid size")
        self._check_target(drive, parent_id, name)
        node_id = _new_id()
        _, wrapped = drive.keys.new_file_key(node_id)
        with self.conn:
            self.conn.execute(
                "INSERT INTO nodes (id, drive_id, parent_id, kind, name_enc, wrapped_key, chunk_size, state, created_at) "
                "VALUES (?, ?, ?, 'file', ?, ?, ?, 'uploading', ?)",
                (node_id, drive.id, parent_id, drive.keys.encrypt_name(node_id, name),
                 wrapped, self.chunk_size, int(time.time())),
            )
            self.conn.execute("INSERT INTO uploads (node_id, size, modified, job) VALUES (?, ?, ?, ?)",
                              (node_id, size, modified, job))
        self._uploads[node_id] = UploadState(size, max(1, -(-size // self.chunk_size)), modified, job=job)
        return node_id

    def find_upload(self, drive: Drive, parent_id: str | None, name: str, size: int,
                    modified: int) -> str | None:
        """An unfinished upload of the same file (name, size and last-modified
        time) to the same folder, for the client to resume instead of starting
        again."""
        rows = self.conn.execute(
            "SELECT id, name_enc FROM nodes WHERE drive_id = ? AND parent_id IS ? AND state = 'uploading'",
            (drive.id, parent_id))
        for r in rows:
            state = self._uploads.get(r["id"])
            if (state is not None and not state.gone and state.job is None
                    and state.size == size and state.modified == modified
                    and drive.keys.decrypt_name(r["id"], r["name_enc"]) == name):
                return r["id"]
        return None

    def unfinished_uploads(self, drive: Drive) -> list[tuple[str, str, list[Entry], UploadState]]:
        """Every upload in the drive not yet complete, oldest first, as
        (id, name, folders above it, state)."""
        rows = self.conn.execute(
            "SELECT id, parent_id, name_enc FROM nodes WHERE drive_id = ? AND state = 'uploading' "
            "ORDER BY created_at", (drive.id,)).fetchall()
        found = []
        for r in rows:
            state = self._uploads.get(r["id"])
            if state is None or state.gone or state.job is not None:
                continue   # a single-request upload, one being purged, or the server's own
            found.append((r["id"], drive.keys.decrypt_name(r["id"], r["name_enc"]),
                          self.path(drive, r["parent_id"]), state))
        return found

    def upload_left(self) -> int:
        """Bytes still to be stored of the uploads being sent right now, the server's own downloads too."""
        return sum(max(0, s.size - s.stored) for s in self._uploads.values() if s.phase != "idle" and not s.gone)

    def upload_state(self, drive: Drive, node_id: str) -> UploadState:
        state = self._uploads.get(node_id)
        if state is None or self._node(drive, node_id)["state"] != "uploading":
            raise NotFound("no such upload")
        return state

    async def write_upload(self, drive: Drive, node_id: str, offset: int,
                           source: AsyncIterator[bytes]) -> bool:
        """`source` is the file from `offset` on. Bytes already stored are
        skipped, so an offset that is behind is fine. Stops at the end of
        `source`: a partial chunk at the end is dropped, to be sent again.
        Up to upload_parallel chunks go to Telegram at once while the next
        is read. Returns whether the file is now complete."""
        state = self.upload_state(drive, node_id)
        # A dropped connection may still be finishing its chunks: wait for it.
        async with state.lock:
            if state.gone:
                raise Gone("upload was cancelled")
            if offset < 0 or offset > state.stored:
                raise Conflict(f"upload has {state.stored} bytes; resume from there")
            node = self._node(drive, node_id)
            file_key = drive.keys.unwrap_file_key(node_id, node["wrapped_key"])
            if not state.watched:
                state.watched = True
                state.watcher = self._watch(drive, node_id, drive.keys.decrypt_name(node_id, node["name_enc"]))
                state.hasher = _ContentHash(drive.keys)
            skip = state.stored - offset
            buf = bytearray()
            sends = _Sends(self.upload_parallel)
            taken = state.next_idx   # the chunk buf starts at
            token = on_wait.set(state.waiting)
            try:
                try:
                    state.phase = "receiving"
                    taken = await self._dispatch(state, sends, file_key, node_id, buf, taken)
                    async for piece in source:
                        state.touched = time.monotonic()
                        if skip:
                            cut = min(skip, len(piece))
                            piece, skip = piece[cut:], skip - cut
                        buf += piece
                        if min(taken * self.chunk_size, state.size) + len(buf) > state.size:
                            raise StorageError("more data than the upload's size")
                        taken = await self._dispatch(state, sends, file_key, node_id, buf, taken)
                except asyncio.CancelledError:
                    await sends.cancel()
                    raise
                except BaseException:
                    # The client went away, or a send failed: the others still
                    # count, so a resume needn't send them again.
                    self._landed(state, await sends.settle(), quiet=True)
                    raise
                state.phase = "storing"
                self._landed(state, await sends.settle())
            finally:
                on_wait.reset(token)
                state.phase, state.wait = "idle", None
                state.touched = time.monotonic()
            if state.next_idx < state.chunks:
                return False
            learned = await state.watcher.result() if state.watcher is not None else None
            content_hash = await state.hasher.result(state.size) if state.hasher is not None else None
            if state.gone:
                raise Gone("upload was cancelled")
            self._finish(node_id, state.size, content_hash)
            self._uploads.pop(node_id, None)
            self._keep_learned(drive, node_id, learned)
            return True

    def _chunk_length(self, state: UploadState, idx: int) -> int:
        return min(self.chunk_size, state.size - idx * self.chunk_size)

    async def _dispatch(self, state: UploadState, sends: _Sends, file_key: bytes, node_id: str,
                        buf: bytearray, taken: int) -> int:
        """Starts storing every whole chunk in buf (and the last one, which
        may be short or empty), from chunk `taken`; returns the chunk buf
        starts at now. Waits for room when `sends` is full."""
        while taken < state.chunks:
            length = self._chunk_length(state, taken)
            if len(buf) < length:
                break
            data = bytes(buf[:length])
            del buf[:length]
            if state.watcher is not None:
                state.watcher.feed(taken * self.chunk_size, data, taken == state.chunks - 1)
            if state.hasher is not None:
                state.hasher.feed(taken * self.chunk_size, data)
            if taken not in state.ahead:   # stored by an earlier try already
                if sends.full:
                    state.phase = "storing"
                self._landed(state, await sends.room())
                state.phase = "receiving"
                sends.start(taken, self._send_chunk(file_key, node_id, taken, taken == state.chunks - 1, data))
            taken += 1
        self._landed(state, sends.collect())
        return taken

    def _landed(self, state: UploadState, ended: list[tuple[int, BaseException | None]],
                quiet: bool = False) -> None:
        """Sends that have ended. Every one stored is recorded first, and
        `stored` moves up past every chunk now stored without a gap; then
        the first failure is raised, unless `quiet` (already on the way out
        for another reason)."""
        failed = None
        for idx, error in ended:
            if error is None:
                state.ahead.add(idx)
                state.wait = None
            elif failed is None:
                failed = error
        while state.next_idx in state.ahead:
            state.ahead.discard(state.next_idx)
            state.stored += self._chunk_length(state, state.next_idx)
            state.next_idx += 1
        if failed is not None and not quiet:
            raise failed

    async def cancel_upload(self, drive: Drive, node_id: str) -> None:
        state = self.upload_state(drive, node_id)
        state.gone = True
        async with state.lock:   # after any write still running has stopped
            await self._purge(node_id)

    async def expire_uploads(self, idle_seconds: float) -> int:
        """Discards uploads nobody has sent to for `idle_seconds`, except
        those of the server's own downloads still kept (see jobs)."""
        now = time.monotonic()
        jobs = {r[0] for r in self.conn.execute("SELECT id FROM jobs")}
        stale = [n for n, s in self._uploads.items()
                 if not s.lock.locked() and now - s.touched > idle_seconds and s.job not in jobs]
        for node_id in stale:
            await self._purge(node_id)
        return len(stale)

    def study(self, drive: Drive, node_id: str, previews: float = 0) -> _Study | None:
        """For anything about to read all of a file: feed it what is read, and
        whatever isn't known of the file yet is learned and saved from it.
        None when there is nothing to learn. download() does this by itself.
        With `previews`, a video without them gets them too, and may hold the
        read up for that many seconds in all; `close` it when the read is over."""
        if self.watch_stored is None:
            return None
        try:
            node = self._node(drive, node_id)
            if node["kind"] != "file" or node["state"] != "ready":
                return None
            hasher = _ContentHash(drive.keys) if node["content_hash"] is None else None
            name = drive.keys.decrypt_name(node_id, node["name_enc"])
            wants_thumb = (self.thumb_dir is not None and "thumb" not in self._unmakeable(node_id)
                           and not self.has_thumbnail(node_id))
            watcher = self.watch_stored(name, node["size"], self.info(drive, node_id), wants_thumb,
                                        self.wants_photo(drive, node_id))
            live = None
            if (previews and self.live_video is not None and not self.has_sheet(node_id)
                    and "sheet" not in self._unmakeable(node_id)):
                live = self.live_video.start(name, node["size"], lambda a, b: self.peek(drive, node_id, a, b), previews,
                                             drive)
        except Exception:   # the read itself matters more
            log.warning("could not look at what is known of %s", node_id, exc_info=True)
            return None
        if hasher is None and watcher is None and live is None:
            return None
        return _Study(self, drive, node_id, node["size"], hasher, watcher, live)

    async def peek(self, drive: Drive, node_id: str, start: int, end: int) -> AsyncIterator[bytes]:
        """Bytes [start, end) for a preview of a file being rewritten. Unlike
        with download(), an old chunk read here isn't rewritten for it, which
        would take it from the rewrite; it is kept for fetch_legacy."""
        size = self._node(drive, node_id)["chunk_size"]
        while start < end:
            idx = start // size
            stop = min(end, (idx + 1) * size)
            row = self._chunk_row(node_id, idx)
            if row is None or row["format"] != 1 or row["pack_offset"] is not None:
                async with contextlib.aclosing(self._download(drive, node_id, start, stop)) as pieces:
                    async for piece in pieces:
                        yield piece
            else:
                fetched = await self.fetch_legacy("chunk", (node_id, idx))
                if fetched is None:
                    raise StorageError("could not read the chunk")
                self._peeked[fetched[0]] = (node_id, fetched[1])
                while len(self._peeked) > PEEKED_KEPT:
                    del self._peeked[next(iter(self._peeked))]
                final = (idx + 1) * size >= self._node(drive, node_id)["size"]
                data = await asyncio.to_thread(
                    crypto.decrypt_chunk, self._file_key(drive, node_id), node_id, idx, final, fetched[1])
                yield data[start - idx * size:stop - idx * size]
            start = stop

    def is_hashed(self, drive: Drive, node_id: str) -> bool:
        return self._node(drive, node_id)["content_hash"] is not None

    def unhashed(self, drive: Drive) -> list[tuple[str, int, bool]]:
        """(id, size, twin) of each file with no content hash, those in the
        trash left out, in upload order (which keeps a pack's files together).
        `twin`: another file in the drive has the same size, so one may be a
        copy of the other; a file with a size of its own can't be."""
        rows = self.conn.execute(
            f"{_LIVE_DIRS}SELECT id, size, content_hash IS NULL AS unhashed FROM nodes WHERE {_LIVE_FILE} "
            "ORDER BY rowid", (drive.id,)).fetchall()
        sizes = Counter(r["size"] for r in rows)
        return [(r["id"], r["size"], sizes[r["size"]] > 1) for r in rows if r["unhashed"]]

    def _copies(self, drive: Drive) -> list[list[sqlite3.Row]]:
        """Files with the same contents as another in the drive, those in the
        trash and empty ones left out: a list of rows for each content, the
        first uploaded first."""
        groups: dict[bytes, list[sqlite3.Row]] = {}
        for r in self.conn.execute(
                f"{_LIVE_DIRS}SELECT * FROM nodes WHERE {_LIVE_FILE} AND size > 0 AND content_hash IN ("
                "SELECT content_hash FROM nodes WHERE drive_id = ?1 AND content_hash IS NOT NULL "
                "GROUP BY content_hash HAVING COUNT(*) > 1) ORDER BY created_at, rowid", (drive.id,)):
            groups.setdefault(r["content_hash"], []).append(r)
        return [rows for rows in groups.values() if len(rows) > 1]

    def _copies_in(self, drive: Drive, inside: set[str | None], elsewhere: bool) -> list[list[sqlite3.Row]]:
        """_copies, only of files in the folders `inside`; with `elsewhere`,
        their copies in the rest of the drive too."""
        out = []
        for rows in self._copies(drive):
            here = [r for r in rows if r["parent_id"] in inside]
            if here and elsewhere:
                out.append(rows)
            elif len(here) > 1:
                out.append(here)
        return out

    def _live_dir(self, drive: Drive, folder: str | None) -> None:
        self._dir(drive, folder)
        if self.in_trash(drive, folder):
            raise NotFound("that folder is in the trash")

    def duplicates(self, drive: Drive, limit: int | None = None, folder: str | None = None,
                   elsewhere: bool = False, offset: int = 0) -> dict:
        """The files there is more than one of, by content hash, in `folder`
        and those in it (None: the whole drive); with `elsewhere`, also those
        in it with a copy anywhere else in the drive. `total` is how
        many different contents that is, `copies` how many files could go with
        one of each kept, and `wasted` their bytes. `groups` has the `limit`
        that waste the most, after the first `offset`: (size, [(entry, the folders it is in)])."""
        self._live_dir(drive, folder)
        groups = self._copies(drive) if folder is None else self._copies_in(
            drive, set(_Tree(self.conn, drive).under(folder)), elsewhere)
        groups.sort(key=lambda rows: -rows[0]["size"] * (len(rows) - 1))
        starred = self._starred_ids(drive)
        paths: dict[str | None, list[Entry]] = {}
        shown = []
        for rows in groups[offset:None if limit is None else offset + limit]:
            files = []
            for r in rows:
                if r["parent_id"] not in paths:
                    paths[r["parent_id"]] = self.path(drive, r["parent_id"])
                files.append((self._entry(drive, r, starred), paths[r["parent_id"]]))
            shown.append((rows[0]["size"], files))
        return {"total": len(groups), "copies": sum(len(rows) - 1 for rows in groups),
                "wasted": sum(rows[0]["size"] * (len(rows) - 1) for rows in groups), "groups": shown}

    def trash_copies(self, drive: Drive, node_ids: list[str]) -> None:
        """Puts copies in the trash, only if each has another copy that stays:
        what was a copy when it was chosen may be the last one by now."""
        going = set(node_ids)
        safe = {r["id"] for rows in self._copies(drive) if any(r["id"] not in going for r in rows) for r in rows}
        for node_id in node_ids:
            if node_id not in safe:
                raise Conflict(f"no other copy of {self.stat(drive, node_id).name} would be left; nothing was moved")
        self.trash(drive, node_ids)

    def folder_pairs(self, drive: Drive, limit: int | None = None, within: str | None = None,
                     elsewhere: bool = False, offset: int = 0) -> dict:
        """Pairs of folders that have files with the same contents, those that
        share the most bytes first. Copies pair the folders they are right in;
        when several folders of the same name in two others pair up (A/disc 1
        with B/disc 1, A/disc 2 with B/disc 2), the two around them are the
        pair instead. `total` counts every pair, `common` the contents left
        out for being in more than PAIR_FOLDERS folders. Of the `limit` pairs
        after the first `offset`, `pairs` has the `size` of what both have and two `folders`:
        `path` (empty for the top of the drive), how many `files` and their
        `size`, how many of them are `copies` of one in the other, and
        `direct` if files in its subfolders don't count, as the other folder
        is in it. `sample` has a few entries of what both have, and each
        folder's of what only it has, those with a thumbnail first. Only
        folders in `within`, or that one itself, are paired; with `elsewhere`,
        only one of the two has to be."""
        self._live_dir(drive, within)
        tree = _Tree(self.conn, drive)
        inside = set(tree.under(within))
        above = functools.cache(tree.above)
        name = functools.cache(lambda f: drive.keys.decrypt_name(f, tree.rows[f]["name_enc"]))

        def pair_of(a: str | None, b: str | None) -> tuple[str | None, str | None]:
            return (a, b) if (a or "") < (b or "") else (b, a)

        shared: Counter[tuple[str | None, str | None]] = Counter()
        common = 0

        def wanted(a: str | None, b: str | None) -> bool:
            return (a in inside or b in inside) if elsewhere else (a in inside and b in inside)

        for rows in self._copies_in(drive, inside, elsewhere):
            folders = {r["parent_id"] for r in rows}
            if len(folders) > PAIR_FOLDERS:
                common += 1
                continue
            for a, b in itertools.combinations(folders, 2):
                if wanted(a, b):
                    shared[pair_of(a, b)] += rows[0]["size"]

        def around(a: str | None, b: str | None) -> tuple[str | None, str | None] | None:
            if a is None or b is None or name(a) != name(b):
                return None
            a, b = tree.rows[a]["parent_id"], tree.rows[b]["parent_id"]
            return None if a in above(b) or b in above(a) or not wanted(a, b) else pair_of(a, b)

        # Deepest first, so a pair made here can be part of one further up.
        levels: dict[int, list[tuple[str | None, str | None]]] = {}
        for a, b in shared:
            levels.setdefault(len(above(a)) + len(above(b)), []).append((a, b))
        for level in range(max(levels, default=0), 0, -1):
            parts: dict[tuple[str | None, str | None], list[tuple[str | None, str | None]]] = {}
            for pair in levels.get(level, ()):
                up = around(*pair)
                if up is not None:
                    parts.setdefault(up, []).append(pair)
            for up, pairs in parts.items():
                if up not in shared:
                    if len(pairs) == 1:
                        continue
                    levels.setdefault(level - 2, []).append(up)
                shared[up] += sum(shared.pop(pair) for pair in pairs)

        starred = self._starred_ids(drive)

        def sample(rows: Iterable[sqlite3.Row]) -> list[Entry]:
            some = [self._entry(drive, r, starred) for r in itertools.islice(rows, PAIR_SAMPLE_FROM)]
            return sorted(some, key=lambda e: not e.thumb)[:PAIR_SAMPLE]

        out = []
        for (a, b), _ in shared.most_common(None if limit is None else offset + limit)[offset:]:
            files = [tree.files(tree.folders(a, b)), tree.files(tree.folders(b, a))]
            contents = [_contents(f) for f in files]
            both = contents[0].keys() & contents[1].keys()
            one_of_each = {r["content_hash"]: r for r in files[0] if r["size"] and r["content_hash"] in both}
            out.append({"size": sum(contents[0][h] for h in both), "sample": sample(one_of_each.values()), "folders": [
                {"path": self.path(drive, folder), "files": len(own), "size": sum(r["size"] for r in own),
                 "copies": sum(r["size"] > 0 and r["content_hash"] in both for r in own), "direct": folder in above(other),
                 "sample": sample(r for r in own if not r["size"] or r["content_hash"] not in both)}
                for folder, other, own in ((a, b, files[0]), (b, a, files[1]))]})
            out[-1]["folders"].sort(key=lambda f: [p.name.casefold() for p in f["path"]])
        return {"total": len(shared), "common": common, "pairs": out}

    def merge_plan(self, drive: Drive, source: str | None, target: str | None, move: bool = True) -> MergePlan:
        """What merging `source` into `target` (None: the top of the drive)
        would do. Files `target` has too, anywhere in it, go to the trash. The
        others move to the same subfolder there, made if it isn't, under a free
        name if theirs is taken; without `move` they stay. Folders left with
        nothing go to the trash whole. A file with no hash, or an empty one,
        is never taken for a copy. If one folder is in the other, only the
        files right in the outer one count as its own."""
        for folder in (source, target):
            self._live_dir(drive, folder)
        if source == target:
            raise StorageError("a folder can't be merged into itself")
        tree = _Tree(self.conn, drive)
        folders = tree.folders(source, target)
        there: dict[bytes, str] = {}
        for r in tree.files(tree.folders(target, source)):
            if r["size"] and r["content_hash"] is not None:
                there.setdefault(r["content_hash"], r["id"])

        def name_of(node_id: str) -> str:
            return drive.keys.decrypt_name(node_id, tree.rows[node_id]["name_enc"])

        prefix = {source: ""}   # each source folder's path in the source
        for f in folders[1:]:
            prefix[f] = f"{prefix[tree.rows[f]['parent_id']]}{name_of(f)}/"
        files = tree.files(folders)
        names = {r["id"]: prefix[r["parent_id"]] + name_of(r["id"]) for r in files}
        # Numbers by their value: "photo 4" before "photo 10".
        files.sort(key=lambda r: [(int(x), "") if x.isdecimal() else (-1, x)
                                  for x in re.split(r"(\d+)", names[r["id"]].casefold())])
        plan = MergePlan([], [], [], [], [], names, {})

        goes_to: dict[str | None, str | None] = {source: target}   # source folder -> its place in the target
        taken: dict[str | None, set[str]] = {}

        def names_there(folder: str | None) -> set[str]:
            if folder not in taken:
                taken[folder] = {name_of(r["id"]) for r in tree.children.get(folder, ())}
            return taken[folder]

        def place(folder: str) -> str | None:
            if folder not in goes_to:
                parent, name = place(tree.rows[folder]["parent_id"]), name_of(folder)
                there_already = next((r["id"] for r in tree.children.get(parent, ()) if r["kind"] == "dir"
                                      and r["id"] != source and name_of(r["id"]) == name), None)
                if there_already is None:
                    name = _unused_name(name, names_there(parent))
                    names_there(parent).add(name)
                    there_already = _new_id()
                    plan.made.append((there_already, parent, name))
                goes_to[folder] = there_already
            return goes_to[folder]

        for r in files:
            if r["size"] and r["content_hash"] in there:
                plan.copies.append(r)
                plan.kept[r["id"]] = there[r["content_hash"]]
            elif not move:
                plan.rest.append(r)
            else:
                folder = place(r["parent_id"])
                name = _unused_name(name_of(r["id"]), names_there(folder))
                names_there(folder).add(name)
                plan.moves.append((r, folder, name))

        # Folders left with nothing (uploads still arriving count as something).
        going = {r["id"] for r in plan.copies} | {r["id"] for r, _, _ in plan.moves}
        empty, emptied = set(), set()
        if source not in tree.above(target):
            for f in reversed(folders):
                inside = [r["id"] for r in tree.children.get(f, ())]
                if all(i in going or i in empty for i in inside):
                    empty.add(f)
                    if any(i in going or i in emptied for i in inside):
                        emptied.add(f)
        plan.trash = [f for f in folders if f in emptied and (f == source or tree.rows[f]["parent_id"] not in emptied)]
        plan.trash += [r["id"] for r in plan.copies if r["parent_id"] not in emptied]
        return plan

    def merge(self, drive: Drive, source: str | None, target: str | None, move: bool = True) -> dict:
        """Merges a folder into another (see merge_plan), all or nothing.
        Returns what undo_merge takes: `trashed` and `made` ids, and where each
        file `moved` was."""
        plan = self.merge_plan(drive, source, target, move)
        now = int(time.time())
        moved = [{"id": r["id"], "parent_id": r["parent_id"], "name": drive.keys.decrypt_name(r["id"], r["name_enc"])}
                 for r, _, _ in plan.moves]
        with self.conn:
            self.conn.executemany(
                "INSERT INTO nodes (id, drive_id, parent_id, kind, name_enc, created_at) VALUES (?, ?, ?, 'dir', ?, ?)",
                [(i, drive.id, parent, drive.keys.encrypt_name(i, name), now) for i, parent, name in plan.made])
            self.conn.executemany(
                "UPDATE nodes SET parent_id = ?, name_enc = ? WHERE id = ?",
                [(folder, r["name_enc"] if name == was["name"] else drive.keys.encrypt_name(r["id"], name), r["id"])
                 for (r, folder, name), was in zip(plan.moves, moved)])
            self.conn.executemany("UPDATE nodes SET trashed_at = ? WHERE id = ?", [(now, i) for i in plan.trash])
        self.version += 1
        return {"trashed": plan.trash, "moved": moved, "made": [i for i, _, _ in plan.made]}

    def undo_merge(self, drive: Drive, trashed: list[str], moved: list[tuple[str, str | None, str]],
                   made: list[str]) -> None:
        """Puts back what merge() did: `moved` is (id, folder, name) for each
        file. Nothing changes if any of it is gone for good. Folders it made
        go if nothing is in them."""
        for node_id in trashed:
            self._node(drive, node_id)
        for node_id, parent_id, name in moved:
            if self._node(drive, node_id)["kind"] != "file":
                raise StorageError("only files are moved by a merge")
            self._check_name(name)
        for parent_id in {p for _, p, _ in moved}:
            self._dir(drive, parent_id)
        for node_id in made:
            self._dir(drive, node_id)
        self.restore(drive, trashed)
        homes = {p: None if self.in_trash(drive, p) else p for p in {p for _, p, _ in moved}}
        taken = {p: self._names_in(drive, p) for p in set(homes.values())}
        with self.conn:
            for node_id, parent_id, name in moved:
                home = homes[parent_id]
                if self._node(drive, node_id)["parent_id"] == home:
                    continue   # back already
                name = _unused_name(name, taken[home])
                taken[home].add(name)
                self.conn.execute("UPDATE nodes SET parent_id = ?, name_enc = ? WHERE id = ?",
                                  (home, drive.keys.encrypt_name(node_id, name), node_id))
            for node_id in reversed(made):
                self.conn.execute(
                    "DELETE FROM nodes WHERE id = ?1 AND NOT EXISTS (SELECT 1 FROM nodes WHERE parent_id = ?1)", (node_id,))
        self.version += 1

    async def download(self, drive: Drive, node_id: str, start: int = 0, end: int | None = None,
                       through: bool = False) -> AsyncIterator[bytes]:
        """Yields the plaintext of bytes [start, end). Only the chunks that
        overlap the range are fetched from the transport, and of a format 2
        chunk only the segments that do (when the transport takes ranges).
        A read of the whole file also learns what isn't known of it yet (see
        study), saved by the time the read is over. `through` says the reader
        wants exactly this range, to its end: it is asked of Telegram in as few
        requests as can be, each having a wait of its own, instead of starting small."""
        whole = start == 0 and end in (None, self._node(drive, node_id)["size"])
        study = self.study(drive, node_id) if whole else None
        async with contextlib.aclosing(self._download(drive, node_id, start, end, through)) as pieces:
            async for piece in pieces:
                if study is not None:
                    await study.take(piece)
                yield piece
        if study is not None:
            await study.saved()

    async def _download(self, drive: Drive, node_id: str, start: int, end: int | None,
                        through: bool = False) -> AsyncIterator[bytes]:
        node = self._node(drive, node_id)
        if node["kind"] != "file" or node["state"] != "ready":
            raise StorageError("not a downloadable file")
        size, cs = node["size"], node["chunk_size"]
        end = size if end is None else end
        if not 0 <= start <= end <= size:
            raise StorageError("invalid range")
        file_key = drive.keys.unwrap_file_key(node_id, node["wrapped_key"])
        count = max(1, -(-size // cs))
        waiting = self._waiting.get(node_id)
        if waiting is None and [r["idx"] for r in self.conn.execute(
                "SELECT idx FROM chunks WHERE node_id = ? ORDER BY idx", (node_id,))] != list(range(count)):
            raise StorageError("chunk map is incomplete")
        if start == end and size > 0:
            return
        if waiting is not None:   # not in Telegram yet
            data = await asyncio.to_thread(
                crypto.open_chunk, waiting.format, file_key, node_id, 0, True, waiting.blob)
            yield data[start:end]
            return
        first = start // cs
        last = max(first, (end - 1) // cs)
        window = _Window(RANGE_WINDOW_MAX if through else RANGE_WINDOW)
        read = 0
        ahead = first   # the last chunk read or fetched ahead
        for idx in range(first, last + 1):
            base = idx * cs
            async with contextlib.aclosing(self._read_chunk(
                    drive, file_key, node_id, idx, idx == count - 1,
                    max(start - base, 0), min(end - base, cs), window)) as pieces:
                async for piece in pieces:
                    yield piece
                    # Counted once the reader is back for more: what it was
                    # handed and never took doesn't mean it is reading on.
                    read += len(piece)
                    if ahead <= idx < last and read >= READ_AHEAD_AFTER:
                        ahead = idx + 1
                        self._read_ahead(node_id, ahead)

    def _chunk_row(self, node_id: str, idx: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM chunks WHERE node_id = ? AND idx = ?", (node_id, idx)).fetchone()

    def _read_ahead(self, node_id: str, idx: int) -> None:
        """Starts fetching chunk `idx` whole into the chunk cache for a reader
        on its way there, if it isn't here or coming already and the cache
        has room for it beside the chunk being read."""
        row = self._chunk_row(node_id, idx)
        if row is None:
            return
        key = (row["chat_id"], row["message_id"], row["pack_offset"] or 0)
        sealed = crypto.sealed_size(row["format"], row["size"])
        if self._has_blob(key) or key in self._fetches or self.blob_cache_bytes < 2 * sealed:
            return
        self._start_fetch(BlobRef(row["chat_id"], row["message_id"], row["file_id"]), key, sealed)

    async def _read_chunk(self, drive: Drive, file_key: bytes, node_id: str, idx: int, final: bool,
                          lo: int, hi: int, window: _Window | None = None) -> AsyncIterator[bytes]:
        """Bytes [lo, hi) of one chunk. Its row is read only now, so a chunk
        rewritten since the download began is read from its new message; and
        if the message goes away mid-read, the read carries on from the new
        one, where it stopped."""
        row = self._chunk_row(node_id, idx)
        if row is None:
            raise StorageError("chunk map is incomplete")
        retried = False
        while True:
            try:
                async with contextlib.aclosing(
                        self._read_chunk_from(drive, file_key, node_id, row, final, lo, hi, window)) as pieces:
                    async for piece in pieces:
                        lo += len(piece)
                        yield piece
                return
            except crypto.BadKey:
                raise
            except Exception:
                fresh = self._chunk_row(node_id, idx)
                if retried or fresh is None or (fresh["chat_id"], fresh["message_id"]) == (row["chat_id"], row["message_id"]):
                    raise
                row, retried = fresh, True

    async def _read_chunk_from(self, drive: Drive, file_key: bytes, node_id: str, row: sqlite3.Row,
                               final: bool, lo: int, hi: int,
                               window: _Window | None = None) -> AsyncIterator[bytes]:
        fmt, idx, packed = row["format"], row["idx"], row["pack_offset"] is not None
        ref = BlobRef(row["chat_id"], row["message_id"], row["file_id"])
        offset = row["pack_offset"] or 0
        length = crypto.sealed_size(fmt, row["size"])
        if fmt == 1:
            # Sealed whole: nothing can go out before all of it is here.
            blob = await self._chunk_blob(ref, offset, length, packed)
            data = await asyncio.to_thread(crypto.decrypt_chunk, file_key, node_id, idx, final, blob)
            if packed:
                self._reformat_pack_soon(drive, (ref.chat_id, ref.message_id))
            else:
                self._reformat_soon(file_key, node_id, row, final, data)
            for at in range(lo, max(hi, lo + 1), PIECE):   # an empty chunk is one empty piece
                yield data[at:min(at + PIECE, hi)]
            return

        seg_size, stride = crypto.SEGMENT_SIZE, crypto.SEGMENT_STRIDE
        segments = crypto.segment_count(row["size"])
        open_segment = crypto.segment_opener(file_key, node_id, idx, final)
        s0 = lo // seg_size
        s1 = max(s0, (hi - 1) // seg_size)
        a, b = s0 * stride, min((s1 + 1) * stride, length)   # those segments, in the chunk
        key = (ref.chat_id, ref.message_id, offset)
        blob = await self._stored_blob(key)
        fetch = None if blob is not None else self._fetches.get(key)
        if blob is None and fetch is None and not self.transport.ranges:
            fetch = self._start_fetch(ref, key, length)   # it comes whole anyway: share it
        keep: list[bytes] | None = None
        if blob is not None:
            source = _just(blob[a:b])
        elif fetch is not None and a <= len(fetch.buf) + FETCH_NEAR:
            source = fetch.read(a, b)   # being fetched, and near enough to wait for
        else:
            head = await self._head(key) if self.transport.ranges else b""
            if a < len(head):
                # Its start was fetched ahead: that goes out at once, the rest streams in behind.
                source = (_just(head[a:b]) if b <= len(head)
                          else _chain(_just(head[a:]), self._windowed(ref, offset + len(head), offset + b, window)))
            else:
                source = self._windowed(ref, offset + a, offset + b, window)
            if a == 0 and b == length and length <= self.blob_cache_bytes:
                keep = []   # the whole chunk is coming anyway: keep it for the next reader

        buf = bytearray()
        seg = s0
        async with contextlib.aclosing(source):
            async for piece in source:
                if keep is not None:
                    keep.append(piece)
                buf += piece
                while seg <= s1:
                    need = min(stride, length - seg * stride)
                    if len(buf) < need:
                        break
                    plain = open_segment(seg, seg == segments - 1, bytes(buf[:need]))
                    del buf[:need]
                    at = seg * seg_size
                    yield plain[max(lo - at, 0):hi - at]
                    seg += 1
        if seg <= s1:
            raise crypto.BadKey("chunk is shorter than recorded")
        if keep is not None:
            self._remember_blob(key, b"".join(keep))

    async def _windowed(self, ref: BlobRef, start: int, end: int,
                        window: _Window | None = None) -> AsyncIterator[bytes]:
        """Bytes [start, end) of the blob, asked of the transport a window at a
        time (see RANGE_WINDOW), the next only once the reader has taken the
        last: a reader that stops early leaves at most one window unread.
        `window` carries the size reached on to the next chunk."""
        if not self.transport.ranges:   # it would fetch the whole blob for every window
            async with contextlib.aclosing(self.transport.stream(ref, start, end)) as pieces:
                async for piece in pieces:
                    yield piece
            return
        pos, size = start, window.size if window is not None else RANGE_WINDOW
        while pos < end:
            stop = min(pos + size, end)
            async with contextlib.aclosing(self.transport.stream(ref, pos, stop)) as pieces:
                async for piece in pieces:
                    pos += len(piece)
                    yield piece
            if pos < stop:
                return   # came back short: the reader finds the chunk shorter than recorded
            size = min(size * 2, RANGE_WINDOW_MAX)
            if window is not None:
                window.size = size

    # --- the chunk cache ------------------------------------------------------
    #
    # Three places a chunk's encrypted bytes can be besides Telegram: whole in
    # memory (_blobs, recently read), whole on disk (self.disk, songs played),
    # and coming in (_fetches, shared by every reader of that chunk, each
    # taking the pieces as they arrive). _heads hold just the opening segments
    # of chunks a reader will start on soon.

    def _cached_blob(self, key: tuple[str, int, int]) -> bytes | None:
        blob = self._blobs.get(key)
        if blob is not None:
            self._blobs.move_to_end(key)
        return blob

    def _has_blob(self, key: tuple[str, int, int]) -> bool:
        return key in self._blobs or (self.disk is not None and key in self.disk)

    async def _stored_blob(self, key: tuple[str, int, int]) -> bytes | None:
        """The whole chunk from memory, else from disk (and then kept in memory
        too, for the seeks that follow)."""
        blob = self._cached_blob(key)
        if blob is None and self.disk is not None and key in self.disk:
            blob = await asyncio.to_thread(self.disk.get, key)
            if blob is not None:
                self._remember_blob(key, blob)
        return blob

    async def _chunk_blob(self, ref: BlobRef, offset: int, length: int, packed: bool) -> bytes:
        """One chunk's encrypted bytes, whole: stored, or fetched once for
        every reader that wants it meanwhile."""
        key = (ref.chat_id, ref.message_id, offset)
        blob = await self._stored_blob(key)
        if blob is not None:
            return blob
        return await self._start_fetch(ref, key, length).whole()

    def _start_fetch(self, ref: BlobRef, key: tuple[str, int, int], length: int, persist: bool = False) -> _Fetch:
        """The chunk's fetch, started if it isn't already. It runs to the end
        whoever stops reading it, and lands in memory (and with `persist`, on
        disk). A head already here is its start."""
        fetch = self._fetches.get(key)
        if fetch is None:
            head = self._heads.get(key, b"")
            fetch = self._fetches[key] = _Fetch(length, head if len(head) <= length else b"")
            fetch.task = asyncio.ensure_future(self._run_fetch(ref, key, fetch))
        fetch.persist |= persist
        return fetch

    async def _run_fetch(self, ref: BlobRef, key: tuple[str, int, int], fetch: _Fetch) -> None:
        try:
            async with contextlib.aclosing(self.transport.stream(
                    ref, key[2] + len(fetch.buf), key[2] + fetch.length)) as pieces:
                async for piece in pieces:
                    fetch.add(piece)
            if len(fetch.buf) != fetch.length:
                raise crypto.BadKey("chunk is shorter than recorded")
            blob = bytes(fetch.buf)
            fetch.finish()
            self._remember_blob(key, blob)
            if fetch.persist and self.disk is not None:
                await asyncio.to_thread(self.disk.put, key, blob)
        except BaseException as e:
            fetch.fail(e)
            if isinstance(e, asyncio.CancelledError):
                raise
        finally:
            if self._fetches.get(key) is fetch:
                del self._fetches[key]

    def fetch_ahead(self, drive: Drive, node_id: str, offset: int, length: int | None = None) -> None:
        """Starts fetching the chunk that holds `offset` into the chunk cache and
        returns at once, for a reader that will want it next. Best effort:
        nothing happens if the cache couldn't hold it and the chunk being
        read meanwhile.

        With `length`, only the segments up to `offset + length` within that
        chunk are fetched, from the chunk's start: enough for a reader to
        begin at once while the rest streams in behind. That takes a
        transport with ranges and a format 2 chunk; otherwise the whole
        chunk is fetched as above."""
        node = self._node(drive, node_id)
        if node["kind"] != "file" or node["state"] != "ready" or node_id in self._waiting:
            return
        cs = node["chunk_size"]
        row = self._chunk_row(node_id, offset // cs)
        if row is None:
            return
        key = (row["chat_id"], row["message_id"], row["pack_offset"] or 0)
        if self._has_blob(key) or key in self._fetches:
            return
        ref = BlobRef(row["chat_id"], row["message_id"], row["file_id"])
        sealed = crypto.sealed_size(row["format"], row["size"])
        if length is not None and row["format"] == 2 and self.transport.ranges:
            want = min(offset % cs + length, row["size"])
            head = min(-(-want // crypto.SEGMENT_SIZE) * crypto.SEGMENT_STRIDE, sealed)
            if head < sealed:
                self._start_head_fetch(ref, key, head)
                return
        if self.blob_cache_bytes < 2 * crypto.sealed_size(2, cs):
            return
        self._start_fetch(ref, key, sealed)

    def cache_file(self, drive: Drive, node_id: str) -> None:
        """Starts bringing the whole file into the cache, chunk by chunk in
        order, onto disk when there is a disk cache: a song once it starts,
        so seeking anywhere in it is quick and it needn't come from Telegram
        again. One file at a time: starting another stops the last (the
        chunk it was on still lands)."""
        node = self._node(drive, node_id)
        if node["kind"] != "file" or node["state"] != "ready" or node_id in self._waiting:
            return
        if self.disk is None and self.blob_cache_bytes < 2 * crypto.sealed_size(2, node["chunk_size"]):
            return
        if self._caching is not None:
            if self._caching[0] == node_id and not self._caching[1].done():
                return
            self._caching[1].cancel()
        self._caching = (node_id, asyncio.ensure_future(self._cache_file(node_id)))

    async def _cache_file(self, node_id: str) -> None:
        rows = self.conn.execute("SELECT * FROM chunks WHERE node_id = ? ORDER BY idx", (node_id,)).fetchall()
        for row in rows:
            key = (row["chat_id"], row["message_id"], row["pack_offset"] or 0)
            if self.disk is not None and key in self.disk:
                continue
            blob = self._cached_blob(key)
            if blob is not None:
                if self.disk is not None:
                    await asyncio.to_thread(self.disk.put, key, blob)
                continue
            ref = BlobRef(row["chat_id"], row["message_id"], row["file_id"])
            fetch = self._start_fetch(ref, key, crypto.sealed_size(row["format"], row["size"]), persist=True)
            try:
                await fetch.whole()
                if fetch.task is not None:
                    # Its bytes are here; wait for its write to disk too, so that
                    # once this is done the file is all on disk. Shielded: the
                    # fetch is shared and lands whoever stops waiting for it.
                    await asyncio.shield(fetch.task)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("could not cache a chunk of %s", node_id, exc_info=True)
                return

    def cached(self, drive: Drive, node_id: str) -> list[tuple[int, int]]:
        """The byte ranges of the file that are here (in memory, on disk, or
        fetched so far), merged: what can be read without waiting."""
        node = self._node(drive, node_id)
        if node["kind"] != "file":
            raise StorageError("not a file")
        size, cs = node["size"], node["chunk_size"]
        if node_id in self._waiting:
            return [(0, size)] if size else []
        out: list[tuple[int, int]] = []
        for row in self.conn.execute("SELECT * FROM chunks WHERE node_id = ? ORDER BY idx", (node_id,)):
            key = (row["chat_id"], row["message_id"], row["pack_offset"] or 0)
            start = row["idx"] * cs
            if self._has_blob(key):
                have = row["size"]
            elif key in self._fetches and row["format"] == 2:
                have = min(len(self._fetches[key].buf) // crypto.SEGMENT_STRIDE * crypto.SEGMENT_SIZE, row["size"])
            elif key in self._heads and row["format"] == 2:
                have = min(len(self._heads[key]) // crypto.SEGMENT_STRIDE * crypto.SEGMENT_SIZE, row["size"])
            else:
                have = 0
            if not have:
                continue
            if out and out[-1][1] == start:
                out[-1] = (out[-1][0], start + have)
            else:
                out.append((start, start + have))
        return out

    def _start_head_fetch(self, ref: BlobRef, key: tuple[str, int, int], length: int) -> None:
        if length > self.blob_cache_bytes // 4 or key in self._head_fetches or len(self._heads.get(key, b"")) >= length:
            return
        fetch = asyncio.ensure_future(self.transport.get_range(ref, key[2], key[2] + length))
        self._head_fetches[key] = fetch

        def done(f: asyncio.Future[bytes]) -> None:
            self._head_fetches.pop(key, None)
            if f.cancelled() or f.exception() is not None or key in self._blobs:
                return
            old = self._heads.pop(key, None)
            self._head_total += len(f.result()) - (len(old) if old else 0)
            self._heads[key] = f.result()
            while self._head_total > self.blob_cache_bytes // 4:
                _, gone = self._heads.popitem(last=False)
                self._head_total -= len(gone)
        fetch.add_done_callback(done)

    async def _head(self, key: tuple[str, int, int]) -> bytes:
        """The chunk's opening segments when they are here or on their way; else b""."""
        head = self._heads.get(key)
        if head is None and key in self._head_fetches:
            try:
                head = await asyncio.shield(self._head_fetches[key])
            except Exception:
                head = None
        if key in self._heads:
            self._heads.move_to_end(key)
        return head or b""

    def _remember_blob(self, key: tuple[str, int, int], blob: bytes) -> None:
        head = self._heads.pop(key, None)   # the whole chunk covers it now
        if head is not None:
            self._head_total -= len(head)
        if len(blob) > self.blob_cache_bytes or key in self._blobs:
            return
        self._blobs[key] = blob
        self._blob_total += len(blob)
        while self._blob_total > self.blob_cache_bytes:
            _, old = self._blobs.popitem(last=False)
            self._blob_total -= len(old)

    def _forget_blobs(self, messages: set[tuple[str, int]]) -> None:
        for key in [k for k in self._blobs if k[:2] in messages]:
            self._blob_total -= len(self._blobs.pop(key))
        for key in [k for k in self._heads if k[:2] in messages]:
            self._head_total -= len(self._heads.pop(key))
        if self.disk is not None:
            self.disk.forget(messages)

    # --- reformatting ---------------------------------------------------------
    #
    # Rewrites format 1 chunks as format 2, one message at a time: a chunk
    # with a message to itself (reformat_chunk), or a whole pack of small
    # files at once (reformat_pack).

    def legacy_count(self, drive: Drive) -> int:
        """Format 1 chunks in the drive that can be rewritten."""
        return self.conn.execute(
            f"SELECT COUNT(*) FROM chunks c JOIN nodes n ON n.id = c.node_id "
            f"WHERE n.drive_id = ? AND n.state = 'ready' AND {_LEGACY}", (drive.id,)).fetchone()[0]

    def _files_in(self, drive: Drive, node_ids: list[str] | None) -> tuple[str, str, tuple]:
        """SQL picking the ready files among `node_ids` and everything under
        those that are folders, or every ready file in the drive: a WITH
        prefix, the FROM part (naming the files `n`), and their parameters.
        Works on ids alone, so no name has to be decrypted."""
        if node_ids is None:
            return "", "FROM nodes n WHERE n.drive_id = ? AND n.kind = 'file' AND n.state = 'ready'", (drive.id,)
        node_ids = list(dict.fromkeys(node_ids))
        for node_id in node_ids:
            self._node(drive, node_id)   # NotFound for one not in this drive
        # drive_id in the step lets it use nodes_by_parent (drive_id, parent_id);
        # on parent_id alone SQLite builds a throwaway index on every run. CROSS
        # JOIN keeps the left side as the outer loop: with no statistics for
        # json_each or sub, SQLite may otherwise scan the whole drive instead.
        return ("WITH RECURSIVE sub(id) AS (SELECT n.id FROM json_each(?) j CROSS JOIN nodes n "
                "ON n.id = j.value AND n.drive_id = ? "
                "UNION SELECT c.id FROM sub CROSS JOIN nodes c ON c.drive_id = ? AND c.parent_id = sub.id "
                "WHERE c.trashed_at IS NULL) ",
                "FROM sub CROSS JOIN nodes n ON n.id = sub.id "
                "WHERE n.kind = 'file' AND n.state = 'ready'",
                (json.dumps(node_ids), drive.id, drive.id))

    def tree_size(self, drive: Drive, node_ids: list[str]) -> dict:
        """The given files and folders and everything under the folders, at
        any depth: how many `files` (ready ones) and `folders` that is, and
        the files' `size` in bytes. Reads only the database; no name is
        decrypted."""
        node_ids = list(dict.fromkeys(node_ids))
        for node_id in node_ids:
            self._node(drive, node_id)   # NotFound for one not in this drive
        r = self.conn.execute(
            """
            WITH RECURSIVE sub(id, kind, size, state) AS (
                SELECT n.id, n.kind, n.size, n.state FROM json_each(?) j
                CROSS JOIN nodes n ON n.id = j.value AND n.drive_id = ?
                UNION
                SELECT c.id, c.kind, c.size, c.state FROM sub
                CROSS JOIN nodes c ON c.drive_id = ? AND c.parent_id = sub.id
                WHERE sub.kind = 'dir' AND c.trashed_at IS NULL
            )
            SELECT COUNT(*) FILTER (WHERE kind = 'file' AND state = 'ready') AS files,
                   COUNT(*) FILTER (WHERE kind = 'dir') AS folders,
                   COALESCE(SUM(size) FILTER (WHERE kind = 'file' AND state = 'ready'), 0) AS size
            FROM sub
            """,
            (json.dumps(node_ids), drive.id, drive.id)).fetchone()
        return {"files": r["files"], "folders": r["folders"], "size": r["size"]}

    def legacy_chunks(self, drive: Drive, node_ids: list[str] | None = None) -> list[tuple[str, int]]:
        """(node id, idx) of the format 1 chunks with a message to themselves
        in the given files and everything under the given folders, or the
        whole drive, file by file in upload order. See legacy_packs for the rest."""
        prefix, files, params = self._files_in(drive, node_ids)
        rows = self.conn.execute(
            f"{prefix}SELECT c.node_id, c.idx FROM chunks c JOIN nodes o ON o.id = c.node_id "
            f"WHERE c.node_id IN (SELECT n.id {files}) AND {_LEGACY_ALONE} ORDER BY o.rowid, c.idx",
            params).fetchall()
        return [(r["node_id"], r["idx"]) for r in rows]

    def _packs(self, size: int) -> bool:
        """Whether a file of this size shares its message with others."""
        return 0 < self.pack_max_file and size <= self.pack_max_file

    def legacy_small(self, drive: Drive, node_ids: list[str] | None = None) -> list[list[str]]:
        """The small files (up to pack_max_file) among legacy_chunks, in groups
        that fit one message together: what reformat_small takes. Files of a
        folder are kept together. Empty when small files aren't packed."""
        if not self.pack_max_file:
            return []
        prefix, files, params = self._files_in(drive, node_ids)
        rows = self.conn.execute(
            f"{prefix}SELECT o.id, o.parent_id, c.size FROM chunks c JOIN nodes o ON o.id = c.node_id "
            f"WHERE c.node_id IN (SELECT n.id {files}) AND {_LEGACY_ALONE} AND o.size <= {int(self.pack_max_file)} "
            f"AND o.size <= o.chunk_size ORDER BY o.rowid", params).fetchall()
        folders: dict[str | None, list[sqlite3.Row]] = {}
        for r in rows:
            folders.setdefault(r["parent_id"], []).append(r)
        groups: list[list[str]] = []
        total = 0
        for r in (r for folder in folders.values() for r in folder):
            sealed = crypto.sealed_size(2, r["size"])
            if not groups or total + sealed > self._pack_limit or len(groups[-1]) >= COMBINE_FILES:
                groups.append([])
                total = 0
            groups[-1].append(r["id"])
            total += sealed
        return groups

    def legacy_packs(self, drive: Drive, node_ids: list[str] | None = None) -> list[tuple[str, int]]:
        """(chat id, message id) of the packs holding a format 1 chunk of the
        given files (folders' contents included), or of any file in the drive."""
        prefix, files, params = self._files_in(drive, node_ids)
        rows = self.conn.execute(
            f"{prefix}SELECT c.chat_id, c.message_id FROM chunks c JOIN nodes o ON o.id = c.node_id "
            f"WHERE c.node_id IN (SELECT n.id {files}) AND c.format = 1 AND c.pack_offset IS NOT NULL "
            f"GROUP BY c.chat_id, c.message_id ORDER BY MIN(o.rowid)", params).fetchall()
        return [(r["chat_id"], r["message_id"]) for r in rows]

    def pack_keys(self, drive: Drive, pack: tuple[str, int]) -> tuple[dict[str, bytes], int]:
        """The file keys of the pack's files in this drive, and how many of
        those are format 1: what reformat_pack can rewrite with this drive
        open. Files of other drives in the pack stay as they are until theirs is."""
        keys: dict[str, bytes] = {}
        legacy = 0
        for r in self.conn.execute(
                "SELECT c.node_id, c.format, n.wrapped_key FROM chunks c JOIN nodes n ON n.id = c.node_id "
                "WHERE c.chat_id = ? AND c.message_id = ? AND n.drive_id = ? AND n.state = 'ready'",
                (*pack, drive.id)):
            keys[r["node_id"]] = drive.keys.unwrap_file_key(r["node_id"], r["wrapped_key"])
            legacy += r["format"] == 1
        return keys, legacy

    def chunk_totals(self, drive: Drive, node_ids: list[str] | None = None) -> dict:
        """chunk_formats summed over the given files and everything under the
        given folders (or the whole drive), with how many files that is.
        Also how the files sit in Telegram: `messages`, how many messages
        their chunks are in (a pack counts once), `packed`, how many files
        share a message with others, and `waiting`, how many are still on
        local disk waiting for their pack to be sent."""
        prefix, files, params = self._files_in(drive, node_ids)
        rows = self.conn.execute(
            f"{prefix}SELECT n.id, "
            f"(SELECT COUNT(*) FROM chunks c WHERE c.node_id = n.id) AS chunks, "
            f"(SELECT COUNT(*) FROM chunks c WHERE c.node_id = n.id AND {_LEGACY}) AS legacy, "
            f"EXISTS (SELECT 1 FROM chunks c WHERE c.node_id = n.id AND c.pack_offset IS NOT NULL) AS packed "
            f"{files}", params).fetchall()
        messages = self.conn.execute(
            f"{prefix}SELECT COUNT(*) FROM (SELECT DISTINCT c.chat_id, c.message_id FROM chunks c "
            f"WHERE c.node_id IN (SELECT n.id {files}))", params).fetchone()[0]
        total = {"files": len(rows), "chunks": 0, "legacy": 0, "messages": messages, "packed": 0, "waiting": 0}
        for r in rows:
            if r["chunks"] == 0:   # still on local disk, waiting for its pack
                waiting = self._waiting.get(r["id"])
                total["chunks"] += 1
                total["legacy"] += int(waiting is not None and waiting.format == 1)
                total["waiting"] += 1
                continue
            total["chunks"] += r["chunks"]
            total["legacy"] += r["legacy"]
            total["packed"] += r["packed"]
        return total

    def chunk_formats(self, drive: Drive, node_id: str) -> dict:
        """How a file's chunks are stored: how many there are, how many of
        them are still in format 1, how many Telegram messages hold them,
        whether it is in a pack or waiting for one, and `shared`, how many
        other files (of any drive) its pack holds."""
        entry = self.stat(drive, node_id)
        if entry.kind != "file":
            raise StorageError("not a file")
        total = self.chunk_totals(drive, [node_id])
        shared = self.conn.execute(
            "SELECT COUNT(DISTINCT o.node_id) FROM chunks c JOIN chunks o "
            "ON o.chat_id = c.chat_id AND o.message_id = c.message_id "
            "WHERE c.node_id = ? AND c.pack_offset IS NOT NULL AND o.node_id != ?",
            (node_id, node_id)).fetchone()[0]
        return {"chunks": total["chunks"], "legacy": total["legacy"], "messages": total["messages"],
                "packed": total["packed"] == 1, "waiting": total["waiting"] == 1, "shared": shared}

    def chunk_messages(self, drive: Drive, node_ids: list[str] | None) -> tuple[list[str], set[tuple[str, int]]]:
        """The files among and under the given items (or the whole drive), and the Telegram
        messages their chunks are in (a pack once). Reads only the database."""
        prefix, files, params = self._files_in(drive, node_ids)
        ids = [r[0] for r in self.conn.execute(f"{prefix}SELECT n.id {files}", params)]
        messages = {(str(r[0]), int(r[1])) for r in self.conn.execute(
            f"{prefix}SELECT DISTINCT c.chat_id, c.message_id FROM chunks c "
            f"WHERE c.node_id IN (SELECT n.id {files})", params)}
        return ids, messages

    def debug_details(self, drive: Drive, node_id: str) -> dict:
        """Everything the server knows about a node, for TGDRIVE_DEBUG: its
        row, details, every chunk and where it is in Telegram and the caches,
        its thumbnail and preview sheets. Reads only the database and what is
        in memory or on local disk; nothing is fetched from Telegram."""
        row = self._node(drive, node_id)
        entry = self._entry(drive, row)
        node = {
            "id": row["id"], "kind": row["kind"], "name": entry.name, "parent_id": row["parent_id"],
            "size": row["size"], "chunk_size": row["chunk_size"], "state": row["state"],
            "created_at": row["created_at"],
            "wrapped_key_bytes": len(row["wrapped_key"]) if row["wrapped_key"] else None,
            "name_enc_bytes": len(row["name_enc"]),
            "info_enc_bytes": len(row["info_enc"]) if row["info_enc"] else None,
        }
        out: dict = {"node": node, "path": [{"id": e.id, "name": e.name} for e in self.path(drive, row["parent_id"])]}
        if row["kind"] == "dir":
            out["children"] = self.conn.execute(
                "SELECT COUNT(*) FROM nodes WHERE parent_id = ?", (node_id,)).fetchone()[0]
            return out
        try:
            out["info"] = self.info(drive, node_id)
        except Exception as e:   # a debug page should still show the rest
            out["info_error"] = repr(e)
        chunks = []
        for c in self.conn.execute("SELECT * FROM chunks WHERE node_id = ? ORDER BY idx", (node_id,)):
            key = (c["chat_id"], c["message_id"], c["pack_offset"] or 0)
            others = self.conn.execute(
                "SELECT COUNT(DISTINCT node_id) FROM chunks WHERE chat_id = ? AND message_id = ? AND node_id != ?",
                (c["chat_id"], c["message_id"], node_id)).fetchone()[0]
            chunks.append({
                "idx": c["idx"], "format": c["format"], "size": c["size"],
                "sealed_size": crypto.sealed_size(c["format"], c["size"]),
                "chat_id": c["chat_id"], "message_id": c["message_id"], "file_id": c["file_id"],
                "pack_offset": c["pack_offset"], "pack_length": c["pack_length"], "message_shared_with": others,
                "in_memory": key in self._blobs, "on_disk": self.disk is not None and key in self.disk,
                "fetching": key in self._fetches, "head_bytes": len(self._heads.get(key, b"")),
                "reformat_queued": (node_id, c["idx"]) in self._reformat_pending,
            })
        out["chunks"] = chunks
        out["formats"] = self.chunk_formats(drive, node_id) if row["state"] == "ready" else None
        waiting = self._waiting.get(node_id)
        out["waiting"] = None if waiting is None else {
            "format": waiting.format, "size": waiting.size, "sealed_size": len(waiting.blob),
            "path": self._waiting_path(node_id, waiting.format), "in_current_pack": waiting in self._pack,
        }
        out["cached_ranges"] = self.cached(drive, node_id)
        out["upload"] = node_id in self._uploads

        def slot_state(slot: str, r: sqlite3.Row | None) -> dict:
            path = self._slot_path(slot)
            local = path is not None and os.path.exists(path)
            return {
                "telegram": None if r is None else {
                    "chat_id": r["chat_id"], "message_id": r["message_id"], "file_id": r["file_id"],
                    "pack_offset": r["pack_offset"], "pack_length": r["pack_length"],
                },
                "cached": local, "cached_bytes": os.path.getsize(path) if local else None,
                "queued": slot in self._thumb_queue,
            }

        out["thumbnail"] = slot_state(node_id, self.conn.execute(
            "SELECT * FROM thumbs WHERE node_id = ?", (node_id,)).fetchone())
        out["thumbnail"]["failed"] = "thumb" in self._unmakeable(node_id)
        sheets = {}
        for r in self.conn.execute("SELECT * FROM sheets WHERE node_id = ? ORDER BY level, part", (node_id,)):
            sheets[(r["level"], r["part"])] = r
        prefix = f"{node_id}.s"
        for slot in self._thumb_queue:
            if slot.startswith(prefix):
                level, part = slot[len(prefix):].split(".")
                sheets.setdefault((int(level), int(part)), None)
        out["sheets"] = [
            {"level": level, "part": part, **slot_state(self._sheet_slot(node_id, level, part), r)}
            for (level, part), r in sorted(sheets.items())
        ]
        return out

    def waiting_to_send(self) -> dict:
        """What waits on this server's disk for Telegram: small files for
        their pack (`sending`: in a pack going out now), and thumbnails."""
        return {"files": len(self._waiting), "bytes": sum(len(i.blob) for i in self._waiting.values()),
                "sending": len(self._waiting) - len(self._pack), "thumbs": len(self._thumb_queue)}

    def drive_names(self) -> dict[str, str]:
        """Every drive's name, by id."""
        return {r["id"]: r["name"] for r in self.conn.execute("SELECT id, name FROM drives")}

    def debug_stats(self) -> dict:
        """What is in memory and waiting right now, for the debug panel. Reads
        nothing from Telegram, and of the database only counts."""
        now = time.monotonic()
        disk = self.disk
        caching = self._caching[0] if self._caching is not None and not self._caching[1].done() else None
        return {
            "chunk_size": self.chunk_size,
            "max_blob": self.transport.max_blob_size,
            "memory_cache": {"chunks": len(self._blobs), "bytes": self._blob_total, "limit": self.blob_cache_bytes,
                             "heads": len(self._heads), "head_bytes": self._head_total},
            "disk_cache": None if disk is None else {"chunks": len(disk._files), "bytes": disk.total,
                                                     "limit": disk.limit},
            "thumb_cache": {"bytes": self._thumb_total, "limit": self.thumb_cache_bytes,
                            "waiting": len(self._thumb_queue)},
            "fetching": len(self._fetches) + len(self._head_fetches),
            "caching_file": caching,
            "pack": {"files": len(self._pack), "bytes": self._pack_bytes, "limit": self._pack_limit,
                     "sending": len(self._waiting) - len(self._pack)},
            "background": len(self._background),
            "reformat_queued": len(self._reformat_pending),
            "retired": self.retired_count(),
            "unsaved": self._unsaved,
            "conflict": self.conflict is not None,
            "snapshot": self.last_snapshot,
            "vectors": self.vector_backup_stats(),
            "uploads": [{"id": node_id, "size": st.size, "stored": st.stored, "chunk": st.next_idx,
                         "chunks": st.chunks, "ahead": len(st.ahead), "phase": st.phase, "idle": now - st.touched,
                         "wait": None if st.wait is None else {"reason": st.wait.reason, "retry_in": st.retry_in,
                                                               "attempt": st.wait.attempt,
                                                               "attempts": st.wait.attempts}}
                        for node_id, st in self._uploads.items() if not st.gone],
        }

    def describe_messages(self, messages: set[tuple[str, int]]) -> dict[tuple[str, int], dict]:
        """What each Telegram message holds: file chunks (node id, idx), or
        thumbnails and preview sheets. Uses the by-message indexes."""
        out: dict[tuple[str, int], dict] = {}
        for chat_id, message_id in messages:
            chunks = self.conn.execute(
                "SELECT node_id, idx FROM chunks WHERE chat_id = ? AND message_id = ? LIMIT 50",
                (str(chat_id), message_id)).fetchall()
            if chunks:
                out[(chat_id, message_id)] = {"kind": "pack" if len(chunks) > 1 else "chunk",
                                              "nodes": [r["node_id"] for r in chunks], "idx": chunks[0]["idx"]}
                continue
            thumbs = self.conn.execute(
                "SELECT (SELECT COUNT(*) FROM thumbs WHERE chat_id = ?1 AND message_id = ?2) + "
                "(SELECT COUNT(*) FROM sheets WHERE chat_id = ?1 AND message_id = ?2)",
                (str(chat_id), message_id)).fetchone()[0]
            if thumbs:
                out[(chat_id, message_id)] = {"kind": "thumbnails", "count": thumbs}
            elif (str(chat_id), message_id) in self._replaced:   # rewritten since it was read
                out[(chat_id, message_id)] = self._replaced[(str(chat_id), message_id)]
        return out

    def describe_nodes(self, drives: list[Drive], node_ids: set[str]) -> dict[str, dict]:
        """Names of the given files, where their drive is among `drives` (the
        ones unlocked); the rest by id only."""
        by_id = {d.id: d for d in drives}
        out: dict[str, dict] = {}
        ids = list(node_ids)
        for i in range(0, len(ids), 500):
            batch = ids[i:i + 500]
            rows = self.conn.execute(
                f"SELECT id, drive_id, name_enc, size FROM nodes WHERE id IN ({','.join('?' * len(batch))})", batch)
            for r in rows:
                drive = by_id.get(r["drive_id"])
                name = None
                if drive is not None:
                    with contextlib.suppress(Exception):
                        name = drive.keys.decrypt_name(r["id"], r["name_enc"])
                out[r["id"]] = {"name": name, "drive": drive.name if drive else None, "size": r["size"]}
        return out

    def file_key(self, drive: Drive, node_id: str) -> bytes:
        return self._file_key(drive, node_id)

    async def fetch_legacy(self, kind: str, ref: tuple) -> tuple[tuple[str, int], bytes] | None:
        """Downloads what reformat_chunk (kind 'chunk', ref (node id, idx)) or
        reformat_pack (kind 'pack', ref (chat id, message id)) will need, so
        that can happen while the one before is being sent. Returns the message
        it came from, which they check, and its bytes; None when there is
        nothing to fetch or it failed (they then fetch it themselves)."""
        try:
            if kind == "chunk":
                row = self._chunk_row(*ref)
                if row is None or row["format"] != 1 or row["pack_offset"] is not None:
                    return None
            else:
                row = self.conn.execute(
                    "SELECT chat_id, message_id, file_id FROM chunks WHERE chat_id = ? AND message_id = ? LIMIT 1",
                    ref).fetchone()
                if row is None:
                    return None
            blob_ref = BlobRef(row["chat_id"], row["message_id"], row["file_id"])
            blob = self._cached_blob((blob_ref.chat_id, blob_ref.message_id, 0)) if kind == "chunk" else None
            if blob is None and (blob_ref.chat_id, blob_ref.message_id) in self._peeked:
                blob = self._peeked[blob_ref.chat_id, blob_ref.message_id][1]
            if blob is None:
                blob = await self.transport.get(blob_ref)
            return (row["chat_id"], row["message_id"]), blob
        except Exception:
            log.debug("could not fetch %s %s ahead", kind, ref, exc_info=True)
            return None

    async def fetch_small(self, node_ids: tuple[str, ...]) -> dict[tuple[str, int], bytes]:
        """fetch_legacy for reformat_small: the files' messages, by where they
        came from. Any that failed are missing."""
        gate = asyncio.Semaphore(COMBINE_FETCHES)

        async def fetch(node_id: str):
            async with gate:
                return await self.fetch_legacy("chunk", (node_id, 0))
        return dict(got for got in await asyncio.gather(*map(fetch, node_ids)) if got is not None)

    async def reformat_small(self, keys: dict[str, bytes],
                             fetched: dict[tuple[str, int], bytes] | None = None,
                             drive: Drive | None = None) -> tuple[int, int]:
        """Rewrites small format 1 files that each have a message to themselves
        (a group from legacy_small, with their keys) as format 2, together in
        one new message: a pack, as if they were uploaded now. They move to it
        in one transaction, and their old messages are retired. Returns
        (rewritten, failed): failed ones didn't pass their integrity check and
        stay where they are. Those deleted or rewritten meanwhile are neither.
        `fetched` is what fetch_small returned. With `drive`, whose files they
        are, they are studied too."""
        fetched = fetched or {}
        async with self._reformat_gate:
            plan: list[tuple[sqlite3.Row, int]] = []   # the row as read, its new offset
            parts: list[bytes] = []
            offset = failed = 0
            for node_id, key in keys.items():
                row = self._chunk_row(node_id, 0)
                if row is None or row["format"] != 1 or row["pack_offset"] is not None:
                    continue
                message = (row["chat_id"], row["message_id"])
                blob = fetched.pop(message, None) or self._cached_blob((*message, 0))
                if blob is None:
                    try:
                        blob = await self.transport.get(BlobRef(*message, row["file_id"]))
                    except Exception:
                        if self._chunk_row(node_id, 0) is None:
                            continue   # deleted just now, and its message with it
                        raise
                try:
                    data = await asyncio.to_thread(crypto.decrypt_chunk, key, node_id, 0, True, blob)
                except crypto.BadKey:
                    log.error("file %s failed its integrity check; left as it is", node_id)
                    failed += 1
                    continue
                study = self.study(drive, node_id, PATIENCE_REWRITE) if drive is not None else None
                if study is not None:
                    await study.feed(0, data, True)
                sealed = await asyncio.to_thread(crypto.encrypt_segments, key, node_id, 0, True, data)
                plan.append((row, offset))
                parts.append(sealed)
                offset += len(sealed)
            if not plan:
                return 0, failed
            with labelled(kind="combine", nodes=[r["node_id"] for r, _ in plan]), prioritized(BACKGROUND):
                ref = await self.transport.put(b"".join(parts))
            moved: list[tuple[sqlite3.Row, int, bytes]] = []
            with self.conn:
                for (r, at), sealed in zip(plan, parts):
                    old = (r["chat_id"], r["message_id"])
                    if self.conn.execute(
                            "UPDATE chunks SET chat_id = ?, message_id = ?, file_id = ?, pack_offset = ?, "
                            "pack_length = ?, format = 2 WHERE node_id = ? AND idx = 0 AND chat_id = ? "
                            "AND message_id = ? AND format = 1 AND pack_offset IS NULL",
                            (ref.chat_id, ref.message_id, ref.file_id, at, len(sealed),
                             r["node_id"], *old)).rowcount != 1:
                        continue   # deleted while it was sent
                    moved.append((r, at, sealed))
                    if self._message_unused(old):
                        self.conn.execute("INSERT INTO retired (chat_id, message_id, file_id) VALUES (?, ?, ?)",
                                          (*old, r["file_id"]))
            if not moved:
                await self.discard([ref])
                return 0, failed
            cached = [(at, sealed) for r, at, sealed in moved if (r["chat_id"], r["message_id"], 0) in self._blobs]
            for r, _, _ in moved:
                self._note_replaced((r["chat_id"], r["message_id"]),
                                    {"kind": "chunk", "nodes": [r["node_id"]], "idx": 0})
            self._forget_blobs({(r["chat_id"], r["message_id"]) for r, _, _ in moved})
            for at, sealed in cached:
                self._remember_blob((ref.chat_id, ref.message_id, at), sealed)
            self.on_change()
            return len(moved), failed

    async def reformat_chunk(self, file_key: bytes, node_id: str, idx: int,
                             fetched: tuple[tuple[str, int], bytes] | None = None,
                             study: _Study | None = None) -> bool:
        """Rewrites one format 1 chunk as format 2. False when there was
        nothing to do: the chunk is gone, already rewritten, or in a pack.
        `fetched` is what fetch_legacy returned, used if it's still the right message.
        `study` is the file's, for a caller rewriting all its chunks in order."""
        row = self._chunk_row(node_id, idx)
        if row is None or row["format"] != 1 or row["pack_offset"] is not None:
            return False
        node = self.conn.execute("SELECT size, chunk_size FROM nodes WHERE id = ?", (node_id,)).fetchone()
        if node is None:
            return False
        final = idx == max(1, -(-node["size"] // node["chunk_size"])) - 1
        ref = BlobRef(row["chat_id"], row["message_id"], row["file_id"])
        # Not through the chunk cache: a drive's worth would push out what people are reading.
        if fetched is not None and fetched[0] == (ref.chat_id, ref.message_id):
            blob = fetched[1]
        else:
            blob = self._cached_blob((ref.chat_id, ref.message_id, 0))
            if blob is None:
                blob = await self.transport.get(ref)
        data = await asyncio.to_thread(crypto.decrypt_chunk, file_key, node_id, idx, final, blob)
        if study is not None:
            await study.feed(idx * node["chunk_size"], data, final)
        return await self._replace_chunk(file_key, node_id, row, final, data)

    def _reformat_soon(self, file_key: bytes, node_id: str, row: sqlite3.Row, final: bool, data: bytes) -> None:
        """With reformat_on_read: a format 1 chunk was just read and checked,
        so its plaintext is here; rewrite it in the background, at no cost to
        the reader. They are sent one at a time, slower than they can be read:
        REFORMAT_HELD wait with their plaintext, the others only by name, and
        are taken from the chunk cache in their turn. One no longer there
        stays as it is: it isn't downloaded again for this. So does a small
        file: it is to share a message, which the rewrite job sees to."""
        if row["idx"] == 0 and final and self._packs(row["size"]):
            return
        key = (node_id, row["idx"])
        if not self.reformat_on_read or key in self._reformat_pending or len(self._reformat_pending) >= REFORMAT_WAITING:
            return
        self._reformat_pending.add(key)
        held = data if self._reformat_held < REFORMAT_HELD else None
        holds = held is not None
        self._reformat_held += holds

        async def run():
            try:
                async with self._reformat_turn:
                    plain = held
                    if plain is None:
                        blob = self._cached_blob((row["chat_id"], row["message_id"], 0))
                        if blob is None:
                            return
                        plain = await asyncio.to_thread(
                            crypto.decrypt_chunk, file_key, node_id, row["idx"], final, blob)
                    await self._replace_chunk(file_key, node_id, row, final, plain)
            except Exception:
                log.warning("could not rewrite chunk %d of %s in the new format", row["idx"], node_id, exc_info=True)
            finally:
                self._reformat_held -= holds
                self._reformat_pending.discard(key)
        task = asyncio.create_task(run())
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _replace_chunk(self, file_key: bytes, node_id: str, row: sqlite3.Row, final: bool,
                             data: bytes) -> bool:
        """`data` is the chunk's plaintext, already checked against `row`.
        Sends it as format 2 and points the chunk at the new message, unless
        the chunk changed or went away meanwhile. The old message is retired:
        deleted after the next snapshot (see backup)."""
        async with self._reformat_gate:
            now = self._chunk_row(node_id, row["idx"])
            if now is None or now["format"] != 1 or now["message_id"] != row["message_id"]:
                return False
            blob = await asyncio.to_thread(crypto.encrypt_segments, file_key, node_id, row["idx"], final, data)
            with labelled(kind="rewrite", node=node_id, idx=row["idx"]), prioritized(BACKGROUND):
                ref = await self.transport.put(blob)
            old = (row["chat_id"], row["message_id"])
            with self.conn:
                swapped = self.conn.execute(
                    "UPDATE chunks SET chat_id = ?, message_id = ?, file_id = ?, format = 2 "
                    "WHERE node_id = ? AND idx = ? AND chat_id = ? AND message_id = ? "
                    "AND format = 1 AND pack_offset IS NULL",
                    (ref.chat_id, ref.message_id, ref.file_id, node_id, row["idx"], *old)).rowcount == 1
                if swapped and self._message_unused(old):
                    self.conn.execute("INSERT INTO retired (chat_id, message_id, file_id) VALUES (?, ?, ?)",
                                      (*old, row["file_id"]))
            if not swapped:   # deleted while it was sent
                await self.discard([ref])
                return False
            self._peeked.pop(old, None)
            self._note_replaced(old, {"kind": "chunk", "nodes": [node_id], "idx": row["idx"]})
            cached = (*old, 0) in self._blobs
            self._forget_blobs({old})
            if cached:   # whoever is reading around in it needn't download it again
                self._remember_blob((ref.chat_id, ref.message_id, 0), blob)
            self.on_change()
            return True

    def _note_replaced(self, message: tuple[str, int], what: dict) -> None:
        self._replaced[message] = what
        while len(self._replaced) > REPLACED_KEPT:
            self._replaced.popitem(last=False)

    def _reformat_pack_soon(self, drive: Drive, pack: tuple[str, int]) -> None:
        """With reformat_on_read: a file in a format 1 pack was just read, so
        rewrite its whole pack in the background. Unlike a chunk read whole,
        the pack itself has to be fetched for that."""
        key = ("pack", *pack)
        if (not self.reformat_on_read or key in self._reformat_pending
                or sum(k[0] == "pack" for k in self._reformat_pending) >= 2):
            return
        keys, _ = self.pack_keys(drive, pack)
        self._reformat_pending.add(key)

        async def run():
            try:
                await self.reformat_pack(pack, keys, drive=drive)
            except Exception:
                log.warning("could not rewrite pack %s/%s in the new format", *pack, exc_info=True)
            finally:
                self._reformat_pending.discard(key)
        task = asyncio.create_task(run())
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def reformat_pack(self, pack: tuple[str, int], keys: dict[str, bytes],
                            fetched: tuple[tuple[str, int], bytes] | None = None,
                            drive: Drive | None = None) -> tuple[int, int]:
        """Rewrites a pack of small files as a new message, sealing as format 2
        each format 1 file whose key is in `keys`, and copying every other one
        across exactly as it is: each is sealed on its own, bound to its file
        and not to where it sits, so it reads the same from the new message.
        All the files move to the new message in one transaction, and the old
        one is retired. Returns (rewritten, failed): failed ones didn't pass
        their integrity check, so they too were copied as they are.
        `fetched` is what fetch_legacy returned, used if it's still the right message.
        With `drive`, which `keys` are of, its files rewritten are studied too."""
        async with self._reformat_gate:
            rows = self.conn.execute(
                "SELECT c.*, n.size AS node_size, n.chunk_size FROM chunks c JOIN nodes n ON n.id = c.node_id "
                "WHERE c.chat_id = ? AND c.message_id = ? ORDER BY c.pack_offset", pack).fetchall()
            if not rows or any(r["pack_offset"] is None for r in rows) or not any(
                    r["format"] == 1 and r["node_id"] in keys for r in rows):
                return 0, 0
            old = BlobRef(rows[0]["chat_id"], rows[0]["message_id"], rows[0]["file_id"])
            if fetched is not None and fetched[0] == pack:
                blob = fetched[1]
            else:
                blob = await self.transport.get(old)
            parts: list[bytes] = []
            plan: list[tuple[sqlite3.Row, int, int, int]] = []   # row, new offset, length, format
            offset = rewritten = failed = 0
            for r in rows:
                sealed, fmt = blob[r["pack_offset"]:r["pack_offset"] + r["pack_length"]], r["format"]
                if fmt == 1 and r["node_id"] in keys:
                    final = r["idx"] == max(1, -(-r["node_size"] // r["chunk_size"])) - 1
                    try:
                        data = await asyncio.to_thread(
                            crypto.decrypt_chunk, keys[r["node_id"]], r["node_id"], r["idx"], final, sealed)
                    except crypto.BadKey:
                        log.error("file %s in pack %s/%s failed its integrity check; copied as it is",
                                  r["node_id"], *pack)
                        failed += 1
                    else:
                        study = self.study(drive, r["node_id"], PATIENCE_REWRITE) if drive is not None else None
                        if study is not None:   # a packed file is all in its one chunk
                            await study.feed(0, data, final)
                        sealed = await asyncio.to_thread(
                            crypto.encrypt_segments, keys[r["node_id"]], r["node_id"], r["idx"], final, data)
                        fmt = 2
                        rewritten += 1
                plan.append((r, offset, len(sealed), fmt))
                parts.append(sealed)
                offset += len(sealed)
            if not rewritten:
                return 0, failed
            if offset > self.transport.max_blob_size:   # only a pack near the limit grows past it
                log.warning("pack %s/%s would be too large rewritten; left as it is", *pack)
                return 0, failed
            with labelled(kind="rewrite pack", nodes=list(keys)), prioritized(BACKGROUND):
                ref = await self.transport.put(b"".join(parts))
            with self.conn:
                moved = 0
                for r, new_offset, length, fmt in plan:
                    moved += self.conn.execute(
                        "UPDATE chunks SET chat_id = ?, message_id = ?, file_id = ?, pack_offset = ?, "
                        "pack_length = ?, format = ? WHERE node_id = ? AND idx = ? AND chat_id = ? "
                        "AND message_id = ? AND pack_offset = ? AND format = ?",
                        (ref.chat_id, ref.message_id, ref.file_id, new_offset, length, fmt,
                         r["node_id"], r["idx"], *pack, r["pack_offset"], r["format"])).rowcount
                if moved and self._message_unused(pack):
                    self.conn.execute("INSERT INTO retired (chat_id, message_id, file_id) VALUES (?, ?, ?)",
                                      (*pack, old.file_id))
            if not moved:   # every file in it was deleted while it was sent
                await self.discard([ref])
                return 0, failed
            self._note_replaced(pack, {"kind": "pack" if len(rows) > 1 else "chunk",
                                       "nodes": [r["node_id"] for r in rows[:50]], "idx": rows[0]["idx"]})
            self._forget_blobs({pack})
            self.on_change()
            return rewritten, failed

    def retired_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM retired").fetchone()[0]

    async def _delete_retired(self, upto: int) -> None:
        """Deletes the retired messages up to id `upto`: a snapshot taken after
        them is in the channel now, so nothing can point at them again."""
        rows = self.conn.execute("SELECT * FROM retired WHERE id <= ?", (upto,)).fetchall()
        refs = [BlobRef(r["chat_id"], r["message_id"], r["file_id"]) for r in rows
                if self._message_unused((r["chat_id"], r["message_id"]))]
        with self.conn:
            self.conn.execute("DELETE FROM retired WHERE id <= ?", (upto,))
        await self.discard(refs)

    async def stop_fetching(self) -> None:
        """Before shutting down: stops chunks being fetched ahead or cached."""
        tasks = [f.task for f in self._fetches.values() if f.task is not None]
        tasks += list(self._head_fetches.values())
        if self._caching is not None:
            tasks.append(self._caching[1])
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def stop_reformatting(self) -> None:
        """Before shutting down: stops chunks waiting to be rewritten after a
        read. Each one stopped is simply rewritten next time, if at all."""
        for task in list(self._background):
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)

    # --- trash --------------------------------------------------------------

    def trash(self, drive: Drive, node_ids: list[str]) -> None:
        """Puts the items in the trash: they stay where they are, with what is
        under them, but hidden, and their names are free for others."""
        node_ids = list(dict.fromkeys(node_ids))
        for node_id in node_ids:
            self.stat(drive, node_id)
        with self.conn:
            self.conn.executemany(
                "UPDATE nodes SET trashed_at = ? WHERE id = ? AND trashed_at IS NULL",
                [(int(time.time()), n) for n in node_ids])
        self.version += 1

    def in_trash(self, drive: Drive, node_id: str | None) -> bool:
        """Whether the node or a folder above it is in the trash."""
        while node_id is not None:
            row = self._node(drive, node_id)
            if row["trashed_at"] is not None:
                return True
            node_id = row["parent_id"]
        return False

    def trashed_count(self, drive: Drive) -> int:
        """How many items are in the trash, a folder and what is in it as one."""
        return self.conn.execute("SELECT COUNT(*) FROM nodes WHERE drive_id = ? AND trashed_at IS NOT NULL "
                                 "AND state = 'ready'", (drive.id,)).fetchone()[0]

    def trashed(self, drive: Drive, limit: int | None = None, offset: int = 0) -> list[tuple[Entry, int, list[Entry]]]:
        """What is in the trash, newest first: each item, when it was trashed,
        and the folders it was in (which may be in the trash too). `limit` of
        them, if given, after the first `offset`."""
        rows = self.conn.execute(
            "SELECT * FROM nodes WHERE drive_id = ? AND trashed_at IS NOT NULL AND state = 'ready' "
            "ORDER BY trashed_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (drive.id, -1 if limit is None else limit, offset)).fetchall()
        return [(self._entry(drive, r), r["trashed_at"], self.path(drive, r["parent_id"])) for r in rows]

    def restore(self, drive: Drive, node_ids: list[str]) -> None:
        """Takes the items out of the trash, back where they were, or to the
        top of the drive if that folder is in the trash itself. One whose name
        was taken meanwhile gets a free one ("name (2)")."""
        taken: dict[str | None, set[str]] = {}   # each folder's names, read once
        for node_id in dict.fromkeys(node_ids):
            row = self._node(drive, node_id)
            if row["trashed_at"] is None:
                continue
            parent_id = row["parent_id"]
            if self.in_trash(drive, parent_id):
                parent_id = None
            if parent_id not in taken:
                taken[parent_id] = self._names_in(drive, parent_id)
            name = _unused_name(drive.keys.decrypt_name(node_id, row["name_enc"]), taken[parent_id])
            taken[parent_id].add(name)
            with self.conn:
                self.conn.execute(
                    "UPDATE nodes SET trashed_at = NULL, parent_id = ?, name_enc = ? WHERE id = ?",
                    (parent_id, drive.keys.encrypt_name(node_id, name), node_id))
        self.version += 1

    def empty_trash(self, drive: Drive) -> list[BlobRef]:
        """Deletes everything in the trash for good; returns the blobs to discard."""
        rows = self.conn.execute(
            "SELECT id FROM nodes WHERE drive_id = ? AND trashed_at IS NOT NULL", (drive.id,)).fetchall()
        return self._detach([r["id"] for r in rows]) if rows else []

    async def expire_trash(self, max_age_seconds: float) -> int:
        """Deletes for good what has been in the trash, in any drive, longer than that."""
        rows = self.conn.execute(
            "SELECT id FROM nodes WHERE trashed_at IS NOT NULL AND trashed_at < ?",
            (int(time.time() - max_age_seconds),)).fetchall()
        if rows:
            await self.discard(self._detach([r["id"] for r in rows]))
        return len(rows)

    # --- stars --------------------------------------------------------------

    def _starred_ids(self, drive: Drive) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT node_id FROM node_stars WHERE drive_id = ?", (drive.id,))}

    def star(self, drive: Drive, node_ids: list[str], starred: bool = True) -> None:
        """Stars the items, or takes their stars off. One already starred keeps its time."""
        node_ids = list(dict.fromkeys(node_ids))
        for node_id in node_ids:
            self.stat(drive, node_id)
        with self.conn:
            if starred:
                now = int(time.time())
                self.conn.executemany(
                    "INSERT OR IGNORE INTO node_stars (node_id, drive_id, starred_at) VALUES (?, ?, ?)",
                    [(n, drive.id, now) for n in node_ids])
            else:
                self.conn.executemany("DELETE FROM node_stars WHERE node_id = ?", [(n,) for n in node_ids])

    def starred(self, drive: Drive) -> list[tuple[Entry, int, list[Entry]]]:
        """What is starred, newest star first: each item, when it was starred,
        and the folders it is in. Left out while it, or a folder above it, is
        in the trash."""
        rows = self.conn.execute(
            "SELECT n.*, s.starred_at FROM node_stars s JOIN nodes n ON n.id = s.node_id "
            "WHERE s.drive_id = ? AND n.state = 'ready' ORDER BY s.starred_at DESC, n.id", (drive.id,)).fetchall()
        starred = {r["id"] for r in rows}
        out = []
        for r in rows:
            if r["trashed_at"] is not None or self.in_trash(drive, r["parent_id"]):
                continue
            out.append((self._entry(drive, r, starred), r["starred_at"], self.path(drive, r["parent_id"])))
        return out

    # --- deleting -----------------------------------------------------------

    def delete_nodes(self, drive: Drive, node_ids: list[str]) -> list[BlobRef]:
        """Removes the nodes (and everything under them) from the database and
        returns their blobs, for the caller to discard now or later."""
        for node_id in node_ids:
            self._node(drive, node_id)
        return self._detach(node_ids)

    async def delete(self, drive: Drive, node_id: str) -> None:
        await self.discard(self.delete_nodes(drive, [node_id]))

    async def cleanup_incomplete(self) -> int:
        """After a crash or restart: picks up every resumable upload again
        from the chunks it has stored (see resumed_uploads), and removes the
        rest, single-request uploads cut off part-way. Returns how many went."""
        rows = self.conn.execute(
            "SELECT n.id, n.chunk_size, u.size, u.modified, u.job FROM nodes n "
            "LEFT JOIN uploads u ON u.node_id = n.id WHERE n.state = 'uploading'").fetchall()
        removed = 0
        for r in rows:
            state = self._resumed_upload(r) if r["size"] is not None else None
            if state is None:
                await self._purge(r["id"])
                removed += 1
            elif state.next_idx == state.chunks:   # every chunk was stored: only the last step was left
                self._finish(r["id"], state.size)
            else:
                self._uploads[r["id"]] = state
        self.resumed_uploads = len(self._uploads)
        return removed

    def _resumed_upload(self, row) -> UploadState | None:
        """The state of an upload from before the restart, or None when it
        can't go on (the chunk size has been changed since)."""
        size = row["size"]
        if row["chunk_size"] != self.chunk_size:
            return None
        state = UploadState(size, max(1, -(-size // self.chunk_size)), row["modified"], job=row["job"])
        for c in self.conn.execute("SELECT idx, size FROM chunks WHERE node_id = ?", (row["id"],)):
            if not 0 <= c["idx"] < state.chunks or c["size"] != self._chunk_length(state, c["idx"]):
                return None
            state.ahead.add(c["idx"])
        self._landed(state, [])
        return state

    async def _purge(self, node_id: str) -> None:
        await self.discard(self._detach([node_id]))

    def _detach(self, node_ids: list[str]) -> list[BlobRef]:
        """The rows go first: a crash part-way leaves unreadable blobs behind,
        never entries that point at nothing."""
        refs: dict[tuple[str, int], BlobRef] = {}
        gone: set[str] = set()
        slots: set[str] = set()   # their preview sheets
        with self.conn:
            for node_id in node_ids:
                rows = self.conn.execute(
                    """
                    WITH RECURSIVE sub(id, drive_id) AS (
                        -- A row even for an id already gone, so its upload state is cleared.
                        SELECT ?1, (SELECT drive_id FROM nodes WHERE id = ?1) UNION ALL
                        SELECT n.id, n.drive_id FROM sub
                        CROSS JOIN nodes n ON n.drive_id = sub.drive_id AND n.parent_id = sub.id
                    )
                    SELECT sub.id AS node_id, c.chat_id, c.message_id, c.file_id, NULL AS slot
                    FROM sub LEFT JOIN chunks c ON c.node_id = sub.id
                    UNION ALL
                    SELECT t.node_id, t.chat_id, t.message_id, t.file_id, NULL
                    FROM sub JOIN thumbs t ON t.node_id = sub.id
                    UNION ALL
                    SELECT s.node_id, s.chat_id, s.message_id, s.file_id,
                           s.node_id || '.s' || s.level || '.' || s.part
                    FROM sub JOIN sheets s ON s.node_id = sub.id
                    """,
                    (node_id,),
                ).fetchall()
                for r in rows:
                    gone.add(r["node_id"])
                    if r["slot"] is not None:
                        slots.add(r["slot"])
                    if r["chat_id"] is not None:
                        refs.setdefault((r["chat_id"], r["message_id"]),
                                        BlobRef(r["chat_id"], r["message_id"], r["file_id"]))
                self.conn.execute("DELETE FROM nodes WHERE id = ?", (node_id,))
            # A pack goes with the last file (or thumbnail) in it.
            kept = [key for key in refs if not self._message_unused(key)]
        self.version += 1
        for key in kept:
            del refs[key]
        # Sheets not sent yet have no row, only a place in the queue.
        slots.update(s for s in self._thumb_queue if s.split(".", 1)[0] in gone)
        for slot in slots:
            self._remove_slot(slot)
        for node_id in gone:
            self._unwait(node_id)
            self._remove_thumbnail(node_id)
            state = self._uploads.pop(node_id, None)
            if state is not None:
                state.gone = True
        return list(refs.values())

    def _message_unused(self, key: tuple[str, int]) -> bool:
        """Whether no chunk, thumbnail or preview sheet is in this message any more."""
        return not self.conn.execute(
            "SELECT 1 FROM chunks WHERE chat_id = ? AND message_id = ? "
            "UNION ALL SELECT 1 FROM thumbs WHERE chat_id = ? AND message_id = ? "
            "UNION ALL SELECT 1 FROM sheets WHERE chat_id = ? AND message_id = ? LIMIT 1",
            key + key + key).fetchone()

    async def discard(self, refs: list[BlobRef]) -> None:
        """Best effort: an orphaned blob is unreadable noise, so failures are
        logged, never raised."""
        if not refs:
            return
        self._forget_blobs({(ref.chat_id, ref.message_id) for ref in refs})
        try:
            await self.transport.delete_many(refs)
        except Exception:
            log.warning("could not delete %d blob(s)", len(refs), exc_info=True)

    # --- thumbnails ---------------------------------------------------------

    # Each cached picture has a slot: a file's id for its thumbnail, and
    # "<id>.s<level>.<part>" for a part of a video's preview sheet. Both are
    # cached as "<slot>.thumb" and sent in the same packs.

    @staticmethod
    def _sheet_slot(node_id: str, level: int, part: int) -> str:
        return f"{node_id}.s{level}.{part}"

    @staticmethod
    def _slot_where(slot: str) -> tuple[str, str, tuple]:
        """The table that says where the slot is in Telegram, and its row there."""
        node_id, _, sheet = slot.partition(".")
        if not sheet:
            return "thumbs", "node_id = ?", (node_id,)
        level, part = sheet[1:].split(".")
        return "sheets", "node_id = ? AND level = ? AND part = ?", (node_id, int(level), int(part))

    def _slot_row(self, slot: str) -> sqlite3.Row | None:
        table, where, args = self._slot_where(slot)
        return self.conn.execute(f"SELECT * FROM {table} WHERE {where}", args).fetchone()

    def _slot_path(self, slot: str) -> str | None:
        return os.path.join(self.thumb_dir, f"{slot}.thumb") if self.thumb_dir else None

    def _thumb_path(self, node_id: str) -> str | None:
        return self._slot_path(node_id)

    def has_thumbnail(self, node_id: str) -> bool:
        path = self._thumb_path(node_id)
        if path is None:
            return False
        return os.path.exists(path) or self.conn.execute(
            "SELECT 1 FROM thumbs WHERE node_id = ?", (node_id,)).fetchone() is not None

    def _remove_slot(self, slot: str) -> None:
        """From the cache and the send queue; the row is the caller's."""
        self._thumb_queue.pop(slot, None)
        path = self._slot_path(slot)
        if path:
            self._unlink_thumb(path)

    def _remove_thumbnail(self, node_id: str) -> None:
        self._remove_slot(node_id)

    def _unlink_thumb(self, path: str) -> None:
        try:
            size = os.path.getsize(path)
            os.remove(path)
        except FileNotFoundError:
            return
        self._thumb_total = max(0, self._thumb_total - size)

    def _thumb_files(self) -> list[tuple[str, int, float]]:
        """(path, size, last used) for every file in the cache."""
        found = []
        with os.scandir(self.thumb_dir) as it:
            for f in it:
                try:
                    st = f.stat()
                except FileNotFoundError:
                    continue
                found.append((f.path, st.st_size, st.st_mtime))
        return found

    def _write_thumb(self, path: str, blob: bytes) -> None:
        tmp = f"{path}.{uuid.uuid4().hex}.tmp"
        with open(tmp, "wb") as f:
            f.write(blob)
        old = os.path.getsize(path) if os.path.exists(path) else 0
        os.replace(tmp, path)
        self._thumb_total += len(blob) - old

    def _trim_thumbnails(self) -> None:
        """Evict the least recently shown down to 90% of the limit, so the
        directory isn't rescanned on every new thumbnail. Those not in
        Telegram yet stay: the cache is their only copy."""
        limit = self.thumb_cache_bytes
        if not limit or self._thumb_total <= limit:
            return
        files = sorted(self._thumb_files(), key=lambda f: f[2])
        self._thumb_total = sum(size for _, size, _ in files)
        for path, _, _ in files:
            if self._thumb_total <= limit * 0.9:
                break
            if os.path.basename(path).removesuffix(".thumb") not in self._thumb_queue:
                self._unlink_thumb(path)

    def _file_key(self, drive: Drive, node_id: str) -> bytes:
        node = self._node(drive, node_id)
        if node["kind"] != "file" or node["state"] != "ready":
            raise StorageError("not a file")
        return drive.keys.unwrap_file_key(node_id, node["wrapped_key"])

    async def set_thumbnail(self, drive: Drive, node_id: str, image: bytes) -> None:
        """Re-encodes any image into the one thumbnail size and stores it,
        encrypted with the file's own key, replacing any it had. Raises
        thumbs.BadImage."""
        path = self._thumb_path(node_id)
        if path is None:
            raise StorageError("thumbnails are turned off")
        file_key = self._file_key(drive, node_id)
        webp = await asyncio.to_thread(thumbs.make, image)
        self._file_key(drive, node_id)   # not deleted meanwhile, or the row couldn't be written
        old = self._put_thumbnail(file_key, node_id, webp)
        if old:
            await self.discard([old])

    async def make_thumbnail(self, image: bytes) -> bytes | None:
        """A thumbnail of any image, for _put_thumbnail; None when they are
        turned off. Raises thumbs.BadImage."""
        if not self.thumb_dir:
            return None
        async with self._thumb_gate:
            return await asyncio.to_thread(thumbs.make, image)

    async def cut_photo(self, image: bytes, box: Callable[[int, int], tuple[int, int, int, int]], side: int) -> bytes:
        """See thumbs.cut. Raises thumbs.BadImage."""
        async with self._thumb_gate:
            return await asyncio.to_thread(thumbs.cut, image, box, side)

    async def shrink_photo(self, image: bytes) -> bytes:
        """A photo no larger than faces are looked for at. Raises thumbs.BadImage."""
        async with self._thumb_gate:
            return await asyncio.to_thread(thumbs.shrink, image, thumbs.PHOTO_SIDE)

    def _put_thumbnail(self, file_key: bytes, node_id: str, webp: bytes) -> BlobRef | None:
        """Stores a thumbnail already made. Returns the message to discard, if
        it replaced one that was the last in its message."""
        blob = crypto.encrypt_thumbnail(file_key, node_id, webp)
        self._write_thumb(self._thumb_path(node_id), blob)
        self._made(node_id, "thumb")
        with self.conn:   # compared by the one before (vision/similar.py)
            self.conn.execute("DELETE FROM alike WHERE (a = ?1 OR b = ?1) AND NOT chosen", (node_id,))
        old = self._forget_thumb_row(node_id)
        self._queue_thumb(node_id, len(blob))
        self._trim_thumbnails()
        self.version += 1
        return old

    async def remove_thumbnail(self, drive: Drive, node_id: str) -> None:
        """Forgets the file's thumbnail everywhere, so one can be made afresh
        (an image's is made again on its next request)."""
        self._file_key(drive, node_id)
        self._remove_thumbnail(node_id)
        self._made(node_id, "thumb")   # not known to be impossible any more
        old = self._forget_thumb_row(node_id)
        self.version += 1
        if old:
            await self.discard([old])

    def _forget_thumb_row(self, node_id: str) -> BlobRef | None:
        return self._forget_slot_row(node_id)

    def _forget_slot_row(self, slot: str) -> BlobRef | None:
        """Deletes where the slot's picture was in Telegram. Returns that
        message if nothing else is in it any more, for the caller to discard."""
        row = self._slot_row(slot)
        if row is None:
            return None
        table, where, args = self._slot_where(slot)
        with self.conn:
            self.conn.execute(f"DELETE FROM {table} WHERE {where}", args)
        self.on_change()
        if not self._message_unused((row["chat_id"], row["message_id"])):
            return None
        return BlobRef(row["chat_id"], row["message_id"], row["file_id"])

    async def thumbnail(self, drive: Drive, node_id: str) -> bytes | None:
        """The stored thumbnail. For small images that have none yet, one is
        made from the file on first request; otherwise None. Raises
        TransportUnavailable when it is only in Telegram and Telegram fails."""
        path = self._thumb_path(node_id)
        if path is None:
            return None
        file_key = self._file_key(drive, node_id)
        blob = self._read_thumbnail(path)
        if blob is None:
            blob = await self._from_pack(node_id)
        if blob is None:
            entry = self.stat(drive, node_id)
            if "thumb" in self._unmakeable(node_id) or not thumbs.can_generate(entry.name, entry.size):
                return None
            lock = self._thumb_locks.setdefault(node_id, asyncio.Lock())
            try:
                async with lock:
                    if not os.path.exists(path):
                        async with self._thumb_fetch_gate:
                            data = b"".join([c async for c in self.download(drive, node_id)])
                            if "thumb" in self._unmakeable(node_id):
                                return None
                            if not os.path.exists(path):   # else made as it was read (see study)
                                async with self._thumb_gate:
                                    # The whole image is here anyway, so its details cost nothing extra.
                                    details = await asyncio.to_thread(thumbs.describe, data)
                                    if details:
                                        self.set_info(drive, node_id, details)
                                    try:
                                        await self.set_thumbnail(drive, node_id, data)
                                    except thumbs.BadImage:
                                        self.mark_unmakeable(node_id, "thumb")
                                        return None
            finally:
                if not lock.locked():
                    self._thumb_locks.pop(node_id, None)
            blob = self._read_thumbnail(path)
            if blob is None:
                return None
        return crypto.decrypt_thumbnail(file_key, node_id, blob)

    async def _from_pack(self, slot: str) -> bytes | None:
        """A thumbnail (or sheet) missing from the cache, fetched with its
        whole pack; the others in the pack go back in the cache too, as the
        folder being shown usually holds them. Requests for the same pack
        share a fetch."""
        row = self._slot_row(slot)
        if row is None:
            return None
        key = (row["chat_id"], row["message_id"])
        lock = self._thumb_pack_fetches.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                blob = self._read_thumbnail(self._slot_path(slot))
                if blob is not None:
                    return blob   # the fetch we waited for brought it
                try:
                    pack = await self.transport.get(BlobRef(row["chat_id"], row["message_id"], row["file_id"]))
                except Exception as e:
                    log.warning("could not fetch thumbnails from %s/%s", *key, exc_info=True)
                    raise TransportUnavailable(f"could not fetch the thumbnail from Telegram: {e}") from e
                # Read again: rows may have gone while the pack was fetched.
                for r in self.conn.execute(
                        "SELECT node_id AS slot, pack_offset, pack_length FROM thumbs "
                        "WHERE chat_id = ?1 AND message_id = ?2 UNION ALL "
                        "SELECT node_id || '.s' || level || '.' || part, pack_offset, pack_length FROM sheets "
                        "WHERE chat_id = ?1 AND message_id = ?2", key).fetchall():
                    part = pack[r["pack_offset"]:r["pack_offset"] + r["pack_length"]]
                    if r["slot"] == slot:
                        blob = part
                    path = self._slot_path(r["slot"])
                    if len(part) == r["pack_length"] and not os.path.exists(path):
                        self._write_thumb(path, part)
                self._trim_thumbnails()
                return blob
        finally:
            if not lock.locked():
                self._thumb_pack_fetches.pop(key, None)

    @staticmethod
    def _read_thumbnail(path: str) -> bytes | None:
        try:
            with open(path, "rb") as f:
                data = f.read()
            os.utime(path)  # mtime is "last shown": atime is unreliable (noatime mounts)
            return data
        except FileNotFoundError:
            return None

    def sweep_thumbnails(self) -> int:
        """Remove thumbnails (and sheets) whose file no longer exists (after a restore)."""
        if not self.thumb_dir:
            return 0
        removed = 0
        for name in os.listdir(self.thumb_dir):
            node_id = name.split(".", 1)[0]
            stale = name.endswith(".tmp") or not self.conn.execute(
                "SELECT 1 FROM nodes WHERE id = ?", (node_id,)).fetchone()
            if stale:
                self._unlink_thumb(os.path.join(self.thumb_dir, name))
                removed += 1
        self._trim_thumbnails()
        return removed

    # --- what can't be made -------------------------------------------------

    def _unmakeable(self, node_id: str) -> set[str]:
        return {r[0] for r in self.conn.execute("SELECT what FROM unmakeable WHERE node_id = ?", (node_id,))}

    def mark_unmakeable(self, node_id: str, what: str) -> None:
        """The file's thumbnail ("thumb") or a video's preview sheets ("sheet")
        can't be made, because of the file itself: runs over many files leave it
        out from now on. It can still be asked for by itself, and one made takes
        the mark away."""
        with self.conn:   # nothing, if the file was deleted meanwhile
            self.conn.execute("INSERT OR REPLACE INTO unmakeable (node_id, what, found_at) "
                              "SELECT id, ?, ? FROM nodes WHERE id = ?", (what, int(time.time()), node_id))
        self.version += 1
        self.on_change()

    def _made(self, node_id: str, what: str) -> None:
        with self.conn:
            gone = self.conn.execute("DELETE FROM unmakeable WHERE node_id = ? AND what = ?", (node_id, what)).rowcount
        if gone:
            self.on_change()

    def without_sheet_for_good(self, drive: Drive) -> set[str]:
        """The drive's videos marked as ones no preview sheets can be made of."""
        return {r[0] for r in self.conn.execute(
            "SELECT u.node_id FROM unmakeable u JOIN nodes n ON n.id = u.node_id "
            "WHERE n.drive_id = ? AND u.what = 'sheet'", (drive.id,))}

    # --- video preview sheets ------------------------------------------------

    def has_sheet(self, node_id: str) -> bool:
        """Whether the file has level 0 of a preview sheet: in Telegram, or
        waiting to be sent (every cached one is queued at start)."""
        if not self.thumb_dir:
            return False
        return self._sheet_slot(node_id, 0, 0) in self._thumb_queue or self.conn.execute(
            "SELECT 1 FROM sheets WHERE node_id = ? AND level = 0 AND part = 0", (node_id,)).fetchone() is not None

    async def set_sheet(self, drive: Drive, node_id: str, level: int, part: int, image: bytes) -> None:
        """Stores one part of one level of the file's preview sheet, re-encoded
        and sealed with the file's own key, replacing any it had. Raises
        thumbs.BadImage."""
        slot = self._sheet_slot(node_id, level, part)
        path = self._slot_path(slot)
        if path is None:
            raise StorageError("thumbnails are turned off")
        file_key = self._file_key(drive, node_id)
        webp = await asyncio.to_thread(thumbs.make_sheet, image)
        self._file_key(drive, node_id)   # not deleted meanwhile, or the row couldn't be written
        blob = crypto.encrypt_sheet(file_key, node_id, level, part, webp)
        self._write_thumb(path, blob)
        if level == 0:
            self._made(node_id, "sheet")
        old = self._forget_slot_row(slot)
        self._queue_thumb(slot, len(blob))
        self._trim_thumbnails()
        if level != thumbs.FACES_LEVEL:   # nothing listed shows those, and they are made by the thousand
            self.version += 1
        if old:
            await self.discard([old])

    async def sheet(self, drive: Drive, node_id: str, level: int, part: int) -> bytes | None:
        """One part of the file's preview sheet, or None. Raises
        TransportUnavailable when it is only in Telegram and Telegram fails."""
        slot = self._sheet_slot(node_id, level, part)
        path = self._slot_path(slot)
        if path is None:
            return None
        file_key = self._file_key(drive, node_id)
        blob = self._read_thumbnail(path)
        if blob is None:
            blob = await self._from_pack(slot)
        if blob is None:
            return None
        return crypto.decrypt_sheet(file_key, node_id, level, part, blob)

    async def remove_sheets(self, drive: Drive, node_id: str) -> None:
        """Forgets every part of the file's preview sheet, to make it afresh."""
        self._file_key(drive, node_id)
        slots = {r[0] for r in self.conn.execute(
            "SELECT node_id || '.s' || level || '.' || part FROM sheets WHERE node_id = ? AND level != ?",
            (node_id, thumbs.FACES_LEVEL))}
        slots.update(s for s in self._thumb_queue
                     if s.startswith(f"{node_id}.s") and not s.startswith(f"{node_id}.s{thumbs.FACES_LEVEL}."))
        refs = self._forget_slots(slots)
        self.version += 1
        await self.discard(refs)

    async def remove_face_sheets(self, drive: Drive, node_id: str | None = None, first: int = 0) -> None:
        """Forgets the faces cut from a file, or from every file in the drive:
        the parts from `first` on."""
        slots = {r[0] for r in self.conn.execute(
            "SELECT s.node_id || '.s' || s.level || '.' || s.part FROM sheets s JOIN nodes n ON n.id = s.node_id "
            "WHERE n.drive_id = ? AND s.level = ? AND s.part >= ? AND (? IS NULL OR s.node_id = ?)",
            (drive.id, thumbs.FACES_LEVEL, first, node_id, node_id))}
        for slot in self._thumb_queue:
            owner, _, sheet = slot.partition(".")
            if sheet.startswith(f"s{thumbs.FACES_LEVEL}.") and int(sheet.rsplit(".", 1)[1]) >= first and (
                    owner == node_id if node_id is not None else self.conn.execute(
                        "SELECT 1 FROM nodes WHERE id = ? AND drive_id = ?", (owner, drive.id)).fetchone()):
                slots.add(slot)
        await self.discard(self._forget_slots(slots))

    def _forget_slots(self, slots: set[str]) -> list[BlobRef]:
        """Takes them out of the cache, the queue and the database. The messages nothing is left in."""
        refs = []
        for slot in slots:
            self._remove_slot(slot)
            ref = self._forget_slot_row(slot)
            if ref:
                refs.append(ref)
        return refs

    # --- thumbnail packs ----------------------------------------------------

    def _queue_thumb(self, slot: str, size: int) -> None:
        self._thumb_queue.pop(slot, None)   # a replaced one goes to the back
        self._thumb_generation += 1
        self._thumb_queue[slot] = (self._thumb_generation, size)
        if self._thumb_timer is None or self._thumb_timer.done():
            self._thumb_timer = asyncio.create_task(self._thumb_timer_loop())

    def resume_thumbnails(self) -> int:
        """At start: queues the cached thumbnails not in Telegram, the most
        recently shown first. Thumbnails made before they were kept in
        Telegram are sent this way too. Run it after sweep_thumbnails."""
        if not self.thumb_dir:
            return 0
        sent = {r[0] for r in self.conn.execute(
            "SELECT node_id FROM thumbs UNION ALL SELECT node_id || '.s' || level || '.' || part FROM sheets")}
        found = 0
        for path, size, _ in sorted(self._thumb_files(), key=lambda f: -f[2]):
            name = os.path.basename(path)
            slot = name.removesuffix(".thumb")
            if name.endswith(".thumb") and slot not in sent and slot not in self._thumb_queue:
                self._queue_thumb(slot, size)
                found += 1
        return found

    async def _thumb_timer_loop(self) -> None:
        """Sends a pack thumb_pack_wait seconds after it was started. A
        backlog of full ones (thumbnails from before this existed) goes out
        THUMB_BACKLOG_GAP apart, leaving most of Telegram's limit to uploads."""
        failed = False
        while self._thumb_queue:
            full = sum(size for _, size in self._thumb_queue.values()) >= self._thumb_pack_limit
            await asyncio.sleep(max(self.thumb_pack_wait, 60.0) if failed
                                else min(THUMB_BACKLOG_GAP, self.thumb_pack_wait) if full
                                else self.thumb_pack_wait)
            try:
                await self._send_thumbs()
                failed = False
            except Exception:
                log.warning("could not send %d thumbnail(s); will retry", len(self._thumb_queue), exc_info=True)
                failed = True

    async def _send_thumbs(self) -> None:
        """Sends the oldest waiting thumbnails that fit in one pack. When the
        transport gives up, they keep waiting and this raises."""
        async with self._thumb_send_lock:
            items: list[tuple[str, int, int, int]] = []   # slot, generation, offset, length
            blobs: list[bytes] = []
            total = 0
            for slot, (generation, _) in list(self._thumb_queue.items()):
                try:
                    with open(self._slot_path(slot), "rb") as f:
                        blob = f.read()
                except FileNotFoundError:
                    self._thumb_queue.pop(slot, None)
                    continue
                if items and total + len(blob) > self._thumb_pack_limit:
                    break
                items.append((slot, generation, total, len(blob)))
                blobs.append(blob)
                total += len(blob)
            if not items:
                return
            with labelled(kind="thumbnails", count=len(items)), prioritized(BACKGROUND):
                ref = await self.transport.put(b"".join(blobs))
            # Not deleted or replaced while it was sent.
            sent = [(slot, offset, length) for slot, generation, offset, length in items
                    if self._thumb_queue.get(slot, (None,))[0] == generation]
            if not sent:
                await self.discard([ref])
                return
            with self.conn:
                for slot, offset, length in sent:
                    table, _, args = self._slot_where(slot)
                    if table == "thumbs":
                        self.conn.execute(
                            "INSERT INTO thumbs (node_id, chat_id, message_id, file_id, pack_offset, pack_length) "
                            "VALUES (?, ?, ?, ?, ?, ?)", (*args, ref.chat_id, ref.message_id, ref.file_id, offset, length))
                    else:
                        self.conn.execute(
                            "INSERT INTO sheets (node_id, level, part, chat_id, message_id, file_id, pack_offset, "
                            "pack_length) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (*args, ref.chat_id, ref.message_id, ref.file_id, offset, length))
            for slot, _, _ in sent:
                del self._thumb_queue[slot]
            self.on_change()

    async def flush_thumbnails(self) -> None:
        """Sends every thumbnail waiting now. Raises when the transport gives up."""
        due = set(self._thumb_queue)
        while due & self._thumb_queue.keys():
            await self._send_thumbs()

    # --- file details -------------------------------------------------------

    def info(self, drive: Drive, node_id: str) -> dict:
        """What is known about a file beyond its name and size (dimensions,
        duration, when it was taken...), sealed with the file's key.
        Browsers send most of it; see set_info. Dates that can't be true are
        left out (see dates.py)."""
        return believable(self.stored_info(drive, node_id), self._node(drive, node_id)["created_at"])

    def stored_info(self, drive: Drive, node_id: str) -> dict:
        """info() as it is kept, impossible dates included: what to change and save."""
        file_key = self._file_key(drive, node_id)
        blob = self._node(drive, node_id)["info_enc"]
        return json.loads(crypto.decrypt_info(file_key, node_id, blob)) if blob else {}

    def infos(self, drive: Drive, node_ids: list[str]) -> dict[str, dict]:
        """info() for many files: {id: details}. Folders, files still being
        uploaded and ids not in the drive are left out."""
        found: dict[str, dict] = {}
        for node_id in dict.fromkeys(node_ids):
            try:
                found[node_id] = self.info(drive, node_id)
            except StorageError:   # a folder, not uploaded yet, or not found
                continue
        return found

    def set_info(self, drive: Drive, node_id: str, fields: dict) -> dict:
        """Merges `fields` into the file's details and returns them all, as info() does."""
        self.replace_info(drive, node_id, {**self.stored_info(drive, node_id), **fields})
        return self.info(drive, node_id)

    def replace_info(self, drive: Drive, node_id: str, info: dict) -> None:
        """Replaces the file's details with `info`, all of them."""
        file_key = self._file_key(drive, node_id)
        blob = crypto.encrypt_info(file_key, node_id, json.dumps(info, separators=(",", ":")).encode())
        with self.conn:
            self.conn.execute("UPDATE nodes SET info_enc = ? WHERE id = ?", (blob, node_id))
        self.version += 1

    # --- database backup ----------------------------------------------------

    def note_unsaved(self) -> None:
        """Call on every change a snapshot should carry (BackupScheduler does,
        on each `mark_dirty`). The mark is written on the first only."""
        self._unsaved += 1
        if not self._unsaved_noted and self.snapshot_mark:
            write_snapshot_mark(self.snapshot_mark, read_snapshot_mark(self.snapshot_mark)[0], unsaved=True)
            self._unsaved_noted = True

    @property
    def has_unsaved(self) -> bool:
        return self._unsaved_noted

    async def snapshot_conflict(self) -> SnapshotConflict | None:
        """The conflict `backup()` would refuse with, if any, also kept in
        `conflict`. A database with no mark yet (from before marks, or copied
        in by hand) has none: it takes the pinned snapshot as its own, as
        servers did before. While a snapshot is being stored, the last
        answer stands: the channel and the mark disagree until it is done."""
        if self._snapshotting.locked():
            return self.conflict
        async with self._snapshotting:
            return await self._check_conflict()

    async def _check_conflict(self) -> SnapshotConflict | None:
        mine = read_snapshot_mark(self.snapshot_mark)[0]
        if mine is None:
            self.conflict = None
            return None
        pinned = await self.transport.snapshot_id()
        self.conflict = SnapshotConflict(mine, pinned) if newer_snapshot(pinned, mine) else None
        return self.conflict

    async def _send_snapshot_parts(self, blob: bytes) -> list[tuple[BlobRef, int]]:
        """A snapshot too big for one message goes out in parts first, as
        ordinary messages; none when it fits. Each part is retired as soon as
        it is sent: deleted once the snapshot after this one is up, as by then
        nothing points at it (and if this one never makes it, sooner)."""
        limit = self.transport.max_blob_size
        if len(blob) <= limit:
            return []
        count = -(-len(blob) // limit)
        parts = []
        for i in range(count):
            piece = blob[i * limit:(i + 1) * limit]
            with labelled(kind="snapshot part", part=i + 1, parts=count):
                ref = await self.transport.put(piece)
            with self.conn:
                self.conn.execute("INSERT INTO retired (chat_id, message_id, file_id) VALUES (?, ?, ?)",
                                  (ref.chat_id, ref.message_id, ref.file_id))
            parts.append((ref, len(piece)))
        return parts

    async def backup(self, force: bool = False) -> int:
        """Stores a snapshot of the database. Refuses with SnapshotConflict
        if another server has stored one since this one last did, unless
        `force`."""
        async with self._snapshotting:
            return await self._backup(force)

    async def _backup(self, force: bool) -> int:
        if not force:
            conflict = await self._check_conflict()
            if conflict:
                raise conflict
        # The snapshot leaves out files not yet in Telegram, so send them
        # first; if that fails, it is still consistent without them.
        try:
            await self.flush_packs()
        except Exception:
            log.warning("small files not sent yet are left out of this snapshot", exc_info=True)
        with tempfile.TemporaryDirectory() as tmp:
            # Messages retired before the snapshot is taken aren't in it; with
            # no await between the two, none can slip in unseen.
            retired_upto = self.conn.execute("SELECT MAX(id) FROM retired").fetchone()[0]
            covered = self._unsaved   # changes noted from here on aren't in this snapshot
            began = time.monotonic()
            copy = os.path.join(tmp, "snapshot.db")
            db.snapshot_copy(self.conn, copy)   # taken here, before any await
            passphrase = self.backup_passphrase

            def pack() -> tuple[bytes, int]:
                raw = db.snapshot_trim(copy)
                return crypto.seal_snapshot(db.compress_snapshot(raw), passphrase), len(raw)
            # Compressing (and with a passphrase, Argon2id) takes seconds on a big
            # database: off the event loop, so streams and uploads don't stall.
            blob, raw_size = await asyncio.to_thread(pack)
        packed = time.monotonic()
        parts = await self._send_snapshot_parts(blob)
        sid = await self.transport.put_snapshot(
            blob if not parts else _snapshot_manifest(blob, parts))
        self.last_snapshot = {"at": time.time(), "raw": raw_size, "bytes": len(blob), "parts": max(1, len(parts)),
                              "pack_seconds": packed - began, "send_seconds": time.monotonic() - packed}
        self._unsaved_noted = self._unsaved != covered
        write_snapshot_mark(self.snapshot_mark, sid, unsaved=self._unsaved_noted)
        self.conflict = None
        if retired_upto is not None:
            await self._delete_retired(retired_upto)
        return len(blob)

    # --- the vectors' own backup

    # What photos are searched by is most of the database, hardly compresses
    # and can be made again, so it isn't sent with every snapshot. It has a
    # backup of its own, in ordinary messages the database points at
    # (vector_parts): a snapshot carries that list in place of the vectors.

    def note_vectors(self) -> None:
        """Call on every change to the vectors (their BackupScheduler does).
        Kept in the database, so that a restart knows of it."""
        self._vector_changes += 1
        with self.conn:
            self.conn.execute("INSERT INTO vector_backup (id, changed_at) VALUES (1, ?) ON CONFLICT (id) DO UPDATE "
                              "SET changed_at = excluded.changed_at WHERE changed_at IS NULL", (int(time.time()),))

    def vectors_changed_at(self) -> float | None:
        """When the first change to the vectors that isn't in their backup was
        made; None if there is none. Vectors never backed up count as changed now."""
        row = self.conn.execute("SELECT changed_at FROM vector_backup WHERE id = 1").fetchone()
        if row is not None and row["changed_at"] is not None:
            return row["changed_at"]
        if self._vector_part_count() == 0 and self.conn.execute("SELECT 1 FROM vectors LIMIT 1").fetchone():
            return time.time()
        return None

    def _vector_part_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM vector_parts WHERE live = 1").fetchone()[0]

    def vector_backup_stats(self) -> dict | None:
        """The last backup of the vectors, for the debug panel."""
        row = self.conn.execute("SELECT stored_at, size FROM vector_backup WHERE id = 1").fetchone()
        parts = self._vector_part_count()
        return {"at": row["stored_at"], "bytes": row["size"], "parts": parts} if row is not None and parts else None

    def _retire_vector_parts(self, live: int) -> None:
        """Within a transaction: those messages are deleted once a snapshot
        that doesn't point at them is up."""
        self.conn.execute("INSERT INTO retired (chat_id, message_id, file_id) "
                          "SELECT chat_id, message_id, file_id FROM vector_parts WHERE live = ? ORDER BY id", (live,))
        self.conn.execute("DELETE FROM vector_parts WHERE live = ?", (live,))

    async def backup_vectors(self, force: bool = False) -> int:
        """Stores the vectors in the channel, in place of the ones there, and
        asks for a snapshot, without which a restore wouldn't find them. The
        old ones stay until then. Refuses as backup() does. Returns the size,
        0 if there are no vectors."""
        if not force:
            conflict = await self.snapshot_conflict()
            if conflict:
                raise conflict
        with self.conn:
            self._retire_vector_parts(live=0)   # of one that failed halfway
        covered = self._vector_changes
        path = self.conn.execute("PRAGMA database_list").fetchone()["file"]
        passphrase = self.backup_passphrase

        def pack() -> tuple[bytes, str]:
            raw = db.vectors_raw(path)
            blob = b"" if raw is None else crypto.seal_snapshot(db.compress_snapshot(raw), passphrase)
            return blob, hashlib.sha256(blob).hexdigest()
        blob, digest = await asyncio.to_thread(pack)
        limit = self.transport.max_blob_size
        count = -(-len(blob) // limit)
        sent = []
        for i in range(count):
            piece = blob[i * limit:(i + 1) * limit]
            with labelled(kind="vectors part", part=i + 1, parts=count), prioritized(BACKGROUND):
                ref = await self.transport.put(piece)
            with self.conn:
                sent.append(self.conn.execute(
                    "INSERT INTO vector_parts (chat_id, message_id, file_id, size) VALUES (?, ?, ?, ?)",
                    (ref.chat_id, ref.message_id, ref.file_id, len(piece))).lastrowid)
        now = int(time.time())
        with self.conn:
            self._retire_vector_parts(live=1)
            for part in sent:
                if self.conn.execute("UPDATE vector_parts SET live = 1 WHERE id = ?", (part,)).rowcount != 1:
                    # Another process on this database took them for leftovers.
                    raise StorageError("the vectors' backup was interrupted by another one")
            self.conn.execute(
                "INSERT OR REPLACE INTO vector_backup (id, changed_at, stored_at, size, sha256) VALUES (1, ?, ?, ?, ?)",
                (None if self._vector_changes == covered else now, now, len(blob), digest))
        self.on_change()
        return len(blob)


#: The pinned snapshot is this and a manifest when the database is too big
#: for one message: its parts are ordinary messages, listed in the manifest.
#: (A snapshot that fits in one message is sealed bytes, as it always was.)
SNAPSHOT_PARTS = b"TGDP"


def _snapshot_manifest(blob: bytes, parts: list[tuple[BlobRef, int]]) -> bytes:
    return SNAPSHOT_PARTS + json.dumps({
        "v": 1, "size": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
        "parts": [{"chat_id": ref.chat_id, "message_id": ref.message_id, "file_id": ref.file_id, "size": size}
                  for ref, size in parts],
    }).encode()


async def read_snapshot(transport: Transport) -> tuple[bytes, list[BlobRef]] | None:
    """The sealed snapshot pinned in the channel, put back together from its
    parts if it has any, and those parts' messages. None if there is none."""
    blob = await transport.get_snapshot()
    if blob is None:
        return None
    if not blob.startswith(SNAPSHOT_PARTS):
        return blob, []
    manifest = json.loads(blob[len(SNAPSHOT_PARTS):])
    refs = [BlobRef(str(p["chat_id"]), int(p["message_id"]), p["file_id"]) for p in manifest["parts"]]
    pieces = []
    for ref, part in zip(refs, manifest["parts"]):
        piece = await transport.get(ref)
        if len(piece) != part["size"]:
            raise StorageError(f"snapshot part {ref.message_id} is {len(piece)} bytes, not {part['size']}")
        pieces.append(piece)
    whole = b"".join(pieces)
    if len(whole) != manifest["size"] or hashlib.sha256(whole).hexdigest() != manifest["sha256"]:
        raise StorageError("the snapshot's parts don't match its manifest")
    return whole, refs


async def restore_database(transport: Transport, db_path: str,
                           backup_passphrase: str | None = None, overwrite: bool = False,
                           snapshot_mark: str | None = None) -> None:
    # The id is read first: if another snapshot lands in between, the mark
    # names the older one and the next backup refuses, rather than
    # overwriting a snapshot this database has never seen.
    sid = await transport.snapshot_id()
    found = await read_snapshot(transport)
    if found is None or sid is None:
        raise NoSnapshot("no snapshot found")
    blob, parts = found
    db.restore(db_path, crypto.open_snapshot(blob, backup_passphrase), overwrite=overwrite)
    if parts:
        # The database here never sent these, so it doesn't know them: it is
        # told to delete them once its own next snapshot has replaced them.
        conn = sqlite3.connect(db_path)
        try:
            with conn:
                conn.executemany("INSERT INTO retired (chat_id, message_id, file_id) VALUES (?, ?, ?)",
                                 [(r.chat_id, r.message_id, r.file_id) for r in parts])
        finally:
            conn.close()
    write_snapshot_mark(snapshot_mark, sid)
    try:
        await _restore_vectors(transport, db_path, backup_passphrase)
    except Exception:
        # Everything else is there, and these can be made again.
        log.warning("could not restore what photos are searched by; it will be made again", exc_info=True)


async def _restore_vectors(transport: Transport, db_path: str, passphrase: str | None) -> None:
    """Puts the vectors back that the restored snapshot only points at."""
    conn = sqlite3.connect(db_path)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'vector_parts'").fetchone():
            return   # from before they were kept apart: they are in the snapshot
        parts = conn.execute("SELECT chat_id, message_id, file_id FROM vector_parts "
                             "WHERE live = 1 ORDER BY id").fetchall()
        saved = conn.execute("SELECT sha256 FROM vector_backup WHERE id = 1").fetchone()
    finally:
        conn.close()
    if not parts:
        return
    blob = b"".join([await transport.get(BlobRef(*p)) for p in parts])
    if saved is None or hashlib.sha256(blob).hexdigest() != saved[0]:
        raise StorageError("the vectors' backup is damaged")

    def merge() -> int:
        return db.merge_vectors(db_path, crypto.open_snapshot(blob, passphrase))
    log.info("restored what %d photos and videos are searched by", await asyncio.to_thread(merge))


async def catch_up(transport: Transport, db_path: str, backup_passphrase: str | None,
                   snapshot_mark: str) -> tuple[str, SnapshotConflict | None]:
    """At startup, with a database already here: if another server has
    stored a newer snapshot and this database has nothing that isn't in
    its own last one, takes the newer one, as nothing here is lost.
    Returns ("restored" | "conflict" | "current", the conflict if any)."""
    mine, unsaved = read_snapshot_mark(snapshot_mark)
    if mine is None:
        return "current", None   # no mark yet: nothing to compare with
    pinned = await transport.snapshot_id()
    if not newer_snapshot(pinned, mine):
        return "current", None   # never an older one: that would lose what this database has
    if unsaved:
        return "conflict", SnapshotConflict(mine, pinned)
    await restore_database(transport, db_path, backup_passphrase, overwrite=True, snapshot_mark=snapshot_mark)
    return "restored", None
