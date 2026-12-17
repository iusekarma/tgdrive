"""Telegram Bot API transport: one channel message per blob.

Uses the cloud Bot API, where a bot can upload 50 MB but only download
20 MB, so 20 MB is the effective blob ceiling.

The bot must be a channel admin with: post messages, delete messages,
and edit messages (needed to pin the database snapshot).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections import defaultdict, deque
from typing import AsyncIterator, Callable

import httpx

from .base import BlobRef, Transport, Wait, report_wait
from .schedule import BACKGROUND, SNAPSHOT, PriorityGate

SNAPSHOT_CAPTION = "tgdrive-snapshot"
MAX_ATTEMPTS = 6
DELETE_BATCH = 100  # the most deleteMessages accepts in one call
FILE_URL_TTL = 30 * 60   # Telegram promises download links last at least an hour
FILE_URL_CACHE = 1000
#: Methods that post a message: Telegram's flood limits for a chat are on these.
POSTING = frozenset({"sendDocument", "forwardMessage"})
#: Failures after the request went out whole: Telegram may have posted the
#: message even so. (A connection that never opened, or broke while the
#: file was still going up, posted nothing.)
AMBIGUOUS = (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError)
#: After a send that may have posted a copy, how long to let the sends going
#: at the same time answer before looking for the copy, and how many
#: messages to look at, newest first.
DUPLICATE_DELAY = 10.0
DUPLICATE_LOOK = 20
#: Message ids this server posted lately, so the look skips them.
RECENT_IDS = 512

log = logging.getLogger("tgdrive.telegram")


class TelegramError(Exception):
    pass


class TelegramTransport(Transport):
    max_blob_size = 20 * 1000 * 1000
    ranges = True   # its file server honours HTTP Range

    def __init__(self, token: str, chat_id: str, api_base: str = "https://api.telegram.org",
                 parallel_sends: int = 3):
        self.token = token
        self.chat_id = chat_id
        self.api_base = api_base.rstrip("/")
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=30.0))
        self._urls: dict[str, tuple[str, float]] = {}   # file_id -> (download link, good until)
        #: Uploads in flight at once, whoever asks; see schedule.py.
        self.sends = PriorityGate(parallel_sends)
        #: When Telegram says to wait, everyone waits, not just the call it told:
        #: until then (time.monotonic) for posting, and for every other method.
        self._posting_after = 0.0
        self._calls_after = 0.0
        #: Likewise for the file server, when a range request gets a 429.
        self._files_after = 0.0
        #: The newest message id seen posted, and the ids posted lately (see _find_duplicates).
        self._last_id = 0
        self._recent: deque[int] = deque(maxlen=RECENT_IDS)
        self._looking: set[asyncio.Task] = set()
        #: Copies posted by a send that seemed to fail, found and deleted.
        self.duplicates_deleted = 0

    def debug_stats(self) -> dict:
        now = time.monotonic()
        return {"slots": self.sends.slots, "sending": self.sends.busy, "waiting": self.sends.waiting(),
                "duplicates_deleted": self.duplicates_deleted, "looking_for_duplicates": len(self._looking),
                "flood_wait": max(0.0, self._posting_after - now), "api_wait": max(0.0, self._calls_after - now),
                "files_wait": max(0.0, self._files_after - now)}

    async def _hold(self, method: str, attempt: int) -> None:
        """Waits out a flood limit Telegram gave any caller, before asking again."""
        while True:
            until = max(self._calls_after, self._posting_after if method in POSTING else 0.0)
            left = until - time.monotonic()
            if left <= 0:
                return
            report_wait(Wait("rate_limited", left, attempt, MAX_ATTEMPTS))
            await asyncio.sleep(left)

    async def close(self) -> None:
        for task in list(self._looking):
            task.cancel()
        if self._looking:
            await asyncio.gather(*self._looking, return_exceptions=True)
        await self._http.aclose()

    async def _call(self, method: str, data: dict | None = None,
                    files: dict | Callable[[], dict] | None = None,
                    unsure: list[dict] | None = None) -> dict:
        """With `files` a function, each attempt gets new ones from it. Then
        each attempt that may have posted even though it failed is added to
        `unsure`, so the caller can look for what it left."""
        url = f"{self.api_base}/bot{self.token}/{method}"
        delay = 1.0
        for attempt in range(MAX_ATTEMPTS):
            last = attempt == MAX_ATTEMPTS - 1
            await self._hold(method, attempt + 1)
            sent = files() if callable(files) else files
            try:
                r = await self._http.post(url, data=data, files=sent)
            except httpx.TransportError as e:
                if unsure is not None and isinstance(e, AMBIGUOUS):
                    unsure.append(sent)
                if last:
                    raise TelegramError(f"{method}: {e!r}") from e
                report_wait(Wait("unreachable", delay, attempt + 1, MAX_ATTEMPTS))
                await asyncio.sleep(delay)
                delay *= 2
                continue
            try:
                body = r.json()
            except ValueError:
                body = {}
            if body.get("ok"):
                return body["result"]
            desc = str(body.get("description", ""))
            # Some upload paths answer a flood limit with a 400 whose text
            # says "Too Many Requests: retry after N", so go by the text too.
            limited = r.status_code == 429 or "too many requests" in desc.lower()
            if limited and not last:
                retry = body.get("parameters", {}).get("retry_after")
                if retry is None:
                    m = re.search(r"retry after (\d+)", desc, re.I)
                    retry = int(m.group(1)) if m else delay
                wait = retry + 0.5
                # Shared: every other caller holds off too, instead of each
                # finding out for itself and lengthening the ban.
                until = time.monotonic() + wait
                if method in POSTING:
                    self._posting_after = max(self._posting_after, until)
                else:
                    self._calls_after = max(self._calls_after, until)
                continue   # _hold waits it out, and tells the caller
            if r.status_code >= 500 and unsure is not None:
                unsure.append(sent)   # a gateway can time out on a send Telegram goes on to post
            if r.status_code >= 500 and not last:
                report_wait(Wait("server_error", delay, attempt + 1, MAX_ATTEMPTS))
                await asyncio.sleep(delay)
                delay *= 2
                continue
            raise TelegramError(f"{method}: {r.status_code} {body.get('description', r.text[:200])}")
        raise TelegramError(f"{method}: gave up")

    async def _send(self, data: bytes, caption: str | None = None) -> dict:
        fields = {
            "chat_id": self.chat_id,
            "disable_notification": "true",
            "disable_content_type_detection": "true",
        }
        if caption:
            fields["caption"] = caption

        def document() -> dict:
            # A random name, new for each attempt: nothing about the real file
            # reaches Telegram, and a copy an attempt posted can be told apart.
            return {"document": (secrets.token_hex(16) + ".bin", data, "application/octet-stream")}

        floor = self._last_id
        unsure: list[dict] = []
        msg = None
        try:
            msg = await self._call("sendDocument", data=fields, files=document, unsure=unsure)
            self._posted(msg)
        finally:
            if unsure:   # even when every try failed: one may have posted it all the same
                names = {f["document"][0] for f in unsure}
                task = asyncio.create_task(self._find_duplicates(names, floor, msg and msg["message_id"]))
                self._looking.add(task)
                task.add_done_callback(self._looking.discard)
        return msg

    def _posted(self, msg: dict) -> None:
        mid = msg["message_id"]
        self._recent.append(mid)
        self._last_id = max(self._last_id, mid)

    async def _find_duplicates(self, names: set[str], floor: int, upto: int | None) -> None:
        """A send failed in a way that may have posted it anyway, and a later
        try did post it, as message `upto` (None if none did: then up to the
        newest message seen). A copy posted by a failed try is between
        `floor` (the newest message seen before) and `upto`, and has
        one of `names`: each message there not posted by this server lately
        is forwarded to read its name (Bot API bots can't read the channel
        otherwise), and deleted if it is one of those copies. Nothing points
        at it, so it would never be deleted otherwise."""
        await asyncio.sleep(DUPLICATE_DELAY)
        if upto is not None:   # newest first: the copy is just before the try that worked, unless others came between
            ids = range(upto - 1, floor, -1)
        elif floor:            # every try failed: any copy came after the newest message seen before
            ids = range(floor + 1, floor + 1 + 4 * DUPLICATE_LOOK)
        else:                  # nothing seen to start from
            log.info("a send that seemed to fail may have left a copy, with nothing to find it by")
            return
        candidates = [m for m in ids if m not in self._recent][:DUPLICATE_LOOK]
        for mid in candidates:
            if not names:
                break
            try:
                async with self.sends.slot(BACKGROUND):
                    copy = await self._call("forwardMessage", data={
                        "chat_id": self.chat_id, "from_chat_id": self.chat_id, "message_id": mid,
                        "disable_notification": "true"})
            except TelegramError:
                continue   # deleted already, or a message that can't be forwarded (a pin)
            self._posted(copy)
            try:
                await self._call("deleteMessage", data={"chat_id": self.chat_id, "message_id": copy["message_id"]})
                name = (copy.get("document") or {}).get("file_name")
                if name in names:
                    await self._call("deleteMessage", data={"chat_id": self.chat_id, "message_id": mid})
                    names.discard(name)
                    self.duplicates_deleted += 1
                    log.info("deleted message %d, a copy left by a send that seemed to fail", mid)
            except TelegramError:
                log.warning("could not tidy up after looking at message %d", mid, exc_info=True)
        if names:
            log.info("a send that seemed to fail left no copy found among %d message(s)", len(candidates))

    async def _download(self, file_id: str) -> bytes:
        """The whole file, retried as stream() retries a range (see _Retries).
        Only an HTTP error asks getFile for a new link."""
        retries = _Retries(self)
        url: str | None = None
        for attempt in range(MAX_ATTEMPTS):
            await retries.hold(attempt + 1)
            if url is None:
                info = await self._call("getFile", data={"file_id": file_id})
                url = f"{self.api_base}/file/bot{self.token}/{info['file_path']}"
            try:
                r = await self._http.get(url)
                if r.status_code == 200:
                    return r.content
                if await retries.http_error(r):
                    url = None
            except httpx.TransportError as e:
                retries.dropped(repr(e), 0)
            if attempt == MAX_ATTEMPTS - 1:
                break
            await retries.wait(attempt + 1, f"download of file {file_id[:12]}...")
        raise TelegramError(f"download failed: {retries.err}")

    async def _file_id_from_message(self, ref: BlobRef) -> str:
        # file_ids belong to the bot that received them. If the bot was
        # replaced, forwarding the original message yields a fresh one.
        msg = await self._call("forwardMessage", data={
            "chat_id": self.chat_id,
            "from_chat_id": ref.chat_id,
            "message_id": ref.message_id,
            "disable_notification": "true",
        })
        self._posted(msg)
        await self._call("deleteMessage", data={"chat_id": self.chat_id, "message_id": msg["message_id"]})
        return msg["document"]["file_id"]

    async def put(self, data: bytes) -> BlobRef:
        async with self.sends.slot():
            msg = await self._send(data)
        return BlobRef(str(msg["chat"]["id"]), msg["message_id"], msg["document"]["file_id"])

    async def get(self, ref: BlobRef) -> bytes:
        try:
            return await self._download(ref.file_id)
        except TelegramError:
            return await self._download(await self._file_id_from_message(ref))

    async def _file_url(self, ref: BlobRef, fresh: bool = False) -> str:
        """Where the blob can be downloaded from. Telegram keeps the link
        working for at least an hour, so it is reused for a while: a reader
        making many range requests then costs one getFile, not one each."""
        now = time.monotonic()
        hit = self._urls.get(ref.file_id)
        if hit is not None and not fresh and hit[1] > now:
            return hit[0]
        try:
            info = await self._call("getFile", data={"file_id": ref.file_id})
        except TelegramError:
            info = await self._call("getFile", data={"file_id": await self._file_id_from_message(ref)})
        url = f"{self.api_base}/file/bot{self.token}/{info['file_path']}"
        if len(self._urls) >= FILE_URL_CACHE:
            self._urls = {k: v for k, v in self._urls.items() if v[1] > now}
        self._urls[ref.file_id] = (url, now + FILE_URL_TTL)
        return url

    async def stream(self, ref: BlobRef, start: int, end: int) -> AsyncIterator[bytes]:
        """An HTTP range request, read as it arrives. A connection that drops
        part-way is picked up again from where it stopped. Retried as
        _Retries says: a dropped connection at once, the first time at a
        place; a 429 as long as Telegram says; a new link only after an HTTP
        error (getFile is a Bot API call, so it isn't asked again for a
        dropped connection)."""
        if start >= end:
            return
        pos = start
        retries = _Retries(self)
        fresh = False
        for attempt in range(MAX_ATTEMPTS):
            await retries.hold(attempt + 1)
            try:
                url = await self._file_url(ref, fresh=fresh)
                fresh = False
                async with self._http.stream("GET", url, headers={"Range": f"bytes={pos}-{end - 1}"}) as r:
                    if r.status_code in (200, 206):
                        skip = pos if r.status_code == 200 else 0   # 200: the range was ignored
                        async for piece in r.aiter_bytes():
                            if skip:
                                cut = min(skip, len(piece))
                                piece, skip = piece[cut:], skip - cut
                            piece = piece[:end - pos]
                            if piece:
                                pos += len(piece)
                                yield piece
                            if pos >= end:
                                return
                        retries.dropped("the connection closed early", pos)
                    else:
                        fresh = await retries.http_error(r)
            except httpx.TransportError as e:
                retries.dropped(repr(e), pos)
            if attempt == MAX_ATTEMPTS - 1:
                break
            await retries.wait(attempt + 1, f"range {pos}-{end - 1} of message {ref.chat_id}/{ref.message_id}")
        raise TelegramError(f"download failed: {retries.err}")

    async def delete(self, ref: BlobRef) -> None:
        await self._call("deleteMessage", data={"chat_id": ref.chat_id, "message_id": ref.message_id})

    async def delete_many(self, refs: list[BlobRef]) -> None:
        """One call per 100 messages instead of one per message. Telegram skips
        messages that are already gone."""
        by_chat: dict[str, list[int]] = defaultdict(list)
        for ref in refs:
            by_chat[ref.chat_id].append(ref.message_id)
        for chat_id, ids in by_chat.items():
            for i in range(0, len(ids), DELETE_BATCH):
                batch = ids[i:i + DELETE_BATCH]
                try:
                    await self._call("deleteMessages", data={"chat_id": chat_id, "message_ids": json.dumps(batch)})
                except TelegramError:
                    log.warning("could not delete %d message(s) from %s", len(batch), chat_id, exc_info=True)

    async def _pinned_snapshot(self) -> dict | None:
        chat = await self._call("getChat", data={"chat_id": self.chat_id})
        msg = chat.get("pinned_message")
        if msg and msg.get("caption") == SNAPSHOT_CAPTION and "document" in msg:
            return msg
        return None

    async def put_snapshot(self, data: bytes) -> str:
        old = await self._pinned_snapshot()
        async with self.sends.slot(SNAPSHOT):
            msg = await self._send(data, caption=SNAPSHOT_CAPTION)
        await self._call("pinChatMessage", data={
            "chat_id": self.chat_id,
            "message_id": msg["message_id"],
            "disable_notification": "true",
        })
        if old:
            try:
                await self._call("deleteMessage", data={"chat_id": self.chat_id, "message_id": old["message_id"]})
            except TelegramError:
                pass  # the new snapshot is pinned; a stale one left behind is harmless
        return str(msg["message_id"])

    async def snapshot_id(self) -> str | None:
        msg = await self._pinned_snapshot()
        return str(msg["message_id"]) if msg else None

    async def get_snapshot(self) -> bytes | None:
        msg = await self._pinned_snapshot()
        if not msg:
            return None
        return await self._download(msg["document"]["file_id"])


class _Retries:
    """How one download from the file server (a range, or a whole file) is
    tried again, attempt by attempt:

    - a dropped connection goes again at once the first time at a given
      place (most often a kept-alive connection the server had closed; a new
      one works), then backs off 1 s, 2 s, 4 s...;
    - a 429 waits as long as Telegram says, and every other download waits
      with it (TelegramTransport._files_after);
    - any other HTTP error backs off, and asks for a new link if it is a 4xx.

    Each wait is reported with the error that caused it."""

    def __init__(self, transport: TelegramTransport):
        self.t = transport
        self.delay = 1.0
        self.err = "no attempt"
        self.reason = "unreachable"
        self.seconds: float | None = None   # set when the failure says how long
        self.quick_at: int | None = None    # where the last at-once retry was made
        self.waited_until = 0.0             # the end of a 429 this download sat out itself

    async def hold(self, attempt: int) -> None:
        """Waits out a 429 another download got, before asking again."""
        left = self.t._files_after - time.monotonic()
        if self.t._files_after > self.waited_until and left > 0:
            report_wait(Wait("rate_limited", left, attempt, MAX_ATTEMPTS, "held by another 429"))
            await asyncio.sleep(left)

    def dropped(self, err: str, pos: int) -> None:
        self.err, self.reason = err, "unreachable"
        if self.quick_at != pos:
            self.seconds, self.quick_at = 0.0, pos
        else:
            self.seconds = None

    async def http_error(self, r: httpx.Response) -> bool:
        """Notes the failed response; True when a new link is worth asking for."""
        self.err, self.seconds = f"HTTP {r.status_code}", None
        if r.status_code == 429:
            self.reason = "rate_limited"
            self.seconds = await self._retry_after(r)
            self.waited_until = self.t._files_after
            return False
        self.reason = "server_error"
        return r.status_code < 500   # 4xx: the link may have gone stale

    async def wait(self, attempt: int, what: str) -> None:
        seconds = self.seconds
        if seconds is None:
            seconds, self.delay = self.delay, self.delay * 2
        log.info("%s, attempt %d: %s; trying again in %.1f s", what, attempt, self.err, seconds)
        report_wait(Wait(self.reason, seconds, attempt, MAX_ATTEMPTS, self.err))
        if seconds > 0:
            await asyncio.sleep(seconds)

    async def _retry_after(self, r: httpx.Response) -> float:
        """How long a 429 says to wait (the Retry-After header, else the Bot
        API's parameters.retry_after), shared with every other download."""
        retry: float | None = None
        try:
            retry = float(r.headers["retry-after"])
        except (KeyError, ValueError):
            try:
                await r.aread()
                retry = float(r.json().get("parameters", {}).get("retry_after"))
            except (ValueError, TypeError, AttributeError, httpx.HTTPError):
                pass
        seconds = (retry if retry is not None and retry >= 0 else self.delay) + 0.5
        self.t._files_after = max(self.t._files_after, time.monotonic() + seconds)
        return seconds
