import { useSyncExternalStore } from "react";

import { api, type Entry, type FileInfo, type SheetsInfo, type SheetsJob } from "./api";
import { isTransportStream, previewKind } from "./format";
import { canDecodeFrames, frameTime as thumbnailTime, openDecoded, whileShown, type FrameSource } from "./frames";
import { Kept, LIMITS } from "./kept";
import { nearestKeyframe, readKeyframes, type Keyframes } from "./keyframes";
import { FrameSender } from "./sharpframes";

// A video's preview sheets: frames from through it, drawn into grids by the
// browser and kept by the server like thumbnails. They show what is where
// when hovering a video's tile and its player's seek bar.
//
// Level 0 is `base` frames spread evenly through the video. Each level after
// it adds the frames halfway between all the frames before, so it doubles how
// many there are; together, levels 0 to k are base * 2^k frames, evenly
// spaced. Coarse levels are made first and cheaply, and while a finer one is
// still being fetched (or was never made) the nearest coarser frame shows.
// Longer videos get more levels, until frames are about GAP seconds apart.

/** Longest side of one frame, in pixels. */
const FRAME_SIDE = 240;
const COLUMNS = 4;
/** Frames in one part of a level: a level with more is fetched in pieces. */
const PER_PART = 16;
/** Seconds between frames that are close enough. */
const GAP = 15;
/** The finest level: 256 frames for a video of 16 to start with. */
const LAST_LEVEL = 4;
/** Videos shorter than this get 8 frames, not 16, and no more. */
const SHORT = 30;
/** Frames missed in a row, after some came, before a video is left for another time. */
const MISSES = 3;
/** How many levels a run over many videos makes; their player makes the rest when they're watched. */
export const FIRST_LEVELS = 2;

// --- made by the server ------------------------------------------------------------

/** Whether the server makes previews itself, with ffmpeg (TGDRIVE_FFMPEG). Asked
 * once; false until it answers. */
let onServer = false;
const serverAnswer: Promise<boolean> = api
  .features()
  .then((f) => {
    onServer = !!f.ffmpeg;
    if (onServer) changed();
    return onServer;
  })
  .catch(() => false);

/** Whether a preview sheet can be made of the file: by the server, any video;
 * by the browser, one it can seek on its own (a transport stream only plays
 * through mpegts.js). */
export const canSheet = (entry: Entry) =>
  entry.kind === "file" &&
  previewKind(entry.name, entry.size) === "video" &&
  (onServer || !isTransportStream(entry.name));

/** Whether a run over many files should make the file's: it has none, and
 * wasn't found to be one none can be made of. */
export const lacksSheet = (entry: Entry) => canSheet(entry) && !entry.sheet && !entry.sheet_failed;

/** Whether it has none because the server failed to make any. */
export const sheetFailed = (entry: Entry) => canSheet(entry) && !entry.sheet && !!entry.sheet_failed;

/** Whether the server makes them (as far as is known yet), and so lists the work itself. */
export const sheetsOnServer = () => onServer;

const POLL = 1500;

const pause = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    if (signal?.aborted) return reject(new Error("stopped"));
    const done = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", done);
      if (signal?.aborted) reject(new Error("stopped"));
      else resolve();
    };
    const timer = setTimeout(done, ms);
    signal?.addEventListener("abort", done);
  });

export type ServerOptions = Pick<MakeOptions, "upTo" | "exact" | "signal" | "onLevel" | "onProgress"> & {
  /** Let the server carry on when `signal` stops this: a video left, not a run stopped. */
  keep?: boolean;
  /** Asked for already (see queueSheets): its work is only followed. */
  queued?: boolean;
  /** It was cancelled, here or on the Tasks page, before it made any. */
  onCancelled?: () => void;
};

/** Videos the server left out of a run, having failed to make any of them before the listing here said so. */
const hopeless = new Set<string>();

/** The most videos one request may ask for. */
const ASK_MOST = 10_000;

