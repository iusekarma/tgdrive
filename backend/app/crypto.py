"""Key hierarchy and authenticated encryption.

    master password --Argon2id--> KEK --wraps--+
                                               +--> vault key
    master recovery key (random) -------wraps--+        |
                                                       HKDF
                                      +-----------------+-----------------+
                               open-drive key                      binding key
                                      |                                   |
                       wraps the master key of            HKDF(Argon2id(drive password),
                       drives without a password           binding key) wraps the master
                                                           key of password drives
    drive recovery key (random) --wraps--> drive master key  (password drives only)
    WebDAV password (random) -----wraps--> drive master key  (drives with WebDAV on)

    drive master key --HKDF--> file-key wrapping key, name key, music key, music id key,
                               content hash key
    per-file random key --AES-256-GCM--> chunks (in 64 KiB segments) and the thumbnail

Nothing here is ever stored unwrapped. The passwords and recovery keys
exist only outside the system.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_LEN = 32
NONCE_LEN = 12
TAG_LEN = 16
CHUNK_OVERHEAD = NONCE_LEN + TAG_LEN
SALT_LEN = 16

# Stored per drive, so these can be raised later without breaking old drives.
KDF_PARAMS = {"alg": "argon2id", "t": 3, "m_kib": 65536, "p": 4}

SNAPSHOT_PLAIN = b"TGD1"
SNAPSHOT_ENCRYPTED = b"TGD2"


class BadKey(Exception):
    """Wrong password / recovery key, or the ciphertext was modified."""


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(NONCE_LEN)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(blob[:NONCE_LEN], blob[NONCE_LEN:], aad)
    except (InvalidTag, ValueError):
        raise BadKey("decryption failed") from None


def _kdf(password: str, salt: bytes, params: dict) -> bytes:
    if params.get("alg") != "argon2id":
        raise ValueError(f"unsupported KDF: {params.get('alg')}")
    return Argon2id(
        salt=salt,
        length=KEY_LEN,
        iterations=params["t"],
        lanes=params["p"],
        memory_cost=params["m_kib"],
    ).derive(password.encode("utf-8"))


def _hkdf(key: bytes, info: bytes, salt: bytes | None = None) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=KEY_LEN, salt=salt, info=info).derive(key)


# --- recovery key -----------------------------------------------------------

def _format_recovery(raw: bytes) -> str:
    s = base64.b32encode(raw).decode().rstrip("=")
    return "-".join(s[i:i + 4] for i in range(0, len(s), 4))


def _parse_recovery(text: str) -> bytes:
    s = "".join(text.split()).replace("-", "").upper()
    s += "=" * (-len(s) % 8)
    try:
        raw = base64.b32decode(s)
    except Exception:
        raise BadKey("malformed recovery key") from None
    if len(raw) != KEY_LEN:
        raise BadKey("malformed recovery key")
    return raw


# --- vault ------------------------------------------------------------------

def new_vault_key() -> bytes:
    return os.urandom(KEY_LEN)


def wrap_vault_with_password(vault_key: bytes, password: str) -> tuple[bytes, dict, bytes]:
    """Returns (salt, kdf_params, wrapped_key)."""
    salt = os.urandom(SALT_LEN)
    params = dict(KDF_PARAMS)
    return salt, params, _seal(_kdf(password, salt, params), vault_key, b"tgdrive/vault-key/pw")


def unwrap_vault_with_password(password: str, salt: bytes, params: dict, wrapped: bytes) -> bytes:
    return _open(_kdf(password, salt, params), wrapped, b"tgdrive/vault-key/pw")


def wrap_vault_with_recovery(vault_key: bytes) -> tuple[str, bytes]:
    """Returns (recovery_key_to_show_once, wrapped_key)."""
    raw = os.urandom(KEY_LEN)
    kek = _hkdf(raw, b"tgdrive/vault-recovery")
    return _format_recovery(raw), _seal(kek, vault_key, b"tgdrive/vault-key/rk")


def unwrap_vault_with_recovery(recovery_key: str, wrapped: bytes) -> bytes:
    kek = _hkdf(_parse_recovery(recovery_key), b"tgdrive/vault-recovery")
    return _open(kek, wrapped, b"tgdrive/vault-key/rk")


class VaultKeys:
    """Subkeys of the unlocked vault. Lives in memory only."""

    def __init__(self, vault_key: bytes):
        self.vault_key = vault_key
        self._open = _hkdf(vault_key, b"tgdrive/open-drives")
        self._binding = _hkdf(vault_key, b"tgdrive/drive-binding")

    def wrap_open(self, drive_id: str, master_key: bytes) -> bytes:
        return _seal(self._open, master_key, b"tgdrive/drive-key/open|" + drive_id.encode())

    def unwrap_open(self, drive_id: str, wrapped: bytes) -> bytes:
        return _open(self._open, wrapped, b"tgdrive/drive-key/open|" + drive_id.encode())

    def bind(self, drive_id: str, password_kek: bytes) -> bytes:
        """A drive password alone opens nothing: its KEK is mixed with the vault."""
        return _hkdf(password_kek, b"tgdrive/drive-key/bound|" + drive_id.encode(), salt=self._binding)


# --- drive master key -------------------------------------------------------

def wrap_with_password(drive_id: str, master_key: bytes, password: str,
                       vault: VaultKeys | None = None) -> tuple[bytes, dict, bytes]:
    """Returns (salt, kdf_params, wrapped_key). Without a vault this is the
    legacy, password-only wrapping, kept so old drives can still be opened."""
    salt = os.urandom(SALT_LEN)
    params = dict(KDF_PARAMS)
    kek = _kdf(password, salt, params)
    if vault is None:
        return salt, params, _seal(kek, master_key, b"tgdrive/drive-key/pw|" + drive_id.encode())
    return salt, params, _seal(vault.bind(drive_id, kek), master_key, b"tgdrive/drive-key/bound|" + drive_id.encode())


def unwrap_with_password(drive_id: str, password: str, salt: bytes, params: dict, wrapped: bytes,
                         vault: VaultKeys | None = None) -> bytes:
    kek = _kdf(password, salt, params)
    if vault is None:
        return _open(kek, wrapped, b"tgdrive/drive-key/pw|" + drive_id.encode())
    return _open(vault.bind(drive_id, kek), wrapped, b"tgdrive/drive-key/bound|" + drive_id.encode())


def wrap_with_recovery(drive_id: str, master_key: bytes) -> tuple[str, bytes]:
    """Returns (recovery_key_to_show_once, wrapped_key)."""
    raw = os.urandom(KEY_LEN)
    kek = _hkdf(raw, b"tgdrive/recovery")
    return _format_recovery(raw), _seal(kek, master_key, b"tgdrive/drive-key/rk|" + drive_id.encode())


def unwrap_with_recovery(drive_id: str, recovery_key: str, wrapped: bytes) -> bytes:
    kek = _hkdf(_parse_recovery(recovery_key), b"tgdrive/recovery")
    return _open(kek, wrapped, b"tgdrive/drive-key/rk|" + drive_id.encode())


# --- WebDAV access password -------------------------------------------------
#
# Generated, never chosen: 160 random bits can't be guessed, so a fast HKDF
# is enough and every WebDAV request can check it without Argon2. It opens
# its one drive on its own, with no master password, which is what lets a
# mounted drive keep working while the web UI is locked or after a restart.

ACCESS_LEN = 20


def _access_aad(drive_id: str, read_only: bool) -> bytes:
    # The access level is bound in, so flipping it in the database breaks the key.
    return b"tgdrive/drive-key/dav|" + drive_id.encode() + (b"|ro" if read_only else b"|rw")


def _parse_access(text: str) -> bytes:
    s = "".join(text.split()).replace("-", "").upper()
    s += "=" * (-len(s) % 8)
    try:
        raw = base64.b32decode(s)
    except Exception:
        raise BadKey("malformed access password") from None
    if len(raw) != ACCESS_LEN:
        raise BadKey("malformed access password")
    return raw


def wrap_with_access(drive_id: str, master_key: bytes, read_only: bool) -> tuple[str, bytes]:
    """Returns (password_to_show_once, wrapped_key)."""
    raw = os.urandom(ACCESS_LEN)
    kek = _hkdf(raw, b"tgdrive/webdav")
    return _format_recovery(raw), _seal(kek, master_key, _access_aad(drive_id, read_only))


def unwrap_with_access(drive_id: str, password: str, read_only: bool, wrapped: bytes) -> bytes:
    kek = _hkdf(_parse_access(password), b"tgdrive/webdav")
    return _open(kek, wrapped, _access_aad(drive_id, read_only))


# --- Subsonic sign-ins ------------------------------------------------------
#
# Music apps sign in to one drive with an API key (random, checked with a
# fast HKDF like the WebDAV password, since apps send it with every request,
# covers and streams included) or a password chosen for them (Argon2). Each
# wraps the drive's master key by itself, so an app keeps working while the
# web UI is locked. The access id is bound in, so a wrapped key can't be
# moved to another row.

MUSIC_KEY_LEN = 20


def _music_aad(drive_id: str, access_id: str, kind: str) -> bytes:
    return f"tgdrive/drive-key/subsonic|{drive_id}|{access_id}|{kind}".encode()


def wrap_with_music_key(drive_id: str, access_id: str, master_key: bytes) -> tuple[bytes, bytes]:
    """Returns (the key's random secret, wrapped_key)."""
    secret = os.urandom(MUSIC_KEY_LEN)
    kek = _hkdf(secret, b"tgdrive/subsonic-key")
    return secret, _seal(kek, master_key, _music_aad(drive_id, access_id, "key"))


def unwrap_with_music_key(drive_id: str, access_id: str, secret: bytes, wrapped: bytes) -> bytes:
    kek = _hkdf(secret, b"tgdrive/subsonic-key")
    return _open(kek, wrapped, _music_aad(drive_id, access_id, "key"))


def wrap_with_music_password(drive_id: str, access_id: str, master_key: bytes,
                             password: str) -> tuple[bytes, dict, bytes]:
    """Returns (salt, kdf_params, wrapped_key)."""
    salt = os.urandom(SALT_LEN)
    params = dict(KDF_PARAMS)
    kek = _kdf(password, salt, params)
    return salt, params, _seal(kek, master_key, _music_aad(drive_id, access_id, "password"))


def unwrap_with_music_password(drive_id: str, access_id: str, password: str, salt: bytes, params: dict,
                               wrapped: bytes) -> bytes:
    kek = _kdf(password, salt, params)
    return _open(kek, wrapped, _music_aad(drive_id, access_id, "password"))


def new_master_key() -> bytes:
    return os.urandom(KEY_LEN)


class DriveKeys:
    """Subkeys of an unlocked drive. Lives in memory only."""

    def __init__(self, master_key: bytes):
        self.master_key = master_key
        self._file_wrap = _hkdf(master_key, b"tgdrive/file-keys")
        self._names = _hkdf(master_key, b"tgdrive/names")
        self._music = _hkdf(master_key, b"tgdrive/music")
        self._music_ids = _hkdf(master_key, b"tgdrive/music-ids")
        self._jobs = _hkdf(master_key, b"tgdrive/jobs")
        self._albums = _hkdf(master_key, b"tgdrive/albums")
        self._people = _hkdf(master_key, b"tgdrive/people")
        self._contents = _hkdf(master_key, b"tgdrive/content-hash")

    def new_file_key(self, node_id: str) -> tuple[bytes, bytes]:
        """Returns (file_key, wrapped_file_key)."""
        key = os.urandom(KEY_LEN)
        return key, _seal(self._file_wrap, key, b"tgdrive/file-key|" + node_id.encode())

    def unwrap_file_key(self, node_id: str, wrapped: bytes) -> bytes:
        return _open(self._file_wrap, wrapped, b"tgdrive/file-key|" + node_id.encode())

    def encrypt_name(self, node_id: str, name: str) -> bytes:
        return _seal(self._names, name.encode("utf-8"), b"tgdrive/name|" + node_id.encode())

    def decrypt_name(self, node_id: str, blob: bytes) -> str:
        return _open(self._names, blob, b"tgdrive/name|" + node_id.encode()).decode("utf-8")

    # The music library: its settings (and later its playlists and the like)
    # sealed with a key of their own, and ids for albums and artists that stay
    # the same from one build to the next without giving away their names.

    def seal_music(self, what: str, data: bytes) -> bytes:
        """`what` says what the data is ("library", ...), and is bound to it."""
        return _seal(self._music, data, b"tgdrive/music|" + what.encode())

    def open_music(self, what: str, blob: bytes) -> bytes:
        return _open(self._music, blob, b"tgdrive/music|" + what.encode())

    def seal_job(self, job_id: str, what: str, data: bytes) -> bytes:
        """A download the server runs, kept for after a restart: `what` is
        the part of it ("setup", "state"), bound to it with the job's id."""
        return _seal(self._jobs, data, f"tgdrive/job|{job_id}|{what}".encode())

    def open_job(self, job_id: str, what: str, blob: bytes) -> bytes:
        return _open(self._jobs, blob, f"tgdrive/job|{job_id}|{what}".encode())

    def seal_album(self, album_id: str, data: bytes) -> bytes:
        """A photo album's name, bound to the album's id."""
        return _seal(self._albums, data, f"tgdrive/album|{album_id}|name".encode())

    def open_album(self, album_id: str, blob: bytes) -> bytes:
        return _open(self._albums, blob, f"tgdrive/album|{album_id}|name".encode())

    def seal_person(self, person_id: str, name: str) -> bytes:
        """The name of a person in photos, bound to the person's id."""
        return _seal(self._people, name.encode("utf-8"), f"tgdrive/person|{person_id}|name".encode())

    def open_person(self, person_id: str, blob: bytes) -> str:
        return _open(self._people, blob, f"tgdrive/person|{person_id}|name".encode()).decode("utf-8")

    def seal_other_names(self, person_id: str, data: bytes) -> bytes:
        """What else a person goes by, bound to their id."""
        return _seal(self._people, data, f"tgdrive/person|{person_id}|other-names".encode())

    def open_other_names(self, person_id: str, blob: bytes) -> bytes:
        return _open(self._people, blob, f"tgdrive/person|{person_id}|other-names".encode())

    def seal_cover(self, person_id: str, face_id: str, picture: bytes) -> bytes:
        """The picture a person is shown by, bound to them and the face in it."""
        return _seal(self._people, picture, f"tgdrive/person|{person_id}|cover|{face_id}".encode())

    def open_cover(self, person_id: str, face_id: str, blob: bytes) -> bytes:
        return _open(self._people, blob, f"tgdrive/person|{person_id}|cover|{face_id}".encode())

    def seal_gallery(self, drive_id: str, data: bytes) -> bytes:
        """The gallery's settings (folders hidden from it), with the album key."""
        return _seal(self._albums, data, f"tgdrive/gallery|{drive_id}|settings".encode())

    def open_gallery(self, drive_id: str, blob: bytes) -> bytes:
        return _open(self._albums, blob, f"tgdrive/gallery|{drive_id}|settings".encode())

    def music_id(self, kind: str, key: str) -> str:
        """A short id for an album or artist, from what identifies it."""
        mac = hmac.new(self._music_ids, kind.encode() + b"\0" + key.encode("utf-8"), hashlib.sha256)
        return mac.hexdigest()[:16]

    def content_hasher(self) -> hmac.HMAC:
        """Hashes a file's contents, to find copies of it in the same drive.
        Keyed, so the database doesn't show whether a known file is in it."""
        return hmac.new(self._contents, digestmod=hashlib.sha256)


# --- thumbnails -------------------------------------------------------------

def encrypt_thumbnail(file_key: bytes, node_id: str, data: bytes) -> bytes:
    return _seal(file_key, data, b"tgdrive/thumbnail|" + node_id.encode())


def decrypt_thumbnail(file_key: bytes, node_id: str, blob: bytes) -> bytes:
    return _open(file_key, blob, b"tgdrive/thumbnail|" + node_id.encode())


def _sheet_aad(node_id: str, level: int, part: int) -> bytes:
    # Its place too, so one file's sheets can't be passed off as each other.
    return f"tgdrive/sheet|{node_id}|{level}|{part}".encode()


def encrypt_sheet(file_key: bytes, node_id: str, level: int, part: int, data: bytes) -> bytes:
    return _seal(file_key, data, _sheet_aad(node_id, level, part))


def decrypt_sheet(file_key: bytes, node_id: str, level: int, part: int, blob: bytes) -> bytes:
    return _open(file_key, blob, _sheet_aad(node_id, level, part))


def encrypt_vectors(file_key: bytes, node_id: str, data: bytes) -> bytes:
    """What a model made of the file's pictures, to search by (see vision/search.py)."""
    return _seal(file_key, data, b"tgdrive/vectors|" + node_id.encode())


def decrypt_vectors(file_key: bytes, node_id: str, blob: bytes) -> bytes:
    return _open(file_key, blob, b"tgdrive/vectors|" + node_id.encode())


def encrypt_face(file_key: bytes, node_id: str, face_id: str, data: bytes) -> bytes:
    """Where a face in the file is, and its vector (see vision/people.py)."""
    return _seal(file_key, data, f"tgdrive/face|{node_id}|{face_id}".encode())


def decrypt_face(file_key: bytes, node_id: str, face_id: str, blob: bytes) -> bytes:
    return _open(file_key, blob, f"tgdrive/face|{node_id}|{face_id}".encode())


# --- file details -----------------------------------------------------------

def encrypt_info(file_key: bytes, node_id: str, data: bytes) -> bytes:
    return _seal(file_key, data, b"tgdrive/info|" + node_id.encode())


def decrypt_info(file_key: bytes, node_id: str, blob: bytes) -> bytes:
    return _open(file_key, blob, b"tgdrive/info|" + node_id.encode())


# --- chunks -----------------------------------------------------------------
#
# Two formats, recorded per chunk in the database:
#
#   1  the whole chunk sealed at once: nonce | ciphertext | tag. Nothing can
#      be released until all of it has arrived and the tag is checked.
#   2  the chunk cut into SEGMENT_SIZE pieces, each sealed on its own. A
#      reader checks and releases each piece as it arrives, and a range read
#      fetches only the pieces it covers. Every new chunk is written this way.

SEGMENT_SIZE = 64 * 1024
SEGMENT_STRIDE = SEGMENT_SIZE + CHUNK_OVERHEAD   # a whole segment, sealed


def _chunk_aad(node_id: str, idx: int, final: bool) -> bytes:
    # Binds each chunk to its file, its position, and whether it is the last
    # one, so blobs cannot be swapped, reordered or truncated undetected.
    return b"tgdrive/chunk|" + node_id.encode() + b"|" + struct.pack(">QB", idx, int(final))


def _segment_aad(node_id: str, idx: int, final: bool, seg: int, last: bool) -> bytes:
    # As a chunk's, plus the segment's place in the chunk and whether it is the
    # chunk's last, so segments can't be moved, dropped from the end, or passed
    # off as part of a format 1 chunk (a different prefix).
    return (b"tgdrive/chunk2|" + node_id.encode() + b"|"
            + struct.pack(">QBQB", idx, int(final), seg, int(last)))


def segment_count(size: int) -> int:
    """Segments in a format 2 chunk of `size` plaintext bytes; an empty chunk has one."""
    return max(1, -(-size // SEGMENT_SIZE))


def sealed_size(fmt: int, size: int) -> int:
    """How many bytes a chunk of `size` plaintext bytes takes up in a message."""
    return size + CHUNK_OVERHEAD * (1 if fmt == 1 else segment_count(size))


def encrypt_chunk(file_key: bytes, node_id: str, idx: int, final: bool, data: bytes) -> bytes:
    """Format 1. Only tests still write it; see encrypt_segments."""
    return _seal(file_key, data, _chunk_aad(node_id, idx, final))


def decrypt_chunk(file_key: bytes, node_id: str, idx: int, final: bool, blob: bytes) -> bytes:
    """Format 1."""
    return _open(file_key, blob, _chunk_aad(node_id, idx, final))


def encrypt_segments(file_key: bytes, node_id: str, idx: int, final: bool, data: bytes) -> bytes:
    """Format 2: each segment with its own random nonce."""
    aead = AESGCM(file_key)
    n = segment_count(len(data))
    out = bytearray()
    for seg in range(n):
        nonce = os.urandom(NONCE_LEN)
        piece = data[seg * SEGMENT_SIZE:(seg + 1) * SEGMENT_SIZE]
        out += nonce + aead.encrypt(nonce, piece, _segment_aad(node_id, idx, final, seg, seg == n - 1))
    return bytes(out)


def segment_opener(file_key: bytes, node_id: str, idx: int, final: bool):
    """For a format 2 chunk: a function (seg, last, sealed) -> plaintext that
    checks one segment, so a reader can release each as it arrives."""
    aead = AESGCM(file_key)

    def open_segment(seg: int, last: bool, sealed: bytes) -> bytes:
        try:
            return aead.decrypt(sealed[:NONCE_LEN], sealed[NONCE_LEN:],
                                _segment_aad(node_id, idx, final, seg, last))
        except (InvalidTag, ValueError):
            raise BadKey("decryption failed") from None
    return open_segment


def decrypt_segments(file_key: bytes, node_id: str, idx: int, final: bool, blob: bytes) -> bytes:
    """Format 2, all at once. The segment count comes from the blob's length,
    so a blob cut short or extended fails on the segment that is wrongly last."""
    open_segment = segment_opener(file_key, node_id, idx, final)
    n = max(1, -(-len(blob) // SEGMENT_STRIDE))
    return b"".join(open_segment(seg, seg == n - 1, blob[seg * SEGMENT_STRIDE:(seg + 1) * SEGMENT_STRIDE])
                    for seg in range(n))


def open_chunk(fmt: int, file_key: bytes, node_id: str, idx: int, final: bool, blob: bytes) -> bytes:
    """A whole chunk of either format."""
    if fmt == 1:
        return decrypt_chunk(file_key, node_id, idx, final, blob)
    if fmt == 2:
        return decrypt_segments(file_key, node_id, idx, final, blob)
    raise ValueError(f"unknown chunk format: {fmt}")


# --- database snapshot ------------------------------------------------------

def seal_snapshot(data: bytes, passphrase: str | None) -> bytes:
    if not passphrase:
        return SNAPSHOT_PLAIN + data
    salt = os.urandom(SALT_LEN)
    kek = _kdf(passphrase, salt, KDF_PARAMS)
    return SNAPSHOT_ENCRYPTED + salt + _seal(kek, data, b"tgdrive/snapshot")


def open_snapshot(blob: bytes, passphrase: str | None) -> bytes:
    magic, body = blob[:4], blob[4:]
    if magic == SNAPSHOT_PLAIN:
        return body
    if magic == SNAPSHOT_ENCRYPTED:
        if not passphrase:
            raise BadKey("snapshot is encrypted; set TGDRIVE_BACKUP_PASSPHRASE")
        kek = _kdf(passphrase, body[:SALT_LEN], KDF_PARAMS)
        return _open(kek, body[SALT_LEN:], b"tgdrive/snapshot")
    raise ValueError("not a tgdrive snapshot")
