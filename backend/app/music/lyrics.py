"""A song's lyrics: from an LRC file next to it, or from its own tags.

Where they come from, first found first:
1. A `.lrc` file in the song's folder with the song's name (`01 Song.lrc`
   for `01 Song.flac`), as most players look for it.
2. The song's tags: ID3's synchronised (SYLT) and plain (USLT) lyrics,
   Vorbis comments' LYRICS, MP4's ©lyr, APEv2's Lyrics, WMA's WM/Lyrics.
   Reading them costs a couple of ranged reads from Telegram, as a cover
   inside the song does (see tags.py).

Text with LRC times (`[01:23.45]A line`) is synced lyrics; any other text
is plain lines. Both are given as OpenSubsonic's `structuredLyrics`, which
the web player uses too: `lang`, `synced`, `offset` (ms; LRC's
`[offset:]`, positive showing lines sooner) and `line`, each line a
`value` and, when synced, its `start` in ms. Synced ones come first.

Nothing is stored: lyrics are a few KB a song, and the database snapshot
has a size limit. The last few MB of them are kept in memory instead,
including the songs found to have none.
"""
from __future__ import annotations

import collections
import json
import os
import re

from ..storage import Drive, Entry, NotFound, Storage, StorageError, TransportUnavailable
from . import tags
from .library import Song, _norm

#: The largest .lrc file read.
SIDECAR_MAX = 1024 * 1024
#: Lyrics kept in memory, in bytes of their JSON.
CACHE_BYTES = 8 * 1024 * 1024

_TIME = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_META = re.compile(r"^\[([A-Za-z#]+):(.*)\]$")
_WORD_TIME = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")


def _ms(minutes: str, seconds: str, fraction: str | None) -> int:
    frac = int((fraction or "0").ljust(3, "0")[:3])
    return (int(minutes) * 60 + int(seconds)) * 1000 + frac


def _lang(lang: str | None) -> str:
    lang = (lang or "").strip().lower()
    return lang if re.fullmatch(r"[a-z]{2,3}", lang) and lang != "xxx" else "und"


def parse(text: str, lang: str | None = None) -> dict | None:
    """One set of lyrics: synced when any line has an LRC time, plain lines
    otherwise. None when there are no words in it."""
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    meta: dict[str, str] = {}
    timed: list[tuple[int, str]] = []
    plain: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        times = []
        while (m := _TIME.match(line)):
            times.append(_ms(*m.groups()))
            line = line[m.end():]
        if times:
            words = " ".join(_WORD_TIME.sub("", line).split())
            timed += [(t, words) for t in times]
            continue
        m = _META.match(line)
        if m and not plain:
            meta[m.group(1).lower()] = m.group(2).strip()
            continue
        plain.append(raw.rstrip())
    out: dict = {"lang": _lang(lang or meta.get("la") or meta.get("lang"))}
    if meta.get("ar"):
        out["displayArtist"] = meta["ar"]
    if meta.get("ti"):
        out["displayTitle"] = meta["ti"]
    if timed:
        timed.sort(key=lambda x: x[0])
        if not any(words for _, words in timed):
            return None
        try:
            offset = int(meta.get("offset", "0").replace("+", ""))
        except ValueError:
            offset = 0
        return {**out, "synced": True, "offset": offset,
                "line": [{"start": t, "value": words} for t, words in timed]}
    while plain and not plain[0].strip():
        plain.pop(0)
    while plain and not plain[-1].strip():
        plain.pop()
    if not plain:
        return None
    return {**out, "synced": False, "line": [{"value": line} for line in plain]}


def from_tags(found: list[dict]) -> list[dict]:
    """Lyrics as tags.py finds them in a song, parsed."""
    out = []
    for item in found:
        if "synced" in item:
            lines = [{"start": max(0, ms), "value": " ".join(text.split())} for ms, text in item["synced"]]
            if any(line["value"] for line in lines):
                out.append({"lang": _lang(item["lang"]), "synced": True, "offset": 0,
                            "line": sorted(lines, key=lambda line: line["start"])})
        elif (parsed := parse(item["text"], item["lang"])):
            out.append(parsed)
    return out


def plain_text(lyrics: dict) -> str:
    """The words alone, a line each: for Subsonic's older getLyrics."""
    return "\n".join(line["value"] for line in lyrics["line"])


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if encoding == "utf-16" and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
            continue
        return text
    return data.decode("cp1252", errors="replace")


class Lyrics:
    """Finds songs' lyrics, keeping the last few MB of them in memory."""

    def __init__(self, store: Storage):
        self.store = store
        self._cache: collections.OrderedDict[tuple, list[dict]] = collections.OrderedDict()
        self._bytes = 0

    def sidecar(self, drive: Drive, song: Song) -> Entry | None:
        """The .lrc file named after the song, in its folder."""
        want = _norm(os.path.splitext(song.name)[0] + ".lrc")
        try:
            entries = self.store.list(drive, song.parent_id)
        except (NotFound, StorageError):
            return None
        return next((e for e in entries if e.kind == "file" and _norm(e.name) == want), None)

    def _kept(self, key: tuple) -> list[dict] | None:
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        return None

    def _keep(self, key: tuple, lyrics: list[dict]) -> None:
        self._cache[key] = lyrics
        self._bytes += len(json.dumps(lyrics))
        while self._bytes > CACHE_BYTES and self._cache:
            _, gone = self._cache.popitem(last=False)
            self._bytes -= len(json.dumps(gone))

    async def _read(self, drive: Drive, node_id: str, start: int, end: int) -> bytes:
        return b"".join([piece async for piece in self.store.download(drive, node_id, start, end)])

    async def find(self, drive: Drive, song: Song) -> list[dict]:
        """Every set of lyrics found for the song, synced ones first; none
        is an empty list. Raises TransportUnavailable when Telegram can't
        be reached (and then keeps nothing, to try again next time)."""
        found: list[dict] = []
        lrc = self.sidecar(drive, song)
        if lrc is not None and lrc.size <= SIDECAR_MAX:
            key = ("lrc", lrc.id, lrc.size)
            kept = self._kept(key)
            if kept is None:
                try:
                    parsed = parse(_decode(await self._read(drive, lrc.id, 0, lrc.size)))
                except TransportUnavailable:
                    raise
                except (NotFound, StorageError):   # deleted meanwhile
                    parsed = None
                kept = [parsed] if parsed else []
                self._keep(key, kept)
            found += kept
        key = ("tags", song.id, song.size)
        kept = self._kept(key)
        if kept is None:
            try:
                kept = from_tags((await tags.read_all(
                    lambda start, end: self._read(drive, song.id, start, end), song.size, song.name)).lyrics)
            except TransportUnavailable:
                raise
            except (NotFound, StorageError):   # deleted meanwhile
                kept = []
            self._keep(key, kept)
        for lyrics in kept:
            if lyrics not in found:
                found.append(lyrics)
        return sorted(found, key=lambda lyrics: not lyrics["synced"])