/** Has the server queue sheets of all these videos at once, so that Tasks shows
 * them together; makeStoredSheets then follows each (`queued`). When `signal`
 * stops the run, those not made yet are cancelled. Those it failed to make before are
 * left out unless `again`. False where the server doesn't make them. */
export async function queueSheets(
  drive: string, ids: string[], upTo: number, exact: boolean, again: boolean, signal: AbortSignal,
): Promise<boolean> {
  if (!(await serverAnswer)) return false;
  for (let i = 0; i < ids.length && !signal.aborted; i += ASK_MOST) {
    const { group, legacy, failed } = await api.askManySheets(drive, ids.slice(i, i + ASK_MOST), upTo, exact, again);
    if (again) for (const id of ids) hopeless.delete(`${drive}\n${id}`);
    for (const id of legacy) oldFormat.add(`${drive}\n${id}`);
    for (const id of failed) hopeless.add(`${drive}\n${id}`);
    const stop = () => void api.taskAction(group, "cancel").catch(() => undefined);
    if (signal.aborted) stop();
    else signal.addEventListener("abort", stop, { once: true });
  }
  return true;
}

/** Has the server make the video's sheets, and follows its work. Resolves to
 * the details once it is over, or null if it made none. */
export async function makeSheetsOnServer(
  drive: string,
  id: string,
  { upTo, exact = false, signal, onLevel, onProgress, keep = false, queued = false, onCancelled }: ServerOptions = {},
): Promise<FileInfo | null> {
  let job: SheetsJob;
  try {
    if (queued && hopeless.has(`${drive}\n${id}`)) return null;   // left out of what was queued
    job = queued ? await api.sheetsJob(drive, id) : { state: "none" };
    // Forgotten a while after it was done, or by a restart: asking makes only what is missing.
    if (job.state === "none") job = await api.askSheets(drive, id, upTo !== undefined && Number.isFinite(upTo) ? upTo : undefined, exact);
  } catch {
    return null;
  }
  const stop = () => {
    if (!keep) void api.cancelSheetsJob(drive, id).catch(() => undefined);
  };
  signal?.addEventListener("abort", stop, { once: true });
  let info: FileInfo | null = null;
  let levels = 0;
  try {
    for (;;) {
      const now = job.info?.sheets?.levels ?? 0;
      if (job.info && now > 0) info = job.info;
      if (job.info && now > levels) {
        levels = now;
        onLevel?.(job.info);
      }
      if (job.progress !== undefined) onProgress?.(job.progress);
      if (job.state === "cancelled" && !info) onCancelled?.();
      if (job.state !== "queued" && job.state !== "working") return info;
      await pause(POLL, signal);
      job = await api.sheetsJob(drive, id);
    }
  } catch {
    return info;   // stopped, or the server is out of reach
  } finally {
    signal?.removeEventListener("abort", stop);
  }
}

/** Sheets from the server's copy of a video: made by the server when it can,
 * otherwise by this browser fetching what it needs (see makeSheets). */
export async function makeStoredSheets(
  drive: string,
  entry: Entry,
  options: MakeOptions & Pick<ServerOptions, "keep" | "queued" | "onCancelled"> = {},
): Promise<FileInfo | null> {
  if (await serverAnswer) return makeSheetsOnServer(drive, entry.id, options);
  if (isTransportStream(entry.name)) return null;
  return playSheets(drive, entry.id, api.fileUrl(drive, entry.id, true), options);
}

/** Whether all the levels asked for are there. */
const complete = (sheets: SheetsInfo | undefined, upTo = Infinity) =>
  !!sheets && sheets.levels >= Math.min(sheetLevels(sheets.base, sheets.span), upTo);

/** makeSheets with a player, which may need the tab shown: it waits for that,
 * and goes on from the levels it had if the tab was hidden on the way. */
