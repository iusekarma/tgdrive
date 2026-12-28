"""Files fetched by the server from links, then stored like any upload.

Paste links, or curl commands (a browser's "Copy as cURL" carries the
cookies and headers a download needs), and the server downloads each one and
stores it in the drive. Nothing passes through the browser, so the tab can
be closed while it runs.

When the size is known up front the file goes in as a resumable upload: a
dropped connection asks the site for the rest (a Range request), or for the
whole file again if the site can't do ranges, and only what isn't stored yet
is kept. When it isn't known, a failed attempt starts over.

Jobs are kept in the database, sealed with their drive's key (see
jobstore), with what is on the server's disk. After a restart each carries
on once its drive is open again, from the part already stored and the part
already on disk.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import email.message
import logging
import mimetypes
import os
import re
import secrets
import shutil
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from urllib.parse import unquote, urlencode, urlsplit, urlunsplit

import httpx

from .jobstore import JobStore
from .livesheets import Live, LiveSheets
from .storage import Drive, Entry, Gone, NotFound, Storage, StorageError, TransportUnavailable
from .transport import IMPORT, Wait, on_wait, send_priority

log = logging.getLogger("tgdrive.urlimport")

#: Tries in a row without getting further before a job gives up.
MAX_TRIES = 8
#: Finished jobs are forgotten after this long, if nobody dismissed them.
KEEP_FINISHED = 24 * 3600
#: The most links one paste may hold.
MAX_PER_PASTE = 500

#: Headers we set ourselves, or that would break a download that is resumed.
_DROPPED = {"host", "content-length", "accept-encoding", "connection", "range", "if-range",
            "transfer-encoding", "te", "upgrade", "keep-alive", "expect"}


class PasteError(ValueError):
    """A line of the paste that can't be used, and why."""


@dataclass
class Source:
    """One thing to download: the request to make for it."""
    url: str
    method: str = "GET"
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes | None = None
    verify: bool = True   # curl -k turns certificate checks off


# --- reading the paste -------------------------------------------------------

_ANSI = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "a": "\a", "b": "\b",
         "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v", "?": "?"}


def _split_words(line: str) -> list[str]:
    """Splits a shell command line into words, as bash would: '...', "...",
    $'...' and backslash escapes. Unbalanced quotes run to the end."""
    words: list[str] = []
    cur: list[str] = []
    in_word = False
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c in " \t\r\n":
            if in_word:
                words.append("".join(cur))
                cur, in_word = [], False
            i += 1
            continue
        in_word = True
        if c == "\\" and i + 1 < n:
            cur.append(line[i + 1])
            i += 2
        elif c == "'":
            end = line.find("'", i + 1)
            end = n if end < 0 else end
            cur.append(line[i + 1:end])
            i = end + 1
        elif c == "$" and i + 1 < n and line[i + 1] == "'":
            i += 2
            while i < n and line[i] != "'":
                if line[i] == "\\" and i + 1 < n:
                    e = line[i + 1]
                    if e in _ANSI:
                        cur.append(_ANSI[e])
                        i += 2
                    elif e in "xuU":
                        width = {"x": 2, "u": 4, "U": 8}[e]
                        m = re.match(r"[0-9a-fA-F]{1,%d}" % width, line[i + 2:])
                        if m:
                            cur.append(chr(int(m.group(), 16)))
                            i += 2 + len(m.group())
                        else:
                            cur.append("\\" + e)
                            i += 2
                    elif e in "01234567":
                        m = re.match(r"[0-7]{1,3}", line[i + 1:])
                        cur.append(chr(int(m.group(), 8)))
                        i += 1 + len(m.group())
                    else:
                        cur.append("\\" + e)
                        i += 2
                else:
                    cur.append(line[i])
                    i += 1
            i += 1
        elif c == '"':
            i += 1
            while i < n and line[i] != '"':
                if line[i] == "\\" and i + 1 < n and line[i + 1] in '"\\$`\n':
                    cur.append(line[i + 1])
                    i += 2
                else:
                    cur.append(line[i])
                    i += 1
            i += 1
        else:
            cur.append(c)
            i += 1
    if in_word:
        words.append("".join(cur))
    return words


#: curl options that take a value; the rest of what curl accepts is ignored.
_TAKES_VALUE = {
    "-H", "--header", "-A", "--user-agent", "-e", "--referer", "-b", "--cookie", "-u", "--user",
    "-X", "--request", "-d", "--data", "--data-raw", "--data-binary", "--data-ascii", "--data-urlencode",
    "--url", "-F", "--form", "--form-string", "-o", "--output", "-m", "--max-time", "--connect-timeout",
    "--retry", "--retry-delay", "--retry-max-time", "-w", "--write-out", "-x", "--proxy", "-r", "--range",
    "-c", "--cookie-jar", "-T", "--upload-file", "-K", "--config", "--limit-rate", "-C", "--continue-at",
    "--max-redirs", "--resolve", "--connect-to", "--cacert", "--capath", "-E", "--cert", "--key",
    "--interface", "--dns-servers", "--output-dir", "-z", "--time-cond", "-Y", "--speed-limit",
    "-y", "--speed-time", "--proto", "--proto-redir", "--tls-max", "--ciphers", "--oauth2-bearer",
}
_SHORT_WITH_VALUE = {o[1] for o in _TAKES_VALUE if len(o) == 2}


