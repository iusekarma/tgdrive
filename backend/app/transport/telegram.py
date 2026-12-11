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
from collections import defaultdict
from typing import AsyncIterator

import httpx

from .base import BlobRef, Transport, Wait, report_wait

SNAPSHOT_CAPTION = "tgdrive-snapshot"
MAX_ATTEMPTS = 6
DELETE_BATCH = 100  # the most deleteMessages accepts in one call
FILE_URL_TTL = 30 * 60   # Telegram promises download links last at least an hour
FILE_URL_CACHE = 1000

log = logging.getLogger("tgdrive.telegram")


class TelegramError(Exception):
    pass


class TelegramTransport(Transport):
    max_blob_size = 20 * 1000 * 1000
    ranges = True   # its file server honours HTTP Range

    def __init__(self, token: str, chat_id: str, api_base: str = "https://api.telegram.org"):
        self.token = token
        self.chat_id = chat_id
        self.api_base = api_base.rstrip("/")
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=30.0))
        self._urls: dict[str, tuple[str, float]] = {}   # file_id -> (download link, good until)

    async def close(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, data: dict | None = None, files: dict | None = None) -> dict:
        url = f"{self.api_base}/bot{self.token}/{method}"
        delay = 1.0
        for attempt in range(MAX_ATTEMPTS):
            last = attempt == MAX_ATTEMPTS - 1
            try:
                r = await self._http.post(url, data=data, files=files)
            except httpx.TransportError as e:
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
                report_wait(Wait("rate_limited", wait, attempt + 1, MAX_ATTEMPTS))
                await asyncio.sleep(wait)
                continue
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
        # Random name: nothing about the real file reaches Telegram.
        name = secrets.token_hex(16) + ".bin"
        return await self._call(
            "sendDocument", data=fields,
            files={"document": (name, data, "application/octet-stream")},
        )

    async def _download(self, file_id: str) -> bytes:
        info = await self._call("getFile", data={"file_id": file_id})
        url = f"{self.api_base}/file/bot{self.token}/{info['file_path']}"
        delay = 1.0
        for attempt in range(MAX_ATTEMPTS):
            try:
                r = await self._http.get(url)
                if r.status_code == 200:
                    return r.content
                err = f"{r.status_code}"
            except httpx.TransportError as e:
                err = repr(e)
            if attempt < MAX_ATTEMPTS - 1:
                await asyncio.sleep(delay)
                delay *= 2
        raise TelegramError(f"download failed: {err}")

    async def _file_id_from_message(self, ref: BlobRef) -> str:
        # file_ids belong to the bot that received them. If the bot was
        # replaced, forwarding the original message yields a fresh one.
        msg = await self._call("forwardMessage", data={
            "chat_id": self.chat_id,
            "from_chat_id": ref.chat_id,
            "message_id": ref.message_id,
            "disable_notification": "true",
        })
        await self._call("deleteMessage", data={"chat_id": self.chat_id, "message_id": msg["message_id"]})
        return msg["document"]["file_id"]

    async def put(self, data: bytes) -> BlobRef:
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
        part-way is picked up again from where it stopped."""
        pos, delay, err = start, 1.0, "no attempt"
        if start >= end:
            return
        for attempt in range(MAX_ATTEMPTS):
            try:
                url = await self._file_url(ref, fresh=attempt > 0)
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
                        err = "the connection closed early"
                    else:
                        err = str(r.status_code)
            except httpx.TransportError as e:
                err = repr(e)
            if attempt < MAX_ATTEMPTS - 1:
                report_wait(Wait("unreachable", delay, attempt + 1, MAX_ATTEMPTS))
                await asyncio.sleep(delay)
                delay *= 2
        raise TelegramError(f"download failed: {err}")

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
