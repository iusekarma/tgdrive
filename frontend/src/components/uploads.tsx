import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import {
  api,
  ApiError,
  sendUpload,
  type Entry,
  type LinkImport,
  type QueuedUpload,
  type UploadStatus,
  type UploadWait,
} from "../api";
import { noteActivity } from "../activity";
import { formatSize } from "../format";
import { infoKey } from "../fileinfo";
import { refreshSoon } from "../refresh";
import { sendSheets } from "../sheets";
import { sendDetails } from "../thumbs";
import { ModeDialog, RelinkDialog } from "./linkDialogs";
import { Button, Dialog, DialogActions } from "./ui";

// The uploads themselves: the queue, sending, trying again, and the line every
// device shares. What shows them is pages/UploadsPage.tsx, and the sidebar.

/** "interrupted": left unfinished on the server (e.g. by a closed tab) until its file is chosen again. */
type Status =
  | "queued"
  | "uploading"
  | "finishing"
  | "retrying"
  | "offline"
  | "done"
  | "error"
  | "cancelled"
  | "interrupted";

export type Item = {
  id: number;
  name: string;
  /** The drive it goes to, where known: another tab doesn't say. */
  drive?: string;
  size: number;
  /** Bytes the browser has sent, and how many of those are safe in Telegram. */
  sent: number;
  stored: number;
  /** Bytes this session has moved for it, for the overall speed. */
  moved: number;
  /** Average bytes a second since it started (or was last retried); null until known. */
  speed: number | null;
  status: Status;
  /** While "retrying": what went wrong, and when (ms since epoch) the next try is. */
  note?: string;
  until?: number;
  /** The server is waiting to try Telegram again. */
  wait?: UploadWait & { until: number };
  error?: string;
  /** The server's id for it once started. */
  upload?: string;
  /** Those picked together, which are shown together; `name` is the folder they are in, if one. */
  group?: { id: number; name: string | null };
  /** Waiting, and passed over until resumed. */
  paused?: boolean;
  /** Fetched by the server from a link: `sized` once the site has said how big it is. */
  link?: {
    id: string;
    url: string;
    sized: boolean;
    torrent: boolean;
    /** How it gets to Telegram, as the server is doing it. */
    using: LinkImport["using"];
    onDisk: number;
    completeOnDisk: boolean;
    /** The link stopped working while what came is being stored. */
    linkError: string | null;
  };
};

/** A file to upload, and the folders (top first) to put it in, below the folder it was dropped on. */
export type Picked = { file: File; dirs: string[] };

/** Everything enqueued together. Folders it needs are made once, then reused by later files. */
type Batch = { drive: string; parent: string | null; folders: Map<string, string | null> };

/** `file` is null for an empty folder, which only needs making. `upload` is the
 * server's id for it once started, which is what lets it resume. */
type Job = {
  id: number;
  batch: Batch;
  dirs: string[];
  file: File | null;
  upload?: string;
  stored: number;
  /** What the server already had when this session first sent to it. */
  base?: number;
  /** When this run started and from which byte, for its average speed. */
  run?: { at: number; from: number };
};

/** Files picked to upload, some of which (`there`) are already in the drive: whether to skip those is being asked. */
type Prompt = {
  id: number;
  drive: string;
  parent: string | null;
  files: Picked[];
  emptyFolders: string[][];
  there: Set<Picked>;
  /** Some of `there` are still in this tab's queue. */
  queued: boolean;
};

/** An upload the server has but this tab has no file for. */
type Leftover = {
  drive: string;
  upload: string;
  parent: string | null;
  name: string;
  size: number;
  stored: number;
  modified: number | null;
};

type Uploads = {
  enqueue: (drive: string, parent: string | null, files: Picked[], emptyFolders?: string[][]) => void;
  /** Points queued uploads at a drive's new name. */
  renameDrive: (from: string, to: string) => void;
  /** Shows the drive's unfinished uploads that this tab isn't already sending. */
  adopt: (drive: string) => Promise<void>;
  /** Has the server download links or curl commands into the folder. Returns why any line was left out. */
  importLinks: (drive: string, parent: string | null, text: string) => Promise<string[]>;
  /** Has the server download a .torrent file's contents into the folder. */
  addTorrent: (drive: string, parent: string | null, file: File) => Promise<void>;
  /** Whether the server can download torrents. */
  torrents: boolean;
};

const Context = createContext<Uploads | null>(null);

/** One upload in the list. `task` is its id among the server's tasks, which pausing it and the like go by. */
export type UploadRow = { key: string; task: string; item: Item; other: boolean };

/** Time spent with something to upload, and what was moved by uploads no longer listed: for the overall speed. */
type Clock = { spent: number; since: number | null; moved: number };

type UploadList = {
  /** In line order, those finished last: this tab's, other tabs', and the server's downloads. */
  rows: UploadRow[];
  /** The server has said what it and other tabs are at; until then, no rows doesn't mean there are none. */
  known: boolean;
  clock: Clock;
  /** What was just started, to say so. */
  started: string | null;
  dismissStarted: () => void;
  cancel: (row: UploadRow) => void;
  retry: (row: UploadRow) => void;
  /** Goes on with an unfinished one, its file chosen again. Returns why not, if it isn't the same file. */
  resume: (row: UploadRow, file: File) => string | null;
  /** Takes one off the list. If it failed or was left unfinished, what is stored of it goes too. */
  discard: (row: UploadRow) => void;
  /** Of a download from a link: how it gets to Telegram, or a new link for it. */
  openLink: (row: UploadRow, kind: "mode" | "relink") => void;
  cancelAll: () => void;
  /** Takes those done and cancelled off the list. */
  clearFinished: () => void;
  /** Asks the server for news now. */
  sync: () => void;
};

const ListContext = createContext<UploadList | null>(null);

/** The uploads as they are now. It changes several times a second while one goes, so only what shows them should ask. */
export function useUploadList(): UploadList {
  const value = useContext(ListContext);
  if (!value) throw new Error("useUploadList must be used inside UploadsProvider");
  return value;
}

