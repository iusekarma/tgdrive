"""Sign-ins for music apps: the Subsonic API's API keys and password.

Each drive has its own (`music_access`). Each one wraps the drive's master
key by itself, so an app opens the drive on its own, even while the web UI
is locked, as the WebDAV password does.

- **API keys**, made in the web UI with a name ("Namida on phone"). Random,
  so checking one is an HKDF and an AES-GCM open, with no Argon2: apps send
  the key with every request. A key is `ts`, its row's id, then its secret
  (base32, lower case), so it says which row to try; nothing else is
  searched. It is also kept sealed with the drive's music key (`key_enc`),
  so it can be shown again while the drive is open, after its password is
  entered again (the server checks that).
- **A password**, at most one per drive, for apps where typing a random
  key is awkward. Checked with Argon2 once; then a digest of it (an HMAC
  under a secret made at startup) maps to the opened drive for the idle
  timeout, so later requests skip Argon2.

Last use: for each sign-in, when it was first and last used, from which
address, and the app's name (Subsonic's `c=`). Kept in memory on every
request and written at most once every 10 minutes per sign-in, or every
cover and stream would write the database. The addresses and app name are
sealed with the drive's music key (`use_enc`); the times are plain.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass

from .. import crypto
from ..storage import Conflict, Drive, NotFound, Storage, StorageError

PREFIX = "ts"
ID_LEN = 8          # base32 characters: 40 bits, only to find the row
SECRET_LEN = 32     # base32 characters: the 160-bit secret
KEY_LEN = len(PREFIX) + ID_LEN + SECRET_LEN
NAME_MAX = 100
#: Keys a drive may have.
MAX_KEYS = 50
#: How often a sign-in's last use is written to the database, at most.
WRITE_EVERY = 600.0
#: The longest app name kept.
CLIENT_MAX = 60


def _b32(raw: bytes) -> str:
    return base64.b32encode(raw).decode().rstrip("=").lower()


def format_key(access_id: str, secret: bytes) -> str:
    return PREFIX + access_id + _b32(secret)


def parse_key(text: str) -> tuple[str, bytes] | None:
    """(row id, secret) when `text` has the shape of an API key, else None."""
    s = "".join(text.split()).replace("-", "").lower()
    if len(s) != KEY_LEN or not s.startswith(PREFIX) or not re.fullmatch(r"[a-z2-7]+", s):
        return None
    secret = s[len(PREFIX) + ID_LEN:].upper()
    try:
        raw = base64.b32decode(secret + "=" * (-len(secret) % 8))
    except ValueError:
        return None
    return s[len(PREFIX):len(PREFIX) + ID_LEN], raw


def _clean(text: str | None, limit: int) -> str | None:
    if not text:
        return None
    text = " ".join("".join(c for c in text if c.isprintable()).split())
    return text[:limit] or None


@dataclass
class _Use:
    """A sign-in's use since it was last written."""
    drive: Drive                 # to seal it with
    first_at: int | None
    first_address: str | None
    last_at: int
    last_address: str | None
    client: str | None
    written_at: float = 0.0      # monotonic
    dirty: bool = False


@dataclass
class SignedIn:
    drive: Drive
    access_id: str
    kind: str


@dataclass
class _Cached:
    access_id: str
    drive: Drive
    expires: float


