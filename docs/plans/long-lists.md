# Plan: pages that show a lot at once

Status: written on 2027-01-01, against commit `37a1940`. Built: Duplicates, Trash, People and Gallery photos.
Left: what is under "Left to do", which is suggested, not agreed.
Delete this file once it is done and the docs describe the result.

## Why

Some pages loaded and drew everything they had, or kept growing with "Show more". With thousands of
items, the browser slows down. There are two ways out, and which one fits depends on the page:

- **Pages** (`usePage` and `Pages` in `components/more.tsx`), for lists gone through item by item. The server sends
  only the page shown. The page is in the address (`?page=`), so Back returns to it.
- **Drawing only what is near the screen** (`VisibleGrid` in `components/VisibleGrid.tsx`, over `useVisibleRows`),
  for grids that are scrolled. Every tile has to be as tall as the others. The browser's own find sees only
  what is drawn.

## Built

| Page | Before | Now |
|---|---|---|
| Duplicates, files | 100 groups, growing | 20 groups a page, the first 10 copies of each |
| Duplicates, folders | 50 pairs, growing | 10 pairs a page |
| Duplicates, similar | 50 groups, growing | 10 groups a page, the first 12 files of each |
| Trash | everything | 50 items a page |
| People | everyone drawn | only those near the screen |
| Gallery photos | all that was loaded stayed drawn | only those near the screen, in each month |

- `GET /duplicates`, `/duplicates/folders`, `/similar` and `/trash` take `offset`. `/trash` also takes `limit` and
  answers with `total`; without `limit` it still gives everything.
- On Duplicates and Trash, files stay selected from page to page. Buttons that select many do so on the page shown.
- The file browser's grid uses `VisibleGrid` too.
- Sections with a `VisibleGrid` turn scroll anchoring off. Otherwise the browser moves the page while the grids are
  measured, and Back loses its place.

Checked in Chromium on a temporary drive: 700 photos drew 100 to 190 tiles, and 900 made-up people at most 96 cards.
Not checked: a real library, and the Similar view in a browser (its server side has tests).

## Left to do

### First

1. **Select duplicates in all pages.** "Select all but the oldest" covered 100 groups or more and now covers 20, so a
   big cleanup takes longer. Offer it for every page, and say how many files and how much space before
   anything goes. Not for Similar, where nothing is to be selected across every group (see
   [near-duplicates.md](near-duplicates.md)).
2. **The hang at shutdown.** `tests.test_gallery` sometimes never ends: the app doesn't finish stopping. It happens on
   `37a1940` too, so it is older than this work. The log has a thumbnail being saved and a database backup
   around then; the cause isn't known. Find out whether the real server can hang on a restart.
3. **Don't work duplicates out again for every page.** Each request groups the whole drive again, and Similar asks
   every 3 s while photos are compared. Keep the result until the drive changes. Measure it on a big drive first.

### Pages still heavy

4. **Music:** playlists, mixes, saved queues, artists, Favourites, Songs, and the player's queue (up to 2,000 songs).
   `SongList` could draw only the rows near the screen; dragging to reorder has to keep working. The Albums and
   Artists grids keep what they loaded as well, and Genres draws everything.
5. **Gallery's Folders and Albums,** and a person's folders: `VisibleGrid` should fit as it is.
6. **All faces, No name and Not grouped** in People: some labels take two lines, so the cards need one height first.
7. **A file's debug page** has a row for each chunk. It only matters for very large files.

### Smaller

8. **Trash:** select everything on the page.
9. **First load:** the build warns of files over 500 kB. See what is in them before splitting anything.
10. **Tests for similar files** are skipped where OpenCV isn't installed, as in `backend/.venv`, so a break there
    goes unnoticed.