async function playSheets(drive: string, id: string, source: Blob | string, options: MakeOptions = {}): Promise<FileInfo | null> {
  let info: FileInfo | null = null;
  const sender = new FrameSender(drive, id);
  const work = async () => {
    info = (await makeSheets(drive, id, source, { sender, ...options, known: info?.sheets ?? options.known })) ?? info;
    return info;
  };
  return whileShown(work, (made) => complete(made?.sheets, options.upTo), options.signal).catch(() => info);
}

/** How many levels a video of this length gets. */
export function sheetLevels(base: number, span: number): number {
  let level = 0;
  while (level < LAST_LEVEL && span / (base * 2 ** level) > GAP) level += 1;
  return base < 16 ? 1 : level + 1;
}

const levelFrames = (base: number, level: number) => (level === 0 ? base : base * 2 ** (level - 1));

/** How far into the video (0 to 1) frame m of a level is. */
const framePlace = (base: number, level: number, m: number) =>
  level === 0 ? m / base : (2 * m + 1) / (base * 2 ** level);

/** When that is, in seconds. The very first frame is a moment in, past a black first frame. */
function frameTime(plan: SheetsInfo, level: number, m: number): number {
  const place = framePlace(plan.base, level, m);
  return place === 0 ? Math.min(2, plan.span / (4 * plan.base)) : place * plan.span;
}

/** Of the first `levels` levels, the frame nearest `fraction` of the way in: [level, index in it]. */
function nearest(base: number, levels: number, fraction: number): [number, number] {
  let level = levels - 1;
  const n = base * 2 ** level;
  // On the grid of all n frames, a level-0 frame is at a multiple of 2^level,
  // and level l's frames at odd multiples of 2^(level - l).
  let g = Math.min(n - 1, Math.max(0, Math.round(fraction * n)));
  while (level > 0 && g % 2 === 0) {
    g /= 2;
    level -= 1;
  }
  return level === 0 ? [0, g] : [level, (g - 1) / 2];
}

// --- showing them ------------------------------------------------------------

/** Where a frame is in a sheet that has been fetched. */
export type Frame = { img: HTMLImageElement; x: number; y: number; w: number; h: number };

type Loaded = { img: HTMLImageElement; url: string } | null;
const loaded = new Kept<Loaded>(LIMITS.sheets, (sheet) => sheet && URL.revokeObjectURL(sheet.url));
const loading = new Set<string>();
/** Parts that failed (not a 404: Telegram, say) and when, so a scrub doesn't ask again on every move. */
const failed = new Map<string, number>();
const RETRY = 10_000;
const listeners = new Set<() => void>();
let version = 0;

const partKey = (drive: string, id: string, level: number, part: number) => `${drive}\n${id}\n${level}\n${part}`;

function changed() {
  version += 1;
  for (const listener of listeners) listener();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};
const ignore = () => () => {};

/** Changes whenever a sheet arrives, so whatever shows frames looks again.
 * Not while `active` is false: a tile nobody is pointing at needn't. */
export function useSheetsVersion(active = true): number {
  return useSyncExternalStore(active ? subscribe : ignore, () => (active ? version : 0));
}

function load(drive: string, id: string, level: number, part: number) {
  const k = partKey(drive, id, level, part);
  if (loaded.has(k) || loading.has(k) || Date.now() - (failed.get(k) ?? 0) < RETRY) return;
  loading.add(k);
  void (async () => {
    try {
      const res = await fetch(api.sheetUrl(drive, id, level, part));
      if (res.status === 404) return void loaded.set(k, null, 0);
      if (!res.ok) return void failed.set(k, Date.now());
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.src = url;
      try {
        await img.decode();
      } catch {
        URL.revokeObjectURL(url);
        return void loaded.set(k, null, 0);
      }
      loaded.set(k, { img, url }, blob.size);
    } catch {
      failed.set(k, Date.now());
    } finally {
      loading.delete(k);
      changed();
    }
  })();
}

/** The frame nearest `fraction` of the way through the video, from the finest
 * level that has arrived; asks for the finer one it would rather show. Null
 * until any has arrived. */
