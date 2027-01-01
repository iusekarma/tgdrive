"""SQLite metadata store: the vault, drives, the folder tree, the chunk map,
where thumbnails and video preview sheets are in Telegram, and replaced
messages still to delete."""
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
    info_enc    BLOB,
    trashed_at  INTEGER,
    content_hash BLOB
);
CREATE INDEX IF NOT EXISTS nodes_by_parent ON nodes(drive_id, parent_id);
-- trashed_at is set on an item put in the trash (not on what is under it):
-- it stays where it was, hidden, until restored or deleted for good.
CREATE INDEX IF NOT EXISTS nodes_in_trash ON nodes(drive_id, trashed_at) WHERE trashed_at IS NOT NULL;
-- content_hash is an HMAC-SHA256 of a file's contents under a key of its
-- drive's: the same for two files in a drive only if they are the same. NULL
-- if not known (files from before it, uploads a restart interrupted).
CREATE INDEX IF NOT EXISTS nodes_by_content ON nodes(drive_id, content_hash) WHERE content_hash IS NOT NULL;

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

-- A video's preview sheets: grids of frames from through the video, kept
-- like thumbnails (in thumbnail packs, sealed with the file's key). Level 0
-- is frames spread evenly through it; each further level the frames halfway
-- between all those before. A level of more than 16 frames is in parts of
-- 16. Level 99 (thumbs.FACES_LEVEL) is no level but the faces cut from a photo
-- or video, in grids of 64. A file with a cached sheet but no row here has one waiting to be sent.
CREATE TABLE IF NOT EXISTS sheets (
    node_id     TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    level       INTEGER NOT NULL,
    part        INTEGER NOT NULL,
    chat_id     TEXT NOT NULL,
    message_id  INTEGER NOT NULL,
    file_id     TEXT NOT NULL,
    pack_offset INTEGER NOT NULL,
    pack_length INTEGER NOT NULL,
    PRIMARY KEY (node_id, level, part)
);
CREATE INDEX IF NOT EXISTS sheets_by_message ON sheets(chat_id, message_id);

-- Files that could be read but no thumbnail (or, of a video, no preview sheets)
-- made of: what couldn't be made, and when that was found. Runs over many files leave them out. The row goes
-- once one is made after all.
CREATE TABLE IF NOT EXISTS unmakeable (
    node_id  TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    what     TEXT NOT NULL CHECK (what IN ('thumb', 'sheet')),
    found_at INTEGER NOT NULL,
    PRIMARY KEY (node_id, what)
);

-- A drive's music library: which folders it covers and how songs are
-- grouped, as JSON sealed with the drive's music key. No row, no library.
CREATE TABLE IF NOT EXISTS music_library (
    drive_id     TEXT PRIMARY KEY REFERENCES drives(id) ON DELETE CASCADE,
    settings_enc BLOB NOT NULL,
    updated_at   INTEGER NOT NULL
);

-- Listening history: one row per time a song was played. The ids and
-- times are plain, so counts and ranges are plain SQL; what a node is
-- stays sealed in nodes. node_id goes NULL when the file is deleted, and
-- the play still counts towards the time listened. listened_ms is the time
-- actually heard (seeking doesn't count), NULL when unknown; counted says
-- whether it was enough to be a listen (see music/history.py). source is
-- what playback started from, as a kind only ("album", "search"...).
-- orphan_enc is set on a play imported from Namida that matched no file
-- (node_id NULL): its path and details, sealed, to match it again later.
CREATE TABLE IF NOT EXISTS plays (
    id          TEXT PRIMARY KEY,
    drive_id    TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    node_id     TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    started_at  INTEGER NOT NULL,
    listened_ms INTEGER,
    duration_ms INTEGER,
    counted     INTEGER NOT NULL DEFAULT 0,
    source      TEXT,
    client      TEXT,
    orphan_enc  BLOB
);
CREATE INDEX IF NOT EXISTS plays_by_time ON plays(drive_id, started_at);
CREATE INDEX IF NOT EXISTS plays_by_node ON plays(node_id);

-- Seconds listened per drive and day (the listener's own calendar day).
-- seconds is fed by plays as they are reported; imported is the day's
-- total from a Namida backup, replaced (not added to) when it is imported
-- again. A day's time is the two together.
CREATE TABLE IF NOT EXISTS listen_days (
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    day      TEXT NOT NULL,
    seconds  REAL NOT NULL DEFAULT 0,
    imported REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (drive_id, day)
);

-- Favourites: songs (by node id), albums (al-...) and artists (ar-...)
-- starred, and when. Ids only, so a star outlives its song leaving the
-- library, and comes back with it.
CREATE TABLE IF NOT EXISTS stars (
    drive_id   TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL CHECK (kind IN ('song', 'album', 'artist')),
    target_id  TEXT NOT NULL,
    starred_at INTEGER NOT NULL,
    PRIMARY KEY (drive_id, kind, target_id)
);

-- Files and folders starred in the drive, and when. Apart from the music
-- stars above: it is the node's own, so deleting the node takes it away.
-- A star on something in the trash stays, and shows again when restored.
CREATE TABLE IF NOT EXISTS node_stars (
    node_id    TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    drive_id   TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    starred_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS node_stars_by_drive ON node_stars(drive_id, starred_at);

-- Photo albums (see gallery.py): a name sealed with the drive's album key,
-- and a set of photos and videos. cover_id is the file chosen to show it,
-- NULL for the newest; items go with their file.
CREATE TABLE IF NOT EXISTS albums (
    id         TEXT PRIMARY KEY,
    drive_id   TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    name_enc   BLOB NOT NULL,
    cover_id   TEXT REFERENCES nodes(id) ON DELETE SET NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS albums_by_drive ON albums(drive_id);

-- The gallery's settings per drive: the folders hidden from it, as JSON
-- sealed with the album key, so even their ids don't show.
CREATE TABLE IF NOT EXISTS gallery_settings (
    drive_id     TEXT PRIMARY KEY REFERENCES drives(id) ON DELETE CASCADE,
    settings_enc BLOB NOT NULL,
    updated_at   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS album_items (
    album_id TEXT NOT NULL REFERENCES albums(id) ON DELETE CASCADE,
    node_id  TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    added_at INTEGER NOT NULL,
    PRIMARY KEY (album_id, node_id)
);
CREATE INDEX IF NOT EXISTS album_items_by_node ON album_items(node_id);

-- Searching photos and videos by what is in them (see vision/search.py):
-- the model in use, and the drives it is turned on in. auto is 0 where new
-- files wait until someone asks for them to be looked at.
CREATE TABLE IF NOT EXISTS vision (
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    model TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vision_drives (
    drive_id   TEXT PRIMARY KEY REFERENCES drives(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    auto       INTEGER NOT NULL DEFAULT 1
);

-- What the model made of a photo or video, sealed with the file's key.
-- frames is how many of a video's preview frames were looked at (0: only its
-- thumbnail). vectors_enc is NULL when no picture of the file could be read.
CREATE TABLE IF NOT EXISTS vectors (
    node_id     TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    model       TEXT NOT NULL,
    frames      INTEGER NOT NULL DEFAULT 0,
    vectors_enc BLOB
);

-- Pairs of photos or videos that are alike (see vision/similar.py), a < b.
-- same: 1 if they are one picture, at another size, quality or crop, 0 if not,
-- by their pixels; 2 if they only look alike, by `score`. chosen: a person
-- said they aren't alike, whatever was found. The others can be found again, so
-- snapshots leave them out.
CREATE TABLE IF NOT EXISTS alike (
    a      TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    b      TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    same   INTEGER NOT NULL,
    chosen INTEGER NOT NULL DEFAULT 0,
    score  REAL,
    PRIMARY KEY (a, b)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_alike_b ON alike(b);

-- The vectors are backed up apart from the rest of the database (see
-- Storage.backup_vectors). changed_at: when the first change not in that backup
-- was made, NULL when there is none. The rest describes the last one stored.
CREATE TABLE IF NOT EXISTS vector_backup (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    changed_at INTEGER,
    stored_at  INTEGER,
    size       INTEGER,
    sha256     TEXT
);
-- The messages it is in, in order. live is 0 for those of one still being
-- sent (or that failed halfway): nothing reads them.
CREATE TABLE IF NOT EXISTS vector_parts (
    id         INTEGER PRIMARY KEY,
    chat_id    TEXT NOT NULL,
    message_id INTEGER NOT NULL,
    file_id    TEXT NOT NULL,
    size       INTEGER NOT NULL,
    live       INTEGER NOT NULL DEFAULT 0
);

-- Drives whose photos are looked through for faces. full: the photos
-- themselves too, not only their thumbnails. folders: only what is in these,
-- at any depth, as a JSON list of ids; null for the whole drive. Ids of folders
-- that are gone stay in it, so that nothing is looked through once all are,
-- not the whole drive. auto: as in vision_drives. grouped: the version of the
-- rules faces were last put together by (vision/grouping.py).
CREATE TABLE IF NOT EXISTS face_drives (
    drive_id   TEXT PRIMARY KEY REFERENCES drives(id) ON DELETE CASCADE,
    full       INTEGER NOT NULL DEFAULT 0,
    folders    TEXT,
    created_at INTEGER NOT NULL,
    auto       INTEGER NOT NULL DEFAULT 1,
    grouped    INTEGER NOT NULL DEFAULT 0
);

-- Files looked through, those with no face in them too. full is 0 for one of
-- which only the thumbnail (and, of a video, `frames` preview frames) was. A
-- video is 1 if `frames` larger ones were looked at while its preview was made.
-- readable is 0 when no picture of it could be read.
CREATE TABLE IF NOT EXISTS face_scans (
    node_id  TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    model    TEXT NOT NULL,
    full     INTEGER NOT NULL,
    frames   INTEGER NOT NULL DEFAULT 0,
    readable INTEGER NOT NULL DEFAULT 1
);

-- People, named (sealed with the drive's key for them) or only grouped.
-- other_names_enc: what else someone with a name goes by, a JSON list, sealed too.
CREATE TABLE IF NOT EXISTS people (
    id            TEXT PRIMARY KEY,
    drive_id      TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    name_enc      BLOB,
    cover_face_id TEXT REFERENCES faces(id) ON DELETE SET NULL,
    hidden        INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL,
    other_names_enc BLOB
);
CREATE INDEX IF NOT EXISTS people_by_drive ON people(drive_id);
CREATE INDEX IF NOT EXISTS people_by_cover ON people(cover_face_id);

-- Faces. Where each is and its vector are sealed with the file's key; whose
-- it is isn't, as with the photos in an album. by_hand: someone said so (with
-- no person: that it is nobody to know), and grouping leaves it alone. full:
-- seen in the photo itself, or large and sure in a larger frame of a video. A face that is neither is blurry, and only maybe
-- of who it is with. merged: it is a blurry one that came to be theirs when
-- someone made two people one, so grouping leaves it there, still a maybe.
-- not_face: someone said it is no face at all. It shows nowhere, and is only
-- kept for a later look at the file not to bring it back.
CREATE TABLE IF NOT EXISTS faces (
    id        TEXT PRIMARY KEY,
    node_id   TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    person_id TEXT REFERENCES people(id) ON DELETE SET NULL,
    by_hand   INTEGER NOT NULL DEFAULT 0,
    full      INTEGER NOT NULL,
    face_enc  BLOB NOT NULL,
    merged    INTEGER NOT NULL DEFAULT 0,
    not_face  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS faces_by_node ON faces(node_id);
CREATE INDEX IF NOT EXISTS faces_by_person ON faces(person_id);

-- The face someone chose to show a person by, cut from the photo itself, about
-- 25 KB: a sharper picture than any other face has. Sealed with the drive's key
-- for people. One of a face that isn't their cover any more doesn't count.
CREATE TABLE IF NOT EXISTS people_covers (
    person_id   TEXT PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    face_id     TEXT NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
    picture_enc BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS people_covers_by_face ON people_covers(face_id);

-- Whom a face was said not to be, for grouping not to say it again.
CREATE TABLE IF NOT EXISTS faces_apart (
    face_id   TEXT NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
    person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    PRIMARY KEY (face_id, person_id)
);
CREATE INDEX IF NOT EXISTS faces_apart_by_person ON faces_apart(person_id);

-- Ratings, 1 to 5, of songs, albums and artists (their ids don't overlap).
CREATE TABLE IF NOT EXISTS ratings (
    drive_id  TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    target_id TEXT NOT NULL,
    rating    INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    rated_at  INTEGER NOT NULL,
    PRIMARY KEY (drive_id, target_id)
);

-- Playlists. Name, comment and (for smart playlists, later) the rules are
-- sealed with the drive's music key; updated_at moves on every edit.
-- Items are in `position` order, which may have gaps: a deleted file takes
-- its items with it.
CREATE TABLE IF NOT EXISTS playlists (
    id          TEXT PRIMARY KEY,
    drive_id    TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL DEFAULT 'manual' CHECK (kind IN ('manual', 'smart')),
    name_enc    BLOB NOT NULL,
    comment_enc BLOB,
    rules_enc   BLOB,
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS playlists_by_drive ON playlists(drive_id);
CREATE TABLE IF NOT EXISTS playlist_items (
    playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    node_id     TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    added_at    INTEGER NOT NULL,
    PRIMARY KEY (playlist_id, position)
);
CREATE INDEX IF NOT EXISTS playlist_items_by_node ON playlist_items(node_id);

-- Play queues: the current one (the one used last) and the past ones.
-- items and original are JSON lists of node ids: the queue as it plays,
-- and, while shuffled, the order it was made in. position is the index of
-- the song playing, position_ms how far into it. source is the kind of
-- thing it was started from ("album"), label_enc its name, sealed.
-- updated_at and used_at are in milliseconds: a device compares
-- updated_at with its own copy's to tell whether another changed it.
CREATE TABLE IF NOT EXISTS queues (
    id          TEXT PRIMARY KEY,
    drive_id    TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    items       TEXT NOT NULL,
    original    TEXT,
    position    INTEGER NOT NULL DEFAULT 0,
    position_ms INTEGER NOT NULL DEFAULT 0,
    source      TEXT,
    label_enc   BLOB,
    starred     INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    used_at     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS queues_by_use ON queues(drive_id, used_at);

-- Sign-ins for music apps (the Subsonic API): API keys, and at most one
-- password per drive. wrapped_key is the drive's master key under the key
-- or password (the password's Argon2 salt and parameters in kdf_*), so an
-- app opens the drive by itself. key_enc is the key sealed with the drive's
-- music key, so it can be shown again while the drive is open; name_enc
-- and use_enc (the first and last address, and the app's name) likewise.
-- The times are plain.
CREATE TABLE IF NOT EXISTS music_access (
    id            TEXT PRIMARY KEY,
    drive_id      TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('key', 'password')),
    name_enc      BLOB,
    kdf_salt      BLOB,
    kdf_params    TEXT,
    wrapped_key   BLOB NOT NULL,
    key_enc       BLOB,
    created_at    INTEGER NOT NULL,
    first_used_at INTEGER,
    last_used_at  INTEGER,
    use_enc       BLOB
);
CREATE INDEX IF NOT EXISTS music_access_by_drive ON music_access(drive_id);
CREATE UNIQUE INDEX IF NOT EXISTS music_access_one_password ON music_access(drive_id) WHERE kind = 'password';

-- A resumable upload not finished yet (its node is 'uploading'): what a
-- restart needs to carry on from the chunks already stored. A node that is
-- 'uploading' without a row here was a single-request upload, and goes.
-- job is the server's own download sending it (see jobs), if one is: no
-- browser is offered it, and it isn't discarded for being idle while the job is kept.
CREATE TABLE IF NOT EXISTS uploads (
    node_id    TEXT PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
    size       INTEGER NOT NULL,
    modified   INTEGER,
    job        TEXT
);

-- Downloads the server runs itself (kind 'import' for a link, 'torrent'),
-- kept so a restart carries on with them once their drive is open again.
-- state_enc is the job's progress and setup_enc what it was given (the
-- request, with any cookies, or the .torrent file), each sealed with the
-- drive's key. Not in snapshots: what they need is on this server's disk.
CREATE TABLE IF NOT EXISTS jobs (
    id         TEXT PRIMARY KEY,
    kind       TEXT NOT NULL CHECK (kind IN ('import', 'torrent')),
    drive_id   TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    setup_enc  BLOB NOT NULL,
    state_enc  BLOB NOT NULL,
    created_at INTEGER NOT NULL
);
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
    node_cols = [r["name"] for r in conn.execute("PRAGMA table_info(nodes)")]
    if node_cols and "trashed_at" not in node_cols:
        # Databases from before the trash; before the schema, whose index needs the column.
        conn.execute("ALTER TABLE nodes ADD COLUMN trashed_at INTEGER")
    if node_cols and "content_hash" not in node_cols:
        # Databases from before content hashes; before the schema for the same reason.
        conn.execute("ALTER TABLE nodes ADD COLUMN content_hash BLOB")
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
    if "imported" not in [r["name"] for r in conn.execute("PRAGMA table_info(listen_days)")]:
        # Databases from before the Namida import.
        conn.execute("ALTER TABLE listen_days ADD COLUMN imported REAL NOT NULL DEFAULT 0")
    for table in ("vision_drives", "face_drives"):   # from when new files were always looked at
        if "auto" not in [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN auto INTEGER NOT NULL DEFAULT 1")
    face_cols = [r["name"] for r in conn.execute("PRAGMA table_info(face_drives)")]
    if "folders" not in face_cols:
        conn.execute("ALTER TABLE face_drives ADD COLUMN folders TEXT")   # from before looking in some folders
        if "folder_id" in face_cols:   # from when it could be only one
            conn.execute("UPDATE face_drives SET folders = json_array(folder_id) WHERE folder_id IS NOT NULL")
    if "grouped" not in face_cols:   # from before blurry faces were only maybes
        conn.execute("ALTER TABLE face_drives ADD COLUMN grouped INTEGER NOT NULL DEFAULT 0")
    if "merged" not in [r["name"] for r in conn.execute("PRAGMA table_info(faces)")]:
        conn.execute("ALTER TABLE faces ADD COLUMN merged INTEGER NOT NULL DEFAULT 0")
    if "not_face" not in [r["name"] for r in conn.execute("PRAGMA table_info(faces)")]:
        conn.execute("ALTER TABLE faces ADD COLUMN not_face INTEGER NOT NULL DEFAULT 0")
    if "score" not in [r["name"] for r in conn.execute("PRAGMA table_info(alike)")]:
        conn.execute("ALTER TABLE alike ADD COLUMN score REAL")   # from when all pairs were compared by their pixels
    if "other_names_enc" not in [r["name"] for r in conn.execute("PRAGMA table_info(people)")]:
        conn.execute("ALTER TABLE people ADD COLUMN other_names_enc BLOB")   # from when people had one name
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


#: gzip level for snapshots: 9 takes twice as long as 6 for under 1% less.
SNAPSHOT_GZIP_LEVEL = 6


def snapshot(conn: sqlite3.Connection) -> bytes:
    """Consistent, compacted copy of the live database, gzipped. Files not in
    Telegram yet go in as unfinished, so a restore elsewhere removes them
    rather than listing files it can't read; the server's own downloads are
    left out, as what they need is on this server's disk. So are the pairs of
    photos compared, other than those a person decided on, and the vectors
    once they have a backup of their own, which it then points at."""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "snapshot.db")
        snapshot_copy(conn, out)
        return compress_snapshot(snapshot_trim(out))


def compress_snapshot(raw: bytes) -> bytes:
    """The slow half of snapshot(): needs no connection, so it can run in a
    worker thread while the event loop goes on serving."""
    return gzip.compress(raw, compresslevel=SNAPSHOT_GZIP_LEVEL)


def snapshot_copy(conn: sqlite3.Connection, out: str) -> None:
    """The quick half of snapshot(): the database copied to `out` as it is
    right now. Uses the connection, so it runs on the event loop thread."""
    conn.commit()
    conn.execute("VACUUM INTO ?", (out,))


def snapshot_trim(out: str) -> bytes:
    """What a snapshot holds, from the copy at `out`, uncompressed. Needs
    only the copy, so it can run in a worker thread."""
    copy = sqlite3.connect(out)
    try:
        with copy:
            copy.execute(f"UPDATE nodes SET state = 'uploading' WHERE {UNSENT}")
            copy.execute("DELETE FROM jobs")
            apart = copy.execute("SELECT 1 FROM vector_parts WHERE live = 1").fetchone() is not None
            pairs = copy.execute("DELETE FROM alike WHERE NOT chosen").rowcount
            if apart:
                copy.execute("DELETE FROM vectors")
        if apart or pairs:
            copy.execute("VACUUM")   # or their pages would stay in the file
    finally:
        copy.close()
    with open(out, "rb") as f:
        return f.read()


def vectors_raw(path: str) -> bytes | None:
    """The vectors of the database at `path`, as a database of only them; None
    if it has none. Reads over a connection of its own, so it can run in a
    worker thread."""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "vectors.db")
        conn = sqlite3.connect(path)
        try:
            conn.execute("ATTACH ? AS saved", (out,))
            conn.execute("CREATE TABLE saved.vectors AS SELECT node_id, model, frames, vectors_enc FROM main.vectors")
            conn.commit()
            if conn.execute("SELECT 1 FROM saved.vectors LIMIT 1").fetchone() is None:
                return None
        finally:
            conn.close()
        with open(out, "rb") as f:
            return f.read()


def merge_vectors(path: str, data: bytes) -> int:
    """Puts vectors_raw()'s bytes (gzipped) into the database at `path`:
    those of files it has, in drives still searched by content, that have none
    yet. Returns how many."""
    with tempfile.TemporaryDirectory() as tmp:
        saved = os.path.join(tmp, "vectors.db")
        with open(saved, "wb") as f:
            f.write(gzip.decompress(data))
        conn = sqlite3.connect(path)
        try:
            conn.execute("ATTACH ? AS saved", (saved,))
            with conn:
                return conn.execute(
                    "INSERT OR IGNORE INTO main.vectors (node_id, model, frames, vectors_enc) "
                    "SELECT v.node_id, v.model, v.frames, v.vectors_enc FROM saved.vectors v "
                    "JOIN main.nodes n ON n.id = v.node_id "
                    "JOIN main.vision_drives d ON d.drive_id = n.drive_id").rowcount
        finally:
            conn.close()


def restore(path: str, snapshot_bytes: bytes, overwrite: bool = False) -> None:
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(f"{path} already exists; refusing to overwrite")
    data = gzip.decompress(snapshot_bytes)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    with open(path, "wb") as f:
        f.write(data)
