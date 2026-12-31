// Frames of a video, for its thumbnail and preview sheets.
//
// A media element in a tab that isn't shown (minimised, or behind another) may
// never load: Chromium puts it off until the tab is shown again. So a local
// copy is read with mediabunny and WebCodecs, which work whether or not the
// tab is shown; what only an element can read waits for the tab (whileShown).

/** Where frames come from, in order: start() with the times, then frame() once for each. */
export type FrameSource = {
  width: number;
  height: number;
  duration: number;
  start: (times: number[], width: number, height: number) => Promise<void>;
  /** The next frame, to draw at once. Rejects if it can't be had. */
  frame: (time: number) => Promise<CanvasImageSource>;
  /** Whether it can give no more frames at all. */
  failed: () => boolean;
  close: () => void;
};

/** Where a video's thumbnail is taken: a tenth of the way in, but at least
 * 3 s and at most 3 min, so it's a real scene rather than a black title card
 * or a logo. Never past halfway, for short clips. */
export function frameTime(duration: number): number {
  if (!Number.isFinite(duration) || duration <= 0) return 0;
  return Math.min(Math.max(duration * 0.1, 3), 180, duration / 2);
}

/** Longest wait for one decoded frame, which may be far from its keyframe. */
const FRAME_WAIT = 60_000;

/** Browsers have WebCodecs only on https and localhost. */
export const canDecodeFrames = () => typeof VideoDecoder !== "undefined";

function within<T>(work: Promise<T>, ms: number, signal?: AbortSignal): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    if (signal?.aborted) return reject(new Error("stopped"));
    const stop = () => reject(new Error("stopped"));
    const timer = setTimeout(() => reject(new Error("took too long")), ms);
    signal?.addEventListener("abort", stop, { once: true });
    work.then(resolve, reject).finally(() => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", stop);
    });
  });
}

/** A local copy read with WebCodecs, or null if this browser can't. */
export async function openDecoded(file: Blob, signal?: AbortSignal): Promise<FrameSource | null> {
  if (!canDecodeFrames()) return null;
  // Mediabunny is large, so only once there is a video to read.
  const { ALL_FORMATS, BlobSource, CanvasSink, Input } = await import("mediabunny");
  const input = new Input({ source: new BlobSource(file), formats: ALL_FORMATS });
  try {
    const open = async () => {
      const track = await input.getPrimaryVideoTrack();
      if (!track || !(await track.canDecode())) return null;
      const [width, height, end, first] = await Promise.all([
        track.getDisplayWidth(),
        track.getDisplayHeight(),
        input.computeDuration(),
        track.getFirstTimestamp(),
      ]);
      return { track, width, height, end, first };
    };
    const opened = await within(open(), FRAME_WAIT, signal);
    if (!opened) {
      input.dispose();
      return null;
    }
    const { track, width, height, end, first } = opened;
    // A transport stream's clock starts anywhere; players count from its first frame.
    const offset = /\.(ts|mts|m2ts)$/i.test((file as File).name ?? "") ? first : 0;
    let frames: AsyncGenerator<{ canvas: CanvasImageSource } | null, void, unknown> | null = null;
    let failed = false;
    return {
      width,
      height,
      duration: end - offset,
      start: async (times, w, h) => {
        void frames?.return().catch(() => undefined);
        const sink = new CanvasSink(track, { width: w, height: h, fit: "fill" });
        frames = sink.canvasesAtTimestamps(times.map((t) => Math.max(t + offset, first)));
      },
      frame: async () => {
        try {
          const next = await within(frames!.next(), FRAME_WAIT, signal);
          if (next.done) throw new Error("no more frames");
          if (next.value) return next.value.canvas;
        } catch (err) {
          failed = true;   // the ones after it would be out of step
          throw err;
        }
        throw new Error("no frame there");
      },
      failed: () => failed,
      close: () => {
        void frames?.return().catch(() => undefined);
        input.dispose();
      },
    };
  } catch (err) {
    input.dispose();
    throw err;
  }
}

/** Resolves once the tab is shown (at once if it is); rejects if stopped. */
function shown(signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(new Error("stopped"));
    if (!document.hidden) return resolve();
    const finish = () => {
      if (document.hidden && !signal?.aborted) return;
      document.removeEventListener("visibilitychange", finish);
      signal?.removeEventListener("abort", finish);
      if (signal?.aborted) reject(new Error("stopped"));
      else resolve();
    };
    document.addEventListener("visibilitychange", finish);
    signal?.addEventListener("abort", finish);
  });
}

const TRIES = 5;

/** Does `work`, which needs a media element, once the tab is shown; and again,
 * a few times, while it isn't `done` and the tab was hidden meanwhile. */
export async function whileShown<T>(work: () => Promise<T>, done: (result: T) => boolean, signal?: AbortSignal): Promise<T> {
  for (let tries = 1; ; tries += 1) {
    await shown(signal);
    let hidden = false;
    const watch = () => (hidden ||= document.hidden);
    document.addEventListener("visibilitychange", watch);
    try {
      const result = await work();
      if (done(result) || !hidden || tries >= TRIES || signal?.aborted) return result;
    } finally {
      document.removeEventListener("visibilitychange", watch);
    }
  }
}
