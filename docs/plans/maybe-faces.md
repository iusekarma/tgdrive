# Plan: sure and maybe faces

Status: agreed on 2026-12-27. Stages 1 to 4 are built; 5 is for
once they are in use. The limits aren't tuned. Written against commit `3b66118`.
Delete this file once it is done and the docs describe the result.

## Why

Unrelated people end up as one person. Many faces come from 320 px thumbnails
and 240 px video frames, where a face only 20 px wide already counts. Such a
vector says little, yet today it can create people, pull faces in and join
groups just as a sharp one does.

The commit above already made grouping stricter (`ALIKE` 0.5 to 0.55,
`ON_AVERAGE` 0.45 to 0.52). That stays; this plan is about the blurry faces.

**The rule: clear faces decide who someone is. Blurry ones only suggest, and the user confirms.**

## Decided

- **Sure face**: seen in the photo itself (`faces.full = 1`), or said by hand (`by_hand = 1`).
- **Maybe face**: every other one, so all from thumbnails and, until stage 5, all from videos.
- A maybe face never creates a sure person, and never joins two people.
- A person's main grid shows sure photos only. Maybes are in a strip above it, with ✓ and ✗.
- Maybe looks the same everywhere: a dashed ring, a small "?" and "Maybe Ayush".
- No percentages.
- Videos get sharp frames in a second step (stage 5).

## Terms used below

- **Sure or maybe is worked out, not stored**: `full or by_hand`. Put it in one
  place, a `sure` property on `KnownFace` and one SQL fragment in `people.py`.
- **Established person**: named, hidden, with a chosen cover, or with a face put
  there by hand (all of that is `People.kept`), or with at least `ENOUGH` (3)
  sure faces. Everyone else is **less certain**.

## Stage 1: grouping

Files: `backend/app/vision/grouping.py`, `people.py`, `finding.py` (`_group_once`), `db.py`.

`group()` becomes three passes over the faces that have a vector:

1. **Sure faces.** Today's algorithm and limits, given only sure faces and the
   people those are of.
2. **Suggest.** Take each maybe face that is of nobody, or was put with an
   established person automatically. Compare it with every established person: its average
   likeness to their sure faces (sum of vectors, dot product, divided by the count). It is
   suggested for the best one if that is at least `MAYBE_ALIKE` and ahead of the second best by
   `MAYBE_CLEAR`. Start at 0.45 and 0.05, then tune. Otherwise it is nobody's again.
   Each face is compared alone, so maybes never carry each other or
   join people. Never suggest a pair in `apart`.
3. **The rest.** Group what is still nobody's, leftover sure faces included,
   with stricter limits (start at 0.6 for both), into less certain people. New faces may
   join the less certain people already there, whose ids must stay the same.

Watch out for:

- An established person can have no sure face (someone named a blurry group).
  Then compare with the faces they have, and leave those where they are.
  Otherwise the person would empty at the next grouping.
- Pass 2 takes automatic maybes away from people again. That is new: today
  `Plan.whose` only has faces that were nobody's, and never None. `People.group` accepts None already.
  Update the module docstring ("Nothing is parted here").
- A less certain person whose average is like an established one should be
  suggested for them: move their faces, one by one, through pass 2.
- `People.merge` sets `by_hand = 1` on every face it moves, which would make all
  the blurry ones sure. Merging says who the *people* are, not that each
  blurry face is right. Set it on sure faces only, and
  see "Still open" for how the merge is remembered. Test this.
- `_covers` and `People._sums` should use sure faces first, maybes only if there are no others.

**When a photo is read in full** (`People.keep`): a face in the same place keeps
its id and person today. If it goes from `full = 0` to `1` and isn't `by_hand`, set its
`person_id` to NULL so that it is grouped afresh with its better vector. Then
`_uncover` and `_tidy`, as `reject` does.

**Clumps that are already there.** Pass 2 re-does maybes with established people
by itself. What it doesn't reach is regrouped once per drive:

- Add `grouped INTEGER NOT NULL DEFAULT 0` to `face_drives` (in the schema, and an
  `ALTER TABLE` next to the ones for `auto` and `folders`). It is the version of the
  grouping rules last used; `grouping.VERSION` starts at 1.
