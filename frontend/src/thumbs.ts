import { useSyncExternalStore } from "react";

import { api, type Entry, type FileInfo } from "./api";
import { readExif, seconds } from "./fileinfo";
import { previewKind } from "./format";
import { canDecodeFrames, openDecoded, whileShown } from "./frames";
import { firstPage, UndrawablePage } from "./pdf/page";
import { forgetSheets } from "./sheets";
import { comicPages, listZip, pageType, readZipEntry, ZipError, type ZipSource } from "./zip";

/** Matches the server: larger images are not fetched from Telegram just to thumbnail them. */
const SERVER_SOURCE_MAX = 50 * 1024 * 1024;
const SIZE = 320;
/** Thumbnails that are still being made hold a connection, and the browser has
 * six. At most this many for showing and for making them, and in all. */
const PARALLEL = { show: 3, make: 3 };
const PARALLEL_ALL = 5;
/** How many files makeThumbnail() can usefully work on at once. */
export const MAKE_PARALLEL = PARALLEL.make;

/** Runs `work`, which reads files from the server to make something of them, alongside makeThumbnail()'s. */
export const inMakeLane = <T,>(work: () => Promise<T>): Promise<T> => slot("make", work);

/** Whether asking the server for a thumbnail can succeed. */
export function hasThumbnail(entry: Entry): boolean {
  if (entry.kind !== "file") return false;
  return entry.thumb || (previewKind(entry.name, entry.size) === "image" && entry.size <= SERVER_SOURCE_MAX);
}

// --- loading -----------------------------------------------------------------

// Object URLs for this tab only. The server sends thumbnails with no-store,
// so decrypted previews never land in the browser's disk cache.
const cache = new Map<string, string | null>();
const pending = new Map<string, Promise<string | null>>();
// Thumbnails this tab is making from a just-uploaded file. Asking the server
// meanwhile would have it fetch the whole file back from Telegram to make one.
const making = new Map<string, Promise<void>>();
// Audio files found to have no cover art, so they aren't fetched again to look.
const coverless = new Set<string>();

type Lane = keyof typeof PARALLEL;
const active: Record<Lane, number> = { show: 0, make: 0 };
const waiting: Record<Lane, (() => void)[]> = { show: [], make: [] };

const key = (drive: string, id: string) => `${drive}\n${id}`;

/** Lets in whoever there is room for; showing goes before making. */
function admit() {
  for (const lane of ["show", "make"] as const) {
    while (waiting[lane].length && active[lane] < PARALLEL[lane] && active.show + active.make < PARALLEL_ALL) {
      active[lane] += 1;
      waiting[lane].shift()?.();
    }
  }
}

async function slot<T>(lane: Lane, work: () => Promise<T>): Promise<T> {
  await new Promise<void>((resolve) => {
    waiting[lane].push(resolve);
    admit();
  });
  try {
    return await work();
  } finally {
    active[lane] -= 1;
    admit();
  }
}

export function cachedThumbnail(drive: string, id: string): string | null | undefined {
  return cache.get(key(drive, id));
}

// Bumped when a thumbnail changes under a component already showing one.
const versions = new Map<string, number>();
const listeners = new Set<() => void>();

function changed(k: string) {
  versions.set(k, (versions.get(k) ?? 0) + 1);
  for (const listener of listeners) listener();
}

/** Changes when this file's thumbnail is replaced, so whatever shows it loads it again. */
export function useThumbnailVersion(drive: string, id: string): number {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => versions.get(key(drive, id)) ?? 0,
  );
}

/** Resolves to an object URL, or null when there is no thumbnail. */
export async function loadThumbnail(drive: string, id: string, lane: Lane = "show"): Promise<string | null> {
  const k = key(drive, id);
  await making.get(k);
  if (cache.has(k)) return Promise.resolve(cache.get(k) ?? null);
  let job = pending.get(k);
  if (!job) {
    job = slot(lane, async () => {
      const res = await fetch(api.thumbnailUrl(drive, id));
      if (res.ok) return URL.createObjectURL(await res.blob());
      return res.status === 404 ? null : undefined;
    })
      .catch(() => undefined)
      .then((url) => {
        pending.delete(k);
        // 404 means "none" and is remembered; other failures are retried next time.
        if (url !== undefined) cache.set(k, url);
        return url ?? null;
      });
    pending.set(k, job);
  }
  return job;
}

