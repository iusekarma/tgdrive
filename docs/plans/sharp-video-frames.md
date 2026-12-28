# Plan: sharp video frames for faces and content search

Status: agreed on 2026-12-28. Stages 1 to 3 are built; the limits for a clear face aren't tuned ("Measure"). Written against commit `4b48952`.
Delete this file once it is done and the docs describe the result.

## Why

Faces in videos are looked for in 240 px preview frames, enlarged twice. A face has to be
about 8% of the frame's long side to get a vector, and even then it only counts as a maybe.
Content search stretches the same frames: a 16:9 one is 135 px high, and CLIP looks at 224.

Whoever makes a preview has the full frame in hand and shrinks it. Keep a larger copy for
as long as it takes to look at it: at 1280 px a face needs only about 3% of the long side.
Nothing more is downloaded from Telegram, and nothing is stored.

## Decided

- The **browser sends larger frames** along with the preview it makes, when faces or content
  search is on for that video. Previews made on the server do the same without the sending.
- The preview itself doesn't change: same 240 px frames, same levels, same layout.
- Only as many frames as are looked at today: levels 0 to 2 for faces (at most 64 frames),
  level 0 for content search (16).
- Larger frames live in memory only: never on disk, in Telegram or in a log.
- They are an extra. If anything goes wrong, the upload and the preview carry on, and the
  240 px frames are looked at as today.

| On in the drive | Frames | Longest side | Sent per video, roughly |
|---|---|---|---|
| Faces, with or without content search | up to 64 | 1280 px | 3-4 MB for a film |
| Content search only | up to 16 | 640 px | under 1 MB |

Measured on Tears of Steel: 2.0 MB for all 64 frames at 862 x 360, sent by Chromium; 3.5 MB at 1280 x 534,
worked out from 7 frames. Grainy or 16:9 video takes more. Not measured: a phone video, a screen recording, and searching alone. The sizes don't grow with length: a video
reaches 64 frames at 8 minutes. A frame is never enlarged, so a small video sends less.

## How it goes

```
browser                                     server
POST /files/{id}/frames            ->       which frames, and how large? (or none)
for each frame of the preview:
  draw it at 240 px into the sheet
  PUT /files/{id}/frames/{level}/{m} ->     queue -> faces and/or CLIP -> frame dropped
PUT sheets, PUT info               ->       as today; the rough look leaves this video alone
POST /files/{id}/frames/done       ->       keep the faces and vectors, group
```

One frame per request, not a grid: 16 frames of 1280 x 960 are 19.7 megapixels, more than
Safari on iOS allows a canvas, and single frames keep memory small on both sides.

## Stage 1: the server takes frames

New `backend/app/vision/sharp.py`, class `SharpFrames`, over `FaceFinder` and `VisionSearch`.
Routes in `server.py`, all needing the unlocked drive:

| Route | What it does |
|---|---|
| `POST .../files/{id}/frames` | Starts afresh. Answers `{levels, side}`; `levels: 0` means send none |
| `PUT .../files/{id}/frames/{level}/{m}?at=SECONDS` | One frame, any image, at most `thumbs.UPLOAD_MAX` (4 MB). 503 when there is no room, 409 if not started |
| `POST .../files/{id}/frames/done` | All were sent. Answers at once; what is queued is finished first |

**When frames are wanted.** The server decides, so the browser needs to know nothing of the settings:

- Faces: `reader.ready`, on in the drive, `People.auto`, `People.looks_in`, and not looked at sharply before.
- Content search: `ready`, on in the drive, `auto`, and no vectors from frames with this model.
- Not tied to the "photos themselves" choice: that is about downloading, and this downloads nothing.

**Looking.** Each frame is looked at as it comes, then dropped:

- Faces: `reader.read([frame])` with `small=False`, as for a photo. Hold only the `Found`s, thinned
  with `_once_each` as they grow, since each person is kept once per video.
- Content search: level 0 only. Hold only the vectors, thinned with `SAME_FRAME`. Add the
  thumbnail's at the end, as `look_at` does.
- The worker opens the picture, as it does photos. The server process doesn't decode it.
- The queue holds at most 64 MB for all videos. When it is full, answer 503 rather than wait:
  the browser stops sending for this video and its preview isn't held up.

**No second, blurry look.** `put_file_info` nudges both scanners after every level, so the rough look
could run before the sharp one is done. While a video has frames coming, `_survey` and `_done`
in `finding.py`, and `_survey` and `look_at` in `search.py`, leave it out, as `_passed` does for photos.

**Giving up.** With no frame for 3 minutes, or after a 503, a worker error, the file's deletion,
or the feature being turned off: drop what was found and nudge, so the
rough look does it. A restart does the same by itself, as nothing was recorded.

Locking the drive doesn't stop it, as with photos passing by: frames there already are looked at, and the rest given up after 3 minutes.

**Keeping.** `face_scans` gets `full = 1` and the number of frames; `vectors.frames` is set as today.
No change to the schema, but `full = 1` now also happens for videos, so check:

- `KnownFace.seen` says "photo" whenever `full` is set. Look at `moment` first: a video stays "video".
- The comments in `db.py`, and `scanned_full` in `drivestats.py`, which would now count videos.
- `at` must be the frame's place in the plan (`frame_time`), not where the player really landed.
  `ServerSheets.still` and `_same_moment` go by that.

**Clear or maybe, per face.** A sharp frame can still be blurred by motion. `People.keep` takes one
`full` for the whole file; let `Found` say it for each face instead, and use that for `faces.full` and
for `better`. A face from a sharp frame is clear if its `side` is at least 80 px and `sure` at least 0.9.
Otherwise it is a maybe, as now. Both numbers are guesses: see "Measure".

