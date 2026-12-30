# Data model

The schema is in [backend/app/db.py](../backend/app/db.py). SQLite runs in
WAL mode with foreign keys on.

```mermaid
erDiagram
    vault {
        INTEGER id PK "always 1"
        BLOB kdf_salt
        TEXT kdf_params "JSON: argon2id t, m_kib, p"
        BLOB wrapped_key "vault key under the master password"
        BLOB recovery_wrapped_key "vault key under the recovery key"
        INTEGER created_at
    }
    drives {
        TEXT id PK "uuid4 hex"
        TEXT name UK "plaintext label"
        TEXT mode "open, password or legacy"
        BLOB kdf_salt "NULL when open"
        TEXT kdf_params "NULL when open"
        BLOB wrapped_key "drive master key, wrapped"
        BLOB recovery_wrapped_key "NULL when open"
        INTEGER created_at
    }
    nodes {
        TEXT id PK "uuid4 hex"
        TEXT drive_id FK
        TEXT parent_id FK "NULL = drive root"
        TEXT kind "file | dir"
        BLOB name_enc "AES-GCM under the name key"
        BLOB wrapped_key "file key, NULL for dirs"
        INTEGER size
        INTEGER chunk_size "chunk size used for this file"
        TEXT state "uploading | ready"
        INTEGER created_at
        BLOB info_enc "file details as JSON, sealed with the file key; NULL if none"
        INTEGER trashed_at "set on an item in the trash (not on what is under it); NULL otherwise"
        BLOB content_hash "HMAC-SHA256 of the contents; NULL if not known"
    }
    webdav {
        TEXT drive_id PK,FK
        INTEGER read_only "bound into the key's AAD"
        BLOB wrapped_key "drive master key under the WebDAV password"
        INTEGER created_at
    }
    chunks {
        TEXT node_id PK,FK
        INTEGER idx PK
        TEXT chat_id "channel"
        INTEGER message_id "durable reference"
        TEXT file_id "per-bot download handle"
        INTEGER size "plaintext bytes"
        INTEGER pack_offset "set when the message is a pack"
        INTEGER pack_length
        INTEGER format "1 sealed whole, 2 in 64 KiB segments"
    }
    retired {
        INTEGER id PK
        TEXT chat_id
        INTEGER message_id "replaced; deleted after the next snapshot"
        TEXT file_id
    }
    thumbs {
        TEXT node_id PK,FK
        TEXT chat_id "channel"
        INTEGER message_id "a pack of thumbnails"
        TEXT file_id "per-bot download handle"
        INTEGER pack_offset "where in the message"
        INTEGER pack_length
    }
    music_library {
        TEXT drive_id PK,FK
        BLOB settings_enc "folders and grouping rules, JSON, sealed with the drive's music key"
        INTEGER updated_at
    }
    plays {
        TEXT id PK "made by the client"
        TEXT drive_id FK
        TEXT node_id FK "NULL once the file is deleted"
        INTEGER started_at
        INTEGER listened_ms "time heard, seeking excluded"
        INTEGER duration_ms
        INTEGER counted "a listen, by the library's rule"
        TEXT source "a kind only: album, search..."
        TEXT client
        BLOB orphan_enc "unused until imports"
    }
    listen_days {
        TEXT drive_id PK,FK
        TEXT day PK "the listener's date"
        REAL seconds
    }
    stars {
        TEXT drive_id PK,FK
        TEXT kind PK "song, album or artist"
        TEXT target_id PK "node id, al-... or ar-..."
        INTEGER starred_at
    }
    albums {
        TEXT id PK
        TEXT drive_id FK
        BLOB name_enc "sealed with the drive's album key"
        TEXT cover_id FK "NULL: the newest"
        INTEGER created_at
        INTEGER updated_at
    }
    gallery_settings {
        TEXT drive_id PK,FK
        BLOB settings_enc "hidden folders, sealed with the album key"
        INTEGER updated_at
    }
    vision {
        INTEGER id PK "always 1"
        TEXT model "used for every drive"
    }
    vision_drives {
        TEXT drive_id PK,FK
        INTEGER created_at
        INTEGER auto "0: new files wait to be asked for"
    }
    vectors {
        TEXT node_id PK,FK
        TEXT model
        INTEGER frames "of a video looked at"
        BLOB vectors_enc "sealed with the file's key; NULL: no readable picture"
    }
    face_drives {
        TEXT drive_id PK,FK
        INTEGER full "photos themselves too, not only thumbnails"
        TEXT folders "JSON list of the only folders looked in; NULL: the whole drive"
        INTEGER created_at
        INTEGER auto "0: new files wait to be asked for"
        INTEGER grouped "version of the rules people were last put together by"
    }
    face_scans {
        TEXT node_id PK,FK
        TEXT model
        INTEGER full
        INTEGER frames "of a video looked at"
        INTEGER readable
    }
    people {
        TEXT id PK
        TEXT drive_id FK
        BLOB name_enc "sealed with the drive's key for them; NULL: no name"
        BLOB other_names_enc "what else they go by, a JSON list, sealed the same way"
        TEXT cover_face_id FK
        INTEGER hidden
        INTEGER created_at
    }
    faces {
        TEXT id PK
        TEXT node_id FK
        TEXT person_id FK "NULL: nobody known"
        INTEGER by_hand "someone said whose it is"
        INTEGER full "seen in the photo itself, not a thumbnail or video"
        BLOB face_enc "place and vector, sealed with the file's key"
        INTEGER merged "blurry, and theirs by merging people: stays, as a maybe"
        INTEGER not_face "someone said it isn't a face: kept, so it isn't found again, and shown nowhere"
    }
    people_covers {
        TEXT person_id PK,FK
        TEXT face_id FK
        BLOB picture_enc "the face chosen, cut from its photo; sealed with the key for people"
    }
    faces_apart {
        TEXT face_id PK,FK
        TEXT person_id PK,FK
    }
    album_items {
        TEXT album_id PK,FK
        TEXT node_id PK,FK
        INTEGER added_at
    }
    unmakeable {
        TEXT node_id PK,FK
        TEXT what PK "thumb or sheet"
        INTEGER found_at
    }
    node_stars {
        TEXT node_id PK,FK
        TEXT drive_id FK
        INTEGER starred_at
    }
    ratings {
        TEXT drive_id PK,FK
        TEXT target_id PK
        INTEGER rating "1 to 5"
        INTEGER rated_at
    }
    playlists {
        TEXT id PK
        TEXT drive_id FK
        TEXT kind "manual; smart later"
        BLOB name_enc "sealed with the music key"
        BLOB comment_enc
        BLOB rules_enc "unused until smart playlists"
        INTEGER created_at
        INTEGER updated_at "moves on every edit"
    }
    playlist_items {
        TEXT playlist_id PK,FK
        INTEGER position PK "may have gaps"
        TEXT node_id FK
        INTEGER added_at
    }
    queues {
        TEXT id PK
        TEXT drive_id FK
        TEXT items "JSON node ids, in playing order"
        TEXT original "JSON node ids, the order made in, while shuffled"
        INTEGER position "the song playing"
        INTEGER position_ms "how far into it"
        TEXT source "a kind only"
        BLOB label_enc "its name, sealed"
        INTEGER starred
        INTEGER created_at
        INTEGER updated_at "ms"
        INTEGER used_at "ms; the newest is the current queue"
    }
    music_access {
        TEXT id PK "in the key itself, so a key finds its row"
        TEXT drive_id FK
        TEXT kind "key or password"
        BLOB name_enc "sealed with the music key"
        BLOB kdf_salt "a password's Argon2"
        TEXT kdf_params
        BLOB wrapped_key "the drive's master key, under the key or password"
        BLOB key_enc "the key, sealed, to show again"
        INTEGER created_at
        INTEGER first_used_at
        INTEGER last_used_at
        BLOB use_enc "addresses and app name, sealed"
    }
    uploads {
        TEXT node_id PK,FK "a node in state uploading"
        INTEGER size
        INTEGER modified "the browser's last-modified time"
        TEXT job "the server's download sending it, or NULL"
    }
    jobs {
        TEXT id PK
        TEXT kind "import | torrent"
        TEXT drive_id FK
        BLOB setup_enc "what it was given, sealed with the drive's key"
        BLOB state_enc "its progress, sealed with the drive's key"
        INTEGER created_at
    }
    drives ||--o{ nodes : "ON DELETE CASCADE"
    nodes ||--o| uploads : "ON DELETE CASCADE"
    drives ||--o{ jobs : "ON DELETE CASCADE"
    drives ||--o| webdav : "ON DELETE CASCADE"
    drives ||--o| music_library : "ON DELETE CASCADE"
    drives ||--o{ plays : "ON DELETE CASCADE"
    drives ||--o{ listen_days : "ON DELETE CASCADE"
    nodes ||--o{ plays : "ON DELETE SET NULL"
    drives ||--o{ stars : "ON DELETE CASCADE"
    drives ||--o{ node_stars : "ON DELETE CASCADE"
    nodes ||--o| node_stars : "ON DELETE CASCADE"
    drives ||--o{ albums : "ON DELETE CASCADE"
    drives ||--o| gallery_settings : "ON DELETE CASCADE"
    drives ||--o| vision_drives : "ON DELETE CASCADE"
    nodes ||--o| vectors : "ON DELETE CASCADE"
    drives ||--o| face_drives : "ON DELETE CASCADE"
    nodes ||--o| face_scans : "ON DELETE CASCADE"
    drives ||--o{ people : "ON DELETE CASCADE"
    nodes ||--o{ faces : "ON DELETE CASCADE"
    people ||--o{ faces : "ON DELETE SET NULL"
    faces ||--o{ people : "cover_face_id, ON DELETE SET NULL"
    faces ||--o{ faces_apart : "ON DELETE CASCADE"
    people ||--o| people_covers : "ON DELETE CASCADE"
    faces ||--o{ people_covers : "ON DELETE CASCADE"
    people ||--o{ faces_apart : "ON DELETE CASCADE"
    albums ||--o{ album_items : "ON DELETE CASCADE"
    nodes ||--o{ album_items : "ON DELETE CASCADE"
    nodes ||--o{ albums : "cover_id, ON DELETE SET NULL"
    drives ||--o{ ratings : "ON DELETE CASCADE"
    drives ||--o{ playlists : "ON DELETE CASCADE"
    drives ||--o{ queues : "ON DELETE CASCADE"
    drives ||--o{ music_access : "ON DELETE CASCADE"
    playlists ||--o{ playlist_items : "ON DELETE CASCADE"
    nodes ||--o{ playlist_items : "ON DELETE CASCADE"
    nodes ||--o{ nodes : "parent_id, CASCADE"
    nodes ||--o{ chunks : "ON DELETE CASCADE"
    nodes ||--o| thumbs : "ON DELETE CASCADE"
    nodes ||--o{ unmakeable : "ON DELETE CASCADE"
```

