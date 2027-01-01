# tgdrive

**Self-hosted, encrypted cloud drive that stores your files in a private Telegram channel.**

Files are split into chunks, encrypted on your server, and uploaded to a
Telegram channel that only you control. You get a web UI to browse, upload,
preview and search them, all behind one master password. Each drive can also
have a password of its own.

![A folder of photos in tgdrive](docs/screenshots/photos-grid.webp)

- End-to-end encrypted: Telegram only ever sees encrypted chunks
- Web UI with folders (upload whole folders), uploads that resume after a dropped connection, files downloaded by the server from pasted links, curl commands and torrents (magnet links or .torrent files, not seeded), search, thumbnails for images, videos, comics, PDFs and audio (cover art), a full-window viewer (images, video including MPEG-TS, with a choice of audio and subtitle tracks, audio, PDF, text, zip contents, CBZ comics read a page at a time), range downloads (video seeking), and folders or several files downloaded as one zip
- A music library per drive: songs from the folders you choose, sorted into albums, artists and genres from their own tags (read on the server, covers included), with a player that keeps playing while you browse, a queue that carries on across devices, shuffle and repeat, favourites, ratings, playlists (with M3U import and export) and smart playlists made from rules (a genre, years, how often and how lately you listened…), lyrics (synced from an .lrc file or the song's tags), past queues, a listening history with a year's calendar and stats (most played songs, albums, artists and genres, time listened per day), Your year, and mixes made from what you listen to (Recommended, Top Recents, Lost Partners, Discover and more, in the style of Namida)
- Bring your listening history, queues, favourites and playlists over from a Namida backup
- Several drives, each optionally protected by its own password
- Mount any drive as a network drive over WebDAV (Windows, macOS, Linux, rclone)
- Play a drive's music in phone and desktop music apps (Namida, Symfonium, Feishin…) through a Subsonic-compatible API, with one listening history, one set of favourites and the same playlists everywhere
- Recovery keys for every password
- The database is backed up to the channel automatically, so a lost server is not a lost drive
- One Docker container; a CLI and an HTTP API are included

## Screenshots

All names, files and pictures below are made-up sample data.

| | |
|---|---|
| ![Drives page](docs/screenshots/drives.webp) | ![Unlocking a drive with its own password](docs/screenshots/unlock-drive.webp) |
| **Several drives.** Each opens with the master password or a password of its own. | **Per-drive passwords.** A drive with its own password stays locked until you enter it. |
| ![Image viewer with details and thumbnail strip](docs/screenshots/image-viewer.webp) | ![Video thumbnails](docs/screenshots/films-grid.webp) |
| **Viewer.** Step through a folder with the thumbnail strip, with camera and date taken in the details panel. | **Thumbnails.** Made for images, videos, comics, PDFs and audio cover art. |
| ![Video playing with subtitles](docs/screenshots/video-player.webp) | ![Choosing a subtitle track](docs/screenshots/video-tracks.webp) |
| **Video streaming.** Plays straight from Telegram, MKV and MPEG-TS included, with seeking. | **Tracks.** Choose between embedded audio and subtitle tracks, or a `.srt` file beside the video. |
| ![Music player with cover art](docs/screenshots/music-player.webp) | ![Reading a CBZ comic](docs/screenshots/comic-reader.webp) |
| **Music.** Cover art and song details read from the file's tags. | **Comics.** CBZ files are read a page at a time, without downloading the whole file. |
| ![Zip contents](docs/screenshots/zip-viewer.webp) | ![Searching a drive](docs/screenshots/search.webp) |
| **Zip files.** Browse a zip's contents and open the files inside. | **Search.** Find names in a folder or the whole drive (`/`). |

There is a light theme as well (Settings → Appearance), though the app is mainly used, and tuned, in dark mode:

| | |
|---|---|
| ![Drives page in light mode](docs/screenshots/drives-light.webp) | ![A photo folder in light mode](docs/screenshots/photos-grid-light.webp) |

---

## Contents

- [Screenshots](#screenshots)
- [Quick start (Docker)](#quick-start-docker)
- [Step 1: Set up Telegram](#step-1-set-up-telegram)
- [Step 2: Configure and start](#step-2-configure-and-start)
- [Step 3: First login](#step-3-first-login)
- [Changing the host and port](#changing-the-host-and-port)
- [Accessing it from other devices](#accessing-it-from-other-devices)
- [Mounting a drive (WebDAV)](#mounting-a-drive-webdav)
- [Music apps (Subsonic)](#music-apps-subsonic)
- [Starting and stopping](#starting-and-stopping)
- [What you must not lose](#what-you-must-not-lose)
- [Updating](#updating)
- [Command-line interface](#command-line-interface)
- [Running without Docker](#running-without-docker)
- [Settings](#settings)
- [How it works](#how-it-works)
- [HTTP API](#http-api)
- [Development and tests](#development-and-tests)

---

## Quick start (Docker)

You need [Docker](https://docs.docker.com/get-docker/) with Docker Compose,
and a Telegram account.

```bash
git clone https://github.com/<your-user>/tgdrive.git
cd tgdrive
cp backend/.env.example backend/.env    # then fill in TG_BOT_TOKEN and TG_CHAT_ID (see below)
docker compose up -d --build
```

Open **http://localhost:8000** and set your master password.

The steps below explain each part.

## Step 1: Set up Telegram

tgdrive needs a bot and a private channel where the bot can post.

1. **Create a bot.** In Telegram, open [@BotFather](https://t.me/BotFather),
   send `/newbot` and follow the prompts. Copy the **token** it gives you
   (it looks like `123456789:AAH...`).
2. **Create a private channel.** Any name works. Keep it private.
3. **Add the bot as an admin** of the channel with these rights:
   - Post messages
   - Edit messages (needed to pin the database backup)
   - Delete messages
4. **Find the channel ID.** It is a negative number like `-1001234567890`.
   One way to get it:
   - Post any message in the channel.
   - Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser.
   - Look for `"chat":{"id":-100...` in the `channel_post` entry.

   Alternatively, open the channel in [Telegram Web](https://web.telegram.org/a/):
   the URL ends in `#-1234567890`; put `-100` in front of the digits
   (`-1001234567890`).

## Step 2: Configure and start

Copy the example settings and fill in the two required values:

```bash
cp backend/.env.example backend/.env
```

```ini
# backend/.env
TG_BOT_TOKEN=123456789:AAH...
TG_CHAT_ID=-1001234567890
```

Everything else is optional; see [Settings](#settings). Two worth
considering now:

- `TGDRIVE_BACKUP_PASSPHRASE`: encrypts the database backup in the channel
  so drive names, sizes and dates are hidden too. If you set it, store it
  safely: you need it to restore.
- `TGDRIVE_ADMIN_PASSWORD`: required for first-time setup in the web UI.
  Set it if anyone other than you can reach the server before you finish setup.

Then build and start:

```bash
docker compose up -d --build
docker compose logs -f        # Ctrl+C to stop following the logs
```

## Step 3: First login

1. Open **http://localhost:8000**.
2. Choose a **master password**.
3. tgdrive shows a **recovery key once**. Save it in a password manager now.
   If you forget the master password and lose this key, every drive is gone.
4. Create a drive. Give it its own password if you want an extra lock;
   that also shows a recovery key once.
5. Upload files or whole folders by dragging them into the window.

Restarting the server locks everything; you just enter the master password again.

## Changing the host and port

By default tgdrive is published on `127.0.0.1:8000`, so only the machine
running it can open it. Set these two variables to change that:

| Variable | Default | Meaning |
|---|---|---|
| `TGDRIVE_HOST` | `127.0.0.1` | Host address to listen on. `0.0.0.0` means all network interfaces |
| `TGDRIVE_PORT` | `8000` | Port on your machine |

Put them in a `.env` file **in the repository root** (copy [.env.example](.env.example)), next to
[compose.yaml](compose.yaml). This is a different file from `backend/.env`:
Compose reads the root `.env` to fill in `compose.yaml`, while `backend/.env`
holds the app's settings.

```ini
# .env (repository root)
TGDRIVE_PORT=9000
```

Then apply the change; Compose recreates the container:

```bash
docker compose up -d
```

tgdrive is now at http://localhost:9000.

You can also set them for a single run without a file:

```bash
TGDRIVE_PORT=9000 docker compose up -d
```

Inside the container the server always listens on port 8000; these
variables only change which host address and port it is published on.

If you use plain `docker run` instead of Compose, set them in `-p`:

```bash
docker run -d -p 127.0.0.1:9000:8000 --env-file backend/.env \
  -v ./backend/data:/data tgdrive:latest
```

## Accessing it from other devices

To reach tgdrive from your phone or other computers:

- **Recommended:** put a reverse proxy with HTTPS in front (Caddy, nginx,
  Traefik, or a Cloudflare/Tailscale tunnel), then set in `backend/.env`:

  ```ini
  TGDRIVE_COOKIE_SECURE=true
  ```

  and uncomment `FORWARDED_ALLOW_IPS` in [compose.yaml](compose.yaml) so
  password-guessing protection sees real client IPs. If the proxy runs on
  the same machine, keep `TGDRIVE_HOST` at `127.0.0.1`.

- **Trusted home network only:** set `TGDRIVE_HOST=0.0.0.0` in the root
  `.env` to listen on all interfaces over plain HTTP, then open
  `http://<server-ip>:8000`. Your passwords then travel unencrypted over the
  network, so don't do this on networks you don't trust.

## Mounting a drive (WebDAV)

Any drive can be opened as a network drive, so files can be copied in and
out with your file manager or synced with tools like rclone.

1. In the drive's **Settings** (in the sidebar), turn on **WebDAV access** (or
   run `python -m app.cli webdav DRIVE on`).
2. Confirm with the drive's password (the master password for a drive
   without one) and choose whether it is read-only.
3. tgdrive shows an address such as `https://drive.example.com/dav/Photos/`
   and a generated password, **once**. Any user name works.

| Client | How to connect |
|---|---|
| Windows | File Explorer → This PC → *Map network drive* → the address. Windows only sends passwords to WebDAV over HTTPS. |
| macOS | Finder → Go → *Connect to Server* → the address |
| Linux (GNOME, KDE) | *Other Locations* → `davs://drive.example.com/dav/Photos/` (`dav://` for plain HTTP) |
| rclone | `rclone config` → type `webdav`, vendor `other`, the address, any user, the password |

Things to know:

- **The WebDAV password opens that drive by itself**, without the master
  password, and keeps working while tgdrive is locked or after a restart.
  That's what lets a mounted drive stay mounted. Treat it like a key to
  that one drive. Turning WebDAV off, or making a new password, stops the
  old one at once.
- **Use HTTPS.** WebDAV clients send the password with every request; over
  plain HTTP anyone on the network can read it.
- Uploads over WebDAV go straight to Telegram, one request per file, and
  don't join the web UI's shared upload line. Copying a folder within the
  drive re-uploads every file in it, since each file has its own key.
- Behind a reverse proxy, pass the WebDAV methods through and don't limit
  or buffer request bodies (for nginx: `client_max_body_size 0;` and
  `proxy_request_buffering off;`).

## Music apps (Subsonic)

A drive with a music library can be played in music apps that speak
Subsonic or OpenSubsonic: Namida, Symfonium, Feishin, DSub, Tempo and
others. Their plays go into the drive's listening history, and stars,
ratings, playlists and the play queue are the same ones the web player
uses.

1. Set up the drive's music library in the web UI first (its **Music** page).
2. In the drive's **Settings**, open **Music apps**, then **New key**. Name it after the app and device, and confirm
   with the drive's password (the master password for a drive without one).
3. In the app, add a Subsonic server: the address is tgdrive's own (for
   example `https://drive.example.com`). Apps that take an API key need only
   the key. Apps that ask for a user name and password: the drive's name,
   and the key as the password.

Things to know:

- **Token sign-in isn't supported.** Apps that offer it (Namida does, by
  default) must use legacy sign-in instead; in Namida, turn on legacy
  sign-in and its option to encode the password.
- **A key opens that drive's music by itself**, while tgdrive is locked or
  after a restart, like the WebDAV password. Make one per device, and revoke
  it from the same dialog if a device is lost; the others keep working. The
  dialog shows when each key was last used, by which app and from where.
- A key can be shown again (to set an app up after reinstalling it), after
  entering your password again.
- Instead of a key, you can set a password for music apps (user name: the
  drive's name), for apps where typing a key is awkward. Don't reuse your
  master or drive password.
- **Use HTTPS.** Apps send the key with every request.
- Files are sent as they are, never transcoded.
- Mixes from the web UI's Home page show up as read-only playlists ("Mix ·
  Recommended" and so on), and so do smart playlists: their songs come from
  their rules, which are changed in the web UI.
- Lyrics are there for apps that ask for them (OpenSubsonic's song lyrics):
  from an `.lrc` file with the song's name in its folder, or from the
  song's tags.

### Coming from Namida

A Namida backup brings its listening history, queues, favourites,
playlists, daily listening time and, if you like, its settings into a
drive's music library. Make a backup in Namida, then on the **Music** page
choose **Import a Namida backup** (on Home, or in the library settings).
Namida knows songs by where they were on the phone, so each is matched to
a song in the drive by its path, else its file name, else its size and
length; you see how many matched, and which didn't, before anything is
imported. Listens of songs not found are kept, and join their songs once
those are in the library. Importing the same backup again adds nothing
twice.

## Starting and stopping

```bash
docker compose up -d       # start, or apply changes to compose.yaml / .env files
docker compose stop        # stop; `docker compose start` brings it back
docker compose down        # stop and remove the container
docker compose logs -f     # follow the logs
```

Your data is kept in all cases: the database is in `backend/data/` and your
files are in Telegram. Running `docker compose up -d` again leaves a running
container alone unless its configuration or image changed; if it did, the
container is recreated. Any stop or restart locks all drives, so you enter
the master password again. On stop, the server uploads a last database
backup to the channel.

## What you must not lose

| Thing | Where it lives | If lost |
|---|---|---|
| Master password | Your head / password manager | Use the master recovery key ("Forgot the master password?" in the UI) |
| Master recovery key | Shown once at setup | Fine while you still know the master password. With neither, **every drive is gone** |
| Drive password (if the drive has one) | Your head / password manager | Use that drive's recovery key |
| Drive recovery key | Shown once when a drive gets a password | Fine while you still know the drive password. With neither, that drive is gone |
| The Telegram channel | Your Telegram account | **Everything is gone**; there is no second copy of your files |
| `TGDRIVE_BACKUP_PASSPHRASE` (if set) | `backend/.env` | Needed to restore the database from the channel |
| `TG_BOT_TOKEN` | `backend/.env` | Create a new bot and add it to the channel; files are still readable |
| Database | `backend/data/`, plus a backup pinned in the channel | Rebuilt automatically from the channel backup |
| Thumbnail cache | `tgdrive-cache` Docker volume | Nothing; thumbnails come back from the channel (any made in the last minute or so are made again when the file is opened) |

### Moving to a new server

Your files and the database backup are in the channel, so you only need to
bring `backend/.env`:

1. Clone the repository on the new machine and copy `backend/.env` over.
2. Run `docker compose up -d --build` with an empty `backend/data/` folder.
3. tgdrive restores the database from the channel on first start. Log in with
   your existing master password.

Don't run two servers against the same channel at the same time. To move
between two machines (say, a home server and Colab), stop one cleanly
before starting the other: it stores a final snapshot as it stops. When a
server starts with a database already there and finds a newer snapshot in
the channel, it loads that one, provided its own database has no change
that isn't in a snapshot.

If it does have such changes, or the two run at once, the one with the
older database won't replace the other's snapshot. It logs a `SNAPSHOT
CONFLICT`, the web UI shows a "Not backed up" banner, and its changes stay
in its own database. Stop it, then either take the newer snapshot
(`python -m app.cli restore --overwrite`) or, if this server's database is
the one to keep, replace it (`python -m app.cli backup --force`).

## Updating

```bash
git pull
docker compose up -d --build
```

Your data in `backend/data/` and the channel is kept.

## Command-line interface

The CLI runs inside the container:

```bash
docker compose exec tgdrive python -m app.cli drives
```

It asks for the master password, or reads it from `TGDRIVE_MASTER_PASSWORD`.

| Command | What it does |
|---|---|
| `init` | Set the master password (prints its recovery key once) |
| `drives` | List drives |
| `create-drive NAME [--no-password]` | Create a drive, with or without its own password |
| `rename-drive DRIVE NEW_NAME` | Rename a drive (its keys and files are unchanged) |
| `rm-drive DRIVE` | Delete a drive and all its files |
| `webdav DRIVE [status\|on\|off] [--read-only]` | Show WebDAV access, turn it on (prints a new password once) or off |
| `put DRIVE FILE [--as NAME]` | Upload a file, optionally under another name |
| `ls DRIVE` | List files |
| `get DRIVE NAME OUT` | Download a file |
| `rm DRIVE NAME` | Delete a file |
| `change-master-password` | Change the master password |
| `reset-master-password` | Set a new master password using the recovery key |
| `drive-password DRIVE [--remove]` | Add, change or remove a drive's password |
| `reset-password DRIVE` | Set a new drive password using its recovery key |
| `backup [--force]` | Upload a database backup to the channel now. `--force` replaces one another server stored |
| `restore [--overwrite]` | Rebuild the database from the channel backup |

## Running without Docker

Requires Python 3.12+ and Node.js 22+.

```bash
# Web UI
cd frontend
npm ci
npm run build                 # outputs frontend/dist

# Server
cd ../backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # fill in TG_BOT_TOKEN and TG_CHAT_ID
TGDRIVE_STATIC_DIR=../frontend/dist \
  uvicorn app.server:app --host 127.0.0.1 --port 8000
```

Use `--port` to pick a different port. Keep it to one worker: unlocked keys
and sessions live in that one process.

Don't run Docker and a local server against the same database at once.

## Settings

All settings go in `backend/.env` (see [backend/.env.example](backend/.env.example)).

| Variable | Default | Meaning |
|---|---|---|
| `TG_BOT_TOKEN` | — | **Required.** Bot token from @BotFather |
| `TG_CHAT_ID` | — | **Required.** Channel ID, like `-1001234567890` |
| `TGDRIVE_BACKUP_PASSPHRASE` | unset | Encrypts the database backup in the channel. Needed to restore it |
| `TGDRIVE_ADMIN_PASSWORD` | unset | If set, required for first-time setup in the web UI |
| `TGDRIVE_COOKIE_SECURE` | `false` | Set to `true` when serving over HTTPS |
| `TGDRIVE_SESSION_IDLE_MINUTES` | `30` | Lock everything after this many minutes with nobody using it; `0` never does. A tab left open doesn't count as use; playing music and uploading do |
| `TGDRIVE_THUMB_CACHE_MB` | `512` | Size limit of the local thumbnail cache; `0` for no limit. Thumbnails are also kept in the channel, so evicted ones come back |
| `TGDRIVE_MUSIC_CACHE_MB` | `2048` | Songs played are kept on disk in `TGDRIVE_CACHE_DIR/music`, still encrypted as they are in Telegram, so replaying or seeking needs no download. A hard limit: the least recently played go first. `0` turns it off |
| `TGDRIVE_CHUNK_CACHE_MB` | `128` | Chunks read whole kept in memory, still encrypted, so many small range reads of one chunk fetch it from Telegram once; `0` turns it off. Less than 128 can make **Make thumbnails** fetch some chunks twice |
| `TGDRIVE_BACKUP_DEBOUNCE_SECONDS` | `300` | Delay between a change and its backup. Lower loses less if the server's disk is lost, but sends the whole database more often |
| `TGDRIVE_VECTOR_BACKUP_DEBOUNCE_SECONDS` | `1800` | The same for what photos are searched by, which is big, is backed up apart and can be made again. Not sent on shutdown: the wait goes on after a restart |
| `TGDRIVE_MUSIC_BACKUP_DEBOUNCE_SECONDS` | `900` | The same for listening history, favourites, playlists and queues, which needn't be saved after every song (any other change, and shutdown, still save it sooner) |
| `TGDRIVE_CHUNK_SIZE` | `16777216` | Chunk size in bytes (16 MB) |
| `TGDRIVE_PACK_SMALL_FILES` | `true` | Small files share Telegram messages, so many of them upload far faster under Telegram's limit of about 20 messages a minute. `false` sends one message per file |
| `TGDRIVE_PACK_MAX_FILE_MB` | `4` | Files up to this size are packed (at most the chunk size) |
| `TGDRIVE_PACK_WAIT_SECONDS` | `5` | How long a pack that isn't full waits for more files before it is sent |
| `TGDRIVE_THUMB_PACK_WAIT_SECONDS` | `60` | The same for thumbnails, which go to the channel in packs of their own |
| `TGDRIVE_REFORMAT_ON_READ` | `true` | Files uploaded before chunks were sealed in segments are rewritten in the new format, chunk by chunk, as they are read. Costs one upload per chunk read; `false` leaves them until you choose **Storage format** in a drive's settings |
| `TGDRIVE_FFMPEG` | `auto` | Video previews (the frames shown when scrubbing a video's tile or seek bar) made on the server with ffmpeg, for any video, including those browsers can't play (HEVC, AVI, MPEG-TS...). `auto` turns it on when `ffmpeg` and `ffprobe` are installed. In Docker, set `TGDRIVE_FFMPEG=true` in the `.env` next to `compose.yaml` and rebuild, which puts ffmpeg in the image (a few hundred MB larger) |
| `TGDRIVE_FFMPEG_AFTER_UPLOAD` | `true` | With server previews on, a new video that has no preview two minutes after its upload (no browser could make one, or it came over WebDAV; a browser still working on one is waited for) gets one from the server. One from a torrent, or a link downloaded to disk, gets its previews at once from the downloaded file, which is deleted afterwards. One streamed from a link straight to Telegram, or whose old chunks are being rewritten, gets them as it passes, without being downloaded again (MP4, MOV, MKV, WebM, AVI) |
| `TGDRIVE_VISION` | `auto` | Searching photos and videos by what is in them, like "dog on a beach", and finding the people in them, with models that run on this server. `auto` allows it when `backend/requirements-search.txt` is installed (about 150 MB). In Docker, set `TGDRIVE_VISION=true` in the `.env` next to `compose.yaml` and rebuild (`TGDRIVE_OPENCV=true` there too, or `pip install opencv-python-headless`: similar photos are then compared by their pixels, not only listed as looking alike; 165 MB more). It then does nothing until it is turned on for a drive in **Gallery**, where the model is chosen and downloaded (325 or 581 MB; for people 39 MB). The models' runtime reports its use to Microsoft unless told not to; tgdrive tells it not to |
| `TGDRIVE_MODEL_DIR` | `$TGDRIVE_CACHE_DIR/models` | Where its models are kept. They can be downloaded again from the web UI |
| `TGDRIVE_VISION_THREADS` | `0` | CPU threads the model may use; `0` is half of them |
| `TGDRIVE_DOWNLOAD_DIR` | `$TGDRIVE_CACHE_DIR/downloads` | Big files fetched from links download here at full speed while they are stored in Telegram, so a link that expires soon is needed for less time. Needs the file's size free; deleted once stored (a video, once its previews are made) |
| `TGDRIVE_TRASH_DAYS` | `30` | Deleted files and folders go to the drive's trash first; after this many days there they are deleted for good. `0` keeps them until the trash is emptied. Hold Shift to delete permanently instead |
| `TG_PARALLEL_SENDS` | `3` | Uploads to Telegram at once, across everything: browsers, link downloads, torrents, thumbnails. A freed slot goes to the snapshot first, then uploads, then downloads, then background work. When Telegram says to wait, everyone waits. More can be faster, but Telegram limits messages per minute in a channel |
| `TGDRIVE_UPLOAD_PARALLEL` | `2` | Chunks of one file sent at once, while the next is read from the browser. Each holds 16 MiB of memory meanwhile |
| `TGDRIVE_TORRENTS` | `auto` | Torrents (magnet links and .torrent files, from **Add from links**) downloaded on the server with aria2c, then stored; nothing is seeded once a torrent is complete. `auto` turns it on when `aria2c` is installed. In Docker, set `TGDRIVE_TORRENTS=true` in the `.env` next to `compose.yaml` and rebuild, which puts aria2 in the image |
| `TGDRIVE_TORRENT_DIR` | `$TGDRIVE_CACHE_DIR/torrents` | Where torrents download before they are stored. Each needs its full size free here while it downloads; files are deleted as they are stored |
| `TGDRIVE_TORRENT_UPLOAD_LIMIT` | `0` | What aria2c may send to peers while downloading (BitTorrent swarms trade pieces): `0` for no cap, or e.g. `50K`. A low cap can slow downloads |
| `TGDRIVE_TRANSPORT` | `telegram` | `local` stores chunks on disk instead, for trying tgdrive without Telegram |
| `TGDRIVE_LOCAL_DIR` | `./data/blobs` | Where chunks go with `TGDRIVE_TRANSPORT=local` |
| `TGDRIVE_DB` | `./data/tgdrive.db` | Database path (fixed to `/data` in Docker) |
| `TGDRIVE_CACHE_DIR` | `./cache` | Thumbnail cache folder (fixed to `/cache` in Docker) |
| `TGDRIVE_STATIC_DIR` | unset | Built web UI to serve at `/` (set in the Docker image) |

## How it works

A summary follows. For diagrams and a walkthrough of every module, see
[docs/](docs/README.md).

**Storage.** Every file is split into chunks, each encrypted with a key
unique to that file, and sent to the channel as a document message. The
local SQLite database records which messages make up which file, along with
the encrypted file names and wrapped keys. Within a chunk, every 64 KB is
sealed on its own, so downloads and videos start streaming as soon as the
first 64 KB has arrived and been checked, and a seek fetches only the part
it needs. Files uploaded before this change are rewritten into this format
as they are read, or all at once from **Storage format** in a drive's settings.

**Passwords.** Nothing opens until the master password is entered. Drives
without a password then open straight away. Drives with a password also need
that password; it is cryptographically bound to the master password, so
neither one alone opens the drive, even for someone holding a copy of the
database. Changing a password re-wraps a single 32-byte key, so it is instant
regardless of how much the drive holds.

**Sessions.** Unlocked keys live only in server memory. There is one
session, shared by every device you log in from: a drive unlocked on your
laptop is unlocked on your phone too, and logging out (or the idle timeout)
locks all of them. Each device still needs the master password once, and
gets its own HttpOnly, SameSite=Strict cookie. Restarting the server locks
everything.

**Backups.** Within 5 minutes of any change, the server uploads a snapshot
of the database to the channel and pins it, and it uploads a final one on
shutdown. What photos are searched by is backed up apart, within 30 minutes.
While a big upload is going (512 MB or more left), these wait for it: the
snapshot for up to 30 minutes more, the other for up to 6 hours.
If the database file is missing on startup, it is restored from
that snapshot. The snapshot contains only wrapped keys and encrypted names,
but drive names, sizes and timestamps are readable unless you set
`TGDRIVE_BACKUP_PASSPHRASE`.

**Uploads.** The web UI sends big files one at a time (the server sends
several chunks of each at once) and small ones a few at a time, across all
your devices:
the **Uploads** page in the sidebar shows the same list on every device, with downloads from links
and torrents too, and the sidebar how far it all is. Files chosen
on one device wait behind those another device is already sending. (The
bytes still come from the device that has the file, so keep that tab open
until its files are done.) The page shows each file's speed, what
is already stored in Telegram, and when the server is waiting out a Telegram
rate limit or error. If the connection drops, or Telegram gives up for a
while, the upload resumes from the last stored chunk (16 MB), trying again
for a few minutes, and waits while your device is offline. An unfinished
upload is discarded after an hour without progress; a server restart keeps
it, to resume once you unlock again. If some of the files you pick are already in the folder (same name
and size), it asks whether to skip them and upload the rest.

**Tasks.** The **Tasks** page in the sidebar lists everything else going on in
one place: rewriting old chunks, reading music tags, video previews, and what is
waiting to be sent to Telegram. Each task has buttons for what it can do
(cancel, pause, resume, retry, dismiss, or **Do next** to move it to the
front of its line), as an upload has too. Those started together, such as the files of one upload or
the previews of a folder's videos, are one row that opens to show each, with
buttons to pause or cancel them all; pausing lets those already being worked on finish. The sidebar shows how many are going on, in red if any
failed, and the page a job is for shows how far it is under its title: click it to
pause or stop it there. **Pause background work** stops rewriting, tag reading
and video previews, so Telegram is left to what you are watching or
uploading.

**Thumbnails.** Your browser makes thumbnails of images, videos, comics,
PDFs and audio right after uploading them; a video's is a frame a tenth of the way in
(at least 3 seconds, at most 3 minutes), a comic's or PDF's is its first page, and
audio's is the cover art in its tags, if it has any. An image, video or PDF (up to 200 MB) opened
in the viewer without one gets one then, and images uploaded other ways get one made on the server when
first shown (up to 50 MB). **Regenerate thumbnail** in a file's menu makes a
new one, and **Make thumbnails** in a folder makes them, three at a time, for the
images, videos, comics, PDFs and audio there that have none (it goes on when you open another page, and shows under Tasks in that browser tab; closing the tab stops it). Thumbnails are encrypted with their file's key and kept in the
channel, a few hundred to a message so they cost almost nothing against
Telegram's rate limits, and cached on the server.

**Search.** The search box (shortcut `/`) matches file and folder names
in the folder you are in and everything below it; **Search whole drive**,
next to the number of matches, widens it. A search of the whole drive, as from its top, also finds
people by name (or another name you gave them, like a pet name or a handle: **Other names…** in
their menu), photo albums, and artists, albums and songs in the music library, and leads to
the same search in Gallery. Every word you type must appear in
the name. Names are decrypted in memory for each search, about half a second
per 100,000 items. Under the box you choose how to search (or press `/` again in the empty box):
**Exact names**, **Similar names** or, in files and Gallery, **Content**, for what is in a photo.
With similar names, in Music too, names with a typo's difference ("vaction") or letters left
out ("itbch" for "Italy Beach") match too, though numbers have to be right. The choice is
remembered in the browser. Where a folder is picked (to move things to, for the
music library, or to find people in) a search box finds folders anywhere in the drive.

**Deleting** removes entries at once; the Telegram messages are deleted in
the background.

## HTTP API

Interactive docs are served at **http://localhost:8000/api/docs**.

<details>
<summary>Endpoint list</summary>

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/vault` | Whether tgdrive is set up and whether this session has it unlocked |
| POST | `/api/vault/setup` | First run only: set the master password; returns its recovery key once |
| POST | `/api/vault/unlock` · `/recover` · `/password` | Unlock / reset with the recovery key / change the master password |
| POST | `/api/logout` | Lock everything and end the session, on every device |
| GET | `/api/drives` | List drives, whether each has a password, and whether it is unlocked |
| POST | `/api/drives` | Create a drive, with or without a password |
| POST | `/api/drives/{name}/unlock` · `/lock` | Unlock a drive that has a password / lock it again |
| POST | `/api/drives/{name}/recover` | Set a new drive password using the drive's recovery key |
| POST | `/api/drives/{name}/password` | Add, change or remove the drive's password |
| POST | `/api/drives/{name}/rename` | Rename the drive (`{"name": ...}`); a drive with a password must be unlocked |
| POST | `/api/drives/{name}/delete` | Delete the drive and all its files |
| GET · POST · DELETE | `/api/drives/{name}/webdav` | WebDAV status / turn on or make a new password (`{"password", "read_only"}`; returns it once) / turn off |
| GET | `/api/drives/{name}/nodes?parent=ID` | List a folder (with breadcrumb path) |
| GET | `/api/drives/{name}/search?q=X&parent=ID` | Search names across the whole drive, or with `parent` only under that folder; `folders=true` finds folders only; `fuzzy=true` finds close names too (also on `/gallery`, `/music/songs` and `/music/search`) |
| GET | `/api/drives/{name}/search/library?q=X` | What else goes by those words: people, photo albums, artists, albums and songs, up to `limit` (4) of each, with `totals`; `fuzzy=true` as above |
| POST | `/api/drives/{name}/folders` | Create a folder (`"exist_ok": true` returns one already there) |
| PATCH | `/api/drives/{name}/nodes/{id}` | Rename and/or move |
| DELETE | `/api/drives/{name}/nodes/{id}` | Delete a file or folder |
| POST | `/api/drives/{name}/nodes/move` · `/nodes/delete` | Move or delete many at once (`{"ids": [...]}`) |
| POST | `/api/drives/{name}/nodes/rename` | Rename many at once, all or none (`{"items": [{"id", "name"}]}`); items may swap names |
| PUT | `/api/drives/{name}/files?filename=X&parent=ID` | Upload in one request; the body is the raw file |
| POST | `/api/drives/{name}/uploads` | Start a resumable upload (`{"filename", "parent_id", "size"}`) |
| PUT | `/api/drives/{name}/uploads/{id}?offset=N` | Send the file from byte N; 201 when complete, 503 if Telegram gave up (resume later) |
| GET · DELETE | `/api/drives/{name}/uploads/{id}` | How much is stored and what the server is doing / cancel |
| POST | `/api/uploads/sync` | The upload line every device shares: report this tab's uploads, get everyone's |
| POST | `/api/uploads/leave` | A closing tab leaves the upload line |
| GET | `/api/tasks` | Every task going on: uploads, downloads, rewriting, tag reading, video previews, and what waits to be sent |
| POST | `/api/tasks/action` | Act on one task, or on a `group` of them by its id (`{"id", "action"}`: cancel, pause, resume, retry, dismiss, first, now) |
| POST | `/api/tasks/hold` | Pause background work, or let it go on (`{"held": true}`) |
| POST | `/api/drives/{name}/files/{id}/cache` | Start bringing the whole file into the server's cache (onto disk with a music cache); returns `{size, cached}`, the byte ranges there already |
| GET | `/api/drives/{name}/files/{id}/cache` | `{size, cached}`: how much of the file is in the server's cache |
| POST | `/api/drives/{name}/files/{id}/ahead` | Start fetching the file's start (`?length=` bytes of its first chunk, or the whole chunk) into the server's cache; returns at once |
| GET | `/api/drives/{name}/files/{id}` | Download; supports `Range` and `?inline=true`, `offset`, `length`, `filename` to serve part of the file as a file of its own, and `ahead` to start fetching the chunk holding that byte as well |
| POST | `/api/drives/{name}/zips` | Start a zip of `ids` (folders included); answers with the `url` to fetch it from |
| GET | `/api/drives/{name}/zips/{id}` | The zip, streamed as it is built (stored, not compressed; length known up front) |
| GET · PUT · DELETE | `/api/drives/{name}/files/{id}/thumbnail` | Get, upload, or forget (to make a new one) a 320px WebP thumbnail |
| POST | `/api/drives/{name}/files/{id}/thumbnail/failed` | A browser found that none can be made of the file: runs over many files leave it out |
| GET | `/api/drives/{name}/files/{id}/preview` | A HEIC/HEIF image (up to 50 MB) converted to JPEG for viewing |
| POST | `/api/drives/{name}/files/{id}/frames` | Before a browser makes a video's preview: which of its frames to send larger too, for faces and searching by content (`levels`, 0 for none; `side`, in pixels; `thumbnail`, whether also the one its thumbnail is of) |
| PUT | `/api/drives/{name}/files/{id}/frames/{level}/{m}?at=SECONDS` | One of them, as any image; it is looked at and never stored. After a 503 (no room) or 409 (not expected), send no more |
| PUT | `/api/drives/{name}/files/{id}/frames/thumbnail?at=SECONDS` | The same for the frame its thumbnail is of |
| POST | `/api/drives/{name}/files/{id}/frames/done` | All were sent: what was seen in them is kept |
| POST | `/api/drives/{name}/sheets/claim` | A browser is still to make these new videos' preview sheets (`ids`): the server leaves them to it for three more minutes |
| POST | `/api/drives/{name}/sheets/make` | The same as below for many videos (`ids`, `levels`, `exact`), as one group of tasks; those that failed before are left out unless `again` |
| POST · GET · DELETE | `/api/drives/{name}/files/{id}/sheets/make` | With `TGDRIVE_FFMPEG`: have the server make a video's preview sheets (up to `levels`, `exact` frames or keyframes) / how that is going (`state`, `progress`, `info`) / stop it |
| GET · PUT | `/api/drives/{name}/files/{id}/info` | Get or merge a file's details (dimensions, length, dates, camera) |
| GET | `/api/drives/{name}/files/{id}/chunks` | How many of the file's chunks are still in the old storage format |
| POST | `/api/drives/{name}/chunks` | The same, summed over `ids` (files, and everything under folders) |
| GET · POST · DELETE | `/api/drives/{name}/reformat` | Old-format chunks left and the rewrite in progress / rewrite those of `ids` (files and folders) or the whole drive, saying how many it `added` / stop |
| POST | `/api/drives/{name}/reformat/pause` · `/resume` | Pause or resume the rewrite |
| GET | `/api/drives/{name}/duplicates` | Files with the same contents, in groups, those that waste the most first (`limit` groups, from `offset` on), with where each is; only in `folder` and those in it, or with `elsewhere=true` also with the copies its files have in the rest of the drive |
| POST | `/api/drives/{name}/duplicates/trash` | Move copies (`ids`) to the trash; refused if no copy of one would be left |
| GET | `/api/drives/{name}/duplicates/folders` | Pairs of folders with files in common, those that share the most first (`limit` pairs, from `offset` on); `folder` and `elsewhere` as above |
| POST | `/api/drives/{name}/duplicates/folders/plan` · `/merge` | What merging the folder `source` into `target` (null: the top of the drive) would do / do it: files `target` has too go to the trash, the others move there, or stay with `{"move": false}` |
| POST | `/api/drives/{name}/duplicates/folders/undo` | Undo a merge, given what it answered with |
| GET | `/api/drives/{name}/similar` | Photos and videos that are alike, as found so far: groups (`limit`, `offset`), the best of each first. `closeness` from -1 (looser) to 1; `folder` and `elsewhere` as above |
| POST | `/api/drives/{name}/similar/look` | Look for them, or go on with it; needs searching by content to be on in the drive |
| POST | `/api/drives/{name}/similar/trash` · `/apart` | Move some (`ids`) to the trash; refused if none of a group would be left / say that `ids` aren't like each other, or `others` (`apart` false: take that back) |
| GET · POST · DELETE | `/api/drives/{name}/hashes` | Files with no content hash, those that could be copies (`twins`) and the hashing in progress / hash the possible copies, or every file with `{"all": true}` / stop |
| POST | `/api/drives/{name}/hashes/pause` · `/resume` | Pause or resume the hashing |
| POST | `/api/drives/{name}/debug/read` | Read what is missing of every file in the drive: `{"what": "dates"}`, `"songs"` or `"lengths"`. Only with `TGDRIVE_DEBUG` |
| GET · PUT | `/api/vision` | Searching photos by content: whether it can be used here, what is `lacking`, the models and their downloads / choose the `model`, and download it |
| DELETE | `/api/vision/models/{id}` | Delete a downloaded model |
| GET · PUT · DELETE | `/api/faces` (DELETE: `/api/faces/model`) | Finding faces: whether it can be used here, what is `lacking`, and the model / download the model / delete it |
| GET · PUT | `/api/drives/{name}/faces` | Whether the drive is looked through for faces, how far that is, the `photos` a full look has still to read, with their size, and how many `people` the faces were put together into / turn it on or off (`enabled`; off deletes every face and person), with `full` the photos themselves too, and with `folders` (ids) only in those folders and what is in them |
| GET | `/api/drives/{name}/faces/photos?folder=ID` | How many photos a full look would have to read there (`folder` can be repeated; without `folder`: in the whole drive), and their size |
| PATCH · POST | `/api/drives/{name}/faces` · `/faces/look` | `auto`: whether new files are looked through by themselves / look through all that wait |
| POST | `/api/drives/{name}/faces/previews` | With `TGDRIVE_FFMPEG`: make previews of the videos without one, to look for faces in |
| GET | `/api/drives/{name}/people` | Everyone found, those in the most photos first: `name`, `other_names`, `hidden`, `files`, how many more they are `maybe` in (only blurry faces there), `sure` (false: made of blurry faces mostly), and `cover`, a face's id (`chosen` by someone or not, `sharp` with a larger picture). With `?order=alike`, each is followed by whoever left looks most like them; with `folder=ID`, only who is in it, at any depth |
| GET | `/api/drives/{name}/people/likeness?of=ID` | How much each person looks like a face or person, up to 1, by their ids |
| PATCH · DELETE | `/api/drives/{name}/people/{id}` | Change `name`, `other_names` (a list, what else they are found by), `hidden` or `cover` / forget them, and group their faces afresh |
| PUT | `/api/drives/{name}/people/{id}/cover` | Show them by `face`, at once, and get a sharper picture from its photo as a task (`getting`; `sharp`: there is one already). For a face in a video, only with `frame: true` and `TGDRIVE_FFMPEG`, from the frame it is in |
| POST | `/api/drives/{name}/people/{id}/merge` · `/remove` | `ids` are the same person, and their names find them still / the person isn't in the files `ids` |
| GET | `/api/drives/{name}/faces/found?folder=ID` | Every face found there (without `folder`: in the drive), in pages (`offset`, `limit`), with the file each is in; with `loose=true`, only those of no one yet; with `unnamed=true`, also those of someone without a name; with `person=ID`, theirs; with `maybe=true`, those only maybe of who they are with; with `removed=true`, those said not to be faces. `order`: `files` (as they come, the newest file first), `alike` (similar faces side by side) or `files_alike` (that within each file) |
| POST | `/api/drives/{name}/faces/maybe` | Take back what was said of `faces`: they are only maybe `person`'s again |
| POST | `/api/drives/{name}/faces/check` | Read the photos `files` in full now, to see their faces better, even with `full` off; `queued` says how many |
| POST | `/api/drives/{name}/faces/again` | Look for faces in the photos and videos `files` afresh, at their thumbnails and previews, or with `full` at the photos themselves and at larger frames of the videos, fetched again (needs `TGDRIVE_FFMPEG`). Names given and faces removed by hand stay so. Answers with how many are `queued`, how many of them only by a `small` picture though `full` was asked for, and whether that job is `paused` |
| POST | `/api/drives/{name}/faces/remove` · `/faces/restore` | `faces` aren't faces at all, and show nowhere any more / they are after all, of no one yet |
| GET | `/api/drives/{name}/files/{id}/faces` · `/faces/{face}/picture` | The faces in a file and whose they are, `maybe` or not, and where each was `seen` (`photo`, `thumbnail`, `video`) / one face, a small WebP (`?sharp=true`: the larger one of a chosen cover) |
| POST | `/api/drives/{name}/faces/assign` · `/faces/reject` | Say whose `faces` are (`person`, a `name`, new or someone's there is, or neither: no one) / that they aren't of who they are with |
| GET | `/api/drives/{name}/gallery?person=ID` | Photos and videos someone is in (not those they are only maybe in, unless they aren't `sure`); with `within=ID`, only those in that folder, at any depth. `q` finds people's names too, any of them |
| GET | `/api/drives/{name}/gallery/folders?person=ID` | The folders someone's photos and videos are right in, with how many of theirs (`count`) and their newest there (`cover`); without `person`, every folder with photos or videos; with `within=ID`, only the folders in that one, at any depth |
| GET · PUT | `/api/drives/{name}/vision` | Whether it is on in the drive, the files still to look at (`missing`), those with no picture (`blank`) and the job / turn it on or off (`enabled`; off deletes what was made) |
| PATCH · POST | `/api/drives/{name}/vision` · `/vision/look` | `auto`: whether new files are looked at by themselves / look at all that wait |
| POST | `/api/drives/{name}/vision/previews` | With `TGDRIVE_FFMPEG`: make previews of the videos with no picture, to be looked at |
| GET | `/api/drives/{name}/gallery?content=X` · `?like=ID` | Photos and videos that look like the words, or like a file, best first, each with its `score` and, in a video, the `moment` in seconds; `match`, from -1 to 1, has weaker matches too, or only closer ones |
| GET · PUT · DELETE | `/api/drives/{name}/music` | The music library's settings, counts and tag reading / create it or change its settings (`{"folders", ...}`) / turn it off |
| GET | `/api/drives/{name}/music/home` | The Home page: the mixes (`refresh` to make them again; `playing`, the song playing, for Supremacy; `tz`), recent listens and queues, top albums and artists of the last 30 days, albums added last |
| GET | `/api/drives/{name}/music/mixes/{id}` · `/similar/{id}` | A mix with its songs / songs like a song (`count`) |
| GET | `/api/drives/{name}/music/lyrics/{id}` | A song's lyrics, from an .lrc file beside it or its tags, synced ones first |
| GET | `/api/drives/{name}/music/year/{year}` | Your year: listens, time, months, hours, streak, busiest day, top songs, albums, artists and genres, songs new to you (`tz`) |
| POST | `/api/drives/{name}/music/import/namida` | Import a Namida backup (the zip as the body): without `commit=true`, only a report of what would come in; `prefix` for folders the drive has above Namida's paths; `settings=false` to keep the library's settings |
| POST | `/api/drives/{name}/music/songs/among` | Which of these files (`{"ids"}`) are songs in the library |
| GET | `/api/drives/{name}/music/songs` · `/albums` · `/artists` | Songs, albums or artists, filtered (`q`, `artist`, `album`, `genre`), sorted (`sort`, `desc`) and paged (`offset`, `limit`) |
| GET | `/api/drives/{name}/music/albums/{id}` · `/artists/{id}` | An album with its tracks / an artist with their albums and songs |
| GET | `/api/drives/{name}/music/genres` · `/search?q=X` | Every genre / songs, albums and artists matching every word |
| POST · DELETE | `/api/drives/{name}/music/scan` | Read songs' tags on the server (`ids`, or every song without them; `again` to re-read) / stop |
| POST | `/api/drives/{name}/music/scan/pause` · `/resume` | Pause or resume reading tags |
| POST · DELETE | `/api/drives/{name}/music/plays` · `/plays/{id}` | Report a play as it goes (`{"id", "song", "started_at", "listened", "duration", "source", "tz"}`; sent again with the same `id`) / take one out of the history |
| GET | `/api/drives/{name}/music/history` | Listens newest or oldest first (`order`), in a range (`since`, `until`), paged by cursor (`after` = the last page's `next`) |
| GET | `/api/drives/{name}/music/days` · `/stats` | Listens and time per day (`tz`) / most played songs, albums, artists and genres in a range, with the days |
| GET | `/api/drives/{name}/music/starred` | Starred songs, albums and artists, the newest star first |
| POST | `/api/drives/{name}/music/star` · `/unstar` | Star or unstar `{"songs", "albums", "artists"}` (lists of ids) |
| PUT | `/api/drives/{name}/music/ratings/{id}` | Rate a song, album or artist `{"rating": 1-5}`, or `0` to clear it |
| GET · POST | `/api/drives/{name}/music/playlists` | Every playlist / make one (`{"name", "comment", "songs"}`), or a smart one (`{"name", "rules"}`) |
| POST | `/api/drives/{name}/music/playlists/preview` | The songs smart playlist rules would pick (how many, and the first 100) |
| GET · PATCH · DELETE | `/api/drives/{name}/music/playlists/{id}` | A playlist with its songs / rename it, change its comment or a smart one's `rules` / delete it |
| PUT · POST | `/api/drives/{name}/music/playlists/{id}/songs` | Replace its songs, in order (to move or remove) / add songs (`position` optional); not for a smart playlist |
| GET | `/api/drives/{name}/music/playlists/{id}/m3u` | The playlist as M3U8, paths relative to the folder its songs share |
| POST | `/api/drives/{name}/music/playlists/import` | Make a playlist from an M3U's text (`{"name", "text"}`); says which entries matched nothing or several songs |
| GET | `/api/drives/{name}/music/queue` | The current queue (the one used last) with its songs, to carry on with |
| GET · POST | `/api/drives/{name}/music/queues` | Queues, the current first / playback started from a source (`{"songs", "original", "index", "position", "source", "label"}`): a new queue, or the current one if the source is the same |
| GET · PATCH · DELETE | `/api/drives/{name}/music/queues/{id}` | A queue with its songs / save its songs, place, position or star / delete it |
| POST | `/api/drives/{name}/music/queues/{id}/resume` | Make a past queue the current one |

Drive routes answer 401 with `"locked": "vault"` or `"locked": "drive"` to
say which password is needed.

WebDAV itself is served at `/dav/{name}/`, outside `/api`, with HTTP Basic
auth (see [Mounting a drive](#mounting-a-drive-webdav)).

The Subsonic API is served at `/rest/{method}` (and `/rest/{method}.view`),
outside `/api`; see [Music apps](#music-apps-subsonic) and
[docs/music.md](docs/music.md). Its sign-ins are managed with:

| Method | Path | Does |
|---|---|---|
| GET | `/api/drives/{name}/music/access` | The drive's API keys for music apps and its password for them, with their last use |
| POST | `/api/drives/{name}/music/access/keys` | Make a key (`{"name", "password"}`, the password confirming); returns it as `secret` |
| POST | `/api/drives/{name}/music/access/keys/{id}/show` | The key again (`{"password"}`) |
| PATCH · DELETE | `/api/drives/{name}/music/access/keys/{id}` | Rename a key (`{"name"}`) / revoke it |
| PUT · DELETE | `/api/drives/{name}/music/access/password` | Set the password for music apps (`{"password", "new_password"}`) / remove it |

</details>

## Development and tests

Run the server as in [Running without Docker](#running-without-docker), then
start the UI dev server, which proxies `/api` to port 8000:

```bash
cd frontend
npm run dev                   # http://localhost:5173
```

To develop without Telegram, set `TGDRIVE_TRANSPORT=local` in `backend/.env`.

Tests:

```bash
cd backend
python -m unittest discover -s tests -t . -v
```
