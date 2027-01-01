// Decrypted things kept so they needn't be fetched again: only ever in this
// tab's memory, never in the browser's disk cache, up to a limit each.

const MB = 1024 * 1024;

/** The most of each kept, in bytes of what was fetched. */
export const LIMITS = {
  thumbnails: 64 * MB,
  faces: 32 * MB,
  sheets: 64 * MB,
  images: 50 * MB,
  videoStarts: 64 * MB,
};

/** What was used last, up to `limit` bytes. `dropped` is told of each value let go. */
export class Kept<V> {
  /** The one used longest ago first. */
  private items = new Map<string, { value: V; size: number }>();
  private holds = new Map<string, number>();
  private total = 0;
  private time = 0;
  /** When what starts with each prefix was last forgotten. */
  private forgotten = new Map<string, number>();

  constructor(
    private limit: number,
    private dropped: (value: V) => void = () => undefined,
  ) {}

  has(key: string): boolean {
    return this.items.has(key);
  }

  /** Counts as using it. */
  get(key: string): V | undefined {
    const item = this.items.get(key);
    if (!item) return undefined;
    this.items.delete(key);
    this.items.set(key, item);
    return item.value;
  }

  set(key: string, value: V, size: number) {
    const old = this.items.get(key);
    if (old) {
      this.items.delete(key);
      this.total -= old.size;
      if (old.value !== value) this.dropped(old.value);
    }
    this.items.set(key, { value, size });
    this.total += size;
    if (this.total <= this.limit) return;
    for (const [k, item] of [...this.items]) {
      if (this.total <= this.limit) break;
      // One that takes no room only says there is nothing to fetch.
      if (k !== key && item.size > 0 && !this.holds.has(k)) this.delete(k);
    }
  }

  delete(key: string) {
    const item = this.items.get(key);
    if (!item) return;
    this.items.delete(key);
    this.total -= item.size;
    this.dropped(item.value);
  }

  /** It is on screen: not dropped to make room until what this returns is called. */
  hold(key: string): () => void {
    this.holds.set(key, (this.holds.get(key) ?? 0) + 1);
    return () => {
      const left = (this.holds.get(key) ?? 1) - 1;
      if (left > 0) this.holds.set(key, left);
      else this.holds.delete(key);
    };
  }

  /** Call as a fetch starts. What it returns is `set`, but does nothing (and
   * says so) if `key` was forgotten since: the drive may be locked by then. */
  keeper(key: string): (value: V, size: number) => boolean {
    const since = this.time;
    return (value, size) => {
      for (const [prefix, at] of this.forgotten) if (at > since && key.startsWith(prefix)) return false;
      this.set(key, value, size);
      return true;
    };
  }

  /** Drops all whose key starts with `prefix`, on screen or not. */
  forget(prefix: string) {
    this.forgotten.set(prefix, (this.time += 1));
    for (const key of [...this.items.keys()]) if (key.startsWith(prefix)) this.delete(key);
  }
}
