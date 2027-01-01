# Frontend modules

React 19 + TypeScript, built with Vite and styled with Tailwind CSS 4.
Source in [frontend/src](../frontend/src).

| Library | Used for |
|---|---|
| `@tanstack/react-query` | All server data: fetching, caching, invalidation |
| `react-router-dom` | Routes `/`, `/d/:drive`, `/d/:drive/:folderId` |
| `lucide-react` | Icons |
| `@fontsource-variable/geist` | The UI font, bundled (the CSP allows no third-party origins) |
| `mediabunny` (with `@mediabunny/ac3`, `dts`, `truehd`) | Takes MKV, WebM, MP4 and MOV apart for the video player; loaded when a video is opened, each decoder only when a track needs it |
| `mpegts.js` | Plays `.ts`/`.m2ts` video through Media Source; loaded only when one is opened |

The browser never holds a key. It sends passwords to the server, gets a
session cookie back, and from then on sees only decrypted names and file
bytes that the server streams to it.

## Component tree

```mermaid
flowchart TD
    main["main.tsx<br/>QueryClient · BrowserRouter"] --> App["App.tsx"]
    App --> UP["UploadsProvider<br/>(components/uploads.tsx)<br/>upload queue"]
    UP --> VG["VaultGate<br/>setup / login screens"]
    VG --> SH["Shell<br/>(components/shell.tsx)<br/>sidebar + panel"]
    SH --> SB["Sidebar<br/>drives + folder tree"]
    VG --> VK["VideoKeeper<br/>the video playing, also<br/>picture in picture"]
    SH -->|"/"| DP["DrivesPage"]
    SH -->|"/d/:drive[/:folderId]"| BP["BrowserPage"]
    DP --> DD["driveDialogs.tsx<br/>Unlock · Create · Rename · Password ·<br/>MasterPassword · Delete · RecoveryKey"]
    BP --> LS["listing.tsx<br/>list and grid"]
    BP --> BB["browserBars.tsx<br/>breadcrumbs · search · tabs · selection bar"]
    BP --> FD["fileDialogs.tsx<br/>Name · Delete · Move"]
    BP --> VW["viewer.tsx<br/>full-window viewer"]
    BP --> TH["thumbs.ts"]
    UP --> TH
    DP & BP & SB & FD & VW & DD & VG & UP --> API["api.ts"]
    DP & BP & FD & DD & VG --> UI["ui.tsx primitives"]
```

`UploadsProvider` sits **above** `VaultGate` and the router, so uploads keep
running while you move between folders and drives.

## React Query keys

Every server read goes through React Query. Keys are arranged so one
invalidation refreshes everything affected:

| Key | Data | Invalidated / removed when |
|---|---|---|
| `["vault"]` | `GET /vault` (set up? unlocked?) | Login, logout, and any response saying `locked: "vault"` |
| `["drives"]` | `GET /drives` | Drives created, renamed, deleted, locked, password changed |
| `["nodes", drive, parent]` | One folder listing | Any change in that drive (`["nodes", drive]` prefix) |
| `["nodes", drive, "search-library", q, fuzzy, limit]` | `GET /search/library`: people, albums and music a search of the whole drive finds | As the results below |
| `["nodes", drive, "search", q, scope, fuzzy]` | Search results | Same prefix, so results refresh with the folder |
| `["nodes", drive, "search-folders", q, fuzzy]` | `GET /search?folders=true`, for the folder pickers (`useFolderSearch`) | Same prefix |
| `["nodes", drive, "gallery", kind, album, folder, person, starred, oldestFirst, q, fuzzy, byContent, like, match]` | Pages of `GET /drives/{name}/gallery` | Same prefix: a move, rename or trash anywhere refreshes it |
| `["nodes", drive, "gallery-folders" \| "gallery-hidden"]` | `GET /gallery/folders`, `/gallery/hidden` | Same prefix; and after hiding or showing a folder |
| `["nodes", drive, "feed", scope, seed or order]`, `["nodes", drive, "feed-settings"]` | Pages of `GET /gallery/feed`, and its settings | Same prefix; set from the settings dialog's answer |
| `["dates", drive]` | `GET /gallery/dates`: the date-reading job, and how many files are undated | Polled every 1.5 s while it runs, every 10 s while the timeline has undated files |
| `["vision"]`, `["vision", drive]` | `GET /vision` and `/drives/{name}/vision` (`useContentSearch`) | Polled every 1 s while a model downloads, every 2 s while files are looked at |
| `["faces"]`, `["faces", drive]` | `GET /faces` and `/drives/{name}/faces` (`useFaces`) | Polled every 1 s while the model downloads, every 2 s while photos are looked at or faces grouped; when that changes who is who, everything below and the gallery is refreshed |
| `["people", drive]`, `["people", drive, "file", id]` | `GET /people`, and the faces in one file | After any correction (`useRefreshPeople`) |
| `["nodes", drive, "albums", ...]` | `GET /albums`, and one album | Same prefix; and after adding to or taking out of an album |
| `["nodes", drive, "starred"]` | `GET /drives/{name}/starred` | Same prefix, so starring, renaming or moving anything refreshes it |
| `["info", drive, id]` | A file's details | Never refetched (`staleTime: Infinity`); updated in place by whatever learns more |
| `["webdav", drive]` | `GET /drives/{name}/webdav` | Set in place when WebDAV is turned on or off |
| `["music-access", drive]` | `GET /drives/{name}/music/access`: API keys and the password for music apps | Set in place when a key is made or revoked, or the password set or removed |
| `["zip", drive, id]` | A zip's entry list | Never refetched; dropped with everything else when the vault locks |
| `["zipPage", drive, id, path]` | One decompressed image from a comic or zip | Garbage-collected 30 s after it leaves the screen |
| `["zipStart", drive, id, path]` | Where a stored video's data starts in its zip | Never refetched |
| `["music", drive, "overview"]` | `GET /music`: settings, counts, tag reading | Polled every 1.5 s while tags are read; with the rest of `["music", drive]` when settings change |
| `["music", drive, ...]` | Songs, albums, artists, genres, an album, an artist, search | Every 8 s while tags are read, and when reading ends |
| `["music", drive, "history" \| "days" \| "stats", ...]` | Listening history, listens per day, stats | When a play first counts as a listen, or one is removed (with `["music", drive, "songs"]`, for the play counts) |
| `["music", drive, "home" \| "mix", ...]` | The Home page and a mix, keyed by the song playing (for Supremacy) | With the rest of `["music", drive]`; the refresh button sets the Home page from a `refresh` request and refetches the mixes |
| `["music", drive, "starred" \| "playlists" \| "playlist" \| "queues" \| "queue", ...]` | Favourites, playlists, queues | After any star, rating, playlist or queue change, with everything under `["music", drive]` but the overview (`useRefreshMarks`); a playlist's new order is shown before the server answers |
| `["music", drive, "year", year]` | Your year | With the rest of `["music", drive]` |
| `["lyrics", drive, song]` | A song's lyrics | Kept 30 minutes; not refetched when marks change |

Uploads and **Make thumbnails** change one file after another, so they refresh
the listings through `refreshSoon()` (`refresh.ts`): at once, then at most
every 1.5 s, rather than fetching a long folder again for each file.