def _options(words: list[str]) -> list[tuple[str, str | None]]:
    """curl's arguments as (option, value) pairs; a URL is ("", url)."""
    out: list[tuple[str, str | None]] = []
    i = 0
    while i < len(words):
        w = words[i]
        i += 1
        if w.startswith("--"):
            name, eq, val = w.partition("=")
            if name in _TAKES_VALUE:
                if not eq:
                    val = words[i] if i < len(words) else ""
                    i += 1
                out.append((name, val))
            else:
                out.append((w, None))
        elif w.startswith("-") and len(w) > 1:
            # Short options may be bunched (-sSL) and take their value attached (-HAccept:x).
            j = 1
            while j < len(w):
                ch = w[j]
                if ch in _SHORT_WITH_VALUE:
                    val = w[j + 1:]
                    if not val:
                        val = words[i] if i < len(words) else ""
                        i += 1
                    out.append(("-" + ch, val))
                    break
                out.append(("-" + ch, None))
                j += 1
        else:
            out.append(("", w))
    return out


def _with_scheme(url: str) -> str:
    """curl takes a URL without a scheme as http://."""
    return url if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", url) else "http://" + url


def _check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise PasteError(f"only http and https links can be fetched: {url[:200]}")
    return url


def parse_curl(command: str) -> Source:
    """A curl command line (bash or cmd style) as the request it makes."""
    if re.search(r'\^"', command):
        command = re.sub(r"\^(.)", r"\1", command)   # Windows cmd's escapes, from "Copy as cURL (cmd)"
    words = _split_words(command)
    if not words or words[0].lower() not in ("curl", "curl.exe"):
        raise PasteError("not a curl command")
    url = None
    method = None
    headers: list[tuple[str, str]] = []
    data: list[str] = []
    get = False
    verify = True
    for opt, val in _options(words[1:]):
        if opt in ("", "--url"):
            if val and val not in (";", "&", "&&", "|"):
                url = url or val
        elif opt in ("-H", "--header"):
            if val and not val.startswith("@"):
                name, colon, value = val.partition(":")
                if colon and value.strip():
                    headers.append((name.strip(), value.strip()))
        elif opt in ("-A", "--user-agent"):
            headers.append(("User-Agent", val or ""))
        elif opt in ("-e", "--referer"):
            headers.append(("Referer", (val or "").removesuffix(";auto")))
        elif opt in ("-b", "--cookie"):
            if val and "=" in val:   # without one it names a cookie file
                headers.append(("Cookie", val))
        elif opt in ("-u", "--user"):
            token = base64.b64encode((val or "").encode()).decode()
            headers.append(("Authorization", f"Basic {token}"))
        elif opt == "--oauth2-bearer":
            headers.append(("Authorization", f"Bearer {val}"))
        elif opt in ("-X", "--request"):
            method = (val or "GET").upper()
        elif opt in ("-d", "--data", "--data-raw", "--data-binary", "--data-ascii", "--data-urlencode"):
            val = val or ""
            if val.startswith("@") and opt != "--data-raw":
                raise PasteError("curl reads its data from a file here, which the server doesn't have")
            if opt == "--data-urlencode":
                name, eq, value = val.partition("=")
                val = urlencode({name: value}) if eq else urlencode({"": val})[1:]
            elif opt in ("-d", "--data", "--data-ascii"):
                val = val.replace("\r", "").replace("\n", "")
            data.append(val)
        elif opt in ("-G", "--get"):
            get = True
        elif opt in ("-k", "--insecure"):
            verify = False
        elif opt in ("-F", "--form", "--form-string", "-T", "--upload-file"):
            raise PasteError("curl commands that upload a form or a file can't be used")
    if not url:
        raise PasteError("the curl command has no URL")
    url = _check_url(_with_scheme(url))
    body = None
    if data:
        joined = "&".join(data)
        if get:
            parts = urlsplit(url)
            query = f"{parts.query}&{joined}" if parts.query else joined
            url = urlunsplit(parts._replace(query=query))
        else:
            body = joined.encode()
            method = method or "POST"
            if not any(k.lower() == "content-type" for k, _ in headers):
                headers.append(("Content-Type", "application/x-www-form-urlencoded"))
    headers = [(k, v) for k, v in headers if k.lower() not in _DROPPED and not k.startswith(":")]
    return Source(url, method or "GET", headers, body, verify)


_URL = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)


def parse_paste(text: str) -> tuple[list[Source], list[str]]:
    """Links and curl commands, any number of each, one per line (a curl
    command may run over several lines ending in a backslash, as browsers
    copy them). Returns what to fetch, and why anything else was left out."""
    # Continued lines (bash \, cmd ^, PowerShell `) become one.
    text = re.sub(r"[\\^`][ \t]*\r?\n", " ", text)
    sources: list[Source] = []
    problems: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.match(r"^curl(\.exe)?\s", line, re.IGNORECASE):
            line = re.sub(r"\s*(;|&&?)\s*$", "", line)   # "Copy all as cURL" separators
            try:
                sources.append(parse_curl(line))
            except PasteError as e:
                problems.append(str(e))
            continue
        found = [m.group().rstrip(".,;:!?)]}>") for m in _URL.finditer(line)]
        if not found:
            problems.append(f"no link in: {line[:120]}")
        for url in found:
            sources.append(Source(url))
    if len(sources) > MAX_PER_PASTE:
        raise PasteError(f"at most {MAX_PER_PASTE} links at a time")
    return sources, problems


# --- naming ------------------------------------------------------------------

def _clean_name(name: str) -> str:
    name = re.sub(r'[\x00-\x1f\x7f/\\]', "_", name).strip().strip(".").strip()
    if not name:
        return ""
    if len(name) > 255:
        stem, dot, ext = name.rpartition(".")
        if dot and 0 < len(ext) <= 16:
            name = stem[:254 - len(ext)] + "." + ext
        else:
            name = name[:255]
    return name