/** What the sidebar says of them all: how far (null: nothing going on), and how many need something done. */
export function useUploadSummary() {
  const { rows } = useUploadList();
  const count = (status: Status) => rows.filter((row) => row.item.status === status).length;
  const { stored, total } = tally(rows.map((row) => row.item));
  const busy = rows.some((row) => ACTIVE.includes(row.item.status));
  return { percent: busy ? Math.floor(percentOf(stored, total)) : null, failed: count("error"), unfinished: count("interrupted") };
}

export function useUploads(): Uploads {
  const value = useContext(Context);
  if (!value) throw new Error("useUploads must be used inside UploadsProvider");
  return value;
}

export const ACTIVE: Status[] = ["queued", "uploading", "finishing", "retrying", "offline"];
/** Tries in a row without getting any further before giving up (about 3 minutes of backing off). */
const MAX_RETRIES = 8;
/** Small files sent at once (see mayStart). */
const SMALL_AT_ONCE = 4;
const POLL_MS = 1000;
/** How long it is said that an upload started. */
const STARTED_MS = 8000;
/** How often to report to the line every device shares: often while anything is going. */
const SYNC_BUSY_MS = 1000;
const SYNC_IDLE_MS = 3000;

/** This tab, in the shared upload line. */
const CLIENT = Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, "0")).join("");
const keyOf = (id: number) => `${CLIENT}:${id}`;

/** The shared line: its order, and the uploads other tabs (on this device or others) are sending. */
type Line = { order: string[]; others: Map<string, QueuedUpload> };
const EMPTY_LINE: Line = { order: [], others: new Map() };

/** The tab's title (as in index.html) when nothing is uploading. */
const PAGE_TITLE = "tgdrive";

/** Bytes a second since the run started; null for the first second. */
function average(run: { at: number; from: number } | undefined, bytes: number): number | null {
  if (!run) return null;
  const ms = Date.now() - run.at;
  return ms >= 1000 ? ((bytes - run.from) * 1000) / ms : null;
}

/** The file to send next: the first in the line that isn't paused. A folder to
 * make isn't in the line, and goes before any. */
function nextUp(queue: Job[], order: string[], paused: Set<string>): Job | undefined {
  const waiting = new Map<string, Job>();
  for (const job of queue) {
    if (!job.file) return job;
    waiting.set(keyOf(job.id), job);
  }
  for (const key of order) if (waiting.has(key) && !paused.has(key)) return waiting.get(key);
  return undefined; // the server hasn't heard of any yet
}

const cancelled = () => new ApiError(-1, "Upload cancelled.");

/** Waits `ms`, or less if the connection comes back. */
function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(finish, ms);
    window.addEventListener("online", finish);
    signal.addEventListener("abort", stop);
    function cleanup() {
      clearTimeout(timer);
      window.removeEventListener("online", finish);
      signal.removeEventListener("abort", stop);
    }
    function finish() {
      cleanup();
      resolve();
    }
    function stop() {
      cleanup();
      reject(cancelled());
    }
  });
}

function untilOnline(signal: AbortSignal): Promise<void> {
  if (navigator.onLine) return Promise.resolve();
  return sleep(2 ** 31 - 1, signal);
}

/** Worth trying again: the network, a proxy, or Telegram (503) let us down. */
function retryable(e: ApiError): boolean {
  return e.status === 0 || e.status === 408 || e.status === 429 || e.status >= 500;
}

function whatWentWrong(e: ApiError): string {
  if (e.status === 0) return "Connection lost.";
  if (e.status === 503) return "Telegram isn't accepting the upload.";
  return `The server had a problem (${e.status}).`;
}

/** Makes (or finds) each folder on the way down and returns the last one's id. */
async function folderFor(batch: Batch, dirs: string[]): Promise<string | null> {
  let id = batch.parent;
  for (let i = 0; i < dirs.length; i += 1) {
    const key = dirs.slice(0, i + 1).join("/");
    let next = batch.folders.get(key);
    if (next === undefined) {
      next = (await api.createFolder(batch.drive, id, dirs[i], true)).id;
      batch.folders.set(key, next);
    }
    id = next;
  }
  return id;
}

type Folder = { files: Picked[]; folders: Map<string, Folder> };

/** How many folders to list at once while looking for files already uploaded. */
const CHECKS = 4;

/** Which of the files the drive already has where they would go: same folder, name and size.
 * Folders the drive doesn't have aren't looked into, so a new folder costs one request. */
async function alreadyThere(drive: string, parent: string | null, files: Picked[]): Promise<Set<Picked>> {
  const root: Folder = { files: [], folders: new Map() };
  for (const picked of files) {
    let folder = root;
    for (const name of picked.dirs) {
      let next = folder.folders.get(name);
      if (!next) folder.folders.set(name, (next = { files: [], folders: new Map() }));
      folder = next;
    }
    folder.files.push(picked);
  }
  const there = new Set<Picked>();
  let level = [{ id: parent, folder: root }];
  while (level.length > 0) {
    const below: typeof level = [];
    for (let i = 0; i < level.length; i += CHECKS) {
      await Promise.all(
        level.slice(i, i + CHECKS).map(async ({ id, folder }) => {
          const { entries } = await api.list(drive, id);
          const byName = new Map(entries.map((e) => [e.name, e]));
          for (const picked of folder.files) {
            const entry = byName.get(picked.file.name);
            if (entry?.kind === "file" && entry.size === picked.file.size) there.add(picked);
          }
          for (const [name, sub] of folder.folders) {
            const entry = byName.get(name);
            if (entry?.kind === "dir") below.push({ id: entry.id, folder: sub });
          }
        }),
      );
    }
    level = below;
  }
  return there;
}

/** Where a file goes, to tell whether it is in this tab's queue already. */
function destination(drive: string, parent: string | null, { file, dirs }: Picked): string {
  return JSON.stringify([drive, parent, ...dirs, file.name, file.size]);
}

/** Files chosen with a folder picker carry their path inside the chosen folder. */
export function pickedFromInput(files: FileList | null): Picked[] {
  return Array.from(files ?? []).map((file) => ({
    file,
    dirs: file.webkitRelativePath ? file.webkitRelativePath.split("/").slice(0, -1) : [],
  }));
}

function readAll(reader: FileSystemDirectoryReader): Promise<FileSystemEntry[]> {
  // readEntries hands back a directory a batch at a time, until an empty batch.
  return new Promise((resolve, reject) => {
    const all: FileSystemEntry[] = [];
    const next = () =>
      reader.readEntries((batch) => {
        if (batch.length === 0) return resolve(all);
        all.push(...batch);
        next();
      }, reject);
    next();
  });
}

