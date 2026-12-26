/** Text tracks inside MP4 files (tx3g "timed text", WebVTT), from the index at the start or end of the file. */
import type { Bytes } from "./bytes";
import type { EmbeddedSubtitles, EmbeddedTrack } from "./embedded";
import { plainCue, type Cue } from "./subtitles";

const MOOV_MAX = 64 * 1024 * 1024;

interface Box {
  type: string;
  data: Uint8Array;
}

const viewOf = (d: Uint8Array) => new DataView(d.buffer, d.byteOffset, d.byteLength);
const fourcc = (d: Uint8Array, at: number) => String.fromCharCode(d[at], d[at + 1], d[at + 2], d[at + 3]);

function* boxes(data: Uint8Array): Generator<Box> {
  const view = viewOf(data);
  for (let at = 0; at + 8 <= data.length; ) {
    let size = view.getUint32(at);
    let head = 8;
    if (size === 1 && at + 16 <= data.length) {
      size = view.getUint32(at + 8) * 2 ** 32 + view.getUint32(at + 12);
      head = 16;
    } else if (size === 0) size = data.length - at;
    if (size < head) return;
    yield { type: fourcc(data, at + 4), data: data.subarray(at + head, at + size) };
    at += size;
  }
}

function find(data: Uint8Array, ...path: string[]): Uint8Array | null {
  for (const type of path) {
    const box = [...boxes(data)].find((b) => b.type === type);
    if (!box) return null;
    data = box.data;
  }
  return data;
}

/** How much of the end of a file in pieces is searched for its last ones, growing until one is found. */
const TAILS = [512 * 1024, 4 * 1024 * 1024, 12 * 1024 * 1024];
/** How much is read at a time looking for the start of a piece, and how far. */
const SCAN = 512 * 1024;
const SCAN_MOST = 12 * 1024 * 1024;
/** Closer than this to the piece wanted is close enough: reading on costs less than looking again. */
const NEAR_BYTES = 4 * 1024 * 1024;
const LOOKS = 6;

interface PieceTrack {
  timescale: number;
  /** How long a sample is where the piece doesn't say. */
  each: number;
}

/** A piece (`moof`) of a fragmented file: where it starts, and when it plays, in seconds. */
interface Piece {
  pos: number;
  start: number;
  end: number;
  /** Holds every picture and sound track, so all can be read from it on. */
  whole: boolean;
}

/** A fragmented MP4 with no index of its pieces, which could otherwise only
 * be found one after the other from the start, reading the whole file on the way. */
export class Pieces {
  private first: Piece | null = null;

  private constructor(
    private bytes: Bytes,
    private tracks: Map<number, PieceTrack>,
    /** Where the pieces begin: just after `moov`. */
    private from: number,
  ) {}

  /** Null for any other file, one with an index (`mfra`) included. */
  static async open(bytes: Bytes): Promise<Pieces | null> {
    let moov: Uint8Array | null = null;
    let pos = 0;
    while (pos + 16 <= bytes.size && !moov) {
      const head = await bytes.read(pos, pos + 16);
      const size = viewOf(head).getUint32(0);
      const type = fourcc(head, 4);
      // Fragmented files have it first, before any pictures.
      if (size < 8 || (pos === 0 && type !== "ftyp") || type === "mdat" || type === "moof") return null;
      if (type === "moov") {
        if (size > MOOV_MAX) return null;
        moov = await bytes.read(pos + 8, Math.min(pos + size, bytes.size));
      }
      pos += size;
    }
    const mvex = moov && find(moov, "mvex");
    if (!moov || !mvex || pos + 16 > bytes.size) return null;
    const tracks = new Map<number, PieceTrack>();
    for (const trak of boxes(moov)) {
      if (trak.type !== "trak") continue;
      const tkhd = find(trak.data, "tkhd");
      const mdhd = find(trak.data, "mdia", "mdhd");
      const hdlr = find(trak.data, "mdia", "hdlr");
      if (!tkhd || !mdhd || !hdlr || !["vide", "soun"].includes(fourcc(hdlr, 8))) continue;
      const id = viewOf(tkhd).getUint32(tkhd[0] === 1 ? 20 : 12);
      const timescale = viewOf(mdhd).getUint32(mdhd[0] === 1 ? 20 : 12);
      if (timescale) tracks.set(id, { timescale, each: 0 });
    }
    for (const trex of boxes(mvex)) {
      const track = trex.type === "trex" && tracks.get(viewOf(trex.data).getUint32(4));
      if (track) track.each = viewOf(trex.data).getUint32(12);
    }
    if (!tracks.size) return null;
    // An index is at the end, and the last four bytes say how long it is.
    const index = bytes.size - viewOf(await bytes.read(bytes.size - 4, bytes.size)).getUint32(0);
    if (index >= pos && index + 8 <= bytes.size && fourcc(await bytes.read(index, index + 8), 4) === "mfra") return null;
    return new Pieces(bytes, tracks, pos);
  }

