"""A song's tags, length, cover and lyrics, read on the server.

Browsers read tags too (frontend/src/player/cover.ts), but only of files
someone opens there. This reads them for the rest, for files that came in by
WebDAV or the CLI, and for apps that never run the web UI.

The file is never fetched whole. mutagen is given a file whose bytes are
fetched as it reads them: the start and the end first (where tags live),
then any other piece it seeks to, a round at a time. Each round costs one
ranged read, and a ranged read of a chunk stored in segments fetches only
the 64 KiB segments it covers.
"""
from __future__ import annotations

import asyncio
import bisect
import io
import logging
import re
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import mutagen
from mutagen.id3 import ID3

log = logging.getLogger("tgdrive.music")

#: What is read first: tags are at the start of most formats, and at the end
#: of some (ID3v1, APEv2, an MP4 whose index was written last).
HEAD = 256 * 1024
TAIL = 128 * 1024
#: Each later read fetches at least this much around where mutagen looked.
STEP = 64 * 1024
#: Gives up after this many reads, or this much fetched, for one file.
ROUNDS = 24
BUDGET = 24 * 1024 * 1024

#: The longest text kept for any tag, as FileInfo allows.
TEXT_MAX = 200
#: The longest lyrics kept, in characters.
LYRICS_MAX = 64 * 1024

Fetch = Callable[[int, int], Awaitable[bytes]]
"""Returns bytes [start, end) of the file."""


class _Missing(Exception):
    """mutagen asked for bytes not fetched yet."""


class _Sparse(io.RawIOBase):
    """A read-only file of `size` bytes of which only some ranges are known.
    Reading outside them records where (`missing`) and raises, so the
    caller can fetch that part and let mutagen start over."""

    def __init__(self, size: int):
        self.size = size
        self.pos = 0
        self.starts: list[int] = []
        self.pieces: list[bytes] = []
        self.missing: tuple[int, int] | None = None

    def add(self, start: int, data: bytes) -> None:
        end = start + len(data)
        keep_s, keep_p = [], []
        for s, p in zip(self.starts, self.pieces):
            e = s + len(p)
            if e < start or s > end:
                keep_s.append(s)
                keep_p.append(p)
                continue
            # Overlaps or touches the new range: merge them into one.
            if s < start:
                data, start = p[: start - s] + data, s
            if e > end:
                data, end = data + p[end - s:], e
        i = bisect.bisect(keep_s, start)
        keep_s.insert(i, start)
        keep_p.insert(i, data)
        self.starts, self.pieces = keep_s, keep_p

    def has(self, start: int, end: int) -> bool:
        i = bisect.bisect(self.starts, start) - 1
        return i >= 0 and self.starts[i] + len(self.pieces[i]) >= end

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence]
        self.pos = max(0, base + offset)
        return self.pos

    def readinto(self, buffer) -> int:
        start = min(self.pos, self.size)
        end = min(start + len(buffer), self.size)
        if start == end:
            return 0
        if not self.has(start, end):
            self.missing = (start, end)
            raise _Missing(start, end)
        i = bisect.bisect(self.starts, start) - 1
        piece, at = self.pieces[i], start - self.starts[i]
        n = end - start
        buffer[:n] = piece[at:at + n]
        self.pos = end
        return n

    def fetched(self) -> int:
        return sum(len(p) for p in self.pieces)


def _first(value) -> str | None:
    """A tag's value as one string: lists are joined, frames and attributes
    give their text."""
    if value is None:
        return None
    if hasattr(value, "text"):            # an ID3 frame
        value = value.text
    if isinstance(value, (list, tuple)):
        parts = [str(v).strip() for v in value if str(v).strip()]
        text = "; ".join(dict.fromkeys(parts))
    else:
        text = str(value).strip()
    text = text.replace("\x00", "; ").strip("; ").strip()
    return text[:TEXT_MAX] or None