`vault` holds one row. Drives are not linked to it by a foreign key; the link
is cryptographic (see [crypto.md](crypto.md)).

## Notes on the tables

**`drives.mode`** decides how `wrapped_key` is opened:

| mode | `wrapped_key` is wrapped by | Recovery key? |
|---|---|---|
| `open` | the vault's open-drive key | no |
| `password` | drive password bound to the vault | yes |
| `legacy` | drive password alone (pre-vault databases) | yes; upgraded to `password` on next unlock |

`db._migrate()` converts a pre-vault `drives` table (no `mode` column) by
building `drives_new`, copying rows in as `legacy`, dropping the old table
and renaming. Foreign keys are switched off for this, or dropping the old
table would cascade into every node.

**`nodes`** is the folder tree for all drives. Both files and folders are
nodes. Names are encrypted, so the database cannot sort or search by name:
`Storage.list()` decrypts and sorts in Python (folders first, then by name),
and `Storage.search()` decrypts every name in the drive, or under one folder, in memory. The index
`nodes_by_parent (drive_id, parent_id)` keeps folder listings fast.

Name uniqueness within a folder is enforced in Python
(`Storage._check_target`) by decrypting the folder's names, since equal
names encrypt to different ciphertexts. Nodes in state `uploading` count, so
two uploads cannot claim the same name.

