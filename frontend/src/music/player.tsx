import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";

import { useQueryClient } from "@tanstack/react-query";

import { api, type CacheState, type PlayReport, type QueueDetail, type QueueEdit, type QueueSummary, type Song } from "../api";
import { noteActivity } from "../activity";
import { loadThumbnail } from "../thumbs";
import { artistNames } from "./links";

// One player for the whole app: a single <audio> element that outlives the
// pages, so music keeps playing while files are browsed. The queue, where in
// it you are, shuffle and repeat are saved in this browser and come back
// paused after a reload or an unlock. The queue is kept on the server too,
// so another device can carry on with it and past queues can be played
// again: see useQueueSync. Each song played is reported to the server for
// the listening history: see usePlayReports.

const SAVED = "tgdrive.music.player";
const VOLUME = "tgdrive.music.volume";
/** Before this far into a song, "previous" goes to the song before; after it, back to the start. */
const RESTART_AFTER = 3;
/**
 * Once a song plays, the start of the next two is fetched into the server's
 * cache: this many seconds of the next, and fewer of the one after, so two
 * skips in a row both start without waiting on Telegram. The rest of a song
 * streams in behind once it plays.
 */
const WARM_SECONDS = [30, 10];
/** For songs whose length isn't known: about 320 kbit/s. */
const WARM_BYTES_PER_SECOND = 40_000;
const WARM_MIN = 256 * 1024;
/** How often the server's cache of the playing song is checked, and how many
 * checks in a row without change mean it isn't coming. */
const CACHE_POLL_MS = 1500;
const CACHE_POLLS_STILL = 10;

/** The bytes that hold the first `seconds` of a song, near enough. */
function warmLength(song: Song, seconds: number): number {
  const rate = song.duration && song.size ? song.size / song.duration : WARM_BYTES_PER_SECOND;
  return Math.min(song.size || Infinity, Math.max(WARM_MIN, Math.round(rate * seconds)));
}
/** The longest queue kept. */
export const QUEUE_MAX = 2000;

export type Repeat = "off" | "all" | "one";

/** A song in the queue, with the drive it's in. Each entry has its own key, so one song can be queued twice. */
export type Queued = { key: string; drive: string; song: Song };

type State = {
  queue: Queued[];
  /** The queue in the order it was made, for turning shuffle off again. */
  original: Queued[] | null;
  index: number;
  /** What the queue was started from: "album Record", "search “x”", ... */
  source: string | null;
  repeat: Repeat;
  /** The server's copy of this queue, once there is one, and its revision as last seen. */
  queueId: string | null;
  revision: number;
  /** Goes up whenever the queue is replaced, so a reply about the one before is ignored. */
  origin: number;
};

const EMPTY: State = { queue: [], original: null, index: 0, source: null, repeat: "off", queueId: null, revision: 0, origin: 0 };

let keys = 0;
const queued = (drive: string, songs: Song[]): Queued[] =>
  songs.map((song) => ({ key: `q${(keys += 1)}`, drive, song }));

function shuffled<T>(items: T[]): T[] {
  const out = [...items];
  for (let i = out.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [out[i], out[j]] = [out[j], out[i]];
  }
  return out;
}

function load(): { state: State; time: number } {
  try {
    const saved = JSON.parse(localStorage.getItem(SAVED) ?? "null") as
      | {
          queue: { drive: string; song: Song }[];
          original: { drive: string; song: Song }[] | null;
          index: number;
          source: string | null;
          repeat: Repeat;
          time: number;
          queueId?: string | null;
          revision?: number;
        }
      | null;
    if (!saved || !Array.isArray(saved.queue)) return { state: EMPTY, time: 0 };
    const queue = saved.queue.map(({ drive, song }) => queued(drive, [song])[0]);
    // The same entries, so turning shuffle off finds the one playing.
    const byId = new Map(queue.map((q) => [`${q.drive}\n${q.song.id}`, q]));
    const original = saved.original?.map(({ drive, song }) => byId.get(`${drive}\n${song.id}`) ?? queued(drive, [song])[0]) ?? null;
    return {
      state: {
        queue,
        original,
        index: Math.min(Math.max(0, saved.index), Math.max(0, queue.length - 1)),
        source: saved.source ?? null,
        repeat: saved.repeat === "all" || saved.repeat === "one" ? saved.repeat : "off",
        queueId: typeof saved.queueId === "string" ? saved.queueId : null,
        revision: Number(saved.revision) || 0,
        origin: 0,
      },
      time: Number(saved.time) || 0,
    };
  } catch {
    return { state: EMPTY, time: 0 };
  }
}