#: The names a field goes by: mutagen's easy names (ID3, MP4, Vorbis comments
#: and FLAC), APEv2, ASF (WMA), then raw ID3 frames for WAV and AIFF.
_FIELDS = {
    "title": ("title", "wm/title", "TIT2"),
    "artist": ("artist", "author", "TPE1"),
    "album": ("album", "wm/albumtitle", "TALB"),
    "album_artist": ("albumartist", "album artist", "album_artist", "wm/albumartist", "TPE2"),
    "track": ("tracknumber", "track", "wm/tracknumber", "TRCK"),
    "disc": ("discnumber", "disc", "disk", "wm/partofset", "TPOS"),
    "year": ("date", "year", "originaldate", "wm/year", "TDRC", "TYER", "TDOR"),
    "genre": ("genre", "wm/genre", "TCON"),
}


def _lookup(tags, names: tuple[str, ...]) -> str | None:
    if tags is None:
        return None
    if isinstance(tags, ID3):
        for name in names:
            if name.isupper() and name in tags:
                return _first(tags[name])
        return None
    try:
        keys = {k.lower(): k for k in tags.keys()}
    except (AttributeError, TypeError):
        return None
    for name in names:
        key = keys.get(name.lower())
        if key is not None:
            text = _first(tags[key])
            if text:
                return text
    return None


def _position(text: str | None) -> str | None:
    """"3", "03", "3/12" → "3" or "3/12"; anything else is dropped."""
    m = text and re.match(r"^\s*0*(\d{1,4})\s*(?:/\s*0*(\d{1,4}))?", text)
    if not m or m.group(1) == "0" and not m.group(2):
        return None
    return m.group(1) + (f"/{m.group(2)}" if m.group(2) else "")


def _year(text: str | None) -> int | None:
    m = text and re.search(r"(?<!\d)(\d{4})(?!\d)", text)
    year = int(m.group(1)) if m else 0
    return year if 1 <= year <= 9999 else None


def describe(tags, info) -> dict:
    """The FileInfo fields from mutagen's tags and stream info."""
    out: dict = {}
    for field, names in _FIELDS.items():
        text = _lookup(tags, names)
        if field in ("track", "disc"):
            text = _position(text)
        if field == "year":
            year = _year(text)
            if year:
                out["year"] = year
            continue
        if text:
            out[field] = text
    length = getattr(info, "length", None)
    if length and length > 0:
        out["duration"] = round(float(length), 2)
    bitrate = getattr(info, "bitrate", None)
    if bitrate and bitrate > 0:
        out["bitrate"] = int(round(bitrate / 1000))
    return out


def _picture(file) -> bytes | None:
    """The cover in a file opened without mutagen's easy tags: the front
    cover if one is marked, else the first picture."""
    tags = getattr(file, "tags", None)
    pictures = list(getattr(file, "pictures", None) or [])   # FLAC
    if isinstance(tags, ID3):
        pictures = tags.getall("APIC")
    elif tags is not None and hasattr(tags, "keys"):
        if "covr" in tags:                                   # MP4
            return bytes(tags["covr"][0]) if tags["covr"] else None
        for key in tags.keys():
            if key.lower() == "metadata_block_picture":    # Vorbis comments
                import base64
                from mutagen.flac import Picture
                for value in tags[key]:
                    try:
                        pictures.append(Picture(base64.b64decode(value)))
                    except Exception:
                        continue
            if key.lower() == "wm/picture":                # ASF
                for value in tags[key]:
                    data = getattr(value, "value", b"")
                    # WM/Picture: type, size, mime and description, then the image.
                    start = data.find(b"\xff\xd8")
                    start = start if start >= 0 else data.find(b"\x89PNG")
                    if start >= 0:
                        return data[start:]
    if not pictures:
        return None
    front = [p for p in pictures if getattr(p, "type", None) == 3]
    return bytes((front or pictures)[0].data) or None


