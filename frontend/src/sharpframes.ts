import { api } from "./api";

// Larger frames of a video, sent to the server while its preview is made here,
// for it to find faces and search by content with: a preview's own frames are
// small, and the whole ones are at hand then. The server says which it wants,
// if any, looks at them and keeps none.
//
// They are an extra. Nothing here throws: if anything fails, no more are sent
// of that video, and the server looks at its preview instead.

/** How many are on their way at once; the next frame waits for room. */
const AT_ONCE = 3;
const QUALITY = 0.85;
/** Longest one may take to send. */
const SEND_WAIT = 60_000;

/** What pictures are sent as: WebP, until a browser turns out not to write it
 * (Safari) and gives a PNG instead, which is many times larger. */
let type = "image/webp";

const toBlob = (canvas: HTMLCanvasElement) =>
  new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, type, QUALITY));

async function encode(canvas: HTMLCanvasElement): Promise<Blob | null> {
  const image = await toBlob(canvas);
  if (!image || image.type === type) return image;
  type = "image/jpeg";
  return toBlob(canvas);
}

/** Sends one video's. It outlives a try at the preview that failed halfway, for the next to go on with. */
export class FrameSender {
  private asked = false;
  private wanted = 0;
  private side = 0;
  private pictured = false;
  private sending = new Set<Promise<void>>();

  constructor(private drive: string, private id: string) {}

  /** Asks what the server wants, the first time. */
  async begin(): Promise<void> {
    if (this.asked) return;
    this.asked = true;
    try {
      const { levels, side, thumbnail } = await api.beginFrames(this.drive, this.id);
      this.side = side;
      this.pictured = thumbnail;
      this.wanted = levels;
    } catch {
      /* none, then */
    }
  }

  /** How many levels' frames are to be sent, from the first; 0 once one failed. */
  get levels(): number {
    return this.wanted;
  }

  /** Whether the frame the thumbnail is of is to be sent too. */
  get thumbnail(): boolean {
    return this.pictured && this.wanted > 0;
  }

  /** The size to send frames of a video this large in, never larger than they are. */
  size(width: number, height: number): [number, number] {
    const scale = Math.min(1, this.side / Math.max(width, height));
    return [Math.max(1, Math.round(width * scale)), Math.max(1, Math.round(height * scale))];
  }

  /** Copies the frame at once, and resolves when there is room for another. `at`: its moment by the preview's plan. */
  async send(level: number, m: number, at: number, frame: CanvasImageSource, width: number, height: number): Promise<void> {
    if (level < this.wanted) await this.sendTo([level, m], at, frame, width, height);
  }

  /** The same for the frame the thumbnail is of. */
  async sendThumbnail(at: number, frame: CanvasImageSource, width: number, height: number): Promise<void> {
    if (this.thumbnail) await this.sendTo("thumbnail", at, frame, width, height);
  }

  private async sendTo(place: [number, number] | "thumbnail", at: number, frame: CanvasImageSource, width: number, height: number): Promise<void> {
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = this.size(width, height);
    const ctx = canvas.getContext("2d");
    if (!ctx) return void (this.wanted = 0);
    ctx.drawImage(frame, 0, 0, canvas.width, canvas.height);
    const job: Promise<void> = this.put(canvas, place, at).finally(() => this.sending.delete(job));
    this.sending.add(job);
    if (this.sending.size >= AT_ONCE) await Promise.race(this.sending);
  }

  private async put(canvas: HTMLCanvasElement, place: [number, number] | "thumbnail", at: number): Promise<void> {
    try {
      const image = await encode(canvas);
      if (!image) throw new Error("the frame can't be written");
      if (this.wanted > 0) await api.putFrame(this.drive, this.id, place, at, image, AbortSignal.timeout(SEND_WAIT));
    } catch {
      this.wanted = 0;
    } finally {
      canvas.width = canvas.height = 0;   // Safari is slow to let go of a canvas's memory
    }
  }

  /** All that are wanted, and could be had, were sent. */
  async done(): Promise<void> {
    await Promise.all(this.sending);
    if (this.wanted === 0) return;
    this.wanted = 0;
    await api.endFrames(this.drive, this.id).catch(() => undefined);
  }
}