function save(state: State, time: number) {
  try {
    const strip = (list: Queued[]) => list.map(({ drive, song }) => ({ drive, song }));
    localStorage.setItem(SAVED, JSON.stringify({
      queue: strip(state.queue),
      original: state.original && strip(state.original),
      index: state.index,
      source: state.source,
      repeat: state.repeat,
      time,
      queueId: state.queueId,
      revision: state.revision,
    }));
  } catch {
    /* private mode or full: the queue just isn't remembered */
  }
}

function savedVolume(): number {
  try {
    const v = Number(localStorage.getItem(VOLUME));
    return localStorage.getItem(VOLUME) !== null && v >= 0 && v <= 1 ? v : 1;
  } catch {
    return 1;
  }
}

/** Where playback is, kept apart from the queue: it changes several times a second. */
export type Span = [number, number];
type Clock = {
  time: number;
  duration: number;
  /** What the browser holds, in seconds. */
  buffered: Span[];
  /** What the server holds (memory or disk), as fractions of the file. */
  cached: Span[];
  playing: boolean;
  waiting: boolean;
};

const same = (a: unknown, b: unknown) => a === b || (Array.isArray(a) && Array.isArray(b) && JSON.stringify(a) === JSON.stringify(b));

class ClockStore {
  value: Clock = { time: 0, duration: 0, buffered: [], cached: [], playing: false, waiting: false };
  private listeners = new Set<() => void>();
  set(next: Partial<Clock>) {
    const merged = { ...this.value, ...next };
    if (Object.keys(merged).every((k) => same(merged[k as keyof Clock], this.value[k as keyof Clock]))) return;
    this.value = merged;
    for (const l of this.listeners) l();
  }
  subscribe = (l: () => void) => {
    this.listeners.add(l);
    return () => this.listeners.delete(l);
  };
  get = () => this.value;
}

export type Player = {
  queue: Queued[];
  index: number;
  current: Queued | null;
  source: string | null;
  shuffle: boolean;
  repeat: Repeat;
  volume: number;
  muted: boolean;
  /** Why the current song couldn't play, if it couldn't. */
  error: string | null;
  /** Replaces the queue with `songs` and plays the one at `start` (with shuffle on, it goes first).
   * `shuffle` turns shuffle on or off for it; left out, it stays as it is. */
  play: (drive: string, songs: Song[], start?: number, source?: string | null, shuffle?: boolean) => void;
  /** Loads a queue kept on the server, where it was left; plays it when `play`. */
  resume: (drive: string, queue: QueueDetail, play?: boolean) => void;
  /** Takes the server's copy of the drive's queue when another device has changed it since, unless something is playing. */
  syncFrom: (drive: string) => void;
  /** The server's copy of the queue playing, if it has one. */
  queueId: string | null;
  /** Right after the current song. */
  playNext: (drive: string, songs: Song[]) => void;
  /** At the end of the queue. */
  addToQueue: (drive: string, songs: Song[]) => void;
  toggle: () => void;
  next: () => void;
  previous: () => void;
  seek: (seconds: number) => void;
  jump: (index: number) => void;
  remove: (index: number) => void;
  move: (from: number, to: number) => void;
  /** Everything after the current song. */
  clearUpcoming: () => void;
  stop: () => void;
  setShuffle: (on: boolean) => void;
  setRepeat: (repeat: Repeat) => void;
  setVolume: (volume: number) => void;
  setMuted: (muted: boolean) => void;
};

const PlayerContext = createContext<Player | null>(null);
const ClockContext = createContext<ClockStore | null>(null);

export function usePlayer(): Player {
  const player = useContext(PlayerContext);
  if (!player) throw new Error("usePlayer outside PlayerProvider");
  return player;
}

/** Playback time, length, buffered and playing; re-renders only what shows them. */
export function useClock(): Clock {
  const store = useContext(ClockContext);
  if (!store) throw new Error("useClock outside PlayerProvider");
  return useSyncExternalStore(store.subscribe, store.get);
}

export const songUrl = (q: Queued) => api.fileUrl(q.drive, q.song.id, true);