function remember(drive: string, id: string, image: Blob) {
  const k = key(drive, id);
  const old = cache.get(k);
  if (old) URL.revokeObjectURL(old);
  cache.set(k, URL.createObjectURL(image));
  changed(k);
}

function forget(k: string) {
  const old = cache.get(k);
  if (old) URL.revokeObjectURL(old);
  cache.delete(k);
}

/** Drop decrypted thumbnails (and video preview sheets) from memory, for one drive or all of them. */
export function forgetThumbnails(drive?: string) {
  for (const k of [...cache.keys()]) {
    if (drive === undefined || k.startsWith(`${drive}\n`)) forget(k);
  }
  forgetSheets(drive);
}

// --- making them in the browser ----------------------------------------------

function toBlob(source: CanvasImageSource, width: number, height: number): Promise<Blob | null> {
  const scale = Math.min(1, SIZE / Math.max(width, height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  const ctx = canvas.getContext("2d");
  if (!ctx) return Promise.resolve(null);
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  // Browsers that can't encode WebP fall back to PNG; the server re-encodes either way.
  return new Promise((resolve) => canvas.toBlob(resolve, "image/webp", 0.8));
}

/** A thumbnail (when one can be drawn) and what was learned while decoding.
 * `refused`: the player can't show it, rather than took too long or was stopped. */
type Look = { image: Blob | null; info: FileInfo; refused?: boolean };

async function fromImage(file: Blob): Promise<Look> {
  const bitmap = await createImageBitmap(file);
  try {
    const info = { width: bitmap.width, height: bitmap.height, ...(await readExif(file)) };
    return { image: await toBlob(bitmap, bitmap.width, bitmap.height), info };
  } finally {
    bitmap.close();
  }
}

/** A comic's cover: its first page, read from the zip without fetching the
 * rest. `index` is where to read the zip's index, if not from `source`. */
async function fromComic(
  source: ZipSource,
  size: number,
  signal?: AbortSignal,
  index: ZipSource = source,
): Promise<Blob | null> {
  const [first] = comicPages(await listZip(index, size, signal));
  if (!first) return null;
  const page = await readZipEntry(source, size, first, pageType(first.path), signal);
  return (await fromImage(page)).image;
}

/** A PDF's first page, read from the file without fetching the rest. `opening`
 * is where to read its start, if not from `source`. */
async function fromPdf(source: Blob | string, size: number, signal?: AbortSignal, opening?: string): Promise<Blob | null> {
  // Drawn larger than needed and scaled down, which keeps small text smooth.
  const page = await firstPage({ source, opening, size, side: SIZE * 2 }, signal);
  if (!page) return null;
  const bitmap = await createImageBitmap(page);
  try {
    return await toBlob(bitmap, bitmap.width, bitmap.height);
  } finally {
    bitmap.close();
  }
}

/** The cover art inside an audio file (album art), or null if it has none that can be drawn. */
async function fromCover(source: Blob | string, size: number, signal?: AbortSignal): Promise<Blob | null> {
  // Mediabunny is large, and only needed here and by the player.
  const { coverArt } = await import("./player/cover");
  return firstDrawable(await coverArt(source, size, signal));
}

/** Draws the frame the video element is showing. */
function captureFrame(video: HTMLVideoElement): Promise<Blob | null> {
  if (!video.videoWidth || !video.videoHeight) return Promise.resolve(null);
  return toBlob(video, video.videoWidth, video.videoHeight);
}

/** Where a video's thumbnail is taken: a tenth of the way in, but at least
 * 3 s and at most 3 min, so it's a real scene rather than a black title card
 * or a logo. Never past halfway, for short clips. */
export function frameTime(duration: number): number {
  if (!Number.isFinite(duration) || duration <= 0) return 0;
  return Math.min(Math.max(duration * 0.1, 3), 180, duration / 2);
}

/** Loads media (a local copy, or a URL on this server) far enough to answer
 * `read`, then lets it go. */
function fromMedia(
  source: Blob | string,
  tag: "video" | "audio",
  read: (media: HTMLMediaElement, done: (look: Look) => void, info: FileInfo) => void,
  signal?: AbortSignal,
): Promise<Look> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve({ image: null, info: {} });
    const local = typeof source !== "string";
    const url = local ? URL.createObjectURL(source) : source;
    const media = document.createElement(tag);
    const info: FileInfo = {};
    const done = (look: Look) => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", stop);
      media.removeAttribute("src");
      media.load();
      if (local) URL.revokeObjectURL(url);
      resolve(look);
    };
    // From the server, the frame may first have to come from Telegram.
    const timer = setTimeout(() => done({ image: null, info }), local ? 15_000 : 45_000);
    const stop = () => done({ image: null, info });
    signal?.addEventListener("abort", stop);
    media.muted = true;
    // From the server, only what the seek needs: each byte read may first come from Telegram.
    media.preload = tag === "video" && local ? "auto" : "metadata";
    media.onerror = () => {
      const code = media.error?.code;
      done({ image: null, info, refused: code === MediaError.MEDIA_ERR_DECODE || code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED });
    };
    read(media, done, info);
    media.src = url;
  });
}

