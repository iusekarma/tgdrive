# Plan: uploads in the sidebar, one look for every page, better search

Status: agreed on 2026-12-31. Written against commit `defb85f`.
Tick steps off as they are done. Delete this file once all are, and the docs describe the result.

## Steps

- [x] 1. Shared pieces: the search box and its loader, one toast, one empty state, one page header
- [x] 2. Uploads in the sidebar, with a page of their own
- [x] 3. Gallery, with the minimum match for content search
- [ ] 4. Face pictures in the background
- [ ] 5. The remaining pages

Each step is a commit of its own.

## 1. Shared pieces

**Search box**, the same in Files, Gallery and Music:

- Focusing it (`/`) opens a row under it: **Exact names**, **Similar names** (fuzzy), **Content**.
  This replaces the two small buttons in the box. Only Gallery and Files offer Content.
- `/` in the empty box goes to the next choice. An icon in the box always shows which is on.
- The choice is remembered in the browser. A link's `?by=content` wins over it.
- In Files, Content isn't remembered: Enter shows the results in Gallery, inside the folder being viewed.
- Content that isn't set up opens its setup.

**Loader:** the magnifier is a spinner from the first letter typed until the results for it are in. Old
results stay, dimmed. A first search shows placeholders. Folder pickers have it too.

**Others:** `Notice` (a message with Undo and Dismiss), `Empty`, the skeletons and `PageHeader`
(picture, title, a line of fixed height, actions).

## 2. Uploads

- Sidebar: an **Uploads** row above Tasks, with percent done while uploading and a red count of failures.
  In the rail, an icon with a progress ring.
- `/uploads`: all the floating panel does (overall progress, speed, time left, cancel all, retry, resume,
  failures, other tabs' uploads, link downloads), in rows that look like those of Tasks. Torrents too.
- Tasks no longer lists or counts uploads, link downloads or torrents.
- Starting an upload shows "Uploading 12 files · View". On phones the menu button has a progress ring.
- Gone: the floating panel, its badge, and `--uploads` / `--uploads-side`.
- Stays as it is: the queue, retries, and questions about files already there. They sit above the router,
  so uploads go on from page to page.

## 3. Gallery

- The title is always the place (Gallery, the folder, the person); the tab says which section.
- The first tab is **Photos**, not a second "Gallery".
- The same search box on every tab, searching what the tab shows.
- Actions sit by the title. The tab row holds only filter, order and size, as one set of controls that
  folds into `ShowMenu` at the same width everywhere.
- One "Show hidden" for folders and people. Hidden folders are no longer listed twice.
- One card for folders and albums, with a ⋯ menu (rename, hide, delete, open in Files). People stay round.

**Minimum match**, for content search and Find similar:

- A slider from More results to Closer matches in the **Search by content** dialog, not in the tab row: it is
  set once, for every drive. Remembered in the browser. The middle is today's result.
- **Show weaker matches**, at the end of the results or when there are none, loosens it for that search only.
- Relative to the model's own floor (`text_floor`, `like_floor`), as raw scores differ between models.
- It must move the spread below the best match too (`TEXT_SPREAD`, `LIKE_SPREAD` in `vision/search.py`),
  or lowering the floor often changes nothing.
- Each result shows its match on hover.

## 4. Face pictures in the background

- `PUT /people/{id}/cover` saves the face and answers at once. The sharper picture, from the photo or the
  video's frame, is fetched after that on the server.
- It is a task ("Getting a sharper picture of Anna"), with Retry if it fails. The small picture shows until then.
- Another face chosen meanwhile wins (`sharpen_cover` already checks this when it stores the picture).
- The question whether to get a video's frame stays: it reads part of the video from Telegram.

## 5. The remaining pages

- Tasks, Activity and Duplicates get the same header as the others.
- Two widths in place of five: full for browsing, narrow for lists and settings.
- Music uses the shared empty state and placeholders in place of "Loading…".
