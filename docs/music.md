# Music: plan

Status: phases 1 to 6 built (2026-12-02): the library, reading tags on
the server, the web player, listening history with its History and Stats
pages, favourites, ratings, playlists (with M3U) and queues kept on the
server, the Subsonic API with its API keys, importing a Namida backup, the
mixes with the Home page, smart playlists, lyrics and Your year. Only
transcoding (phase 7) is still a plan.

A music library for tgdrive: a player in the web UI, listening history,
past queues, playlists, generated mixes in the style of Namida, and a
Subsonic-compatible API so phone and desktop music apps (Namida included) can
use a drive as their music server.

## Contents

- [Shape](#shape)
- [Data model](#data-model)
- [Library index](#library-index)
- [Listening history](#listening-history)
- [Queues](#queues)
- [Playlists, favourites, ratings](#playlists-favourites-ratings)
- [Smart playlists](#smart-playlists)
- [Lyrics](#lyrics)
- [Your year](#your-year)
- [Mixes](#mixes)
- [Web UI](#web-ui)
- [Subsonic API](#subsonic-api)
- [Importing a Namida backup](#importing-a-namida-backup)
- [Using Namida itself with tgdrive](#using-namida-itself-with-tgdrive)
- [Phases](#phases)
- [Decisions](#decisions)
- [To check while building](#to-check-while-building)

## Shape

There is one music service with two front ends. The web UI is just another
client. Library, history, queues and mixes are computed on the server, so the
same data appears in the browser and in any Subsonic app.

```
backend/app/music/
  library.py    which folders count; the in-memory song index; artist/album/genre grouping
  tags.py       reads tags, durations and covers on the server (new dependency: mutagen)
  history.py    plays, the listen rule, counts and stats
  queues.py     the current queue and past queues
  playlists.py  playlists, stars, ratings, M3U import/export
  smart.py      smart playlists' rules, and the songs they pick
  lyrics.py     lyrics from .lrc files and tags
  year.py       Your year
  access.py     Subsonic sign-ins: API keys, the password, their last use
  mixes.py      generated playlists
  namida.py     imports a Namida backup
  subsonic.py   /rest/* routes: only translates between Subsonic and the services above
server.py       /api/drives/{d}/music/*: what the web UI calls
```

**One library per drive.** It covers the folders you choose, or the whole
drive, which also become Subsonic's music folders. The whole drive is saved
as the folder id `""` (`library.ROOT`), since the top of a drive has no
node.

**Stable IDs:**
- **Song:** the file's node id. Moves keep it, so history follows a song
  between folders.
- **Album:** `al-` + HMAC(drive key, normalised album artist + album)[:16].
- **Artist:** `ar-` + HMAC(drive key, normalised name)[:16].

These survive restarts and index rebuilds, and reveal nothing about the names.

## Data model

New tables in [db.py](../backend/app/db.py), migrated like the existing ones.

| Table | Holds | Encrypted |
|---|---|---|
| `music_library` | per drive: included folder ids, settings (listen rule, artist and genre separators, ignored folders, minimum duration and size) | settings sealed |
| `plays` | `id`, `drive_id`, `node_id` (NULL once the file is gone), `started_at`, `listened_ms` (NULL if unknown, as for imports), `duration_ms`, `counted`, `source`, `client`, `orphan_enc` | ids and times plain; `orphan_enc` (path/title of a play not matched to a file) sealed |
| `listen_days` | per drive and day: seconds listened, fed by plays (`seconds`), and Namida's daily total (`imported`, replaced on each import) | plain |
| `queues` | `id`, `drive_id`, `items` (node ids), `position`, `position_ms`, `source`, `label_enc`, `starred`, `created_at`, `updated_at` | label sealed |
| `playlists` / `playlist_items` | name, comment, kind (`manual` or `smart`), `rules_enc`; items with position and `added_at` | names, comment, rules sealed |
| `stars` | target kind (song, album, artist), target id, `starred_at` | ids only |
| `ratings` | target id, 1–5 | ids only |
| `music_access` | Subsonic sign-ins for the drive: `id`, `kind` (`key` or `password`), `name_enc` (for example "Namida on phone"), `kdf_salt` and `kdf_params` (a password's Argon2), `wrapped_key` (the drive key wrapped under that credential), `key_enc` (the key itself, sealed with the drive key, so it can be shown again; NULL for a password), `created_at`, `first_used_at`, `last_used_at`, `use_enc` (first and last client address, and the app's name from `c=`) | wrapped key, key, name and `use_enc` sealed with the drive key; times plain |

Notes:

- **Plain `plays`** means counts and ranges are plain SQL. Someone holding the
  database learns *when* file X was played, not what X is. That matches how
  sizes, dates and tree shape are already stored. The alternative is to seal
  each row and do every aggregate in Python. Decided: plain.
- **Snapshot traffic.** Every change now triggers a database snapshot 30 s
  later ([backup.py](../backend/app/backup.py)). Playing music would then
  upload one snapshot per song. Music writes should mark the database dirty
  with a longer debounce (for example 15 min). Shutdown still takes a final
  snapshot.
- **Size.** 50 plays a day for 10 years is about 180k rows, roughly 10 MB.
  That fits the 20 MB snapshot limit with room to spare, but it is worth
  watching. Prune `orphan_enc` once matched.

## Library index

- **Building it.** Once the drive is open, decrypt the names and tags of every
  file under the included folders into memory. 50k songs take about a second
  and a few MB.
- **Keeping it current.** Upload, move, rename, delete and `set_info` hooks
  update the index in place rather than rebuilding it.
- **Reading tags on the server.** Today only browsers read tags
  ([cover.ts](../frontend/src/player/cover.ts)), so files that arrive by
  WebDAV or the CLI have none. A Subsonic app never runs that code.
  - A background job, pausable and resumable like `reformat`, reads tags with
    mutagen through a file-like reader over the chunks.
  - Format 2 chunks take Range requests, so a header read fetches only the
    64 KiB segments it touches, not the 16 MiB chunk. That is one `getFile`
    plus one ranged GET.
  - Some tags live at the end (ID3v1, APE), which costs a second ranged read.
  - The job also fills in duration, bitrate, ReplayGain, embedded lyrics, and
    whether there is a full-size cover.
- **Grouping.** Album artist + album gives albums. Artists and genres are split
  by configurable separators. Namida's are imported as defaults (see below).
  Songs with no tags fall back to the folder name for the album.
- **Filters.** Like Namida's indexer: skip files shorter than the minimum
  duration (5 s) or smaller than the minimum size (100 KB).

## Listening history

- **What counts as a listen.** Counted when enough of the song was actually
  heard: at least *N seconds* or *P %*, both configurable, as in Namida.
  - Defaults are Namida's: 40 s and 40 % (`isTrackPlayedSecondsCount`,
    `isTrackPlayedPercentageCount` in its settings).
  - Time skipped by seeking does not count.
  - Built as whichever comes first. Namida's own check lives in its
    `basic_audio_handler` package, which couldn't be found to confirm it.
- **Reporting from the web player.**
  - Progress is posted every 30 s, and on skip, end and page close (via
    `sendBeacon`), so a crash loses little.
  - One `plays` row is upserted per playback.
- **From Subsonic.** `scrobble(submission=true)` records a counted play, and
  `submission=false` sets Now Playing. Clients apply their own threshold.
- **Views:**
  - History by day: newest first, with reverse order and a heatmap as in
    Namida.
  - Play counts for each song, album, artist and genre: last 7 days, 30 days,
    365 days, all time, and a custom range.
  - A chart of listening time per day.
  - "Your year".

## Queues

- **The current queue.** One per drive, saved about 2 s after each change. Any
  device or Subsonic app can resume it (`getPlayQueue`/`savePlayQueue`).
  Shuffle keeps the original order.
- **Past queues.** Namida's rule: starting playback from a *new* source
  (album, playlist, mix, search, folder) starts a new queue. Restarting from
  the *same* source replaces the latest one.
- **Limits.** Queues can be starred. At most 2000 songs per queue (Namida's
  limit). Keep the newest 200 unstarred.

## Playlists, favourites, ratings

- **Manual playlists:** custom order (drag), comment, cover from the first songs.
- **Favourites:** starred songs, with the time starred. Albums and artists can
  be starred too, as Subsonic expects.
- **Ratings:** 1–5.
- **M3U:**
  - Export writes paths relative to the playlist's common folder.
  - Import resolves each entry by drive path, then by the longest matching
    file name (Namida's approach).
- **Smart playlists:** see below.

## Smart playlists

A playlist whose songs are picked by rules, kept sealed in `rules_enc`
like its name ([smart.py](../backend/app/music/smart.py) has the format).

- **Rules:** title, artist, album, album artist or genre *is*, *is not*,
  *contains* or *doesn't contain* some words (without case; an artist or
  genre is each name the tag splits into); year from–to; listened to at
  least N or at most M times, in the last D days or ever; not listened to
  in D days (never-played songs included); added in the last D days;
  rated at least N; a favourite or not. Songs match *all* or *any* of
  them; no rules is the whole library.
- **Order and limit:** random, most or least listened to, listened to
  last or longest ago, added last, highest rated, by year, album, artist
  or title; up to 1 to 5000 songs, or no limit.
- **Worked out on the server** each time, from the index, the history and
  the stars, and kept until one of those, the rules or the day changes. A
  random order stays the same all day.
- **In music apps:** read-only, like mixes. Their `changed` is the later of
  their last edit and their songs' last change, so apps fetch them again
  when what they hold changes. Their name and comment can be changed from
  an app; their songs can't (error 50).
- **In the web UI:** made and changed in a dialog that shows what the rules
  pick as they change; a smart playlist can be saved as a plain one, as it
  is now.

## Lyrics

- **Where from:** an `.lrc` file named after the song in its folder (case
  aside), then the song's tags: ID3 SYLT (synced) and USLT, Vorbis
  LYRICS, MP4 ©lyr, APEv2 Lyrics, WMA WM/Lyrics. Text with LRC times is
  synced; other text is plain lines.
- **Read when asked:** the tags' cost a couple of ranged reads, as a full
  cover does. Nothing is stored (the snapshot has a size limit); the last
  8 MB of results, "none" included, are kept in memory.
- **Shape:** OpenSubsonic's structured lyrics (`lang`, `synced`, `offset`,
  `line` with `start` in ms), for the web player and for apps alike.
- **Subsonic:** the `songLyrics` extension, `getLyricsBySongId`, and the
  older `getLyrics(artist, title)`, which looks in the first three songs
  that match and gives the words alone.
- **Web player:** a Lyrics tab beside the queue in Now playing; synced
  lines follow the song and seek when chosen.

## Your year

A page per calendar year (`/music/year/<year>`, from the Stats tab), in
the listener's time zone: listens, time, days with music, songs and
artists (and how many were new to you), the first song of the year, the
longest run of days in a row, the busiest day and month, the hour and
weekday you listen most, time per month and listens per hour, the top 100
songs (to play or save as a playlist), top artists, albums and genres,
each month's song, and the songs first heard that year. Totals count every
listen; the top lists only songs still in the library.

## Mixes

Namida's Home mixes, in Namida's order. Rules come from
`lib/ui/pages/home_page.dart` (`_fillListsOrThrow`) and
`lib/base/generator_base.dart`, with descriptions from
[docs.namida.app/pages/library](http://docs.namida.app/pages/library/).

How they are built:
- Built on the server, cached, and rebuilt when the Home page is refreshed,
  and at least once a day.
- Each mix is served to Subsonic as a read-only playlist whose `changed` time
  moves when the mix is rebuilt.
- Empty mixes move to the end, keeping their relative order.
- Songs no longer in the library are dropped.

Shared terms:
- **plays(range)**: counted plays of a song in a time range.
- **top ratio**: `LogScaledRatio(avg)` of a song's lifetime plays, where `avg`
  is the mean play count of the 20 most played songs. It gives about 0 for a
  barely played song and about 1 for one played as much as your top songs.
- **liked**: starred, or rated at least 3 of 5. Namida's rule is rating ≥ 60
  on a 0–100 scale.

| # | Mix | Selection |
|---|---|---|
| 1 | **Recommended**: what you're into lately, and what you played around this time last year | The union of four groups, shuffled: (a) Top Recents sorted by lifetime plays; (b) Top Recents songs that are starred; (c) the last 30 plays, sorted by plays in the last 14 days; (d) the 40 most played songs between this date −9 days and +9 days, one year ago. |
| 2 | **Supremacy** ("*Title* Supremacy"): the playing song and the songs you usually play with it | Only while a song is playing. That song first, then the songs most often heard near it: for each play of it, the 10 plays either side, counted. Plays of the seed under 2 h old are skipped. Length is the configured mix length (default 50, minimum 10). |
| 3 | **Top Recents**: most played of the last few days | Songs played in the last *N* days, sorted by plays in that range. *N* defaults to 3 and can be 1, 3, 6, … 60. |
| 4 | **Now Ago**: songs you usually play at this hour | Within ±120 min of the current time of day, on any day: at least 3 plays in total, at least 2 of them in the window, and at least ⅓ of the song's plays in it. Weighted random sample of 100, weight = plays in window × share. |
| 5 | **Lost Partners**: songs you used to play a lot but haven't heard in a long time, judged by how often you usually play each one | Empty if no history. Random sample of 100 from songs with at least 3 plays and top ratio ≥ 0.5. *Usual gap* = (last play − first play) / (plays − 1). Look back from now by 4 × usual gap, but at least 1 month and at most 12 months. The song qualifies if it was played at most once in that span. |
| 6 | **Underrated**: played only a few times and not heard in a while (or barely played ones if starred or rated high) | Random sample of 100, sorted by last play, oldest first. Excluded: never played, played in the last 14 days, top ratio ≥ 0.5, added in the last 7 days, and fewer than 3 plays unless liked. |
| 7 | **Discover**: never or barely played, except favourites and highly rated ones | Random sample of 100 from songs with at most 2 plays that are not liked. |
| 8 | **Favourites** | Random sample of 25 starred songs. |
| 9 | **Random Picks** | Random sample of 25 songs from the library. |

**Similar songs, which is not a Home mix.** Subsonic `getSimilarSongs2` and a
"More like this" menu item use Namida's fuller scorer
(`generators_controller.dart`). Each candidate song is scored:
- co-listened 3 (the Supremacy counts, on a log scale);
- same genre 3, same artist 2, same album artist 1;
- close year 1.5 × (1 − Δyears/8), for Δ < 8.

Then keep scores of at least 25 % of the best, at most 3 per album, and order
by `random^(1/score)`. Mood, BPM and key are left out: there is no data for
them.

## Web UI

- **Route:** `/d/:drive/music`, with tabs:
  - **Home:** mixes, recent listens, recent queues, top recent albums and
    artists, newly added.
  - Songs, Albums, Artists, Genres, Playlists, Queues, History, Stats.
- **Search:** by title, artist, album and genre, sortable by play count, last
  played and first listen.
- **The player:**
  - A `PlayerProvider` sits above the routes, as `UploadsProvider` does, so
    music keeps playing while you browse files.
  - Mini bar, expanding to Now Playing with the queue: play next, add to queue,
    drag to reorder.
  - A heart on the bar, in Now playing and on each queue row adds the song
    to favourites. Stars changed in the tab are shared by every view of the
    song, since queued songs are copies taken when queued.
  - Media Session (lock screen, media keys). Its artwork is always set, as
    a `data:` URL (a placeholder when the song has no cover): the OS
    notification can't always read a tab's `blob:` URLs, and without
    artwork it keeps showing the last picture it had, even another tab's.
  - The next two songs' starts are fetched ahead into the server's cache
    (about 30 s and 10 s), so skipping twice doesn't wait on Telegram.
  - Once a song plays, the server caches all of it, onto disk when there is
    a music cache (`TGDRIVE_MUSIC_CACHE_MB`), still encrypted; the seek bar
    shows how much is ready.
- **The viewer's audio preview** stays for one-off files. It gains "Play in
  music player" and "Add to queue".

## Subsonic API

- **Routes:** `/rest/<method>` and `/rest/<method>.view`, GET or POST, replying
  in JSON or XML through one serialiser. Version 1.16.1 plus OpenSubsonic
  extensions. The catch-all that serves `index.html` must leave `/rest` alone.
- **Signing in.** Each drive has its own Subsonic sign-ins, kept in
  `music_access`. Each one opens the drive by itself, even while the web UI is
  locked, as the WebDAV password does.
  - **API keys** (the main way):
    - Made in the drive's settings, with a name ("Namida on phone",
      "Feishin").
    - Revocable one at a time. One key per device is the intended use, so
      revoking is only needed when a device is lost.
    - Random like the WebDAV password (`crypto.wrap_with_access`), so checking
      one is a cheap unwrap with no Argon2. That matters because clients send
      credentials with *every* request, cover art and streams included.
    - None of them is your master password, drive password or WebDAV password.
      Revoking one key leaves every other way in alone.
    - **Showing a key again**, for example to set Namida up again after a
      reinstall:
      - The key is also kept sealed with the drive key (`key_enc`). A stolen
        database gives nothing: the key is needed to unwrap the drive key, and
        the drive key is needed to read the key.
      - It can only be shown while the drive is open in the web UI, and **only
        after your password is entered again** (the drive's password, or the
        master password for a drive without one). This goes through
        `LoginThrottle` like any other password check.
      - The aim: someone at an unlocked session can't copy a key, which would
        keep working after you lock everything.
      - This does not make token sign-in possible: the key can't be read while
        the drive is locked.
    - **Last use, for each key:** time, client address, and the app's name from
      Subsonic's `c=` parameter (for example `Namida`), plus the time and
      address of its first use. An app or address you don't recognise points
      to a copied key.
      - The addresses and app name are sealed with the drive key (`use_enc`),
        so someone holding the database can't read your IP addresses. Only the
        times are plain.
      - Sealing them is always possible: a Subsonic request has just opened
        the drive with the key, so the drive key is in hand.
      - Reading them back needs the drive open, so the key list in the web UI
        shows them only when the drive is unlocked.
      - Updated in memory on every request, and written to the database at most
        once every 10 minutes per key. Otherwise every cover and stream request
        would write to the database and start a snapshot.
  - **A password you choose** (optional, at most one per drive). For clients
    where typing a random key is awkward.
    - Checked with Argon2 once.
    - Then a session cache maps HMAC(server secret, credential) to the opened
      drive for the idle timeout, so later requests skip Argon2.
    - Failures go through the existing `LoginThrottle`.
  - **How a client sends a credential:**
    - OpenSubsonic `apiKey=<key>`. The user name is then ignored.
    - Legacy `u=<drive name>&p=<key or password>`, or `p=enc:<hex>`. **Namida
      uses this:** it has no apiKey support. Its default is token sign-in, so
      turn on its legacy (and encode) option.
  - **Token sign-in (`t` + `s`) is not supported.** Checking
    `md5(credential + salt)` means storing the credential so it can be read
    back. Anyone holding the database would then hold the drive key.
    Answer it with OpenSubsonic error 42 (sign-in method not supported).
  - HTTPS is required: legacy sign-in sends the key with every request.
- **First set of methods:**
  - Basics: `ping`, `getLicense`, `getOpenSubsonicExtensions`.
  - Browsing: `getMusicFolders`, `getIndexes`, `getMusicDirectory` (folder
    browsing over the drive tree), `getArtists`, `getArtist`, `getAlbum`,
    `getSong`, `getGenres`, `getSongsByGenre`.
  - Lists and search: `getAlbumList2` (random, newest, frequent, recent,
    starred, highest, byYear, byGenre, all from history), `getRandomSongs`,
    `search3`.
  - Playback: `stream` and `download` (Range supported), `getCoverArt` (the
    320 px thumbnail, or the embedded full-size cover when a larger size is
    asked for), `scrobble`, `getNowPlaying`.
  - Stars and ratings: `star`, `unstar`, `getStarred2`, `setRating`.
  - Playlists: the full set (`getPlaylists`, `getPlaylist`, `createPlaylist`,
    `updatePlaylist`, `deletePlaylist`). Mixes are also listed as read-only
    playlists ("Mix · On repeat"), so any client shows them.
  - Queue and related: `getPlayQueue`, `savePlayQueue`, `getSimilarSongs2`,
    `getTopSongs` (from history).
- **What Namida calls** (`lib/controller/music_web_server/subsonic_web_server.dart`):
  - `ping`, then `getOpenSubsonicExtensions`. It looks for `songLyrics`, and
    calls `getLyricsBySongId` when that is listed.
  - Indexing:
    - `getAlbumList(type=newest, size=400)`, paged until a page has fewer than
      400. Note: the old `getAlbumList`, not `getAlbumList2`, so answer both
      with the same albums.
    - Then `getAlbum` for each album, 10 at a time.
    - It never calls `search3`, `getIndexes` or `getArtists`, so the album list
      has to cover every song.
  - Covers: `getCoverArt(id)`. On error 70 it falls back to `getSong` and its
    `coverArt`.
  - Playlists: `getPlaylists`, then `getPlaylist` only when `changed` moves. So
    `changed` must update on every edit, and mixes need a new `changed` each
    day.
  - Playback:
    - `stream` and `download` as plain URLs.
    - `scrobble(submission=false)` on start and resume.
    - `scrobble(submission=true)` with `id` and `time` lists, which may batch
      several plays.
  - **Not called: `star`, `savePlayQueue`, `getPlayQueue`.** Favourites and
    queues made in Namida stay in Namida. Plays do reach tgdrive.
- **Compatibility, from Namida's issue tracker:**
  - Always send `size`: Namida dropped songs without it (#1419).
  - Send album artists: #1293.
  - Make playlists importable: #1125.
  - Report Now Playing: #973.
- **Also:** `getLyricsBySongId` and `getLyrics` (phase 6).
- **Not included:** users, podcasts, shares, jukebox, radio. No transcoding
  for now: `maxBitRate` is ignored and the original file is sent.
  Transcoding comes after the last phase (it needs ffmpeg in the image, about
  80 MB more).

## Importing a Namida backup

Formats as found in a real backup, `Namida Backup - <date> - auto.zip`: an
outer zip with one zip per directory inside.

| File | Format | Import as |
|---|---|---|
| `TEMPDIR_History.zip` → `<day>.json` | One file per day (days since 1970). JSON list, newest first, of `{dateAdded: ms, track: path, source?: "local"}` | `plays` (counted, `listened_ms` NULL, `client = "namida"`) |
| `TEMPDIR_Queues.zip` → `<ms>.json` | **Two formats.** Older: JSON `{source, homePageItem, date, isFav, tracks: [path]}`. Newer, binary: byte `0x01`, flags byte, u32 LE meta length, JSON meta `{source, homePageItem, date, isFav}`, u32 LE count, then per item a type byte, u32 LE length and a UTF-8 path | `queues` (source → `source`, `isFav` → `starred`) |
| `LOCAL_FILES/latest_queue.json` | Binary as above, flags `0x01` (layout to confirm) | the current queue |
| `LOCAL_FILES/favs.json` | `{name: "_FAVOURITES_", tracks: [{dateAdded, track, source}]}` | `stars` with `starred_at` |
| `TEMPDIR_Playlists.zip` → `<name>.json` | Same shape as favs. Order of playlists in `TEMPDIR_Playlists Metadata/custom_order.json` | `playlists` |
| `LOCAL_FILES/tracks.db` | SQLite, `tracks(key = path, value = JSON)`: title, originalArtist, originalAlbum, albumArtist, originalGenre, composer, durationMS, bitrate, trackNo, year, size, dateModified | match hints only |
| `LOCAL_FILES/listen_time_daily.db` | SQLite, `listen_time_daily(key = day, value = {"tr": seconds})` | `listen_days` |
| `LOCAL_FILES/total_listen.txt` | `{"tr": seconds}` | check total only |
| `LOCAL_FILES/tracks_stats.db` | `{lastPositionInMs, pms, moods, _mt}` per path | moods only, if ever used |
| `LOCAL_FILES/namida_settings.json` | `isTrackPlayedSecondsCount`, `isTrackPlayedPercentageCount`, `trackArtistsSeparators`, `trackGenresSeparators`, `indexMinDurationInSec`, `indexMinFileSizeInB` | library settings defaults |

The sample backup holds:
- **History:** 5,070 plays of 485 songs over 299 days (2025-04-25 to
  2026-11-27). Almost all paths are under one SD card root,
  `/storage/26A0-1213/`.
- **Queues:** 223 in the JSON format and 8 binary; the longest has 502 songs,
  the median 28.
- **Stars and playlists:** 228 favourites, 2 playlists.

YouTube files, video databases and the empty zips are ignored.

**Matching Namida paths to drive files:**
1. Strip the storage root (`/storage/<volume>/` or `/storage/emulated/0/`).
   Match the rest against drive paths under the library folders, with an
   optional extra prefix given at import time.
2. Otherwise, a unique file name match.
3. Otherwise, the same size and duration (from `tracks.db`), or the same
   title and artist.

Unmatched plays are kept with their path in `orphan_enc`. They are re-matched
when the library changes. The import shows a report (matched, ambiguous,
missing) before committing, and can be run again without duplicating
anything: plays are unique on (`drive_id`, `started_at`, track).

## Using Namida itself with tgdrive

Namida's README lists "Multi Library (Local/YT/Subsonic/Jellyfin/WebDAV/SMB)
& Offline Caching for Servers". So Namida on the phone can use tgdrive
directly, in two ways.

| | Namida → tgdrive WebDAV (works today) | Namida → tgdrive Subsonic (after that phase) |
|---|---|---|
| Library scan | Namida reads each file's tags itself. Each read is a `getFile` and a ranged download from Telegram. Seconds per song, so minutes for ~500 songs, longer for thousands. Rescans repeat it (#985) | The index answers instantly, no file reads. Seconds even for large libraries |
| Start of a song | ~1–2 s: `getFile`, then the first 64 KiB segments | Same |
| Seeking | Range requests: about the same as the start | Same |
| History | Stays inside Namida. tgdrive sees nothing | Namida sends its plays as scrobbles, so tgdrive keeps one history for every client. Favourites and queues made in Namida stay in Namida |
| Mixes, playlists | Namida's own | Namida's own, plus tgdrive's mixes and playlists as server playlists |
| Sign-in | The WebDAV password | An API key, with Namida's legacy sign-in turned on (it can't use apiKey, and token sign-in isn't supported) |
| Risks | Namida's WebDAV support is new, with several crash and indexing issues in its tracker | Namida's Subsonic support is also recent (see its issue tracker) |

Notes for both:

- **Where the time goes.** Bitrate is not a problem: 320 kbps MP3 is
  40 KB/s, and FLAC is about 1 MB/s. Telegram usually delivers several MB/s to
  the server. The slow parts are the round trips per song, and the link from
  the server to the phone when away from home. Namida's offline cache makes
  repeat plays local.
- **Format 1 chunks** have to be fetched whole (16 MiB) before any byte is
  sent. Run the reformat job first so every chunk is format 2.
- **The timings above are estimates**, not measurements. Measure them on the
  running instance before relying on them.
- **Existing Namida history** is keyed by local path. Songs that now come from
  a server have different paths, so Namida's old history will not attach to
  them on its own.

**Alternative: copy the files to the phone** with rclone or FolderSync over
WebDAV, and keep Namida on local files. Full speed, works offline, and history
keeps working. Costs phone storage, and tgdrive's history and mixes see none
of it.

## Phases

1. **Library and player (built).** As built, it differs from the plan in a
   few ways:
   - The queue was saved in the browser only (`localStorage`); phase 3
     moved it to the server.
   - Tags are read on the server only when asked (the setup dialog's
     checkbox, or the banner on the music page), never by itself: it fetches
     from Telegram.
   - The index is rebuilt whole when anything in the tree changes, not
     updated in place. That is fast enough for tens of thousands of songs;
     updating it in place can come if it isn't.
   - Artist and genre separators default to `;` plus "feat." and "ft."
     forms, and `;`, `,` and `/` for genres. Namida's own come with its
     import in phase 5.

   What the phase covers: `music_library` settings, the index, the
   server-side tag job, `/music` endpoints, the Music page with search, and
   the player that keeps playing, with a queue and Media Session.
2. **History (built).** As built:
   - The listen rule is whichever comes first of `listen_seconds` and
     `listen_percent`, both in the library settings.
   - The player reports a play every 30 s and on pause, skip, end and page
     close; plays under 5 s heard aren't sent at all.
   - `source` keeps only the kind ("album", "search"), not the name.
   - The History tab has the year's calendar and listens by day, newest or
     oldest first; the Stats tab has 7 days, 30 days, a year, all time and
     chosen dates. Songs sort by most played, last played and first played.
   - Music writes ask for a snapshot within 15 min
     (`TGDRIVE_MUSIC_BACKUP_DEBOUNCE_SECONDS`); any other change brings it
     forward, and shutdown still takes one.
   - "Your year" stays in phase 6. History on the Home page waits for
     phase 5.
3. **Stars, ratings, playlists, queues (built).** As built:
   - Stars (`stars`) and ratings (`ratings`) are ids and times only, for
     songs, albums and artists. A star outlives its song leaving the
     library and shows again when it comes back; lists leave out what
     isn't in the library. Every song in the API carries `starred` and
     `rating`. "Liked" (for the mixes later) is starred or rated 3+.
   - Favourites are a fixed first tile in the Playlists tab, not a
     playlist row.
   - Playlists hold at most 5000 songs. A song that leaves the library
     stays in its playlists (counted as `missing`) and keeps its place
     through edits; deleting the file takes it out. Moving, removing and
     reordering send the whole order (`PUT .../songs`). `updated_at`
     moves on every edit, but not when a file is deleted.
   - M3U import matches each entry by the longest run of path names that
     matches from the file name up, then by the same name with another
     extension; ties are left out and listed as ambiguous, as are entries
     nothing matched. It reads the file in the browser and sends its text.
   - Queues follow Namida's rule on the server (`POST /queues` starts or
     replaces; `PATCH` edits). The player sends changes 2 s after they
     stop, and where it is on pause, every 30 s and on page close
     (`keepalive`). The browser's copy (`localStorage`) still restores at
     once; on load, and when a drive's music page opens while nothing
     plays, the server's copy wins if another device changed it since
     (`revision`), unless this browser has a queue it hasn't sent yet.
   - A queue that mixes drives (songs added from another drive's page)
     stays in the browser only: a queue belongs to one drive.
   - Repeat stays per browser.
4. **Subsonic API (built).** A thin layer over 1–3, in
   `music/subsonic.py` (routes) and `music/access.py` (sign-ins). As built:
   - Keys and the password are managed under **Music apps** in a drive's
     menu on the drives page (shown while the drive is open). Making a key,
     showing it again and setting the password ask for the drive's password
     (or the master password); revoking and removing don't.
   - A key reads `ts` + an 8-character row id + a 32-character secret
     (base32, lower case), so the server knows which row to try: one HKDF
     and one AES-GCM open per request, nothing searched. A `p=` that has
     this shape is tried as a key of the drive `u` names; anything else as
     the password.
   - `apiKey` with `p` is error 43; `apiKey` with `u` is fine (`u` is
     ignored). Wrong sign-ins go through `LoginThrottle` per address.
   - Last use is written on a sign-in's first request after a start, then
     at most every 10 min, and at shutdown.
   - Methods: everything in the first set above, plus `search2`,
     `getStarred`, `getSimilarSongs`, `getUser` (one fixed user, the drive's
     name), `getScanStatus`/`startScan` (says what there is; reads nothing),
     and empty `getArtistInfo(2)`/`getAlbumInfo(2)` so apps show no error.
     Unknown methods are error 0.
   - `getMusicDirectory` also takes an album id (its songs) or an artist id
     (their albums), for apps that browse folders with ids from
     `getAlbumList`. Folders with no songs in or below them are left out.
   - `stream` and `download` serve only songs of the library, not other
     files of the drive. `stream` starts caching the whole song, as the web
     player does.
   - `getCoverArt` with no `size`, or one up to 320, is the thumbnail
     (WebP); a larger `size` reads the cover inside the song (two ranged
     reads, the last 32 MB of them kept in memory), falling back to the
     thumbnail. Ids: a song, `al-`, `ar-`, or `pl-<playlist>`.
   - `scrobble` with `submission=true` records a counted play with the
     time heard unknown, credits the song's length to its day (by the
     server's time zone: apps don't send theirs), and is idempotent on
     (song, time), so a retried scrobble adds nothing. `source` is `app`,
     `client` the app's `c=`. `submission=false` and the web player's
     reports feed `getNowPlaying`.
   - `savePlayQueue` is `Queues.start` with `source=app` and the app's name
     as the label: the same app saving again updates its queue while it is
     the current one. `getPlayQueue` is the current queue, whoever saved it.
   - Empty lists are sent as `[]` in JSON, not left out.
   - Not yet tried against Namida, Symfonium or Feishin themselves: only
     the API's own tests.
5. **Namida import and mixes (built).** As built:
   - The import (`music/namida.py`, `POST .../music/import/namida`, the
     zip as the body) runs twice from the dialog: first without `commit`,
     a report of what would come in (listens and songs matched, and how;
     paths matched by none or by several; queues, favourites, playlists,
     listening time, the settings that would change), then with it. A
     prefix (folders the drive has above Namida's paths) can be given and
     checked again. The backup is read in memory, up to 512 MB.
   - Matching: the path without its storage root as the end of exactly
     one song's drive path, else a unique file name, else a unique size
     and length (from `tracks.db`), or title and artist. A path that
     matches several songs equally well is left unmatched, as ambiguous.
   - Plays are counted listens (`source` `import`, `client` `namida`),
     time heard unknown; their ids come from the drive, time and path, so
     importing again adds nothing. Unmatched ones keep their path, sealed
     in `orphan_enc`, show in History by Namida's title, and are matched
     again whenever the library's index is rebuilt (checked when the Home
     page loads).
   - Namida's daily time goes to `listen_days.imported`, replaced on each
     import. The sample backup keeps it for only 41 of its 299 days of
     history (221,540 s of 1,193,360 in all); the report says so.
   - Queues: each with songs in the library, used when it was made, so
     Namida's newest only becomes the current queue if nothing has played
     in tgdrive since. Only those the pruning keeps are imported (starred
     ones, and the newest 200 unstarred with the drive's own), so a second
     import finds none new. `latest_queue.json` is merged into the newest
     saved queue when they hold the same songs (they did in the sample),
     with where it was (`lastPlayedIndex` in
     `namida_settings_extra.json`) and the unshuffled order.
   - Favourites keep when they were starred. Playlists get "Imported from
     Namida" as their comment; one imported before is left as it is, and
     one with no songs in the library is left out. Namida's playlist order
     (`custom_order.json`) isn't kept: tgdrive lists playlists by last
     change.
   - Settings (optional, on by default): artist and genre separators,
     Namida's separator blacklist as `artist_keep`, the listen rule, and
     the minimum length and size. Applied before matching, since the
     minimums change which songs are in the library.
   - Mixes (`music/mixes.py`): the nine, as in [Mixes](#mixes). They are
     made on the server and kept in memory until the Home page's refresh
     button, the listener's day changing, the import, or a change to the
     two mix settings (`top_recents_days`, default 3, and `mix_length`,
     default 50, in the library settings). "Top ratio" is
     `log(1 + plays) / log(1 + average)`, capped at 1; Namida's
     `LogScaledRatio` couldn't be checked against its code. Now Ago uses the
     listener's time zone (the web UI sends it; for Subsonic, the
     server's). Supremacy is made from the song the asking player plays,
     else the one any player of the drive played last.
   - The Home tab (now the first) has the mixes, the last songs listened
     to, the last queues, the top albums and artists of the last 30 days,
     and albums added last; with no history, a hint to import from Namida.
     A mix opens as a page of its own (`/music/mixes/<id>`).
   - Subsonic: the mixes with songs in them follow the playlists in
     `getPlaylists`, read-only, named "Mix · Recommended", `changed` being
     when they were made; changing or deleting one is error 50. Similar
     songs (`getSimilarSongs`, and "Play similar songs" in a song's menu
     in the web UI) use the scorer above.
6. **Smart playlists, lyrics, Your year (built).** As described in
   [Smart playlists](#smart-playlists), [Lyrics](#lyrics) and
   [Your year](#your-year). As built:
   - Rules are checked on the server (`smart.check`) and kept with only
     the keys each uses. `POST .../playlists/preview` tries rules without
     saving them. Adding, moving or removing songs of a smart playlist is
     refused (400 in the web API, error 50 in Subsonic), and
     "Add to playlist" leaves them out.
   - A smart playlist's songs are kept per playlist in memory; "when they
     last changed" starts again at a restart, so apps fetch them once more
     then.
   - Lyrics aren't saved anywhere: a restart reads them again from
     Telegram when asked. A Telegram failure isn't kept as "no lyrics".
   - Your year takes the listener's offset now for the whole year, so a
     summer-time change can move a listen near midnight by a day.
   - Not tried against real apps' lyrics views yet: only the API's tests.
7. **After that:** optional ffmpeg transcoding.

Each phase adds tests in `backend/tests/` and updates `docs/`.

## Decisions

- **Mixes:** Namida's nine Home mixes, as above. "Lost Partners" is its own
  mix, not Lost memories.
- **Subsonic sign-in:** per-drive API keys, plus an optional password you
  choose. Accepted as `apiKey` or as legacy `p=`. No token sign-in.
- **Transcoding:** not by default. It comes after the last phase.
- **`plays`:** plain ids and times.

## To check while building

- Whether Namida counts a listen at N seconds *or* P %, or only when both are
  met. Built as "or"; check against `startCounterToAListen` in its
  `basic_audio_handler` package once found, and match it.
- ~~The layout of `latest_queue.json`~~: the binary queue format with
  flags `0x01`, which adds a u32 before each path: the song's place in the
  unshuffled order (a permutation of 0..n−1). It has no details (meta
  length 0).
- Namida's `LogScaledRatio`, to match the top ratio exactly.
- The exact URL paths the `opensubsonic_api` package uses for `getAlbumList`
  and `getPlaylist`. Both `/rest/<method>` and `/rest/<method>.view` are
  answered, so either works.
- Phase 4 against the real apps: Namida (legacy sign-in with the encode
  option, `getAlbumList` paging, scrobbles), Symfonium (sync through
  `search3` with an empty query), Feishin (API key).