export function frameAt(drive: string, id: string, sheets: SheetsInfo, fraction: number): Frame | null {
  for (let levels = sheets.levels; levels > 0; levels -= 1) {
    const [level, m] = nearest(sheets.base, levels, fraction);
    const part = Math.floor(m / PER_PART);
    const k = partKey(drive, id, level, part);
    const sheet = loaded.get(k);
    if (sheet === undefined) load(drive, id, level, part);
    if (!sheet) continue;
    const i = m % PER_PART;
    return { img: sheet.img, x: (i % COLUMNS) * sheets.w, y: Math.floor(i / COLUMNS) * sheets.h, w: sheets.w, h: sheets.h };
  }
  return null;
}

/** Forgets the sheets in memory: of one file, one drive, or all. */
export function forgetSheets(drive?: string, id?: string) {
  const prefix = drive === undefined ? "" : id === undefined ? `${drive}\n` : `${drive}\n${id}\n`;
  loaded.forget(prefix);
  for (const k of [...failed.keys()]) if (k.startsWith(prefix)) failed.delete(k);
  changed();
}

// --- making them ---------------------------------------------------------------

/** Waits for the media element's `event`, after `start`; rejects on an error, a timeout or `signal`. */
function mediaEvent(video: HTMLVideoElement, event: string, start: () => void, timeout: number, signal?: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal?.aborted) return reject(new Error("stopped"));
    const finish = (ok: boolean) => {
      clearTimeout(timer);
      video.removeEventListener(event, onEvent);
      video.removeEventListener("error", onFail);
      signal?.removeEventListener("abort", onFail);
      if (ok) resolve();
      else reject(new Error(`no ${event}`));
    };
    const onEvent = () => finish(true);
    const onFail = () => finish(false);
    const timer = setTimeout(onFail, timeout);
    video.addEventListener(event, onEvent);
    video.addEventListener("error", onFail);
    signal?.addEventListener("abort", onFail);
    start();
  });
}

function newPlan(duration: number, width: number, height: number): SheetsInfo {
  const scale = FRAME_SIDE / Math.max(width, height);
  return {
    base: duration < SHORT ? 8 : 16,
    levels: 0,
    span: Math.round(duration * 1000) / 1000,
    w: Math.max(1, Math.round(width * scale)),
    h: Math.max(1, Math.round(height * scale)),
  };
}

export type MakeOptions = {
  /** What there is already, to go on from; a new plan when it has no level. */
  known?: SheetsInfo;
  /** Stop after this many levels, even if the video would get more. */
  upTo?: number;
  signal?: AbortSignal;
  /** Each frame at its exact moment, rather than at the keyframe nearest it.
   * By default exact from a local copy, or to go on with sheets made that way;
   * otherwise keyframes, which from the server costs far less. */
  exact?: boolean;
  /** After each level is saved, with the details as the server now has them. */
  onLevel?: (info: FileInfo) => void;
  /** Read a local copy with WebCodecs, which a hidden tab can do too, rather than with a player. */
  decode?: boolean;
  /** Sends larger frames along, if the server wants any. Only of a video with no
   * level yet, or one this sender was used for before: else the first would be missing. */
  sender?: FrameSender;
  /** How much of what this call makes is done, 0 to 1: after each level, as it is saved. */
  onProgress?: (fraction: number) => void;
};