def name_from_url(url: str) -> str:
    parts = urlsplit(url)
    last = unquote(parts.path.rstrip("/").rpartition("/")[2])
    return _clean_name(last) or _clean_name(parts.hostname or "") or "download"


def name_for(response: httpx.Response) -> str:
    """What the site calls the file (Content-Disposition), or the last part of
    the URL it ended up at, with an extension from its type if it has none."""
    name = ""
    disposition = response.headers.get("content-disposition")
    if disposition:
        msg = email.message.Message()
        msg["content-disposition"] = disposition
        try:
            name = _clean_name(msg.get_filename() or "")
        except Exception:
            name = ""
    if not name:
        name = name_from_url(str(response.url))
    if "." not in name.lstrip("."):
        kind = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        ext = mimetypes.guess_extension(kind) if kind and kind != "application/octet-stream" else None
        if ext:
            name = _clean_name(name + ext)
    return name


# --- jobs --------------------------------------------------------------------

class _Retry(Exception):
    """Worth trying again; the message says what went wrong."""


class _Fail(Exception):
    """Not worth trying again."""


class _Again(Exception):
    """Start the attempt over now. Not a failure."""


class _Changed(Exception):
    """The file on the site isn't the one partly downloaded."""


ACTIVE = frozenset({"queued", "uploading", "finishing", "retrying"})

#: How a file gets from the site to Telegram: "stream" sends it on as it
#: arrives; "disk" downloads it to the server's disk at full speed while a
#: second task stores it from there; "auto" lets the server choose.
MODES = ("auto", "disk", "stream")
#: In "auto", a file at least this big goes via disk, when it fits.
DISK_MIN = 64 * 1024 * 1024
#: Disk left free beyond the file.
DISK_SPARE = 256 * 1024 * 1024
#: Bytes gathered before each write to disk.
_SPOOL_WRITE = 1024 * 1024

_SPOOL_FILE = re.compile(r"^[0-9a-f]{16}\.part$")


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


class Spool:
    """The download on the server's disk: bytes `base` to `end` of the file
    are in `path`. One task writes, another reads behind it."""

    def __init__(self, path: str, base: int, resume: bool = False):
        """With `resume`, the file is what a run before a restart left, and goes on from its end."""
        self.path, self.base, self.end = path, base, base
        self.complete = False
        self.error: str | None = None   # the download gave up, and why
        self._buf = bytearray()
        self._file = open(path, "ab" if resume else "wb")
        if resume:
            self.end = base + self._file.tell()
        self._changed = asyncio.Event()

    @property
    def pending(self) -> int:
        return len(self._buf)

    def drop_pending(self) -> None:
        """Forgets what was gathered but not written, as a stopped download leaves it."""
        self._buf.clear()

    async def write(self, data: bytes) -> None:
        self._buf += data
        if len(self._buf) >= _SPOOL_WRITE:
            await self.flush()

    async def flush(self) -> None:
        if not self._buf:
            return
        data = bytes(self._buf)
        self._buf.clear()

        def put():
            self._file.write(data)
            self._file.flush()
        await asyncio.to_thread(put)
        self.end += len(data)
        self._changed.set()

    def finish(self) -> None:
        self.complete = True
        self._changed.set()

    def fail(self, why: str) -> None:
        self.error = why
        self._changed.set()

    def close(self) -> None:
        self._file.close()
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.path)

    def release(self) -> None:
        """Closes the file and leaves it, for after a restart."""
        self._file.close()

    async def read(self, start: int) -> AsyncIterator[bytes]:
        """The file from `start`, as it arrives. Raises _Fail if the download
        gives up before reaching the end."""
        if not self.base <= start <= self.end:
            raise _Again()
        with open(self.path, "rb") as f:
            f.seek(start - self.base)
            pos = start
            while True:
                if pos < self.end:
                    piece = await asyncio.to_thread(f.read, min(_SPOOL_WRITE, self.end - pos))
                    if not piece:
                        raise _Fail("The download on the server's disk is shorter than it should be.")
                    pos += len(piece)
                    yield piece
                elif self.complete:
                    return
                elif self.error is not None:
                    raise _Fail(self.error)
                else:
                    self._changed.clear()
                    await self._changed.wait()


@dataclass(eq=False)
class Job:
    id: str
    drive: Drive
    drive_name: str
    parent_id: str | None
    source: Source
    name: str
    status: str = "queued"       # queued, uploading, finishing, retrying, done, error, cancelled
    size: int | None = None      # None until known, and when the site doesn't say
    received: int = 0
    stored: int = 0
    speed: float | None = None
    note: str | None = None
    until: float | None = None   # when the next try is, seconds since the epoch
    wait: Wait | None = None
    wait_until: float = 0.0
    error: str | None = None
    entry_id: str | None = None
    upload_id: str | None = None   # the resumable upload, while there is one
    named: bool = False            # the name is the site's, not a guess from the link
    mode: str = "auto"             # what was asked for; see MODES
    using: str | None = None       # what this attempt does, "disk" or "stream", and why
    reason: str | None = None
    spool: Spool | None = None
    filler: asyncio.Task | None = None
    inner: asyncio.Task | None = None
    live: Live | None = None       # makes a video's previews while it is streamed
    switching: bool = False        # the attempt was stopped to start over another way
    wake: asyncio.Event = field(default_factory=asyncio.Event)   # ends a wait to try again
    batch: str | None = None       # those started together
    paused: bool = False           # waiting its turn, and passed over until resumed
    unpaused: asyncio.Event = field(default_factory=asyncio.Event)
    run_start: tuple[float, int] | None = None
    finished_at: float | None = None
    task: asyncio.Task | None = None

    def waiting(self, wait: Wait) -> None:
        self.wait, self.wait_until = wait, time.time() + wait.seconds


