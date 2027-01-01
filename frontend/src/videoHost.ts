import { useSyncExternalStore } from "react";

import type { Crumb, Entry } from "./api";
import type { SubtitleFile } from "./components/player";

// The drive's video being played. It is drawn by VideoKeeper, above the pages,
// in an element of its own (`host`) that the viewer only holds. So when it goes
// picture in picture the viewer can close, and the page with it, while the video
// plays on; brought back to the tab, it is put in a new viewer as it is.

/** What the viewer it was opened from was showing, to open one like it again. */
export interface VideoOrigin {
  entries: Entry[];
  nearby: Entry[];
  pathOf: (entry: Entry) => Crumb[];
}

export interface VideoFile {
  drive: string;
  entry: Entry;
  url: string;
  /** Where to start, in seconds. */
  from?: number;
  subtitles: SubtitleFile[];
}

export interface PlayingVideo extends VideoFile {
  id: number;
  host: HTMLDivElement;
  /** Picture in picture, and in no viewer. */
  away: boolean;
}

export interface ReturnedVideo extends VideoOrigin {
  drive: string;
  entry: Entry;
}

interface State {
  playing: PlayingVideo | null;
  /** A viewer opened for a video back from picture in picture. */
  returned: ReturnedVideo | null;
}

/** The viewer holding the video: what to open again, and how to close it. */
interface Holder {
  origin: VideoOrigin;
  onAway: () => void;
}

let state: State = { playing: null, returned: null };
let holder: Holder | null = null;
/** What to open when the video away comes back. */
let origin: VideoOrigin | null = null;
/** When the video was last paused, by `performance.now()`. */
let pausedAt = 0;
let nextId = 1;
const listeners = new Set<() => void>();

function set(change: Partial<State>) {
  state = { ...state, ...change };
  for (const listener of listeners) listener();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const usePlayingVideo = () => useSyncExternalStore(subscribe, () => state.playing);
export const useReturnedVideo = () => useSyncExternalStore(subscribe, () => state.returned);
/** Whether a video is playing picture in picture, out of the viewer. */
export const useVideoAway = () => useSyncExternalStore(subscribe, () => state.playing?.away ?? false);

/** Where the element is while the video is away: still in the page, which it has to be to play. */
let lot: HTMLDivElement | null = null;
function parkingLot(): HTMLDivElement {
  if (!lot) {
    lot = document.createElement("div");
    lot.inert = true;
    lot.style.cssText = "position:fixed;right:0;bottom:0;width:1px;height:1px;overflow:hidden;opacity:0;pointer-events:none";
  }
  if (!lot.isConnected) document.body.append(lot);
  return lot;
}

/** The browser keeps the window open, on a still picture, even once the video's element is gone from the page. */
function closeWindow() {
  if (document.pictureInPictureElement) void document.exitPictureInPicture().catch(() => undefined);
}

const videoIn = (playing: PlayingVideo) => playing.host.querySelector("video");

function newHost(): HTMLDivElement {
  const host = document.createElement("div");
  host.className = "flex h-full w-full items-center justify-center";
  // However it was asked for: the player's button, or the browser's own menu.
  host.addEventListener("enterpictureinpicture", () => {
    const { playing } = state;
    if (playing?.host !== host || playing.away || !holder) return;
    const from = holder;
    origin = from.origin;
    parkingLot().append(host);
    set({ playing: { ...playing, away: true }, returned: null });
    from.onAway();
  });
  host.addEventListener("leavepictureinpicture", () => {
    const video = host.querySelector("video");
    // Paused for a while, rather than by the window closing just now.
    const restedBefore = !!video?.paused && !video.ended && performance.now() - pausedAt > JUST_NOW;
    setTimeout(() => {
      const { playing } = state;
      if (playing?.host !== host || !playing.away || document.pictureInPictureElement === video) return;
      // The window's close button pauses the video; "Back to tab" leaves it as it was.
      if (video && (restedBefore || !video.paused)) bringBack();
      else stopVideo();
    }, JUST_NOW);
  });
  // Media events don't bubble, but they are captured.
  host.addEventListener("pause", () => (pausedAt = performance.now()), true);
  return host;
}

const JUST_NOW = 300;

/** Shows a file's video in `box`. One already playing goes on there; any other is over. Returns how to let go of it. */
export function showVideo(file: VideoFile, box: HTMLElement, by: Holder): () => void {
  holder = by;
  const before = state.playing;
  if (before && before.drive === file.drive && before.entry.id === file.entry.id) {
    box.append(before.host);
    const wasAway = before.away;
    set({ playing: { ...before, away: false } });
    if (wasAway) {
      closeWindow();
      // As it does when opened: the keys are the player's.
      requestAnimationFrame(() => before.host.querySelector<HTMLElement>("[role=group]")?.focus({ preventScroll: true }));
    }
  } else {
    if (before?.away) closeWindow();
    const host = newHost();
    box.append(host);
    set({ playing: { ...file, id: nextId++, host, away: false } });
  }
  return () => {
    if (holder !== by) return;
    holder = null;
    // Not at once: the same file may be shown again right away.
    queueMicrotask(() => {
      if (!holder && state.playing && !state.playing.away) stopVideo();
    });
  };
}

/** The viewer's subtitle files for it can arrive, or change, after it is opened. */
export function updateSubtitles(subtitles: SubtitleFile[]) {
  if (state.playing) set({ playing: { ...state.playing, subtitles } });
}

/** Opens a viewer on the video that is away, which goes on in it. */
export function bringBack() {
  const { playing } = state;
  if (playing?.away && origin) set({ returned: { ...origin, drive: playing.drive, entry: playing.entry } });
}

export const closeReturned = () => set({ returned: null });

/** Ends the video, and picture in picture with it. */
export function stopVideo() {
  origin = null;
  if (state.playing?.away) closeWindow();
  if (state.playing || state.returned) set({ playing: null, returned: null });
}

/** Something else began to play aloud: the video away makes way for it. */
export function pauseAway(other: EventTarget | null) {
  const { playing } = state;
  if (!playing?.away || !(other instanceof HTMLMediaElement) || other.muted) return;
  const video = videoIn(playing);
  if (other !== video) video?.pause();
}
