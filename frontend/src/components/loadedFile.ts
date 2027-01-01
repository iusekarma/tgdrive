import { useEffect, useState } from "react";

import { imageKeeper, images } from "../keptImages";

/** Reads a response body, reporting the bytes read so far (at most once a frame). */
export async function readWithProgress(res: Response, onProgress: (loaded: number) => void, type?: string): Promise<Blob> {
  const kind = type ?? res.headers.get("Content-Type") ?? "";
  if (!res.body) return new Blob([await res.blob()], { type: kind });
  const parts: Uint8Array[] = [];
  let loaded = 0;
  let frame = 0;
  for (const reader = res.body.getReader(); ; ) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value);
    loaded += value.byteLength;
    if (!frame) {
      frame = requestAnimationFrame(() => {
        frame = 0;
        onProgress(loaded);
      });
    }
  }
  cancelAnimationFrame(frame);
  onProgress(loaded);
  return new Blob(parts as BlobPart[], { type: kind });
}

/** One whole-file fetch, which whoever shows the file can take over while it is still arriving. */
class WholeFetch {
  loaded = 0;
  blob: Blob | null = null;
  failed = false;
  private controller = new AbortController();
  private listeners = new Set<() => void>();

  constructor(
    readonly url: string,
    readonly type?: string,
  ) {
    const changed = () => this.listeners.forEach((fn) => fn());
    fetch(url, { signal: this.controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error(String(res.status));
        return readWithProgress(res, (n) => ((this.loaded = n), changed()), type);
      })
      .then(
        (blob) => ((this.blob = blob), changed()),
        () => {
          if (!this.controller.signal.aborted) (this.failed = true), changed();
        },
      );
  }

  subscribe(fn: () => void) {
    this.listeners.add(fn);
    return () => void this.listeners.delete(fn);
  }

  abort() {
    this.controller.abort();
  }
}

/** The next file, fetched before it is opened. Only one is kept. */
let ahead: WholeFetch | null = null;

export function fetchAhead(url: string) {
  if (ahead?.url === url || images.has(url)) return;
  dropAhead();
  ahead = new WholeFetch(url);
}

export function dropAhead() {
  ahead?.abort();
  ahead = null;
}

/** Fetches the file whole, so how much has arrived can be shown, and hands back an object URL.
 * `keep`: it is an image, kept a while for the next time it is opened. */
export function useLoadedFile(url: string, enabled: boolean, type?: string, keep = false) {
  const [loaded, setLoaded] = useState(0);
  const [blob, setBlob] = useState<Blob | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!enabled) return;
    const here = keep ? images.get(url) : undefined;
    if (here) {
      setLoaded(here.size);
      setBlob(here);
      setFailed(false);
      return;
    }
    const arrived = keep ? imageKeeper(url) : null;
    let download: WholeFetch;
    if (ahead && ahead.url === url && ahead.type === type && !ahead.failed) {
      download = ahead;
      ahead = null;
    } else {
      download = new WholeFetch(url, type);
    }
    const sync = () => {
      setLoaded(download.loaded);
      setBlob(download.blob);
      setFailed(download.failed);
      if (download.blob) arrived?.(download.blob);
    };
    sync();
    const unsubscribe = download.subscribe(sync);
    return () => {
      unsubscribe();
      download.abort();
    };
  }, [url, enabled, type, keep]);
  const src = useObjectUrl(blob);
  return { src, blob, loaded, failed };
}

/** An object URL for the blob. The last one stays usable after the blob goes,
 * so a page stays on screen while the next one loads; it is revoked once replaced. */
export function useObjectUrl(blob: Blob | null | undefined): string | null {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    if (blob) setSrc(URL.createObjectURL(blob));
  }, [blob]);
  useEffect(() => () => {
    if (src) URL.revokeObjectURL(src);
  }, [src]);
  return src;
}
