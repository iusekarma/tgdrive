/** A PDF's first page, drawn by PDFium in a worker of its own. A PDF's index
 * is usually at its end, so a file on the server is read there and around its
 * first page, and the rest isn't fetched. */

export interface PageRequest {
  /** A URL on this server (read with range requests), or a local copy. */
  source: Blob | string;
  /** Where to read the start of the file, if not from `source`. */
  opening?: string;
  size: number;
  /** The longest side, in pixels. */
  side: number;
}

/** "undrawable": because of the file itself. null: something else went wrong. */
export type PageReply = { width: number; height: number; pixels: Uint8ClampedArray<ArrayBuffer> } | "undrawable" | null;

/** The page can't be drawn, now or later: the file is damaged, needs a password, or takes too much reading. */
export class UndrawablePage extends Error {}

/** PDFium counts bytes in 32 bits, signed in places. */
const SIZE_MAX = 2 ** 31 - 1;
const LOCAL_TIMEOUT = 20_000;
/** The parts it needs may first have to come from Telegram. */
const SERVER_TIMEOUT = 60_000;

/** The first page, or null if it couldn't be read, took too long or was stopped. Throws UndrawablePage. */
export function firstPage(request: PageRequest, signal?: AbortSignal): Promise<ImageData | null> {
  if (signal?.aborted) return Promise.resolve(null);
  if (request.size === 0 || request.size > SIZE_MAX) return Promise.reject(new UndrawablePage());
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL("./worker.ts", import.meta.url), { type: "module" });
    const end = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", stop);
      worker.terminate();
    };
    const done = (page: ImageData | null) => {
      end();
      resolve(page);
    };
    const stop = () => done(null);
    const timer = setTimeout(stop, typeof request.source === "string" ? SERVER_TIMEOUT : LOCAL_TIMEOUT);
    signal?.addEventListener("abort", stop);
    worker.onerror = stop;
    worker.onmessage = ({ data }: MessageEvent<PageReply>) => {
      if (data !== "undrawable") return done(data && new ImageData(data.pixels, data.width, data.height));
      end();
      reject(new UndrawablePage());
    };
    worker.postMessage(request);
  });
}