/** The frame at frameTime(), of a local copy with WebCodecs, which a hidden
 * tab can do too; otherwise with a player, once the tab is shown. */
async function fromVideo(source: Blob | string, signal?: AbortSignal): Promise<Look> {
  if (typeof source !== "string") {
    const look = await fromDecoded(source, signal).catch(() => null);
    if (look) return look;
    // A player most likely can't either: not worth waiting for the tab.
    if (document.hidden && canDecodeFrames()) return { image: null, info: {} };
  }
  return whileShown(() => fromPlayer(source, signal), (look) => !!look.image, signal)
    .catch(() => ({ image: null, info: {} }));
}

async function fromDecoded(file: Blob, signal?: AbortSignal): Promise<Look | null> {
  const frames = await openDecoded(file, signal);
  if (!frames) return null;
  try {
    const { width, height, duration } = frames;
    const time = frameTime(duration);
    await frames.start([time], width, height);
    const image = await toBlob(await frames.frame(time), width, height);
    return { image, info: { width, height, duration: seconds(duration) } };
  } finally {
    frames.close();
  }
}

/** Seeks to frameTime() and draws that frame. */
const fromPlayer = (source: Blob | string, signal?: AbortSignal) =>
  fromMedia(source, "video", (media, done, info) => {
    const video = media as HTMLVideoElement;
    video.onloadedmetadata = () => {
      Object.assign(info, { width: video.videoWidth || undefined, height: video.videoHeight || undefined });
      info.duration = seconds(video.duration);
      video.currentTime = frameTime(video.duration);
    };
    video.onseeked = () =>
      void captureFrame(video).then(
        // Loaded, but with no picture: only its sound can be played here.
        (image) => done({ image, info, refused: !image && !video.videoWidth }),
        () => done({ image: null, info }),
      );
  }, signal);

const audioInfo = (file: Blob) =>
  fromMedia(file, "audio", (audio, done, info) => {
    audio.onloadedmetadata = () => {
      info.duration = seconds(audio.duration);
      done({ image: null, info });
    };
  });

/** The first of the pictures that can be drawn, as a thumbnail. */
async function firstDrawable(pictures: Blob[]): Promise<Blob | null> {
  for (const picture of pictures) {
    const image = await fromImage(picture).then((look) => look.image, () => null);
    if (image) return image;
  }
  return null;
}

/** Audio from a local copy: its length, its song details, and its cover art if it has any. */
async function fromAudio(file: Blob): Promise<Look & { coverless: boolean }> {
  const { songTags } = await import("./player/cover");
  const [{ info }, tags] = await Promise.all([
    audioInfo(file),
    songTags(file, file.size).catch(() => undefined),
  ]);
  const cover = tags ? await firstDrawable(tags.images) : undefined;
  return { image: cover ?? null, info: { ...tags?.song, ...info }, coverless: cover === null };
}

/** Songs looked at in this tab and found to have no tags, so they aren't read again. */
const tagless = new Set<string>();

/** Whether the file's details include any of a song's own tags. */
export const hasSongInfo = (info: FileInfo | undefined) =>
  !!info && ["title", "artist", "album", "album_artist", "track", "disc", "year", "genre"].some((k) => k in info);

/** Whether the song was looked at and has no tags. */
export const hasNoTags = (drive: string, id: string) => tagless.has(key(drive, id));

/** Reads a song's tags from the server's copy (only the part that holds them)
 * and saves them. Resolves to the details as the server now has them, or null
 * if it has none (hasNoTags() then says so) or they couldn't be read. */