class MusicAccess:
    def __init__(self, store: Storage, idle_seconds: float = 1800.0, clock=time.monotonic):
        self.store = store
        self.conn: sqlite3.Connection = store.conn
        self.idle_seconds = idle_seconds
        self._clock = clock
        self._secret = os.urandom(32)
        self._passwords: dict[bytes, _Cached] = {}
        self._use: dict[str, _Use] = {}

    # --- managing them (the drive is open in the web UI) ----------------------

    def _open(self, drive: Drive, what: str, access_id: str, blob: bytes | None) -> str | None:
        return None if blob is None else drive.keys.open_music(f"subsonic-{what}|{access_id}", blob).decode()

    def _seal(self, drive: Drive, what: str, access_id: str, text: str) -> bytes:
        return drive.keys.seal_music(f"subsonic-{what}|{access_id}", text.encode())

    def _describe(self, drive: Drive, r: sqlite3.Row) -> dict:
        use = json.loads(self._open(drive, "use", r["id"], r["use_enc"]) or "{}")
        first_at, last_at = r["first_used_at"], r["last_used_at"]
        pending = self._use.get(r["id"])
        if pending is not None:
            first_at, last_at = pending.first_at, pending.last_at
            use = {"first_address": pending.first_address, "last_address": pending.last_address,
                   "client": pending.client}
        return {
            "id": r["id"], "kind": r["kind"], "name": self._open(drive, "name", r["id"], r["name_enc"]),
            "created_at": r["created_at"], "first_used_at": first_at, "last_used_at": last_at,
            "first_address": use.get("first_address"), "last_address": use.get("last_address"),
            "client": use.get("client"),
        }

    def list(self, drive: Drive) -> tuple[list[dict], dict | None]:
        """The drive's keys, oldest first, and its password (None when it has none)."""
        rows = self.conn.execute("SELECT * FROM music_access WHERE drive_id = ? ORDER BY created_at, id",
                                 (drive.id,)).fetchall()
        keys = [self._describe(drive, r) for r in rows if r["kind"] == "key"]
        password = next((self._describe(drive, r) for r in rows if r["kind"] == "password"), None)
        return keys, password

    def create_key(self, drive: Drive, name: str) -> tuple[dict, str]:
        """A new API key: its description, and the key itself."""
        name = _clean(name, NAME_MAX)
        if not name:
            raise StorageError("a key needs a name")
        count = self.conn.execute("SELECT COUNT(*) FROM music_access WHERE drive_id = ? AND kind = 'key'",
                                  (drive.id,)).fetchone()[0]
        if count >= MAX_KEYS:
            raise StorageError(f"a drive has at most {MAX_KEYS} keys; revoke one first")
        access_id = _b32(os.urandom(5))
        secret, wrapped = crypto.wrap_with_music_key(drive.id, access_id, drive.keys.master_key)
        key = format_key(access_id, secret)
        try:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO music_access (id, drive_id, kind, name_enc, wrapped_key, key_enc, created_at) "
                    "VALUES (?, ?, 'key', ?, ?, ?, ?)",
                    (access_id, drive.id, self._seal(drive, "name", access_id, name), wrapped,
                     self._seal(drive, "key", access_id, key), int(time.time())))
        except sqlite3.IntegrityError:
            raise Conflict("try again") from None   # 40 random bits taken already
        row = self._row(drive, access_id)
        return self._describe(drive, row), key

    def _row(self, drive: Drive, access_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM music_access WHERE id = ? AND drive_id = ?",
                                (access_id, drive.id)).fetchone()
        if row is None:
            raise NotFound("no such key")
        return row

    def reveal(self, drive: Drive, access_id: str) -> str:
        """The key itself, again. The caller has checked a password first."""
        row = self._row(drive, access_id)
        if row["kind"] != "key":
            raise NotFound("no such key")
        return self._open(drive, "key", access_id, row["key_enc"])

    def rename(self, drive: Drive, access_id: str, name: str) -> dict:
        row = self._row(drive, access_id)
        name = _clean(name, NAME_MAX)
        if not name:
            raise StorageError("a key needs a name")
        with self.conn:
            self.conn.execute("UPDATE music_access SET name_enc = ? WHERE id = ?",
                              (self._seal(drive, "name", access_id, name), access_id))
        return self._describe(drive, self._row(drive, row["id"]))

    def revoke(self, drive_id: str, access_id: str) -> None:
        """Takes a key or the password away. Needs no drive key."""
        with self.conn:
            gone = self.conn.execute("DELETE FROM music_access WHERE id = ? AND drive_id = ?",
                                     (access_id, drive_id)).rowcount
        if not gone:
            raise NotFound("no such key")
        self._forget(access_id)

    def _forget(self, access_id: str) -> None:
        self._use.pop(access_id, None)
        for digest in [d for d, c in self._passwords.items() if c.access_id == access_id]:
            del self._passwords[digest]

    async def set_password(self, drive: Drive, password: str) -> dict:
        """Sets the password for music apps, replacing any before it."""
        old = self.conn.execute("SELECT id FROM music_access WHERE drive_id = ? AND kind = 'password'",
                                (drive.id,)).fetchone()
        access_id = _b32(os.urandom(5))
        salt, params, wrapped = await self.store._kdf(
            crypto.wrap_with_music_password, drive.id, access_id, drive.keys.master_key, password)
        with self.conn:
            if old is not None:
                self.conn.execute("DELETE FROM music_access WHERE id = ?", (old["id"],))
            self.conn.execute(
                "INSERT INTO music_access (id, drive_id, kind, kdf_salt, kdf_params, wrapped_key, created_at) "
                "VALUES (?, ?, 'password', ?, ?, ?, ?)",
                (access_id, drive.id, salt, json.dumps(params), wrapped, int(time.time())))
        if old is not None:
            self._forget(old["id"])
        return self._describe(drive, self._row(drive, access_id))

    def remove_password(self, drive_id: str) -> None:
        row = self.conn.execute("SELECT id FROM music_access WHERE drive_id = ? AND kind = 'password'",
                                (drive_id,)).fetchone()
        if row is not None:
            self.revoke(drive_id, row["id"])

    def forget_drive(self, drive_id: str) -> None:
        """The drive was deleted (its rows went with it) or had its keys changed."""
        for access_id in [a for a, u in self._use.items() if u.drive.id == drive_id]:
            self._use.pop(access_id, None)
        for digest in [d for d, c in self._passwords.items() if c.drive.id == drive_id]:
            del self._passwords[digest]

    # --- signing in -----------------------------------------------------------

    def open_key(self, key: str) -> SignedIn:
        """Raises BadKey for anything but a key of a drive."""
        parsed = parse_key(key)
        if parsed is None:
            raise crypto.BadKey("not an API key")
        access_id, secret = parsed
        row = self.conn.execute(
            "SELECT a.wrapped_key, d.id AS drive_id, d.name, d.mode FROM music_access a "
            "JOIN drives d ON d.id = a.drive_id WHERE a.id = ? AND a.kind = 'key'", (access_id,)).fetchone()
        if row is None:
            raise crypto.BadKey("no such key")
        master = crypto.unwrap_with_music_key(row["drive_id"], access_id, secret, row["wrapped_key"])
        return SignedIn(Drive(row["drive_id"], row["name"], crypto.DriveKeys(master), row["mode"] != "open"),
                        access_id, "key")

    async def open_password(self, drive_name: str, password: str) -> SignedIn:
        """Raises BadKey for a wrong password, or a drive without one."""
        row = self.conn.execute(
            "SELECT a.id, a.kdf_salt, a.kdf_params, a.wrapped_key, d.id AS drive_id, d.name, d.mode "
            "FROM music_access a JOIN drives d ON d.id = a.drive_id WHERE d.name = ? AND a.kind = 'password'",
            (drive_name,)).fetchone()
        if row is None:
            raise crypto.BadKey("no password for music apps")
        digest = hmac.new(self._secret, f"{row['id']}\0{password}".encode(), hashlib.sha256).digest()
        now = self._clock()
        cached = self._passwords.get(digest)
        if cached is not None and cached.expires > now:
            cached.expires = now + self.idle_seconds
            cached.drive.name = row["name"]
            return SignedIn(cached.drive, cached.access_id, "password")
        master = await self.store._kdf(
            crypto.unwrap_with_music_password, row["drive_id"], row["id"], password,
            row["kdf_salt"], json.loads(row["kdf_params"]), row["wrapped_key"])
        drive = Drive(row["drive_id"], row["name"], crypto.DriveKeys(master), row["mode"] != "open")
        for d in [d for d, c in self._passwords.items() if c.expires <= now]:
            del self._passwords[d]
        self._passwords[digest] = _Cached(row["id"], drive, now + self.idle_seconds)
        return SignedIn(drive, row["id"], "password")

    # --- last use -------------------------------------------------------------

    def used(self, signed: SignedIn, address: str | None, client: str | None, now: float | None = None) -> bool:
        """Notes a request. Returns whether it was written to the database
        (the first use, or 10 minutes after the last write)."""
        now_s = int(time.time() if now is None else now)
        tick = self._clock()
        client = _clean(client, CLIENT_MAX)
        use = self._use.get(signed.access_id)
        if use is None:
            row = self.conn.execute("SELECT first_used_at, use_enc FROM music_access WHERE id = ?",
                                    (signed.access_id,)).fetchone()
            if row is None:
                return False
            before = json.loads(self._open(signed.drive, "use", signed.access_id, row["use_enc"]) or "{}")
            use = _Use(signed.drive, row["first_used_at"], before.get("first_address"), now_s,
                       before.get("last_address"), before.get("client"))
            # Written a while ago, as far as we know: the first request after a restart writes.
            self._use[signed.access_id] = use
        use.drive = signed.drive
        if use.first_at is None:
            use.first_at, use.first_address = now_s, address
        use.last_at, use.last_address = now_s, address
        use.client = client or use.client
        use.dirty = True
        if use.written_at and tick - use.written_at < WRITE_EVERY:
            return False
        self._write(signed.access_id, use, tick)
        return True

    def _write(self, access_id: str, use: _Use, tick: float) -> None:
        blob = self._seal(use.drive, "use", access_id, json.dumps(
            {"first_address": use.first_address, "last_address": use.last_address, "client": use.client}))
        with self.conn:
            self.conn.execute("UPDATE music_access SET first_used_at = ?, last_used_at = ?, use_enc = ? WHERE id = ?",
                              (use.first_at, use.last_at, blob, access_id))
        use.written_at, use.dirty = tick, False

    def flush(self) -> int:
        """Writes every use not written yet (at shutdown). Returns how many."""
        tick, n = self._clock(), 0
        for access_id, use in list(self._use.items()):
            if use.dirty:
                self._write(access_id, use, tick)
                n += 1
        return n
