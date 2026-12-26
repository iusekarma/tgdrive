import type { LucideIcon } from "lucide-react";
import { useSyncExternalStore } from "react";

// What this tab is making of a folder's files: thumbnails, video previews,
// songs' details. Kept apart from the folder's page, so a run goes on when
// another page is opened, and the Tasks page and the sidebar show it too.

export type RunKind = "makethumbs" | "makepreviews" | "readsongs";

export type Run = {
  id: number;
  drive: string;
  /** The page it was started on (see BrowserPage), which has its bar, and at most one run of each kind. */
  page: string;
  /** The name of the folder, or of the drive. */
  where: string;
  kind: RunKind;
  what: string;
  Icon: LucideIcon;
  /** Files finished, and `progress`: those plus how far along the ones being worked on are, out of `total`. */
  done: number;
  total: number;
  progress: number;
  /** The server has the work, and lists it itself. */
  onServer: boolean;
  abort: AbortController;
};

let runs: Run[] = [];
let nextId = 1;
/** What to say of runs that are over, once their page is shown. */
let notes: { page: string; drive: string; text: string }[] = [];
const listeners = new Set<() => void>();

function set(next: Run[]) {
  runs = next;
  for (const listener of listeners) listener();
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const useRuns = (): Run[] => useSyncExternalStore(subscribe, () => runs);

/** Null if the page has one of that kind going. */
export function beginRun(run: Pick<Run, "drive" | "page" | "where" | "kind" | "what" | "Icon">): Run | null {
  if (runs.some((r) => r.page === run.page && r.kind === run.kind)) return null;
  const begun: Run = { ...run, id: nextId++, done: 0, total: 0, progress: 0, onServer: false, abort: new AbortController() };
  set([...runs, begun]);
  return begun;
}

export function updateRun(id: number, change: Partial<Pick<Run, "what" | "done" | "total" | "progress" | "onServer">>) {
  if (runs.some((r) => r.id === id)) set(runs.map((r) => (r.id === id ? { ...r, ...change } : r)));
}

/** It is over by itself, with a word on how it went. */
export function endRun(id: number, note?: string) {
  const run = runs.find((r) => r.id === id);
  if (!run) return;   // stopped
  if (note) notes.push({ page: run.page, drive: run.drive, text: note });
  set(runs.filter((r) => r !== run));
}

export function stopRun(id: number) {
  const run = runs.find((r) => r.id === id);
  if (!run) return;
  run.abort.abort();
  set(runs.filter((r) => r !== run));
}

/** Stops those in drives that aren't `open` any more: locked, renamed or deleted. */
export function stopRunsOutside(open: (drive: string) => boolean) {
  notes = notes.filter((note) => open(note.drive));
  for (const run of runs) if (!open(run.drive)) stopRun(run.id);
}

/** The page's notes, once. */
export function takeNote(page: string): string | undefined {
  const mine = notes.filter((note) => note.page === page);
  if (mine.length === 0) return undefined;
  notes = notes.filter((note) => note.page !== page);
  return mine.map((note) => note.text).join(" ");
}