/** Frames from a hidden player, which seeks to each. */
async function openPlayer(url: string, local: boolean, signal?: AbortSignal): Promise<FrameSource> {
  // From the server, each frame may first have to come from Telegram.
  const wait = local ? 15_000 : 45_000;
  const newPlayer = () => {
    const v = document.createElement("video");
    v.muted = true;
    v.playsInline = true;
    v.preload = local ? "auto" : "metadata";
    return v;
  };
  const closePlayer = (v: HTMLVideoElement) => {
    v.removeAttribute("src");
    v.load();
  };
  let video = newPlayer();
  let used = false;
  const load = () => mediaEvent(video, "loadedmetadata", () => (video.src = url), wait, signal);
  try {
    await load();
  } catch (err) {
    closePlayer(video);
    throw err;
  }
  return {
    width: video.videoWidth,
    height: video.videoHeight,
    duration: video.duration,
    // Each level goes through the video from the start again. Some browsers
    // (decoding on the GPU, it seems) take a seek that far back as done yet
    // keep giving frames from where they were: a whole level came out as the
    // end of the video. So a player only ever seeks forward: a new one per
    // level, at the cost of reading the video's index again.
    start: async () => {
      if (used) {
        closePlayer(video);
        video = newPlayer();
        await load();
      }
      used = true;
    },
    frame: async (time) => {
      await mediaEvent(video, "seeked", () => (video.currentTime = time), wait, signal);
      return video;
    },
    failed: () => !!video.error,
    close: () => closePlayer(video),
  };
}

/** Draws the levels a video doesn't have yet with a hidden player (or, with
 * `decode`, WebCodecs), from frame to frame in order, and saves each as it is finished. `source` is a
 * local copy (right after uploading it) or the server's, of which the player
 * fetches only what each seek needs. Resolves to the details as the server
 * has them after the last level saved, or null if none could be.
 *
 * Not exact, a frame is the keyframe nearest its moment, when there is one
 * close enough: a seek to an exact moment fetches the video from the keyframe
 * before it, which in a video with keyframes far apart is many MB a frame. */
export async function makeSheets(
  drive: string,
  id: string,
  source: Blob | string,
  { known, upTo = Infinity, exact: askedExact, decode = false, signal, sender, onLevel, onProgress }: MakeOptions = {},
): Promise<FileInfo | null> {
  const local = typeof source !== "string";
  const going = known && known.levels > 0 ? known : undefined;
  const exact = askedExact ?? (going ? !going.keyframes : local);
  const url = local ? URL.createObjectURL(source) : source;
  let frames: FrameSource | null = null;
  let info: FileInfo | null = null;
  try {
    frames = decode && local ? await openDecoded(source, signal) : await openPlayer(url, local, signal);
    if (!frames) return null;
    const { duration, width, height } = frames;
    if (!Number.isFinite(duration) || duration <= 0 || !width || !height) return null;
    let plan = going ?? newPlan(duration, width, height);
    const target = Math.min(sheetLevels(plan.base, plan.span), upTo);
    if (plan.levels >= target) return { sheets: plan };
    const first = plan.levels;
    // Not an MP4 or MOV, or its index can't be read: every frame exact.
    const keys: Keyframes | null = exact ? null : await readKeyframes(url, signal);
    if (signal?.aborted) return null;
    if (keys) plan = { ...plan, keyframes: true };
    const seeks = seekTimes(plan, target, keys);
    if (!going) await sender?.begin();
    onProgress?.(0);
    // The last frame drawn, standing in for one that couldn't be had.
    const held = document.createElement("canvas");
    held.width = plan.w;
    held.height = plan.h;
    const heldCtx = held.getContext("2d");
    if (!heldCtx) return info;
    // A video that has given a frame (now, or in a level made before) plays
    // here: a frame missed after that was a slow or failed fetch, so the
    // frames already fetched are kept rather than fetched again next time.
    let good = plan.levels > 0;
    let missed = 0;   // in a row
    for (let level = first; level < target; level += 1) {
      // Large enough for both the sheet and what is sent.
      const [w, h] = sender && level < sender.levels ? sender.size(width, height) : [0, 0];
      await frames.start(seeks[level], Math.max(w, plan.w), Math.max(h, plan.h));
      const count = levelFrames(plan.base, level);
      for (let part = 0; part * PER_PART < count; part += 1) {
        const n = Math.min(PER_PART, count - part * PER_PART);
        const canvas = document.createElement("canvas");
        canvas.width = COLUMNS * plan.w;
        canvas.height = Math.ceil(n / COLUMNS) * plan.h;
        const ctx = canvas.getContext("2d");
        if (!ctx) return info;
        ctx.imageSmoothingQuality = "high";   // a frame may be many times larger
        for (let i = 0; i < n; i += 1) {
          const time = seeks[level][part * PER_PART + i];
          const x = (i % COLUMNS) * plan.w;
          const y = Math.floor(i / COLUMNS) * plan.h;
          let frame: CanvasImageSource;
          try {
            frame = await frames.frame(time);
          } catch (err) {
            // Stopped; never a frame, so not one this browser can show; the
            // source itself failed; or Telegram is out of reach for now.
            if (signal?.aborted || !good || frames.failed() || (missed += 1) >= MISSES) throw err;
            ctx.drawImage(held, x, y);
            continue;
          }
          good = true;
          missed = 0;
          ctx.drawImage(frame, x, y, plan.w, plan.h);
          heldCtx.drawImage(frame, 0, 0, plan.w, plan.h);
          const m = part * PER_PART + i;
          await sender?.send(level, m, frameTime(plan, level, m), frame, width, height);
        }
        const image = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/webp", 0.85));
        if (!image || signal?.aborted) return info;
        await api.putSheet(drive, id, level, part, image);
      }
      if (sender && level + 1 === Math.min(sender.levels, target)) {
        if (sender.thumbnail) {
          const time = thumbnailTime(duration);
          try {
            await frames.start([time], ...sender.size(width, height));
            await sender.sendThumbnail(time, await frames.frame(time), width, height);
          } catch {
            /* the thumbnail itself is looked at in any case */
          }
        }
        void sender.done();
      }
      plan = { ...plan, levels: level + 1 };
      info = await api.putFileInfo(drive, id, { sheets: plan });
      onLevel?.(info);
      onProgress?.((level + 1 - first) / (target - first));
    }
    return info;
  } catch {
    return info;   // not decodable here, a seek that never finished, or stopped
  } finally {
    frames?.close();
    if (local) URL.revokeObjectURL(url);
  }
}

