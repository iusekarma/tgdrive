// Where a video's keyframes are, read from its MP4 (or MOV) index alone.
//
// Seeking a player to an exact moment fetches the video from the keyframe
// before it up to that moment; seeking to a keyframe fetches little more than
// the keyframe. The index ("moov") holds every frame's time and which frames
// are keyframes, so they can be found without reading any of the video.

/** An index bigger than this isn't fetched: the player reads it too, and a usual one is under a few MB. */
const MOST_INDEX = 32 * 1024 * 1024;
/** Top-level boxes looked at before giving up on finding the index. */
const MOST_BOXES = 32;
/** What is fetched at the start, where the index usually is. */
const FIRST_READ = 64 * 1024;

export type Keyframes = {
  /** When each keyframe shows, in seconds, in order. */
  times: number[];
  /** Half a frame, in seconds: how far past a keyframe to seek so it is the frame shown. */
  nudge: number;
};

/** Reads byte ranges of the file at `url`, with a copy of the first piece. */
class Reader {
  private head: Uint8Array | null = null;
  size = Infinity;

  constructor(private url: string, private signal?: AbortSignal) {}

  async read(start: number, length: number): Promise<Uint8Array> {
    if (this.head && start + length <= this.head.length) return this.head.subarray(start, start + length);
    const want = start === 0 ? Math.max(length, FIRST_READ) : length;
    const res = await fetch(this.url, { headers: { Range: `bytes=${start}-${start + want - 1}` }, signal: this.signal });
    if (res.status !== 206) throw new Error(`range ${res.status}`);
    const total = /\/(\d+)$/.exec(res.headers.get("content-range") ?? "");
    if (total) this.size = Number(total[1]);
    const bytes = new Uint8Array(await res.arrayBuffer());
    if (start === 0) this.head = bytes;
    return bytes.subarray(0, length);
  }
}

type Box = { kind: string; body: number; end: number };

/** The boxes in data[start, end). */
function* boxes(data: DataView, start: number, end: number): Generator<Box> {
  let pos = start;
  while (pos + 8 <= end) {
    let size = data.getUint32(pos);
    const kind = String.fromCharCode(data.getUint8(pos + 4), data.getUint8(pos + 5), data.getUint8(pos + 6), data.getUint8(pos + 7));
    let head = 8;
    if (size === 1) {
      if (pos + 16 > end) return;
      size = Number(data.getBigUint64(pos + 8));
      head = 16;
    } else if (size === 0) {
      size = end - pos;
    }
    if (size < head || pos + size > end) return;
    yield { kind, body: pos + head, end: pos + size };
    pos += size;
  }
}

const child = (data: DataView, box: Box, kind: string) => {
  for (const b of boxes(data, box.body, box.end)) if (b.kind === kind) return b;
  return null;
};

/** Finds the index among the file's top-level boxes, reading only their headers. */
async function readIndex(reader: Reader): Promise<DataView | null> {
  let pos = 0;
  for (let i = 0; i < MOST_BOXES && pos + 8 <= reader.size; i += 1) {
    const head = new DataView((await reader.read(pos, Math.min(16, reader.size - pos))).slice().buffer);
    if (head.byteLength < 8) return null;
    let size = head.getUint32(0);
    const kind = String.fromCharCode(head.getUint8(4), head.getUint8(5), head.getUint8(6), head.getUint8(7));
    if (size === 1) {
      if (head.byteLength < 16) return null;
      size = Number(head.getBigUint64(8));
    } else if (size === 0) {
      size = reader.size - pos;
    }
    if (size < 8 || !/^[\x20-\x7e]{4}$/.test(kind)) return null;   // not an MP4
    if (kind === "moov") {
      if (size > MOST_INDEX) return null;
      return new DataView((await reader.read(pos, size)).slice().buffer);
    }
    pos += size;
  }
  return null;
}

/** The video's keyframes, from its index alone; null when it isn't an MP4 or
 * MOV, has its index in pieces (fragmented), or says nothing of keyframes. */
export async function readKeyframes(url: string, signal?: AbortSignal): Promise<Keyframes | null> {
  try {
    const data = await readIndex(new Reader(url, signal));
    if (!data) return null;
    const moov = [...boxes(data, 0, data.byteLength)].find((b) => b.kind === "moov");
    if (!moov) return null;
    const mvhd = child(data, moov, "mvhd");
    if (!mvhd) return null;
    const movieScale = data.getUint32(mvhd.body + (data.getUint8(mvhd.body) === 1 ? 20 : 12));
    for (const trak of boxes(data, moov.body, moov.end)) {
      if (trak.kind !== "trak") continue;
      const found = trackKeyframes(data, trak, movieScale);
      if (found !== undefined) return found;
    }
    return null;
  } catch {
    return null;   // stopped, or the file isn't what it seemed
  }
}