async function walk(entry: FileSystemEntry, dirs: string[], out: { files: Picked[]; folders: string[][] }) {
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) => (entry as FileSystemFileEntry).file(resolve, reject));
    out.files.push({ file, dirs });
    return;
  }
  if (!entry.isDirectory) return;
  const path = [...dirs, entry.name];
  const children = await readAll((entry as FileSystemDirectoryEntry).createReader());
  if (children.length === 0) out.folders.push(path);
  children.sort((a, b) => a.name.localeCompare(b.name));
  for (const child of children) await walk(child, path, out);
}

/** Files and whole folders dropped on the page. The drop's items must be read
 * before its event handler returns, so call this synchronously from it. */
export function readDropped(data: DataTransfer): Promise<{ files: Picked[]; folders: string[][] }> {
  const items = Array.from(data.items ?? []).filter((i) => i.kind === "file");
  if (items.length === 0) {
    return Promise.resolve({ files: Array.from(data.files).map((file) => ({ file, dirs: [] })), folders: [] });
  }
  const taken = items.map((i) => ({ entry: i.webkitGetAsEntry?.() ?? null, file: i.getAsFile() }));
  return (async () => {
    const out = { files: [] as Picked[], folders: [] as string[][] };
    for (const { entry, file } of taken) {
      if (entry) await walk(entry, [], out);
      else if (file) out.files.push({ file, dirs: [] });
    }
    return out;
  })();
}

