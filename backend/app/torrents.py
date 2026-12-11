"""Torrents downloaded by the server, then stored like any upload.

aria2c does the BitTorrent part: one process, started on first use, driven
over JSON-RPC on localhost with a random secret. Each torrent downloads to
its own folder under the staging directory; with --seed-time=0 aria2 stops
the moment it has everything, so nothing is seeded afterwards (while it
downloads it trades pieces with peers, as BitTorrent needs). Its files are
then stored in the drive, each deleted from disk once it is safe, and the
folder goes.

A torrent of one file becomes that file in the folder; one of several
becomes a folder named after it, with its folders inside.

The whole torrent must fit on the server's disk while it downloads: that
is checked as soon as its size is known.

Jobs live in memory: a restart forgets them and clears what they left in
the staging directory.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import re
import secrets
import shutil
import socket
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

import httpx

from .storage import Drive, Entry, NotFound, Storage, StorageError, TransportUnavailable
from .transport import Wait, on_wait

log = logging.getLogger("tgdrive.torrents")

MAX_TRIES = 8
KEEP_FINISHED = 24 * 3600
#: A .torrent file bigger than this is refused.
MAX_TORRENT_FILE = 10 * 1024 * 1024
#: Room left over on the disk beyond the torrent itself.
DISK_SPARE = 256 * 1024 * 1024
#: How often a torrent's progress is asked of aria2.
POLL_SECONDS = 1.0

_MAGNET = re.compile(r"magnet:\?[^\s<>\"'`]+", re.IGNORECASE)
_JOB_DIR = re.compile(r"^[0-9a-f]{16}$")

ACTIVE = frozenset({"queued", "uploading", "finishing", "retrying"})


class TorrentError(Exception):
    """Something about a torrent that trying again won't fix."""


def find_magnets(text: str) -> tuple[list[str], str]:
    """The magnet links in `text`, and the text without them."""
    found = [m.group() for m in _MAGNET.finditer(text)]
    return found, _MAGNET.sub(" ", text)


def magnet_name(uri: str) -> str:
    """The name a magnet link gives (dn=), or its info hash."""
    from urllib.parse import parse_qs, urlsplit
    query = parse_qs(urlsplit(uri).query)
    name = (query.get("dn") or [""])[0].strip()
    if name:
        return name.replace("/", "_")[:255]
    xt = (query.get("xt") or [""])[0]
    return xt.rpartition(":")[2][:40] or "torrent"


# --- aria2 -------------------------------------------------------------------

class Aria2Error(Exception):
    pass


class Aria2:
    """One aria2c process, started on first use. `upload_limit` caps what it
    sends to peers while downloading, in aria2's terms ("0" for no cap,
    "50K", "1M")."""

    def __init__(self, binary: str, workdir: str, upload_limit: str = "0"):
        self.binary = binary
        self.workdir = workdir
        self.upload_limit = upload_limit
        self._proc: asyncio.subprocess.Process | None = None
        self._port = 0
        self._secret = ""
        self._client: httpx.AsyncClient | None = None
        self._starting = asyncio.Lock()

    @classmethod
    def find(cls, workdir: str, upload_limit: str = "0") -> Aria2 | None:
        binary = shutil.which("aria2c")
        return cls(binary, workdir, upload_limit) if binary else None

    async def start(self) -> None:
        async with self._starting:
            if self._proc is not None and self._proc.returncode is None:
                return
            os.makedirs(self.workdir, exist_ok=True)
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                self._port = s.getsockname()[1]
            self._secret = secrets.token_hex(16)
            self._proc = await asyncio.create_subprocess_exec(
                self.binary,
                "--enable-rpc", f"--rpc-listen-port={self._port}", "--rpc-listen-all=false",
                f"--rpc-secret={self._secret}", "--rpc-max-request-size=32M",
                f"--dir={self.workdir}",
                "--seed-time=0",                 # stop the moment it's complete: no seeding
                "--follow-torrent=mem", "--bt-save-metadata=false",
                "--file-allocation=none", "--auto-file-renaming=false", "--allow-overwrite=true",
                "--max-concurrent-downloads=3",
                f"--max-overall-upload-limit={self.upload_limit}",
                "--enable-dht=true", f"--dht-file-path={os.path.join(self.workdir, 'dht.dat')}",
                "--enable-peer-exchange=true",
                f"--stop-with-process={os.getpid()}",
                "--quiet=true", "--summary-interval=0",
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            if self._client is None:
                self._client = httpx.AsyncClient(timeout=30)
            for _ in range(100):
                if self._proc.returncode is not None:
                    raise Aria2Error(f"aria2c exited with {self._proc.returncode}")
                try:
                    await self._call("aria2.getVersion")
                    return
                except (httpx.TransportError, Aria2Error):
                    await asyncio.sleep(0.1)
            raise Aria2Error("aria2c did not start")

    async def _call(self, method: str, *params):
        assert self._client is not None
        r = await self._client.post(f"http://127.0.0.1:{self._port}/jsonrpc", json={
            "jsonrpc": "2.0", "id": "tgdrive", "method": method, "params": [f"token:{self._secret}", *params]})
        body = r.json()
        if "error" in body:
            raise Aria2Error(body["error"].get("message", "aria2 error"))
        return body["result"]

    async def call(self, method: str, *params):
        await self.start()
        try:
            return await self._call(method, *params)
        except httpx.TransportError as e:
            raise Aria2Error(f"can't reach aria2c: {e}") from e

    @staticmethod
    def _options(folder: str) -> dict:
        return {"dir": folder, "seed-time": "0"}

    async def add_magnet(self, uri: str, folder: str) -> str:
        return await self.call("aria2.addUri", [uri], self._options(folder))

    async def add_torrent(self, data: bytes, folder: str) -> str:
        return await self.call("aria2.addTorrent", base64.b64encode(data).decode(), [], self._options(folder))

    async def status(self, gid: str) -> dict:
        return await self.call("aria2.tellStatus", gid, [
            "status", "totalLength", "completedLength", "downloadSpeed", "connections", "numSeeders",
            "followedBy", "errorMessage", "files", "bittorrent"])

    async def remove(self, gid: str) -> None:
        """Stops it if it's running and forgets it. Its files stay."""
        with contextlib.suppress(Aria2Error):
            await self.call("aria2.forceRemove", gid)
        for _ in range(20):
            try:
                await self.call("aria2.removeDownloadResult", gid)
                return
            except Aria2Error:
                await asyncio.sleep(0.1)   # still stopping

    async def stop(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), 10)
            except asyncio.TimeoutError:
                self._proc.kill()
        if self._client is not None:
            await self._client.aclose()
            self._client = None