/** A video track's keyframes; undefined when it isn't a video track. */
function trackKeyframes(data: DataView, trak: Box, movieScale: number): Keyframes | null | undefined {
  const mdia = child(data, trak, "mdia");
  const hdlr = mdia && child(data, mdia, "hdlr");
  if (!mdia || !hdlr) return null;
  if (String.fromCharCode(...new Uint8Array(data.buffer, hdlr.body + 8, 4)) !== "vide") return undefined;
  const mdhd = child(data, mdia, "mdhd");
  const minf = child(data, mdia, "minf");
  const stbl = minf && child(data, minf, "stbl");
  if (!mdhd || !stbl) return null;
  const scale = data.getUint32(mdhd.body + (data.getUint8(mdhd.body) === 1 ? 20 : 12));
  const stts = child(data, stbl, "stts");
  const stss = child(data, stbl, "stss");
  const ctts = child(data, stbl, "ctts");
  // Without stss every frame is a keyframe; that is rare for a video, and then exact seeks cost nothing more.
  if (!scale || !stts || !stss) return null;

  const keys = new Uint32Array(data.getUint32(stss.body + 4));
  for (let i = 0; i < keys.length; i += 1) keys[i] = data.getUint32(stss.body + 8 + 4 * i);
  if (keys.length === 0) return null;

  // Decode time of each keyframe (samples are numbered from 1), walking stts.
  const decode = new Array<number>(keys.length);
  let typical = 0;
  {
    let sample = 1, time = 0, k = 0;
    const runs = data.getUint32(stts.body + 4);
    for (let r = 0; r < runs && k < keys.length; r += 1) {
      const count = data.getUint32(stts.body + 8 + 8 * r);
      const delta = data.getUint32(stts.body + 12 + 8 * r);
      if (count > 0 && delta > 0 && !typical) typical = delta;
      while (k < keys.length && keys[k] < sample + count) {
        decode[k] = time + (keys[k] - sample) * delta;
        k += 1;
      }
      sample += count;
      time += count * delta;
    }
    if (k < keys.length) return null;
  }

  // When each shows: its decode time plus its composition offset (B-frames).
  const shown = decode.slice();
  if (ctts) {
    const signed = data.getUint8(ctts.body) === 1;
    const runs = data.getUint32(ctts.body + 4);
    let sample = 1, k = 0;
    for (let r = 0; r < runs && k < keys.length; r += 1) {
      const count = data.getUint32(ctts.body + 8 + 8 * r);
      const offset = signed ? data.getInt32(ctts.body + 12 + 8 * r) : data.getUint32(ctts.body + 12 + 8 * r);
      while (k < keys.length && keys[k] < sample + count) shown[k++] += offset;
      sample += count;
    }
  }

  // The edit list moves the track: an empty edit first delays it, and the
  // first real one says where in it the video starts.
  let shift = 0;
  const elst = (() => {
    const edts = child(data, trak, "edts");
    return edts && child(data, edts, "elst");
  })();
  if (elst) {
    const v1 = data.getUint8(elst.body) === 1;
    const n = data.getUint32(elst.body + 4);
    let p = elst.body + 8;
    for (let i = 0; i < n; i += 1) {
      const duration = v1 ? Number(data.getBigUint64(p)) : data.getUint32(p);
      const mediaTime = v1 ? Number(data.getBigInt64(p + 8)) : data.getInt32(p + 4);
      p += v1 ? 20 : 12;
      if (mediaTime === -1) {
        shift += movieScale ? duration / movieScale : 0;
      } else {
        shift -= mediaTime / scale;
        break;
      }
    }
  }

  const times = shown.map((t) => t / scale + shift).filter((t) => t >= 0).sort((a, b) => a - b);
  if (times.length === 0) return null;
  return { times, nudge: Math.min(0.02, (typical || scale / 30) / scale / 2) };
}

/** The keyframe nearest `time`, at most `within` seconds from it, not before
 * `from` and not in `taken`; null if there is none. */
export function nearestKeyframe(
  keys: Keyframes, time: number, within: number, from = -Infinity, taken?: Set<number>,
): number | null {
  const { times } = keys;
  let lo = 0, hi = times.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (times[mid] < time) lo = mid + 1;
    else hi = mid;
  }
  // Outward from `time` on both sides, nearest first, past those taken.
  let before = lo - 1, after = lo;
  for (;;) {
    const b = before >= 0 && times[before] >= from && time - times[before] <= within ? times[before] : null;
    const a = after < times.length && times[after] - time <= within ? times[after] : null;
    if (a !== null && (b === null || a - time < time - b)) {
      if (!taken?.has(a)) return a;
      after += 1;
    } else if (b !== null) {
      if (!taken?.has(b)) return b;
      before -= 1;
    } else {
      return null;
    }
  }
}