/** Where to seek for each frame of levels 0 to `levels` - 1: its moment, or
 * with `keys` the nearest keyframe no earlier frame took, if one is within
 * half the gap between frames once its level is made. A frame with none is
 * sought a little early, not at a keyframe: one further off would show another
 * frame's moment, and one taken would show the same picture twice. Worked out from level 0
 * every time, so levels made later know which keyframes earlier ones took. */
function seekTimes(plan: SheetsInfo, levels: number, keys: Keyframes | null): number[][] {
  const used = new Set<number>();
  const out: number[][] = [];
  for (let level = 0; level < levels; level += 1) {
    const within = plan.span / (plan.base * 2 ** level) / 2;
    const times: number[] = [];
    let last = -Infinity;   // in order, so the player only seeks forward
    for (let m = 0; m < levelFrames(plan.base, level); m += 1) {
      const time = frameTime(plan, level, m);
      // The first frame is a moment in, past a black start; keyframe 0 is at the start.
      const from = Math.max(last, framePlace(plan.base, level, m) === 0 ? time / 2 : -Infinity);
      const key = keys && nearestKeyframe(keys, time, within, from, used);
      if (!keys) {
        times.push(time);
      } else if (key === null) {
        // As little past the keyframe before it as the frame's place allows:
        // that is what the player fetches.
        times.push(Math.max(time - within / 2, from, 0));
      } else {
        used.add(key);
        times.push(Math.min(key + keys.nudge, plan.span));
      }
      last = times[times.length - 1];
    }
    out.push(times);
  }
  return out;
}

// One local video at a time: each decodes the whole way through.
let localChain: Promise<unknown> = Promise.resolve();

function inTurn<T>(work: () => Promise<T>): Promise<T> {
  const job = localChain.then(work);
  localChain = job.catch(() => null);
  return job;
}