export function readSongDetails(drive: string, entry: Entry, signal: AbortSignal): Promise<FileInfo | null> {
  return slot("make", async () => {
    if (signal.aborted) return null;
    try {
      const { songTags } = await import("./player/cover");
      const { song } = await songTags(api.fileUrl(drive, entry.id), entry.size, signal);
      if (Object.keys(song).length === 0) {
        tagless.add(key(drive, entry.id));
        return null;
      }
      return await api.putFileInfo(drive, entry.id, song);
    } catch {
      return null;   // not readable here, or stopped
    }
  });
}

/** Whether the file was looked at and has nothing to make a thumbnail from. */
export const hasNoCover = (drive: string, id: string) => coverless.has(key(drive, id));

/** Made from the local copy right after an upload, so Telegram is never asked
 * for the file: a thumbnail for images, videos, comics, PDFs and audio with cover art, and details (dimensions,
 * duration, when it was taken) for anything. Best effort: formats the browser
 * can't decode get neither. What the server made of the file as it came in
 * (`entry.thumb`: a photo's thumbnail, a song's cover) isn't made again.
 * Returns the details as the server now has them. */
export async function sendDetails(
  drive: string,
  { id, thumb: ready }: Pick<Entry, "id" | "thumb">,
  file: File,
): Promise<{ thumb: boolean; info: FileInfo | null }> {
  const kind = previewKind(file.name, file.size);
  const k = key(drive, id);
  let made = () => {};
  if (kind === "image" || kind === "video" || kind === "comic" || kind === "pdf") {
    making.set(k, new Promise<void>((resolve) => (made = resolve)));
  }
  let look: Look = { image: null, info: {} };
  let thumb = false;
  try {
    try {
      if (kind === "image") {
        // With a thumbnail, the server read the whole photo, its size and date too.
        if (!ready) look = await fromImage(file);
      }
      else if (kind === "video") look = await fromVideo(file);
      else if (kind === "audio") {
        const audio = await fromAudio(file);
        if (audio.coverless) coverless.add(k);
        look = audio;
      }
      else if (kind === "comic") look = { image: await fromComic(file, file.size), info: {} };
      else if (kind === "pdf") look = { image: await fromPdf(file, file.size), info: {} };
    } catch {
      // Not decodable here; the file's own date is still worth keeping.
    }
    if (look.image && !ready) {
      try {
        await api.putThumbnail(drive, id, look.image);
        remember(drive, id, look.image);
        thumb = true;
      } catch {
        /* shown as an icon */
      }
    }
  } finally {
    // Without one, the server may still manage (an image this browser can't decode).
    making.delete(k);
    made();
  }
  const fields = { ...look.info, modified: Math.floor(file.lastModified / 1000) };
  const info = await api.putFileInfo(drive, id, fields).catch(() => null);
  return { thumb, info };
}

async function send(drive: string, id: string, image: Blob | null): Promise<boolean> {
  if (!image) return false;
  try {
    await api.putThumbnail(drive, id, image);
    remember(drive, id, image);
    return true;
  } catch {
    return false;
  }
}

/** For a file opened in the viewer without a thumbnail: saves one from the
 * image being shown. */
export function sendPicture(drive: string, id: string, img: HTMLImageElement): Promise<boolean> {
  if (!img.naturalWidth || !img.naturalHeight) return Promise.resolve(false);
  return toBlob(img, img.naturalWidth, img.naturalHeight).then((image) => send(drive, id, image), () => false);
}

/** The same from a PDF the viewer has fetched. */
export function sendPdfPage(drive: string, id: string, file: Blob): Promise<boolean> {
  return slot("make", () => fromPdf(file, file.size)).then((image) => send(drive, id, image), () => false);
}

/** Saves the frame a video element is showing, so the video being watched
 * isn't downloaded a second time for it. */
export function sendFrame(drive: string, id: string, video: HTMLVideoElement): Promise<boolean> {
  return captureFrame(video).then((image) => send(drive, id, image), () => false);
}

/** Throws the file's thumbnail away and makes a new one, as makeThumbnail()
 * does: images up to 50 MB on the server, which fetches the file itself, so
 * the browser downloads nothing; anything else here. Resolves to
 * whether there is one now. */
