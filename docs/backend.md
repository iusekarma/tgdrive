# Backend modules

Python 3.12, in [backend/app](../backend/app). Dependencies: FastAPI and
uvicorn (HTTP), httpx (Telegram), cryptography, Pillow (thumbnails),
python-dotenv.

```mermaid
flowchart TD
    server --> storage
    server --> sessions
    server --> uploadqueue
    server --> backup
    server --> config
    server --> httprange
    server --> sendfile
    server --> subsonic["music.subsonic"]
    subsonic --> sendfile
    sendfile --> httprange
    server --> thumbs
    server --> webdav
    server --> zipstream
    server --> reformat
    reformat --> storage
    server --> hashing
    hashing --> storage
    webdav --> storage
    webdav --> httprange
    cli --> storage
    cli --> config
    sessions --> crypto
    sessions -.->|"Drive type"| storage
    storage --> crypto
    storage --> db
    storage --> thumbs
    storage --> transport
    config --> transport
    transport --> telegram["transport.telegram"]
    transport --> local["transport.local"]
```

- [config.py](#configpy)
- [crypto.py](#cryptopy)
- [db.py](#dbpy)
- [storage.py](#storagepy)
- [reformat.py](#reformatpy)
- [hashing.py](#hashingpy)
- [transport/](#transport)
- [sessions.py](#sessionspy)
- [uploadqueue.py](#uploadqueuepy)
- [backup.py](#backuppy)
- [thumbs.py](#thumbspy)
- [videosheets.py](#videosheetspy)
- [livesheets.py](#livesheetspy)
- [httprange.py](#httprangepy)
- [sendfile.py](#sendfilepy)
- [zipstream.py](#zipstreampy)
- [server.py](#serverpy)
- [webdav.py](#webdavpy)
- [cli.py](#clipy)
- [tests/](#tests)

---

## config.py

Reads environment variables (and `backend/.env` through python-dotenv) into
a `Config` dataclass. The full list with defaults is in the
[README's settings table](../README.md#settings).

`Config.make_transport()` picks the storage backend: `LocalTransport` when
`TGDRIVE_TRANSPORT=local`, otherwise `TelegramTransport`, exiting if the bot
token or chat id is missing.

---

## crypto.py

The key hierarchy and every encrypt/decrypt operation. Pure functions with
no I/O, so they are safe to run in worker threads. Explained in full in
[crypto.md](crypto.md).

| Group | Functions / classes |
|---|---|
| Internals | `_seal`/`_open` (AES-GCM with AAD), `_kdf` (Argon2id), `_hkdf` |
| Vault | `new_vault_key`, `wrap_vault_with_password`, `unwrap_vault_with_password`, `wrap_vault_with_recovery`, `unwrap_vault_with_recovery` |
| `VaultKeys` | An unlocked vault. Derives the open-drive key and binding key; `wrap_open`/`unwrap_open`, `bind` |
| Drive master key | `new_master_key`, `wrap_with_password`, `unwrap_with_password` (vault-bound, or legacy without a vault), `wrap_with_recovery`, `unwrap_with_recovery` |
| Subsonic sign-ins | `wrap_with_music_key`/`unwrap_with_music_key` (a 160-bit random secret, HKDF), `wrap_with_music_password`/`unwrap_with_music_password` (Argon2); the drive id, the row's id and the kind are bound in |
| `DriveKeys` | An unlocked drive. `new_file_key`, `unwrap_file_key`, `encrypt_name`, `decrypt_name`; for the music library `seal_music`/`open_music` (its settings, under a key of its own) and `music_id` (an HMAC naming an album or artist without giving its name away) |
| Chunks | Format 2: `encrypt_segments`, `segment_opener` (checks one segment at a time, for streaming), `decrypt_segments`. Format 1: `encrypt_chunk`/`decrypt_chunk`. `open_chunk(format, ...)` for a whole chunk of either; `segment_count`, `sealed_size` |
| Data | `encrypt_thumbnail`/`decrypt_thumbnail`, `encrypt_info`/`decrypt_info` |
| Snapshot | `seal_snapshot`/`open_snapshot` (`TGD1` plain or `TGD2` passphrase-encrypted) |

`BadKey` is the one error: wrong password or key, or modified ciphertext.

---

## db.py

- `connect(path)`: opens SQLite with WAL, runs `_migrate`, enables foreign
  keys, creates tables if missing. `check_same_thread=False` is set, but the
  connection is in practice used only from the event loop thread.
- `_migrate(conn)`: upgrades a pre-vault `drives` table (see
  [data-model.md](data-model.md#notes-on-the-tables)). Columns added since
  (`info_enc`, `trashed_at`, `content_hash`, the pack columns, `chunks.format`) are added in `connect`.
- `snapshot(conn)`: `VACUUM INTO` a temporary file (a consistent, compacted
  copy taken while the database stays live) and gzips it (level 6). It is
  `snapshot_copy` (quick, needs the connection), then `snapshot_trim` (takes
  out what a snapshot leaves out, the vectors too once they have a backup of
  their own) and `compress_snapshot` (slow, needing only the copy):
  `Storage.backup` runs those two in a worker thread, so a big database
  doesn't stall the event loop.
- `vectors_raw(path)` and `merge_vectors(path, bytes)`: the `vectors` table
  as a database of its own, and back into a restored one.
- `restore(path, bytes, overwrite)`: un-gzips a snapshot to `path`, removing
  stale `-wal`/`-shm` files. Refuses to overwrite unless asked.

---

## storage.py

The core of tgdrive. One `Storage` instance owns the SQLite connection, the
transport and the thumbnail cache. It knows nothing about HTTP.

### Types

| Name | What |
|---|---|
| `Drive` | An unlocked drive: id, name, `DriveKeys`, `protected`. Holding one is what "unlocked" means |
| `DriveSummary` | Name and whether it has a password |
| `Entry` | A file or folder as shown to users: id, kind, decrypted name, size, created_at, has-thumbnail |
| `UploadState` | Progress of one resumable upload (see below) |
| Errors | `StorageError` and its subclasses `NotFound`, `Conflict`, `NoSnapshot`, `NoVault`, `TransportUnavailable`, `Gone` |

### Vault and drives

| Method | Does |
|---|---|
| `setup_vault(password)` | First run. Creates the vault key, wraps it twice, returns `VaultKeys` and the recovery key |
| `unlock_vault(password)` / `unlock_vault_with_recovery(key)` | Unwraps the vault key |
| `set_vault_password(vault, new)` | Re-wraps the vault key only |
| `create_drive(vault, name, password)` | New random master key, wrapped in `open` or `password` mode. Returns the drive and, for password drives, its recovery key |
| `open_drive(vault, name)` | Opens an `open` drive with the vault |
| `unlock(vault, name, password)` | Opens a password drive; upgrades `legacy` drives |
| `unlock_with_recovery(name, key)` | Opens a drive with its recovery key |
| `set_password(vault, drive, new or None)` | Adds, changes or removes a drive password by re-wrapping the master key. Creates a recovery key the first time a drive gets a password |
| `rename_drive`, `detach_drive`, `delete_drive` | Rename is a label change only: every key is bound to the drive's id, not its name |
| `enable_webdav(drive, read_only)` | Wraps the master key under a new random WebDAV password (replacing any old one) and returns it, once |
| `webdav_access(name)`, `disable_webdav(name)` | Whether WebDAV is on, and how; turning it off needs no key |
| `open_webdav(name, password)` | Opens the drive with its WebDAV password alone; returns the drive and whether it is read-only |

Argon2id calls go through `_kdf()`, which runs them in a thread under a
semaphore of 2.

### Folder tree

`list`, `stat`, `find`, `path` (breadcrumbs), `mkdir` (with `exist_ok` for
folder uploads), `rename`, `rename_many`, `move`, `move_many` (all-or-nothing, and refuses
to move a folder into itself), and `search`.

`rename_many(drive, [(id, name), ...])` is all-or-nothing too. Each folder's
names are checked as they will be once every rename is done (the old names
of the items being renamed are free), so items can swap or cycle names in
one call, and the rows are updated in one transaction.

`search(drive, query, limit, parent_id)` splits the query into words,
decrypts every name in the drive (or only those below `parent_id`), keeps names containing every word (case-insensitive), and ranks
them: exact name or name-without-extension first, then names starting with
the first word, then the rest; folders before files. It returns up to
`limit` results with their folder path, plus the total match count.

`GET /drives/{name}/search/library` finds what else in the drive goes by those
words: people who have a name (not those hidden), by it or any other name they go by, photo albums, and the music
library's artists, albums and songs, matched as the music search is
(`music.search`). It is apart from `search`, so files don't wait for it, and
doesn't count what the search would find in Gallery, as that opens every name in
the drive again.

**`fuzzy.py`**: with `fuzzy`, `search`, `Gallery.select` and the music library's
`find_*` match words with `Fuzzy` instead: as typed, with a typo (one edit in
words of 4 to 7 letters, two from 8, against the start of a word in the name), or with
letters left out ("itbch" for "Italy Beach"). Case and accents don't count; numbers
have to be right. `cost()` says how close a name is: files and the music search show
the closest first; photos stay by date, and song lists keep their sort. About
half a second more per 100,000 names. Music apps' searches (Subsonic) stay exact.

### Uploading: the chunk pipeline

```mermaid
flowchart LR
    SRC["request body<br/>(any-sized pieces)"] --> RC["_rechunk()<br/>regroup into chunk_size,<br/>flag the last one"]
    RC --> ENC["encrypt_chunk()<br/>in a thread<br/>AAD: node, idx, final"]
    ENC --> PUT["transport.put()<br/>→ BlobRef"]
    PUT --> ROW["INSERT INTO chunks<br/>immediately"]
    ROW --> RC
    ROW -->|last chunk| FIN["_finish():<br/>size, state = ready"]
```

Data streams straight through: a file is never held in full, and only a
small file waiting for its pack (below) touches the disk, encrypted. Memory
use per upload is about one chunk.

There are two ways in:

- **`upload(drive, parent, name, source)`**: one shot. Used by
  `PUT /files` and the CLI. If anything fails, the partial file is purged.
- **Resumable**, used by the web UI:
  - `start_upload(drive, parent, name, size, modified, job)` inserts the
    node in state `uploading` (reserving the name), a row in `uploads` (size,
    `modified`, and the server's download sending it, if one is), and an
    `UploadState` in memory.
  - After a restart, `cleanup_incomplete()` builds the `UploadState` of
    each node in `uploading` that has an `uploads` row again from its
    `chunks` rows: `stored` up to the first gap, later chunks in `ahead`. A
    node with every chunk is finished then and there. One without a row (a
    single-request upload) or with another chunk size than the server's now
    is purged. `resumed_uploads` says how many were picked up.
  - An upload with a `job` is the server's own: `find_upload` and
    `unfinished_uploads` leave it out, and `expire_uploads` keeps it for as
    long as the job is kept.
  - `find_upload(drive, parent, name, size, modified)` finds an unfinished
    upload of the same file, so `POST /uploads` hands it back (with its
    `stored`) instead of refusing the name. `modified` is the browser's
    `File.lastModified`; without it nothing is matched.
  - `unfinished_uploads(drive)` backs `GET /uploads`, which the UI uses to
    show uploads a closed tab left behind, to resume or discard.
  - `write_upload(drive, id, offset, source)` accepts the file from any
    `offset` up to `state.stored`. Bytes the server already has are skipped.
    Whole chunks are stored as they fill (`_dispatch`), up to
    `upload_parallel` (`TGDRIVE_UPLOAD_PARALLEL`, 2) at once, each its own
    task (`_Sends`), while the body goes on being read: receiving and
    sending overlap instead of taking turns. `stored` is what is stored
    without a gap from the start; a chunk that lands before an earlier one
    is kept in `state.ahead`, and a resumed upload skips it rather than
    sending it again. When a send fails, or the body ends early, the other
    sends are let finish before the call returns, so what they stored
    counts; a cancelled call cancels them. A partial chunk left when the
    body ends is dropped, to be sent again. It returns `True` once every
    chunk is stored. `upload()` (one request, no resume) sends the same
    way, and purges everything if any send fails. Both report Telegram
    failures as `TransportUnavailable`. Both also hash the file as its
    chunks go by (`_ContentHash`, in order, in worker threads) and save the
    hash as `nodes.content_hash` when the file is finished.
  - `upload_state()`, `cancel_upload()`, and `expire_uploads(idle)`.

`UploadState` fields that the UI shows:

| Field | Meaning |
|---|---|
| `stored` | Bytes safely in Telegram. The resume point |
| `phase` | `idle`, `receiving` (reading from the client), `storing` (sending to Telegram), `waiting` (Telegram asked us to wait) |
| `wait` | When waiting: reason (`rate_limited`, `unreachable`, `server_error`), attempt, attempts, seconds left |

The `wait` value is filled in without passing anything through the
transport: `write_upload` sets the `on_wait` context variable to
`state.waiting`, and the transport reports each retry to whatever listener
the context holds (see [transport/base.py](#transportbasepy)).

Each `UploadState` has an `asyncio.Lock`. A reconnecting client waits until
a dropped connection's handler has finished its chunk, so two writers never
interleave. `gone` is set when the upload is cancelled or its node deleted,
so a writer still running stops with `Gone` (410).

If storing a chunk fails after the transport's own retries, `write_upload`
raises `TransportUnavailable` (503). What was stored stays, and the client
can resume later.

### Packs: small files sharing a message

Telegram limits a bot to about 20 messages a minute in one channel, however
small they are, so a folder of small files would take one message (and
about three seconds) each. With `TGDRIVE_PACK_SMALL_FILES` on (the default),
a file of at most `TGDRIVE_PACK_MAX_FILE_MB` (4, capped at the chunk size)
waits for others instead:

- `_store_chunk()` sees a file's only chunk is small and hands it, already
  encrypted, to `_wait_for_pack()`. That writes it to
  `<database folder>/pending/<node id>.chunk` (fsynced) and the file counts
  as stored at once, so the browser moves on to the next file.
- `_send_pack()` sends the oldest waiting chunks that fit in one chunk's
  worth of bytes as one message and records each one's `pack_offset` and
  `pack_length` in `chunks`. It runs when the next file would overflow the
  pack (in that upload's request, so Telegram's waits show on it), and
  `TGDRIVE_PACK_WAIT_SECONDS` (5) after a pack was started otherwise, every
  minute while the transport is down.
- A waiting file is read from memory. Deleting one drops it from the pack.
- `backup()` sends what is waiting first. `db.snapshot()` marks files still
  waiting as `uploading` in the copy, so a restore elsewhere removes them
  instead of listing files it can't read.
- On shutdown `stop_packing()` sends what is waiting. On start
  `resume_packs()` (after `cleanup_incomplete()`) queues whatever is left in
  `pending/`, even with packing since turned off.

Each chunk in a pack is encrypted on its own with its file's key, exactly
as an unpacked one, so packing changes nothing about what Telegram sees
beyond how many files share a message.

### Downloading

`download(drive, id, start, end)` is an async generator over plaintext
bytes `[start, end)`. It verifies the chunk map is complete and reads only
the chunks overlapping the range (`_read_chunk`), each by its format:

- **Format 2** (segments): when the transport takes ranges (Telegram does),
  only the segments covering the range are requested, with one HTTP
  `Range` request, and each is checked and yielded the moment it has
  arrived. A seek near the end of a 4 GB video starts playing after one
  64 KiB segment, not a 16 MiB chunk. Without ranges (`LocalTransport`),
  the whole chunk is fetched, through the cache, and cut up the same way.
- **Format 1** (sealed whole): the whole chunk must arrive before its tag
  can be checked, so it is fetched whole, decrypted in a thread and then
  sliced.

A packed chunk is fetched alone with a range request, not with its whole
pack.

A chunk's row is looked up when the read reaches it, not when the download
starts, so a chunk rewritten meanwhile is read from its new message. If a
fetch fails and the row now names another message (the chunk was
rewritten and its old message deleted under the reader), the read carries
on from the new message where it stopped.

Chunks read whole are kept in memory, **still encrypted**, up to
`TGDRIVE_CHUNK_CACHE_MB` (128 by default; `0` turns it off), evicting the
least recently used, keyed by message and place in it. That covers format 1
chunks, a format 2 chunk read from start to end, and what `fetch_ahead`
brings. Deleted and rewritten chunks are dropped from it.

**Shared fetches** (`_Fetch`). A chunk fetched ahead, cached, or read whole
(format 1, or any chunk from a transport without ranges) is fetched once,
however many readers want it: each takes the pieces as they arrive
(`_Fetch.read`), so a format 2 reader still gets each segment as soon as it
is here. A reader more than `FETCH_NEAR` (2 MiB) past what has arrived asks
Telegram for its own range instead, as that is the shorter wait. A fetch
runs to the end even when its readers go away, and lands in memory (and on
disk, for `cache_file`).

The download endpoints close the stream when the client goes away, which
closes the range request to Telegram too.

**Reading on** (`_read_ahead`). A range read asks Telegram for a window at
a time, starting at `RANGE_WINDOW` (512 KiB) and doubling up to
`RANGE_WINDOW_MAX` (8 MiB), so a player that reads a little after a seek
and goes away wastes little. A range with an end (`bytes=a-b`, which the
player's engine sends) is wanted whole, so it is asked for with windows of
`RANGE_WINDOW_MAX` from the start (`download(through=True)`): each request
waits a second or more for its first byte. Once one download has read
`READ_AHEAD_AFTER` (4 MiB), it is reading on, not looking around (a file
being saved, a video playing), and from then on the chunk after the one it
is reading is fetched whole alongside it into the chunk cache, one chunk
ahead: the two downloads from Telegram overlap, and reaching the next chunk
means taking what has already come rather than starting a new request.
What counts is what the reader took: a format 1 chunk arrives whole, but is
handed over `PIECE` (1 MiB) at a time, so looking into one doesn't bring the
next. Nothing is fetched ahead when the cache couldn't hold two chunks; the
reader then still keeps its window size from chunk to chunk (`_Window`)
instead of starting again at 512 KiB. A download stopped early leaves at
most the one chunk ahead fetched, which lands in the cache.

`fetch_ahead(drive, id, offset)` (the download endpoint's `ahead`) starts
fetching a chunk into this cache without waiting for it, so a reader that
needs two far-apart chunks, as a comic's cover needs the zip's index at the
end and then the first page, has both downloaded at once on one connection.
It does nothing if the cache couldn't hold two chunks.

`fetch_ahead(drive, id, offset, length)` (`POST /files/{id}/ahead`) fetches
only the chunk's **head**: the segments from its start up to `offset +
length`, with one range request. Heads are kept apart from whole chunks,
encrypted too, in a quarter of the cache's room. A reader starting inside
the head is sent it at once and the rest of the chunk streams in behind
(`_chain`); read to its end, the whole chunk is kept and the head dropped.
A format 1 chunk can't be opened in parts, and a transport without ranges
can't fetch them, so those, or a length covering the chunk, fetch the
whole chunk as above. The music player uses it for the next songs.

**Whole files and the disk cache.** `cache_file(drive, id)` (`POST
/files/{id}/cache`) brings a whole file in, chunk by chunk in order: the
music player calls it once a song plays, so seeking anywhere in it is
quick. One file at a time; starting another stops the last after the chunk
it is on. `cached(drive, id)` (`GET /files/{id}/cache`) gives the byte
ranges that are here, counting a fetch in progress by its whole segments.

With a disk cache (`chunkcache.DiskCache`, in `TGDRIVE_CACHE_DIR/music`, up
to `TGDRIVE_MUSIC_CACHE_MB`, 2048 by default, `0` turns it off), those
chunks are also written to disk **exactly as they came from Telegram**,
still sealed with their file's key. Readers look in memory, then on disk
(and keep what they read there in memory for the seeks that follow), then
fetch. The limit is hard: the least recently used are evicted *before* a
chunk is written, and one larger than the limit is never kept. Use is the
file's modification time, touched on every read, so the order survives a
restart; on startup the directory is scanned, leftover `.tmp` files from a
write cut short are removed, and it is trimmed to a lowered limit. Names
are a hash of the message, so they don't list message ids. Deleted and
rewritten chunks are removed from disk too.
### Reformatting

Rewrites format 1 chunks as format 2 in new messages, so old files stream
and seek like new ones. A chunk with a message to itself is rewritten on
its own; small files sharing a message are rewritten a whole pack at once;
small files with a message each are put together in packs.

- `reformat_chunk(file_key, id, idx)`: fetches the chunk (bypassing the
  chunk cache, so a drive's worth doesn't push out what people are reading),
  checks it, and hands the plaintext to `_replace_chunk`.
- `_replace_chunk`: under `_reformat_gate` (one chunk at a time), checks the
  row is still what was read, seals it as format 2, sends it, then in one
  transaction points the row at the new message (guarded on the old
  message id and format, so a chunk changed or deleted meanwhile is not
  touched; the new message is then discarded) and adds the old message to
  `retired`. Calls `on_change`, so a backup follows.
- `reformat_pack(pack, keys)`: under the same gate, fetches the pack, and
  for each file in it: one in format 1 whose key is in `keys` is checked
  and sealed again as format 2; any other (format 2 already, another
  drive's, or one that fails its check) is copied across byte for byte. That
  is sound because each file is sealed on its own, bound to its file and
  place in that file, not to the message or the offset. The new pack is
  sent and every file's row moved to it (new offset, length, format) in one
  transaction, each guarded on its old place, and the old message retired.
  Files deleted while it was sent are just skipped; if all were, the new
  message is discarded. `pack_keys(drive, pack)` unwraps the keys of the
  pack's files in one drive, which is all a drive open now can rewrite:
  files of a locked drive sharing the pack stay in format 1, in the new
  message, until a pass with their drive open.
- `reformat_small(keys)`: small files stored before packing have a message
  each. `legacy_small(drive, ids)` groups those up to `pack_max_file`,
  folder by folder, into what fits one message (at most `COMBINE_FILES`),
  and this seals a group as format 2 and sends it as one pack. Each file's
  row moves in the same transaction, guarded on its old message, and the old
  messages are retired. A file that fails its check stays where it is; one
  deleted meanwhile is skipped, leaving its bytes unused in the pack. A
  small file on its own in a selection is rewritten alone, and with
  packing off they all are.
- With `reformat_on_read` (`TGDRIVE_REFORMAT_ON_READ`, on by default),
  every format 1 chunk a reader fetched whole and checked is rewritten in
  the background (`_reformat_soon`), at no cost to the reader. A file read
  from a format 1 pack has its whole pack rewritten (`_reformat_pack_soon`),
  which fetches the pack once more; at most two packs wait. Chunks are sent
  one at a time: up to `REFORMAT_WAITING` wait, `REFORMAT_HELD` of them with
  their plaintext in memory, the rest taken from the chunk cache in their
  turn (one evicted by then stays in format 1; it isn't downloaded again).
  A chunk that was in the cache stays there under its new message. Only
  chunks someone read are rewritten, so a thumbnail can leave a file with
  both formats, which reads the same; the rewrite job does whole files.
  Small files with a message of their own are left for the job, which puts
  them together.
- `legacy_count(drive)`, `legacy_chunks(drive, ids)` (chunks alone),
  `legacy_packs(drive, ids)`, `chunk_formats(drive, id)` and
  `chunk_totals(drive, ids)` say what is left, for a file, a selection
  of files and folders, or the whole drive. Folders are walked with a
  recursive query on ids (`_files_in`), so no name is decrypted. Both also
  say how the files sit in Telegram, for the details panel: `messages`
  (distinct messages, a pack counting once) and how many files are
  `packed` or still `waiting` for their pack; `chunk_formats` adds
  `shared`, how many other files (of any drive) its pack holds.
- `stop_reformatting()`, at shutdown, cancels the background rewrites. One
  cut off part-way may leave an unused message in the channel; its chunk
  simply stays in format 1 and is rewritten next time.

**Why the old message isn't deleted at once.** Readers are safe either
way (see Downloading), but the snapshot in the channel still points at it
until the next backup. `backup()` notes the newest `retired` id before
taking its snapshot, and once the snapshot is uploaded, deletes those
messages (`_delete_retired`). At startup, leftover `retired` rows mark the
database for backup so they go soon.

### Deleting

`delete_nodes()` and `detach_drive()` call `_detach()`, which in one
transaction walks each subtree with a recursive CTE, collects its chunk
references, and deletes the top rows (children go by `ON DELETE CASCADE`).
A pack's message is only returned once no chunk or thumbnail refers to it
any more, so it goes with the last file in it. Then thumbnails and waiting chunks are
removed and any in-flight upload under it is marked `gone`. The references are returned so the caller can delete the Telegram
messages; `discard()` does so with `delete_many()` and logs, never raises,
on failure.

### Thumbnails

| Method | Does |
|---|---|
| `set_thumbnail(drive, id, image)` | Re-encodes any image to a 320px WebP (`thumbs.make`, in a thread), seals it with the file key, writes it to the cache atomically and queues it to be sent. A thumbnail it replaces loses its `thumbs` row, and its pack's message goes if nothing else is in it |
| `remove_thumbnail(drive, id)` | Forgets it in the cache, the queue and `thumbs`, and takes away its mark in `unmakeable`, so a new one can be made (`DELETE /files/{id}/thumbnail`) |
| `thumbnail(drive, id)` | Returns the decrypted WebP: from the cache, else from its pack in Telegram (`_thumb_from_pack`), else, for an image of a known type up to 50 MB, made by downloading the file once. A per-node lock stops two requests making the same thumbnail; an image that can't be read is marked (`mark_unmakeable`) and not tried again |
| `sweep_thumbnails()` | At startup: deletes thumbnails whose node no longer exists (after a restore) and leftover `.tmp` files |
| `resume_thumbnails()` | At startup, after the sweep: queues cached thumbnails with no `thumbs` row, most recently shown first. Thumbnails cached before they were kept in Telegram go this way |

### File details

| Method | Does |
|---|---|
| `info(drive, id)` | The file's details (`width`, `height`, `duration`, `modified`, `taken`, `camera`, and a song's `title`, `artist`, `album`, `album_artist`, `track`, `disc`, `year`, `genre`; any may be missing), decrypted from `nodes.info_enc`, without dates that can't be true (see [gallery.py](#gallerypy)) |
| `stored_info(drive, id)` | The same as it is kept, such dates included: what `set_info` merges into |
| `files_under(drive, parent)` | Every file in the folder (or the drive) and its subfolders, no folders (`GET /tree`) |
| `infos(drive, ids)` | `info()` for many files, `{id: details}`, leaving out folders, unfinished uploads and unknown ids (`POST /files/info`) |
| `set_info(drive, id, fields)` | Merges `fields` in, seals the JSON with the file key (AAD `tgdrive/info\|<id>`) and saves it |

Details are rarely worth fetching a file from Telegram for. Browsers send
them from the local copy after an upload and from previews they are already
showing (`PUT /files/{id}/info`); `thumbnail()`, which has the whole image
in hand anyway, adds an image's own with `thumbs.describe`. The one
exception is songs, whose tags the music library needs: its tag reading
(`music/scan.py`, started from the UI) fetches a couple of ranges of each
and adds `bitrate` and `tags: 1` to what browsers send.

`Storage.version` goes up whenever a node is added, renamed, moved, deleted,
or has its details or thumbnail changed, in any drive. The music index is
rebuilt when it has moved.

#### Thumbnail packs

A message per thumbnail would halve upload speed under Telegram's limit of
about 20 messages a minute, so thumbnails go out in packs of their own, of
up to `THUMB_PACK_BYTES` (4 MiB, a few hundred thumbnails), never mixed with
file chunks:

- The cache file is the thumbnail's copy until it is sent, so
  `_trim_thumbnails()` never evicts one still in `_thumb_queue`.
- `_thumb_timer_loop()` sends a pack `TGDRIVE_THUMB_PACK_WAIT_SECONDS` (60)
  after it was started. A backlog of full ones goes out `THUMB_BACKLOG_GAP`
  (10 s) apart, leaving most of the limit to uploads; after a failure it
  waits a minute. Thumbnails never wait on Telegram in a request.
- `_send_thumbs()` records a `thumbs` row for each one only if it was not
  deleted or replaced while the pack was sent (each queue entry has a
  generation for that).
- A miss in the cache (`_thumb_from_pack()`) fetches the whole pack once,
  however many requests want it, and writes every thumbnail in it back to
  the cache, since they mostly belong to the folder being shown. The bytes
  are the sealed thumbnails, so this needs no keys. Telegram failing here is
  a 503, not a 404, so the browser asks again later.
- `stop_packing()` sends the queue on shutdown. `backup()` doesn't wait for
  it: a thumbnail not sent yet is simply not in the snapshot.
- A pack's message is deleted with the last thumbnail in it: `_detach()`
  and `_forget_thumb_row()` check both `chunks` and `thumbs`
  (`_message_unused()`).

### Backup and restore

- `backup()`: `db.snapshot` → `crypto.seal_snapshot` →
  `transport.put_snapshot`, then deletes the messages retired before the
  snapshot was taken (see [Reformatting](#reformatting)).
- **Snapshots bigger than one message.** A sealed snapshot that fits in one
  blob (20 MB) is pinned as it is, as it always was. A bigger one is cut
  into blob-sized parts sent as ordinary messages, and what is pinned is a
  manifest: `TGDP` and JSON listing each part (chat, message, file id,
  size) with the whole snapshot's size and SHA-256. Each part goes into
  `retired` as soon as it is sent, after the `retired` high-water mark this
  backup deletes up to, so it is deleted once the *next* snapshot is up:
  never while the pinned manifest still points at it, and the parts of a
  snapshot that failed halfway go the same way. Older versions can't read a
  manifest; they still read any snapshot that fits in one message.
- `restore_database(transport, path, passphrase, overwrite, snapshot_mark)`:
  the reverse, as a module function since there is no `Storage` yet when it
  runs. `read_snapshot` puts parts back together and checks them against
  the manifest; the restored database then gets the parts in its `retired`
  table, so its own next snapshot deletes them.
- **The vectors' own backup.** What photos are searched by (`vectors`) is
  most of a big database, hardly compresses and can be made again, so
  `backup_vectors()` stores it apart, on a slower timer: sealed like a
  snapshot (same passphrase), in ordinary messages listed in `vector_parts`.
  Parts are listed with `live = 0` as they are sent; once all are, one
  transaction makes them live and moves the ones they replace to `retired`.
  Then it asks for a snapshot, and only once that is up are the old ones
  deleted, so the pinned snapshot never points at messages that are gone.
  Parts of one that failed halfway are retired by the next. A snapshot
  leaves the vectors out only if it lists live parts, so until the first
  such backup it still holds them. `restore_database` merges them in for
  files that still exist, in drives still searched by content; if they are
  missing or damaged (or sealed with an earlier passphrase) it only warns,
  and they are made again. Faces stay in the snapshot: naming is done by hand.
- **Two servers on one channel.** `snapshot_mark` (`Config.snapshot_mark`,
  `tgdrive.db.snapshot-id` next to the database) holds the id of the last
  snapshot this database stored or was restored from. Before storing one,
  `backup()` compares it with `transport.snapshot_id()`. If the pinned one
  is newer (`newer_snapshot`: Telegram message ids only go up), another
  server has stored one since, and it raises `SnapshotConflict` rather
  than replace it. A pinned one that is older, or none, is a stale view
  of the channel (`getChat` can answer with the pin as it was a moment
  ago), not a conflict. `_snapshotting` is held from that check until the
  new id is in the mark: a check meanwhile (`GET /api/snapshot`) keeps its
  last answer, as the channel already has the new snapshot and the mark
  the old one. `backup(force=True)` (`cli backup --force`)
  replaces it anyway, and `cli restore --overwrite` takes it. With no mark
  (a database from before marks) there is no check, and the first backup
  writes one. `BackupScheduler` logs a conflict in a line and tries again
  after `conflict_retry` (5 min). The CLI refuses commands that change the
  database while there is one.
- **Unsaved changes.** The mark's second line is `unsaved` while the
  database has changes no snapshot carries: `Storage.note_unsaved()`,
  called by `BackupScheduler.mark_dirty` (its `on_change`) and by the CLI
  before a change, writes it on the first; `backup()` clears it unless a
  change was noted while the snapshot was being sent. `has_unsaved` reads it.
- **At startup**, with a database already there, `catch_up()` compares
  the mark with the pinned snapshot. It never takes an older one. If
  another server stored a newer one
  and nothing here is unsaved, it restores that one (nothing is lost);
  otherwise it leaves the database alone, and the server logs a
  `SNAPSHOT CONFLICT` block (`conflict_banner`) with the two ways out.
- `GET /api/snapshot` (vault unlocked) gives `{conflict, unsaved, mine,
  pinned}`, checking the channel at most every 30 s. `Storage.conflict`
  holds the last conflict found, by that check or a refused backup, until a
  snapshot is stored. The UI's `SnapshotBanner` shows it.

---

## reformat.py

`Reformatter`: one background `ReformatJob` per drive, rewriting its format 1
chunks a message at a time: `Storage.reformat_chunk` for a chunk with a
message to itself, `Storage.reformat_pack` for a pack. `add(drive, ids)`
queues those of the given files and folders, or the whole drive, that
aren't queued already, onto the job running (one job per drive, so
rewrites asked for in different folders merge), and resumes it if it was
paused. A file in a pack brings its whole pack, with every
file of that drive in it. Keys are unwrapped as they are queued, so a job
carries on after the drive is locked; a chunk's are dropped as each file
is finished. Counts (`total`, `done`, `skipped`, `failed`, `left`, and
`added` from `add`) are in pieces, so a pack of twelve old files counts
twelve. `pause` and `resume` take effect between messages; `cancel`
forgets the job. A transport failure pauses it with `error` set, leaving
that message first for `resume`; a piece that fails its integrity check
is counted in `failed` and left as it is. Retries are reported through
`on_wait`, as for uploads. Jobs live in memory only: after a restart,
starting again picks up what is still in format 1. A file whose chunks are
all rewritten has been read whole, so it is studied on the way (see
[Reading a whole file once](#reading-a-whole-file-once)).

---

## hashing.py

`HashScanner` hashes files stored without a content hash. It is the music
`TagScanner` (one job per drive in memory, paused on a Telegram failure, held
with other background work, listed in Tasks as `hashes`) reading two files at
a time. It only reads each file from start to end: `Storage.download` does the
rest. A file being read when the job is paused, held or cancelled is dropped,
and read again from its start on resume, as it may be gigabytes.

`Storage.unhashed(drive)` lists what is left, and which of it are twins:
the same size as another file in the drive. `POST /hashes` queues only those,
as a file with a size of its own can't be a copy; `{"all": true}` queues
everything.

`Storage.duplicates(drive, limit, offset=…)` groups the files with the same
`content_hash`, leaving out the trash, empty files and files with no hash,
those that waste the most first. `trash_copies` puts copies in the trash, but
raises `Conflict` and moves nothing if one of them would have no copy left
outside it: the page they were chosen on may be out of date.

Given a folder, `duplicates` and `folder_pairs` look only at files in it and its
subfolders. With `elsewhere`, a file in it is also matched with its copies in the
rest of the drive, and a pair needs only one of its folders in there.

`Storage.folder_pairs(drive, limit, offset=…)` finds folders with files in common.
Copies pair the folders they are right in. When two or more same-named folders
inside two others pair up (A/disc 1 with B/disc 1, A/disc 2 with B/disc 2), or
the two around them share files themselves, the outer two are the pair instead.
Contents in more than `PAIR_FOLDERS` folders pair nothing, as the pairs grow with
the square of that. Subfolders count, unless one folder of the pair is in
the other: then only the files right in the outer one do.

`merge_plan` works out a merge of one folder into another and `merge` does it
in one transaction, from a new plan, so nothing rests on what a page showed
earlier. A file is a copy if the target has its contents anywhere; files
with no hash and empty ones never are. Copies go to the trash and the others move
to the same subfolder of the target, under a free name if theirs is taken (or
stay, without `move`). A folder left with nothing goes to the trash whole, with
the copies in it, so it is one item there. Stars, albums and playlists stay with
the file that has them, and don't pass from a copy to the one kept. `undo_merge`
puts it all back from what `merge` returned; the server keeps nothing for it.

---

## gallery.py

The gallery: every photo and video in a drive, newest first, and photo
albums. `GET /gallery` with `order=oldest` reverses the list (a copy: the
cached list is shared) before paging, months included. `media_kind()` tells photos and videos by extension, as
`previewKind` in the frontend does (`.ts` only when large, as
`videosheets.is_video`).

`Gallery.items()` is the index: one `Item` (id, kind, date, folder) per
photo and video not in the trash or under a folder in it. It is built from
one query over the drive's nodes, decrypting names and, for files that have
details, their details to find the date: when it was taken (EXIF), else its
own last-modified time, else when it was uploaded. Some files carry a date
that can't be true, as the year 4501: more than a day after the file was
added, before 1900, or a clock's zero (1 January 1904 or 1970). `dates.py`
leaves those out wherever details are read, and the file goes by when it was
added; the stored details keep them. A time taken has no time
zone, so it is kept as if it were UTC and shown in UTC (`local` in the
API), which keeps the camera's day and hour. The index is cached per drive
until `Storage.version` moves, as the music index is; the details being
read bump the version too, so new dates show. `page()` reads the rows of
just the page asked for, so names, stars and thumbnails are always current.
`months()` counts per month for the headings.

Folders can be hidden from the gallery (`gallery_settings`, sealed with
`DriveKeys.seal_gallery`): `Item.hidden` marks what is in one, at any
depth. The timeline leaves them out; an album's page and a folder's own
page don't. `folders()` lists every folder with photos or videos right in
it (`"root"` for the top of the drive), with its count, newest file as the
cover, and whether it is hidden; `select(folder=...)` is what is right in
one folder, not in the folders inside it.

`select(starred=True)` keeps what is starred, or in a starred folder at any
depth (`_under`); on the timeline that includes hidden folders, as an album
does. Stars are read at each request, so starring needs no rebuild.

`select(query=...)` (`q` on `GET /gallery`) keeps what has every word, in any
case, in the file's name or in the name of a folder above it (`_matching`), so
"italy beach" finds `Italy/beach.jpg`. In one folder's page only the files' own names
count, since the folder's would match everything. The order stays by date. Names
are decrypted for each search, not kept in the index.

`Item.undated` marks a file whose date isn't when it was taken and that
hasn't been read for one (`dated` in its details).

The feed (`GET /gallery/feed?seed=`) is the gallery shuffled, for Gallery's
full-screen feed. Its settings (`GET`/`PUT /gallery/feed/settings`) are kept in
`gallery_settings` beside the hidden folders, under `feed` (`_save` changes one
key and keeps the other): `enabled`, `photos`, `videos`, `vertical_only`,
`max_length` and the folders to `include` and `exclude`, at any depth.
`feed()` filters `items()` by them. `Item` carries a video's `duration`,
`width` and `height` from its details for this, and a video with neither known
is left out when the filter needs it. Hidden folders stay out unless one is
included, or is inside an included folder that is itself hidden. A folder's
own feed (`folder=`, `within` in `feed()`) is all of that folder at any depth,
hidden or not, in place of `include` and `exclude`; the other settings still apply. `starred=true` is
what is starred or in a starred folder, hidden or not, as `select()` has it. The shuffle sorts
by a keyed hash of the seed and each id, not a shuffle, so trashing one keeps
the rest where they were and a page refetched lines up with the ones before.
`order=date|name|size` with `desc` goes in order instead (`_in_order`), and
`by_folder` one folder after another down the tree: a folder's own files, then
the folders in it by name. Names sort as in Files ("2" before "10"); only each
one's place is kept, until the tree changes (`_name_places`).
Saving `vertical_only` or a `max_length` queues `lengths.missing()`, which now
also counts videos with no size: an MP4's comes from its first track's `tkhd`
(`photodates.tkhd_shape`, its matrix turning it a quarter for upright phone
video), and other videos' from ffprobe. One with no size found gets `sized`, so
it isn't read again.

Albums (`albums`, `album_items`) hold photos and videos only: `add()`
leaves out anything else and says how many were new. The name is sealed
with `DriveKeys.seal_album`. `albums()` counts only what the index has, so
items in the trash aren't counted; the cover is the one chosen, else the
newest. With `within`, `albums()` and `folders()` go by what is in that folder alone, at any depth.

## vision/

Searching photos and videos by what is in them. A CLIP model turns pictures
and words into vectors that are close when they mean the same. It is optional
(`TGDRIVE_VISION`, and the packages in `requirements-search.txt`), and off in
each drive until turned on (`vision_drives`). One model is used for the whole
server (`vision`), as vectors of different models can't be compared.

- **`models.py`**: `CATALOG`, the models offered, the first one recommended.
  Each is pinned to a revision with the size and SHA-256 of its files, so what
  is run is what was tested. `Models.download` resumes a part file, checks the
  sum, and only then moves the file into place.
- **`worker.py`** runs the model in a process of its own, started for the first
  request and ended after two idle minutes, so its memory (about 0.5 to 1 GB) is
  only used while needed and running out of it doesn't take the server along.
  It imports nothing of the app and gets none of its settings or secrets:
  `client.py` starts it without the `TG_*` and `TGDRIVE_*` variables, with ONNX
  Runtime's telemetry (on by default, to Microsoft) turned off, and sends
  it pictures over a pipe.
- **`search.py`**: `VisionSearch`, and `VectorScanner`, the background job
  (a `TagScanner`, so it pauses, resumes and is held as the others are).

- **`similar.py`**: `SimilarPhotos`, which lists photos and videos that are alike for a person to compare. It runs only
  when asked (`POST /drives/{name}/similar/look`), and keeps what it finds in `alike`. Files with the same content hash
  count as one. How alike two files are is how much of each is in the other: for each vector of one, the one most like it in the
  other, on average, and the lower of both ways. They are listed from `Model.twin_floor` (0.88) on, moved by up to 0.06 by the
  `closeness` asked for. Of 239 public photos with the LAION model, 0.88 found every half-size copy, 86% of those heavily
  compressed, 95% cropped to 85% of each side and 83% to 70%, mirrored ones too, and no two different photos.
  At 0.82 more crops are found, and a few different photos. 50,000 photos take about a minute and a half. A burst of shots is alike too.
  **With OpenCV installed** (`checks`), photos are told apart better: vectors only make a shortlist (up to 20 others each, from
  `Model.alike_floor`), and each pair's thumbnails are lined up and compared by their pixels (`same_picture` in `worker.py`,
  about 25 ms a pair, in a process of its own on one core, with no model). `PairScanner` is that job, in Tasks as `alike`. Its answers are
  kept, so only new photos are compared the next time; a new thumbnail forgets its photo's. Videos are listed by their looks either way.
  A pair a person set apart (`chosen`) is never listed again, and is all of the table that snapshots have.
- **`faces.py`**: `FaceReader`, which finds the faces in pictures and gives
  each a vector to know the person by. Only the reading is there;
  the rest is in the two below. It has a worker process and a model of its own (`models.FACES`: YuNet, which finds
  faces, and SFace, 39 MB together), so it works with or without searching.
  What OpenCV does around the two models (`Faces` in `worker.py`) is written
  out there, with the same results, so OpenCV isn't needed. Thumbnails are
  looked at enlarged twice. A face under 40 pixels as looked at (20 in a
  thumbnail) is found but gets no vector. On faces of LFW, vectors at least 0.5
  alike were of different people in about 4 of a million pairs; of the same person,
  91% of pairs were that alike in full photos, and 52% with one of the two
  faces only 20 pixels wide in a thumbnail.
- **`finding.py`**: `FaceFinder`, which looks through a drive's files once it is
  turned on there (`PUT /drives/{name}/faces`), in two looks. The rough one
  (`RoughScanner`, listed in Tasks as `faces`) takes the thumbnails and videos'
  preview frames (up to 64, and again once a video has more), so it fetches next to nothing. The full one (`FullScanner`,
  `fullfaces`), only if asked for, then reads the photos themselves, those with a face
  seen in them first. A photo read whole for any other reason is looked through
  too, full look or not: `Storage` asks `wants_photo`, and passes it, shrunk, to
  `on_photo` with what else was learned from the read. Up to 64 MiB of them wait
  their turn. Beyond that reads of stored files wait (`photo_room`), while uploads
  go on and leave the photo to the jobs. In a video, each person is kept once.
  With `folders`, only what is in them, at any depth, is looked through, and
  passing photos too (`People.looks_in`); what was found elsewhere stays.
  `check()` queues a few photos for the full look where it is off. `look_again()` puts chosen photos and
  videos at the front of either look, whatever they were looked at before. In the full one it takes a video's frames
  afresh from ffmpeg (`ServerSheets.frames()`, up to 64 of up to 1280 pixels and the one its thumbnail is of, its preview left alone); without
  ffmpeg it looks at the preview. Turning the full look off
  drops them with the rest, and so does a restart.
- **`sharp.py`**: `SharpFrames`, which looks at larger frames of a video, sent
  by a browser making its preview (`POST`, `PUT` and `POST /drives/{name}/files/{id}/frames…`), or through
  a `Feed` where it is made here (`videosheets.py`, `livesheets.py`): 64 of up to
  1280 pixels and the frame the thumbnail is of (level `THUMBNAIL`) where faces are looked for, or 16 of 640 for searching alone, and none where new
  files wait to be asked for. They wait in memory, up to 64 MiB, are looked at one by one and dropped; what
  was seen is stored once all were, with whoever only the stored thumbnail shows (blurry, and not those in the same
  place in the larger frame of it). Until then `FaceFinder` and `VisionSearch` leave the video alone. If no
  frame comes for three minutes, there is no room, or anything fails, they look at its preview as usual. A face at
  least 80 pixels wide and 0.9 sure is clear, as one seen in a photo itself; others are blurry. (Those limits are in
  `finding.py`, as `look_again()` goes by them too.)
- **`grouping.py`**: `group`, which puts faces together into people, with no
  database. Clear faces (`KnownFace.clear`: seen in the photo itself or large in a larger video frame, or said by
  hand) decide who someone is, and blurry ones, from thumbnails and videos, only
  suggest. So it goes in three passes. The first has only clear faces. It takes the most alike pairs first, and joins what they belong to
  if that is alike on average too. Linking all that is alike (DBSCAN) mixed up
  3.8% of 7,912 faces of the LFW set; this does 0.06%, and still finds 97.5% of
  a person's. Someone new takes three faces. People with a name (or
  hidden, or with faces put there by hand) are never made one, and no clear face is taken
  from them. The second takes each blurry face by itself: it is suggested for the
  established person (`People.established`: someone said something of them, or they have
  three clear faces) it is most like on average, if it is at least `MAYBE_ALIKE` so and
  `MAYBE_CLEAR` ahead of the next, and otherwise is nobody's again. One already with them
  stays down to `MAYBE_STAYS`, and with someone of under three clear faces always, so that
  confirming one blurry face doesn't scatter the others. The third puts what
  is left together with stricter limits into less certain people, never two of them into one.
  These limits are guesses, not measured yet. After a change to the rules, raise `VERSION`:
  each drive is then grouped once by `afresh`, which starts over but for the people
  someone said something of, and keeps the ids of those who come out much the same.
  `faces_in_line` orders faces for `GET /faces/found?order=alike`, each next to those most like it.
  `FaceFinder` runs it when a job ends, a minute after new faces, and
  after unlocking and 3 s after a correction, and begins again if someone corrects
  something meanwhile. `in_line` orders people for `GET /people?order=alike`:
  the one in the most photos, then whoever is most like them, then whoever left
  is most like that one, and so on, by the average of each one's clear faces.
- **`people.py`**: `People`, which keeps the faces found and the people they are
  of (see [data-model.md](data-model.md)). `keep()` stores what was found in a
  file in place of what was there. A face in the same place keeps its id, so a
  look at the photo in full after one at its thumbnail doesn't lose what was said of it;
  one only grouped is grouped afresh, as it is seen better now. `merge()` makes the clear
  faces theirs by hand, and the blurry ones stay as maybes (`merged`). The names of
  whoever is merged become other names of the one they are now. Someone with a name can
  have others (`call_also()`): searches and `named()` find them by those, and only the
  name itself is shown for them.
  One someone knew stays even if it isn't found again. `assign()` and `reject()`
  are what someone says of a face, `unsay()` takes it back to a maybe, `group()` what grouping makes of it, which
  never changes the former. `remove()` says a face isn't one (`not_face`): nothing lists, counts or groups it, but its
  place is kept, so looking again finds the same one and leaves it out. `restore()` takes that back. In a video, a face
  someone said something of is also known again at another moment, by its vector. `sharpen_cover()` reads the photo a chosen cover is in, only then, in the background (`Covers` in `covers.py`: one job for each person, listed as a task), and
  keeps the face at up to 512 pixels in `people_covers`. For a face in a video, if asked to, `FaceFinder.still()`
  has ffmpeg get the whole frame (`ServerSheets.still()`), and looks for the face in it again. Faces are cut out into grids kept as preview sheets
  are, at level 99, so they don't add to the database.

**What is looked at.** A photo's thumbnail; one without gets it first, as when
it is shown. For a video, its thumbnail and each frame of its first preview
sheet, so a search says where in the video it is. Files already in the drive
are queued, newest first, when it is turned on, and so is whatever is still
missing when a drive is opened. `nudge()` does so 45 s after something new: an
upload, a thumbnail or a video's previews. A video with neither thumbnail nor
previews is `blank` until a browser or ffmpeg makes one.

**New files, only when asked for.** `PATCH /drives/{name}/vision` or `/faces` with
`auto: false` keeps it on in the drive but leaves new files alone: `nudge()`
does nothing (unless called with a delay of 0, for what someone asked for), when
the drive is opened too, and photos passing by aren't looked through for faces
unless a job is at work there. A full look later therefore downloads them.
`POST .../look` (`look_now()`) queues all that is missing. Turning `auto` back on
does so too. Turning it on in the drive, or changing where to look, always looks at once.

**Searching.** `find()` opens the drive's vectors into memory (dropped when the
drive is locked, or after 10 minutes) and compares all of them; no index is
needed for the tens of thousands of files a drive has. Matches below the
model's floor, or far below the best one, are left out. `match` (-1 to 1, 0 as
usual) moves both, in proportion to the model's own, so it means the same with any model. What the gallery's
other filters leave out is left out here too.

**Debugging.** With `TGDRIVE_DEBUG`, a photo's or video's Details say whether
it is indexed and with which model, and its technical details show all that is
stored of it (`debug_details()`).

## drivestats.py

`drive_stats()`, for `GET /api/drives/{name}/debug` (`TGDRIVE_DEBUG`): files by
extension with how many have a thumbnail, a preview, a date and so on, the
Telegram messages they are in, copies, files whose chunks don't come to their
size, and what the drive's photos, music and rows amount to. The
queries run on the event loop; decrypting every name and file's details is
done in a thread.

`POST /api/drives/{name}/debug/read` (`{"what": "dates" | "songs" | "lengths"}`,
`TGDRIVE_DEBUG` too) queues every file in the drive still without it, with
`DateScanner`, the music `TagScanner` (no library needed) or `LengthScanner`.

## lengths.py

`LengthScanner` reads how long stored videos are: the `TagScanner` once more,
listed in Tasks as `lengths`. An MP4 or MOV has it in its `mvhd` box
(`photodates.mp4_duration`), found as its date is; other videos, and an MP4
that doesn't say, are given to ffprobe, and left out where the server has none.

## passing.py

Reads new files as their chunks pass through on the way to Telegram, so
nothing has to be fetched back for it. `Storage.watch` (set to `watcher` by
the server) gives each upload a reader by its file name; `upload` and
`write_upload` feed it every chunk just before it is sealed, then save what
it learned (`Learned`) once the file is stored. WebDAV, links and torrents
go the same way.

| File | Read from | Learned |
|---|---|---|
| MP4, MOV | Box by box (`photodates.mp4_steps`), keeping at most 64 KB between chunks | When it was taken |
| Photo | All of it up to 50 MB, if there is room; else its first chunk | When taken, size, camera; its thumbnail if all of it was read |
| Song | Its first 8 MB and last 4 MB (all of it if one chunk) | Tags, length, cover as thumbnail |

Photos over one chunk are kept in memory until their last chunk is here, at
most `UPLOADS_KEPT` (64 MB) of all uploading photos together. One there is no
room for is read by its first chunk only, and its thumbnail made later.

A reader never fails an upload. What it can't tell is left to what reads
stored files: `DateScanner`, the music `TagScanner` (started from the UI)
and `Storage.thumbnail` (on first view, for images). That is an upload
resumed after a restart, a photo over one chunk that wasn't kept, and a song whose tags are
in neither part kept. A browser leaves out a thumbnail the server has made.

### Reading a whole file once

A stored file fetched whole again teaches everything not known of it yet in
that one read, whatever it was fetched for. `Storage.download`, asked for all
of a file, gives a `_Study` each piece as it goes by: it hashes the file if it
has no `content_hash`, and feeds a reader from `stored_watcher` (set as
`Storage.watch_stored`) for a missing date, tags or thumbnail. That covers the
hashing job, thumbnails made on first view, HEIC previews, downloads, zips,
WebDAV copies, and the date and tag jobs when they read all of a file.
Rewriting old chunks doesn't go through `download`, so `Reformatter` and
`reformat_pack` feed a study themselves (`Storage.study`).

What is already known is never replaced. A read that stops early, or of only
a range, saves nothing. Saving begins with the last piece, in a task of its
own, so a client that leaves once it has the file doesn't lose it. A new job
that needs whole files should add what it learns here rather than fetch them
itself.

Video previews are made from the read too when it is a rewrite of old chunks
(`study(..., previews=seconds)`; see [livesheets.py](#livesheetspy)). Other
whole reads leave them out: made later, they read only the ranges they need.

## photodates.py

Reads when photos and videos were taken, on the server, in the background:
`DateScanner` is the music `TagScanner` (one job per drive in memory, three
files at a time, paused on a Telegram failure, held with other background
work, listed in Tasks as `dates`) with another `read`. A photo's date is
`thumbs.describe` of its first 256 KB, where a JPEG keeps its EXIF; one with
no date there is read whole, up to 32 MB (HEIC, PNG and WebP may keep it
anywhere). An MP4 or MOV video's is its `mvhd` creation time (UTC, from
1904): the top-level box headers are read one by one until `moov`, so a
video with `moov` at its end costs a few small reads, not the whole file.
Either way the details get `dated: 1`, so a file with no date in it isn't
read again. `POST /gallery/dates` with no ids queues every undated file.

A new file's date is read as it is stored, with nothing fetched back (see
[passing.py](#passingpy)).

What that can't settle is queued by `after_upload`: uploads resumed after a
restart, and photos not kept whole with no date in their first chunk. Those from
the web UI and WebDAV wait `AFTER_UPLOAD` (30) seconds, as a browser sends
a JPEG's date itself by then; link downloads and torrents don't.
A job that Telegram stopped goes on again with the next file queued this
way; one the user paused stays paused. The wait is in memory: after a restart, what was waiting is
still undated, and `POST /gallery/dates` reads it.

## music/

A drive's music library. Phases and what comes next are in
[music.md](music.md).

**`library.py`**: `Library` keeps each drive's settings (one row of
`music_library`, sealed with `DriveKeys.seal_music`) and its `Index`,
rebuilt when `Storage.version` or the settings have changed since. `build`
walks the chosen folders (each file once, even with one folder inside
another; `ROOT`, `""`, is the whole drive and is walked first, so paths
start at the drive's name), keeps audio files by extension that pass `min_size` and, when
their length is known, `min_duration`, decrypts their details with
`Storage.infos`, and groups them:

- Songs are their node ids. Titles fall back to the file name.
- An album is the album tag with the album artist tag when there is one
  (so one album across two folders is still one), else the album tag
  within its folder (a compilation stays together; two artists' "Greatest
  Hits" don't merge), else the folder itself (`from_folder`). Its artist is
  the album artist, the one artist its songs share, "Various Artists", or
  "Unknown artist".
- Artist, album artist and genre tags are split on the settings'
  separators, except the artist names in `artist_keep`; odd spaces
  (non-breaking, doubled) count as one plain space first. A split album
  artist ("A feat. B") makes the album A's, and B appears on it. One
  spelling of each name wins: the most used.
- Album and artist ids are `al-`/`ar-` plus `music_id`: stable from one
  build to the next.

Building decrypts every name and song's details under the folders, on the
event loop, about a second per 50,000 songs; the index is then reused until
something changes. `find_songs`, `find_albums`, `find_artists` filter
(every word of `q` in any tag), `song_order` and the `*_SORTS` sort, and
the `*_json` functions shape answers.

**`tags.py`**: `read(fetch, size, name)` reads a song's tags, length,
bitrate and cover with mutagen, without fetching it whole. mutagen gets a
`_Sparse` file holding the first 256 KiB and the last 128 KiB; a read
outside what is there records where and raises, the piece (at least 64
KiB) is fetched, and mutagen starts over, up to 24 rounds or 24 MB. Most
files take the first two reads. `describe` maps mutagen's tags (ID3, MP4,
Vorbis comments, APEv2, ASF, and raw ID3 in WAV and AIFF) to the
`FileInfo` fields; `_picture` finds the front cover, else the first
picture.

**`scan.py`**: `TagScanner`, one `ScanJob` per drive in memory, like the
reformat job: a queue of songs, three read at a time, holding the unlocked
drive so it carries on after the drive is locked. Each song read is merged
into its details with `tags: 1` (even when it had none, so it isn't read
again), and its cover becomes its thumbnail if it has none. Songs whose
tags and length a browser already sent are skipped unless asked `again`. A
transport failure pauses the job with `error`, the song first again for
`resume`; data that fails its integrity check counts in `failed`.

**`history.py`**: `History`, the listening history (`plays` and
`listen_days`). The player makes a play's id when the song starts and
reports it every 30 s and on pause, skip, end and page close; `record`
upserts it. The time heard (`listened_ms`) only grows, and is capped at the
time since the play started. A play counts as a listen once it reaches
`listen_seconds` or `listen_percent` of the song (library settings, 40 and
40), whichever is less, and stays counted; when the player doesn't know
the length, the library's is used. Each report's added time goes to its
day in `listen_days`. `plays` pages the history by `(started_at, id)`;
`song_stats` (each song's listens and first and last, cached until the
history changes) feeds the `plays` fields on songs and the play-count
sorts; `totals` and `days` feed the stats; `listens` (every listen as
`(time, song)`, oldest first, cached the same way) feeds the mixes. A
day's time is `seconds` plus `imported` (a Namida backup's total for the
day). Writes ask for a snapshot within `music_backup_debounce` (15 min)
rather than the usual 30 s.

**`playlists.py`**: `Favourites`, the stars and ratings of songs, albums
and artists (`stars`, `ratings`), read whole per drive and cached until
they change (`marks()` gives a `Marks`; `liked()` is starred or rated 3+,
for the mixes). `Playlists`, the playlists: name and comment sealed with
`seal_music` (`playlist-name|<id>`, `playlist-comment|<id>`), items as node
ids in order, at most 5000. `set_songs` replaces the order (songs kept keep
their `added_at`), `add` inserts at a place; every edit moves
`updated_at` (by at least a second), which is Subsonic's `changed`. The
routes keep songs that left the library in a playlist through reorders.
`export_m3u` writes paths relative to the folder all the songs share;
`parse_m3u` reads entries (file:// URLs as paths, other URLs left out);
`resolve_m3u` matches each to the song whose drive path matches the most
names from the file name up, then to one of the same name with another
extension, and leaves out ties (`ambiguous`) and misses (`missing`). A
smart playlist (`kind` `smart`) has no items: its rules are sealed in
`rules_enc` (`playlist-rules|<id>`), and `set_songs` and `add` refuse it.

**`smart.py`**: smart playlists' rules ([music.md](music.md#smart-playlists)).
`check` validates rules and keeps only the keys each uses; `evaluate`
picks and orders the library's songs from a mixes `Facts` (the index,
history, stars). `Smart` keeps each playlist's songs until the index, the
history, the stars, the rules or the UTC day change, and when they last
changed, which Subsonic sends as `changed`. A random order is seeded by
the playlist and the day.

**`lyrics.py`**: a song's lyrics. `Lyrics.find` looks for an `.lrc` file
of the song's name in its folder, then the lyrics in its tags
(`tags.read_all`, which `_lyrics` fills from SYLT, USLT, Vorbis LYRICS,
MP4 ©lyr, APEv2 and WM/Lyrics). `parse` turns LRC (several times a line,
`[offset:]`, `[ar:]`/`[ti:]`/`[la:]`, word times dropped) or plain text
into OpenSubsonic's structured lyrics. Nothing is stored; the last 8 MB of
results (none included) are kept in memory, the tags' by song and size,
the file's by its id and size. A transport failure is raised, not kept.

**`year.py`**: Your year. `bounds` gives a year's unix range in the
listener's time zone; `summary` sums it up from `History.listens`,
`History.days` and the year's listen count: totals, per month (with each
month's top song), per hour and weekday, the busiest day, the longest run
of days (`_streak`), the first listen, the top songs (100), albums,
artists and genres, and songs and artists first heard that year.

**`queues.py`**: `Queues`, play queues. The current queue is the one with
the newest `used_at`. `start` applies Namida's rule: the same `source` and
label as the current queue replaces its songs, anything else makes a new
queue; then all but the newest 200 unstarred go (`KEEP`). `update` saves
songs, the shuffled-from order, the place and position, or the star; any
of them but the star makes it current. `use` makes a past queue current.
Times are milliseconds and only move forwards, so `updated_at` works as a
revision the player compares with its own copy's. At most 2000 songs.

**`mixes.py`**: the mixes, Namida's nine Home mixes (rules in
[music.md](music.md#mixes)). A `Facts` holds what they are made from (the
index, `song_stats`, `listens`, marks, the time and time zone, the
settings); each mix is a function of it. `Mixes` keeps each drive's
mixes, made again on `refresh`, when the listener's day or the mix
settings change, or after `forget` (the import); Supremacy is made on each
request from the seed song. `similar` scores songs against seeds (heard
near them, genre, artist, album artist, year), keeps those over a quarter
of the best, at most three per album, and draws them weighted by score.

**`namida.py`**: importing a Namida backup. `read` unpacks the zip of zips
(each file at most 256 MB, 1 GB in all) into a `Backup`: history, queues
(JSON, or the binary format `parse_binary_queue` reads), the current
queue, favourites, playlists, `tracks.db` hints, daily listening time and
the settings as tgdrive's. `Matcher` matches a phone path to a song: the
path's end, else the file name, else size and length or title and artist.
`plan` reports what importing would do; `commit` does it in one
transaction, with ids made from the drive and the thing (`n-`, `nq-`,
`np-`), so importing again adds nothing. Plays that matched nothing keep
their path and hints sealed (`orphan|<id>`); `rematch` tries them again
against a newer index.

**`access.py`**: `MusicAccess`, the sign-ins of music apps
(`music_access`). `create_key` makes an API key: `ts`, the row's id (8
base32 characters) and a 160-bit secret (32), so `open_key` finds the one
row to try and opens the drive with an HKDF and an AES-GCM open, no Argon2.
`reveal` shows a key again from `key_enc` (the route checks a password
first). `set_password` replaces the drive's one password for apps;
`open_password` checks it with Argon2 once, then keeps the opened drive
under an HMAC of the password (with a secret made at startup) for the
session idle time. `used` notes each request's time, address and app
(`c=`) in memory and writes them on the first request after a start and
then at most every 10 minutes (`flush` at shutdown), sealed with
`seal_music` (`subsonic-use|<id>`). `revoke` and `remove_password` drop the
row and anything cached for it.

**`subsonic.py`**: the Subsonic API, `/rest/<method>` and
`/rest/<method>.view`, GET or POST (form bodies too). Only translates, to
and from the services above. `_sign_in` takes `apiKey`, or `u` (the drive's
name) with `p` (a key or the password, plain or `enc:` hex); `t`/`s` is
error 42, both kinds at once 43, and failures go through `LoginThrottle`
under `("subsonic", address)`. Every request opens the drive by itself.
Each method is a function registered with `@method`, given a `Ctx` (the
parameters, the drive, the index, stats and marks, `musicFolderId`) and
returning a dict, which `_reply` sends as XML or JSON (`f=json`/`jsonp`):
plain values become attributes, dicts and lists child elements, `value` an
element's text. `stream`/`download` go through `sendfile.file_response`,
the same as downloads in the web UI. `NowPlaying` keeps what each player
plays (from `scrobble(submission=false)` and the web player's reports);
`Covers` reads and keeps the covers inside songs for `getCoverArt` with a
`size` above 320. Mixes are read-only playlists (`mix_json`, ids `mix-...`),
and so are smart playlists (their songs from `Smart`, `changed` the later
of their edit and their songs' last change). `getLyricsBySongId` and
`getLyrics` go through `Lyrics`; a transport failure answers as no lyrics.
Folder browsing (`getIndexes`, `getMusicDirectory`) uses
the folders with songs in or below them, worked out once per index build
from the `nodes` table's plain parent ids. The method list and what each
does are in [music.md](music.md#phases).

---

## transport/

### transport/base.py

The interface every backend implements:

```python
class Transport(ABC):
    max_blob_size: int
    async def put(data: bytes) -> BlobRef
    async def get(ref: BlobRef) -> bytes
    ranges: bool = False                                 # does stream() fetch only what it is asked for?
    async def stream(ref, start, end) -> AsyncIterator[bytes]   # default: get, then slice
    async def get_range(ref, start, end) -> bytes        # stream, joined
    async def delete(ref: BlobRef) -> None
    async def delete_many(refs: list[BlobRef]) -> None   # default: loop over delete
    async def put_snapshot(data: bytes) -> str      # the new snapshot's id
    async def get_snapshot() -> bytes | None
    async def snapshot_id() -> str | None
    async def close() -> None
```

- `BlobRef(chat_id, message_id, file_id)`: where a blob lives.
- `Wait(reason, seconds, attempt, attempts)`: a retry about to happen.
- `on_wait`: a `ContextVar` holding a callback. `report_wait(wait)` calls
  it if set. Because context variables follow the asyncio task, the
  transport can report retries to the upload that caused them without
  either side knowing about the other.

### transport/telegram.py

Talks to the cloud Bot API with one `httpx.AsyncClient`. The bot can upload
50 MB but download only 20 MB, so `max_blob_size` is 20,000,000 bytes, and
`Storage` refuses a `chunk_size` that would not fit with its 28 bytes of
overhead.

| Operation | Bot API calls |
|---|---|
| `put` | `sendDocument` with a random `<32 hex>.bin` name, no notification, content-type detection off |
| `get` | `getFile` then download by `file_id`. If that fails (for example the bot token was replaced, so old `file_id`s are invalid), `forwardMessage` the original to get a fresh `file_id`, delete the forward, and download again |
| `stream` | `getFile` (the link is reused for 30 minutes; Telegram keeps it valid at least an hour), then a `GET` with `Range: bytes=start-end`, yielded as it arrives (`ranges = True`). A connection that drops part-way is picked up with a new range from where it stopped, up to 6 attempts; a server that ignores the range (200) is handled by skipping ahead |
| `delete` | `deleteMessage` |
| `delete_many` | `deleteMessages`, 100 ids per call; failures are logged |
| `put_snapshot` | Send with caption `tgdrive-snapshot`, `pinChatMessage`, then delete the previously pinned snapshot |
| `get_snapshot` | `getChat` → the pinned message, if its caption is `tgdrive-snapshot` → download |
| `snapshot_id` | The pinned snapshot's message id, from `getChat` |

**Sending several at once** ([transport/schedule.py](../backend/app/transport/schedule.py)).
`put` and `put_snapshot` each take one of `TG_PARALLEL_SENDS` (3) slots, a
`PriorityGate` every sender shares. A freed slot goes to the most urgent
send waiting: the snapshot, then uploads from browsers (and packs of small
files), then link downloads and torrents (which set `send_priority` to
`IMPORT` for their whole task), then background work (thumbnails, preview
sheets, rewriting old chunks). Reads don't take a slot.

**One flood wait for everyone.** When Telegram answers a call with 429, the
wait it gives (`retry_after` + 0.5 s) is kept on the transport: until then
no caller posts a message (`sendDocument`, `forwardMessage`), not just the
one that was told, so they don't each find out for themselves and lengthen
the ban. Reads (`getFile`, and downloads from the file server) carry on; a
429 on another method holds every call. Each waiting caller still hears
`report_wait`, so its upload shows the wait.

**Copies left by a send that seemed to fail.** A `sendDocument` can fail
after the request went out whole (a read timeout, a dropped connection, a
5xx from a gateway) and still have been posted. The retry posts it again,
and the first copy is in no table, so nothing would ever delete it. Each
attempt gets a new random file name, and `_call()` lists the attempts that
failed that way (`unsure`). Once the send is done, `_find_duplicates()`
waits 10 s for the sends going at the same time to answer, then looks at
the messages between the newest one seen before the send and the one the
send made (or, if every try failed, the 80 after it), at most 20, skipping
those this server posted lately. Each is forwarded to read its file name
(a bot can't read the channel otherwise), the forwarded copy is deleted,
and a message with one of the failed attempts' names is deleted too.
Nothing else can have those names. A connection that never opened, or
broke while the file was still going up, posted nothing and isn't looked
into. `debug_stats()` counts the copies deleted.

`_call()` retries every API call up to 6 times:

```mermaid
flowchart TD
    C["POST /bot&lt;token&gt;/method"] --> R{result}
    R -- "ok: true" --> OK([return result])
    R -- "network error" --> W1["report_wait(unreachable)<br/>sleep 1, 2, 4, 8, 16 s"] --> C
    R -- "429" --> W2["hold every poster until now + retry_after + 0.5 s<br/>report_wait(rate_limited), sleep"] --> C
    R -- "5xx" --> W3["report_wait(server_error)<br/>sleep with backoff"] --> C
    R -- "4xx, or 6th failure" --> E([raise TelegramError])
```

### transport/local.py

Stores each blob as `<n>.bin` in a folder, with increasing numbers as
message ids, and the snapshot as `snapshot`. Used by the tests and by
`TGDRIVE_TRANSPORT=local` for development without Telegram. Same 20 MB
limit as Telegram, so behaviour matches.

---

## sessions.py

- **`Session`**: one device's view: `vault` (`VaultKeys` or None, shared
  with every device) and `drives` (name → `Drive` unlocked on this device).
- **`Sessions`**: there is one session, shared by every device. Each
  device that logs in gets its own 32-byte URL-safe token and `Session`
  from `create()`, which joins the live session or starts one. A drive
  with a password must be unlocked on each device; `/drives/{name}/lock`
  locks it only on the caller's. `get(token)` returns `None`
  for an unknown token, and ends the session for everyone once it has been
  idle longer than `idle_seconds` (infinite: never); otherwise it slides the
  timer forward, unless the request is `automatic`: the web UI marks what it
  asks for on its own after a minute without anyone there (`X-Tgdrive-Automatic`).
  `end()` logs every device out. `forget_drive(name)` re-locks a drive on
  every device (used after its password changes or it is deleted); `rename_drive`
  follows a rename.
- **`LoginThrottle`**: per `(scope, client IP)` counter. Five free wrong
  tries, then the wait doubles from 1 s up to a 60 s cap. A success clears
  the counter. Scope is `"vault"` or a drive name.

Clocks are injectable, so the tests fake time.

---

## uploadqueue.py

**`UploadQueue`**: the upload line every browser tab shares, so only one
file is sent at a time across all devices, and every device shows the
same list. It holds no file data: each tab still sends its own files.

- `sync(client, items, removed, cancel, epoch, since)`: a tab (`client`,
  a random id per tab) reports the rows that changed since its last sync
  and the ids it dismissed, and may ask other tabs to stop rows (`cancel`,
  by key `"<client>:<id>"`). It gets back the rows changed since revision
  `since`, and the order of the whole line if that changed. A tab starts
  its next file only when nothing ahead of it is still going.
- New rows join the back of the line; a retried row goes to the back
  again. A row that is already sending when its tab (re)appears keeps its
  turn ahead of rows still waiting.
- A tab that has not synced for `idle_seconds` (60) leaves the line, and so
  does one that calls `leave()` (sent on `pagehide`). What it had started
  stays an unfinished upload on the server, ready to resume.
- `epoch` changes on every restart; with `resend`, the server asks a tab
  to report all of its rows again.

## urlimport.py

**`UrlImports`**: files the server downloads from links itself, then
stores like any upload. The browser only sends the pasted text
(`POST /api/drives/{name}/imports`), so the tab can be closed while they run.

- `parse_paste(text)` reads bare links and curl commands, any number of
  each. A curl command may run over several lines (bash `\`, cmd `^`) as a
  browser's **Copy as cURL** gives it; its headers, cookies (`-b`), user
  (`-u`), method and data (`-d`, `--data-raw`, `-G`) are kept, and `-k`
  turns off certificate checks. Forms and data read from files (`-F`,
  `-d @file`) are refused. Lines it can't use come back as `skipped`.
- The file is named as the site names it (`Content-Disposition`), or after
  the last part of the URL it ended up at, with an extension from its type
  if it has none. A name already taken in the folder gets " (2)" and so on.
- Each file gets to Telegram one of two ways (`using`, with a `reason` in
  words for the UI):
  - **stream**: sent on as it arrives. Reading from the site waits while a
    chunk goes to Telegram, so it downloads only as fast as Telegram takes
    it (about 20 messages a minute).
  - **disk**: `Spool` writes the download to `TGDRIVE_DOWNLOAD_DIR/<job>.part`
    as fast as the site sends, while a second task stores it from there,
    reading behind the writer. Each side tries again on its own: a dropped
    connection asks for what follows the disk, a Telegram failure resumes
    from what is stored. Once all of it is on disk the link isn't needed
    again.
  - `mode` is what was asked for: `auto` (default), `disk` or `stream`.
    `auto` takes the disk for a file of known size of at least 64 MiB when
    it fits with 256 MiB to spare, and streams the rest (also a file of
    unknown size). `POST /api/imports/{id}/mode` changes it; a running
    download starts its attempt over the new way from what is stored.
- With a `Content-Length`, the file goes in as a resumable upload: after a
  dropped connection it asks for the rest (`Range`), or for the whole file
  again from a site without ranges, keeping only what isn't stored yet.
  Without one, `Storage.upload` streams it and a failed try starts over (from
  the disk, if it went there).
- `POST /api/imports/{id}/link` gives a download a new link or curl command
  for the same file (an expired one, say). It goes on from what is on disk
  and in Telegram; a size that doesn't match starts it over. While stored
  parts are still going in, `link_error` says the link stopped working.
- A failed download keeps what it stored and its file on disk, for a retry
  or a new link; dismissing or cancelling it lets both go. On start, files
  named like jobs' in the download folder are deleted.
  4xx answers (but 408, 425, 429) fail at once; the rest are tried up to 8
  times in a row without progress, waiting longer each time.
- Two run at a time, oldest first. Every device sees them in the reply to
  `POST /api/uploads/sync`, under `imports`. Cancel, retry and dismiss are
  `POST /api/imports/{id}/cancel`, `POST /api/imports/{id}/retry` and
  `DELETE /api/imports/{id}` (`DELETE /api/imports` for all that stopped).
- Jobs are kept in the `jobs` table, sealed with the drive's key (see
  [Kept jobs](#kept-jobs)), and a download to disk keeps its `.part` file.
  After a restart each job carries on once its drive is open: from the
  resumable upload's `stored`, and from the end of the `.part` file, with a
  Range request. A job that had failed comes back failed, to retry or
  dismiss. Done and cancelled jobs are not kept. Stopping the server
  (`stop()`) leaves each job as it is, rather than cancelling it.
- The server fetches any http(s) address it is given, including ones on
  its own network. Only someone who has unlocked the vault can ask it to.

## torrents.py

**`Torrents`**: torrents the server downloads with aria2c, then stores.
Magnet links come in the same paste as links; a .torrent file is the body of
`PUT /api/drives/{name}/torrents?filename=&parent=`. Progress joins the
links' in `imports` (with `kind: "torrent"`), and the sync reply says
whether torrents are available (`torrents`). Cancel, retry and dismiss use
the same `/api/imports/...` routes.

- **`Aria2`**: one aria2c process, started on first use, listening for
  JSON-RPC on localhost only, with a random secret. `--seed-time=0` stops
  each torrent the moment it is complete, so nothing is seeded; while it
  downloads it trades pieces with peers, as BitTorrent needs, capped by
  `TGDRIVE_TORRENT_UPLOAD_LIMIT`. It exits with the server
  (`--stop-with-process`).
- A magnet's download first fetches the torrent's details from peers;
  aria2 then starts the torrent itself as a new download (`followedBy`).
- Each torrent downloads whole into `TGDRIVE_TORRENT_DIR/<job id>`. Once
  its size is known the free disk is checked (its size plus 256 MiB).
- Then each file is stored with `Storage.upload` and deleted from disk. One
  file becomes a file in the folder; several become a folder named after
  the torrent (" (2)" if taken), with the torrent's folders inside.
  Telegram failures are tried again up to 8 times per file. A retry after a
  failure here goes on from the files not yet stored; after a failed
  download, aria2 picks up what it already has.
- Jobs are kept in the `jobs` table, sealed with the drive's key (see
  [Kept jobs](#kept-jobs)), with their folders. After a restart each
  carries on once its drive is open: a download is added to aria2 again
  in the same folder, and aria2 goes on from its control file; storing
  goes on from the files already stored (the files list and how many are
  stored are kept) and the chunks of the one being stored (its upload id
  is kept). On start, folders named like jobs but not kept are deleted
  (nothing else in the staging directory is touched).

### Kept jobs

**`jobstore.py`**: `JobStore(conn, kind)` keeps the server's own downloads
(kind `import` or `torrent`) in the `jobs` table. Each row has two parts,
each sealed with `DriveKeys.seal_job` (a key of the drive's own, with the
job's id bound to it): `setup`, what the job was given (the request with
its headers and cookies, or the magnet or .torrent file, and the torrent's
list of files once known), written rarely; and `state`, its progress,
written at each step that matters (upload started, size known, file on
disk, file stored, failed, retried, mode changed). Neither is in
snapshots: what they need is on this server's disk.

Jobs can only be read with their drive's key, so they wait for it:
`Storage.on_drive_opened` watchers are told of each drive opened (by
password, recovery key or the vault), and `UrlImports` and `Torrents`
then load that drive's jobs, once. Unlocking the vault opens the drives
without a password of their own that have jobs (`drives_opened_by_vault`),
so theirs carry on at once; a drive with a password waits until it is
unlocked. Until then its jobs aren't listed.

---

## tasks.py

**`Tasks`**: every task going on, in one list, for the Tasks page. Each
queue keeps its own rules (the browser upload line, `UrlImports`,
`Torrents`, `Reformatter`, `TagScanner`, `ServerSheets`); `Tasks.list()`
reads them all into one shape, and `act()` sends an action back to the
queue it belongs to. What waits to go to Telegram on its own (small files
for their pack, thumbnails, the snapshot from `BackupScheduler`) is listed
too, without actions.

- A task has an `id` (`<kind>:<ref>`, such as `upload:<tab>:<n>`,
  `import:<job id>`, `reformat:<drive id>`, `preview:<node id>`), its
  `kind`, `drive`, `name`, a `state` (`running`, `waiting` to try again,
  `queued`, `held`, `paused`, `error`, `done`, `cancelled`), `progress`
  (`done`, `total`, `unit`), `speed`, `note`, `error`, and the `actions` it
  takes now: `cancel`, `pause`, `resume`, `retry`, `dismiss`, `first`
  (to the front of its line) and `now` (a waiting snapshot, taken at once:
  `BackupScheduler.now`). The UI shows those and knows no rules.
- Cancelling a browser upload marks it in the line (`UploadQueue.cancel`),
  and the tab sending it stops it, as when another device cancels it.
  `first` moves it in front of the files waiting (`UploadQueue.first`); the
  tabs start files in the line's order. For a video preview, `first` puts it
  before every other (`ServerSheets.first`).
- **Groups.** Tasks started together have the same `group` (`id`, `name`):
  files picked together (the tab sends its `group` with each), links and
  magnets pasted together (kept with the jobs through a restart), videos asked
  for with `ask_many`, and a drive's newly stored videos. An action on the group's id
  is done to each of its tasks that takes it now; 404 when none does.
- An upload, a link download or a video preview that is still waiting can be
  paused: the line passes over it (`UploadQueue.pause`, `UrlImports.pause`,
  `ServerSheets.pause`). One that has started goes on. Torrents can't be: aria2
  downloads them all at once. These pauses are in memory, so a restart lifts them.
- Tasks in a drive the session hasn't unlocked are left out, and only
  counted in `hidden`. Acting on one answers 404.
- **`hold(True)`** pauses background work: `Reformatter`, `TagScanner`, `HashScanner` and
  `ServerSheets` stop after what they are doing now (a job paused on its own
  stays paused when the hold is lifted), and `PriorityGate.hold(BACKGROUND)`
  keeps sends at background priority (thumbnails, preview sheets, rewritten
  chunks) waiting however many slots are free. Uploads, downloads from
  links and torrents go on. The hold is in memory: a restart lifts it.

Routes: `GET /api/tasks`, `POST /api/tasks/action` (`{"id", "action"}`) and
`POST /api/tasks/hold` (`{"held"}`).

---

## backup.py

`BackupScheduler` batches many changes into one snapshot upload.

```mermaid
sequenceDiagram
    participant R as API routes
    participant B as BackupScheduler
    participant S as Storage.backup()
    R->>B: mark_dirty()
    R->>B: mark_dirty()
    Note over B: wakes on the first mark,<br/>then sleeps until it is due<br/>(`debounce`, 5 min, or a longer delay)
    R->>B: mark_dirty()
    B->>B: clear dirty flag
    B->>S: backup()
    alt failure
        B->>B: due again in 60 s, retry
    end
    Note over B: on shutdown, stop() cancels the loop<br/>and flushes if still dirty
```

Routes call `_changed(request)` (which is `mark_dirty`) after anything that
alters the database: setup, password changes, drive create/rename/delete,
folder and node changes, completed uploads. `mark_dirty(delay)` asks for
the snapshot within a longer time instead: listening history uses 15
minutes, so playing music doesn't upload a snapshot per song. Whichever
change is due first sets the time, and the snapshot covers them all.

A second `BackupScheduler` runs `Storage.backup_vectors` with
`vector_backup_debounce` (30 min). Shutdown doesn't wait for it
(`stop(flush=False)`): `vector_backup.changed_at` keeps when the first
unsaved change was made, and startup schedules what is left of the wait.

Both hold a backup that is due while a big upload goes on (`busy`: at least
`BIG_UPLOAD`, 512 MB, still to be stored, by the upload line or by
`Storage.upload_left`, which knows the server's own downloads), as it would
take turns from it: the snapshot for `BACKUP_HOLD` (30 min) past its time at
most, the vectors for `VECTOR_BACKUP_HOLD` (6 h). `now()` and shutdown don't wait.

---

## thumbs.py

`make(data)` turns untrusted image bytes into a thumbnail:

1. Open with Pillow; accept only JPEG, MPO, PNG, GIF, WebP, BMP, AVIF, and
   HEIF/HEIC when `pillow-heif` is installed (`HEIF`; it registers itself
   with Pillow on import).
2. Refuse anything over 64 megapixels before decoding.
3. Decode JPEGs at reduced scale (`draft`), apply EXIF rotation, scale to
   fit 320 × 320.
4. Save as WebP, quality 75.

Any failure raises `BadImage`. `can_generate(name, size)` says whether the
server will make one itself (known image extension, at most 50 MB).
`UPLOAD_MAX` caps browser-sent thumbnails at 4 MB.

`to_jpeg(data)` converts an image browsers can't show (`needs_conversion(name)`:
`.heic`, `.heif`, `.hif`) to a JPEG for viewing: upright, at most 4096 px on
its longest side, quality 88, no metadata. `GET /files/{id}/preview` serves
it, two conversions at a time, and saves what `describe` finds while it has
the whole image; nothing is kept, so each view converts again.

`describe(data)` reads an image's headers only: its shown width and height
(EXIF rotation applied), and the EXIF date taken and camera, if present.
It returns `{}` for anything that isn't a readable image.

---

## videosheets.py

Video preview sheets made on the server with ffmpeg, when `TGDRIVE_FFMPEG`
is `auto` (and ffmpeg is installed) or `on`. They are laid out exactly as
browsers lay theirs out (`frontend/src/sheets.ts`), and stored the same way
(`Storage.set_sheet`, and `sheets` in the file's details), so the UI can't
tell who made them.

- **Reading the file.** `Source` is an HTTP server of the process's own on
  `127.0.0.1`, on a free port, that serves each file being worked on at a
  random path, by range, from `Storage.download`. ffmpeg seeks in it as a
  browser would, so only what a seek covers comes from Telegram. Blocks read
  are kept in memory for the job (64 MB at most), so the index that each
  ffmpeg run reads again comes from Telegram once, and at most 64 KB goes out
  ahead of what ffmpeg has read, since it hangs up once it has its frame.
- **Frames.** `ffprobe` reads the length and the shown size (pixel aspect
  and rotation applied, cover art skipped), then one ffmpeg run per frame
  takes the keyframe at or before the frame's moment (`-noaccurate_seek`;
  only keyframes are decoded, unless that gives nothing, as with HEVC's
  open-GOP keyframes), or the exact moment when asked. Making the first two
  levels (32 frames) of a 15-minute 720p MP4 read about 36 MB of its 744 MB;
  MKV is about the same, and MPEG-TS, which has no index to seek by, about
  five times that. Where faces are looked for, or searching by content is on, a preview made from its first level on
  takes its frames at up to 1280 pixels, shrinks them for the sheets, and has the larger ones looked at
  (`vision/sharp.py`). It then has at least the levels looked at (three for faces, so 64 frames), whatever was asked for. A video without a thumbnail gets one too, and its
  width, height and length go in its details if they aren't there.
- **Keeping ffmpeg in check.** It parses whatever was uploaded, so it opens
  only the containers in `FORMATS` (no playlists, which could name other
  files or URLs), only over `http`/`tcp`, under `nice`,
  for at most 2 minutes a run. A video read from Telegram has `FRAMES_AT_ONCE` (3) runs going, since
  they mostly wait for it, once its first frame came; one read from disk has one at a time.
- **Downloads.** `after_import` (called by links that went via disk, and by
  torrents for a video that got no previews while it was stored) is handed the downloaded file, still on disk, before it is
  deleted. For a video it renames it to `preview-<id>.video` in the same
  download folder and makes every level from it, at once, with nothing read
  from Telegram; the file goes when the job ends, however it ends. A
  download short of disk space calls `make_room`, which deletes files still
  waiting their turn (their first two levels are then made from Telegram).
  A restart forgets the queue, so `clear_local` deletes what is left.
- **Jobs.** `after_upload` (called for uploads from the web UI and WebDAV,
  and links streamed straight to Telegram that got none on the way)
  queues a new video for `AFTER_UPLOAD` seconds later, and then makes its
  first two levels only if it still has no sheet: a browser that had the
  file has made them from its local copy by then, and the job is over as soon as they come (`made`), whatever is ahead of it. One with many videos in
  line says every 45 seconds which it is still to make (`claim`, `POST
  /drives/{name}/sheets/claim`), and each time they are left to it for
  `CLAIM` (180) more seconds; if its tab is closed or frozen, the server
  takes over. `ask` (`POST
  /sheets/make`) queues a video ahead of those, to make up to `levels`
  levels, going on from any it has. `ask_many` (`POST
  /drives/{name}/sheets/make`) does so for a whole run as one batch. There is one job
  for a video, whoever asks: asked for again while it waits, that job is widened to the most levels
  asked for, and stays in its first batch; while it is worked on, it stands; once done, only levels it
  doesn't have are made. One job runs at a time. The queue is in
  memory and holds the keys of the drives it has work in until that work is
  done, as a rewrite does; a restart forgets it.
- **Videos that can't be done.** When ffmpeg fails on a video itself, it is
  marked in the database (`Storage.mark_unmakeable`; `sheet_failed` and
  `thumb_failed` on its entry), for its preview, its thumbnail or both. Runs
  over many files leave it out: **Make video previews**, **Make thumbnails**,
  `POST /sheets/make` (which lists it in `failed`, unless told to try `again`), previews for faces and for
  search by content, and those made during a rewrite. So does opening it in
  the viewer, for its preview. It isn't marked when part of the file couldn't
  be fetched, when ffmpeg timed out or was killed, or when exact frames were
  asked for. Asking for that one file still tries again, and success takes
  the mark away.

In the UI, a browser still makes a video's sheets from its local copy right
after uploading it, with WebCodecs (`frontend/src/frames.ts`): a `<video>` in
a tab that is minimised or behind another may never load. A `<video>` is the
fallback (over plain http there is no WebCodecs), and waits until the tab is
shown. The browser hands any it can't make to the
server. With server previews on, everything made from the stored copy (a
folder's **Make video previews**, a video opened in the viewer) is made by
the server.

---

## livesheets.py

Makes a video's preview sheets (every level it gets) and thumbnail while the
video passes through the server anyway, so nothing is downloaded again for
them. Used with server previews on (and `TGDRIVE_FFMPEG_AFTER_UPLOAD`) by:

- **Rewriting old chunks**, through `Storage.study`.
- **Links streamed straight to Telegram** whose size the site gives
  (`UrlImports._stream`). A dropped connection loses nothing.
- **Torrents**, while each video is stored. Everything is on disk, so none of
  the limits below apply. One not done `PREVIEW_WAIT` (60) seconds after it is
  stored is left to `after_import`.

How it works (`Live`):

- **In order.** Frames of all levels are made in the order they come in the
  video, not level by level, by the ffmpeg runs `videosheets.py` makes.
- **A window.** ffmpeg reads from the last `WINDOW` (32 MB) that passed. If it
  is ahead, it waits for more to pass. If it is behind, `feed` waits before
  dropping what it may still need (`BACK`, 8 MB behind its furthest read), for
  at most `PATIENCE` (60) seconds in all, or 600 for a rewrite. So the size of
  the video doesn't matter, and nothing goes to disk.
- **The index.** Where frames are is in the video's index, often at its end.
  It is fetched on its own once the first `START` (8 MB) is here: from
  Telegram (`Storage.peek`, which keeps the old chunk for the rewrite, so it
  is downloaded once), or from the site with a Range request.
- **Giving up.** Other reads out of turn are allowed up to `FETCH_MAX` (48 MB)
  or `FETCHES` (20). Over that, or on any error, the video is left as it would
  have been without this: a new file is queued with `after_upload`, a
  rewritten one gets previews when they are asked for. Long MP4s in fragments
  end there; MPEG-TS and other formats not in `EXTENSIONS` aren't tried.
- **When they are ready.** The last frames are often made after the last byte
  has passed (all of them, for a video in one chunk). A rewrite is only `done`
  once they are saved (`rewritten`, for at most 600 seconds), as the web UI then has the server make the
  previews of rewritten videos without any. One asked for before that waits for
  those on their way (`ServerSheets.coming`) instead of reading the video again.
- **Memory.** Together they may hold `MEMORY` (256 MB); a video that doesn't
  fit in that isn't tried.
- **Larger frames** (`vision/sharp.py`), if the drive wants them, are kept until the file is stored and has
  an id: up to `FRAMES_KEPT` (16 MB), counted in `MEMORY`. Without room for them, the preview is made alone.

Tried on a 552 MB, 15-minute 720p video in 16 MB chunks, MP4 (index at either
end) and MKV needed at most about 1 MB out of turn, and AVI 9 MB.

## httprange.py

`parse_range(header, size)` handles a single `bytes=` range:
`start-end`, `start-` and `-suffix`. It returns `(start, end_exclusive)`,
`None` for "send the whole file" (missing, malformed or multi-range
headers, as the spec allows), or raises `RangeNotSatisfiable` (the server
answers 416).

---

## sendfile.py

`file_response(request, store, drive, node_id, size=, media_type=,
disposition=, base=)` sends a stored file, or `size` bytes of it from
`base`, honouring `Range`. It pulls the first piece of the stream **before**
returning the `StreamingResponse`, so a missing chunk or failed integrity
check becomes a proper error response instead of a `200` cut off half-way,
and closes the stream when the client goes away (which stops the fetch from
Telegram). Used by `download_file` and Subsonic's `stream` and `download`.

---

## zipstream.py

`ZipStream(members)` writes a zip as it is sent, for downloading folders
and multiple items. Each `Member` is a path (folders end in `/`), a size, a
modification time and, for files, a function that opens the plaintext.

- Files are **stored**, not compressed, so every offset and the total
  `size` are known before the first byte: the response has a real
  `Content-Length`.
- CRC-32s are only known once a file has gone by, so each file is followed
  by a data descriptor (flag bit 3).
- ZIP64 is used only where needed: a file of 4 GiB or more, any file that
  starts past 4 GiB (it gets 8-byte sizes and an 8-byte descriptor too,
  since `unzip` expects that of any entry with a ZIP64 record), and the
  ZIP64 end records past 65,535 entries or a 4 GiB central directory.
  `BIG_SIZE` and `MANY` are the thresholds; the tests lower them.
- Names are UTF-8 (flag bit 11), and an extended-timestamp extra carries
  the real modification time alongside the DOS one.

---

## server.py

The FastAPI application. Sections in the file:

1. **Request bodies**: pydantic models. Drive names are 1–64 characters,
   `^[A-Za-z0-9][A-Za-z0-9 _.-]*$`; new passwords are at least 8 characters.
2. **Dependencies**: `get_store`, `get_session`, `unlocked_vault`,
   `unlocked_drive` (see [architecture.md](architecture.md#request-handling)),
   all `async`, as every route is: the one database connection isn't safe
   to use from two threads at once, and FastAPI runs a plain `def`
   dependency in a worker thread (`tests/test_threads.py` checks it),
   `_session_for` (creates the session and sets the cookie on first
   unlock), `_throttled` (password check with backoff), `_changed` (mark
   for backup), `_discard_later` (delete Telegram messages in a background
   task tracked in `app.state.discards`).
3. **Routes**, all under `/api`. The full list is in the
   [README](../README.md#http-api) and live at `/api/docs`. The music
   routes are a section of their own, over `app.state.library`,
   `app.state.scanner`, `app.state.history`, `app.state.favourites`,
   `app.state.playlists`, `app.state.queues` and `app.state.mixes`
   (`app.state.rematched` remembers which index build each drive's
   unmatched imported plays were last tried against). Songs carry their plays,
   star and rating (`_songs_json`). The routes under `music/access` manage
   the sign-ins of music apps (`app.state.music_access`); making a key,
   showing one again and setting the password go through `_confirm`, the
   same password check as turning WebDAV on. The Subsonic API itself is
   `music/subsonic.py`'s router at `/rest`, which the web UI's catch-all
   leaves alone like `/api` and `/dav`.
4. **Web UI** serving and its Content-Security-Policy.
5. **`lifespan`** (startup/shutdown, see
   [architecture.md](architecture.md#startup-and-shutdown)) and
   **`create_app`** (routes, UI, exception → status mapping).

Two route details worth knowing:

- `download_file` sends through `sendfile.file_response`, which pulls the
  first piece of the stream **before** returning the `StreamingResponse`.
  A missing chunk or failed integrity check then becomes a proper error
  response, instead of a `200` that is cut off half-way.
- Zips take two requests. `create_zip` checks the selection and keeps it
  in the device's `Session.zips` (the newest 16) under a random id;
  `download_zip` then walks it (`Storage.walk`) and streams it. The
  browser fetches the second with a plain link, so it downloads natively
  however many items were picked. A name used twice at the top of a zip
  (possible from search results) becomes `name (2).ext`. A file's time is
  its `modified` detail if known, else when it was uploaded.
- `delete_node`, `delete_nodes` and `delete_drive` answer as soon as the
  rows are gone; message deletion continues in the background and shutdown
  waits for it.

---

## webdav.py

WebDAV at `/dav/<drive>/` (outside `/api`), for mounting a drive as a
network drive. An `APIRouter` included before the web UI's catch-all route.

- **Sign-in**: HTTP Basic, any user name, the drive's WebDAV password,
  checked by `Storage.open_webdav()` on every request (an HKDF and one
  AES-GCM open, so no session is kept). Wrong passwords go through the
  same `LoginThrottle` as the web UI, keyed by drive and client IP. A
  missing drive, WebDAV being off and a wrong password all answer the same
  401. `OPTIONS` is answered without signing in, as clients probe first.
- **Paths** are walked a segment at a time with `Storage.find()`, which
  decrypts each folder's names; there are no ids in WebDAV URLs.
- **Methods**: `PROPFIND` (depth 0 or 1; `infinity` is answered as 1, and
  every property is always sent), `GET`/`HEAD` with `Range`, `PUT`,
  `DELETE`, `MKCOL`, `COPY`, `MOVE`, plus `LOCK`/`UNLOCK`, which Finder
  and Windows need before they will write. Locks are granted but not
  enforced. `PROPPATCH` answers 207 and stores nothing. A read-only
  password gets 403 for every method that writes.
- **Replacing a file** (`PUT` over an existing name) uploads the new copy
  under a temporary name (uploads in progress aren't listed), then deletes
  the old node and renames the new one with no `await` in between, so
  other requests never see the name missing or doubled.
- **`MOVE`** uses `Storage.relocate()`, which moves and renames in one
  update. **`COPY`** re-uploads: each file has its own key, so chunks
  can't be shared.
- **Files are always attachments**, with `Content-Security-Policy:
  sandbox`, so nothing stored can run script on this origin. A folder
  `GET` returns a plain HTML listing for browsers, sandboxed the same way.

---

## cli.py

`python -m app.cli <command>` works on the same database and transport as
the server, without HTTP. It unlocks the vault with `TGDRIVE_MASTER_PASSWORD`
or a prompt, opens drives the same way the server does, and uploads a
snapshot after every change (there is no scheduler in a short-lived
process). Commands are listed in the
[README](../README.md#command-line-interface). `restore` is handled before
the database is opened, since it creates it.

---

## tests/

`python -m unittest discover -s tests -t . -v` from `backend/`. Everything
runs against `LocalTransport` in a temporary folder.

| File | Covers |
|---|---|
| `test_core.py` | Crypto round trips and tamper detection, chunking, upload/download, ranges, the chunk cache, snapshot and restore, packs |
| `test_segments.py` | Format 2 chunks (64 KiB chunks of several segments, with a transport that takes ranges): segment tampering, range reads fetching only their segments, pieces released before a chunk has arrived, packed files fetched alone, chunk heads fetched ahead (read on into the whole chunk; old chunks fetched whole), whole files cached on disk (one shared fetch per chunk while played, read back after a restart, one file at a time), the disk cache's hard limit, eviction order and restart, old `.chunk` files waiting for a pack; files with format 1 chunks, rewriting them (one chunk, on read, a whole drive, paused, failed), old messages deleted only after the next snapshot, a reader holding a rewritten chunk's old message; packs rewritten whole (on read, by a job, shared with a locked drive's files, a file deleted meanwhile); the Telegram range stream against a fake Bot API; the reformat API |
| `test_vault.py` | Vault setup, unlock and recovery; open vs password drives; legacy drive migration; bulk move/delete; Telegram `deleteMessages` batching (with a fake); thumbnail encoding; search ranking |
| `test_services.py` | `Storage` API surface, resumable uploads (including a flaky transport), the shared `Sessions` and its idle expiry, `UploadQueue`, `LoginThrottle`, Range parsing, `BackupScheduler` (including a longer delay brought forward by an ordinary change, and a conflict), two servers sharing a channel (`SnapshotConflict`, restore and `--force` clearing it, `catch_up` taking a newer snapshot or keeping unsaved changes, the `unsaved` mark) |
| `test_webdav.py` | WebDAV end to end: turning it on and off, new passwords, sign-in and throttling, files and folders (PUT, overwrite, ranges, COPY, MOVE, DELETE), locks, PROPPATCH, read-only access and its binding to the key |
| `test_fuzzy.py` | Fuzzy matching: typos, letters left out, accents, numbers, every word needed |
| `test_music.py` | The music library: settings (sealed, folders checked), which files count, the whole drive as a folder, grouping into albums, artists and genres (album artists across folders, compilations, folders as albums, split artists and album artists, names kept whole), search, sorting and paging, the index following renames, moves and deletes, reading tags on the server (MP3 and FLAC built in the test, a cover becoming the thumbnail, files that aren't songs, reading again), and the tag reader on its own (a long file read only at its ends, a cover larger than the first read), and listening history (the listen rule and its settings, time heard only growing and capped, history pages and order, removing a play, a deleted file's plays, days by the listener's clock, top songs, albums, artists and genres, play-count sorts) |
| `test_subsonic.py` | The Subsonic API end to end: API keys (plain, as `p=`, `enc:`, wrong, revoked, another drive's, token sign-in refused, conflicting sign-ins), managing them (password to make and show, last use, sealed in the database), the password for apps and its cache, throttling, browsing by tags and by folder, `getAlbumList` paging, `search3` listing everything, XML replies, streaming with ranges, covers (thumbnail and the full one inside the song), scrobbles and now playing, stars and ratings, playlists, the play queue shared with the web player, similar songs, a drive with no library, deleting the drive |
| `test_api.py` | The HTTP API end to end with FastAPI's `TestClient`: files and folders, locking, cookies and errors, drive passwords, rename, resumable upload, thumbnails, search, zip downloads (read back with `zipfile`, ZIP64 included), admin-password setup, static UI serving, another server's snapshot (shown by `/api/snapshot`, loaded at the next startup, or kept out while changes here are unsaved) |
| `test_parallel.py` | Send slots handed out by priority, a shared flood wait, uploads read while chunks are sent (several at once, out of order, resumed past those stored), packs sent in the background, and reading on into the next chunk |
| `test_hashing.py` | One whole read of a stored file learning its hash, date, details and thumbnail (a plain read, a thumbnail, a rewrite of its old chunks), nothing from part of a file, what is known kept; the hashing job: twins, trash, damaged and deleted files, stopping part-way; duplicates grouped, the last copy never trashed; folders with files in common paired, merged and put back; the API |
| `test_vision.py` | Searching by content: from choosing a model to a search, new files, filters, similar photos, a video's moment, sealed vectors, another model, restarts, a model that stops; model downloads (cut off, resumed, changed files refused, cancelled); the worker process |
| `test_faces.py` | Faces: straightening, one box a face, pictures as looked at, the worker's answers read, the model downloaded, retried and deleted through the API |
| `test_finding.py` | Looking for faces: files there already, new ones, the full look, photos hashed, opened or read for a thumbnail (each fetched once), only a few photos asked for, videos, little room, a model that stops, unreadable photos, pausing, a restart, turning it off meanwhile |
| `test_grouping.py` | Putting faces together: strangers alike by chance, passers-by, new faces, two that are one, blurry faces only suggested, less certain people, starting over once after the rules change, names and corrections kept to, changes meanwhile |
| `test_vectorbackup.py` | The vectors' own backup: left out of the snapshot only once they have one, restoring, old parts kept until the next snapshot, one that fails halfway, a snapshot or a change meanwhile, missing or damaged parts, restarts, older snapshots |
| `test_people.py` | Faces and people kept: a better look, sure and maybe, what is said by hand, merging, only the drive's own, sealing, pictures of faces, turning it off, deleted files, snapshots and older databases |
| `test_similar.py` | Resized, compressed and cropped copies told from other photos and from one with something changed, in the real process; the shortlist; only new pairs compared; files with the same contents as one; the last of a group never trashed; pairs set apart, in the snapshot too; a new thumbnail; the task; files listed by their looks alone, and how close they have to be. Needs OpenCV, or is skipped |
| `test_duplicates.py` | Copies posted by sends that seemed to fail (a lost answer, a gateway error, every try failing) found and deleted, others' messages left alone, nothing looked into when the connection never opened; a check during a backup not taking its new snapshot for another server's, and only a newer pin counting |
| `test_tasks.py` | The one list of tasks: browser uploads (cancel, to the front), a failed download (retry, dismiss), tasks in a locked drive hidden; holding background work (held sends wait, others pass; tag reading waits) |
| `test_restart.py` | Restarts: a resumable upload carries on (chunks out of order, every chunk stored, a changed chunk size), a job's upload is its own; link downloads carry on from what is stored and from the `.part` file, with their cookies, failed ones stay failed, cancelled ones go; torrents carry on storing and downloading; snapshots leave jobs out |