  /** When the file ends, in seconds, told from its last pieces. Null if it can't be told. */
  async end(): Promise<number | null> {
    for (const tail of TAILS) {
      const at = Math.max(this.from, this.bytes.size - tail);
      // Every piece found counts: sound and pictures may be in pieces of their own.
      const end = Math.max(0, ...this.within(await this.bytes.read(at, this.bytes.size), at).map((p) => p.end));
      if (end > 0) return end;
      if (at === this.from) break;
    }
    return null;
  }

  /** Where a piece starts that plays at `time` or not long before, in a file
   * `length` seconds long. Null if it is as well to start from the beginning,
   * or the pieces don't tell. */
  async near(time: number, length: number, stopped: () => boolean): Promise<number | null> {
    const first = (this.first ??= await this.next(this.from, this.bytes.size));
    if (!first?.whole || length <= first.start) return null;
    let low = { pos: first.pos, time: first.start };
    let high = { pos: this.bytes.size, time: length };
    let back = Math.max(0.5, (first.end - first.start) * 1.2);
    for (let look = 0; look < LOOKS && !stopped(); look++) {
      const rate = (high.pos - low.pos) / Math.max(0.001, high.time - low.time);
      if ((time - low.time) * rate <= NEAR_BYTES) break;
      // What is found is the next one after there, so somewhat before it.
      const guess = Math.floor(low.pos + Math.max(0, time - back - low.time) * rate);
      if (guess <= low.pos) break;
      const piece = await this.next(guess, high.pos);
      if (piece && !piece.whole) return null;
      if (piece && piece.start <= time) {
        if (piece.pos <= low.pos || piece.start < low.time) break;
        low = { pos: piece.pos, time: piece.start };
      } else {
        high = piece ? { pos: guess, time: Math.min(high.time, piece.start) } : { pos: guess, time: high.time };
        if (high.time <= low.time) break;
        back *= 2;
      }
    }
    return low.pos > first.pos ? low.pos : null;
  }

  /** The file as it is, but with nothing between `moov` and the piece at
   * `pos`: a reader starting on it comes to that piece first. What is left out
   * is made one empty box, so everything after stays where it was. */
  startingAt(pos: number): Pick<Bytes, "size" | "read"> {
    const { bytes, from } = this;
    const empty = new Uint8Array(16);
    viewOf(empty).setUint32(0, 1);
    empty.set([0x66, 0x72, 0x65, 0x65], 4);   // "free"
    viewOf(empty).setBigUint64(8, BigInt(pos - from));
    return {
      size: bytes.size,
      read: async (start, end) => {
        const data = await bytes.read(start, end);
        for (let i = Math.max(start, from); i < Math.min(end, from + 16); i++) data[i - start] = empty[i - from];
        return data;
      },
    };
  }

  /** The first piece that starts at `from` or after, before `to`. */
  private async next(from: number, to: number): Promise<Piece | null> {
    let data: Uint8Array = new Uint8Array(0);
    const stop = Math.min(to, from + SCAN_MOST);
    while (from + data.length < stop) {
      const at = from + data.length;
      const more = await this.bytes.read(at, Math.min(at + SCAN, this.bytes.size));
      const joined = new Uint8Array(data.length + more.length);
      joined.set(data);
      joined.set(more, data.length);
      data = joined;
      const [piece] = this.within(data, from);
      if (piece) return piece.pos < to ? piece : null;
    }
    return null;
  }

  /** The pieces whose whole description is in `data`, which starts at `base` in the file. */
  private within(data: Uint8Array, base: number): Piece[] {
    const found: Piece[] = [];
    for (let at = data.indexOf(0x6d, 4); at !== -1 && at + 12 <= data.length; at = data.indexOf(0x6d, at + 1)) {
      // "moof", and "mfhd" as the first box in it: not just bytes that look like it.
      if (fourcc(data, at) !== "moof" || fourcc(data, at + 8) !== "mfhd") continue;
      const box = at - 4;
      const size = viewOf(data).getUint32(box);
      if (box + size > data.length) continue;
      const seen = new Set<number>();
      let start = 0;
      let end = 0;
      for (const { type, data: traf } of boxes(data.subarray(box + 8, box + size))) {
        const plays = type === "traf" && this.plays(traf);
        if (!plays) continue;
        seen.add(plays.id);
        start = Math.max(start, plays.start);   // the latest: from there on it has them all
        end = Math.max(end, plays.end);
      }
      if (seen.size) found.push({ pos: base + box, start, end, whole: seen.size === this.tracks.size });
    }
    return found;
  }