export function UploadsProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [items, setItems] = useState<Item[]>([]);
  const [clock, setClock] = useState<Clock>({ spent: 0, since: null, moved: 0 });
  const [justStarted, setJustStarted] = useState<{ text: string } | null>(null);
  useEffect(() => {
    if (!justStarted) return;
    const timer = setTimeout(() => setJustStarted(null), STARTED_MS);
    return () => clearTimeout(timer);
  }, [justStarted]);
  const queue = useRef<Job[]>([]);
  /** The jobs being sent now: one big file, or up to SMALL_AT_ONCE small ones. */
  const running = useRef(new Map<number, { job: Job; abort: () => void }>());
  /** Files up to this size are packed on the server (0: none are); see api.features. */
  const features = useQuery({ queryKey: ["features"], queryFn: api.features, staleTime: Infinity });
  const smallFile = useRef(0);
  smallFile.current = features.data?.small_file ?? 0;
  /** Uploads that gave up, kept so they can resume from where they stopped. */
  const failed = useRef(new Map<number, Job>());
  /** Unfinished uploads found on the server, waiting for their file to be chosen again. */
  const leftovers = useRef(new Map<number, Leftover>());
  const nextId = useRef(1);
  /** Asked one at a time, oldest first. */
  const [prompts, setPrompts] = useState<Prompt[]>([]);

  const vault = useQuery({ queryKey: ["vault"], queryFn: api.vault, staleTime: Infinity });
  const unlocked = vault.data?.unlocked === true;
  // Every device shares one upload line on the server, and only its front is
  // sent. This tab reports its own rows there and shows everyone else's.
  const [line, setLine] = useState<Line>(EMPTY_LINE);
  const lineRef = useRef<Line>(EMPTY_LINE);
  /** This tab's files that are passed over until resumed, by key. */
  const pausedRef = useRef<Set<string>>(new Set());
  const itemsRef = useRef(items);
  itemsRef.current = items;
  /** Each row as the server last heard it, to send only what changed. */
  const reported = useRef(new Map<number, Item>());
  /** Other tabs' uploads to ask them to stop. */
  const cancels = useRef(new Set<string>());
  /** Other tabs' finished rows dismissed here. */
  const hidden = useRef(new Set<string>());
  /** What other tabs had already moved when first seen, so the overall speed counts only what moved since. */
  const firstMoved = useRef(new Map<string, number>());
  const syncing = useRef({ epoch: null as string | null, since: 0, busy: false, again: false });
  /** Downloads the server is doing from links, from every device. */
  const [imports, setImports] = useState<LinkImport[]>([]);
  const [torrents, setTorrents] = useState(false);
  const [known, setKnown] = useState(false);
  /** The download whose dialog is open: how it gets to Telegram, or a new link for it. */
  const [linkDialog, setLinkDialog] = useState<{ id: string; kind: "mode" | "relink" } | null>(null);
  const importsRef = useRef(imports);
  importsRef.current = imports;
  /** Each download's status when last seen, to refresh its folder once it's stored. */
  const importStatus = useRef(new Map<string, LinkImport["status"]>());
  /** What each had downloaded when first seen, so the overall speed counts only what moved since. */
  const importMoved = useRef(new Map<string, number>());
  const pumpRef = useRef(() => {});
  const cancelRef = useRef((_id: number) => {});
  const [syncWanted, setSyncWanted] = useState(0);
  const requestSync = useCallback(() => setSyncWanted((n) => n + 1), []);

  const patch = useCallback((id: number, change: Partial<Item>) => {
    setItems((list) => list.map((item) => (item.id === id ? { ...item, ...change } : item)));
  }, []);

  /** The same file was started again and the server resumed it: its own row takes over. */
  const claim = useCallback((upload: string) => {
    for (const [id, left] of leftovers.current) {
      if (left.upload !== upload) continue;
      leftovers.current.delete(id);
      setItems((list) => list.filter((item) => item.id !== id));
    }
  }, []);

  /** One attempt: sends the file from `offset`, watching the server while it does. */
  const send = useCallback(
    (job: Job, file: File, upload: string, offset: number, signal: AbortSignal): Promise<UploadStatus> => {
      const { id, batch } = job;
      let sent = offset;
      let over = false;
      let lastPatch = 0;
      const progress = () => {
        const bytes = Math.max(sent, job.stored);
        return { moved: Math.max(0, bytes - (job.base ?? 0)), speed: average(job.run, bytes) };
      };

      job.stored = offset;
      patch(id, { status: "uploading", sent, stored: offset, note: undefined, until: undefined, ...progress() });
      const xhr = sendUpload(batch.drive, upload, offset, file.slice(offset), (loaded) => {
        sent = offset + loaded;
        const now = Date.now();
        if (now - lastPatch < 250 && sent < file.size) return;
        lastPatch = now;
        patch(id, { sent, status: sent >= file.size ? "finishing" : "uploading", ...progress() });
      });
      // The browser only knows what it has sent; the server knows what is safe in
      // Telegram, and whether it is waiting out a Telegram hiccup.
      const poll = setInterval(() => {
        void api.uploadStatus(batch.drive, upload).then(
          (status) => {
            if (over || status.done) return;
            job.stored = Math.max(job.stored, status.stored);
            patch(id, {
              stored: job.stored,
              wait: status.wait ? { ...status.wait, until: Date.now() + status.wait.retry_in * 1000 } : undefined,
              ...progress(),
            });
          },
          () => undefined,
        );
      }, POLL_MS);
      const abort = () => xhr.abort();
      signal.addEventListener("abort", abort);
      return xhr.promise.finally(() => {
        over = true;
        clearInterval(poll);
        signal.removeEventListener("abort", abort);
        patch(id, { wait: undefined });
      });
    },
    [patch],
  );

  /** Uploads the job, resuming from what the server has after anything that can pass. */
  const run = useCallback(
    async (job: Job, signal: AbortSignal): Promise<Entry | null> => {
      const { id, batch, file } = job;
      let failures = 0;
      let progress = job.stored;
      for (;;) {
        if (signal.aborted) throw cancelled();
        try {
          const parent = await folderFor(batch, job.dirs);
          if (!file) return null;
          let offset = 0;
          if (job.upload) {
            const status = await api.uploadStatus(batch.drive, job.upload);
            if (status.done) return status.entry;
            offset = status.stored;
          } else {
            const started = await api.startUpload(batch.drive, parent, file.name, file.size, file.lastModified);
            job.upload = started.id;
            patch(id, { upload: started.id });
            offset = started.stored;
            if (offset > 0) claim(started.id);
          }
          job.base ??= offset;
          job.run ??= { at: Date.now(), from: offset };
          if (signal.aborted) throw cancelled();
          const result = await send(job, file, job.upload, offset, signal);
          if (result.done) return result.entry;
          throw new ApiError(0, "The connection was lost."); // the body was cut short: resume
        } catch (e) {
          if (signal.aborted || (e instanceof ApiError && e.status === -1)) throw cancelled();
          if (!(e instanceof ApiError)) throw e;
          let why: string;
          if (e.status === 404 && job.upload) {
            // Expired after an hour untouched, or the server restarted.
            job.upload = undefined;
            job.stored = 0;
            job.base = job.run = undefined;
            patch(id, { upload: undefined });
            why = "The server no longer has the part already sent, so it starts again.";
          } else if (retryable(e) || (e.status === 409 && job.upload)) {
            why = whatWentWrong(e);
          } else {
            throw e;
          }
          if (job.stored > progress) {
            failures = 0; // it got further, so this is a new problem
            progress = job.stored;
          }
          failures += 1;
          if (failures > MAX_RETRIES) throw e;
          if (!navigator.onLine) {
            failures -= 1; // waiting for the network doesn't use up tries
            patch(id, { status: "offline" });
            await untilOnline(signal);
            continue;
          }
          const delay = Math.min(30_000, 1000 * 2 ** failures);
          patch(id, { status: "retrying", note: why, until: Date.now() + delay });
          await sleep(delay, signal);
        }
      }
    },
    [claim, patch, send],
  );

  /** Whether the job may start now. A big file goes alone: nothing of this
   * tab's may be running, and everything ahead of it in the shared line, on
   * every device, must be finished. Small files (packed on the server, so
   * they wait on its disk rather than on Telegram) go a few at a time, with
   * other small ones only. */
  const mayStart = useCallback((job: Job) => {
    const mine = [...running.current.values()].map((r) => r.job);
    if (!job.file) return mine.length < SMALL_AT_ONCE; // an empty folder holds nobody up
    const limit = smallFile.current;
    const small = (size: number) => limit > 0 && size <= limit;
    const isSmall = small(job.file.size);
    if (!isSmall && mine.length > 0) return false;
    if (isSmall && (mine.length >= SMALL_AT_ONCE || mine.some((j) => j.file && !small(j.file.size)))) return false;
    const key = keyOf(job.id);
    if (pausedRef.current.has(key)) return false;
    let going = mine.length;
    for (const k of lineRef.current.order) {
      if (k === key) return going < (isSmall ? SMALL_AT_ONCE : 1);
      const other = lineRef.current.others.get(k);
      if (!other || other.paused || !ACTIVE.includes(other.status)) continue;
      if (!isSmall || !small(other.size)) return false;
      going += 1;
    }
    return false; // the server hasn't heard of it yet
  }, []);

  const start = useCallback((job: Job) => {
    const { id, batch, dirs, file } = job;
    const stop = new AbortController();
    running.current.set(id, { job, abort: () => stop.abort() });

    run(job, stop.signal)
      .then(
        (entry) => {
          refreshSoon(queryClient, batch.drive);
          if (!entry || !file) {
            setItems((list) => list.filter((item) => item.id !== id)); // an empty folder that needed a retry
            return;
          }
          patch(id, {
            status: "done",
            sent: file.size,
            stored: file.size,
            moved: file.size - (job.base ?? 0),
            speed: average(job.run, file.size),
          });
          // Made from the local copy, alongside the next upload rather than before it.
          void sendDetails(batch.drive, entry, file).then(({ thumb, info }) => {
            if (thumb) refreshSoon(queryClient, batch.drive);
            if (info) queryClient.setQueryData(infoKey(batch.drive, entry.id), info);
          });
          // A video's preview sheets, all of them, from the same local copy; one video at a time.
          void sendSheets(batch.drive, entry.id, file).then((info) => {
            if (!info) return;
            refreshSoon(queryClient, batch.drive);
            queryClient.setQueryData(infoKey(batch.drive, entry.id), info);
          });
        },
        (e: unknown) => {
          const error = e instanceof Error ? e.message : "Upload failed.";
          const quiet = { note: undefined, until: undefined, wait: undefined, speed: null };
          if (e instanceof ApiError && e.status === -1) {
            patch(id, { status: "cancelled", ...quiet });
            if (job.upload) void api.cancelUpload(batch.drive, job.upload).catch(() => undefined);
            return;
          }
          failed.current.set(id, job);
          if (!file) {
            // Empty folders have no row of their own until something goes wrong.
            const name = dirs.join("/");
            const row: Item = { id, name, drive: batch.drive, size: 0, sent: 0, stored: 0, moved: 0, speed: null, status: "error", error };
            setItems((list) => (list.some((item) => item.id === id) ? list : [...list, row]));
            patch(id, { status: "error", error });
          } else patch(id, { status: "error", error, ...quiet });
        },
      )
      .finally(() => {
        running.current.delete(id);
        pumpRef.current();
        requestSync(); // let the next device know
      });
  }, [patch, queryClient, requestSync, run]);
  // Big files one at a time, across every device: the server already sends
  // several chunks of one at once, within the bot's limits. Small files go a
  // few at a time, as each costs a round trip but no Telegram message of its own.
  const pump = useCallback(() => {
    for (;;) {
      const job = nextUp(queue.current, lineRef.current.order, pausedRef.current);
      if (!job || !mayStart(job)) return;
      queue.current = queue.current.filter((j) => j !== job);
      start(job);
    }
  }, [mayStart, start]);
  pumpRef.current = pump;

  /** Reports this tab's changed rows, takes in everyone else's, then starts the next file if it is this tab's turn. */
  const syncNow = useCallback(async (): Promise<void> => {
    const state = syncing.current;
    if (state.busy) {
      state.again = true;
      return;
    }
    state.busy = true;
    try {
      const mine = itemsRef.current.filter((item) => item.status !== "interrupted");
      const changed = mine.filter((item) => reported.current.get(item.id) !== item);
      const ids = new Set(mine.map((item) => item.id));
      const removed = [...reported.current.keys()].filter((id) => !ids.has(id));
      const cancel = [...cancels.current];
      const sentAll = reported.current.size === 0;
      const { epoch, since } = state;
      const r = await api.syncUploads({ client: CLIENT, items: changed, removed, cancel, epoch, since });
      for (const item of changed) reported.current.set(item.id, item);
      for (const id of removed) reported.current.delete(id);
      for (const key of cancel) cancels.current.delete(key);
      if (r.resend && !sentAll) {
        // The server restarted or gave up on this tab: tell it everything again.
        reported.current.clear();
        state.again = true;
      }
      state.epoch = r.epoch;
      state.since = r.rev;

      const others = new Map(lineRef.current.others);
      const stop: number[] = [];
      for (const u of r.items) {
        if (u.client === CLIENT) {
          if (u.cancel) stop.push(u.id);
          if (u.paused) pausedRef.current.add(u.key);
          else pausedRef.current.delete(u.key);
          continue;
        }
        if (!firstMoved.current.has(u.key)) firstMoved.current.set(u.key, u.moved);
        if (ACTIVE.includes(u.status)) hidden.current.delete(u.key); // retried: show it again
        others.set(u.key, u);
      }
      const order = r.order ?? lineRef.current.order;
      if (r.order) {
        const inLine = new Set(order);
        for (const key of others.keys()) {
          if (inLine.has(key)) continue;
          others.delete(key);
          firstMoved.current.delete(key);
        }
      }
      lineRef.current = { order, others };
      setLine(lineRef.current);
      const links = r.imports ?? [];
      for (const job of links) {
        const before = importStatus.current.get(job.id);
        if (job.status === "done" && before !== undefined && before !== "done") refreshSoon(queryClient, job.drive);
        importStatus.current.set(job.id, job.status);
        if (!importMoved.current.has(job.id)) importMoved.current.set(job.id, job.sent);
      }
      importsRef.current = links;
      setImports(links);
      setTorrents(r.torrents === true);
      setKnown(true);
      for (const id of stop) {
        const item = itemsRef.current.find((i) => i.id === id);
        if (item && ACTIVE.includes(item.status)) cancelRef.current(id);
      }
      pumpRef.current();
    } catch {
      // Tried again on the next tick.
    } finally {
      state.busy = false;
      if (state.again) {
        state.again = false;
        void syncNow();
      }
    }
  }, [queryClient]);

  useEffect(() => {
    if (!unlocked) {
      setPrompts([]); // they show file names
      lineRef.current = EMPTY_LINE;
      pausedRef.current.clear();
      setLine(EMPTY_LINE);
      setKnown(false);
      reported.current.clear();
      firstMoved.current.clear();
      setImports([]); // they show file names
      importStatus.current.clear();
      importMoved.current.clear();
      syncing.current.epoch = null;
      syncing.current.since = 0;
      return;
    }
    let stopped = false;
    let timer = 0;
    const tick = async () => {
      await syncNow();
      if (stopped) return;
      const going = (s: { status: string }) => ACTIVE.includes(s.status as Status);
      const mine = itemsRef.current.some(going);
      if (mine) noteActivity(); // even while it only waits for Telegram
      const busy =
        mine ||
        [...lineRef.current.others.values()].some(going) ||
        importsRef.current.some(going);
      timer = window.setTimeout(() => void tick(), busy ? SYNC_BUSY_MS : SYNC_IDLE_MS);
    };
    void tick();
    // Closing the tab lets whoever is next go now, not after the server gives up on it.
    const leave = () => void api.leaveUploads(CLIENT);
    window.addEventListener("pagehide", leave);
    return () => {
      stopped = true;
      clearTimeout(timer);
      window.removeEventListener("pagehide", leave);
    };
  }, [unlocked, syncNow]);

  useEffect(() => {
    if (syncWanted > 0 && unlocked) void syncNow();
  }, [syncWanted, unlocked, syncNow]);

  /** Takes the finished rows off the list if nothing is going on: called when new ones start, which then get a list of their own. */
  const clearOld = useRef<() => void>(() => undefined);

  const add = useCallback(
    (drive: string, parent: string | null, files: Picked[], emptyFolders: string[][]) => {
      const batch: Batch = { drive, parent, folders: new Map() };
      const added: Item[] = [];
      const tops = new Set(files.map(({ dirs }) => dirs[0]));
      const group = files.length > 1 ? { id: nextId.current++, name: (tops.size === 1 && files[0].dirs[0]) || null } : undefined;
      for (const dirs of emptyFolders) {
        queue.current.push({ id: nextId.current++, batch, dirs, file: null, stored: 0 });
      }
      for (const { file, dirs } of files) {
        const id = nextId.current++;
        queue.current.push({ id, batch, dirs, file, stored: 0 });
        added.push({
          id,
          name: [...dirs, file.name].join("/"),
          drive,
          size: file.size,
          sent: 0,
          stored: 0,
          moved: 0,
          speed: null,
          status: "queued",
          group,
        });
      }
      if (added.length > 0) clearOld.current();
      setItems((list) => [...list, ...added]);
      if (added.length > 0) setJustStarted({ text: `Uploading ${added.length === 1 ? files[0].file.name : `${added.length.toLocaleString()} files`}` });
      requestSync(); // it starts once the server has it in line
    },
    [requestSync],
  );

  /** Queues the files, first asking whether to skip any that were uploaded before (the server would refuse them). */
  const enqueue = useCallback(
    (drive: string, parent: string | null, files: Picked[], emptyFolders: string[][] = []) => {
      if (files.length === 0) return add(drive, parent, files, emptyFolders);
      // Read before asking the server, so a file that finishes meanwhile is found in one or the other.
      const jobs = [...[...running.current.values()].map((r) => r.job), ...queue.current];
      const queued = new Set<string>();
      for (const { batch, dirs, file } of jobs) {
        if (file) queued.add(destination(batch.drive, batch.parent, { file, dirs }));
      }
      alreadyThere(drive, parent, files).then(
        (there) => {
          const stored = there.size;
          for (const picked of files) if (queued.has(destination(drive, parent, picked))) there.add(picked);
          if (there.size === 0) return add(drive, parent, files, emptyFolders);
          const prompt: Prompt = { id: nextId.current++, drive, parent, files, emptyFolders, there, queued: there.size > stored };
          setPrompts((list) => [...list, prompt]);
        },
        () => add(drive, parent, files, emptyFolders), // each upload finds out for itself
      );
    },
    [add],
  );

  function answer(prompt: Prompt, upload: boolean) {
    setPrompts((list) => list.filter((p) => p !== prompt));
    if (!upload) return;
    const rest = prompt.files.filter((picked) => !prompt.there.has(picked));
    if (rest.length > 0 || prompt.emptyFolders.length > 0) add(prompt.drive, prompt.parent, rest, prompt.emptyFolders);
  }

  /** Downloads the server has just started: shown at once, rather than at the next sync. Returns what was left out. */
  const started = useCallback(
    (r: { imports: LinkImport[]; skipped: string[] }) => {
      for (const job of r.imports) {
        importStatus.current.set(job.id, job.status);
        importMoved.current.set(job.id, 0);
      }
      if (r.imports.length > 0) clearOld.current();
      const added = new Set(r.imports.map((job) => job.id));
      setImports((list) => [...list.filter((job) => !added.has(job.id)), ...r.imports]);
      if (r.imports.length > 0) setJustStarted({ text: `Downloading ${r.imports.length === 1 ? r.imports[0].name : `${r.imports.length.toLocaleString()} links`} to your drive` });
      requestSync();
      return r.skipped;
    },
    [requestSync],
  );
  const importLinks = useCallback(
    async (drive: string, parent: string | null, text: string) => started(await api.importLinks(drive, parent, text)),
    [started],
  );
  const addTorrent = useCallback(
    async (drive: string, parent: string | null, file: File) => {
      started(await api.addTorrent(drive, parent, file));
    },
    [started],
  );

  const renameDrive = useCallback((from: string, to: string) => {
    setPrompts((list) => list.map((p) => (p.drive === from ? { ...p, drive: to } : p)));
    const jobs = [...queue.current, ...failed.current.values()];
    for (const r of running.current.values()) jobs.push(r.job);
    for (const { batch } of jobs) if (batch.drive === from) batch.drive = to;
    for (const left of leftovers.current.values()) if (left.drive === from) left.drive = to;
    setItems((list) => list.map((item) => (item.drive === from ? { ...item, drive: to } : item)));
  }, []);

  const adopt = useCallback((drive: string) => {
    return api.unfinishedUploads(drive).then(
      (found) => {
        // Read once the answer is in, so an upload started meanwhile isn't shown twice.
        const known = new Set<string>();
        const jobs = [...queue.current, ...failed.current.values()];
        for (const r of running.current.values()) jobs.push(r.job);
        for (const job of jobs) if (job.upload) known.add(job.upload);
        for (const u of lineRef.current.others.values()) if (u.upload) known.add(u.upload);
        for (const left of leftovers.current.values()) known.add(left.upload);
        const added: Item[] = [];
        for (const u of found) {
          if (u.active || known.has(u.id)) continue; // being sent, by this tab or another
          const id = nextId.current++;
          leftovers.current.set(id, {
            drive,
            upload: u.id,
            parent: u.path.length > 0 ? u.path[u.path.length - 1].id : null,
            name: u.name,
            size: u.size,
            stored: u.stored,
            modified: u.modified,
          });
          added.push({
            id,
            name: [...u.path.map((c) => c.name), u.name].join("/"),
            drive,
            size: u.size,
            sent: u.stored,
            stored: u.stored,
            moved: 0,
            speed: null,
            status: "interrupted",
          });
        }
        if (added.length > 0) setItems((list) => [...list, ...added]);
      },
      () => undefined,
    );
  }, []);

  function cancel(id: number) {
    const going = running.current.get(id);
    if (going) {
      going.abort();
      return;
    }
    const job = queue.current.find((j) => j.id === id);
    queue.current = queue.current.filter((j) => j.id !== id);
    // A queued retry or resumed upload already holds a place on the server.
    if (job?.upload) void api.cancelUpload(job.batch.drive, job.upload).catch(() => undefined);
    patch(id, { status: "cancelled" });
    requestSync();
  }
  cancelRef.current = cancel;

  /** Asks the tab sending it to stop. */
  function cancelOther(key: string) {
    cancels.current.add(key);
    requestSync();
  }

  /** A download from a link, done by the server. */
  function cancelImport(id: string) {
    void api.cancelImport(id).finally(requestSync);
  }

  function retryImport(id: string) {
    void api.retryImport(id).finally(requestSync);
  }

  function dismissImport(id: string) {
    setImports((list) => list.filter((job) => job.id !== id));
    void api.dismissImport(id).finally(requestSync);
  }

  function cancelAll() {
    for (const job of importsRef.current) if (ACTIVE.includes(job.status)) cancelImport(job.id);
    for (const job of [...queue.current]) cancel(job.id);
    for (const id of [...running.current.keys()]) cancel(id);
    for (const [key, u] of lineRef.current.others) if (ACTIVE.includes(u.status)) cancelOther(key);
  }

  function retry(id: number) {
    const job = failed.current.get(id);
    if (!job) return;
    failed.current.delete(id);
    job.run = undefined; // its average starts over, without the time it sat failed
    queue.current.push(job);
    patch(id, { status: "queued", error: undefined, speed: null });
    requestSync();
  }

  /** Picks up a leftover with its file, chosen again. Returns why not, if it isn't the same file. */
  function resume(id: number, file: File): string | null {
    const left = leftovers.current.get(id);
    if (!left) return null;
    if (file.name !== left.name || file.size !== left.size) {
      return `That's not the same file. Choose ${left.name} (${formatSize(left.size)}).`;
    }
    if (left.modified !== null && file.lastModified !== left.modified) {
      return "That file has changed since the upload started. Discard this one and upload it again.";
    }
    leftovers.current.delete(id);
    const batch: Batch = { drive: left.drive, parent: left.parent, folders: new Map() };
    queue.current.push({ id, batch, dirs: [], file, upload: left.upload, stored: left.stored });
    patch(id, { status: "queued", error: undefined, upload: left.upload });
    requestSync();
    return null;
  }

  /** A failed or interrupted upload still holds its name on the server until discarded. */
  function discard(id: number) {
    const job = failed.current.get(id);
    failed.current.delete(id);
    if (job?.upload) void api.cancelUpload(job.batch.drive, job.upload).catch(() => undefined);
    const left = leftovers.current.get(id);
    leftovers.current.delete(id);
    if (left) void api.cancelUpload(left.drive, left.upload).catch(() => undefined);
    setItems((list) => list.filter((item) => item.id !== id));
  }

  /** Another tab's row: gone from here only. */
  function hideOther(key: string) {
    hidden.current.add(key);
    setLine({ ...lineRef.current });
  }

  function clearFinished() {
    const over = rows.filter(finished);
    const kept = rows.filter((row) => !finished(row));
    const moved = (list: UploadRow[]) => list.reduce((sum, row) => sum + row.item.moved, 0);
    const mine = new Set(over.filter((row) => !row.other && !row.item.link).map((row) => row.item.id));
    for (const row of over) {
      if (row.item.link) dismissImport(row.item.link.id);
      else if (row.other) hidden.current.add(row.key);
    }
    setItems((list) => list.filter((item) => !mine.has(item.id)));
    setLine({ ...lineRef.current });
    // While something goes on, what those moved still counts for the speed; else the count starts over.
    setClock((c) => (busy ? { ...c, moved: c.moved + moved(over) } : { spent: 0, since: null, moved: -moved(kept) }));
  }

  // Rows in line order: this tab's, and other tabs' (on this device or others).
  const rows: UploadRow[] = [];
  const placed = new Set<number>();
  const byId = new Map(items.map((item) => [item.id, item]));
  for (const key of line.order) {
    const u = line.others.get(key);
    if (u) {
      const item = fromLine(u, firstMoved.current.get(key) ?? 0);
      if (!hidden.current.has(key)) rows.push({ key, task: `upload:${key}`, item, other: true });
      continue;
    }
    const item = key.startsWith(`${CLIENT}:`) ? byId.get(Number(key.slice(CLIENT.length + 1))) : undefined;
    if (item) {
      rows.push({ key, task: `upload:${key}`, item: pausedRef.current.has(key) ? { ...item, paused: true } : item, other: false });
      placed.add(item.id);
    }
  }
  for (const item of items) if (!placed.has(item.id)) rows.push({ key: keyOf(item.id), task: `upload:${keyOf(item.id)}`, item, other: false });
  for (const job of imports) {
    rows.push({
      key: `link:${job.id}`,
      task: `${job.kind === "torrent" ? "torrent" : "import"}:${job.id}`,
      item: fromImport(job, importMoved.current.get(job.id) ?? 0),
      other: false,
    });
  }
  const finished = (row: UploadRow) => row.item.status === "done" || row.item.status === "cancelled";
  rows.sort((a, b) => Number(finished(a)) - Number(finished(b)));
  const shown = rows.map((row) => row.item);

  const sending = items.some((item) => ACTIVE.includes(item.status));
  const busy = shown.some((item) => ACTIVE.includes(item.status));
  clearOld.current = () => {
    if (!busy) clearFinished();
  };

  useEffect(() => {
    const now = Date.now();
    setClock((c) => {
      if (busy) return c.since === null ? { ...c, since: now } : c;
      return c.since === null ? c : { ...c, spent: c.spent + now - c.since, since: null };
    });
  }, [busy]);

  // Only this tab has its files: closing it stops them.
  useEffect(() => {
    if (!sending) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [sending]);

  // A hidden tab may be frozen by the browser (Chromium lets it run only 5
  // seconds a minute), and the next file then waits for it. One holding a lock
  // isn't. Shared, so every tab uploading holds it. Only on https and localhost.
  useEffect(() => {
    if (!sending || !navigator.locks) return;
    const over = new AbortController();
    const held = new Promise<void>((resolve) => over.signal.addEventListener("abort", () => resolve()));
    navigator.locks.request("tgdrive.uploading", { mode: "shared", signal: over.signal }, () => held).catch(() => undefined);
    return () => over.abort();
  }, [sending]);

  // In the tab's title too, for when another tab is in front. Rounded down: 100% is all of it.
  const uploaded = busy ? Math.floor(percentOf(tally(shown).stored, tally(shown).total)) : null;
  useEffect(() => {
    if (uploaded === null) return;
    document.title = `${uploaded}% uploaded · ${PAGE_TITLE}`;
    return () => {
      document.title = PAGE_TITLE;
    };
  }, [uploaded]);

  const linkOf = (row: UploadRow) => row.item.link?.id;
  const list: UploadList = {
    rows,
    known,
    clock,
    started: justStarted?.text ?? null,
    dismissStarted: () => setJustStarted(null),
    cancel(row) {
      const link = linkOf(row);
      if (link) cancelImport(link);
      else if (row.other) cancelOther(row.key);
      else cancel(row.item.id);
    },
    retry(row) {
      const link = linkOf(row);
      if (link) retryImport(link);
      else retry(row.item.id);
    },
    resume: (row, file) => resume(row.item.id, file),
    discard(row) {
      const link = linkOf(row);
      if (link) dismissImport(link);
      else if (row.other) hideOther(row.key);
      else discard(row.item.id);
    },
    openLink(row, kind) {
      const link = linkOf(row);
      if (link) setLinkDialog({ id: link, kind });
    },
    cancelAll,
    clearFinished,
    sync: requestSync,
  };

  const value = useMemo(
    () => ({ enqueue, renameDrive, adopt, importLinks, addTorrent, torrents }),
    [enqueue, renameDrive, adopt, importLinks, addTorrent, torrents],
  );

  return (
    <Context.Provider value={value}>
      <ListContext.Provider value={list}>{children}</ListContext.Provider>
      {(() => {
        // Read from the latest sync, so what it says the server chose stays current while it's open.
        const job = linkDialog && imports.find((j) => j.id === linkDialog.id);
        if (!linkDialog || !job) return null;
        const done = () => {
          setLinkDialog(null);
          requestSync();
        };
        return linkDialog.kind === "mode" ? (
          <ModeDialog job={job} onClose={done} />
        ) : (
          <RelinkDialog job={job} onClose={done} />
        );
      })()}
      {prompts.length > 0 && (
        <SkipDialog
          key={prompts[0].id}
          prompt={prompts[0]}
          onCancel={() => answer(prompts[0], false)}
          onSkip={() => answer(prompts[0], true)}
        />
      )}
    </Context.Provider>
  );
}