export function PlayerProvider({ children }: { children: ReactNode }) {
  const [initial] = useState(load);
  const [state, setState] = useState<State>(initial.state);
  const [volume, setVolumeState] = useState(savedVolume);
  const [muted, setMuted] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const clock = useMemo(() => new ClockStore(), []);
  const resumeAt = useRef(initial.time);
  // Set when a change of song should start playing (not on load).
  const autoplay = useRef(false);
  const failures = useRef(0);
  /** Queue entries fetched ahead, and how much of each. */
  const warmed = useRef(new Map<string, number>());
  const stateRef = useRef(state);
  stateRef.current = state;

  const current = state.queue[state.index] ?? null;

  // --- the element ---------------------------------------------------------------

  useEffect(() => {
    const el = new Audio();
    el.preload = "auto";
    audio.current = el;
    const tick = () => {
      clock.set({
        time: el.currentTime,
        duration: Number.isFinite(el.duration) ? el.duration : 0,
        buffered: Array.from({ length: el.buffered.length }, (_, i): Span => [el.buffered.start(i), el.buffered.end(i)]),
        playing: !el.paused,
      });
    };
    // "seeking" too: while the browser fetches the new place, the bar shows
    // where it is going, not where it was.
    const events = ["timeupdate", "durationchange", "progress", "play", "pause", "seeking", "seeked", "loadedmetadata"];
    for (const e of events) el.addEventListener(e, tick);
    el.addEventListener("waiting", () => clock.set({ waiting: true }));
    el.addEventListener("playing", () => {
      failures.current = 0;
      clock.set({ waiting: false, playing: true });
    });
    el.addEventListener("canplay", () => clock.set({ waiting: false }));
    return () => {
      for (const e of events) el.removeEventListener(e, tick);
      el.pause();
      el.removeAttribute("src");
      el.load();
      audio.current = null;
    };
  }, [clock]);

  // Another player on the page (the viewer's video or audio) pauses this one.
  useEffect(() => {
    const onPlay = (e: Event) => {
      if (e.target instanceof HTMLMediaElement && e.target !== audio.current) audio.current?.pause();
    };
    document.addEventListener("play", onPlay, true);
    return () => document.removeEventListener("play", onPlay, true);
  }, []);

  useEffect(() => {
    if (audio.current) {
      audio.current.volume = volume;
      audio.current.muted = muted;
    }
  }, [volume, muted]);

  // --- moving through the queue ----------------------------------------------------

  const go = useCallback((index: number, play = true) => {
    autoplay.current = play;
    resumeAt.current = 0;
    setError(null);
    setState((s) => ({ ...s, index }));
  }, []);

  const next = useCallback((ended = false) => {
    const s = stateRef.current;
    const el = audio.current;
    if (!s.queue.length || !el) return;
    if (ended && s.repeat === "one") {
      el.currentTime = 0;
      void el.play().catch(() => undefined);
      return;
    }
    if (s.index + 1 < s.queue.length) return go(s.index + 1);
    if (s.repeat !== "off") return go(0);
    // The end of the queue: stay on the last song, stopped.
    el.pause();
    if (ended) el.currentTime = 0;
  }, [go]);

  // Loads the current song whenever it changes.
  const currentKey = current?.key ?? null;
  useEffect(() => {
    const el = audio.current;
    if (!el) return;
    const q = stateRef.current.queue[stateRef.current.index];
    if (!q) {
      el.pause();
      el.removeAttribute("src");
      el.load();
      clock.set({ time: 0, duration: 0, buffered: [], cached: [], playing: false, waiting: false });
      return;
    }
    const url = songUrl(q);
    if (el.getAttribute("src") !== url) {
      el.src = url;
      clock.set({ time: resumeAt.current, duration: q.song.duration ?? 0, buffered: [], cached: [] });
      if (resumeAt.current > 0) el.currentTime = resumeAt.current;
    } else if (autoplay.current) {
      el.currentTime = resumeAt.current;   // the same song again, from the start
    }
    if (autoplay.current) void el.play().catch(() => undefined);
    autoplay.current = false;
  }, [currentKey, clock]);

  useEffect(() => {
    const el = audio.current;
    if (!el) return;
    const onEnded = () => next(true);
    const onError = () => {
      if (!el.getAttribute("src")) return;
      const s = stateRef.current;
      const name = s.queue[s.index]?.song.title ?? "This song";
      failures.current += 1;
      // A locked drive fails every song: stop rather than run through the queue.
      if (failures.current >= Math.min(5, s.queue.length)) {
        setError(`Can't play ${name}. The drive may be locked, or the file isn't a format this browser plays.`);
        el.pause();
        return;
      }
      setError(`Skipped ${name}: this browser can't play it.`);
      next();
    };
    el.addEventListener("ended", onEnded);
    el.addEventListener("error", onError);
    return () => {
      el.removeEventListener("ended", onEnded);
      el.removeEventListener("error", onError);
    };
  }, [next]);

  // The next two songs' starts, fetched ahead while one plays: when it
  // starts, and again when the queue around it changes.
  const warmAhead = useCallback(() => {
    const el = audio.current;
    const s = stateRef.current;
    if (!el || el.paused || !s.queue.length) return;
    WARM_SECONDS.forEach((seconds, i) => {
      let at = s.index + 1 + i;
      if (at >= s.queue.length) {
        if (s.repeat !== "all") return;
        at %= s.queue.length;
      }
      const q = s.queue[at];
      if (!q || at === s.index) return;
      const length = warmLength(q.song, seconds);
      if ((warmed.current.get(q.key) ?? 0) >= length) return;
      warmed.current.set(q.key, length);
      void api.fetchAhead(q.drive, q.song.id, length).catch(() => undefined);
    });
  }, []);

  // Once a song plays, the server brings all of it into its cache (onto disk
  // when it has a music cache), so seeking anywhere is quick; how much is
  // there is polled until it all is, for the seek bar.
  const caching = useRef<{ key: string; timer: number | null } | null>(null);
  const cacheCurrent = useCallback(() => {
    const el = audio.current;
    const s = stateRef.current;
    const q = s.queue[s.index];
    if (!el || el.paused || !q || caching.current?.key === q.key) return;
    if (caching.current?.timer) window.clearTimeout(caching.current.timer);
    const job: { key: string; timer: number | null } = { key: q.key, timer: null };
    caching.current = job;
    let last = "";
    let still = 0;
    const poll = async (first: boolean) => {
      let state: CacheState;
      try {
        state = first ? await api.cacheFile(q.drive, q.song.id) : await api.cacheState(q.drive, q.song.id);
      } catch {
        return;
      }
      if (caching.current !== job) return;
      const size = state.size || 1;
      clock.set({ cached: state.cached.map(([a, b]): Span => [a / size, b / size]) });
      const whole = state.cached.length === 1 && state.cached[0][0] === 0 && state.cached[0][1] >= state.size;
      const seen = JSON.stringify(state.cached);
      still = seen === last ? still + 1 : 0;
      last = seen;
      // Done, or stuck (no cache on the server, or a failed fetch): stop asking.
      if (whole || still >= CACHE_POLLS_STILL) return;
      job.timer = window.setTimeout(() => void poll(false), CACHE_POLL_MS);
    };
    void poll(true);
  }, [clock]);
  useEffect(() => () => {
    if (caching.current?.timer) window.clearTimeout(caching.current.timer);
  }, []);

  useEffect(() => {
    const el = audio.current;
    if (!el) return;
    const onPlaying = () => {
      cacheCurrent();
      warmAhead();
    };
    el.addEventListener("playing", onPlaying);
    return () => el.removeEventListener("playing", onPlaying);
  }, [warmAhead, cacheCurrent]);
  useEffect(warmAhead, [state.queue, state.index, state.repeat, warmAhead]);

  // --- saved in this browser --------------------------------------------------------

  // Until the song has loaded, the element doesn't know where it will start.
  const position = useCallback(() => {
    const el = audio.current;
    return el && el.readyState > 0 ? el.currentTime : resumeAt.current;
  }, []);
  useEffect(() => {
    save(state, position());
  }, [state]);

  /** What the server was last sent of this queue (see useQueueSync). */
  const sent = useRef<Sent>({ origin: -1, id: null, sig: "", index: -1, ready: false });

  const adopt = useCallback((drive: string, q: QueueDetail, play = false) => {
    const origin = stateRef.current.origin + 1;
    const next = fromServer(drive, q, stateRef.current.repeat, origin);
    autoplay.current = play;
    resumeAt.current = q.position;
    setError(null);
    sent.current = { origin, id: q.id, sig: signature(next), index: next.index, ready: true };
    setState(next);
  }, []);
  const syncFrom = useQueueSync(audio, stateRef, state, setState, position, sent, adopt);
  useEffect(() => {
    const store = () => save(stateRef.current, position());
    const timer = setInterval(() => {
      if (audio.current && !audio.current.paused) store();
    }, 5000);
    window.addEventListener("pagehide", store);
    audio.current?.addEventListener("pause", store);
    const el = audio.current;
    return () => {
      clearInterval(timer);
      window.removeEventListener("pagehide", store);
      el?.removeEventListener("pause", store);
    };
  }, []);

  // --- the actions -------------------------------------------------------------------

  const player = useMemo<Player>(() => {
    const el = () => audio.current;
    return {
      queue: state.queue,
      index: state.index,
      current,
      source: state.source,
      shuffle: state.original !== null,
      repeat: state.repeat,
      volume,
      muted,
      error,
      play: (drive, songs, start = 0, source = null, shuffle) => {
        if (!songs.length) return;
        const list = queued(drive, songs.slice(0, QUEUE_MAX));
        const at = Math.min(Math.max(0, start), list.length - 1);
        autoplay.current = true;
        resumeAt.current = 0;
        setError(null);
        setState((s) => {
          const fresh = { ...s, source, queueId: null, revision: 0, origin: s.origin + 1 };
          if (shuffle ?? s.original !== null) {
            const first = list[at];
            return { ...fresh, queue: [first, ...shuffled(list.filter((q) => q !== first))], original: list, index: 0 };
          }
          return { ...fresh, queue: list, original: null, index: at };
        });
      },
      playNext: (drive, songs) => {
        const list = queued(drive, songs);
        setState((s) => {
          if (!s.queue.length) return { ...s, queue: list.slice(0, QUEUE_MAX), index: 0 };
          const queue = [...s.queue.slice(0, s.index + 1), ...list, ...s.queue.slice(s.index + 1)].slice(0, QUEUE_MAX);
          let original = s.original;
          if (original) {
            const at = original.indexOf(s.queue[s.index]);
            original = [...original.slice(0, at + 1), ...list, ...original.slice(at + 1)];
          }
          return { ...s, queue, original };
        });
      },
      addToQueue: (drive, songs) => {
        const list = queued(drive, songs);
        setState((s) => ({
          ...s,
          queue: [...s.queue, ...list].slice(0, QUEUE_MAX),
          original: s.original && [...s.original, ...list],
        }));
      },
      toggle: () => {
        const a = el();
        if (!a || !stateRef.current.queue.length) return;
        if (a.paused) {
          setError(null);
          failures.current = 0;
          void a.play().catch(() => undefined);
        } else a.pause();
      },
      next: () => next(),
      previous: () => {
        const a = el();
        const s = stateRef.current;
        if (!a) return;
        if (a.currentTime > RESTART_AFTER || (s.index === 0 && s.repeat !== "all")) {
          a.currentTime = 0;
          return;
        }
        go(s.index > 0 ? s.index - 1 : s.queue.length - 1);
      },
      seek: (seconds) => {
        const a = el();
        if (!a || !Number.isFinite(seconds)) return;
        a.currentTime = Math.max(0, seconds);
        clock.set({ time: a.currentTime });
      },
      jump: (index) => go(index),
      remove: (index) => {
        setState((s) => {
          const gone = s.queue[index];
          if (!gone) return s;
          const queue = s.queue.filter((_, i) => i !== index);
          const original = s.original && s.original.filter((q) => q !== gone);
          if (index === s.index) autoplay.current = !audio.current?.paused;
          const at = index < s.index ? s.index - 1 : Math.min(s.index, Math.max(0, queue.length - 1));
          return { ...s, queue, original, index: at };
        });
      },
      move: (from, to) => {
        setState((s) => {
          if (from === to || !s.queue[from] || to < 0 || to >= s.queue.length) return s;
          const queue = [...s.queue];
          const [item] = queue.splice(from, 1);
          queue.splice(to, 0, item);
          return { ...s, queue, index: queue.indexOf(s.queue[s.index]) };
        });
      },
      clearUpcoming: () => {
        setState((s) => {
          const keep = s.queue.slice(0, s.index + 1);
          return { ...s, queue: keep, original: s.original && s.original.filter((q) => keep.includes(q)) };
        });
      },
      stop: () => {
        el()?.pause();
        setError(null);
        setState((s) => ({ ...EMPTY, repeat: s.repeat, origin: s.origin + 1 }));
      },
      setShuffle: (on) => {
        setState((s) => {
          if (on === (s.original !== null) || !s.queue.length) return { ...s, original: on ? [...s.queue] : null };
          const playing = s.queue[s.index];
          if (on) {
            // What has played stays; the rest comes in a new order.
            const rest = shuffled(s.queue.filter((q) => q !== playing));
            return { ...s, queue: [playing, ...rest], original: s.queue, index: 0 };
          }
          const original = s.original ?? s.queue;
          return { ...s, queue: original, original: null, index: Math.max(0, original.indexOf(playing)) };
        });
      },
      setRepeat: (repeat) => setState((s) => ({ ...s, repeat })),
      resume: adopt,
      syncFrom: (drive) => void syncFrom(drive),
      queueId: state.queueId,
      setVolume: (v) => {
        const value = Math.min(1, Math.max(0, v));
        setVolumeState(value);
        if (value > 0) setMuted(false);
        try {
          localStorage.setItem(VOLUME, String(value));
        } catch {
          /* not remembered */
        }
      },
      setMuted,
    };
  }, [state, current, volume, muted, error, next, go, adopt, syncFrom]);

  useMediaSession(player, clock, audio);
  usePlayReports(audio, stateRef, currentKey);

  // The queue restored from this browser may be behind one another device
  // has played since: the server's copy wins, unless this one has changes
  // it hasn't sent yet.
  useEffect(() => {
    const drive = queueDrive(stateRef.current);
    if (drive) void syncFrom(drive);
    else sent.current.ready = true;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <PlayerContext.Provider value={player}>
      <ClockContext.Provider value={clock}>{children}</ClockContext.Provider>
    </PlayerContext.Provider>
  );
}

// The OS's media notification (MPRIS on Linux, the lock screen) is drawn
// outside the page, and it can't always read this tab's blob: URLs: when it
// can't, it keeps the last artwork it had. A data: URL travels with the
// metadata itself.

/** A thumbnail's object URL as a data: URL, kept per object URL. */
const artworks = new Map<string, Promise<MediaImage>>();
function artworkFrom(objectUrl: string): Promise<MediaImage> {
  let job = artworks.get(objectUrl);
  if (!job) {
    job = fetch(objectUrl)
      .then((res) => res.blob())
      .then((blob) => new Promise<MediaImage>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve({ src: String(reader.result), sizes: "320x320", type: blob.type || "image/webp" });
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(blob);
      }));
    job.catch(() => artworks.delete(objectUrl));
    artworks.set(objectUrl, job);
    // Thumbnails are a few dozen KB each; a long session needn't keep them all.
    if (artworks.size > 50) artworks.delete(artworks.keys().next().value as string);
  }
  return job;
}

