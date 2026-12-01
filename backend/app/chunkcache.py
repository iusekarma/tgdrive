"""Chunks kept on disk, exactly as they came from the transport: still
sealed with their file's key, so the cache can be read only by someone who
could read the drive. Used for music, so a song played once doesn't come
from Telegram again, and seeking in it is instant.

The limit is hard: a chunk goes in only after the least recently used have
made room for it, and one larger than the whole limit never does. Use is
tracked by each file's modification time, touched on every read, so the
order survives a restart."""
from __future__ import annotations

import hashlib
import os
import threading
import uuid
from collections import OrderedDict

Key = tuple[str, int, int]   # chat id, message id, where the chunk starts in the message


def _prefix(chat_id: str, message_id: int) -> str:
    # Hashed, so the names don't list message ids; the offset tells a pack's chunks apart.
    return hashlib.sha256(f"{chat_id}:{message_id}".encode()).hexdigest()[:32]


class DiskCache:
    def __init__(self, root: str, limit: int):
        os.makedirs(root, exist_ok=True)
        self.root = root
        self.limit = limit
        self._lock = threading.Lock()
        self._files: OrderedDict[str, int] = OrderedDict()   # name -> size, least recently used first
        found = []
        with os.scandir(root) as it:
            for f in it:
                if f.name.endswith(".tmp"):
                    try:
                        os.remove(f.path)   # a write cut short
                    except OSError:
                        pass
                    continue
                try:
                    st = f.stat()
                except FileNotFoundError:
                    continue
                found.append((st.st_mtime, f.name, st.st_size))
        for _, name, size in sorted(found):
            self._files[name] = size
        self.total = sum(self._files.values())
        with self._lock:
            self._make_room(0)   # the limit may have been lowered since

    @staticmethod
    def name(key: Key) -> str:
        return f"{_prefix(key[0], key[1])}-{key[2]}"

    def __contains__(self, key: Key) -> bool:
        return self.name(key) in self._files

    def get(self, key: Key) -> bytes | None:
        """The chunk, or None. Blocks on disk: call it in a thread."""
        name = self.name(key)
        if name not in self._files:
            return None
        path = os.path.join(self.root, name)
        try:
            with open(path, "rb") as f:
                blob = f.read()
            os.utime(path)
        except FileNotFoundError:
            with self._lock:
                self.total -= self._files.pop(name, 0)
            return None
        with self._lock:
            if name in self._files:
                self._files.move_to_end(name)
        return blob

    def put(self, key: Key, blob: bytes) -> bool:
        """Keeps the chunk, evicting the least recently used first; False
        when it can never fit. Blocks on disk: call it in a thread."""
        if len(blob) > self.limit:
            return False
        name = self.name(key)
        path = os.path.join(self.root, name)
        with self._lock:
            if name in self._files:
                return True
            self._make_room(len(blob))
            tmp = f"{path}.{uuid.uuid4().hex}.tmp"
            try:
                with open(tmp, "wb") as f:
                    f.write(blob)
                os.replace(tmp, path)
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return False
            self._files[name] = len(blob)
            self.total += len(blob)
        return True

    def forget(self, messages: set[tuple[str, int]]) -> None:
        """Drops every chunk of these messages (deleted or rewritten)."""
        prefixes = {_prefix(c, m) for c, m in messages}
        with self._lock:
            for name in [n for n in self._files if n.split("-", 1)[0] in prefixes]:
                self._remove(name)

    def _make_room(self, size: int) -> None:
        while self._files and self.total + size > self.limit:
            self._remove(next(iter(self._files)))

    def _remove(self, name: str) -> None:
        self.total -= self._files.pop(name, 0)
        try:
            os.remove(os.path.join(self.root, name))
        except FileNotFoundError:
            pass