/** How many of the files to skip are named in the dialog. */
const NAMED = 100;

/** Asks whether to go on without the files the drive already has. */
function SkipDialog({
  prompt,
  onCancel,
  onSkip,
}: {
  prompt: Prompt;
  onCancel: () => void;
  onSkip: () => void;
}) {
  const { files, there, emptyFolders } = prompt;
  const skipped = there.size;
  const rest = files.length - skipped;
  const all = rest === 0;
  // Empty folders are still made when every file is skipped.
  const nothing = all && emptyFolders.length === 0;
  const one = skipped === 1;
  const names = [...there].slice(0, NAMED).map(({ file, dirs }) => [...dirs, file.name].join("/"));

  const state = prompt.queued ? "already uploaded or in the queue" : "already uploaded";
  let title: string;
  if (all) title = one ? `This file is ${state}` : `All ${skipped} files are ${state}`;
  else title = `${skipped} of ${files.length} files ${one ? "is" : "are"} ${state}`;

  return (
    <Dialog title={title} onClose={onCancel}>
      <p className="text-sm text-muted">
        {one ? "A file" : "Files"} with the same name and size {one ? "is" : "are"} already in the same place
        {prompt.queued ? ", or on the way there." : "."}
        {!all && ` Skip ${one ? "it" : "them"} and upload the other ${rest === 1 ? "file" : `${rest} files`}?`}
      </p>
      <ul className="mt-4 max-h-[min(12rem,30dvh)] overflow-y-auto rounded-lg border border-line px-3 py-2 text-[13px]">
        {names.map((name) => (
          <li key={name} className="truncate py-0.5">
            {name}
          </li>
        ))}
        {skipped > NAMED && <li className="py-0.5 text-muted">and {skipped - NAMED} more</li>}
      </ul>
      <DialogActions>
        {!nothing && <Button onClick={onCancel}>Cancel</Button>}
        <Button variant="primary" data-autofocus onClick={onSkip}>
          {nothing ? "OK" : all ? "Make empty folders" : `Skip ${one ? "it" : skipped} and upload ${rest}`}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

/** Another tab's row, as this one shows it. `moved` counts only what moved since it was first seen. */
function fromLine(u: QueuedUpload, movedBefore: number): Item {
  return {
    id: u.id,
    name: u.name,
    size: u.size,
    sent: u.sent,
    stored: u.stored,
    moved: Math.max(0, u.moved - movedBefore),
    speed: u.speed,
    status: u.status,
    note: u.note ?? undefined,
    until: u.until ?? undefined,
    wait: u.wait ?? undefined,
    error: u.error ?? undefined,
    upload: u.upload ?? undefined,
    paused: u.paused,
  };
}

/** A download from a link as a row. Until the site says how big it is, its size is what has come so far. */
function fromImport(job: LinkImport, movedBefore: number): Item {
  return {
    id: 0,
    name: job.name,
    drive: job.drive,
    size: job.size ?? job.sent,
    sent: job.sent,
    stored: job.stored,
    moved: Math.max(0, job.sent - movedBefore),
    speed: job.speed,
    status: job.status,
    note: job.note ?? undefined,
    until: job.until ?? undefined,
    wait: job.wait ? { ...job.wait, retry_in: 0 } : undefined,
    error: job.error ?? undefined,
    paused: job.paused,
    link: {
      id: job.id,
      url: job.url,
      sized: job.size !== null,
      torrent: job.kind === "torrent",
      using: job.using ?? null,
      onDisk: job.on_disk ?? 0,
      completeOnDisk: job.complete_on_disk ?? false,
      linkError: job.link_error ?? null,
    },
  };
}

export const percentOf = (bytes: number, total: number) => (total > 0 ? Math.min(100, (bytes / total) * 100) : 100);

/** How far the whole lot has got: everything uploaded or still going; not what was
 * cancelled, failed or is waiting for its file. */
export function tally(items: Item[]) {
  const counted = items.filter((item) => item.status === "done" || ACTIVE.includes(item.status));
  const sum = (bytes: (item: Item) => number) => counted.reduce((n, item) => n + bytes(item), 0);
  return {
    count: counted.length,
    done: counted.filter((item) => item.status === "done").length,
    total: sum((item) => item.size),
    sent: sum((item) => (item.status === "done" ? item.size : item.sent)),
    stored: sum((item) => (item.status === "done" ? item.size : item.stored)),
  };
}