let placeholder: MediaImage | null | undefined;
/** For a song without a cover: a note on a plain square, drawn once. */
function placeholderArtwork(): MediaImage | null {
  if (placeholder !== undefined) return placeholder;
  placeholder = null;
  try {
    const size = 256;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = size;
    const ctx = canvas.getContext("2d");
    if (ctx) {
      ctx.fillStyle = "#2b2a28";
      ctx.fillRect(0, 0, size, size);
      ctx.fillStyle = "#e8e4dc";
      ctx.font = `${Math.round(size * 0.5)}px sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("♪", size / 2, size / 2 + size * 0.03);
      placeholder = { src: canvas.toDataURL("image/png"), sizes: `${size}x${size}`, type: "image/png" };
    }
  } catch {
    /* no canvas: no artwork */
  }
  return placeholder;
}

/** The lock screen, the notification shade and the keyboard's media keys. */
function useMediaSession(player: Player, clock: ClockStore, audio: { current: HTMLAudioElement | null }) {
  const { current } = player;
  const actions = useRef(player);
  actions.current = player;

  useEffect(() => {
    if (!("mediaSession" in navigator)) return;
    const session = navigator.mediaSession;
    if (!current) {
      session.metadata = null;
      return;
    }
    const { song, drive } = current;
    const fields = { title: song.title, artist: artistNames(song) ?? "", album: song.album };
    // Always with artwork: metadata without any leaves the OS showing the
    // last picture it had, which may be another tab's video.
    const placeholder = placeholderArtwork();
    session.metadata = new MediaMetadata({ ...fields, artwork: placeholder ? [placeholder] : [] });
    let live = true;
    if (song.thumb) {
      void loadThumbnail(drive, song.id)
        .then((url) => (url ? artworkFrom(url) : null))
        .then((art) => {
          if (live && art) session.metadata = new MediaMetadata({ ...fields, artwork: [art] });
        }, () => undefined);
    }
    return () => {
      live = false;
    };
  }, [current]);

  useEffect(() => {
    if (!("mediaSession" in navigator)) return;
    const session = navigator.mediaSession;
    const handlers: [MediaSessionAction, MediaSessionActionHandler][] = [
      ["play", () => actions.current.toggle()],
      ["pause", () => actions.current.toggle()],
      ["nexttrack", () => actions.current.next()],
      ["previoustrack", () => actions.current.previous()],
      ["seekto", (d) => d.seekTime !== undefined && actions.current.seek(d.seekTime)],
      ["seekbackward", (d) => actions.current.seek((audio.current?.currentTime ?? 0) - (d.seekOffset ?? 10))],
      ["seekforward", (d) => actions.current.seek((audio.current?.currentTime ?? 0) + (d.seekOffset ?? 10))],
      ["stop", () => audio.current?.pause()],
    ];
    for (const [action, handler] of handlers) {
      try {
        session.setActionHandler(action, handler);
      } catch {
        /* not supported here */
      }
    }
    const update = () => {
      const { time, duration, playing } = clock.get();
      session.playbackState = playing ? "playing" : "paused";
      if (duration > 0 && time <= duration) {
        try {
          session.setPositionState({ duration, position: time, playbackRate: 1 });
        } catch {
          /* not supported here */
        }
      }
    };
    const unsubscribe = clock.subscribe(update);
    return () => {
      unsubscribe();
      for (const [action] of handlers) {
        try {
          session.setActionHandler(action, null);
        } catch {
          /* not supported here */
        }
      }
    };
  }, [clock, audio]);
}

// --- listening history ---------------------------------------------------------------

/** How often a playing song's progress is sent. */
const REPORT_EVERY = 30_000;
/** A play this short (a song skipped straight away) isn't sent at all. */
const REPORT_FROM = 5;
/** Larger jumps between two time updates are seeks, not listening. */
const MAX_STEP = 2;

/** A play being heard: what the server is told about it. */
type LivePlay = {
  id: string;
  drive: string;
  song: Song;
  startedAt: number;
  source: string | null;
  /** Seconds actually heard. */
  listened: number;
  /** Where playback was at the last time update, to measure the next step from. */
  last: number;
  /** `listened` as last sent, and when. */
  sent: number;
  sentAt: number;
  counted: boolean;
};

function playId(): string {
  // Not crypto.randomUUID: that needs a secure context, and tgdrive is often plain http on a LAN.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

const SOURCE_KINDS: Record<string, string> = {
  album: "album", artist: "artist", genre: "genre", search: "search", all: "songs", history: "history", stats: "stats",
  playlist: "playlist", favourites: "favourites", queue: "queue", mix: "mix", folder: "folder",
};
/** Only the kind of source goes to the server ("album"), not its name. */
const sourceKind = (source: string | null) => (source ? SOURCE_KINDS[source.split(" ")[0]] ?? "other" : null);

/**
 * Measures how much of each song is actually heard (seeking doesn't count)
 * and reports it: every 30 s while playing, on pause, when the song ends or
 * changes, and as the page closes. The server decides what counts as a
 * listen; a play starts when the song first plays, so a queue restored
 * paused records nothing until it is played.
 */
function usePlayReports(
  audio: { current: HTMLAudioElement | null },
  stateRef: { current: State },
  currentKey: string | null,
) {
  const queryClient = useQueryClient();
  const live = useRef<LivePlay | null>(null);

  const send = useCallback((exit = false) => {
    const p = live.current;
    if (!p || p.listened < REPORT_FROM || p.listened === p.sent) return;
    noteActivity(); // someone is listening
    const report: PlayReport = {
      id: p.id,
      song: p.song.id,
      started_at: p.startedAt,
      listened: Math.round(p.listened * 10) / 10,
      duration: p.song.duration ?? (audio.current && Number.isFinite(audio.current.duration) ? audio.current.duration : null),
      source: sourceKind(p.source),
      tz: -new Date().getTimezoneOffset(),
    };
    p.sent = p.listened;
    p.sentAt = Date.now();
    if (exit) {
      api.reportPlayOnExit(p.drive, report);
      return;
    }
    void api.reportPlay(p.drive, report).then(
      (r) => {
        if (r.counted && !p.counted) {
          p.counted = true;
          void queryClient.invalidateQueries({
            predicate: (q) => q.queryKey[0] === "music" && q.queryKey[1] === p.drive && ["history", "days", "stats", "songs"].includes(String(q.queryKey[2])),
          });
        }
      },
      () => undefined,   // a locked drive, or offline: the next report carries the time anyway
    );
  }, [audio, queryClient]);

  const finish = useCallback(() => {
    send();
    live.current = null;
  }, [send]);

  // A new song ends the play of the one before.
  useEffect(() => finish, [currentKey, finish]);

  useEffect(() => {
    const el = audio.current;
    if (!el) return;
    const onPlaying = () => {
      if (live.current) {
        live.current.last = el.currentTime;
        return;
      }
      const s = stateRef.current;
      const q = s.queue[s.index];
      if (!q) return;
      live.current = {
        id: playId(), drive: q.drive, song: q.song, startedAt: Math.floor(Date.now() / 1000), source: s.source,
        listened: 0, last: el.currentTime, sent: 0, sentAt: Date.now(), counted: false,
      };
    };
    const onTime = () => {
      const p = live.current;
      if (!p || el.paused || el.seeking) return;
      const step = el.currentTime - p.last;
      if (step > 0 && step <= MAX_STEP * Math.max(1, el.playbackRate)) p.listened += step;
      p.last = el.currentTime;
      if (Date.now() - p.sentAt >= REPORT_EVERY) send();
    };
    const onSeeked = () => {
      if (live.current) live.current.last = el.currentTime;
    };
    const onPause = () => send();
    const onEnded = () => finish();
    const onExit = () => send(true);
    el.addEventListener("playing", onPlaying);
    el.addEventListener("timeupdate", onTime);
    el.addEventListener("seeked", onSeeked);
    el.addEventListener("pause", onPause);
    el.addEventListener("ended", onEnded);
    window.addEventListener("pagehide", onExit);
    return () => {
      el.removeEventListener("playing", onPlaying);
      el.removeEventListener("timeupdate", onTime);
      el.removeEventListener("seeked", onSeeked);
      el.removeEventListener("pause", onPause);
      el.removeEventListener("ended", onEnded);
      window.removeEventListener("pagehide", onExit);
    };
  }, [audio, stateRef, send, finish]);
}

// --- the queue on the server -----------------------------------------------------------

/** How long the queue stays unchanged before it is sent. */
const SYNC_AFTER = 2000;
/** How often where playback is gets saved while playing. */
const POSITION_EVERY = 30_000;

type Sent = { origin: number; id: string | null; sig: string; index: number; ready: boolean };

/** The drive a queue is kept on the server of: the one all its songs are in. A queue mixing drives stays in this browser. */
function queueDrive(s: State): string | null {
  const drive = s.queue[0]?.drive;
  return drive && s.queue.every((q) => q.drive === drive) ? drive : null;
}

const ids = (list: Queued[]) => list.map((q) => q.song.id);
const signature = (s: State) => JSON.stringify([ids(s.queue), s.original && ids(s.original)]);

/** A queue from the server as the player's state. */
function fromServer(drive: string, q: QueueDetail, repeat: Repeat, origin: number): State {
  const queue = queued(drive, q.songs);
  let original: Queued[] | null = null;
  if (q.original) {
    // The same entries in the other order, so turning shuffle off finds the one playing.
    const left = [...queue];
    original = [];
    for (const id of q.original) {
      const at = left.findIndex((x) => x.song.id === id);
      if (at >= 0) original.push(left.splice(at, 1)[0]);
    }
    original.push(...left);
  }
  return {
    queue,
    original,
    index: Math.min(q.index, Math.max(0, queue.length - 1)),
    source: q.label,
    repeat,
    queueId: q.id,
    revision: q.revision,
    origin,
  };
}

/**
 * Keeps the server's copy of the queue up to date: a queue started from a
 * source is sent as a new one (or, from the same source as the last, as
 * that one again); changes to it are sent a moment after they stop, and
 * where playback is on pause, every half minute while playing, and as the
 * page closes. Returns `syncFrom`, which takes the server's copy of a
 * drive's queue in place of this one when another device has changed it
 * since, as long as nothing is playing.
 */
function useQueueSync(
  audio: { current: HTMLAudioElement | null },
  stateRef: { current: State },
  state: State,
  setState: (fn: (s: State) => State) => void,
  position: () => number,
  sent: { current: Sent },
  adopt: (drive: string, q: QueueDetail, play?: boolean) => void,
) {
  const chain = useRef<Promise<void>>(Promise.resolve());

  const push = useCallback((withPosition = false, keepalive = false) => {
    if (!sent.current.ready) return;
    chain.current = chain.current.then(async () => {
      const s = stateRef.current;
      const drive = queueDrive(s);
      if (!drive) return;
      const last = sent.current.origin === s.origin ? sent.current : null;
      const id = s.queueId ?? last?.id ?? null;
      const sig = signature(s);
      let reply: QueueSummary;
      try {
        if (!id) {
          reply = await api.startQueue(drive, {
            songs: ids(s.queue),
            original: s.original && ids(s.original),
            index: s.index,
            position: withPosition ? position() : 0,
            source: sourceKind(s.source),
            label: s.source,
          });
        } else {
          const edit: QueueEdit = {};
          if (last?.sig !== sig) {
            edit.songs = ids(s.queue);
            edit.original = s.original && ids(s.original);
          }
          if (last?.index !== s.index || withPosition) {
            edit.index = s.index;
            edit.position = position();
          }
          if (!Object.keys(edit).length) return;
          reply = await api.editQueue(drive, id, edit, keepalive);
        }
      } catch {
        return;   // locked or offline: the next change sends it all
      }
      sent.current = { origin: s.origin, id: reply.id, sig, index: s.index, ready: true };
      setState((x) => (x.origin === s.origin ? { ...x, queueId: reply.id, revision: reply.revision } : x));
    });
  }, [stateRef, setState, position, sent]);

  useEffect(() => {
    if (!state.queue.length) return;
    const timer = window.setTimeout(() => push(), SYNC_AFTER);
    return () => window.clearTimeout(timer);
  }, [state.queue, state.original, state.index, state.queueId, push]);

  useEffect(() => {
    const el = audio.current;
    if (!el) return;
    const onPause = () => push(true);
    const onExit = () => push(true, true);
    const timer = window.setInterval(() => {
      if (!el.paused) push(true);
    }, POSITION_EVERY);
    el.addEventListener("pause", onPause);
    window.addEventListener("pagehide", onExit);
    return () => {
      window.clearInterval(timer);
      el.removeEventListener("pause", onPause);
      window.removeEventListener("pagehide", onExit);
    };
  }, [audio, push]);

  return useCallback(async (drive: string) => {
    const playing = () => !!audio.current && !audio.current.paused;
    const before = stateRef.current;
    const done = () => {
      if (!sent.current.ready) {
        sent.current.ready = true;
        push();
      }
    };
    // Another drive's queue is loaded, or one is playing: leave it be.
    if (playing() || (before.queue.length && queueDrive(before) !== drive)) return done();
    let q: QueueDetail | null;
    try {
      q = (await api.currentQueue(drive)).queue;
    } catch {
      return done();
    }
    const s = stateRef.current;
    const unsent = s.queue.length > 0 && !s.queueId;
    if (!q || !q.count || s.origin !== before.origin || playing() || unsent) return done();
    if (s.queueId === q.id && q.revision <= s.revision) {
      // This browser's copy is as new: send only what changed since.
      if (sent.current.origin !== s.origin || !sent.current.id) {
        sent.current = { origin: s.origin, id: q.id, sig: JSON.stringify([q.songs.map((x) => x.id), q.original]), index: q.index, ready: false };
      }
      return done();
    }
    adopt(drive, q);
  }, [audio, stateRef, sent, adopt, push]);
}
