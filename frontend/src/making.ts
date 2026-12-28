import type { QueryClient } from "@tanstack/react-query";
import { Film, Images, Music, type LucideIcon } from "lucide-react";

import { api, type Entry, type FileInfo } from "./api";
import { startMeasuring } from "./debug";
import { infoKey } from "./fileinfo";
import { canHaveThumbnail, previewKind } from "./format";
import { refreshSoon } from "./refresh";
import { endRun, updateRun, type Run, type RunKind } from "./runs";
import {
  checkOldFormat, FIRST_LEVELS, isOldFormat, lacksSheet, makeStoredSheets, queueSheets, sheetFailed, sheetsOnServer,
} from "./sheets";
import { hasNoCover, hasNoTags, hasSongInfo, inMakeLane, makeThumbnail, MAKE_PARALLEL, readSongDetails } from "./thumbs";

// Making thumbnails, video previews and songs' details of many files: what a
// run (runs.ts) does to each, and which files it is for. Used by a folder's
// page and the drive's debug page.

/** Images, videos, comics, PDFs and audio (its cover art); others have nothing to draw one from. */
export const canThumbnail = (entry: Entry) => entry.kind === "file" && canHaveThumbnail(entry.name, entry.size);

export const thumbnailFailed = (entry: Entry) => canThumbnail(entry) && !entry.thumb && !!entry.thumb_failed;

type Outcome = "done" | "bare" | "failed" | "cancelled";
export type Job = {
  kind: RunKind;
  what: string;
  Icon: LucideIcon;
  /** Works on one file; "bare" when it has nothing to give (no cover art, no tags). */
  /** `progress` says how far along the file is, 0 to 1, for files that take a while. */
  /** `queued`: whether `queue` gave them all to the server already. */
  step: (entry: Entry, signal: AbortSignal, progress: (fraction: number) => void, queued: boolean) => Promise<Outcome>;
  /** Gives the whole run to the server at once, if it does this work. */
  queue?: (todo: Entry[], signal: AbortSignal) => Promise<boolean>;
  notes: (failed: number, bare: number, total: number) => string[];
};

/** `learned` gets details found while reading a file. */
export function makeJobs(drive: string, queryClient: QueryClient, learned: (info: FileInfo, id: string) => void) {
  const THUMBNAILS: Job = {
    kind: "makethumbs",
    what: "Making thumbnails",
    Icon: Images,
    step: async (entry, signal) => {
      const made = await makeThumbnail(drive, entry, signal, learned);
      refreshSoon(queryClient, drive);   // without one, it may be marked now, as one to leave out
      if (made) return "done";
      return hasNoCover(drive, entry.id) ? "bare" : "failed";
    },
    notes: (failed, bare, total) => [
      failed ? `${failed} of ${total} files couldn't get a thumbnail.` : "",
      bare ? `${bare} audio ${bare === 1 ? "file has" : "files have"} no cover art.` : "",
    ],
  };

  const SONGS: Job = {
    kind: "readsongs",
    what: "Reading song details",
    Icon: Music,
    step: async (entry, signal) => {
      const info = await readSongDetails(drive, entry, signal);
      if (info) learned(info, entry.id);
      return info ? "done" : hasNoTags(drive, entry.id) ? "bare" : "failed";
    },
    notes: (failed, bare, total) => [
      failed ? `${failed} of ${total} songs couldn't be read.` : "",
      bare ? `${bare} ${bare === 1 ? "song has" : "songs have"} no details in them.` : "",
    ],
  };

  /** A video's first levels of preview sheets, from the server's copy: at the
   * keyframes nearest each moment, or `exact`ly at them, which costs more. One in
   * the old format is left for when it is rewritten: each frame would cost a
   * whole piece of it from Telegram. */
  const previewJob = (exact: boolean): Job => ({
    kind: "makepreviews",
    what: exact ? "Making exact video previews" : "Making video previews",
    Icon: Film,
    queue: (todo, signal) => queueSheets(drive, todo.map((e) => e.id), FIRST_LEVELS, exact, todo.some((e) => e.sheet_failed), signal),
    step: (entry, signal, progress, queued) => {
      const make = async (): Promise<Outcome> => {
        if (signal.aborted) return "failed";
        if (queued ? isOldFormat(drive, entry.id) : await checkOldFormat(drive, entry)) return "bare";
        let cancelled = false;
        const info = await makeStoredSheets(drive, entry, {
          upTo: FIRST_LEVELS,
          exact,
          signal,
          onProgress: progress,
          queued,
          keep: queued,   // stopping the run cancels them together
          onCancelled: () => (cancelled = true),
        });
        if (!info) {
          refreshSoon(queryClient, drive);   // it may be marked now, as one to leave out
          return cancelled ? "cancelled" : "failed";
        }
        queryClient.setQueryData(infoKey(drive, entry.id), info);
        refreshSoon(queryClient, drive);
        return "done";
      };
      // Only followed while the server makes it, which mustn't hold up thumbnails being made here.
      return queued || sheetsOnServer() ? make() : inMakeLane(make);
    },
    notes: (failed, bare, total) => [
      failed ? `${failed} of ${total} videos couldn't get a preview.` : "",
      bare === 1 ? "1 video is stored in the old format: it gets its preview once it's rewritten." : "",
      bare > 1 ? `${bare} videos are stored in the old format: they get their previews once they're rewritten.` : "",
    ],
  });
  const PREVIEWS = previewJob(false);

  return { THUMBNAILS, SONGS, PREVIEWS, previewJob };
}