Queries do not retry 4xx answers (a locked drive won't unlock itself) and
are fresh for 5 s.

When the vault is locked (logout, idle timeout, server restart), every
query except `["vault"]` is removed, so nothing decrypted stays in memory.
Locking or leaving one drive removes `["nodes", drive]` and its thumbnails.

---

## main.tsx and App.tsx

`main.tsx` creates the `QueryClient`, registers the vault-locked handler
(`setVaultLockedHandler` → invalidate `["vault"]`), and renders. `App.tsx`
declares the routes, all inside `Shell`; unknown paths redirect to `/`.
`/d/:drive/music/*` is the drive's music, and `/d/:drive/trash` and
`/d/:drive/starred` its trash and starred items, and `/d/:drive/photos/*`
its gallery, all matched before
`/d/:drive/:folderId`. `PlayerProvider` sits inside `VaultGate`, around the
routes: the music plays on from page to page, and locking stops it.

## Look and layout

Colours are CSS variables in `index.css`, each a `light-dark()` pair: neutral
greys (`shell`, `paper`, `surface`, `ink`, `muted`, `line`), plus `accent` for
what is selected, focused or in progress, `brass` for what is locked, and
`danger`. `theme.ts` keeps the choice of System, Light or Dark (Settings →
Appearance, `tgdrive.theme`) by setting `data-theme` on `<html>`, which sets
`color-scheme`.

Rules that keep the layout from breaking:

- **Size by container, not window.** `Page` is a container, and everything in
  it uses container variants (`@2xl:`, `@max-md:`). The sidebar and the
  details panel take their share of the window, so its width says little
  about the room there is.
- **Bars are one row.** The top bar (56px), the tabs and sort bar (48px) and
  the selection bar never wrap: labels give way to icons, tabs scroll
  sideways, breadcrumbs fold into a menu.
- **Nothing that comes and goes takes room.** The selection bar, progress and
  messages float in the `Dock`; the thumbnails button sits in a line whose
  height is fixed.

## components/shell.tsx

`Shell` is the layout route: the `Sidebar` and the panel the page is drawn in.
From the `lg` breakpoint up the panel scrolls inside the window; below it the
window scrolls and the sidebar is a drawer (a modal `<dialog>`). `Page` is the
scrolling part, `Topbar` sticks to its top, and `Dock` floats over its foot. `Main` is what is between, in one of two
widths: all there is, for browsing (files, photos, music, drives, technical details), or `narrow`, for lists and settings
(tasks, uploads, trash, duplicates, settings). `Toast` is one
message in the dock, and `Notice` one with Undo and Dismiss. The master password dialog lives here too. Above it all,
`SnapshotBanner` polls `GET /api/snapshot` every minute and, while another
server has stored a newer snapshot, shows "Not backed up" with what to run.
Below the
panel is the music `PlayerBar`, while something is queued: in the layout
from `lg` up, fixed over the foot of the window below it. It sets
`data-player` on `<html>`, which sets `--player` (its height, for what is
fixed over the window's foot, like the queue) and, below
`lg`, `--player-over` (the room the page and the dock leave for it).

## components/pageBars.tsx

What says where you are, the same on every page in a drive. `Trail` is the way to
the page in the top bar (drive › Gallery › People › Anna): the steps in
between fold into a menu, and a narrow bar has only the last, with an arrow up.
`Breadcrumbs` (files), `Bar` (photos) and the music page give it their steps.
The page's own title is the `<h1>` below, never repeated in the bar. `TabRow` is
the row of tabs under it, which sticks and holds the page's controls at its end;
it stays on an album's, a person's or an artist's page too, with the tab they are
under on. `ShowMenu` holds those controls where there is no room for them.

`PageHeader` is what a page starts with: a picture where there is one, the title, a line of
a fixed height about it, and its actions. Its height doesn't depend on what is in the line,
so the tabs stay put from page to page.

Shared by them all too: `OrderMenu` (`components/SortMenu.tsx`), what a list is
sorted by; `SelectionFrame` and `BarButton` (`components/browserBars.tsx`), the
bar while something is selected, with `SelectionBar` in it for files, in Gallery as
well; and `DriveGate`, below.

## components/search.tsx

`SearchBox`, the search box in the top bar of Files, Gallery and Music. While it has the focus, a
row under it has the ways to search (`SearchMode`): **Exact names**, **Similar names** (`fuzzy=true`;
matching is the server's, see `fuzzy.py`) and, in Files and Gallery, **Content**. `/` in the
empty box goes to the next. The choice is one for all the boxes, kept in `localStorage`: `tgdrive.fuzzySearch`
(`useFuzzySearch`), and `tgdrive.contentSearch` for Gallery, where the URL's `?by=content` says what
a search that is on is by. While `busy` (from the first letter typed until its results are in) the
magnifier is a spinner; what was found before stays, dimmed (`dimmed` in `states.tsx`).
`PlainSearchBox` is the one for picking a folder (`folderSearch.tsx`), and `useSearchKey` gives a page `/`.

## components/states.tsx

What a page shows in place of its things: `Empty`, that there are none, and `TilesSkeleton`,
`CardsSkeleton` and `RowsSkeleton` while they load. Music puts them together in `LibrarySkeleton` (`music/pieces.tsx`),
lists of faces have `FacesSkeleton` (`foundFaces.tsx`), and a folder `ListingSkeleton` (`listing.tsx`), rows or tiles as
it is shown. Dialogs have `DialogSkeleton`, and `PicksSkeleton` for what there is to pick from. Every page shows one until it knows what it has: Uploads too,
until the server has said what other tabs are sending (`known`) and each open drive was asked for unfinished ones.

## activity.ts

`away()`: no pointer, key or touch for a minute, and no song or upload going
(`noteActivity`). `api.ts` then marks its requests `X-Tgdrive-Automatic`, so a tab
left open doesn't put off the server's idle lock.

## Links between Files, Gallery and Music

- A song in Files that is in the music library plays in the player, and the songs
  after it in the list follow (`playFile`); any other audio opens in the viewer. Its menu has Play
  next, Add to queue, Go to album, Go to its artists (`SongFileItems` in `music/files.tsx`)
  and Open in viewer. `useSongsAmong` asks which files are songs (`POST /music/songs/among`).
- A song's Details link its artists, album and genres to the music pages.
- A folder with photos or videos right in it has **View in Gallery** (`PhotosMenuItem`).

## components/work.tsx

What the server is working on, shown the same way everywhere. The shell asks for
`GET /api/tasks` every 5 seconds, every 2 while something is going on
(`useTasks("calm")`), and everything else reads that:

- `TaskCount` in the sidebar: how many are going on, or in red how many failed or
  stopped themselves (`taskCounts`; uploads, and what waits to be sent on its own, aren't counted).
- `WorkChip`, in the line of a fixed height under a page's title, so it moves nothing:
  what is being done for that page and how far it is. It opens to each task's row,
  its buttons, the page's dialog about it (`onDetails`) and the Tasks page.
  `useWork(drive, kinds, known)` picks a page's tasks: rewriting in Files, dates,
  the look for searching by content and its model in Gallery, faces in People, tags in
  Music, hashes in Duplicates. It has the page's own query about the job asked
  again when the task changes, and the other way round.
- `GroupRow`, `ActionButton` and `RowButton`: what the rows of Tasks and Uploads are made of.
- `TaskGroupRow`, on the Tasks page: tasks started together (`grouped`), folded to one line
  that says how many are in each state, with buttons for all of them.
- `TaskRow`, on the Tasks page and in the chip's menu; `Progress`, the bar;
  `JobProgress`, how far a job is in the dialog that starts it; `waitText`, why it waits.
- What this tab itself is making of a folder's files (`useRuns()` in `runs.ts`) is put before the server's tasks by
  `useTasks`, so it is counted and listed like them, but only in this tab. Video previews the server makes are left
  out: it lists those itself. `RunKeeper` in the shell stops runs in a drive that is locked, renamed or deleted.
- `Offer`: something about the page to know or start, like reading songs' tags.

## components/DriveGate.tsx

Around every route of a drive. When a request is refused because the drive is
locked, `api.ts` has the list of drives fetched again; once that says so,
`DriveGate` goes to the drives page with its password dialog open, and back to
the same page (its search included) once unlocked.

## components/menu.tsx

`Menu`, `MenuItem` and friends. An open menu is a `popover` in the browser's top
layer, so no scrolling panel, sticky bar or dialog clips or covers it. It opens
upwards where there is more room, closes when anything scrolls, and takes
the keyboard (arrows, Home, End, Esc) while open, so the page's shortcuts don't fire.
Closing gives the focus back to its button.

## api.ts

The typed client. `request()` wraps `fetch` for JSON calls and turns every
failure into an `ApiError` with:

- `status`: the HTTP status, `0` for "can't reach the server", `-1` for
  "cancelled by the user".
- `locked`: `"vault"`, `"drive"` or `null`, from the 401 body.
- `message`: the server's `detail`, capitalised, or a fallback.

Any response with `locked: "vault"` also fires the vault-locked handler, so
an expired session anywhere sends the app back to the login screen.

`api` has one method per endpoint. `fileUrl` and `thumbnailUrl` build URLs
for `<a href>`, `<img>`, `<video>` and `fetch`, which carry the cookie
automatically.

`sendUpload()` uses `XMLHttpRequest` rather than `fetch`, because only XHR
reports upload progress. It returns the promise and an `abort()` function.

## components/VaultGate.tsx

Nothing below it renders until the vault is unlocked. It reads `["vault"]`
and shows one of:

- **SetupScreen** (not initialized): choose the master password, plus the
  admin password if the server requires one. Then shows the recovery key
  once in `RecoveryKeyDialog`.
- **LoginScreen** (locked): master password, or switch to "Forgot the
  master password?" to reset it with the recovery key.
- the app (unlocked).

`useLockEverything()` logs out, drops decrypted thumbnails, removes all
cached queries and refetches the vault status.

## components/uploads.tsx

The upload queue and its retry logic. What shows it is `pages/UploadsPage.tsx`, the
sidebar (`UploadsLink.tsx`) and, where that is a drawer, the button that opens it. The
most involved part of the frontend. While anything is uploading, the tab's
title shows the overall percentage too (`42% uploaded · tgdrive`), counted as
the page does (`tally()`).

**Input.** `pickedFromInput()` handles the file and folder pickers (folder
paths come from `webkitRelativePath`). `readDropped()` walks dropped
folders with the File System Entries API (`webkitGetAsEntry`,
`readEntries` in batches) and returns files with their folder path, plus
empty folders.

**Queue.** `enqueue(drive, parent, files, emptyFolders)` adds one `Job` per
file or empty folder. All jobs from one drop share a `Batch`, whose
`folders` map caches the id of each folder created, so a 1,000-file drop
creates each folder once (`createFolder(..., exist_ok=true)`).

**Already uploaded.** First, `alreadyThere()` lists the folders the files
would go in (only those that exist) and finds the files already there with
the same name and size; files this tab already has queued for the same place
count too. If there are any, `SkipDialog` asks whether to skip them and
upload the rest, rather than letting the server refuse each one. A file of
the same name but another size isn't the same file: it is sent, and fails
with "already exists". If the check itself fails, everything is queued.

**Big files one at a time, small ones a few at once, across devices.** The
server already sends several chunks of a big file at once, within the
bot's limits, so two big files at once would only share that. Small files
(up to `small_file` from `GET /features`, which the server packs together)
wait on the server's disk rather than on Telegram, so up to
`SMALL_AT_ONCE` (4) go at once, though never alongside a big one. Every tab reports its
rows to the server's shared upload line (`POST /uploads/sync`, see
[uploadqueue.py](backend.md#uploadqueuepy)) once a second while anything is
going (every 3 s otherwise), sending only rows whose object changed since
the last sync. The answer carries other tabs' rows, which the page shows
in line order with a "Another tab or device" note; they can be cancelled
from here (the owning tab sees `cancel` and stops) but not retried. `pump()`
starts the jobs at the head of this tab's queue, in order, while
`mayStart` allows: a big file only when nothing is running here and
nothing ahead of it in the line is still going; a small one while fewer
than four are going here and ahead of it, all of them small. A new upload
queues behind whatever another device is sending. Enqueuing, retrying and finishing a job sync at once
rather than waiting for the next tick; closing the tab sends
`/uploads/leave` with `sendBeacon` so the next device need not wait for the
server to time this one out.

**Hidden tabs.** Chromium may freeze a tab that isn't shown, letting it run
only 5 seconds a minute: the file being sent goes on, but the next one waits
for the tab. A tab holding a Web Lock isn't frozen, so while this tab has
anything to upload it holds `tgdrive.uploading` (shared, so several tabs
can). Browsers have Web Locks only on https and localhost; over plain http
elsewhere, a long upload needs its tab kept in view.

**Resume and retry.** `run(job)` loops:

```mermaid
flowchart TD
    A["make folders for job.dirs"] --> B{"job.upload set?"}
    B -- no --> C["POST /uploads → id"] --> S
    B -- yes --> D["GET /uploads/id"]
    D -- done --> OK([finished])
    D -- "stored = N" --> S["send(file.slice(N), offset=N)<br/>poll status every 1 s"]
    S -- "201 done" --> OK
    S -- "200, body cut short" --> ERR
    S -- error --> ERR{"what failed?"}
    ERR -- "404 on resume<br/>(expired / server restarted)" --> RS["forget upload id, start over"] --> W
    ERR -- "0, 408, 429, 5xx, 503,<br/>or 409 offset mismatch" --> W{"offline?"}
    ERR -- "other 4xx" --> FAIL([error: show Retry / Discard])
    W -- yes --> OFF["status 'offline'<br/>wait for the 'online' event<br/>(doesn't use up a try)"] --> B
    W -- no --> BO["status 'retrying'<br/>wait 2, 4, 8 … 30 s"] --> B
    BO -.->|"more than 8 failures<br/>without progress"| FAIL
```

The failure counter resets whenever `stored` has moved forward, so a long
upload over a flaky connection keeps going as long as it makes progress.

**Progress.** The bar shows two layers: bytes the browser has **sent**
(light) and bytes **stored** in Telegram (solid), from polling
`GET /uploads/{id}` once a second. Speed is a moving average: 5 s while
sending, 20 s while the server is storing (it moves 16 MiB at a time).
When the server reports a `wait`, the row says why ("Telegram asked to slow
down. Trying again in 12 s.").

**Time taken.** The Uploads page counts only the time something was going
(`clock`: it stops whenever nothing is queued or uploading, and picks up
again when more files are added), showing "4 min so far" and, once done,
"took 6 min". The overall average speed is worked out from the same time; `clock.moved` keeps what
uploads cleared from the list had moved.

**After an upload**, `sendDetails()` makes a thumbnail and reads the
file's details from the local copy in the background while the next file
starts.

**Two contexts.** `useUploads()` starts uploads and never changes, so pages can use it
freely. `useUploadList()` is the rows as they are now and what can be done with
them; it changes several times a second, so only what shows them asks for it, and
`useUploadSummary()` is what the sidebar says of it. When something starts, the page's `Dock` says
so for a few seconds (`started`), with a way to the Uploads page.

While this tab is sending anything, a `beforeunload` handler asks before
the tab is closed. Failed jobs are kept so **Retry** resumes from where they stopped;
**Discard** cancels the upload on the server, freeing its name.

## sharpframes.ts

`FrameSender` sends larger frames of a video to the server while `makeSheets` (`sheets.ts`) draws
its preview from them, for faces and searching by content (`sharp.py` in [backend.md](backend.md)). It asks
once per video which are wanted; most of the time none are. At most three are on their way at once, as WebP, or
JPEG from a browser that can't write WebP. If one fails no more are sent, and the preview goes on. It is
only used for a preview made from its first level on.

## thumbs.ts

**Loading.** `loadThumbnail(drive, id)` fetches
`/files/{id}/thumbnail`, turns it into an object URL, and caches it in a
`Map` for this tab only (the server sends `no-store`, so decrypted
thumbnails never reach the disk cache). `slot()` limits how many run at
once, to leave browser connections free for navigation: 3 to show
thumbnails, 3 to make them, 5 in all, showing first. A 404 is remembered as
"no thumbnail"; other failures are retried later. `forgetThumbnails(drive?)`
revokes the URLs, and drops the full images kept too.

**What is kept in memory** (`kept.ts`). `Kept` holds what was used last, up
to a limit in bytes fetched, and lets go of what was used longest ago. All of
it goes on a reload, and `forgetThumbnails` drops it when a drive or
everything is locked; what a `keeper()` is still fetching then isn't kept.

| Kept | Limit | |
|---|---|---|
| Thumbnails | 64 MB | Not dropped to make room while on screen (`hold`, by `useThumbnailVersion`), so a page showing more goes over |
| Face pictures (`facePictures.ts`) | 32 MB | The same; fetched near the screen, in the same `slots.ts` line as thumbnails |
| Preview sheets (`sheets.ts`) | 64 MB | |
| Full images (`keptImages.ts`) | 50 MB | The viewer's and the feed's together; none over 16 MB as it arrived (a HEIC's JPEG) |
| Starts of videos (`player/bytes.ts`) | 64 MB | The engine's videos only |

HEIC/HEIF counts as an image (`isConvertedImage` in format.ts): the server
makes its thumbnail, and the viewer shows `api.previewUrl`, a JPEG the
server converts, instead of the file itself.

`hasThumbnail(entry)` says whether asking can succeed: the server says it
has one, or it is an image of 50 MB or less (which the server can make on
demand).

**Making.** After an upload, `sendDetails()` draws an image, a video
frame at `frameTime()` (a tenth of the way in, at least 3 s and at most
3 min, never past halfway), or a comic's (.cbz) first page in name order,
read from the zip's index with `zip.ts` (which takes a local `Blob` as
well as a URL), or audio's cover art, read from its tags with
`player/cover.ts` (Mediabunny: MP3, FLAC, M4A, Ogg, WAV), or a PDF's first
page, drawn by `pdf/` ([below](#pdf)), onto a canvas scaled to 320 px and `PUT`s it
as WebP (PNG where WebP encoding is unsupported). The server re-encodes
whatever it receives. This means Telegram is never asked for a file just to
thumbnail it.

A file opened in the viewer without one gets one: `sendPicture()` from the
image shown, `sendPdfPage()` from a PDF fetched whole (up to 200 MB), `sendVideoFrame()` from a hidden second player seeking to
`frameTime()` (so it doesn't matter where the user is watching), or, for
MPEG-TS, `sendFrame()` from the player once it gets there.
`regenerateThumbnail()` (**Regenerate thumbnail** in a file's menu) deletes
it on the server and makes a new one with `makeThumbnail()` (below): an
image up to 50 MB on the server, so the browser downloads nothing. `useThumbnailVersion()`
lets anything showing the old one load the new one.

**Make thumbnails** under a folder's name (with how many it lacks) runs `makeThumbnail()` on each image,
video, comic, PDF and audio file there without one, `MAKE_PARALLEL` (3) at a time. Images the server can thumbnail
(up to 50 MB) are left to it, so the browser doesn't download them; larger
ones, videos, comics, PDFs and audio are drawn from the server's copy, a video read only as far as its
frame (`preload="metadata"`), a comic or PDF only its index and first page (which the server fetches together:
`api.fileUrlAhead`), audio only its tags, whose song details (title, artist, album...) are
saved at the same time. **Read details of N songs** does the same for a folder's songs that
have none saved (`readSongDetails()`), found with one `POST /files/info`. The folder's **⋯** menu does either for everything
under it, subfolders included, from `GET /tree`; inside a folder it also hides it from Gallery or shows it again, or says which folder it is in hides it. Audio found to have no cover art is
remembered for as long as the tab is open (`hasNoCover()`), and marked on the server like any other file none can be made of: an
image the server can't read, a video its ffmpeg or this browser's player can't show, a damaged or locked PDF or comic. One that couldn't be fetched, or took too long, isn't marked. Those marked
(`thumb_failed`, and `sheet_failed` for previews) are left out too, unless the dialog that then opens first (`MakeDialog`) is told to include them; their own menu can also try again. The run is kept in `runs.ts`, not in the page, so it goes on when the folder is
left, at most one of each kind to a folder (previews can be asked for while thumbnails are being made): its bar is there again on coming back, and what went wrong is said then. It is a task
on the Tasks page too. **Stop**, locking the drive or closing the tab stops it. Files whose
thumbnail is cached on the server count as having one, and the server sends
those to Telegram itself.

In the listing, a thumbnail is asked for once its row has been drawn for
100 ms, so scrolling fast through a long folder doesn't queue up all it
passes. Thumbnails are fitted inside their box (`object-contain`),
and a video's, comic's, PDF's or audio file's carries a small badge (`KindBadge`) so it isn't
mistaken for a picture.

The same decode yields the file's details (dimensions, length, EXIF date
and camera, a song's tags, last-modified time), sent with one `PUT /files/{id}/info`.

## pdf/

`firstPage()` (`page.ts`) draws a PDF's first page in a worker of its own
(`worker.ts`), which runs PDFium (`@embedpdf/pdfium`, WebAssembly, loaded only
then) and ends with the page, or after 60 s (20 s for a local copy).

A PDF ends with its index, so the start of the file is rarely enough: PDFium
asks for the bytes it needs, synchronously, and the worker answers with range
requests (synchronous `XMLHttpRequest`) or slices of the local copy, a
mebibyte at a time, more when it reads on. A large PDF usually costs the
server two chunks from Telegram, the first and the last, fetched together
(`api.fileUrlAhead`), plus the one with the first page if it is elsewhere.
(pdf.js isn't used because it loads every page's entry, often spread over the
whole file, to open one.)

There is no thumbnail if it needs a password, is damaged, is 2 GiB or more, or
would take more than 64 MiB to draw (PDFium searches a damaged file from end to
end), nor if any read failed, as the page would have holes in it.

## fileinfo.ts

File details are only ever gathered for free: from the local copy while
uploading, from a preview already on screen, or by the server while making
an image thumbnail. Nothing downloads a file just to describe it.

`useFileInfo(drive, entry)` reads `GET /files/{id}/info` (database only).
`useLearn(drive, id)` returns a function that previews call with what the
media element found (`naturalWidth`, `videoWidth`, `duration`); it sends
only fields that differ from what is cached. `readExif(file)` parses the
date taken and camera from the first 256 KB of a local JPEG.
`songInfo(tags)` (`player/cover.ts`) turns mediabunny's tags into the
`title`, `artist`, `album`, `album_artist`, `track` and `disc` ("3" or
"3/12"), `year` and `genre` the server keeps.

## format.ts

Formatting and shared constants: `formatSize`, `formatDate`,
`formatDuration`, `formatLength` (media length), `formatDateTime`,
`typeName(name, size)` ("JPEG image"), `previewKind(name, size)` (image, video, audio, pdf, text,
archive, comic or none, by extension; `.ts` over 1 MiB counts as video, smaller as TypeScript),
`isTransportStream(name)`,  `PASSWORD_MIN = 8`, `DRIVE_NAME` (same pattern as the
server), and `driveUrl(drive, folderId)`.

## pages/DrivesPage.tsx

The home page: every drive as cards or a list, with a lock dial showing
whether it is unlocked. Opening a locked drive shows `UnlockDialog`.
An open drive's menu offers lock and its **Settings**; a locked one's, what
can be done without opening it: change or remove its password, WebDAV access,
and delete. Drives with WebDAV on carry a tag.

When a drive turns out to be locked (session idle, locked elsewhere), `DriveGate`
navigates here with `state: { unlock, from }`. The page opens the unlock
dialog straight away and returns to the page afterwards. The sidebar uses
the same way in: `{ unlock }` for a locked drive, `{ create: true }` for its
create button. After either `unlock`, the drive takes this page's place in the
browser's history, so Back goes to the page before it; a drive unlocked from its
card here is a new entry, and Back returns here.

## pages/SettingsPage.tsx

`/d/:drive/settings`, **Settings** under the drive in the sidebar and in its menu:
everything that can be set for a drive, in sections (Gallery, Music, Files, Drive).
Each `Setting` says how it is now and has the button that changes it, which opens
the same dialog as the page it is about (`FacesDialog`, `ContentSearchDialog`,
`LibraryDialog`, …), or goes there. It reads the same queries as those pages, so
both stay right, and its `WorkChip` shows all the drive's jobs. Renaming the drive
moves to its new address. Two switches (`Switch`, changed at once) say whether new
files are looked through for people, and by content, by themselves; while one is
off and files wait, that feature's row has **Look now**.

## pages/DriveDebugPage.tsx

`/d/:drive/debug`, only with `TGDRIVE_DEBUG`: what the whole drive is made of
(`GET /api/drives/{name}/debug`), from its settings or the **⋯** menu at its top. The
server counts by extension; the page groups those with `previewKind()` and says how
many of the files that could have a thumbnail (`canHaveThumbnail()`) or a preview do. Counted when
opened, on **Refresh** and when any of the work below is over, not kept or polled.

Each line of "What has been made" can make what is missing in the whole drive.
Dates, song details and video lengths are read by the server
(`POST /debug/read`), hashes with `HashDialog`. Thumbnails, and previews where the
server has no ffmpeg, are made by the tab, as a folder's are: `making.ts` has what
a run does to each file (`makeJobs`, `work`) and which files it is for
(`lookThrough`), for this page and `BrowserPage`.

`/d/:drive/debug/:nodeId` (`DebugPage.tsx`) is the one of a file or folder.

## pages/UploadsPage.tsx

`/uploads`, linked from the sidebar, which shows the percent stored, how many failed (red) and how many
are unfinished. The rows are those of `useUploadList()`: this tab's uploads, other tabs', and the
server's downloads from links and torrents, under **Failed**, **Unfinished** (the file has to be chosen again;
the page asks for those of every open drive, `adopt`), **Going on** and **Finished**. Pausing, resuming,
**Do next** and which files were started together come from the server's tasks, matched
by id (`UploadRow.task`); all else is done by the upload queue itself. **Clear** takes only finished rows off the list.
That also happens by itself when new uploads or downloads start here while nothing is going on (`clearOld`), so the
totals and the time count only the new ones. Failed and unfinished rows stay.

## pages/TasksPage.tsx

`/tasks`, linked from the sidebar: every task but uploads and downloads (`isUpload`), in one list
(`GET /api/tasks`, polled every second here; see `components/work.tsx`), those going on first, then those
that stopped. Each row shows the task's kind, drive, state, progress and
speed, and a button for each action the server says it takes
(`POST /api/tasks/action`). **Pause background work** by the title
holds rewriting, tag reading, hashing and video previews (`POST /api/tasks/hold`).
Tasks in locked drives are only counted.

Tasks started together are one row, which opens to them; its buttons send the action with the
group's id, and the server does it to each. For that, a run of video previews started in Files is given
to the server whole (`queueSheets` in `sheets.ts`) and then followed; stopping the run cancels its group.

A big upload has a task for each file, so each list draws its first 50 rows and
a button for more (`Rows` in `components/more.tsx`), as the Uploads page does.

## pages/TrashPage.tsx

`/d/:drive/trash`: what was deleted, newest first, 50 items to a page (`["trash", drive, page]`, `?page=`, with
`usePage` and `Pages` from `components/more.tsx`), to restore or delete for good. Items stay selected from page to
page; **Empty trash** is for all of it.

## pages/DuplicatesPage.tsx

`/d/:drive/duplicates`, from **Duplicate files** in the drive's menu and its settings: files
with the same contents, in groups (`["nodes", drive, "duplicates", page, scope]`, so
any change to the drive's files refreshes it). Copies are selected one by one,
or all but the oldest or newest of each group shown, or only the extras in the
same folder (the oldest in each folder stays, so copies in different folders are
left alone), and moved to the trash, with Undo. The last copy in a group can't be selected, and the server refuses
to trash it too. When files that could be copies have no hash yet, a note
says so and opens `HashDialog`; copies show as they are hashed.

All three views show one page at a time (`usePage` and `Pages` in `components/more.tsx`, `?page=`): 20 groups
of files, 10 pairs of folders or 10 similar groups, and only the first files of a long group until asked for all.
Files stay selected from page to page; the buttons that select many do so on the page shown.

**Find duplicates here**, in a folder's menu, opens the page for that folder and
those in it (`?folder=`). A checkbox adds the copies its files have elsewhere in
the drive (`&elsewhere=1`); the copies in the folder, or those outside it, can then
be selected at once. A button goes on to the whole drive.

**Folders** by the title (`?view=folders`, `components/FolderDuplicates.tsx`)
lists pairs of folders with files in common, those that share the most first,
each with a few thumbnails of what is only in one, in both, and only in the
other. **Merge…** opens a dialog that asks which folder to keep (the one with
more files, to begin with) and whether the other's own files move there or stay,
and shows every file that goes or moves (`POST /duplicates/folders/plan`) as
tiles that open in the viewer. Thumbnails load as they come into view. Undo sends back what the
merge answered with.

**Similar** (`?view=similar`, `components/SimilarFiles.tsx`) lists photos and videos that are alike but not
identical, in groups with the most to gain first. They need searching by content, which it offers to set up, and are looked
for only when asked. Opening one shows its group in the viewer, to compare with ← and →. The best of a group (most
pixels, then largest, then oldest) is marked; the rest can be selected at once, and one always stays. **Not alike** never
lists those pairs again. Both can be undone. **Looser / Usual / Closer** is how alike files have to be; photos the server
compared by their pixels (it has OpenCV) stay whatever is chosen.

## pages/GalleryPage.tsx

The drive's photos and videos (`/d/:drive/photos`), the folders they are
in (`/photos/folders`) and one folder (`/photos/folders/:folderId`, `root`
for the top of the drive), its albums (`/photos/albums`) and one album
(`/photos/albums/:albumId`), from `GET /gallery`, `/gallery/folders` and
`/albums`. The timeline leaves out folders hidden from Gallery.

A folder is a place of its own: on its page the tabs lead to the folder's photos, people
(`/photos/folders/:folderId/people`), folders (`/folders`) and albums (`/albums`, and `/albums/:albumId`), not the
drive's (`Tabs` and `useFolderWay` in `components/galleryBars.tsx`). The title is always the place (Gallery, the
folder, the person), and the tab says which part of it. It shows what is in it at any depth, or, with **This
folder only** (remembered), just what is right in it. On a person's page the tabs are Photos, Faces, People and Folders, and
stay with them. `root`, the top of the drive, has the drive's tabs.

What a page shows and how (filters, order, tile size) it gives as a list to `ViewControls`
(`components/viewControls.tsx`), which lays them out after the tabs, or behind one button where there is less room.
Folders, albums and people are searched by name in the browser (`useListSearch` in `components/search.tsx`), by the
server's own rules (`fuzzy.ts` is `backend/app/fuzzy.py` again: change both).

The Folders and Albums pages are in `components/places.tsx`, with the card they share (`PlaceCard`) and its **⋯** menu:
rename, open in Files, hide, move to the trash (with Undo), or delete an album. The Folders page
lists folders by their newest file or by name (natural order, then by where they
are; remembered as `tgdrive.photoFoldersByName`), either way round
(`tgdrive.photoFoldersReversed`). Hidden ones are left out until **Show hidden** (`?hidden=1`, `useShowHidden`,
the same for people), then listed below the others. A folder's menu in the file
browser, on its card, or once inside it, hides or shows it (`useHideFolder`). When some files aren't dated by
when they were taken, the timeline offers to read their dates on the server
(`POST /gallery/dates`), shows the job's progress while it runs, and
refreshes when it ends. New files are read on the way in, so this is
mostly for older ones. Newest first, or oldest first (`order` on
`GET /gallery`; the order menu beside Starred, remembered as
`tgdrive.photosOldestFirst` for the timeline, folders and albums alike),
under a heading per month
(months as the server counts them, in UTC), in square tiles whose size is
remembered apart from the browser's (`tgdrive.galleryTileSize`). Pages of
300 are fetched as the end of what is loaded nears (`useInfiniteQuery`),
and each tile's thumbnail only once it nears the screen (`Picture` in
`components/albums.tsx`), so a gallery of thousands opens at once. Of what is loaded, only the rows in or near view
are drawn, month by month (`VisibleGrid` in `components/VisibleGrid.tsx`, as the file browser's grid is), so
scrolling far doesn't slow the page down.

The Starred toggle beside All/Photos/Videos keeps only what is starred, or
in a starred folder (`starred` on `GET /gallery`), on the timeline, a folder
or an album.

The search box in the top bar (`/` focuses it) narrows the timeline, a folder or an album
to what matches (`q` on `GET /gallery`), still by date and with the other filters. As
in the file browser, the search lives in the URL (`?q=`), debounced by 250 ms; the last
results stay up while the next load.

**Content**, among the ways to search, looks for what is in the photos instead
(`?by=content`, `content` on `GET /gallery`), and **Find similar**, in the viewer and
in the selection menu, by a file (`?like=<id>`). Both show one section, best match
first, and a video opens at the moment found (`startOf`). `ContentSearchDialog`
(`components/ContentSearch.tsx`) opens when it isn't set up yet, and from the
**⋯** menu: choosing and downloading the model, turning it on in the drive, how far it
is, changing the model, previews for videos with no picture, and turning it off. Its **Minimum match** slider
(`useMinimumMatch`, `match` on `GET /gallery`) is remembered in the browser, for every drive. **Show weaker matches** under
the results lowers it for that search alone. A result's score shows on hover.

A click opens the viewer over everything loaded, with Star (`s`) and Move to
trash (Delete) for the file on screen (`onStar`, `onTrash`, passed by the gallery
and the file browser); trashing steps to the next file, and the Undo shows once the
viewer closes; with something selected,
or Ctrl or Shift held, it selects instead. The selection can be downloaded,
renamed (F2), moved, moved to the trash (Delete) or deleted for good
(Shift+Delete) as in the file browser, go into an album, out of the open one, be
starred, shown in its folder, or made the album's cover. However narrow the page,
a row holds at least 2 to 5 photos, by the tile size chosen, and 2 folders or albums. `AddToAlbumDialog` makes a new album
or picks one; the file browser's selection menu offers it too, when
anything selected is a photo or video.



The file browser for one drive and folder.

- **Listing**: `["nodes", drive, parent]`, as a list or grid (remembered in
  `localStorage`), drawn by `components/listing.tsx`. A whole row opens its
  item. In the grid, folders at the front are small tiles and the rest get a
  thumbnail. Only the rows in or near view are drawn (`useVisibleRows` in
  `components/rows.ts`), with padding in place of the others, so a folder of
  thousands stays quick. Anything that needs an item's place on the page asks
  the listing for it (`ListingHandle`) rather than the DOM, where it may not
  be. The browser's own find in page sees only what is drawn; search finds
  the rest.
- **Bars** (`components/browserBars.tsx`): the top bar has breadcrumbs, search,
  the details toggle and the drive's menu. Upload files, Upload folder and New
  folder are cards at the top of the folder; once those scroll out of
  view the top bar offers an **Add** menu, and narrow pages have it floating.
- **Tabs** (`filters.ts`): one per sort of thing in the folder or the results
  (folders, images, videos, …), with counts. A tab narrows `entries`, so
  selection, keyboard and the viewer's stepping stay within it. It resets
  when the folder changes.
- **Sorting** (`sorting.ts`, `components/SortMenu.tsx`): by name (natural
  order, so `2` before `10`), type (extension), size or date added, either
  way, always with folders first (search results by relevance too, so the
  grid's small folder tiles always lead); ties fall back to the name. Done in the
  browser, so the viewer, keyboard moves and bulk-rename numbering follow the
  order shown. Chosen from the menu beside the view toggle or by clicking a
  list column (again to flip it); remembered for every folder in
  `localStorage` (`tgdrive.sort`). Search results stay ranked by relevance
  unless a sort is picked, which lasts until the search ends.
- **Search**: the query lives in the URL (`?q=`), debounced by 250 ms, so
  Back returns to the results. Results replace the folder listing and show
  each match's folder path. A search covers the open folder and everything
  below it (`scope`); the button beside the match count widens it to the
  whole drive (`?in=drive`), until the search is cleared or another folder
  opened. `/` focuses the box. A search of the whole drive also shows, above the
  files, the people, photo albums, artists, albums and songs it finds, and the
  way to the same search in Gallery (`Finds` in `components/finds.tsx`): a few of
  each, then all of them, in Music for music. Gallery and Music offer that search with
  what was typed (`SearchAll`); pages without a search box (People, Duplicate files,
  Trash, Settings) have a button to it in the top bar (`SearchDrive`, which sends
  `{search: true}` as the location's state). How to search is chosen in the box (see `components/search.tsx`); by content, Enter goes to
  Gallery (`?by=content`), inside the same folder, and this isn't remembered here.
- **Starred** (`/d/:drive/starred`, `<BrowserPage starred />`): what is
  starred anywhere in the drive stands in for the folder, as search results
  do (`gathered`), each with its folder path, in the order starred unless a
  sort is picked. Items are starred and unstarred with the star on their row,
  tile or photo (shown on hover, and always once starred), from their menu
  or the selection's More menu. Where there is no room for that button (small tiles,
  folder tiles, narrow lists) a starred item has a star after its name. A search from there covers the whole drive. Nothing in the
  trash is listed.
- **Selection**: click with Ctrl/Cmd to toggle, Shift for a range; once
  anything is selected, plain clicks select too. Ctrl/Cmd+A selects all,
  Esc clears, Delete/Backspace deletes, F2 renames (one item in
  `NameDialog`, several in `BulkRenameDialog`). The actions float in the
  dock (`SelectionBar`), whose menu also has **Select all**, **Invert
  selection** and, for one item, **Advanced rename**.
- **Keyboard**: a highlight (`cursor`, an entry id, outlined) is separate
  from the selection. Arrows move it (Up/Down by a whole row in the grid, to
  keeping to the column: `rowAway`), as do Home/End and
  PageUp/PageDown; Shift extends the selection from the anchor. Enter opens
  the highlighted item (`openEntry`: folder, song, preview or download), Space
  selects it, Backspace or Alt+↑ goes up a folder, and typing letters jumps
  to the next name starting with them (repeating one letter cycles). Delete
  and F2 act on the highlighted item when nothing is selected. Back in a
  parent folder, the folder just left is highlighted. Enter and Space are
  left to a focused button or link. `?` lists all of this (`ShortcutsDialog`).
- **Bulk rename**: `BulkRenameDialog` gets each item with its folder, and
  the names of the folder's other items (only known for the folder shown;
  for search results the server checks). After renaming, the dock offers
  **Undo**, which sends the old names back in one `renameMany`.
- **Actions**: new folder, upload files, upload folder, rename, move (one or
  many), delete (one or many), download, preview, lock drive. A folder,
  or more than one item, downloads as a zip (`downloadZip`: `api.createZip`,
  then a link click on the `url` it returns), named after the folder or
  the folder being shown.
- **Drag and drop**: files and folders dropped anywhere in the window go to
  `uploads.enqueue` for the current folder.
- **Opening**: folders navigate; songs in the music library play; other previewable files open the `Viewer`;
  others download.
- **Starring the folder**: the star beside the open folder's name, filled
  when it is starred (`starred` from `GET /nodes`).
- **Details**: each item's menu has **Details**, which opens
  `DetailsDialog`. Each folder in its **Location** is a link, in the viewer
  and in Gallery too; the item is highlighted there (`show` in the
  navigation's state). On wide screens the panel button in the top bar
  shows `DetailsPanel` (remembered in `localStorage`): the one selected item,
  totals for several, or the folder when nothing is selected. When any
  of them are in the older format, a **Telegram** row says how many
  messages hold them (a pack of small files counts once, so a folder of
  90 small files may be in 2; for one file, whether it shares its message,
  "Shared with 81 other files", or is still waiting on the server for its
  pack; for several, how many are packed and how many waiting), and a
  **Storage** row says how many pieces are in the current and the older
  format ("5 pieces: 2 current, 3 older"). When all are current there are
  neither. Both rows come from one query, for the file
  (`["chunks", drive, id]`) or for the selection or folder, contents at
  any depth included (`["chunks", drive, "totals", ids]`), with **Rewrite**
  when some can be rewritten. It follows the rewrite as it runs.
- **Rewrite in new format**: in each item's menu and the selection's **⋯**
  menu. Queues the old-format pieces of the items, folders' contents
  included, onto the drive's one rewrite (resuming it if paused), and says
  how many in a toast. It shows only when the items themselves still have
  old-format pieces (`RewriteMenuItem` asks `["chunks", drive, "totals",
  ids]` as the menu opens, so a file rewritten since, by a rewrite or by
  being read, drops it), and only while the drive has old-format pieces or
  an unfinished rewrite (`["reformat", drive]`), as does **Storage format**
  in the drive's settings: new uploads are all in the current format, so once
  the old ones are rewritten they go away.
- **Rewrite in progress**: the `WorkChip` under the title, wherever it was
  started; **Details** opens `ReformatDialog`. `useRewrite` reads
  `["reformat", drive]` when the drive opens and on focus, every two seconds
  while the rewrite runs, and refreshes the `["chunks", drive]` counts when it ends.

One person's photos (`/photos/people/:personId`) are this page too, with the
person's actions, and **Not _name_** for the selection. **Other names…**
(`OtherNamesDialog` in `components/people.tsx`) is for what else they go by, shown under their
name. Each is saved as it is added or removed; **Done** also saves one typed but not added. Where a search finds someone by one of those, it says which (`foundBy`).
The **Folders** tab there (`/photos/people/:personId/folders`, `GET /gallery/folders?person=ID`) has the
folders they are in instead, until something is searched for, and `/folders/:folderId` after it their photos
right in one of them. Unlike `/photos/folders/:folderId/people/:personId`, that leaves out the folders inside it,
so it has as many as its card says.

## pages/FeedPage.tsx

`/photos/feed`: photos and videos one at a time, full screen, shuffled by a
seed picked as it opens (and again by Shuffle, or after its settings change),
or in order (`FeedOrderMenu`: date, name or size, and folder by folder), which
the browser remembers. Left for another page, each feed's order, seed and the
item on screen are held in memory for 30 minutes (`places`, and `gcTime` for
its pages), so opening it again goes on from there; a refresh starts afresh.
When the list changes, the item on screen stays on screen.
The slides are one CSS scroll-snap column, a screen tall each. Which one is on
screen comes from `scrollTop`, and only those two either side of it have their
media mounted. The video on screen plays muted, unless sound was turned on
(remembered in the browser), and loops. It is a plain `<video>`, not the
player (so its start isn't kept in the browser), and one the browser can't play offers the viewer instead. The server is
asked to fetch the next two videos' starts (`POST /files/{id}/ahead`). A video
whose shape isn't known yet sends it once its metadata loads. Down the side:
star, sound, add to album, open in the viewer, trash (with Undo), and Show in
folder, Download and Delete permanently. Keys: arrows, `j`/`k`, space, `m`,
`s`, Delete, Esc. `components/feed.tsx` is the settings dialog, opened from the
feed, the Gallery menu and Settings. With the feed on, the timeline has a Feed button.
`?folder=ID` is one folder's feed: a folder in Gallery has the button too, and
"Open in feed" (`FeedMenuItem`) is in the folder's menu there and in Files, in a row's menu in Files, and in
an unlocked drive's menu on the Drives page. `?starred=true` is what is starred:
the Feed button on Starred, and in Gallery with only starred showing.
Close goes back to wherever it was opened from.

## pages/PersonFacesPage.tsx

The Faces tab of a person (`/photos/people/:personId/faces`, and in a folder
`/photos/folders/:folderId/people/:personId/faces`): every face of theirs, sure or maybe, from `useFoundFaces` with
`person`. **Not _name_** takes those selected out, with Undo; the rest of the bar is as on the People page.

## pages/PeoplePage.tsx

Everyone found in a drive's photos, sorted by most photos, name, or similar
faces (`GET /people?order=alike`: groups that may be one person end up side by
side); the choice is remembered in the browser. **People here** in a folder's
menu in Files, or the People tab of a folder in Gallery, opens it for that folder and those in it
(`/photos/folders/:folderId/people`, and `/:personId` for their photos there). Anyone without a name can be
given one there. Several can be selected, as photos are, and given one name or
merged into someone there is (**Same person…**). Only the cards in or near view are drawn (`VisibleGrid`). `?show=named` leaves out those without a name. With
`?show=faces` it lists every face found instead, and with `?show=unnamed` those without a name, in a group or not, and with `?show=loose` those of
no one yet (`useFoundFaces` in `components/foundFaces.tsx`), to open the photo or
say whose they are. **Select all** there, and **Everyone here is…** on a
folder's page, fetch every face rather than only those loaded, and leave out
those already named or marked as no one; the selection bar can add them. Faces are listed by file, similar faces side
by side, or similar ones within each file (`order`, remembered). **Not a face** in the selection bar removes them, with
Undo, and **What you said isn’t a face** in the page's menu (`?show=removed`) lists those, to put back. **Look
again…** (`LookAgainDialog`, also in the details of a file and, as **Look for faces again…**, in the menu of
selected photos) looks for faces afresh, in high resolution or by thumbnails. What it shares is in `components/people.tsx`:
`useFaces` (how far finding them is), `FacesDialog` (setting it up, for the
whole drive or some folders, and later the progress), `WhoDialog` (a name, or someone there is, the closest match first by
`GET /people/likeness`; choosing
someone for a whole person merges the two, after asking) and `FilePeople`, the
faces in one file, which the details show for photos and videos. **Name several** there
selects faces, those without a name to begin with, to give them one name or mark them as no one.
A blurry face looks the same everywhere: `FacePicture` with `maybe` has a dashed ring and a
"?", its label is "Maybe Ayush" (`faceName`), and `whyMaybe` says where it was seen. `PersonPicture`
shows someone by their cover, as a maybe if they are in no photo for sure.
The People page lists whoever is less certain (`sure: false`) in a section of their own. A person's
photos are those they are in for sure, below a row of the faces that are maybe theirs, each with ✓ and ✗
(`MaybeStrip` in `components/maybeFaces.tsx`). A toast can undo each answer, the last first
(`useUndo`, `POST /faces/maybe`). **Choose their picture…** (`ChoosePictureDialog`) lists their faces to show them by one. For one in a video,
`FrameDialog` asks whether to get the frame, where the server has ffmpeg. Either closes at once: the sharper picture is a task
(`cover`), and `usePeople` asks again every 2 seconds while someone's is on its way (`getting`). Naming someone
by a blurry face makes that face theirs for sure (`confirmShown`).
**Review all** (`?show=maybe`, `MaybeReview`) lists them all
with `useFoundFaces`, to say yes or no to several, or to have the photos read in full
(`POST /faces/check`). Someone less certain has no such row: all their files show. Both lists'
queries are under `["people", drive, "found"]`, so `useRefreshPeople` refreshes them. The tabs and
top bar are in `components/galleryBars.tsx`. The **People** tab is left out
where `TGDRIVE_VISION` is off.

## music/ and pages/MusicPage.tsx

A drive's music library (see [music.md](music.md) for the plan).

- **`player.tsx`**: `PlayerProvider` owns one `Audio` element for the whole
  app, and the queue: `Queued` entries (drive and `Song`, with a key of
  their own so a song can be queued twice), where in it, the order before
  shuffling (`original`, so shuffle can be turned off), repeat. `usePlayer`
  gives the actions (play a list from a song, play next, add to queue,
  jump, remove, move, clear upcoming, shuffle, repeat, volume); `useClock`
  the time, length, buffer and playing state, from a small store so only
  what shows them re-renders. The queue and position are saved in
  `localStorage` (`tgdrive.music.player`) and come back paused. A song that
  won't play is skipped, up to five in a row (a locked drive fails them
  all). Once a song plays, and whenever the queue around it changes,
  the start of the next two songs is fetched into the server's cache
  (`api.fetchAhead`): about 30 s of the next and 10 s of the one after
  (from each song's size and length, at least 256 KB), so two skips in a
  row both start at once. Once a song plays, the server is also asked to
  bring all of it into its cache (`api.cacheFile`), and how much is there
  is polled every 1.5 s until it all is (or nothing changes for 10 polls).
  The seek bar shows that (as a share of the file's bytes, standing in for
  time) under what the browser itself holds; hovering says how much is
  ready. The clock follows `seeking` as well as `seeked`, and `seek` sets
  the time at once, so the bar doesn't jump back to where it was while the
  browser fetches the new place.
  Media Session gives the lock screen and media keys the song, its cover
  and the controls. Another media element starting on the page (the
  viewer) pauses the music. `usePlayReports` measures the time actually
  heard (steps between time updates; seeks don't count) and reports each
  play to the server for the history: every 30 s while playing, on pause,
  when the song ends or changes, and by `sendBeacon` as the page closes. A
  play starts when the song first plays, and plays under 5 s aren't sent.
  Only the kind of source goes ("album"), not its name.
  `useQueueSync` keeps the server's copy of the queue: `play` starts a new
  one (sent 2 s later as `POST /queues`; the server decides whether it is
  new or the same source again), and changes after that are sent as
  `PATCH` once they have stopped for 2 s, only what changed. Where playback
  is goes on pause, every 30 s while playing, and with `keepalive` as the
  page closes. `origin` goes up whenever the queue is replaced, so a reply
  about the one before is ignored. On load, and from the music page
  (`syncFrom`), the server's copy replaces this browser's when its
  `revision` is newer and nothing is playing, unless this browser has a
  queue it never sent. `resume` loads a past queue. A queue whose songs
  come from more than one drive stays in this browser.
- **`HomeViews.tsx`**: the Home tab (the mixes, with a button to make them
  again; recent listens and queues; the top albums and artists of the
  last 30 days; albums added last; with no history yet, a hint to import
  from Namida) and a mix's page. Both send the song this player plays,
  for Supremacy.
- **`NamidaImport.tsx`**: importing a Namida backup: choose the zip, see
  what matched (and the paths that didn't), optionally a prefix to check
  again and whether to take Namida's settings, then import. Opened from
  the Home page's hint and the library dialog.
- **`HistoryViews.tsx`**: the History tab (a year's calendar shaded by
  listens, where a day can be chosen; listens by day, newest or oldest
  first; remove one from the history) and the Stats tab (7 days, 30 days,
  a year, all time or chosen dates: listens, time, days with music, a bar
  chart of time per day, or per month over long ranges, with a table
  view, and the top songs, albums, artists and genres).
- **`pieces.tsx`**: tiles, grids, headings, the hero at the top of an
  album, artist, playlist or queue, a mosaic of four covers, sort and
  paging controls the music pages share.
- **`PlayerBar.tsx`**: the bar and the Now playing panel, showing the
  queue (drag to reorder, save as a playlist) or the lyrics (opened from
  the bar's lyrics button): synced lyrics light the line being sung and
  keep it in view, and choosing a line seeks to it; plain ones are text.
  Lyrics are cached under `["lyrics", drive, song]`, outside `["music",
  drive]`, so a star doesn't fetch them again. On narrow screens the bar
  shows a thin progress line, and the queue panel opens with the cover,
  seek bar and full controls on top.
- **`marks.tsx`**: the favourite heart (`StarButton`, `useStar`: shown at
  once, put back if the server refuses), five-star `Rating` (choosing the
  one set clears it), and `AddToPlaylistDialog` (an existing playlist, or a
  new one made with the songs).
- **`CollectionViews.tsx`**: the Playlists tab (Favourites first, then
  playlists, the one changed last first, smart ones marked; new playlist,
  new smart playlist; import an M3U, with a report of entries not found),
  a playlist (play, edit name and description, export M3U, delete; drag
  songs to reorder, remove from the menu; a smart one shows its rules in
  words, is edited in `SmartDialog`, and can be saved as a playlist that
  no longer changes), Favourites (starred artists, albums and songs), the Queues tab
  (newest first, the current one marked; star to keep, resume where it
  was) and a queue (resume, save as playlist, delete after confirming).
- **`SmartDialog.tsx`**: making or editing a smart playlist: its name,
  match all or any, rule rows (a field, then what that field asks for),
  the order and an optional limit, with what the rules pick shown a moment
  after they change (`POST /playlists/preview`). `describeRules` puts rules
  into words. `AddToPlaylistDialog` leaves smart playlists out.
- **`YearView.tsx`**: Your year (`/music/year/:year`, linked from the
  Stats tab; earlier and later years with listens either side): totals,
  highlights (first song, longest run of days, busiest day and month, when
  you listen most), bar charts of time per month and listens per hour with
  tables, the top songs (play, save as a playlist), artists and albums,
  each month's song, songs new to you and the top genres.
- **`SongList.tsx`**: rows of songs; choosing one plays the whole list from
  it. `SongMenu`: play next, add to queue, add to playlist, play similar
  songs (the song and up to 50 like it, as a queue of its own), favourite,
  extra items a list adds (remove from playlist), go to the album or an
  artist, show in folder, and the rating. A heart marks favourites; with
  `onMove` rows can be dragged to a new place. Rows, the player bar, the queue and history name a song's
  artists as the library split them (`artistNames` in `links.ts`), not the
  tag as written, so a change to the separators shows everywhere.
- **`LibraryDialog.tsx`**: setting the library up or changing it: folders
  (picked by walking the drive; at the top, the whole drive), how artists and genres are split, the
  shortest song and smallest file, what counts as a listen, the two mix
  settings, importing a Namida backup, and whether to read the tags of songs
  that have none, which the server does (it costs a couple of ranged reads
  from Telegram per song).
- **`Cover.tsx`**: a song's thumbnail as a cover, through `thumbs.ts`.
- **`pages/MusicPage.tsx`**: `/d/:drive/music` with tabs for home (the
  default), albums, artists, songs and playlists, and genres, queues, history and
  stats under **More** (songs also sort by most played, last played and first played);
  `/albums/:id`, `/artists/:id`, `/genres/:name`, `/playlists/:id`,
  `/queues/:id`, `/mixes/:id`, `/year/:year`, `/favourites`; `?q=` searches. Albums and artists have a heart, albums a
  rating. Long lists page in 300 at a time as they
  scroll. Without a library it offers to set one up. An `Offer` shows songs still without tags, to read them, and a
  `WorkChip` how far the reading is.

## components/Sidebar.tsx

On every page, as part of `Shell`: every drive, with the folder tree of
unlocked drives, then **Lock tgdrive** and the settings (appearance, master
password) at the foot. It collapses to a rail of icons (`tgdrive.rail`). Folders load
lazily (`["nodes", drive, id]`, only when expanded), sharing the cache with
the main listing. Above its folders an open drive has its parts: **Files** (the
top of the drive), **Gallery**, **Music**, **Starred**, **Trash** and **Settings**; the rail shows
their icons under the drive the page is in. That drive is open while the page is in
it, unless closed by hand. Other drives, and folders, open only by their arrows,
which is remembered in the browser (`tgdrive.expanded`: drive names and folder
ids). What is highlighted is the part being viewed, or in Files the folder; if its row
doesn't show, the closest folder above it that does. The locate button beside
"Drives" (shown inside a folder) opens the tree down to the folder being viewed
and scrolls it into view.
Clicking a locked drive goes to the drives page to unlock it. An unlocked
drive with its own password has a lock button on its row (on hover with a
mouse), which leaves the drive first if it is being viewed.

## components/driveDialogs.tsx

| Component | Does |
|---|---|
| `NewPasswordFields`, `checkNewPassword` | Password + repeat, minimum length |
| `UnlockDialog` | Drive password, or reset with the drive's recovery key |
| `CreateDriveDialog` | Name, and optionally a password |
| `RenameDriveDialog` | Renames the drive; the page that opened it then re-points queued uploads with `uploads.renameDrive` |
| `RecoveryKeyDialog` | Shows a recovery key once, with copy, and requires confirming it was saved |
| `DrivePasswordDialog` | Add, change or remove a drive password |
| `MasterPasswordDialog` | Change the master password |
| `DeleteDriveDialog` | Type the drive's password (or the master password) to delete it |
| `WebDavDialog` | WebDAV on or off for a drive. Turning it on (or making a new password) asks for the drive's password, or the master password, and a read-only choice, then shows the address, user name and generated password once. Warns when the page is on plain HTTP away from localhost. Reads `["webdav", drive]` |
| `HashDialog` | **File hashes** in the drive's settings, and from the duplicates page: how many files have no content hash and how many of those could be copies (same size as another file), and hashing either, with progress, pause, resume and stop. Polls `["hashes", drive]` every two seconds while it runs |
| `ReformatDialog` | **Storage format** in the drive's settings: how many chunks are still in the old format, and rewriting them all, with progress, pause, resume and stop. The work runs on the server, so the dialog can be closed. Polls `["reformat", drive]` every second while it runs |
| `CopyButton`, `CopyRow` | Copies text and says "Copied" for two seconds; `CopyRow` is a label, the value and its button. Used by the recovery key, WebDAV and music apps dialogs |

## components/MusicAppsDialog.tsx

`MusicAppsDialog`, **Music apps** in a drive's settings: the sign-ins of music
apps that use the drive through the Subsonic API. It shows the server's
address, the API keys (each with when it was made and last used, by which
app and from where, and first used), and the optional password for apps.
Making a key and showing one again ask for the drive's password (or the
master password); the key is then shown with the address and how to sign
in (as `apiKey`, or the drive's name and the key as the password, with
Namida's legacy sign-in). Revoking asks for a second click. Warns when the
page is on plain HTTP away from localhost. Reads `["music-access", drive]`.

## components/fileDialogs.tsx

| Component | Does |
|---|---|
| `NameDialog` | New folder / rename |
| `DeleteNodeDialog` | Confirms deleting one or many entries |
| `MoveDialog` | Folder picker to move entries into: up and down go through the folders, Enter opens one, the left arrow or Backspace goes back up. Its search box finds folders anywhere in the drive (not those being moved, nor what is in them); picking one opens it there |

## components/BulkRenameDialog.tsx and rename.ts

Renaming many items at once. `rename.ts` is pure: `plan(items, settings,
others)` runs an ordered list of rules over each name and says, per item,
the new name and what would stop it (empty, a slash, too long, two items
landing on one name, or a name already taken in the folder). The dialog
re-runs it on every change for the live preview (first 400 rows drawn,
changed part marked), and sends only changed names, in one
`api.renameMany`, which the server applies all or none.

| Rule | Does |
|---|---|
| Find and replace | Plain text or regular expression (`$1`, `$<name>`, `$&`), match case, whole words, first or every match |
| New name from pattern | The name from tokens; keeps the extension unless the pattern uses `{ext}` or `{full}` |
| Insert text | At the start, the end, or a position from either end |
| Remove characters | First N, last N, or N from a position |
| Number | Start, step, padding (or fit the largest), 1/a/A/I styles, before, after or instead of the name |
| Change case | Title, sentence, lower, upper, swap, camel, Pascal, snake, kebab |
| Clean up | Trim, collapse spaces, `_`/`.` to spaces, drop bracketed text, strip accents, spaces to `_`/`-`/`.` |
| Extension | Lower, upper, change or remove (the name only; nothing is converted) |

Most rules can work on the name, the extension, or both. Text fields take
tokens: `{name}`, `{ext}`, `{full}`, `{n:pad:start:step}`, `{count}`,
`{parent}`, `{date}` / `{taken}` / `{modified}` / `{created}` (each with an
optional format such as `{date:YYYY-MM-DD}`), `{width}`, `{height}`,
`{duration}`, `{camera}`, `{size}`, and `|upper`, `|lower`, `|title`.
Tokens needing file details fetch `["info", drive, id]` only when used.
Numbering follows the list, name (natural order), date, upload date, size
or type, optionally reversed and restarting in each folder.

Rules can be turned off, reordered, duplicated and removed. The last rules
used are remembered in `localStorage` (`tgdrive.bulkRename`), and named
presets under `tgdrive.bulkRename.presets`.

## components/viewer.tsx

`Viewer` is a full-window `<dialog>` that steps through the previewable files
of the listing (or search results) it was opened from.

- **Header**: name, size, "3 of 12", Details toggle (`i`; the panel is
  `EntryDetails`, remembered in `localStorage`), Download, Close (Esc).
- **Stepping**: ← / → buttons and keys, and a horizontal swipe on touch
  screens for images, audio, comics and zips. Keys are left alone while a
  media element has focus, so its own seeking keys still work. The video
  player takes the arrows too; Shift+← / → steps past it. `[` / `]` always
  go to the previous or next file, whatever is open: past a video's seeking
  and a comic's remaining pages, even with a video focused.
- **Full size**: what is shown takes all of the window but the header, scaled
  up if it is smaller.
- **Controls fade** (`useIdle`): a reader's page bar and the player's controls
  fade out 2.5 s after the pointer last moved, and come back when it moves or
  is tapped. They stay while the pointer rests on one (anything marked
  `data-control`) or one has keyboard focus. The ← / → buttons appear only
  while the mouse is over them; without a mouse, or in a narrow window, they
  fade like the rest (the `mouse:` variant in `index.css`).
- **What it shows**: images, video, audio and PDF (iframe) through
  `?inline=true`, which the server honours only for safe types. Video has
  its own player ([below](#componentsplayertsx-and-player)). Audio shows the
  song's cover, title, artist, album, year, track and genre above the browser's
  controls: `songTags()` in `player/cover.ts` reads them from the file (only
  the part that holds them) while it starts playing, and saves them with
  `useLearn` so the details panel shows them too. Text fetches
  the first 512 KB with a `Range` request; code is coloured by
  highlight.js (`highlight.ts`, its common languages, loaded only when a
  code file opens; up to 256 KB), with the colours in `index.css`. Files the browser can't decode say so and offer the
  download.
- **Zips** (`zip`, `jar`, `apk`): `listZip()` in `zip.ts` reads the
  last 64 KiB (the end record and usually the whole central directory), and
  the directory itself if it starts earlier; ZIP64 adds at most one more
  read. So listing costs the server one or two chunk fetches from Telegram,
  however large the archive. Entries are shown as folders you can step
  into, with sizes, dates and a lock on encrypted entries. If the zip holds
  images or videos, "View N items" (or clicking one) opens the ones in the
  folder being shown, not those of the folders inside it, in the same
  reader as comics. Any other file opens on its own (`ZipFile`): unpacked
  whole with `readZipEntry()`, then shown as text or coloured code, a PDF,
  audio or an image, or offered to save. The list takes the keyboard:
  Up/Down (and Home, End, Page Up/Down) move a highlight, Enter opens it,
  Backspace or Alt+Up goes up a folder (keeping the one left highlighted),
  and Backspace from a file or the reader comes back to the list. Left and
  Right still move between the drive's files. A zip always opens on its list.
- **Comics** (`cbz`): the same index gives the page images (sorted by name,
  skipping `__MACOSX` and dot files). `readZipEntry()` fetches one page with
  one range request and inflates it with the browser's
  `DecompressionStream("deflate-raw")`, so the file is never downloaded
  whole. Two pages are read ahead once the current one is in. Arrow keys,
  swipes and tapping either half of the page turn pages, and only move to
  the next file past the last page. A slider jumps anywhere. The page
  reached is remembered per file in `localStorage`. Page images are cached
  as `["zipPage", drive, id, path]` for 30 s after they leave the screen.
- **Reading modes** (remembered in `localStorage` as `tgdrive.readMode`):
  one page at a time, or scrolling down through every page, with gaps or
  without (for webtoon-style strips). Scrolling loads only the pages within
  a screen's height of the view (`IntersectionObserver`); the rest keep the
  shape they had, or the first known page's, and the browser's scroll
  anchoring keeps the view still as they load. The page a third of the way
  down the screen is the current one; ← / → jump a page.
- **Page size** (the reader's sizing menu, remembered in `localStorage` as
  `tgdrive.pageSize`, separately for turning pages and for scrolling): fit
  page, fit width, fit height, fill page (covers the screen, the rest
  scrolls) or original size. Fit page, width and height take a size as a
  percent of the screen. "No wider than the original" caps images and videos
  at their natural width, so small ones aren't enlarged; it is off by
  default and set for each fit on its own. The page box is a
  size container, so widths are CSS like `min(100cqw, 141cqh)` worked out from
  each page's natural size (`pageWidth()`); pages not yet seen use the first
  known page's shape. Pages larger than the screen scroll, from the top left.
- **Videos in zips**: a stored (uncompressed) entry is a plain byte range
  of the zip. `zipEntryStart()` reads its local header to find where, and
  the video plays from `/files/{id}?offset=…&length=…&filename=…`, which
  the server serves as a file of its own, ranges and all, so it streams and
  seeks. A deflated entry is unpacked whole into a blob first, with
  progress; past 256 MB, or while scrolling, only when asked.

## videoHost.ts and components/VideoKeeper.tsx

A video opened in the viewer plays on while you use the rest of the app, if it
is put picture in picture. For that it isn't the viewer's: `VideoKeeper`, beside
the routes, draws it (`VideoPreview`) through a portal into an element of its
own, and the viewer's `VideoSlot` only holds that element. `videoHost.ts` keeps
which video it is, and there is at most one.

- **Going away**: on `enterpictureinpicture`, from the player's button or the
  browser's menu, the element moves to a hidden corner of the page and the viewer closes.
  The same `<video>` carries on, so nothing is loaded again.
- **Coming back**: "Back to tab" opens a viewer over whatever page is open, with
  the files the first one had, and puts the element in it. It has no Star or Trash, as
  those belong to the page it was opened from. Opening the same file does the same, in the page's own viewer.
- **Ending**: closing the window ends it. Browsers don't say which button was
  pressed, but closing pauses the video just before, and "Back to tab" doesn't. One
  that was already paused comes back to the tab either way. Another video,
  locking the drive or the vault, and reloading the page end it too.
- **Sound**: other media that starts to play aloud pauses it, and the feed is silent beside it.

Chrome keeps the window open when its element leaves the page, so it is always
closed by hand (`closeWindow`). With two viewers open, one over the other, only the top one takes keys.
A video inside a zip isn't kept this way: it ends with its viewer.
Subtitles are drawn over the video by the page, so the window doesn't show them.

## components/player.tsx and player/

`VideoPlayer` draws its own controls: a seek bar that shows what is in
memory, how many seconds are buffered, volume, subtitles, audio track, speed,
picture in picture and full screen. Keys while it has focus: Space or `k`,
← / → (5 s), `j` / `l` (10 s), ↑ / ↓ (volume), `m`, `c` (subtitles off, or the last ones back on), `f`,
Home, End; the buttons' tooltips name them. Dragging the seek bar seeks once, where it is let go. Volume and the
language last chosen for sound and for subtitles are kept in `localStorage`.

There are three ways a video reaches the `<video>` element:

| Way | For | Read-ahead limited by |
|---|---|---|
| Engine | MP4, MOV, MKV, WebM whose video codec Media Source takes | `engine.ts` |
| mpegts.js | `.ts`, `.m2ts`, `.mts` | Its `lazyLoad` options: 60 s |
| `<video src>` | Whatever those can't play | The browser |

When one fails as unplayable, the last is tried from the same place. A network
failure isn't that: it shows "Try again".

**engine.ts.** Browsers play only a file's first audio track and decide
themselves how much to read ahead. So the file is taken apart with Mediabunny
and the chosen tracks are appended to Media Source buffers, one `Feed` each.
Reading ahead stops at 60 s or 64 MB, whichever comes first (but not under
10 s), and at 1 s before playback is first asked for. About 20 s behind the
playhead is kept, cut at a keyframe. A browser whose quota is smaller gets less.
Changing the audio track restarts only the audio feed, then seeks to the same
place: otherwise Chrome joins the new track onto decoded frames of the old one,
up to 85 ms out.

**bytes.ts.** Range requests in 1 MB blocks, growing to 16 MB when reading on
(one Telegram chunk), keeping the last 48 MB. A video's first 4 MB, and the first
4 MB of an MP4's index if that is at the end, stay once it is closed
(`videoStarts`), so opening it again starts at once. Seeking drops requests
nobody is waiting for. Failures are retried three times.

**fmp4.ts** writes the fragments; Mediabunny makes the header. Its own
fragments run from keyframe to keyframe, which can be ten seconds.

**Audio the browser can't play** (AC-3, E-AC-3, DTS, TrueHD, PCM, ...) is
decoded with WebAssembly, mixed down to stereo, and passed on as FLAC
(`flac.ts`). WebCodecs could encode Opus, but exists only over HTTPS.

**Subtitles** are drawn over the picture from cues: SubRip, WebVTT, ASS/SSA
(line breaks, bold, italic, alignment and position; no colours, fonts or
karaoke) and MP4 timed text. `mkv.ts` and `mp4.ts` read embedded tracks from
the stretch of file just fetched for the picture, so nothing more is
downloaded. Files next to the video (`Film.srt`, `Film.en.srt`) are offered
too. Picture subtitles (PGS, VobSub) are listed but can't be shown.

## components/ui.tsx and LockDial.tsx

Small shared pieces: `Button`, `Field`, `ErrorNote`, `Dialog` (native
`<dialog>`), `Menu`/`MenuItem`, `PageHeader`, `ViewToggle` and
`useSavedView`, and `useSubmit()` (busy and error state for a form action).

`Dialog` starts with the focus on what has `data-autofocus` (or `autoFocus` on a
`Field`), else on the first button in `DialogActions` that isn't
`variant="danger"`, so Cancel, never on the ✕ if there is anything better. If
what had the focus goes away (a dialog that changes its content) it is
placed again, and closing gives it back to what opened the dialog. Left and right
move between the buttons in `DialogActions`; `arrowKeys` does the same for lists.

`LockDial` is the combination-lock icon whose knob turns when a drive is
unlocked.

## index.css

Tailwind entry point plus the colour tokens (`--paper`, `--surface`,
`--ink`, `--muted`, `--line`, `--teal`, `--brass`, `--danger`) used across
the components, with a second set for dark mode.