# --- jobs --------------------------------------------------------------------

@dataclass(eq=False)
class TorrentJob:
    id: str
    drive: Drive
    drive_name: str
    parent_id: str | None
    name: str
    magnet: str | None = None
    torrent: bytes | None = None
    status: str = "queued"
    size: int | None = None
    sent: int = 0                # downloaded
    stored: int = 0              # in Telegram
    speed: float | None = None
    note: str | None = None
    until: float | None = None
    wait: Wait | None = None
    wait_until: float = 0.0
    error: str | None = None
    entry_id: str | None = None   # the file, or the folder made for the torrent
    gid: str | None = None
    downloaded: bool = False      # everything is on disk, waiting to be stored
    files: list[tuple[str, int]] = field(default_factory=list)   # (path in its folder, size)
    stored_paths: set[str] = field(default_factory=set)
    top_id: str | None = None     # the folder made for a torrent of several files
    finished_at: float | None = None
    task: asyncio.Task | None = None

    def waiting(self, wait: Wait) -> None:
        self.wait, self.wait_until = wait, time.time() + wait.seconds


class Torrents:
    """`aria2` is None when aria2c isn't there: then every torrent is refused."""

    def __init__(self, store: Storage, aria2: Aria2 | None, staging: str,
                 on_done: Callable[[Drive, Entry], None] | None = None, retry_base: float = 2.0,
                 poll: float = POLL_SECONDS):
        self.store = store
        self.aria2 = aria2
        self.staging = staging
        self.on_done = on_done
        self.retry_base = retry_base
        self.poll = poll
        self._jobs: dict[str, TorrentJob] = {}
        self._tasks: set[asyncio.Task] = set()
        self._clear_leftovers()

    @property
    def available(self) -> bool:
        return self.aria2 is not None

    def _clear_leftovers(self) -> None:
        """What jobs from before a restart left. Only folders named as jobs name them."""
        with contextlib.suppress(FileNotFoundError):
            for name in os.listdir(self.staging):
                if _JOB_DIR.match(name):
                    shutil.rmtree(os.path.join(self.staging, name), ignore_errors=True)

    def _folder(self, job: TorrentJob) -> str:
        return os.path.join(self.staging, job.id)

    # --- what the API asks for

    def add_magnets(self, drive: Drive, drive_name: str, parent_id: str | None, magnets: list[str]) -> list[TorrentJob]:
        if not magnets:
            return []
        self._check(drive, parent_id)
        return [self._add(TorrentJob(secrets.token_hex(8), drive, drive_name, parent_id, magnet_name(m), magnet=m))
                for m in magnets]

    def add_file(self, drive: Drive, drive_name: str, parent_id: str | None, data: bytes, filename: str) -> TorrentJob:
        self._check(drive, parent_id)
        if not data.startswith(b"d") or b"4:info" not in data:
            raise TorrentError("that isn't a .torrent file")
        name = filename.removesuffix(".torrent").replace("/", "_")[:255] or "torrent"
        return self._add(TorrentJob(secrets.token_hex(8), drive, drive_name, parent_id, name, torrent=data))

    def _check(self, drive: Drive, parent_id: str | None) -> None:
        if self.aria2 is None:
            raise TorrentError("torrents need aria2c on the server (see TGDRIVE_TORRENTS)")
        self.store.list(drive, parent_id)   # NotFound, or StorageError if it isn't a folder

    def _add(self, job: TorrentJob) -> TorrentJob:
        self._jobs[job.id] = job
        self._start(job)
        return job

    def has(self, job_id: str) -> bool:
        return job_id in self._jobs

    def list(self) -> list[dict]:
        now = time.monotonic()
        for job in list(self._jobs.values()):
            if job.status in ("done", "cancelled") and job.finished_at and now - job.finished_at > KEEP_FINISHED:
                self._jobs.pop(job.id, None)
        return [self.describe(j) for j in self._jobs.values()]

    async def cancel(self, job_id: str) -> None:
        job = self._get(job_id)
        if job.status in ACTIVE and job.task is not None:
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)

    def retry(self, job_id: str) -> None:
        job = self._get(job_id)
        if job.status not in ("error", "cancelled"):
            raise StorageError("only a torrent that stopped can be tried again")
        job.status, job.error, job.speed, job.finished_at = "queued", None, None, None
        self._start(job)

    async def dismiss(self, job_id: str | None = None) -> None:
        jobs = [self._get(job_id)] if job_id else list(self._jobs.values())
        for job in jobs:
            if job.status in ACTIVE:
                if job_id:
                    raise StorageError("cancel the torrent first")
                continue
            await self._clean(job)
            self._jobs.pop(job.id, None)

    def rename_drive(self, old: str, new: str) -> None:
        for job in self._jobs.values():
            if job.drive_name == old:
                job.drive_name = new

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.aria2 is not None:
            await self.aria2.stop()

    def describe(self, job: TorrentJob) -> dict:
        wait = job.wait if job.status == "finishing" else None
        return {
            "id": job.id,
            "kind": "torrent",
            "drive": job.drive_name,
            "parent_id": job.parent_id,
            "name": job.name,
            "url": (job.magnet or f"{job.name}.torrent")[:2000],
            "status": job.status,
            "size": job.size,
            "sent": job.sent,
            "stored": job.stored,
            "speed": job.speed,
            "note": job.note,
            "until": job.until and job.until * 1000,
            "wait": wait and {"reason": wait.reason, "attempt": wait.attempt, "attempts": wait.attempts,
                              "until": job.wait_until * 1000},
            "error": job.error,
            "entry": job.entry_id,
        }

    # --- running

    def _get(self, job_id: str) -> TorrentJob:
        job = self._jobs.get(job_id)
        if job is None:
            raise NotFound("no such torrent")
        return job

    def _start(self, job: TorrentJob) -> None:
        task = asyncio.create_task(self._run(job))
        job.task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, job: TorrentJob) -> None:
        try:
            if not job.downloaded:
                await self._download(job)
            await self._store_all(job)
        except asyncio.CancelledError:
            job.status = "cancelled"
            await self._clean(job)
            raise
        except (TorrentError, Aria2Error) as e:
            why = str(e)
            job.status, job.error = "error", why[:1].upper() + why[1:]
            await self._forget_download(job)
        except Exception as e:
            log.warning("torrent %s failed", job.name, exc_info=True)
            job.status, job.error = "error", f"Torrent failed: {e}"
            await self._forget_download(job)
        else:
            job.status = "done"
            await self._clean(job)
        finally:
            job.speed = None
            job.note = job.until = None
            job.wait = None
            job.finished_at = time.monotonic()

    async def _download(self, job: TorrentJob) -> None:
        aria2 = self.aria2
        assert aria2 is not None
        folder = self._folder(job)
        os.makedirs(folder, exist_ok=True)
        job.status, job.note = "uploading", "Starting"
        # Added again after a retry: aria2 picks up what it already has from its control file.
        job.gid = await (aria2.add_magnet(job.magnet, folder) if job.magnet else aria2.add_torrent(job.torrent, folder))
        checked = False
        while True:
            st = await aria2.status(job.gid)
            if st.get("followedBy"):
                # A magnet's details have come: the torrent itself is a new download.
                old, job.gid = job.gid, st["followedBy"][0]
                await aria2.remove(old)
                continue
            info = (st.get("bittorrent") or {}).get("info") or {}
            metadata = not info
            if info.get("name"):
                job.name = info["name"].replace("/", "_")[:255]
            total = int(st.get("totalLength") or 0)
            if not metadata and total > 0:
                job.size = total
                if not checked:
                    self._check_disk(folder, total)
                    checked = True
            job.sent = int(st.get("completedLength") or 0) if not metadata else 0
            job.speed = float(st.get("downloadSpeed") or 0) if not metadata else None
            peers, seeders = int(st.get("connections") or 0), int(st.get("numSeeders") or 0)
            state = st.get("status")
            if state == "complete":
                break
            if state == "error":
                raise TorrentError(st.get("errorMessage") or "aria2 couldn't download it")
            if state == "removed":
                raise asyncio.CancelledError
            if state == "waiting":
                job.note = "Waiting for another torrent to finish"
            elif metadata:
                job.note = f"Getting the torrent's details from {peers} peers" if peers else "Looking for peers"
            elif peers == 0:
                job.note = "Looking for peers"
            else:
                job.note = f"{peers} peers, {seeders} seeding"
            await asyncio.sleep(self.poll)
        job.files = []
        for f in st.get("files") or []:
            if f.get("selected", "true") != "true" or not f.get("path"):
                continue
            rel = os.path.relpath(f["path"], folder)
            if rel.startswith(".."):
                raise TorrentError(f"a file is outside the torrent's folder: {f['path']}")
            job.files.append((rel, int(f.get("length") or 0)))
        await aria2.remove(job.gid)
        job.gid = None
        job.downloaded = True
        job.sent = job.size = sum(n for _, n in job.files)
        job.speed = None

    @staticmethod
    def _check_disk(folder: str, total: int) -> None:
        free = shutil.disk_usage(folder).free
        if free < total + DISK_SPARE:
            mib = 1024 * 1024
            raise TorrentError(f"not enough disk space on the server: it needs {total // mib} MiB "
                               f"and has {free // mib} MiB free")

    async def _store_all(self, job: TorrentJob) -> None:
        store, drive = self.store, job.drive
        folder = self._folder(job)
        job.status, job.note = "finishing", None
        several = len(job.files) != 1 or os.sep in job.files[0][0]
        if several and job.top_id is None:
            top = job.files[0][0].split(os.sep)[0] if job.files and os.sep in job.files[0][0] else job.name
            top = store.free_name(drive, job.parent_id, top)
            job.top_id = store.mkdir(drive, job.parent_id, top)
            job.entry_id = job.top_id
        for rel, length in job.files:
            if rel in job.stored_paths:
                continue
            parts = rel.split(os.sep)
            parent = job.parent_id
            if several:
                parent = job.top_id
                inner = parts[1:] if len(parts) > 1 else parts
                for name in inner[:-1]:
                    parent = store.mkdir(drive, parent, name, exist_ok=True)
                parts = inner
            node_id = await self._store_one(job, os.path.join(folder, rel), parent, parts[-1], length)
            job.stored_paths.add(rel)
            if not several:
                job.entry_id = node_id
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder, rel))   # the disk space goes back as it goes
            if self.on_done is not None:
                try:
                    self.on_done(drive, store.stat(drive, node_id))
                except Exception:
                    log.warning("after storing %s", rel, exc_info=True)

    async def _store_one(self, job: TorrentJob, path: str, parent: str | None, name: str, length: int) -> str:
        failures = 0
        before = job.stored
        while True:
            job.stored = before
            name_here = self.store.free_name(job.drive, parent, name)
            token = on_wait.set(job.waiting)
            try:
                return await self.store.upload(job.drive, parent, name_here, self._read(job, path))
            except TransportUnavailable as e:
                failures += 1
                if failures >= MAX_TRIES:
                    raise TorrentError(str(e)) from e
                delay = min(120.0, self.retry_base * 2 ** (failures - 1))
                job.status, job.note, job.until = "retrying", str(e), time.time() + delay
                await asyncio.sleep(delay)
                job.status, job.note, job.until = "finishing", None, None
            finally:
                on_wait.reset(token)
                job.wait = None

    async def _read(self, job: TorrentJob, path: str) -> AsyncIterator[bytes]:
        with open(path, "rb") as f:
            while True:
                piece = await asyncio.to_thread(f.read, 1024 * 1024)
                if not piece:
                    return
                job.stored += len(piece)
                yield piece

    async def _forget_download(self, job: TorrentJob) -> None:
        """Stops aria2 working on it, keeping what it has for a retry."""
        if job.gid is not None and self.aria2 is not None:
            gid, job.gid = job.gid, None
            with contextlib.suppress(Exception):
                await self.aria2.remove(gid)

    async def _clean(self, job: TorrentJob) -> None:
        await self._forget_download(job)
        job.downloaded = False
        job.files, job.stored_paths, job.top_id = [], set(), None
        await asyncio.to_thread(shutil.rmtree, self._folder(job), True)