## Stage 2: the browser sends them

Files: `frontend/src/sheets.ts`, `frames.ts`, `api.ts`.

- `makeSheets` takes an optional sender. `sendSheets` makes one per upload and gives it to both of its
  tries (WebCodecs, then the player), so the second goes on where the first stopped. A frame
  sent twice counts once, by level and number.
- In the levels wanted, ask `frames.start` for the larger size instead of `plan.w` by `plan.h`. The sheet is
  drawn from that at 240 px with `imageSmoothingQuality = "high"`. The player's frames are full size already.
- Copy the frame to its own canvas, `toBlob` as WebP at 0.85. Safari can't write WebP and gives PNG, many
  times larger: ask for JPEG at 0.85 when the blob's type isn't `image/webp`.
- At most 3 requests on their way at once. At any failure the sender turns itself off for this video and the
  preview goes on. It never throws into `makeSheets`.
- A frame that couldn't be had (`held` stands in for it) isn't sent.
- `done` only once every wanted level was gone through. Closing the tab simply leaves it to the 3 minutes.
- Also use it where `makeSheets` reads a stored video, as the frames are fetched for the preview anyway. Only when
  the preview starts from nothing (`known` has no levels), else the first frames would be missing.
- Count the bytes in `sentToServer`, as `putSheet` does.

Tried in headless Chromium: a portrait video, one of 12 seconds, a 200 px wide one, a hidden tab, a browser made to
not write WebP, and nothing sent while the model isn't there. Not tried: Firefox, a real Safari, and the server stopped halfway.

On the film at 862 x 360, 64 frames each way: 15 faces, 8 of them clear, against 13 and none from the preview. Who they
were put with wasn't checked. The server took about 70 ms for a 1280 x 534 frame, so 4 to 5 s a video, against 32 ms for a small one.

## Stage 3: previews made on the server

Links, torrents, videos no browser can read, and uploads whose tab was closed. No requests, straight into `SharpFrames`.

- `videosheets.py`, `_make`: in the levels wanted, take the frame at the larger size and shrink it with
  Pillow for the sheet. Only when it starts from level 0.
- `livesheets.py`: the file has no id until it is stored, so encoded frames (JPEG at 0.9) wait in `Live` and
  are handed over in `_save`. Count them in `Live.memory` (allow 16 MB) and drop them in `_drop`.
  `_save` leaves early if a browser was first; then drop them too.
- `Live` isn't told the drive. Pass in what is wanted when it starts, going by the drive's settings,
  and check `looks_in` once there is an id.

Decided while building it:

- A preview made here from its first level on gets every level that is looked at, so 64 frames for faces, even where
  fewer were asked for (after an upload, or in a run over many). That fetches more from Telegram, but only once.
- So making a preview for a video already in the drive looks at it sharply too. One that has a preview needs it deleted first.
- Content search looks again whenever a preview is made afresh, as nothing says how well it looked before.
- A break-off halfway leaves the video to the look at whatever preview there is.

## Afterwards

- **Videos already in the drive**: not touched by this plan. Reading their frames again costs downloads, so
  it has to be asked for. Stage 5 of `maybe-faces.md` describes it: at most 8 moments, where
  a face was already seen. Build it on `SharpFrames` and the clear-or-maybe rule from here.
- **What CLIP doesn't see**: it cuts a square from the middle, so about 44% of a 16:9 picture is never
  looked at. Two or three overlapping squares would cover it, for photos too, at two to three times the work and
  vectors. Try it on real searches first, since more vectors can also mean more wrong matches.

## Tests

From `backend/`: `.venv/bin/python -m unittest tests.test_finding tests.test_vision tests.test_people`.

- Wanted or not: each off, not ready, `auto` off, outside the chosen folders, already done.
- Sent, looked at, kept: one scan with `full = 1`, faces with the right moments, no rough look afterwards.
- A nudge while frames are coming doesn't start a rough look; giving up does. Test every reason to give up.
- Queue full: 503, and the memory is counted back to zero after every way out.
- One frame of garbage doesn't spoil the others. Frames too large, sent twice, or for a level not wanted.
- A large sure face is clear, a small or unsure one a maybe, `seen` is "video" for both.
- Content search only: 16 frames, nothing written about faces. And the other way round.
- Stage 3: the sheets are the same size and layout as before; a `Live` given up leaves no frames behind.
- Frontend: `npm run typecheck`, `npx vite build`, then upload in Chromium, Firefox and Safari if there is one:
  tab shown and hidden, a portrait video, one under 30 seconds, and one with the server stopped halfway.

## Measure

On a copy of a real drive's database, never the live one, with 10 or so videos of people already known:

- Faces found and named, before and after.
- Of the clear ones, how many are the wrong person. This sets the 80 px and 0.9. If in doubt, stricter:
  a wrong clear face pulls others in, a wrong maybe is one click.
- Time per video on the server, which has about 7 times the pixels to look through, and whether uploading a
  batch of videos fills the queue.
- How much longer the browser takes for a preview.

## Docs to update

`docs/backend.md` (`finding.py`, `search.py`, `sharp.py`, `videosheets.py`, `livesheets.py`), `docs/flows.md`,
`docs/data-model.md` (`face_scans`, `faces`), `docs/frontend.md` (`sheets.ts`), and the README's API table.

## Order

1, then 2: together they cover uploads from the browser, and can be released. Then "Measure", then 3.
