"""SQLite metadata store: the vault, drives, the folder tree, the chunk map,
where thumbnails are in Telegram, and replaced messages still to delete."""
from __future__ import annotations

import gzip
import os
import sqlite3
import tempfile

# mode: 'open'     wrapped_key is wrapped by the vault; no password, no recovery key
#       'password' wrapped_key is wrapped by the drive password bound to the vault
#       'legacy'   wrapped_key is wrapped by the drive password alone (drives made
#                  before the vault existed); upgraded to 'password' on unlock
DRIVES = """
CREATE TABLE IF NOT EXISTS drives (
    id                   TEXT PRIMARY KEY,
    name                 TEXT NOT NULL UNIQUE,
    mode                 TEXT NOT NULL CHECK (mode IN ('open', 'password', 'legacy')),
    kdf_salt             BLOB,
    kdf_params           TEXT,
    wrapped_key          BLOB NOT NULL,
    recovery_wrapped_key BLOB,
    created_at           INTEGER NOT NULL
);
"""

SCHEMA = DRIVES + """
CREATE TABLE IF NOT EXISTS vault (
    id                   INTEGER PRIMARY KEY CHECK (id = 1),
    kdf_salt             BLOB NOT NULL,
    kdf_params           TEXT NOT NULL,
    wrapped_key          BLOB NOT NULL,
    recovery_wrapped_key BLOB NOT NULL,
    created_at           INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
    id          TEXT PRIMARY KEY,
    drive_id    TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    parent_id   TEXT REFERENCES nodes(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('file', 'dir')),
    name_enc    BLOB NOT NULL,
    wrapped_key BLOB,
    size        INTEGER NOT NULL DEFAULT 0,
    chunk_size  INTEGER,
    state       TEXT NOT NULL DEFAULT 'ready' CHECK (state IN ('uploading', 'ready')),
    created_at  INTEGER NOT NULL,
    info_enc    BLOB
);
CREATE INDEX IF NOT EXISTS nodes_by_parent ON nodes(drive_id, parent_id);

-- At most one WebDAV password per drive; wrapped_key is the drive's master key under it.
CREATE TABLE IF NOT EXISTS webdav (
    drive_id    TEXT PRIMARY KEY REFERENCES drives(id) ON DELETE CASCADE,
    read_only   INTEGER NOT NULL,
    wrapped_key BLOB NOT NULL,
    created_at  INTEGER NOT NULL
);

-- pack_offset and pack_length are set when the chunk shares its message with
-- other small files' chunks (a pack), and say where in the message it is.
-- format is how the chunk is sealed (see crypto.py): 1 all at once, 2 in
-- 64 KiB segments. One file's chunks can be in different formats.
CREATE TABLE IF NOT EXISTS chunks (
    node_id     TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,
    chat_id     TEXT NOT NULL,
    message_id  INTEGER NOT NULL,
    file_id     TEXT NOT NULL,
    size        INTEGER NOT NULL,
    pack_offset INTEGER,
    pack_length INTEGER,
    format      INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (node_id, idx)
);
CREATE INDEX IF NOT EXISTS chunks_by_message ON chunks(chat_id, message_id);

-- Messages whose chunk was rewritten in a new message. Nothing points at
-- them now, but the snapshot in the channel still may: each is deleted once
-- a snapshot taken after it was replaced has been uploaded.
CREATE TABLE IF NOT EXISTS retired (
    id         INTEGER PRIMARY KEY,
    chat_id    TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    file_id    TEXT NOT NULL
);

-- Thumbnails kept in Telegram, always in a pack of thumbnails (never with
-- file chunks). The bytes at pack_offset are the thumbnail sealed with its
-- file's key, exactly as in the local thumbnail cache. A file with a cached
-- thumbnail but no row here has one waiting to be sent.
CREATE TABLE IF NOT EXISTS thumbs (
    node_id     TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    chat_id     TEXT NOT NULL,
    message_id  INTEGER NOT NULL,
    file_id     TEXT NOT NULL,
    pack_offset INTEGER NOT NULL,
    pack_length INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS thumbs_by_message ON thumbs(chat_id, message_id);
"""

#: Files whose only chunk is still on local disk, waiting for its pack.
UNSENT = ("kind = 'file' AND state = 'ready' "
          "AND NOT EXISTS (SELECT 1 FROM chunks c WHERE c.node_id = nodes.id)")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    _migrate(conn)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    if "info_enc" not in [r["name"] for r in conn.execute("PRAGMA table_info(nodes)")]:
        conn.execute("ALTER TABLE nodes ADD COLUMN info_enc BLOB")   # databases from before file details
    chunk_cols = [r["name"] for r in conn.execute("PRAGMA table_info(chunks)")]
    if "pack_offset" not in chunk_cols:
        conn.execute("ALTER TABLE chunks ADD COLUMN pack_offset INTEGER")   # databases from before packs
        conn.execute("ALTER TABLE chunks ADD COLUMN pack_length INTEGER")
    if "format" not in chunk_cols:
        # Databases from before segments: every chunk in them is format 1.
        conn.execute("ALTER TABLE chunks ADD COLUMN format INTEGER NOT NULL DEFAULT 1")
    conn.commit()
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Databases from before the vault have password-only drives with NOT NULL
    key columns. Rebuild the table; foreign keys must be off, or dropping the
    old table would cascade into every file."""
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(drives)")]
    if not cols or "mode" in cols:
        return
    conn.execute("PRAGMA foreign_keys=OFF")
    # Build the new table under another name and rename it last: renaming the
    # old one instead would repoint the foreign key in nodes at it.
    with conn:
        conn.execute(DRIVES.replace("IF NOT EXISTS drives", "drives_new"))
        conn.execute(
            "INSERT INTO drives_new (id, name, mode, kdf_salt, kdf_params, wrapped_key, recovery_wrapped_key, created_at) "
            "SELECT id, name, 'legacy', kdf_salt, kdf_params, wrapped_key, recovery_wrapped_key, created_at "
            "FROM drives")
        conn.execute("DROP TABLE drives")
        conn.execute("ALTER TABLE drives_new RENAME TO drives")
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("drive table migration broke a foreign key")


def snapshot(conn: sqlite3.Connection) -> bytes:
    """Consistent, compacted copy of the live database, gzipped. Files not in
    Telegram yet go in as unfinished, so a restore elsewhere removes them
    rather than listing files it can't read."""
    conn.commit()
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "snapshot.db")
        conn.execute("VACUUM INTO ?", (out,))
        copy = sqlite3.connect(out)
        try:
            with copy:
                copy.execute(f"UPDATE nodes SET state = 'uploading' WHERE {UNSENT}")
        finally:
            copy.close()
        with open(out, "rb") as f:
            return gzip.compress(f.read())


def restore(path: str, snapshot_bytes: bytes, overwrite: bool = False) -> None:
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(f"{path} already exists; refusing to overwrite")
    data = gzip.decompress(snapshot_bytes)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    with open(path, "wb") as f:
        f.write(data)
