# Plan: copies that aren't identical

Status: agreed on 2027-01-01. Built: photos compared by their pixels (stages 1 and 2), and the page (stage 4). Left:
videos compared by their pixels (stage 3), and measuring on real photos. Written against commit `4251d8a`.
Delete this file once it is done and the docs describe the result.

## Why

The Duplicates page finds only files with the same `content_hash`. A photo saved again at
half size, sent through a chat app, or cropped a little is a different file, so it is never
found. The same goes for a video re-encoded at a lower resolution.

Content search already keeps a CLIP vector for every photo, and vectors for a video's frames.
Those are good at saying which pairs look alike, but not at saying whether they are the same picture:
two shots of a burst score just as high. So the vectors only pick the pairs, and a check on the
pixels decides.

## What the prototype showed

`prototypes/photo_search.py duplicates`, on 500 public photos with 500 changed copies hidden among them:

| Copy | Found |
|---|---|
| Half size | 100 of 100 |
| Heavily compressed | 100 of 100 |
| Cropped to 85% of each side | 97 of 100 |
| Cropped to 70% | 96 of 100 |
| Cropped to 50% | 81 of 100 |

- No two different photos were put together. All 1,000 took 17 s.
- Videos: the shrunken and the cropped copy were found, with no false matches. That was only
  seven short, made-up videos, so it proves little.
- **Not found:** videos cut shorter, and mirrored copies.
- **The risk:** with a patch 15% wide changed in the middle, 96 of 100 were still called the same.
  Near-identical shots will be called copies sometimes.

## Decided

- **Only suggested, never automatic.** Nothing is selected or trashed without the user, and the
  page doesn't offer "select all but one" across every group, as the exact page does.
- **Needs content search on in the drive**, with its model downloaded. The vectors are the shortlist.
  Without them the page says so and offers to turn it on, as Gallery does.
- **Looks only at what is already kept:** the 320 px thumbnail of a photo and the 240 px frames of
  a video's first preview sheet. Nothing is downloaded beyond those, and nothing new is sent to Telegram.
- **Files with the same content hash count as one.** The exact page already deals with those, so
  a group here always has at least two different contents.
- **Keep the best one by default.** Within a group, the one with the most pixels (then the largest file,
  then the oldest) is marked "Best". It is the suggestion for what to keep, not a selection.
- **Trashed with Undo**, and the server refuses to trash every member of a group, as `trash_copies` does.

## How it goes

```
vectors (already kept)  ->  shortlist: pairs at least ALIKE, at most NEIGHBOURS per file
                        ->  pairs not checked before
thumbnails / sheet      ->  worker: line up by points, compare pixels  ->  same or not, kept
kept "same" pairs       ->  groups  ->  Duplicates page, "Similar" view
```

## As built, where it differs

- OpenCV takes about 165 MB installed, not 60 (version 4 as well as 5).
- The check is in `worker.py` itself. It runs in a process of its own, with no model loaded, so searching doesn't wait for it.
- `alike` has no `model`: the answer comes from the pixels, whichever model picked the pair. It has `chosen` instead, for
  pairs a person set apart. Those can't be worked out again, so they do go in the snapshot.
- A pair is on the shortlist if either is in the other's top 20, not both, as in the prototype that was measured.
- Progress is counted in photos, not pairs.
- **OpenCV is optional** (decided by the user on 2027-01-01). Without it, photos and videos that look alike by their vectors are
  listed, for a person to compare. Videos are listed that way with it too, until stage 3. It isn't in `requirements-search.txt`.
- Not all but the best of every group at once, but of one group at a time; "Not alike" is for a whole group, and can be undone.

## Stage 1: the pixel check in the worker (built)

- Add `opencv-python-headless` to `requirements-search.txt`, not `requirements.txt`: only a server with
  content search needs it. Check how much it adds to the Docker image (around 60 MB is expected).
  Without it, content search goes on working and the Similar view says what is missing.
- Move `Picture`, `same_picture`, `_same_whole`, `_alike` and `_correlation` from the prototype into
  `backend/app/vision/alike.py`, unchanged at first. Tests use the prototype's kinds of copies, made with Pillow.