#: Tags that hold lyrics outside ID3: Vorbis comments, MP4 (©lyr), APEv2, ASF.
_LYRICS_KEYS = {"lyrics", "unsyncedlyrics", "unsynced lyrics", "syncedlyrics", "\xa9lyr", "wm/lyrics"}


def _lyrics(file) -> list[dict]:
    """The lyrics in a file opened without mutagen's easy tags, as found:
    {"lang", "text"} for text (which may be LRC, with times), or {"lang",
    "synced": [(ms, line)]} for ID3's synchronised lyrics (SYLT)."""
    tags = getattr(file, "tags", None)
    out: list[dict] = []
    if isinstance(tags, ID3):
        for frame in tags.getall("SYLT"):
            if getattr(frame, "format", 2) == 2 and frame.text:   # 2: times in ms; 1 counts MPEG frames
                out.append({"lang": frame.lang, "synced": [(int(t), str(text)) for text, t in frame.text]})
        for frame in tags.getall("USLT"):
            if str(frame.text).strip():
                out.append({"lang": frame.lang, "text": str(frame.text)[:LYRICS_MAX]})
        return out
    if tags is None or not hasattr(tags, "keys"):
        return out
    try:
        keys = list(tags.keys())
    except (AttributeError, TypeError):
        return out
    for key in keys:
        if str(key).lower() not in _LYRICS_KEYS:
            continue
        values = tags[key]
        for value in values if isinstance(values, list) else [values]:
            text = str(getattr(value, "value", value))
            if text.strip():
                out.append({"lang": None, "text": text[:LYRICS_MAX]})
    return out


@dataclass
class Found:
    """What reading a song found: its FileInfo fields, cover and lyrics."""
    fields: dict = field(default_factory=dict)
    picture: bytes | None = None
    lyrics: list[dict] = field(default_factory=list)


def _parse(sparse: _Sparse, name: str) -> Found | None:
    """One try at the file as fetched so far. None if mutagen doesn't know it."""
    sparse.seek(0)
    easy = mutagen.File(sparse, easy=True)
    if easy is None:
        return None
    fields = describe(easy.tags, easy.info)
    sparse.seek(0)
    full = mutagen.File(sparse)
    if full is None:
        return Found(fields)
    return Found(fields, _picture(full), _lyrics(full))


async def read(fetch: Fetch, size: int, name: str) -> tuple[dict, bytes | None]:
    """The song's FileInfo fields (tags, `duration` in seconds and `bitrate`
    in kbps) and its cover image, or ({}, None) if none can be read. Raises
    what `fetch` raises (Telegram unreachable, the file deleted meanwhile)."""
    found = await read_all(fetch, size, name)
    return found.fields, found.picture


async def read_all(fetch: Fetch, size: int, name: str) -> Found:
    """As `read`, with the lyrics in the song's tags too."""
    sparse = _Sparse(size)
    if size <= HEAD + TAIL:
        sparse.add(0, await fetch(0, size))
    else:
        sparse.add(0, await fetch(0, HEAD))
        sparse.add(size - TAIL, await fetch(size - TAIL, size))
    best: Found | None = None
    for _ in range(ROUNDS):
        sparse.missing = None
        try:
            result = await asyncio.to_thread(_parse, sparse, name)
        except Exception:
            if sparse.missing is None:
                log.info("could not read the tags of %s", name, exc_info=True)
                return best or Found()
        else:
            if sparse.missing is None:
                return result or Found()
            # mutagen hit a gap but carried on (it swallows some errors):
            # fetch it and read again, in case that changes the answer.
            best = result or best
        start, end = sparse.missing
        end = min(size, max(end, start + STEP))
        if sparse.fetched() + (end - start) > BUDGET:
            break
        sparse.add(start, await fetch(start, end))
    log.info("stopped reading the tags of %s: its tags are spread too widely", name)
    return best or Found()