- When it is behind, release the automatic faces of everyone not in `kept`,
  group, then store the version. New drives start at the current version.
- Names, hidden people, covers, faces put by hand and `faces_apart` are never touched.
- Clear faces wrongly put with a *named* person stay. The user takes those out.

## Stage 2: API

Files: `backend/app/server.py`, `people.py`, `finding.py`. Update the route docstrings.

| Route | Change |
|---|---|
| `GET /people` | `files` counts files with a sure face. Add `maybe` (files with only maybe faces) and `sure` (established). Keep people with `maybe` but no `files`; sort by `files`, then `maybe` |
| `GET /files/{id}/faces`, `GET /faces/found` | Each face gets `maybe` (it has a person and isn't sure) and `seen`: `photo`, `thumbnail` or `video` |
| `GET /faces/found` | Add `person=ID` and `maybe=true`, for the strip and the review |
| `GET /gallery?person=ID` | Sure files only. For a less certain person, all their files |
| `POST /faces/check` (new) | `{files: [...]}`: reads those photos in full now, even with the full look off |

- ✓ is today's `POST /faces/assign` with the person, ✗ is `POST /faces/reject`. No new routes.
- `faces/check`: `self.full.add(drive, ids)` on `FullScanner`, so it shows in Tasks and
  can be paused. Leave out videos, photos already read in full
  and those `thumbs.can_generate` refuses. Return how many were queued.
  Make sure that turning the full look off (`enable`) or a restart does something sensible with them.
- `People.files_of` and `names` feed the gallery's person filter and its name search:
  sure files only for both. `/search/library` lists people by `p.files`, so
  a named person with only maybes must still be found.
- `reject_in` ("Not Ayush" in the grid) keeps covering every face of theirs in the file.

## Stage 3: how a maybe looks

Files: `frontend/src/api.ts`, `components/people.tsx`, `components/foundFaces.tsx`, `components/finds.tsx`.

- `FacePicture` gets a `maybe` prop: dashed ring and a "?" badge. It has to stay
  readable at 40 px, selected (which has its own ring) and in the dark theme. Not by colour alone.
- Labels: "Maybe Ayush", in `whose()` (`foundFaces.tsx`), in `FilePeople`, and in every `aria-label`.
- The reason as a tooltip: "Seen only in a thumbnail", "Seen only in a video preview".
- `FilePeople`'s menu for a maybe starts with "Yes, this is Ayush"; "Not Ayush" is there already.
- `FacePicture`'s wrapper changes shape with the badge, so check every place that uses it.

## Stage 4: pages

**Person page** (`pages/GalleryPage.tsx`, view `person`):

```
Ayush   128 photos
┌ Maybe Ayush · 14 ────────────────────────────┐
│ (face?) (face?) (face?) (face?)   Review all │
│  ✓  ✗    ✓  ✗    ✓  ✗    ✓  ✗                │
└──────────────────────────────────────────────┘
[ photos we're sure about ]
```

- One row; no strip when there are none.
- ✓ and ✗ take the face out of the strip at once, and put it back if the request fails.
- **Review all**: a grid as in `useFoundFaces` (selecting, Shift for a range), with
  "Yes, Ayush", "Not Ayush" and "Check the original". Clicking a face opens the photo
  or, for a video, its moment. Reuse `useFoundFaces` rather than writing another grid.
- "Check the original" only where it can help: `seen = thumbnail`, and never a video.
  Say how many photos it downloads.
- A less certain person: no strip, all their files in the grid, a line saying
  these faces are blurry, and the usual "Add a name".
- Naming a less certain person makes them established. Their faces stay maybe, so
  offer "Confirm all" in the strip.

**People page** (`pages/PeoplePage.tsx`): established people first, counted as
"128 · 14 maybe". Below, a **Less certain** section laid out as "Hidden" is.
Drives that only use thumbnails have nothing but this section at first: say
why, with a link to "Thumbnails, then the photos themselves" (`setSetup(true)`).
Selecting and merging works across both sections.

## Stage 5, afterwards: sharp frames for videos

This is now only for videos already in the drive. New ones are looked at while their preview is
made: see `sharp-video-frames.md`, which comes first.

Only after 1 to 4 are in use. Preview frames are only used to find *when* a face is there.

- For a few moments per video (start with at most 8, the largest faces first), take the frame
  at up to 1600 px and read it as a photo (`small=False`). Store those faces with `full = 1`.
- `ServerSheets` and `FFmpeg.frame` in `backend/app/videosheets.py` already fetch one
  frame at a moment by ranges, without the whole video. Needs `TGDRIVE_FFMPEG`; without it nothing changes.
- Follow "one download learns everything": while a link or torrent is still on disk
  (`after_import`), read from that copy.
- Decide how `face_scans` records it: `full` is per file, and `_done` and `_survey` treat it as photos only.
- It downloads from Telegram, so it belongs to the "photos themselves" choice. Its
  wording and the size shown there have to include videos.

## Tests

`backend/tests/`, with `unittest`; run from `backend/` as `.venv/bin/python -m unittest tests.test_grouping`.
The fakes in `GroupTest.add` need `full`.

- `test_grouping.py`: a blurry bridge between two people joins nobody; a maybe goes
  to the clear winner, and to nobody when two are close; a maybe moves once better
  faces are there; only blurry faces make a less certain person, whose id stays the same;
  a named person with only maybes keeps them; `apart` holds in all passes.
- `test_people.py`: the counts; `keep` from thumbnail to photo releases an automatic face
  and keeps one said by hand; `merge` doesn't make maybes sure.
- `test_finding.py`: the one-time regrouping runs once and keeps names and corrections;
  `faces/check` with the full look off; a database from before `grouped` opens.
- Frontend: `npm run typecheck` and `npx vite build`, then look at it in a browser, in both themes and on a narrow screen.

`tests.test_gallery` hung once when run next to other test files (waiting on a lock, no
CPU used) and passed alone in 5 s. The cause isn't known, so run it with a time limit.

## Tuning

The limits for passes 2 and 3 are guesses. Before settling, try them on a copy of a real drive's
database, never the live one, and compare: how many faces are suggested, how many
people there are, and by eye whether the suggestions are right. For
scale, from `docs/backend.md` (LFW): two faces of one person are at least 0.5 alike in 91% of pairs
from full photos, but only 52% when one is 20 px wide in a thumbnail.

## Docs to update

`docs/backend.md` (`grouping.py`, `finding.py`, `people.py`), `docs/data-model.md` (`face_drives`),
`docs/frontend.md` (People page, query keys), and the README's API table and its part on people.

## Order

Stages 1 and 2 together, as the counts change with the grouping, then 3, then 4. Don't
release 1 and 2 without 4: maybes would vanish from people's pages with nowhere to see them.

## Decided while building stages 1 and 2

- The property is `KnownFace.clear`, as `sure` was already the detector's confidence.
- A merge is remembered on each blurry face it moves (`faces.merged`): it stays with the person,
  still a maybe, and marks them as kept.
- Choosing a face as someone's cover says it is theirs (`by_hand`).
- When a photo is read in full, the last face of a kept person isn't released, or a person
  named from thumbnails would end up empty. In pass 1, someone kept without
  a clear face is compared by their blurry ones.
- Less certain people are never joined with each other. The user can merge them.
- The one-time regrouping (`grouping.afresh`) keeps an unnamed person's id if most of their faces stay together.
- Blurry faces moved by merges from before this have `by_hand = 1` and so count as sure; they can't be told apart.

## Decided while building stage 3

- `PersonPicture` (`people.tsx`) shows someone by their cover, as a maybe when they are in no file for sure.
- `personCount` words the counts: "128 · 14 maybe". The People page's cards leave out the words.
- The dashes take their room inside the picture's size, so nothing around it moves.

## Decided while building stage 4

- Review all is a page of its own, `?show=maybe` on the person's.
- "Confirm all" shows while someone is maybe in more photos than for sure, and asks first.
- A blurry face stays with someone more easily than it comes (`MAYBE_STAYS`, a guess too), and always while
  they have under three clear faces. Else the first ✓ would leave the rest to be judged by one blurry face.

## Still open

- Whether a very large, sharp face in a thumbnail should count as sure. For now: no, the source decides.