**`webdav`** has a row for each drive that can be mounted over WebDAV. Its
`wrapped_key` opens the drive with the WebDAV password alone (see
[crypto.md](crypto.md#webdav-passwords)). Turning WebDAV off deletes the row;
a new password replaces it.

**`chunks`** maps a file to its Telegram messages. Chunk `idx` holds
plaintext bytes `[idx * chunk_size, idx * chunk_size + size)`. `chunk_size`
is stored per file, so changing `TGDRIVE_CHUNK_SIZE` later does not break
existing files. `message_id` is the durable reference; `file_id` is a
download handle that belongs to the bot that received it, and is
re-obtained from the message if the bot is replaced.

A file of `n` bytes has `max(1, ceil(n / chunk_size))` chunks. `download()`
checks that the chunk indexes are exactly `0..count-1` before streaming.

Small files' chunks can share a message (a pack; see
[backend.md](backend.md#packs-small-files-sharing-a-message)). Their rows
then have `pack_offset` and `pack_length`, the encrypted chunk's place in
the message, and several rows have the same `message_id`; the index
`chunks_by_message` finds them when deleting. For a short while after
upload a small file is `ready` with no `chunks` row at all: its chunk waits
in `<database folder>/pending/<node id>.chunk2` until its pack is sent
(`.chunk` for one left waiting by a version before segments, which is in
format 1).

`format` says how the chunk is sealed ([crypto.md](crypto.md#chunk-formats)):
`1` all at once, as every chunk was before segments; `2` in 64 KiB
segments, as every chunk is written now. Databases from before have every
row set to `1` by the migration in `db.connect`. One file can have chunks
of both formats, which is what lets old chunks be rewritten one at a time,
and a rewrite that stops part-way carry on later.

**`nodes.content_hash`** is an HMAC-SHA256 of the file's contents under a
key of the drive's ([crypto.md](crypto.md#content-hashes)), written by
`_finish` and indexed with the drive. `Storage.duplicates` finds
copies by it. It is NULL for folders, files stored before the column
existed, and uploads that had chunks stored when the server restarted, whose
earlier chunks it no longer has in hand, until something reads them whole
(see [backend.md](backend.md#reading-a-whole-file-once)).

**`retired`** lists messages whose chunk was rewritten in a new message.
Nothing in `chunks` points at them any more, but the snapshot in the
channel may, so each is deleted only after a snapshot taken after it was
replaced has been uploaded (`Storage.backup`).

**`vector_backup`** (one row) and **`vector_parts`** say where the backup of
`vectors` is in the channel, and when the first change not in it was made.
Snapshots carry them in place of the vectors (see
[backend.md](backend.md#backup-and-restore)).

**`uploads`** has a row for each resumable upload not finished yet,
written with its node by `start_upload` and deleted by `_finish`. With it
and the upload's `chunks` rows, `cleanup_incomplete()` builds the upload
again after a restart. A node in `uploading` without one was a
single-request upload, and is purged. `job` is set when the server's own
download sends it.

**`jobs`** keeps the server's own downloads, links and torrents, until
they finish, are cancelled or are dismissed, so a restart carries on with
them (see [backend.md](backend.md#kept-jobs)). Both parts are sealed with
the drive's key: a link can carry cookies. Snapshots leave the table out.

**`music_library`** has a row for each drive with a music library: the
folders it covers (`""` for the whole drive) and how tags are split, as JSON sealed with
`DriveKeys.seal_music`, so even the chosen folders' ids don't show. The
library itself (songs, albums, artists) is never stored: it is built in
memory from the tree and the files' details (see
[backend.md](backend.md#music)). A song's tags are in its `info_enc` with
everything else known about the file.

**`plays`** is the listening history: a row each time a song was played,
which the player keeps updating as it plays (see
[backend.md](backend.md#music)). Unlike the rest of the music data, its
ids and times are plain, so counts and ranges are SQL: someone holding the
database learns when a file was played, not what it is, as with the sizes
and dates already in `nodes`. `source` is only the kind of thing playback
started from, never its name. A deleted file's plays stay, with `node_id`
NULL, and still count towards the time listened. **`listen_days`** totals
the seconds heard per day, by the listener's own calendar (the player
sends its offset from UTC); it is kept apart from `plays` so a Namida
import can add its daily totals later. Fifty listens a day for ten years is
about 180,000 rows, roughly 10 MB.

**`stars`** and **`ratings`** are favourites and 1–5 ratings of songs,
albums and artists, by id only: a song's node id, an album's or artist's
`al-`/`ar-` HMAC id, so they stay the same from one index build to the
next and give no names away. They have no foreign key to `nodes` (albums
and artists aren't nodes), so a star stays when its song leaves the
library, and lists leave out what isn't in the library now.
**`node_stars`** are the files and folders starred in the drive's own
pages, apart from the music favourites: a star there and one here are
different things. Unlike `stars` it has a foreign key to `nodes`, so
deleting a file or folder (or anything above it) takes its star away. An
item in the trash keeps its star, and is left out of the Starred page until
it is restored. Like `plays`, the ids and times are plain: the database
shows which nodes are starred, not what they are.
**`albums`** are the gallery's photo albums (see
[backend.md](backend.md#gallerypy)): a name sealed with the drive's album
key ([crypto.md](crypto.md)), and **`album_items`**, the photos and videos
in each, by node id. They have no order of their own: an album shows in
the gallery's order, newest first. `cover_id` is the file chosen to show
the album, NULL for its newest. Deleting a file takes it out of every album
(and off any cover); one in the trash stays in, and is only left out of
what is shown and counted.
**`gallery_settings`** has a row for each drive with folders hidden from
the gallery: their ids as JSON, sealed with the album key, so even which
folders they are doesn't show. A hidden folder that is deleted stays in the
list until the list is next saved, and is ignored.
**`vision_drives`** are the drives whose photos can be searched by content (`auto` is
0, there and in `face_drives`, where new files wait to be asked for), and
**`vectors`** what the model made of each photo and video, about 1 KB for each
picture looked at ([backend.md](backend.md#vision)). They say something about what a picture
shows, so they are sealed with the file's key, and deleted when it is turned
off in the drive. Rows of another model than **`vision`** names are made again.
**`faces`** are those found in photos and videos, about 300 bytes each, and
**`people`** whose they are. **`people_covers`** has a sharper picture, about 25 KB, of whoever
someone chose one for. **`face_scans`** says which files were looked
through, with a face in them or not, and **`faces_apart`** whom a face was
said not to be. One with `not_face` is of no one, and only kept so that looking again doesn't
bring it back. A face with neither `full` nor `by_hand` is blurry, and only maybe of
its person. Where a face is, its vector and people's names are sealed. Which faces
are of one person isn't, so the database (not its snapshot, which is sealed
whole) shows which files have someone in common, but not whom. All of it is
deleted when it is turned off in the drive (**`face_drives`**). Its `folders`
keeps the ids of folders since deleted: with all of them gone, nothing is looked
through, rather than the whole drive.
**`playlists`** keep their name and comment sealed with
`DriveKeys.seal_music`; **`playlist_items`** are node ids in `position`
order, so deleting a file takes it out of every playlist. **`queues`** are
the current play queue and past ones (see
[backend.md](backend.md#music)): node ids as JSON, plain like `plays`,
with the label sealed. Their times are in milliseconds, so a device can
tell whether another changed a queue since it last saw it.

**`music_access`** holds the sign-ins of music apps (the Subsonic API, see
[backend.md](backend.md#music)): API keys, and at most one password per
drive (a partial unique index). Each wraps the drive's master key on its
own, as the `webdav` row does, so an app opens the drive while the web UI
is locked: a key with an HKDF of its random secret, the password with
Argon2. The key is also kept in `key_enc`, sealed with the drive's music
key, so it can be shown again while the drive is open; a stolen database
gives nothing, since the key is needed to open the drive key and the drive
key to read the key. The addresses and app name of a sign-in's first and
last use are sealed the same way; only the times are plain.

`thumbs` says where a file's thumbnail is in Telegram: always in a pack of
thumbnails (see
[backend.md](backend.md#thumbnail-packs)), at `pack_offset`, sealed with
the file's key exactly as in the cache. A file whose thumbnail is cached
but has no row has one waiting to be sent (for up to a minute).

`unmakeable` marks the files no thumbnail (`thumb`) could be made of, by the
server, its ffmpeg or a browser (`POST /files/{id}/thumbnail/failed`), and the
videos ffmpeg could make no preview sheets (`sheet`) of, so that runs over many files leave them out
(see [backend.md](backend.md#videosheetspy)). Making one takes its row away.

## Node lifecycle

```mermaid
stateDiagram-v2
    [*] --> uploading: upload() / start_upload()<br/>row inserted, name reserved
    uploading --> uploading: chunk stored<br/>(chunks row inserted right after the Telegram send)
    uploading --> ready: last chunk stored<br/>_finish() sets size, state
    uploading --> [*]: cancelled, client gone (single-request upload),<br/>idle 1 h, or restart (single-request upload)<br/>→ _purge()
    ready --> [*]: deleted → _detach() then discard()
    ready --> ready: rename / move
```

Only `ready` nodes are listed, searched, downloaded or given thumbnails.

### Crash safety

Two ordering rules keep the database and the channel consistent:

1. **When storing**, the Telegram message is sent first and the `chunks` row
   is written immediately after. A crash in between leaves at worst an
   orphaned, unreadable message in the channel, never a row pointing at
   nothing. On restart, `cleanup_incomplete()` picks up every node still
   in `uploading` that has an `uploads` row from the chunks it has, and
   purges the rest.
2. **When deleting**, `_detach()` removes the rows first (collecting the
   message references with a recursive CTE over the subtree) and the
   messages are deleted afterwards, in the background. A crash part-way
   leaves orphaned messages, not broken entries.

## In memory, not in the database

| State | Lives in | Lost on restart means |
|---|---|---|
| The session, the unlocked vault key, unlocked drives | `Sessions._session` | Everyone logs in again |
| The upload line every device shares | `UploadQueue` | Tabs report their uploads again (`resend`) |
| Resumable upload progress (`UploadState`) | `Storage._uploads` | Nothing: built again from `uploads` and `chunks`; the browser resumes from `stored` |
| Wrong-password counters | `LoginThrottle._fails` | Counters reset |
| Thumbnails waiting for their pack | `Storage._thumb_queue` | Nothing: `resume_thumbnails()` finds them in the cache again |
| Each drive's music index | `Library._cache` | Nothing: built again on first use |
| Each drive's gallery index (photos and videos, by date) | `Gallery._cache` | Nothing: built again on first use |
| Photo date reading in progress, and new files waiting for it | `DateScanner.jobs`, `DateScanner._waiting` | Starting it again reads what still has no date |
| Photos being looked at, and a drive's opened vectors | `VectorScanner.jobs`, `VisionSearch` | Nothing: goes on when the drive is opened |
| Each song's listen count | `History._stats` | Nothing: counted again on first use |
| Each drive's stars and ratings | `Favourites._cache` | Nothing: read again on first use |
| Tag reading in progress | `TagScanner.jobs` | Starting it again reads what still has no tags |
| Music apps' password, opened (by an HMAC of it) | `MusicAccess._passwords` | One Argon2 check on the next request |
| Music apps' last use not written yet (at most 10 min of it) | `MusicAccess._use` | Written at shutdown; a crash loses that much |
| What each player is playing | `NowPlaying` | `getNowPlaying` is empty until the next report |
| Covers read from inside songs (32 MB) | `Covers._cache` | Read again when asked for |

## On disk, outside the database

The thumbnail cache, `TGDRIVE_CACHE_DIR/thumbs/<node id>.thumb`: each file is
the WebP thumbnail sealed with the file's key. File modification time is
used as "last shown" (updated on every read), and when the total passes
`TGDRIVE_THUMB_CACHE_MB` the least recently shown are deleted down to 90% of
the limit, except those not sent to Telegram yet. Otherwise the cache is
disposable: a miss fetches the thumbnail's pack from Telegram.