/** The files under a folder (null: the whole drive) that a job of this kind is for, and those it
 * `failed` on before. Null once `signal` aborts. */
export async function lookThrough(
  drive: string, parent: string | null, kind: RunKind, signal: AbortSignal,
): Promise<{ todo: Entry[]; failed: Entry[] } | null> {
  const { entries: files } = await api.tree(drive, parent);
  if (signal.aborted) return null;
  if (kind === "makethumbs") {
    return {
      todo: files.filter((e) => canThumbnail(e) && !e.thumb && !e.thumb_failed && !hasNoCover(drive, e.id)),
      failed: files.filter(thumbnailFailed),
    };
  }
  if (kind === "makepreviews") {
    return {
      todo: files.filter((e) => lacksSheet(e) && !isOldFormat(drive, e.id)),
      failed: files.filter((e) => sheetFailed(e) && !isOldFormat(drive, e.id)),
    };
  }
  const songs = files.filter((e) => previewKind(e.name, e.size) === "audio" && !hasNoTags(drive, e.id));
  const known: Record<string, FileInfo> = {};
  for (let i = 0; i < songs.length; i += 5000) {
    Object.assign(known, await api.filesInfo(drive, songs.slice(i, i + 5000).map((e) => e.id)));
    if (signal.aborted) return null;
  }
  return { todo: songs.filter((e) => e.id in known && !hasSongInfo(known[e.id])), failed: [] };
}

/** A few files at a time, so Telegram and the browser's connections stay free for browsing. */
export async function work(drive: string, job: Job, todo: Entry[], run: Run, debug: boolean) {
  const { signal } = run.abort;
  // With TGDRIVE_DEBUG, what the run took and moved is said when it's over.
  const measured = debug ? await startMeasuring(drive, todo.map((e) => e.id)) : null;
  if (signal.aborted) return;
  const total = todo.length;
  const count = { done: 0, bare: 0, failed: 0, cancelled: 0 };
  let finished = 0;
  // How far along each file being worked on is.
  const partly = new Map<string, number>();
  const show = () => {
    if (signal.aborted) return;
    const progress = finished + [...partly.values()].reduce((a, b) => a + b, 0);
    updateRun(run.id, { what: job.what, done: finished, total, progress });
  };
  show();
  if (job.kind === "makepreviews" && sheetsOnServer()) updateRun(run.id, { onServer: true });
  const queued = todo.length > 1 && !!(await job.queue?.(todo, signal).catch(() => false));
  if (signal.aborted) return;
  const rest = todo.values();   // shared: each worker takes the next file
  async function worker() {
    for (const entry of rest) {
      if (signal.aborted) return;
      const outcome = await job.step(entry, signal, (fraction) => {
        partly.set(entry.id, Math.min(1, Math.max(0, fraction)));
        show();
      }, queued);
      partly.delete(entry.id);
      if (signal.aborted) return;
      count[outcome] += 1;
      finished += 1;
      show();
    }
  }
  await Promise.all(Array.from({ length: MAKE_PARALLEL }, worker));
  const notes = job.notes(count.failed, count.bare, total).filter(Boolean);
  if (measured && !signal.aborted) notes.push(await measured(total));
  endRun(run.id, notes.join(" ") || undefined);
}