export async function regenerateThumbnail(
  drive: string,
  entry: Entry,
  onInfo?: (info: FileInfo, id: string) => void,
): Promise<boolean> {
  const k = key(drive, entry.id);
  try {
    await api.deleteThumbnail(drive, entry.id);
  } catch {
    return false;
  }
  forget(k);
  try {
    return await makeThumbnail(drive, { ...entry, thumb: false, thumb_failed: false }, new AbortController().signal, onInfo);
  } finally {
    changed(k);   // whatever shows it loads the new one, or the icon
  }
}

/** Whether reading the file failed because of what is in it, not because it couldn't be fetched. */
const filesFault = (err: unknown) =>
  err instanceof ZipError || err instanceof UndrawablePage ||
  // What createImageBitmap() says of a picture it can't decode.
  (err instanceof DOMException && (err.name === "InvalidStateError" || err.name === "EncodingError"));

/** Whether the server can hand out the file's start and end now. A player says
 * the same of a file it can't fetch as of one it can't play. */
async function readable(url: string, size: number, signal: AbortSignal): Promise<boolean> {
  if (size === 0) return true;
  for (const at of new Set([0, size - 1])) {
    const res = await fetch(url, { headers: { Range: `bytes=${at}-${at}` }, signal });
    if (res.status !== 206 || (await res.arrayBuffer()).byteLength !== 1) return false;
  }
  return true;
}

/** For a file that has no thumbnail: images the server can thumbnail are left
 * to it, so the browser doesn't download them; larger ones, videos, comics,
 * PDFs and audio are drawn here from the server's copy (a video only as far as
 * the frame, a comic or PDF only its index and first page, audio only its tags).
 * Resolves to whether there is one now; if not, hasNoCover() says whether that
 * is because the file has none. When it is the file's own fault, the server
 * marks it (`thumb_failed`), so runs over many leave it out. Stops early when `signal` aborts. A song's
 * tags are saved on the way, and `onInfo` gets the details as the server now has them. */
export async function makeThumbnail(
  drive: string,
  entry: Entry,
  signal: AbortSignal,
  onInfo?: (info: FileInfo, id: string) => void,
): Promise<boolean> {
  const kind = previewKind(entry.name, entry.size);
  if (kind === "image" && entry.size <= SERVER_SOURCE_MAX) {
    if (entry.thumb_failed) {
      // Asked to try again: the server doesn't while it is marked.
      try {
        await api.deleteThumbnail(drive, entry.id);
      } catch {
        return false;
      }
      forget(key(drive, entry.id));
    }
    return (await loadThumbnail(drive, entry.id, "make")) !== null;
  }
  return slot("make", async () => {
    if (signal.aborted) return false;
    let image: Blob | null = null;
    let impossible = false;
    try {
      const url = api.fileUrl(drive, entry.id);
      const inline = api.fileUrl(drive, entry.id, true);
      if (kind === "image") {
        const res = await fetch(inline, { signal });
        if (res.ok) image = (await fromImage(await res.blob())).image;
      } else if (kind === "video") {
        const look = await fromVideo(inline, signal);
        image = look.image;
        impossible = !image && !!look.refused && (await readable(inline, entry.size, signal));
      } else if (kind === "comic") {
        // The index is at the end and the first page usually at the start: have the server fetch both at once.
        image = await fromComic(url, entry.size, signal, api.fileUrlAhead(drive, entry.id, 0));
        impossible = !image;   // no pages in it
      } else if (kind === "pdf") {
        // The same for its index, and what the first page is made of.
        image = await fromPdf(url, entry.size, signal, api.fileUrlAhead(drive, entry.id, entry.size - 1));
      } else if (kind === "audio") {
        // The tags are read for the cover anyway, so the song's details are kept too.
        const { songTags } = await import("./player/cover");
        const tags = await songTags(url, entry.size, signal);
        if (Object.keys(tags.song).length > 0) {
          const info = await api.putFileInfo(drive, entry.id, tags.song).catch(() => null);
          if (info) onInfo?.(info, entry.id);
        } else tagless.add(key(drive, entry.id));
        image = await firstDrawable(tags.images);
        if (!image) coverless.add(key(drive, entry.id));
        impossible = !image;
      }
    } catch (err) {
      impossible = filesFault(err);   // else it couldn't be fetched, or was stopped
    }
    if (signal.aborted) return false;
    if (impossible) await api.thumbnailFailed(drive, entry.id).catch(() => undefined);
    return send(drive, entry.id, image);
  });
}
