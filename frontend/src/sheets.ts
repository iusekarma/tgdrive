import { useSyncExternalStore } from "react";

import { api, type Entry, type FileInfo, type SheetsInfo } from "./api";
import { isTransportStream, previewKind } from "./format";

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
/** How many levels a run over many videos makes; their player makes the rest when they're watched. */
export const FIRST_LEVELS = 2;

/** Whether a preview sheet can be made of the file: a video the browser can seek
 * on its own (a transport stream only plays through mpegts.js). */
export const canSheet = (entry: Entry) =>
  entry.kind === "file" && previewKind(entry.name, entry.size) === "video" && !isTransportStream(entry.name);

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
const loaded = new Map<string, Loaded>();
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
      if (res.status === 404) return void loaded.set(k, null);
      if (!res.ok) return void failed.set(k, Date.now());
      const url = URL.createObjectURL(await res.blob());
      const img = new Image();
      img.src = url;
      try {
        await img.decode();
      } catch {
        URL.revokeObjectURL(url);
        return void loaded.set(k, null);
      }
      loaded.set(k, { img, url });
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
  for (const [k, sheet] of [...loaded]) {
    if (!k.startsWith(prefix)) continue;
    if (sheet) URL.revokeObjectURL(sheet.url);
    loaded.delete(k);
  }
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
  /** After each level is saved, with the details as the server now has them. */
  onLevel?: (info: FileInfo) => void;
};

/** Draws the levels a video doesn't have yet with a hidden player, seeking from
 * frame to frame in order, and saves each as it is finished. `source` is a
 * local copy (right after uploading it) or the server's, of which the player
 * fetches only what each seek needs. Resolves to the details as the server
 * has them after the last level saved, or null if none could be. */
export async function makeSheets(
  drive: string,
  id: string,
  source: Blob | string,
  { known, upTo = Infinity, signal, onLevel }: MakeOptions = {},
): Promise<FileInfo | null> {
  const local = typeof source !== "string";
  const url = local ? URL.createObjectURL(source) : source;
  // From the server, each frame may first have to come from Telegram.
  const wait = local ? 15_000 : 45_000;
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.preload = local ? "auto" : "metadata";
  let info: FileInfo | null = null;
  try {
    await mediaEvent(video, "loadedmetadata", () => (video.src = url), wait, signal);
    const duration = video.duration;
    if (!Number.isFinite(duration) || duration <= 0 || !video.videoWidth || !video.videoHeight) return null;
    let plan = known && known.levels > 0 ? known : newPlan(duration, video.videoWidth, video.videoHeight);
    const target = Math.min(sheetLevels(plan.base, plan.span), upTo);
    if (plan.levels >= target) return { sheets: plan };
    for (let level = plan.levels; level < target; level += 1) {
      const count = levelFrames(plan.base, level);
      for (let part = 0; part * PER_PART < count; part += 1) {
        const n = Math.min(PER_PART, count - part * PER_PART);
        const canvas = document.createElement("canvas");
        canvas.width = COLUMNS * plan.w;
        canvas.height = Math.ceil(n / COLUMNS) * plan.h;
        const ctx = canvas.getContext("2d");
        if (!ctx) return info;
        for (let i = 0; i < n; i += 1) {
          const time = frameTime(plan, level, part * PER_PART + i);
          await mediaEvent(video, "seeked", () => (video.currentTime = time), wait, signal);
          ctx.drawImage(video, (i % COLUMNS) * plan.w, Math.floor(i / COLUMNS) * plan.h, plan.w, plan.h);
        }
        const image = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/webp", 0.85));
        if (!image || signal?.aborted) return info;
        await api.putSheet(drive, id, level, part, image);
      }
      plan = { ...plan, levels: level + 1 };
      info = await api.putFileInfo(drive, id, { sheets: plan });
      onLevel?.(info);
    }
    return info;
  } catch {
    return info;   // not decodable here, a seek that never finished, or stopped
  } finally {
    video.removeAttribute("src");
    video.load();
    if (local) URL.revokeObjectURL(url);
  }
}

// One local video at a time: each decodes the whole way through.
let localChain: Promise<unknown> = Promise.resolve();

/** Made from the local copy right after an upload, every level at once: the
 * file is here, so it costs nothing from Telegram. */
export function sendSheets(drive: string, id: string, file: File): Promise<FileInfo | null> {
  if (previewKind(file.name, file.size) !== "video" || isTransportStream(file.name)) return Promise.resolve(null);
  const job = localChain.then(() => makeSheets(drive, id, file));
  localChain = job.catch(() => null);
  return job;
}

// --- files in the old format ---------------------------------------------------------

// A video stored in the old format would have every frame fetched as a whole
// 16 MB piece, so it gets its sheets once it is rewritten instead: those met
// on the way are remembered here, with whatever was asked to be rewritten,
// and done when a rewrite finishes.

const oldFormat = new Set<string>();
type Waiting = { all: boolean; files: Map<string, Entry>; folders: Set<string> };
const afterRewrite = new Map<string, Waiting>();

const waitingFor = (drive: string) => {
  let w = afterRewrite.get(drive);
  if (!w) afterRewrite.set(drive, (w = { all: false, files: new Map(), folders: new Set() }));
  return w;
};

/** Whether the video was found to be in the old format; it waits for a rewrite. */
export const isOldFormat = (drive: string, id: string) => oldFormat.has(`${drive}\n${id}`);

/** Whether the video is in the old format, asked of the server (which only reads its database). */
export async function checkOldFormat(drive: string, entry: Entry): Promise<boolean> {
  const chunks = await api.chunkFormats(drive, entry.id).catch(() => null);
  if (!chunks || chunks.legacy === 0) return false;
  oldFormat.add(`${drive}\n${entry.id}`);
  waitingFor(drive).files.set(entry.id, entry);
  return true;
}

/** These items (folders' contents too), or the whole drive, are being rewritten: their videos get sheets after. */
export function sheetsAfterRewrite(drive: string, items: Entry[] | null) {
  const w = waitingFor(drive);
  if (items === null) w.all = true;
  for (const item of items ?? []) {
    if (item.kind === "dir") w.folders.add(item.id);
    else if (canSheet(item)) w.files.set(item.id, item);
  }
}

/** When a rewrite has finished: the videos waiting for it that have no sheet yet. */
export async function takeAfterRewrite(drive: string): Promise<Entry[]> {
  const w = afterRewrite.get(drive);
  if (!w) return [];
  afterRewrite.delete(drive);
  for (const k of [...oldFormat]) if (k.startsWith(`${drive}\n`)) oldFormat.delete(k);
  const found = new Map<string, Entry>();
  const under = w.all ? [null] : [...w.folders];
  for (const folder of under) {
    try {
      for (const e of (await api.tree(drive, folder)).entries) found.set(e.id, e);
    } catch {
      /* gone */
    }
  }
  for (const [id, e] of w.files) if (!found.has(id)) found.set(id, e);
  return [...found.values()].filter((e) => canSheet(e) && !e.sheet);
}

/** Whether videos are waiting for a rewrite to finish. */
export const waitingForRewrite = (drive: string) => afterRewrite.has(drive);