  /** When one track's part of a piece plays; null if it doesn't say. */
  private plays(traf: Uint8Array): { id: number; start: number; end: number } | null {
    const tfhd = find(traf, "tfhd");
    const tfdt = find(traf, "tfdt");
    if (!tfhd || !tfdt) return null;
    const id = viewOf(tfhd).getUint32(4);
    const track = this.tracks.get(id);
    if (!track) return null;
    const has = viewOf(tfhd).getUint32(0);
    const each = has & 8 ? viewOf(tfhd).getUint32(8 + (has & 1 ? 8 : 0) + (has & 2 ? 4 : 0)) : track.each;
    const start = tfdt[0] === 1 ? Number(viewOf(tfdt).getBigUint64(4)) : viewOf(tfdt).getUint32(4);
    let time = start;
    for (const { type, data } of boxes(traf)) {
      if (type !== "trun") continue;
      const view = viewOf(data);
      const flags = view.getUint32(0);
      const count = view.getUint32(4);
      if (!(flags & 0x100)) {
        time += count * each;
        continue;
      }
      const stride = 4 * [0x100, 0x200, 0x400, 0x800].filter((f) => flags & f).length;
      const first = 8 + (flags & 1 ? 4 : 0) + (flags & 4 ? 4 : 0);
      for (let i = 0; i < count && first + i * stride + 4 <= data.length; i++) time += view.getUint32(first + i * stride);
    }
    return { id, start: start / track.timescale, end: time / track.timescale };
  }
}

interface Item {
  start: number;
  end: number;
  pos: number;
  size: number;
}

interface Track extends EmbeddedTrack {
  kind: string;
  items: Item[];
  read: Set<number>;
}

export class Mp4Subtitles implements EmbeddedSubtitles {
  tracks: Track[] = [];
  private constructor(private bytes: Bytes) {}

  static async open(bytes: Bytes): Promise<Mp4Subtitles | null> {
    const mp4 = new Mp4Subtitles(bytes);
    for (let pos = 0; pos + 8 <= bytes.size; ) {
      const head = viewOf(await bytes.read(pos, Math.min(pos + 16, bytes.size)));
      let size = head.getUint32(0);
      if (size === 1 && head.byteLength >= 16) size = head.getUint32(8) * 2 ** 32 + head.getUint32(12);
      else if (size === 0) size = bytes.size - pos;
      const type = fourcc(new Uint8Array(head.buffer), 4);
      if (size < 8 || !/^[\w ]{4}$/.test(type)) return pos ? mp4 : null;
      if (type === "moov") {
        if (size > MOOV_MAX) return mp4;
        mp4.readMoov((await bytes.read(pos + 8, Math.min(pos + size, bytes.size))));
        return mp4;
      }
      pos += size;
    }
    return mp4;
  }

  private readMoov(moov: Uint8Array) {
    for (const trak of boxes(moov)) {
      if (trak.type !== "trak") continue;
      const hdlr = find(trak.data, "mdia", "hdlr");
      const stbl = find(trak.data, "mdia", "minf", "stbl");
      const mdhd = find(trak.data, "mdia", "mdhd");
      const tkhd = find(trak.data, "tkhd");
      const stsd = stbl && find(stbl, "stsd");
      if (!hdlr || !stbl || !mdhd || !tkhd || !stsd) continue;
      if (!["sbtl", "text", "subt", "clcp"].includes(fourcc(hdlr, 8))) continue;
      // QuickTime's chapter titles are a text track too.
      const kind = fourcc(stsd, 12);
      if (kind === "text") continue;
      const v1 = mdhd[0] === 1;
      const view = viewOf(mdhd);
      const timescale = view.getUint32(v1 ? 20 : 12) || 1000;
      const packed = view.getUint16(v1 ? 32 : 20);
      const language = String.fromCharCode(...[10, 5, 0].map((s) => ((packed >> s) & 31) + 0x60));
      const name = new TextDecoder().decode(hdlr.subarray(24)).replace(/[\0\x01-\x1f]/g, "");
      this.tracks.push({
        id: `mp4-${viewOf(tkhd).getUint32(tkhd[0] === 1 ? 20 : 12)}`,
        language: /^[a-z]{3}$/.test(language) ? language : "und",
        name: /handler/i.test(name) ? "" : name,
        isDefault: (tkhd[3] & 1) === 1,
        forced: false,
        format: kind === "tx3g" || kind === "wvtt" ? null : kind,
        kind,
        items: samples(stbl, timescale, startShift(trak.data, timescale, moov)),
        cues: [],
        read: new Set(),
      });
    }
  }