// The server makes previews itself of a new video that has none after a while,
// by reading it back from Telegram. While one is waiting its turn here, or
// being made, this tab keeps telling it not to; once the tab is closed, or the
// browser has frozen it, the server hears no more and goes ahead.
const CLAIM_EVERY = 45_000;   // a hidden tab's timers may be a minute late; the server allows three
const CLAIM_MOST = 1000;      // in one request
const claimed = new Map<string, Set<string>>();   // drive -> its videos
let claiming: ReturnType<typeof setInterval> | undefined;

function sendClaims() {
  for (const [drive, ids] of claimed) {
    const all = [...ids];
    for (let i = 0; i < all.length; i += CLAIM_MOST) {
      void api.claimSheets(drive, all.slice(i, i + CLAIM_MOST)).catch(() => undefined);
    }
  }
}

/** Keeps the server from making the video's sheets until the function returned is called. */
function claim(drive: string, id: string): () => void {
  const ids = claimed.get(drive) ?? new Set<string>();
  claimed.set(drive, ids.add(id));
  void serverAnswer.then((makes) => {
    if (makes && claimed.size > 0) claiming ??= setInterval(sendClaims, CLAIM_EVERY);
  });
  return () => {
    ids.delete(id);
    if (ids.size === 0 && claimed.get(drive) === ids) claimed.delete(drive);
    if (claimed.size === 0) {
      clearInterval(claiming);
      claiming = undefined;
    }
  };
}

/** Made from the local copy right after an upload, every level at once: the
 * file is here, so it costs nothing from Telegram. A video this browser can't
 * make them of is left to the server, when it makes them: its first levels,
 * as for any video not yet opened. */
export async function sendSheets(drive: string, id: string, file: File): Promise<FileInfo | null> {
  if (previewKind(file.name, file.size) !== "video") return null;
  const release = claim(drive, id);
  const sender = new FrameSender(drive, id);
  let info: FileInfo | null = null;
  try {
    info = await inTurn(() => makeSheets(drive, id, file, { decode: true, sender })).catch(() => null);
    if (complete(info?.sheets)) return info;
    // A player can't show a transport stream. Nor, most likely, anything else
    // WebCodecs can't, so with the tab hidden that isn't worth waiting for if
    // the server can do it now.
    const leave = document.hidden && canDecodeFrames() && (await serverAnswer);
    if (!isTransportStream(file.name) && !leave) {
      // Waits for the tab outside the line, so videos that need no player go on.
      const play = () => inTurn(() => makeSheets(drive, id, file, { known: info?.sheets, sender }));
      info = await whileShown(async () => (info = (await play()) ?? info), (made) => complete(made?.sheets));
    }
  } finally {
    release();
  }
  if (info || !(await serverAnswer)) return info;
  return makeSheetsOnServer(drive, id, { upTo: FIRST_LEVELS, keep: true });
}

// --- files in the old format ---------------------------------------------------------

// A video stored in the old format would have every frame fetched as a whole
// 16 MB piece, so it gets its sheets once it is rewritten instead. What was
// asked to be rewritten is remembered in this browser (a rewrite can take
// hours, through reloads and closed tabs), and its videos are done the next
// time the drive is open with no rewrite running.

const oldFormat = new Set<string>();

/** Whether the video was found to be in the old format. */
export const isOldFormat = (drive: string, id: string) => oldFormat.has(`${drive}\n${id}`);

/** Whether the video is in the old format, asked of the server (which only reads its database). */
export async function checkOldFormat(drive: string, entry: Entry): Promise<boolean> {
  const chunks = await api.chunkFormats(drive, entry.id).catch(() => null);
  if (!chunks || chunks.legacy === 0) return false;
  oldFormat.add(`${drive}\n${entry.id}`);
  return true;
}

type LooseFile = { id: string; name: string; size: number };
/** Videos waiting for a rewrite: under these folders, these files, or the whole
 * drive; `since` is when the last were added, as only what the server says
 * after that can tell the rewrite is over. */