- A new worker request, `same`: parts in pairs of pictures, answering one byte a pair (1, 0, or 2 when one
  couldn't be read). SIFT features are worked out once per picture per request, so send a file's pairs together.
- `cv2.setNumThreads(1)`, as the prototype did: the worker already runs at a lower priority, and
  comparing must not take every core while someone watches a video.

## Stage 2: photos, as a job (built)

**Kept.** A new table, recomputable, so left out of the snapshot as the vectors' own backup is:

```sql
CREATE TABLE alike (
    a TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,   -- a < b
    b TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    model TEXT NOT NULL,      -- whose vectors picked the pair
    same INTEGER NOT NULL,    -- 1 the same picture, 0 checked and not
    PRIMARY KEY (a, b)
);
```

Pairs found not to be the same are kept too, so they are never checked again. Only node ids are stored:
the database already tells copies apart by `content_hash`, so this says nothing much more.
A file whose contents change (a rewrite keeps the contents) or that gets a new thumbnail loses its rows.

**The shortlist**, in `VisionSearch`, from the opened matrix (`_open`, `_rank`'s matrix):

- Photos only, by their single vector. Blocks of 1,000 rows against all, as the prototype did, so 50,000
  photos with 512-wide vectors never take more than about 200 MB at once.
- A pair is wanted if its score is at least `Model.alike_floor` (a new field; the prototype's 0.75 for
  ViT-B/32 to begin with) and each is in the other's top `NEIGHBOURS` (20).
- Files with the same `content_hash` are reduced to one before this.
- Leave out pairs already in `alike` for this model.

**The job**, a scanner in the tasks list like the others ("Looking for similar copies"), started from the
Duplicates page and not on its own at first. Progress is pairs checked. Pausing, cancelling and a restart work as for the
other jobs: what was checked is kept, the rest is shortlisted again next time. After a first full run, files indexed
since are only compared with the rest, so it stays quick.

Thumbnails are read with `Storage.thumbnail`. Many share a Telegram message, so fetch them in the order of
their packs, and keep at most a few hundred decoded at once.

## Stage 3: videos

The prototype ran ffmpeg on the video itself. Here, use what is kept instead:

- **Shortlist:** lengths (now read on the server, `lengths.py`) within `max(0.5 s, 2%)` of each other, and
  frame vectors alike at the same places in each: at least 3 of the 5 moments (10%, 30% … 90% of the length)
  scoring `alike_floor`, using the frame nearest that moment.
- **Check:** the frames at those moments cut from each one's first sheet (`cut_frames`), through `same`.
  The same rule as the prototype: the same at 60% of the moments where either isn't blank, and at least two.
- A video without a sheet, or without a length, is left out and counted as such.

## Stage 4: the page (built)

`pages/DuplicatesPage.tsx` gets a third view beside files and Folders: **Similar** (`?view=similar`).

- Groups, those with the most to gain first (the bytes of all but the best). Each file shows its thumbnail,
  its width × height, size, date and folder, with "Best" on one. Tiles open in the viewer, so two can be compared.
- Select by hand, or "all but the best" **in one group at a time**. Trash with Undo.
- A notice at the top while the job runs, with what was checked, as the exact view has for hashing.
- "Not the same" on a group, or on one file in it, sets `same = 0` for those pairs: it isn't suggested again.
- `?folder=` and `&elsewhere=1` work here too, as on the exact view.
- With content search off, or its model missing, or OpenCV missing: a line saying which, and a way to fix it.

**Grouping.** Groups are joined through pairs, so A like B and B like C makes one group of three even if A and C
weren't compared. That is what makes a burst of shots risky. A group shows which pairs were found the same, and
a group bigger than 6 is shown split into its pairs instead. See "Measure".

## Measure

On the user's own photos before calling it done, with some bursts, screenshots and edited copies among them:

- How many groups hold different shots, at the prototype's thresholds. Tune `alike_floor`, the 0.93 correlation
  in `_alike`, and the 0.85 overlap in `same_picture` on that.
- Whether 320 px thumbnails are enough to tell burst shots apart. If not, read the photo itself for pairs that are
  close calls, which costs a download each.
- Time and memory for the job on the largest drive.
- The thresholds for each model in the catalog, as vectors from different models aren't on the same scale.

## Answered on 2027-01-01

1. **Content search is required.** No perceptual hash for drives without it.
2. **It runs only when asked** on the Duplicates page, at first. Not after indexing.
3. **Screenshots and documents** are left in for now: decided in the Measure stage, on the user's own photos.
4. **Mirrored copies and trimmed videos** stay out of scope unless they turn out to be common.