  async collect(from: number, to: number) {
    for (const track of this.tracks) {
      if (track.format) continue;
      for (const item of track.items) {
        if (item.end < from || item.start > to || track.read.has(item.pos)) continue;
        track.read.add(item.pos);
        const data = await this.bytes.read(item.pos, item.pos + item.size);
        const cue = track.kind === "tx3g" ? timedText(item, data) : webvtt(item, data);
        if (cue) track.cues.push(cue);
      }
    }
  }
}

/** An empty edit at the start delays the track. */
function startShift(trak: Uint8Array, timescale: number, moov: Uint8Array): number {
  const elst = find(trak, "edts", "elst");
  const mvhd = find(moov, "mvhd");
  if (!elst || !mvhd) return 0;
  const view = viewOf(elst);
  const movie = viewOf(mvhd).getUint32(mvhd[0] === 1 ? 20 : 12) || 1;
  const wide = elst[0] === 1;
  let shift = 0;
  let at = 8;
  for (let i = 0; i < view.getUint32(4) && at + (wide ? 20 : 12) <= elst.length; i++, at += wide ? 20 : 12) {
    const length = wide ? Number(view.getBigUint64(at)) : view.getUint32(at);
    const media = wide ? Number(view.getBigInt64(at + 8)) : view.getInt32(at + 4);
    if (media >= 0) return shift - media / timescale;
    shift += length / movie;
  }
  return shift;
}

/** Where each sample is and when it shows, from the sample tables. */
function samples(stbl: Uint8Array, timescale: number, shift: number): Item[] {
  const stts = find(stbl, "stts");
  const stsc = find(stbl, "stsc");
  const stsz = find(stbl, "stsz");
  const co64 = find(stbl, "co64");
  const stco = co64 ?? find(stbl, "stco");
  if (!stts || !stsc || !stsz || !stco) return [];
  const [times, map, sizes, chunks] = [stts, stsc, stsz, stco].map(viewOf);
  const fixed = sizes.getUint32(4);
  const total = sizes.getUint32(8);
  const items: Item[] = [];
  let time = 0;
  let timeEntry = 0;
  let left = times.getUint32(4) ? times.getUint32(8) : 0;
  let mapEntry = 0;
  const chunkCount = chunks.getUint32(4);
  for (let chunk = 1; chunk <= chunkCount && items.length < total; chunk++) {
    while (mapEntry + 1 < map.getUint32(4) && map.getUint32(8 + (mapEntry + 1) * 12) <= chunk) mapEntry += 1;
    const per = map.getUint32(8 + mapEntry * 12 + 4);
    let pos = co64 ? Number(chunks.getBigUint64(8 + (chunk - 1) * 8)) : chunks.getUint32(8 + (chunk - 1) * 4);
    for (let i = 0; i < per && items.length < total; i++) {
      while (left === 0) {
        timeEntry += 1;
        if (timeEntry >= times.getUint32(4)) return items;
        left = times.getUint32(8 + timeEntry * 8);
      }
      left -= 1;
      const duration = times.getUint32(8 + timeEntry * 8 + 4);
      const size = fixed || sizes.getUint32(12 + items.length * 4);
      items.push({ start: time / timescale + shift, end: (time + duration) / timescale + shift, pos, size });
      time += duration;
      pos += size;
    }
  }
  return items;
}

function timedText(item: Item, data: Uint8Array): Cue | null {
  if (data.length < 2) return null;
  const text = data.subarray(2, 2 + viewOf(data).getUint16(0));
  const utf16 = text[0] === 0xfe && text[1] === 0xff;
  return plainCue(item.start, item.end, new TextDecoder(utf16 ? "utf-16be" : "utf-8").decode(text));
}

function webvtt(item: Item, data: Uint8Array): Cue | null {
  const lines = [...boxes(data)]
    .filter((b) => b.type === "vttc")
    .map((b) => new TextDecoder().decode(find(b.data, "payl") ?? new Uint8Array()));
  return plainCue(item.start, item.end, lines.join("\n"));
}