def _status_text(response: httpx.Response) -> str:
    return f"{response.status_code} {response.reason_phrase}".strip()


class UrlImports:
    """The jobs, run `parallel` at a time, oldest first.

    `on_done(drive, entry, path)` is told of each file stored; `path` is the
    whole file on disk, which it may move away, or None if it was streamed.
    `spool_dir` is where downloads go via disk; without one, every file is
    streamed. `make_room(folder, need)` frees what disk space it can and
    returns how much there is. `live` makes previews of videos while they
    are streamed."""

    def __init__(self, store: Storage, on_done: Callable[[Drive, Entry, str | None], None] | None = None,
                 parallel: int = 2, client: Callable[[bool], httpx.AsyncClient] | None = None,
                 retry_base: float = 2.0, spool_dir: str | None = None,
                 make_room: Callable[[str, int], int] | None = None, live: LiveSheets | None = None):
        self.store = store
        self.live = live
        self.on_done = on_done
        self.make_room = make_room or (lambda folder, need: shutil.disk_usage(folder).free)
        self.retry_base = retry_base
        self.spool_dir = spool_dir
        self._client = client or (lambda verify: httpx.AsyncClient(
            follow_redirects=True, verify=verify, timeout=httpx.Timeout(60, connect=30),
            headers={"User-Agent": "curl/8.10.1", "Accept": "*/*"}))
        self._jobs: dict[str, Job] = {}
        self._gate = asyncio.Semaphore(parallel)
        self._tasks: set[asyncio.Task] = set()
        self._stopping = False
        self.kept = JobStore(store.conn, "import")
        #: Drives with jobs from before a restart, read once the drive is open.
        self._kept_drives = self.kept.drives()
        if spool_dir:
            os.makedirs(spool_dir, exist_ok=True)
            keep = {job_id + ".part" for job_id in self.kept.ids()}
            for name in os.listdir(spool_dir):   # left by a restart; nothing else there is touched
                if _SPOOL_FILE.match(name) and name not in keep:
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(spool_dir, name))
        store.on_drive_opened.append(self.drive_opened)

    # --- what the API asks for

    def add(self, drive: Drive, drive_name: str, parent_id: str | None, sources: list[Source],
            mode: str = "auto", batch: str | None = None) -> list[Job]:
        if mode not in MODES:
            raise StorageError(f"mode is one of {', '.join(MODES)}")
        self.store.list(drive, parent_id)   # NotFound, or StorageError if it isn't a folder
        jobs = []
        for source in sources:
            job = Job(secrets.token_hex(8), drive, drive_name, parent_id, source, name_from_url(source.url),
                      mode=mode, batch=batch)
            self._jobs[job.id] = job
            self.kept.add(drive, job.id, self._setup(job), self._state(job))
            self._start(job)
            jobs.append(job)
        return jobs

    def list(self) -> list[dict]:
        self._sweep()
        return [self.describe(j) for j in self._jobs.values()]

    async def cancel(self, job_id: str) -> None:
        job = self._get(job_id)
        if job.status in ACTIVE and job.task is not None:
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)

    def pause(self, job_id: str) -> None:
        """Keeps a download waiting its turn from starting. In memory only: a restart lifts it."""
        job = self._get(job_id)
        if job.status != "queued":
            raise StorageError("only a download that hasn't started can be paused")
        job.paused = True
        job.unpaused.clear()

    def resume(self, job_id: str) -> None:
        job = self._get(job_id)
        job.paused = False
        job.unpaused.set()

    def retry(self, job_id: str) -> None:
        job = self._get(job_id)
        if job.status not in ("error", "cancelled"):
            raise StorageError("only a download that stopped can be tried again")
        job.status, job.error, job.speed, job.finished_at = "queued", None, None, None
        self._save(job)
        self._start(job)

    def set_mode(self, job_id: str, mode: str) -> None:
        """Changes how the file gets to Telegram. A download that is running
        starts its attempt over the new way, from what is already stored."""
        if mode not in MODES:
            raise StorageError(f"mode is one of {', '.join(MODES)}")
        job = self._get(job_id)
        if job.status in ("done", "cancelled"):
            raise StorageError("this download has stopped")
        if mode == job.mode:
            return
        job.mode = mode
        self._save(job)
        self._restart(job)

    def relink(self, job_id: str, source: Source) -> None:
        """A new link for the same file, when the old one stopped working: it
        goes on from what is on disk and in Telegram."""
        job = self._get(job_id)
        if job.status in ("done", "cancelled"):
            raise StorageError("this download has stopped; start it again with the new link")
        job.source = source
        self.kept.set_setup(job.drive, job.id, self._setup(job))
        if job.spool is not None:
            job.spool.error = None
        if job.status == "error":
            self.retry(job_id)
        else:
            self._restart(job)

    async def dismiss(self, job_id: str | None = None) -> None:
        """Forgets a stopped job, or with no id every stopped job. A failed
        job's stored part is let go."""
        jobs = [self._get(job_id)] if job_id else list(self._jobs.values())
        for job in jobs:
            if job.status in ACTIVE:
                if job_id:
                    raise StorageError("cancel the download first")
                continue
            await self._drop_upload(job)
            self._drop_spool(job)
            self._jobs.pop(job.id, None)
            self.kept.remove(job.id)

    def owns(self, upload_id: str) -> bool:
        """Whether the server is sending this upload itself, so no browser should offer to resume it."""
        return any(j.upload_id == upload_id for j in self._jobs.values())

    def rename_drive(self, old: str, new: str) -> None:
        for job in self._jobs.values():
            if job.drive_name == old:
                job.drive_name = new

    async def stop(self) -> None:
        """Stops every job where it is: each is kept, to carry on after the restart."""
        self._stopping = True
        with contextlib.suppress(ValueError):
            self.store.on_drive_opened.remove(self.drive_opened)
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        for job in self._jobs.values():
            if job.spool is not None:
                job.spool.release()

    # --- kept for after a restart

    @property
    def kept_drives(self) -> set[str]:
        """The drives with jobs from before a restart, not yet open."""
        return set(self._kept_drives)

    def drive_opened(self, drive: Drive) -> None:
        """Carries on with the drive's jobs from before a restart, the first time it is opened."""
        if drive.id not in self._kept_drives or self._stopping:
            return
        self._kept_drives.discard(drive.id)
        for job_id, setup, state in self.kept.load(drive, skip=set(self._jobs)):
            try:
                job = self._revive(drive, job_id, setup, state)
            except Exception:
                log.warning("could not carry on with a download from before the restart", exc_info=True)
                self.kept.remove(job_id)
                continue
            self._jobs[job.id] = job
            if job.status in ("error", "done"):
                job.finished_at = time.monotonic()
                if job.status == "done":
                    self.kept.remove(job.id)
                    self._drop_spool(job)
            else:
                self._start(job)
        log.info("carrying on with downloads from before the restart in drive %s", drive.name)

    def _revive(self, drive: Drive, job_id: str, setup: dict, state: dict) -> Job:
        body = setup.get("body")
        source = Source(setup["url"], setup.get("method", "GET"), [tuple(h) for h in setup.get("headers", [])],
                        base64.b64decode(body) if body is not None else None, setup.get("verify", True))
        job = Job(job_id, drive, drive.name, setup.get("parent_id"), source, state["name"],
                  status="error" if state.get("status") == "error" else "queued",
                  size=state.get("size"), error=state.get("error"), named=state.get("named", False),
                  mode=state.get("mode", "auto"), upload_id=state.get("upload_id"), batch=setup.get("batch"))
        if job.upload_id:
            try:
                job.stored = self.store.upload_state(drive, job.upload_id).stored
            except NotFound:
                with contextlib.suppress(NotFound):
                    entry = self.store.stat(drive, job.upload_id)
                    if entry.size == job.size:   # it was finished just before the restart
                        job.status, job.entry_id, job.upload_id = "done", entry.id, None
                        job.stored = job.received = entry.size
                job.upload_id = None   # or it didn't survive: _attempt starts over
        kept = state.get("spool")
        path = os.path.join(self.spool_dir, job.id + ".part") if self.spool_dir else None
        if kept and path and os.path.exists(path):
            job.spool = Spool(path, kept["base"], resume=True)
            if kept.get("complete") and (job.size is None or job.spool.end == job.size):
                job.spool.finish()
            job.received = job.spool.end
        elif path:
            with contextlib.suppress(FileNotFoundError):
                os.remove(path)
        return job

    @staticmethod
    def _setup(job: Job) -> dict:
        src = job.source
        return {"url": src.url, "method": src.method, "headers": [list(h) for h in src.headers],
                "body": base64.b64encode(src.body).decode() if src.body is not None else None,
                "verify": src.verify, "parent_id": job.parent_id, "batch": job.batch}

    @staticmethod
    def _state(job: Job) -> dict:
        spool = job.spool
        return {"name": job.name, "named": job.named, "size": job.size, "mode": job.mode,
                "upload_id": job.upload_id, "status": "error" if job.status == "error" else "queued",
                "error": job.error,
                "spool": spool and {"base": spool.base, "complete": spool.complete}}

    def _save(self, job: Job) -> None:
        if job.status in ("done", "cancelled") or self._jobs.get(job.id) is not job:
            return
        try:
            self.kept.set_state(job.drive, job.id, self._state(job))
        except Exception:
            log.warning("could not keep the progress of %s", job.name, exc_info=True)

    def describe(self, job: Job) -> dict:
        stored, wait, wait_until = job.stored, job.wait, job.wait_until
        if job.upload_id:
            try:
                state = self.store.upload_state(job.drive, job.upload_id)
                stored = max(stored, state.stored)
                if state.wait is not None and job.status in ACTIVE:
                    wait, wait_until = state.wait, time.time() + state.retry_in
            except (NotFound, StorageError):
                pass
        if job.status not in ("uploading", "finishing"):
            wait = None
        spool = job.spool
        return {
            "id": job.id,
            "drive": job.drive_name,
            "parent_id": job.parent_id,
            "name": job.name,
            "url": job.source.url[:2000],
            "status": job.status,
            "size": job.size,
            "sent": job.received,
            "stored": stored,
            "speed": job.speed,
            "note": job.note,
            "until": job.until and job.until * 1000,
            "wait": wait and {"reason": wait.reason, "attempt": wait.attempt, "attempts": wait.attempts,
                              "until": wait_until * 1000},
            "error": job.error,
            "paused": job.paused,
            "entry": job.entry_id,
            "mode": job.mode,
            "using": job.using,
            "reason": job.reason,
            "on_disk": spool.end - spool.base if spool else 0,
            "complete_on_disk": bool(spool and spool.complete),
            # The link stopped working while what came is still being stored.
            "link_error": spool.error if spool and job.status in ACTIVE else None,
        }

    # --- running

    def _get(self, job_id: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None:
            raise NotFound("no such download")
        return job

    def _sweep(self) -> None:
        now = time.monotonic()
        for job in list(self._jobs.values()):
            if job.status in ("done", "cancelled") and job.finished_at and now - job.finished_at > KEEP_FINISHED:
                self._jobs.pop(job.id, None)

    def _start(self, job: Job) -> None:
        task = asyncio.create_task(self._run(job))
        job.task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @staticmethod
    def _restart(job: Job) -> None:
        """Stops the attempt running, or the wait before the next, so the next starts at once."""
        if job.inner is not None and not job.inner.done():
            job.switching = True
            job.inner.cancel()
        job.wake.set()

    async def _run(self, job: Job) -> None:
        send_priority.set(IMPORT)   # this task's own context: behind uploads people wait on
        try:
            while True:
                async with self._gate:
                    if not job.paused:
                        await self._tries(job)
                        break
                await job.unpaused.wait()   # without holding a turn others could use
        except asyncio.CancelledError:
            if self._stopping:   # the server is stopping: kept as it is, to carry on after
                raise
            job.status = "cancelled"
            await self._drop_upload(job)
            self._drop_spool(job)
            self.kept.remove(job.id)
            raise
        except _Fail as e:
            job.status, job.error = "error", str(e)
            self._save(job)
        except Exception as e:
            log.warning("downloading %s failed", job.source.url, exc_info=True)
            job.status, job.error = "error", f"Download failed: {e}"
            self._save(job)
        else:
            job.status = "done"
            self._drop_spool(job)
            self.kept.remove(job.id)
        finally:
            job.speed = self._speed(job) if job.status == "done" else None
            job.paused = False
            job.note = job.until = None
            job.wait = None
            job.inner = None
            self._drop_live(job)
            job.finished_at = time.monotonic()

    async def _tries(self, job: Job) -> None:
        failures, progress = 0, job.stored
        async with self._client(job.source.verify) as client:
            while True:
                job.inner = asyncio.create_task(self._attempt(client, job))
                try:
                    await job.inner
                    return
                except asyncio.CancelledError:
                    task = asyncio.current_task()
                    if job.switching and not (task and task.cancelling()):
                        job.switching, failures = False, 0
                        continue
                    raise
                except _Again:
                    continue
                except (_Retry, httpx.TransportError, TransportUnavailable) as e:
                    why = str(e) or type(e).__name__
                    if isinstance(e, httpx.TransportError):
                        why = f"The connection to the site failed ({why})."
                if job.stored > progress:
                    failures, progress = 0, job.stored   # it got further: a new problem
                failures += 1
                if failures >= MAX_TRIES:
                    raise _Fail(why)
                delay = min(120.0, self.retry_base * 2 ** (failures - 1))
                job.status, job.note, job.until = "retrying", why, time.time() + delay
                job.speed = None
                job.wake.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(job.wake.wait(), delay)
                job.note = job.until = None

    async def _attempt(self, client: httpx.AsyncClient, job: Job) -> None:
        store, drive = self.store, job.drive
        stored = 0
        if job.upload_id:
            try:
                stored = store.upload_state(drive, job.upload_id).stored
            except NotFound:
                job.upload_id = None   # expired, or cancelled from elsewhere: start over
                job.stored = 0
        spool = job.spool
        if spool is not None and (job.mode == "stream" or spool.base > stored
                                  or (job.upload_id is None and spool.base != 0)):
            self._drop_spool(job)   # it doesn't join up with what is stored
            spool = None
        job.status, job.wait, job.note, job.until = "uploading", None, None, None

        if spool is not None and spool.complete:
            # All of it is on disk already: the link isn't needed again.
            job.received = spool.end
            node_id = await self._store_spooled(job, spool)
        else:
            if spool is not None:
                spool.drop_pending()
            start = spool.end if spool is not None else stored
            try:
                r, pieces, got = await self._open(client, job, start)
            except _Changed:
                await self._drop_upload(job)
                self._drop_spool(job)
                raise _Retry("The file changed on the site, so it starts again.") from None
            try:
                job.using, job.reason = self._choose(job, start)
                if job.using == "stream":
                    if spool is not None:
                        self._drop_spool(job)   # it asked for what follows the disk, not what is stored
                        raise _Again()
                    node_id = await self._stream(client, job, r, pieces, got)
                else:
                    self._drop_live(job)   # all of it will be on disk
                    if spool is None:
                        assert self.spool_dir
                        spool = job.spool = Spool(os.path.join(self.spool_dir, job.id + ".part"), start)
                        self._save(job)
                    spool.error = None
                    job.filler = asyncio.create_task(self._fill(client, job, spool, (r, pieces, start - got)))
                    r = None   # the filler has it now
                    try:
                        node_id = await self._store_spooled(job, spool)
                    finally:
                        filler, job.filler = job.filler, None
                        if filler is not None:
                            filler.cancel()
                            await asyncio.gather(filler, return_exceptions=True)
            finally:
                if r is not None:
                    await r.aclose()
        entry = store.stat(drive, node_id)
        job.entry_id = entry.id
        if self.live is not None and job.live is not None:
            live, job.live = job.live, None
            self.live.settle(live, drive, node_id, otherwise=True)
        if self.on_done is not None:
            spool = job.spool
            whole = spool is not None and spool.complete and spool.base == 0
            try:
                self.on_done(drive, entry, spool.path if whole else None)
            except Exception:
                log.warning("after storing %s", job.name, exc_info=True)

    def _choose(self, job: Job, start: int) -> tuple[str, str]:
        """Disk or stream, and why, in words for the person who asked."""
        if job.mode == "stream":
            return "stream", "You chose to send it straight to Telegram as it downloads."
        if not self.spool_dir:
            return "stream", "Downloading to disk first isn't set up on this server."
        free = shutil.disk_usage(self.spool_dir).free
        if job.size is None:
            if job.mode == "disk":
                return "disk", ("You chose to download it to disk first. The site didn't say how big it is, "
                                "so it stops if the disk fills up.")
            return "stream", ("The site didn't say how big it is, so there's no telling whether it fits "
                              "on the server's disk.")
        need = job.size - start
        if free < need + DISK_SPARE:
            free = self.make_room(self.spool_dir, need + DISK_SPARE)
        if free < need + DISK_SPARE:
            return "stream", (f"There isn't room on the server's disk for it "
                              f"({_size(need)} needed, {_size(free)} free).")
        if job.mode == "disk":
            return "disk", "You chose to download it to disk first."
        if job.size < DISK_MIN:
            return "stream", "It's small, so it goes straight to Telegram."
        return "disk", ("It's big, so it downloads to the server's disk at full speed while it's stored. "
                        "That way the link is needed for less time.")

    async def _open(self, client: httpx.AsyncClient, job: Job, start: int):
        """Asks the site for the file from `start`. Returns the response, its
        body, and where the body really starts (0 if the site can't do ranges)."""
        src = job.source
        headers = [*src.headers, ("Accept-Encoding", "identity")]
        if start:
            headers.append(("Range", f"bytes={start}-"))
        request = client.build_request(src.method, src.url, headers=headers, content=src.body)
        r = await client.send(request, stream=True)
        try:
            if r.status_code >= 400:
                text = f"The site answered {_status_text(r)}."
                if r.status_code in (408, 425, 429) or r.status_code >= 500:
                    raise _Retry(text)
                raise _Fail(text + (" The link may have expired, or need the cookies a curl command carries."
                                    if r.status_code in (401, 403, 404, 410) else ""))
            encoded = r.headers.get("content-encoding", "identity").lower() not in ("identity", "")
            pieces = r.aiter_bytes() if encoded else r.aiter_raw()
            length = None if encoded else _int(r.headers.get("content-length"))
            got = 0
            if start and r.status_code == 206:
                got, total = _content_range(r.headers.get("content-range"))
                if got is None or got > start:
                    raise _Retry("The site sent a different part than asked for.")
                if job.size is not None and total != job.size:
                    raise _Changed()
            elif start and job.size is not None and length is not None and length != job.size:
                raise _Changed()
            kept = job.upload_id is not None or (job.spool is not None and job.spool.end > 0)
            if not kept:   # nothing of it yet: the site's name and size go
                if not job.named:
                    job.name, job.named = name_for(r), True
                job.size = length
                self._save(job)
            return r, pieces, got
        except BaseException:
            await r.aclose()
            raise

    async def _part(self, client: httpx.AsyncClient, job: Job, start: int, end: int) -> AsyncIterator[bytes]:
        """Bytes [start, end) of the file, from the site, beside its download."""
        r, pieces, got = await self._open(client, job, start)
        try:
            if got != start:
                raise OSError("the site can't send a part of the file")
            async for piece in pieces:
                piece = piece[:end - start]
                start += len(piece)
                yield piece
                if start >= end:
                    return
        finally:
            await r.aclose()

    @staticmethod
    def _drop_live(job: Job) -> None:
        if job.live is not None:
            job.live.close()
            job.live = None

    async def _stream(self, client: httpx.AsyncClient, job: Job, r: httpx.Response, pieces, got: int) -> str:
        """Sends the file on to Telegram as it arrives."""
        store, drive = self.store, job.drive
        job.received = got
        job.run_start = (time.monotonic(), got)
        source = self._counted(job, pieces)
        if job.size is not None:
            if job.upload_id is None:
                job.name = store.free_name(drive, job.parent_id, job.name)
                job.upload_id = store.start_upload(drive, job.parent_id, job.name, job.size, job=job.id)
                self._save(job)
            if self.live is not None and job.live is None and got == 0 and job.source.method == "GET":
                job.live = self.live.start(job.name, job.size, lambda a, b: self._part(client, job, a, b),
                                           drive=drive)
            if job.live is not None:
                source = job.live.through(got, source)
            try:
                done = await store.write_upload(drive, job.upload_id, got, source)
            except Gone:
                job.upload_id = None
                raise _Fail("The part already stored was discarded.") from None
            job.stored = store.upload_state(drive, job.upload_id).stored if not done else job.size
            if not done:
                raise _Retry("The site stopped sending before the end.")
            node_id, job.upload_id = job.upload_id, None
            return node_id
        job.name = store.free_name(drive, job.parent_id, job.name)
        token = on_wait.set(job.waiting)
        try:
            node_id = await store.upload(drive, job.parent_id, job.name, source)
        finally:
            on_wait.reset(token)
        job.size = job.stored = job.received
        return node_id

    async def _fill(self, client: httpx.AsyncClient, job: Job, spool: Spool, opened) -> None:
        """Downloads to disk as fast as the site sends, trying again on its
        own when the connection drops, from what is already on disk."""
        failures, progress = 0, spool.end
        r, pieces, skip = opened
        checked = spool.end
        while True:
            try:
                if r is None:
                    r, pieces, got = await self._open(client, job, spool.end)
                    skip = spool.end - got
                job.run_start = (time.monotonic(), spool.end)
                try:
                    async for piece in pieces:
                        if skip:
                            cut = min(skip, len(piece))
                            piece, skip = piece[cut:], skip - cut
                            if not piece:
                                continue
                        await spool.write(piece)
                        job.received = spool.end + spool.pending
                        job.speed = self._speed(job)
                        if job.size is None and spool.end - checked >= 64 * 1024 * 1024:
                            checked = spool.end
                            if self.make_room(self.spool_dir, DISK_SPARE // 2) < DISK_SPARE // 2:
                                raise _Fail("The server's disk is full.")
                        if job.size is not None and job.received > job.size:
                            raise _Fail("The site sent more than it said it would.")
                finally:
                    await r.aclose()
                    r = None
                await spool.flush()
                if job.size is not None and spool.end < job.size:
                    raise _Retry("The site stopped sending before the end.")
                spool.finish()
                self._save(job)
                job.speed = None
                if job.status == "uploading":
                    job.status = "finishing"
                return
            except _Changed:
                await spool.flush()
                spool.fail("The file changed on the site.")
                return
            except _Fail as e:
                await spool.flush()
                spool.fail(str(e))
                return
            except (_Retry, httpx.TransportError) as e:
                why = str(e) or type(e).__name__
                if isinstance(e, httpx.TransportError):
                    why = f"The connection to the site failed ({why})."
            await spool.flush()   # keep what came
            if spool.end > progress:
                failures, progress = 0, spool.end
            failures += 1
            if failures >= MAX_TRIES:
                spool.fail(why)
                return
            delay = min(120.0, self.retry_base * 2 ** (failures - 1))
            job.speed = None
            job.note, job.until = f"Download interrupted: {why}", time.time() + delay
            await asyncio.sleep(delay)
            job.note = job.until = None

    async def _store_spooled(self, job: Job, spool: Spool) -> str:
        """Stores the file from disk, behind the download. Telegram failures
        are tried again from what is stored; the link isn't needed for that."""
        store, drive = self.store, job.drive
        failures = 0
        if job.size is None:
            while True:
                name = store.free_name(drive, job.parent_id, job.name)
                token = on_wait.set(job.waiting)
                job.stored = 0
                try:
                    node_id = await store.upload(drive, job.parent_id, name, self._tracked(job, spool.read(0)))
                    job.name = name
                    job.size = job.stored = spool.end
                    return node_id
                except TransportUnavailable as e:
                    failures += 1
                    if failures >= MAX_TRIES:
                        raise _Fail(str(e)) from e
                    await self._wait_telegram(job, str(e), failures)
                finally:
                    on_wait.reset(token)
        if job.upload_id is None:
            job.name = store.free_name(drive, job.parent_id, job.name)
            job.upload_id = store.start_upload(drive, job.parent_id, job.name, job.size, job=job.id)
            self._save(job)
        progress = -1
        while True:
            try:
                stored = store.upload_state(drive, job.upload_id).stored
            except NotFound:
                job.upload_id = None
                raise _Retry("The part already stored expired, so it starts again.") from None
            if stored > progress:
                failures, progress = 0, stored
            job.stored = stored
            try:
                done = await store.write_upload(drive, job.upload_id, stored, spool.read(stored))
            except Gone:
                job.upload_id = None
                raise _Fail("The part already stored was discarded.") from None
            except TransportUnavailable as e:
                failures += 1
                if failures >= MAX_TRIES:
                    raise _Fail(str(e)) from e
                await self._wait_telegram(job, str(e), failures)
                continue
            if not done:
                raise _Fail("The download ended before the size the site gave.")
            node_id, job.upload_id = job.upload_id, None
            job.stored = job.size
            return node_id

    async def _wait_telegram(self, job: Job, why: str, failures: int) -> None:
        delay = min(120.0, self.retry_base * 2 ** (failures - 1))
        job.status, job.note, job.until = "retrying", why, time.time() + delay
        await asyncio.sleep(delay)
        job.note = job.until = None
        job.status = "finishing" if job.spool and job.spool.complete else "uploading"

    @staticmethod
    async def _tracked(job: Job, pieces: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        async for piece in pieces:
            job.stored += len(piece)
            yield piece

    async def _counted(self, job: Job, pieces: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        async for piece in pieces:
            job.received += len(piece)
            job.speed = self._speed(job)
            if job.size is not None and job.received >= job.size:
                job.status = "finishing"
            yield piece

    @staticmethod
    def _speed(job: Job) -> float | None:
        if job.run_start is None:
            return None
        at, start = job.run_start
        took = time.monotonic() - at
        return (job.received - start) / took if took >= 1 else None

    async def _drop_upload(self, job: Job) -> None:
        if not job.upload_id:
            return
        upload_id, job.upload_id = job.upload_id, None
        job.stored = 0
        self._save(job)
        try:
            await self.store.cancel_upload(job.drive, upload_id)
        except (NotFound, Gone):
            pass
        except Exception:
            log.warning("could not discard the part of %s already stored", job.name, exc_info=True)

    def _drop_spool(self, job: Job) -> None:
        if job.spool is not None:
            job.spool.close()
            job.spool = None
            self._save(job)


def _int(value: str | None) -> int | None:
    try:
        n = int(value) if value is not None else None
    except ValueError:
        return None
    return n if n is not None and n >= 0 else None


def _content_range(value: str | None) -> tuple[int | None, int | None]:
    m = re.match(r"^\s*bytes\s+(\d+)-\d+/(\d+|\*)\s*$", value or "")
    if not m:
        return None, None
    return int(m.group(1)), None if m.group(2) == "*" else int(m.group(2))