export type Waiting = { all: boolean; folders: string[]; files: LooseFile[]; since: number };

const WAITING_KEY = "tgdrive.sheetsAfterRewrite";
const waitListeners = new Set<() => void>();

function readWaiting(): Record<string, Waiting> {
  try {
    return JSON.parse(localStorage.getItem(WAITING_KEY) ?? "{}") as Record<string, Waiting>;
  } catch {
    return {};
  }
}

let waiting = readWaiting();

function writeWaiting(next: Record<string, Waiting>) {
  waiting = next;
  try {
    localStorage.setItem(WAITING_KEY, JSON.stringify(next));
  } catch {
    /* private mode: it lasts as long as the tab */
  }
  for (const listener of waitListeners) listener();
}

// Another tab started a rewrite, or made the previews.
if (typeof window !== "undefined") {
  window.addEventListener("storage", (e) => {
    if (e.key !== WAITING_KEY) return;
    waiting = readWaiting();
    for (const listener of waitListeners) listener();
  });
}

const subscribeWaiting = (listener: () => void) => {
  waitListeners.add(listener);
  return () => void waitListeners.delete(listener);
};

/** The drive's videos waiting for a rewrite to finish, if any. */
export function useWaitingForRewrite(drive: string): Waiting | undefined {
  return useSyncExternalStore(subscribeWaiting, () => waiting[drive]);
}

/** These items (folders' contents too), or the whole drive, are being rewritten: their videos get sheets after. */
export function sheetsAfterRewrite(drive: string, items: Entry[] | null) {
  const w = waiting[drive] ?? { all: false, folders: [], files: [], since: 0 };
  const folders = new Set(w.folders);
  const files = new Map(w.files.map((f) => [f.id, f]));
  for (const item of items ?? []) {
    if (item.kind === "dir") folders.add(item.id);
    else if (lacksSheet(item)) files.set(item.id, { id: item.id, name: item.name, size: item.size });
  }
  if (items !== null && folders.size === w.folders.length && files.size === w.files.length) return;
  const next = { all: w.all || items === null, folders: [...folders], files: [...files.values()], since: Date.now() };
  writeWaiting({ ...waiting, [drive]: next });
}

/** Those are done (or given up on): forgets them, keeping any added since. */
export function doneWaiting(drive: string, done: Waiting) {
  const w = waiting[drive];
  if (!w) return;
  const next = {
    all: w.all && !done.all,
    folders: w.folders.filter((f) => !done.folders.includes(f)),
    files: w.files.filter((f) => !done.files.some((d) => d.id === f.id)),
    since: w.since,
  };
  const rest = { ...waiting };
  if (next.all || next.folders.length || next.files.length) rest[drive] = next;
  else delete rest[drive];
  writeWaiting(rest);
}

/** The videos waiting that still have no sheet: the folders' looked through again, so new and deleted files count. */
export async function rewrittenVideos(drive: string, w: Waiting): Promise<Entry[]> {
  for (const k of [...oldFormat]) if (k.startsWith(`${drive}\n`)) oldFormat.delete(k);
  const found = new Map<string, Entry>();
  for (const folder of w.all ? [null] : w.folders) {
    try {
      for (const e of (await api.tree(drive, folder)).entries) if (lacksSheet(e)) found.set(e.id, e);
    } catch {
      /* gone */
    }
  }
  const loose = w.files.filter((f) => !found.has(f.id));
  if (loose.length > 0) {
    // Their details say whether they have sheets now; one that is gone isn't in them.
    const infos = await api.filesInfo(drive, loose.map((f) => f.id));
    for (const f of loose) {
      if (!(f.id in infos) || (infos[f.id].sheets?.levels ?? 0) > 0) continue;
      found.set(f.id, { ...f, kind: "file", created_at: 0, thumb: false, sheet: false });
    }
  }
  return [...found.values()];
}
