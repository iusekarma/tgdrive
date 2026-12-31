import { useQueries, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import {
  BookImage, BookOpen, Check, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, GalleryThumbnails, Download, File as FileIcon, FileArchive, FileText, Film, Folder, Image as ImageIcon, Images, Info, List,
  Lock, Maximize, Minimize, Music, Play, RectangleVertical, Rows2, Scaling, ScanSearch, Star, StretchHorizontal, Trash2, X, type LucideIcon,
} from "lucide-react";
import {
  useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState,
  type KeyboardEvent, type PointerEvent, type ReactNode, type RefObject,
} from "react";

import { api, type Crumb, type Entry, type FileInfo, type SongInfo } from "../api";
import { infoKey, seconds, useFileInfo, useLearn } from "../fileinfo";
import { formatDate, formatSize, isConvertedImage, isTransportStream, previewKind } from "../format";
import { highlightCode } from "../highlight";
import { useSavedFlag } from "../saved";
import { canSheet, checkOldFormat, frameAt, makeStoredSheets, sheetLevels } from "../sheets";
import { frameTime } from "../frames";
import { cachedThumbnail, hasThumbnail, loadThumbnail, useThumbnailVersion, sendFrame, sendPdfPage, sendPicture } from "../thumbs";
import { byName, junk, listZip, pageType, readZipEntry, zipEntryStart, type ZipEntry } from "../zip";
import { dropWarmVideo, warmVideo } from "../player/bytes";
import { sidecarTag } from "../player/subtitles";
import { EntryDetails, KindIcon } from "./details";
import { fade, useIdle } from "./idle";
import { ImageView } from "./ImageView";
import { Loading } from "./loading";
import { Menu, MenuDivider, MenuHeading, MenuItem } from "./menu";
import { VideoPlayer, type SubtitleFile } from "./player";

const DARK_BUTTON = "inline-flex rounded-lg p-2 text-white/75 hover:bg-white/10 hover:text-white";
const INFO_KEY = "tgdrive.viewerInfo";
const STRIP_HIDDEN_KEY = "tgdrive.viewerStripHidden";
const STRIP_COLLAPSED_KEY = "tgdrive.viewerStripCollapsed";

/** Reads a response body, reporting the bytes read so far (at most once a frame). */
async function readWithProgress(res: Response, onProgress: (loaded: number) => void, type?: string): Promise<Blob> {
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

function fetchAhead(url: string) {
  if (ahead?.url === url) return;
  dropAhead();
  ahead = new WholeFetch(url);
}

function dropAhead() {
  ahead?.abort();
  ahead = null;
}

/** Fetches the file whole, so how much has arrived can be shown, and hands back an object URL. */
function useLoadedFile(url: string, enabled: boolean, type?: string) {
  const [loaded, setLoaded] = useState(0);
  const [blob, setBlob] = useState<Blob | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!enabled) return;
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
    };
    sync();
    const unsubscribe = download.subscribe(sync);
    return () => {
      unsubscribe();
      download.abort();
    };
  }, [url, enabled, type]);
  const src = useObjectUrl(blob);
  return { src, blob, loaded, failed };
}

function Unplayable({ what }: { what: string }) {
  return (
    <p className="max-w-sm px-6 text-center text-sm text-white/75">
      Your browser can't show this {what}. Download it to open it in another app.
    </p>
  );
}

// --- text ------------------------------------------------------------------

const TEXT_PREVIEW_LIMIT = 512 * 1024;

function TextPreview({ url, name, size }: { url: string; name: string; size: number }) {
  const [text, setText] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState(0);

  useEffect(() => {
    if (size === 0) {
      setText("");
      return;
    }
    const controller = new AbortController();
    // A range request, so a huge log file doesn't get pulled in whole.
    fetch(url, { headers: { Range: `bytes=0-${TEXT_PREVIEW_LIMIT - 1}` }, signal: controller.signal })
      .then((res) => {
        if (!res.ok) throw new Error(String(res.status));
        return readWithProgress(res, setLoaded).then((b) => b.text());
      })
      .then(setText)
      .catch((e: unknown) => {
        if (!(e instanceof DOMException && e.name === "AbortError")) setFailed(true);
      });
    return () => controller.abort();
  }, [url, size]);

  if (failed) return <p className="text-sm text-white/75">This file couldn't be loaded. Try downloading it instead.</p>;
  if (text === null) return <Loading loaded={loaded} total={Math.min(size, TEXT_PREVIEW_LIMIT)} />;
  return <TextBody name={name} text={text} cut={size > TEXT_PREVIEW_LIMIT} />;
}

/** Text as read, its code coloured. `cut`: only the first TEXT_PREVIEW_LIMIT of it is here. */
function TextBody({ name, text, cut }: { name: string; text: string; cut: boolean }) {
  const [html, setHtml] = useState<string | null>(null);

  // Code is coloured once it's in; until then (or if that fails) it shows plain.
  useEffect(() => {
    setHtml(null);
    if (!text) return;
    let live = true;
    highlightCode(name, text)
      .then((h) => live && setHtml(h))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [name, text]);

  if (text === "") return <p className="text-sm text-white/75">This file is empty.</p>;
  return (
    <div className="flex h-full w-full flex-col">
      {html !== null ? (
        <pre
          className="min-h-0 flex-1 overflow-auto bg-paper p-4 text-sm leading-relaxed text-ink"
          // highlight.js escapes the file's text; only its own spans are markup.
          dangerouslySetInnerHTML={{ __html: html }}
        />
      ) : (
        <pre className="min-h-0 flex-1 overflow-auto bg-paper p-4 text-sm leading-relaxed text-ink">{text}</pre>
      )}
      {cut && (
        <p className="bg-paper px-4 py-2 text-sm text-muted">Showing the first 512 KB. Download the file to see the rest.</p>
      )}
    </div>
  );
}

// --- video -----------------------------------------------------------------

/** Once a video has played for this many seconds, its preview sheets get their finer levels... */
const SHEETS_AFTER = 8;
/** ...if this many more are here already: they are read from Telegram too, and playing comes first. */
const SHEETS_SPARE = 10;

/** Whether what follows the playhead is here, for `seconds` or to the end. */
function hasAhead(video: HTMLVideoElement, seconds: number): boolean {
  const { buffered, currentTime, duration } = video;
  const until = Math.min(currentTime + seconds, duration - 0.5);
  for (let i = 0; i < buffered.length; i++) {
    if (buffered.start(i) <= currentTime + 0.1 && buffered.end(i) >= until) return true;
  }
  return false;
}

/** A video opened without a thumbnail gets one from this player, once it is
 * frameTime() in: a second player would download the file again beside it.
 * Its seek bar shows frames from its preview sheets; once it has played a
 * while, the levels a run over many videos left out are made, so only
 * videos people watch pay for the finest. */
function VideoPreview({
  drive,
  entry,
  url,
  from,
  subtitles,
  learn,
}: {
  drive: string;
  entry: Entry;
  url: string;
  from?: number;
  subtitles: SubtitleFile[];
  learn: (info: FileInfo) => void;
}) {
  const queryClient = useQueryClient();
  const captured = useRef(entry.thumb);
  const playedFrom = useRef<number | null>(null);
  const saved = (sent: boolean) => {
    if (sent) void queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
  };
  const info = useFileInfo(drive, entry);
  const sheets = info.data?.sheets && info.data.sheets.levels > 0 ? info.data.sheets : undefined;
  const known = useRef(sheets);
  known.current = sheets;
  const [started, setStarted] = useState(false);
  useEffect(() => {
    if (!started || !info.isSuccess || !canSheet(entry) || entry.sheet_failed) return;
    const run = new AbortController();
    const have = known.current;
    if (have && have.levels >= sheetLevels(have.base, have.span)) return;
    void (async () => {
      if ((await checkOldFormat(drive, entry)) || run.signal.aborted) return;
      // Made by the server if it can, which carries on when the video is closed.
      await makeStoredSheets(drive, entry, {
        known: have,
        keep: true,
        signal: run.signal,
        onLevel: (next) => {
          queryClient.setQueryData(infoKey(drive, entry.id), next);
          if (!entry.sheet) void queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
        },
      });
    })();
    return () => run.abort();
    // Once per video opened: each level made updates the details, which mustn't start it again.
  }, [started, info.isSuccess, drive, entry.id]);
  return (
    <VideoPlayer
      source={{ url, size: entry.size }}
      name={entry.name}
      from={from}
      subtitles={subtitles}
      focus
      frameAt={sheets ? (time) => frameAt(drive, entry.id, sheets, time / sheets.span) : undefined}
      onLoadedMetadata={(video) => {
        learn({
          width: video.videoWidth || undefined,
          height: video.videoHeight || undefined,
          duration: seconds(video.duration),
        });
      }}
      onTimeUpdate={(video) => {
        const now = video.currentTime;
        // Counted from where it started, or went back to.
        if (playedFrom.current === null || now < playedFrom.current) playedFrom.current = now;
        const played = now - playedFrom.current >= SHEETS_AFTER || now >= video.duration - 0.5;
        if (!started && played && hasAhead(video, SHEETS_SPARE)) setStarted(true);
        if (captured.current || now < frameTime(video.duration)) return;
        captured.current = true;
        void sendFrame(drive, entry.id, video).then(saved);
      }}
    />
  );
}

// --- zip -------------------------------------------------------------------

interface ZipFolder {
  dirs: Set<string>;
  files: ZipEntry[];
}

const parentOf = (path: string) => path.slice(0, Math.max(0, path.lastIndexOf("/")));
const baseName = (path: string) => path.slice(path.lastIndexOf("/") + 1);

/** Folders by path ("" is the top), including ones only implied by a file's path. */
function buildTree(entries: ZipEntry[]): Map<string, ZipFolder> {
  const tree = new Map<string, ZipFolder>();
  const folder = (path: string): ZipFolder => {
    let f = tree.get(path);
    if (!f) {
      f = { dirs: new Set(), files: [] };
      tree.set(path, f);
      if (path) folder(parentOf(path)).dirs.add(path);
    }
    return f;
  };
  folder("");
  for (const e of entries) {
    if (!e.path) continue;
    if (e.dir) folder(e.path);
    else folder(parentOf(e.path)).files.push(e);
  }
  return tree;
}

const isZipVideo = (e: ZipEntry) => !pageType(e.path) && previewKind(baseName(e.path), e.size) === "video";

/** What the reader steps through, in name order: page images, and videos too if asked. */
function readable(entries: ZipEntry[], videos: boolean): ZipEntry[] {
  return entries
    .filter((e) => !e.dir && !junk(e.path) && (pageType(e.path) || (videos && isZipVideo(e))))
    .sort((a, b) => byName(a.path, b.path));
}

/** Rows drawn at once; a folder with more says so rather than freezing the tab. */
const ZIP_ROWS = 2000;

/** A row of the zip's list: a folder (its path) or a file. */
type ZipRow = { dir: string } | { file: ZipEntry };

function ArchivePreview({
  drive,
  entry,
  pager,
  idle,
}: {
  drive: string;
  entry: Entry;
  pager: RefObject<Pager | null>;
  idle: boolean;
}) {
  const url = api.fileUrl(drive, entry.id);
  const listing = useQuery({
    queryKey: ["zip", drive, entry.id],
    queryFn: ({ signal }) => listZip(url, entry.size, signal),
    staleTime: Infinity,
    retry: false,
  });
  const tree = useMemo(() => buildTree(listing.data ?? []), [listing.data]);
  const [here, setHere] = useState("");
  const folder = tree.get(here) ?? tree.get("")!;
  // Only this folder's pictures and videos, not those of the folders in it.
  const media = useMemo(() => readable(folder.files, true), [folder]);
  const mediaIndex = useMemo(() => new Map(media.map((e, i) => [e, i])), [media]);
  const dirs = useMemo(() => [...folder.dirs].sort(byName), [folder]);
  const items = useMemo(() => [...folder.files].sort((a, b) => byName(a.path, b.path)), [folder]);
  const rows: ZipRow[] = useMemo(
    () => [...dirs.map((dir) => ({ dir })), ...items.map((file) => ({ file }))].slice(0, ZIP_ROWS),
    [dirs, items],
  );
  const [gallery, setGallery] = useState(false);
  const [startAt, setStartAt] = useState<number | undefined>();
  /** A file of the zip opened on its own (text, a PDF, audio...). */
  const [opened, setOpened] = useState<ZipEntry | null>(null);
  /** The keyboard's highlighted row; none until an arrow is pressed. */
  const [cursor, setCursor] = useState(-1);
  const rowEls = useRef<(HTMLElement | null)[]>([]);

  useEffect(() => {
    if (cursor >= 0) rowEls.current[cursor]?.scrollIntoView({ block: "nearest" });
  }, [cursor]);

  /** Into a folder; `from`, the folder just left, stays highlighted on the way up. */
  function go(path: string, from?: string) {
    setHere(path);
    const back = from === undefined ? -1 : [...(tree.get(path)?.dirs ?? [])].sort(byName).indexOf(from);
    setCursor(back);
  }
  const open = (at?: number) => {
    setStartAt(at);
    setGallery(true);
  };
  function activate(row: ZipRow) {
    if ("dir" in row) return go(row.dir);
    const at = mediaIndex.get(row.file) ?? -1;
    if (at >= 0) open(at);
    else setOpened(row.file);
  }

  // Up and Down move the highlight, Enter opens it, Backspace goes back up
  // (or back to the list). Left and Right stay the viewer's, between files.
  const keys = useRef<(e: globalThis.KeyboardEvent) => void>(() => {});
  keys.current = (e) => {
    if (!listing.data || e.ctrlKey || e.metaKey || !e.target || typing(e.target)) return;
    if (gallery || opened) {
      if (e.key !== "Backspace") return;
      setGallery(false);
      setOpened(null);
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (e.altKey) {
        if (e.key === "ArrowDown" || !here) return;
        go(parentOf(here), here);
      } else if (rows.length > 0) {
        const by = e.key === "ArrowDown" ? 1 : -1;
        setCursor(cursor < 0 ? (by > 0 ? 0 : rows.length - 1) : Math.min(Math.max(cursor + by, 0), rows.length - 1));
      }
    } else if ((e.key === "Home" || e.key === "End") && rows.length > 0) {
      setCursor(e.key === "Home" ? 0 : rows.length - 1);
    } else if (e.key === "PageDown" || e.key === "PageUp") {
      if (rows.length === 0) return;
      setCursor(Math.min(Math.max((cursor < 0 ? 0 : cursor) + (e.key === "PageDown" ? 10 : -10), 0), rows.length - 1));
    } else if (e.key === "Enter" && cursor >= 0 && rows[cursor]) {
      activate(rows[cursor]);
    } else if (e.key === "Backspace" && here) {
      go(parentOf(here), here);
    } else return;
    e.preventDefault();
  };
  useEffect(() => {
    const listener = (e: globalThis.KeyboardEvent) => keys.current(e);
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);

  if (listing.isPending) return <Loading label="Reading the archive's index…" />;
  if (listing.error) return <p className="text-sm text-white/75">{listing.error.message}</p>;

  const toList = (
    <button
      type="button"
      onClick={() => {
        setGallery(false);
        setOpened(null);
      }}
      aria-label="Show files"
      title="Show files (Backspace)"
      className={DARK_BUTTON}
    >
      <List size={18} />
    </button>
  );
  if (opened) return <ZipFile drive={drive} archive={entry} item={opened} back={toList} />;

  const files = listing.data.filter((e) => !e.dir);
  if (gallery && media.length > 0) {
    return <ZipReader drive={drive} archive={entry} items={media} initial={startAt} pager={pager} idle={idle} extra={toList} />;
  }

  const total = files.reduce((sum, e) => sum + e.size, 0);
  const packed = files.reduce((sum, e) => sum + e.compressed, 0);
  const crumbs = here ? here.split("/") : [];
  const count = dirs.length + items.length;
  const rowClass = (i: number) =>
    `flex w-full items-center gap-3 px-4 py-2 text-left text-sm hover:bg-ink/5 ${i === cursor ? "!bg-accent/15" : ""}`;

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-paper text-ink">
      <div className="flex items-start gap-3 border-b border-line px-4 py-3">
        <div className="min-w-0 flex-1">
          <nav aria-label="Folder in archive" className="flex flex-wrap items-center gap-1 text-sm">
            <button type="button" className="rounded px-1 py-0.5 hover:bg-ink/5" onClick={() => go("")}>
              {entry.name}
            </button>
            {crumbs.map((name, i) => (
              <span key={i} className="flex items-center gap-1">
                <ChevronRight size={14} className="text-muted" aria-hidden="true" />
                <button
                  type="button"
                  className="rounded px-1 py-0.5 hover:bg-ink/5"
                  onClick={() => go(crumbs.slice(0, i + 1).join("/"))}
                >
                  {name}
                </button>
              </span>
            ))}
          </nav>
          <p className="mt-1 text-xs text-muted">
            {files.length.toLocaleString()} {files.length === 1 ? "file" : "files"}, {formatSize(total)} unpacked
            {total > 0 && ` (${formatSize(packed)} packed)`}
          </p>
        </div>
        {media.length > 0 && (
          <button
            type="button"
            onClick={() => open()}
            className="inline-flex shrink-0 items-center gap-2 rounded-md border border-line px-3 py-1.5 text-sm hover:bg-ink/5"
          >
            <Images size={16} aria-hidden="true" />
            View {media.length.toLocaleString()} {media.every((e) => !isZipVideo(e)) ? "images" : "items"}
          </button>
        )}
      </div>
      <ul className="min-h-0 flex-1 divide-y divide-line overflow-y-auto">
        {count === 0 && <li className="px-4 py-3 text-sm text-muted">This archive is empty.</li>}
        {rows.map((row, i) => {
          if ("dir" in row)
            return (
              <li key={row.dir}>
                <button
                  ref={(el) => {
                    rowEls.current[i] = el;
                  }}
                  type="button"
                  onClick={() => go(row.dir)}
                  className={rowClass(i)}
                >
                  <Folder size={18} className="shrink-0 fill-current text-muted" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate font-medium">{baseName(row.dir)}</span>
                </button>
              </li>
            );
          const e = row.file;
          const at = mediaIndex.get(e) ?? -1;
          const Icon = at >= 0 ? (isZipVideo(e) ? Film : ImageIcon) : KIND_ICONS[previewKind(baseName(e.path), e.size) ?? ""] ?? FileIcon;
          return (
            <li key={e.path}>
              <button
                ref={(el) => {
                  rowEls.current[i] = el;
                }}
                type="button"
                onClick={() => {
                  setCursor(i);
                  activate(row);
                }}
                className={rowClass(i)}
              >
                <Icon size={18} className="shrink-0 text-muted" aria-hidden="true" />
                <span className="min-w-0 flex-1 truncate">{baseName(e.path)}</span>
                {e.encrypted && <Lock size={14} className="shrink-0 text-muted" aria-label="Password protected" />}
                <span className="hidden w-28 shrink-0 text-right text-muted sm:block">
                  {e.modified !== null && formatDate(e.modified)}
                </span>
                <span className="w-20 shrink-0 text-right tabular-nums text-muted">{formatSize(e.size)}</span>
              </button>
            </li>
          );
        })}
        {count > ZIP_ROWS && (
          <li className="px-4 py-3 text-sm text-muted">
            And {(count - ZIP_ROWS).toLocaleString()} more. Download the archive to see everything.
          </li>
        )}
      </ul>
    </div>
  );
}

const KIND_ICONS: Partial<Record<string, LucideIcon>> = {
  image: ImageIcon,
  video: Film,
  audio: Music,
  text: FileText,
  pdf: FileText,
  archive: FileArchive,
  comic: FileArchive,
};

/** The type a file in a zip is given, so the browser shows it as that. */
const ZIP_FILE_TYPES: Record<string, string> = {
  pdf: "application/pdf",
  svg: "image/svg+xml",
  mp3: "audio/mpeg",
  m4a: "audio/mp4",
  aac: "audio/aac",
  flac: "audio/flac",
  ogg: "audio/ogg",
  opus: "audio/ogg",
  wav: "audio/wav",
};

/** One file of a zip opened on its own: text and code, a PDF, audio, an image
 * the reader doesn't take. Unpacked whole in the browser (one range request),
 * so it can also be saved from here. */
function ZipFile({ drive, archive, item, back }: { drive: string; archive: Entry; item: ZipEntry; back: ReactNode }) {
  const name = baseName(item.path);
  const kind = previewKind(name, item.size);
  const ext = name.slice(name.lastIndexOf(".") + 1).toLowerCase();
  const [loaded, setLoaded] = useState(0);
  const file = useQuery({
    queryKey: ["zipFile", drive, archive.id, item.path],
    queryFn: async ({ signal }) => {
      const blob = await readZipEntry(api.fileUrl(drive, archive.id), archive.size, item, ZIP_FILE_TYPES[ext] ?? "", signal, setLoaded);
      const text = kind === "text" ? await blob.slice(0, TEXT_PREVIEW_LIMIT).text() : null;
      return { blob, text };
    },
    staleTime: Infinity,
    gcTime: 0,   // unpacked files can be large: let them go once closed
    retry: false,
  });
  const src = useObjectUrl(file.data?.blob);

  let body: ReactNode;
  if (file.error) body = <Note>{file.error.message}</Note>;
  else if (!file.data || !src) body = <Loading loaded={loaded} total={item.compressed} />;
  else if (file.data.text !== null) body = <TextBody name={name} text={file.data.text} cut={item.size > TEXT_PREVIEW_LIMIT} />;
  else if (kind === "pdf") body = <iframe src={src} title={name} className="h-full w-full bg-white" />;
  else if (kind === "audio") body = <audio src={src} controls autoPlay className="w-[min(32rem,90%)]" />;
  else if (kind === "image") body = <ImageView key={src} src={src} alt={name} />;
  else body = <Unplayable what="file" />;

  return (
    <div className="flex h-full w-full flex-col">
      <div className="flex items-center gap-2 border-b border-white/10 bg-black/40 px-2 py-1.5 text-sm text-white/90">
        {back}
        <span className="min-w-0 flex-1 truncate" title={item.path}>
          {item.path}
        </span>
        {src && (
          <a href={src} download={name} aria-label="Download" title={`Download ${name}`} className={DARK_BUTTON}>
            <Download size={18} />
          </a>
        )}
      </div>
      <div className="flex min-h-0 flex-1 items-center justify-center">{body}</div>
    </div>
  );
}

// --- reading a zip: comics, and photos and videos in an archive ---------------

/** Pages read ahead, so turning is instant. */
const READ_AHEAD = 3;
/** In two-page view: the next two spreads. */
const SPREAD_AHEAD = 4;
/** In two-page view, whether the first page is paired too, rather than shown alone as a cover. */
const COVER_PAIRED_KEY = "tgdrive.coverPaired";
const PAGE_KEY = (id: string) => `tgdrive.page.${id}`;
const MODE_KEY = "tgdrive.readMode";
/** Deflated videos have to be unpacked whole; past this size only when asked. */
const AUTO_UNPACK = 256 * 1024 * 1024;

/** Turns a page (-1 or 1); false at either end, so the viewer moves on to the next file. */
type Pager = (dir: -1 | 1) => boolean;

type ReadMode = "pages" | "spread" | "scroll" | "strip";
const MODES: { mode: ReadMode; label: string; Icon: typeof RectangleVertical }[] = [
  { mode: "pages", label: "One page at a time", Icon: RectangleVertical },
  { mode: "spread", label: "Two pages side by side", Icon: BookOpen },
  { mode: "scroll", label: "Scroll down, with gaps", Icon: StretchHorizontal },
  { mode: "strip", label: "Scroll down, no gaps", Icon: Rows2 },
];

function useReadMode(): [ReadMode, (mode: ReadMode) => void] {
  const [mode, setMode] = useState<ReadMode>(() => {
    try {
      const saved = localStorage.getItem(MODE_KEY);
      return MODES.some((m) => m.mode === saved) ? (saved as ReadMode) : "pages";
    } catch {
      return "pages";
    }
  });
  function change(next: ReadMode) {
    setMode(next);
    try {
      localStorage.setItem(MODE_KEY, next);
    } catch {
      /* private mode: the choice just isn't remembered */
    }
  }
  return [mode, change];
}

/** How a page is sized on screen. */
type Fit = "page" | "width" | "height" | "fill" | "original";
const FITS: { fit: Fit; label: string; hint: string }[] = [
  { fit: "page", label: "Fit page", hint: "The whole page on screen" },
  { fit: "width", label: "Fit width", hint: "As wide as the screen" },
  { fit: "height", label: "Fit height", hint: "As tall as the screen" },
  { fit: "fill", label: "Fill page", hint: "Covers the screen, scroll for the rest" },
  { fit: "original", label: "Original size", hint: "One image pixel to a screen pixel" },
];
interface Sizing {
  fit: Fit;
  /** Percent of the screen's width (fit width), height (fit height), or both (fit page). */
  size: number;
  /** The fits in which a page is never wider than the image or video itself. */
  limits: Partial<Record<Fit, boolean>>;
}
/** Kept apart for turning pages and for scrolling, which want different sizes. */
type SizingGroup = "pages" | "scroll";
const SIZING_KEY = "tgdrive.pageSize";
const DEFAULT_SIZING: Record<SizingGroup, Sizing> = {
  pages: { fit: "page", size: 100, limits: {} },
  scroll: { fit: "width", size: 100, limits: {} },
};
const sized = (fit: Fit) => fit === "page" || fit === "width" || fit === "height";

function useSizing(group: SizingGroup): [Sizing, (next: Partial<Sizing>) => void] {
  const [all, setAll] = useState<Record<SizingGroup, Sizing>>(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(SIZING_KEY) ?? "{}") as Partial<Record<SizingGroup, Partial<Sizing>>>;
      const read = (g: SizingGroup): Sizing => {
        const s = { ...DEFAULT_SIZING[g], ...saved[g] };
        return {
          fit: FITS.some((f) => f.fit === s.fit) ? s.fit : DEFAULT_SIZING[g].fit,
          size: Number.isFinite(s.size) ? Math.min(100, Math.max(10, s.size)) : 100,
          limits: Object.fromEntries(FITS.map(({ fit }) => [fit, s.limits?.[fit] === true])),
        };
      };
      return { pages: read("pages"), scroll: read("scroll") };
    } catch {
      return DEFAULT_SIZING;
    }
  });
  function change(next: Partial<Sizing>) {
    setAll((was) => {
      const now = { ...was, [group]: { ...was[group], ...next } };
      try {
        localStorage.setItem(SIZING_KEY, JSON.stringify(now));
      } catch {
        /* private mode: the choice just isn't remembered */
      }
      return now;
    });
  }
  return [all[group], change];
}

/** A page's natural size, in pixels. */
interface Dims {
  w: number;
  h: number;
}

/** The CSS width of a page, inside a box that is a size container (so cqw and cqh
 * are the screen's width and height); its height follows from its shape. */
function pageWidth({ fit, size, limits }: Sizing, ratio: number, natural?: number): string {
  const w =
    fit === "page" ? `min(${size}cqw, ${size * ratio}cqh)`
    : fit === "width" ? `${size}cqw`
    : fit === "height" ? `${size * ratio}cqh`
    : fit === "fill" ? `max(100cqw, ${100 * ratio}cqh)`
    : natural ? `${natural}px`
    : "100cqw";
  return limits[fit] && natural && fit !== "original" ? `min(${w}, ${natural}px)` : w;
}

/** The reader's sizing choices, in a menu in its controls. */
function SizingMenu({ sizing, onChange }: { sizing: Sizing; onChange: (next: Partial<Sizing>) => void }) {
  return (
    <Menu
      label="Page size"
      trigger={<Scaling size={18} />}
      buttonClass={DARK_BUTTON}
      width="w-64"
    >
      {() => (
        <>
          <MenuHeading>Page size</MenuHeading>
          {FITS.map(({ fit, label, hint }) => (
            <MenuItem key={fit} onSelect={() => onChange({ fit })}>
              <Check size={16} className={sizing.fit === fit ? "" : "invisible"} aria-hidden="true" />
              <span className="flex flex-col">
                <span>{label}</span>
                <span className="text-xs text-muted">{hint}</span>
              </span>
            </MenuItem>
          ))}
          {sized(sizing.fit) && (
            <label className="flex flex-col gap-1 px-2.5 py-2 text-sm">
              <span className="flex justify-between">
                <span>
                  {sizing.fit === "width" ? "Width" : sizing.fit === "height" ? "Height" : "Size"}
                </span>
                <span className="tabular-nums text-muted">{sizing.size}% of the screen</span>
              </span>
              <input
                type="range"
                min={10}
                max={100}
                step={5}
                value={sizing.size}
                onChange={(e) => onChange({ size: Number(e.target.value) })}
                className="accent-[var(--accent)]"
              />
            </label>
          )}
          {sizing.fit !== "original" && (
            <>
              <MenuDivider />
              <MenuItem onSelect={() => onChange({ limits: { ...sizing.limits, [sizing.fit]: !sizing.limits[sizing.fit] } })}>
                <Check size={16} className={sizing.limits[sizing.fit] ? "" : "invisible"} aria-hidden="true" />
                <span className="flex flex-col">
                  <span>No wider than the original</span>
                  <span className="text-xs text-muted">
                    For {FITS.find((f) => f.fit === sizing.fit)?.label.toLowerCase()} only: small images and videos
                    aren't enlarged
                  </span>
                </span>
              </MenuItem>
            </>
          )}
        </>
      )}
    </Menu>
  );
}

const pageQuery = (drive: string, archive: Entry, item: ZipEntry) => ({
  queryKey: ["zipPage", drive, archive.id, item.path],
  queryFn: ({ signal }: { signal: AbortSignal }) =>
    readZipEntry(api.fileUrl(drive, archive.id), archive.size, item, pageType(item.path), signal),
  staleTime: Infinity,
  // Pages are a few MB each; only the ones near the reader stay in memory.
  gcTime: 30_000,
  retry: 1,
});

/** An object URL for the blob. The last one stays usable after the blob goes,
 * so a page stays on screen while the next one loads; it is revoked once replaced. */
function useObjectUrl(blob: Blob | null | undefined): string | null {
  const [src, setSrc] = useState<string | null>(null);
  useEffect(() => {
    if (blob) setSrc(URL.createObjectURL(blob));
  }, [blob]);
  useEffect(() => () => {
    if (src) URL.revokeObjectURL(src);
  }, [src]);
  return src;
}

const Note = ({ children }: { children: ReactNode }) => (
  <p className="px-4 text-center text-sm text-white/75">{children}</p>
);

function ZipImage({
  drive,
  archive,
  item,
  onSize,
  className = "",
}: {
  drive: string;
  archive: Entry;
  item: ZipEntry;
  onSize: (dims: Dims) => void;
  className?: string;
}) {
  const page = useQuery(pageQuery(drive, archive, item));
  const src = useObjectUrl(page.data);
  if (page.error) return <Note>{page.error.message}</Note>;
  if (!src) return <Loading />;
  return (
    <img
      src={src}
      alt={baseName(item.path)}
      className={`block h-full w-full object-contain ${className}`}
      draggable={false}
      onLoad={(e) => onSize({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })}
    />
  );
}

/** Where a stored video's data starts in the zip, from its local header. */
const zipStartQuery = (drive: string, archive: Entry, item: ZipEntry) => ({
  queryKey: ["zipStart", drive, archive.id, item.path],
  queryFn: ({ signal }: { signal: AbortSignal }) => zipEntryStart(api.fileUrl(drive, archive.id), item, signal),
  staleTime: Infinity,
  retry: 1,
});

/** Fetches the pages (not videos) ahead, and learns each one's shape once it
 * is in, so two-page view can pair them before they are shown. */
function readAhead(
  queryClient: QueryClient,
  drive: string,
  archive: Entry,
  ahead: ZipEntry[],
  dims: Record<string, Dims>,
  onSize: (path: string) => (dims: Dims) => void,
) {
  for (const e of ahead) {
    if (isZipVideo(e)) continue;
    void queryClient
      .fetchQuery(pageQuery(drive, archive, e))
      .then(async (blob) => {
        if (dims[e.path]) return;
        const bitmap = await createImageBitmap(blob);
        onSize(e.path)({ w: bitmap.width, h: bitmap.height });
        bitmap.close();
      })
      .catch(() => undefined);
  }
}

/** Reads the start of the next video in a zip, so it plays at once. Only a
 * stored one: a deflated one would have to be unpacked whole. */
async function warmZipVideo(queryClient: QueryClient, drive: string, archive: Entry, item: ZipEntry) {
  if (item.encrypted || item.method !== 0) return;
  try {
    const start = await queryClient.fetchQuery(zipStartQuery(drive, archive, item));
    warmVideo(api.fileSliceUrl(drive, archive.id, start, item.size, baseName(item.path)), item.size, VIDEO_AHEAD);
  } catch {
    // It is read again when opened.
  }
}

/** A video inside a zip. Stored ones (usual for video, which doesn't compress)
 * are a plain slice of the zip, which the server serves as a file of its own,
 * so they stream and seek like any video. Deflated ones are unpacked whole first. */
function ZipVideo({
  drive,
  archive,
  item,
  autoPlay,
  onSize,
}: {
  drive: string;
  archive: Entry;
  item: ZipEntry;
  autoPlay: boolean;
  onSize?: (dims: Dims) => void;
}) {
  const url = api.fileUrl(drive, archive.id);
  const name = baseName(item.path);
  const readableHere = !item.encrypted && (item.method === 0 || item.method === 8);
  const stored = readableHere && item.method === 0;
  const start = useQuery({ ...zipStartQuery(drive, archive, item), enabled: stored });

  const [unpack, setUnpack] = useState(autoPlay && item.compressed <= AUTO_UNPACK);
  const [loaded, setLoaded] = useState(0);
  const [blob, setBlob] = useState<Blob | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!readableHere || stored || !unpack) return;
    const controller = new AbortController();
    readZipEntry(url, archive.size, item, "", controller.signal, setLoaded).then(setBlob, (e: unknown) => {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "The video couldn't be read.");
    });
    return () => controller.abort();
  }, [url, archive.size, item, readableHere, stored, unpack]);
  const blobUrl = useObjectUrl(blob);

  if (item.encrypted) return <Note>This video is password protected.</Note>;
  if (!readableHere) return <Note>This video is compressed in a way the browser can't read.</Note>;
  const failed = error ?? start.error?.message;
  if (failed) return <Note>{failed}</Note>;
  const src = stored
    ? start.data !== undefined && api.fileSliceUrl(drive, archive.id, start.data, item.size, name)
    : blobUrl;
  if (src) {
    return (
      <VideoPlayer
        source={{ url: src, size: item.size, blob: blob ?? undefined }}
        name={name}
        autoPlay={autoPlay}
        onLoadedMetadata={(v) => v.videoWidth && v.videoHeight && onSize?.({ w: v.videoWidth, h: v.videoHeight })}
      />
    );
  }
  if (!stored && !unpack) {
    return (
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setUnpack(true);
        }}
        className="inline-flex items-center gap-2 rounded-md bg-white/10 px-4 py-2 text-sm text-white/90 hover:bg-white/20"
      >
        <Play size={16} aria-hidden="true" />
        Unpack and play ({formatSize(item.compressed)})
      </button>
    );
  }
  return stored ? (
    <Loading label="Loading video…" />
  ) : (
    <Loading label="Unpacking video…" loaded={loaded} total={item.compressed} />
  );
}

/** One page at a time, the next couple read ahead. Tapping either half turns.
 * A page bigger than the screen scrolls, starting from its top. */
function SinglePage({
  drive,
  archive,
  items,
  current,
  turn,
  sizing,
  dims,
  onSize,
}: {
  drive: string;
  archive: Entry;
  items: ZipEntry[];
  current: number;
  turn: Pager;
  sizing: Sizing;
  dims: Record<string, Dims>;
  onSize: (path: string) => (dims: Dims) => void;
}) {
  const queryClient = useQueryClient();
  const shown = items[current];
  const video = isZipVideo(shown);
  const image = useQuery({ ...pageQuery(drive, archive, shown), enabled: !video });
  const src = useObjectUrl(image.data);
  const box = useRef<HTMLDivElement>(null);
  // The page on screen until the next one is in; its shape sizes it.
  const [onScreen, setOnScreen] = useState<{ src: string; dims: Dims } | null>(null);
  const known = dims[shown.path];

  useEffect(() => {
    // Read ahead only once this page is in, so it never waits behind the next ones.
    if (!video && !image.data) return;
    readAhead(queryClient, drive, archive, items.slice(current + 1, current + 1 + READ_AHEAD), dims, onSize);
    // Of videos, only the very next one: just its start, and only one is kept warm.
    const next = items[current + 1];
    if (next && isZipVideo(next)) void warmZipVideo(queryClient, drive, archive, next);
  }, [image.data, video, current, items]);

  // A new page starts at its top left.
  useLayoutEffect(() => {
    box.current?.scrollTo(0, 0);
  }, [current, src]);

  const style = (d: Dims | undefined) =>
    d ? { width: pageWidth(sizing, d.w / d.h, d.w), aspectRatio: `${d.w} / ${d.h}` } : undefined;

  if (video) {
    return (
      // Its controls stay clear of the reader's own.
      <div
        ref={box}
        style={{ containerType: "size" }}
        className="flex h-full w-full overflow-auto pb-14"
      >
        <div
          style={style(known)}
          className={`m-auto flex shrink-0 items-center justify-center ${known ? "" : "h-full w-full"}`}
        >
          <ZipVideo key={shown.path} drive={drive} archive={archive} item={shown} autoPlay onSize={onSize(shown.path)} />
        </div>
      </div>
    );
  }
  const imgDims = onScreen?.src === src ? onScreen.dims : (known ?? onScreen?.dims);
  return (
    <div
      ref={box}
      tabIndex={-1}
      style={{ containerType: "size" }}
      className="relative flex h-full w-full cursor-pointer overflow-auto outline-none"
      onClick={(e) => {
        const at = e.currentTarget.getBoundingClientRect();
        turn(e.clientX < at.left + at.width / 2 ? -1 : 1);
      }}
    >
      {image.error ? (
        <div className="m-auto">
          <Note>{image.error.message}</Note>
        </div>
      ) : src ? (
        <img
          src={src}
          alt={`Page ${current + 1}`}
          style={style(imgDims)}
          className={`m-auto block shrink-0 transition-opacity ${imgDims ? "" : "h-full w-full object-contain"} ${image.isFetching && !image.data ? "opacity-40" : ""}`}
          draggable={false}
          onLoad={(e) => {
            const d = { w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight };
            setOnScreen({ src: e.currentTarget.src, dims: d });
            onSize(shown.path)(d);
          }}
        />
      ) : (
        <div className="m-auto">
          <Loading label="Loading page…" />
        </div>
      )}
      {image.isPending && src && (
        <span className="pointer-events-none fixed left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 rounded-md bg-black/60 px-3 py-1.5 text-sm text-white/90">
          Loading page…
        </span>
      )}
    </div>
  );
}

/** Whether a page is a spread already (two pages scanned as one): it is shown alone. */
const wide = (d: Dims | undefined) => d !== undefined && d.w > d.h;

/** The pages shown together in two-page view, in order. A page stands alone
 * if it is the cover (unless `coverPaired`), wide, a video, or the last one left. */
function spreads(items: ZipEntry[], dims: Record<string, Dims>, coverPaired: boolean): number[][] {
  const alone = (k: number) => isZipVideo(items[k]) || wide(dims[items[k].path]);
  const out: number[][] = [];
  let i = 0;
  if (!coverPaired && items.length > 0) {
    out.push([0]);
    i = 1;
  }
  while (i < items.length) {
    if (alone(i) || i + 1 >= items.length || alone(i + 1)) {
      out.push([i]);
      i += 1;
    } else {
      out.push([i, i + 1]);
      i += 2;
    }
  }
  return out;
}

/** Two pages side by side, sized as one picture, meeting at the spine. */
function SpreadPages({
  drive,
  archive,
  items,
  pair,
  turn,
  sizing,
  dims,
  onSize,
}: {
  drive: string;
  archive: Entry;
  items: ZipEntry[];
  pair: number[];
  turn: Pager;
  sizing: Sizing;
  dims: Record<string, Dims>;
  onSize: (path: string) => (dims: Dims) => void;
}) {
  const queryClient = useQueryClient();
  const pages = pair.map((k) => items[k]);
  const loaded = useQueries({ queries: pages.map((e) => pageQuery(drive, archive, e)) });
  const ready = loaded.every((q) => q.data);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    // As with one page: read ahead only once these are in.
    if (!ready) return;
    const after = pair[pair.length - 1] + 1;
    readAhead(queryClient, drive, archive, items.slice(after, after + SPREAD_AHEAD), dims, onSize);
    const next = items[after];
    if (next && isZipVideo(next)) void warmZipVideo(queryClient, drive, archive, next);
  }, [ready, pair[0], items]);

  useLayoutEffect(() => {
    box.current?.scrollTo(0, 0);
  }, [pair[0]]);

  const ds = pages.map((e) => dims[e.path]);
  const other = Object.values(dims).find((d) => !wide(d));
  const ratios = ds.map((d) => (d ? d.w / d.h : other ? other.w / other.h : 0.7));
  const ratio = ratios.reduce((a, b) => a + b, 0);
  // Its natural width: both pages at the taller one's height.
  const tallest = Math.max(...ds.map((d) => d?.h ?? 0));
  const natural = ds.every(Boolean) ? ds.reduce((w, d) => w + (d!.w * tallest) / d!.h, 0) : undefined;

  return (
    <div
      ref={box}
      tabIndex={-1}
      style={{ containerType: "size" }}
      className="relative flex h-full w-full cursor-pointer overflow-auto outline-none"
      onClick={(e) => {
        const at = e.currentTarget.getBoundingClientRect();
        turn(e.clientX < at.left + at.width / 2 ? -1 : 1);
      }}
    >
      <div
        style={{ width: pageWidth(sizing, ratio, natural), aspectRatio: ratio }}
        className="m-auto flex shrink-0 items-center"
      >
        {pages.map((item, j) => (
          // Keyed by side, not page: a side keeps its page on screen until the next one is in.
          <div key={j} style={{ flex: `${ratios[j]} 1 0` }} className="flex h-full min-w-0 items-center justify-center">
            <ZipImage
              drive={drive}
              archive={archive}
              item={item}
              onSize={onSize(item.path)}
              className={j === 0 ? "object-right" : "object-left"}
            />
          </div>
        ))}
      </div>
    </div>
  );
}

/** How far past the screen pages are loaded while scrolling, in screen heights. */
const SCROLL_AHEAD = "100% 0px";

/** All pages one under another. Only those near the screen are loaded; the
 * rest hold their place at the shape they had, or a guess from the others. */
function ScrollPages({
  drive,
  archive,
  items,
  gaps,
  current,
  onPage,
  scroller,
  boxes,
  sizing,
  dims,
  onSize,
}: {
  drive: string;
  archive: Entry;
  items: ZipEntry[];
  gaps: boolean;
  current: number;
  onPage: (page: number) => void;
  scroller: RefObject<HTMLDivElement | null>;
  boxes: RefObject<(HTMLDivElement | null)[]>;
  sizing: Sizing;
  dims: Record<string, Dims>;
  onSize: (path: string) => (dims: Dims) => void;
}) {
  const [near, setNear] = useState<Set<number>>(() => new Set([current]));
  const frame = useRef(0);
  const first = Object.values(dims)[0];
  const guess = first ? first.w / first.h : items.every(isZipVideo) ? 16 / 9 : 0.7;

  useEffect(() => {
    const root = scroller.current;
    if (!root) return;
    const observer = new IntersectionObserver(
      (seen) =>
        setNear((was) => {
          const next = new Set(was);
          for (const s of seen) {
            const i = Number((s.target as HTMLElement).dataset.index);
            if (s.isIntersecting) next.add(i);
            else next.delete(i);
          }
          return next;
        }),
      { root, rootMargin: SCROLL_AHEAD },
    );
    for (const box of boxes.current.slice(0, items.length)) if (box) observer.observe(box);
    return () => observer.disconnect();
  }, [scroller, boxes, items]);

  useEffect(() => () => cancelAnimationFrame(frame.current), []);

  /** The page reached is the last one whose top is above a third of the way down, or the last at the bottom. */
  function onScroll() {
    if (frame.current) return;
    frame.current = requestAnimationFrame(() => {
      frame.current = 0;
      const root = scroller.current;
      if (!root) return;
      if (root.scrollTop + root.clientHeight >= root.scrollHeight - 2) return onPage(items.length - 1);
      const line = root.getBoundingClientRect().top + root.clientHeight / 3;
      let lo = 0;
      let hi = items.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        const top = boxes.current[mid]?.getBoundingClientRect().top ?? Infinity;
        if (top <= line) lo = mid;
        else hi = mid - 1;
      }
      onPage(lo);
    });
  }

  return (
    <div
      ref={scroller}
      tabIndex={-1}
      onScroll={onScroll}
      style={{ containerType: "size" }}
      className="h-full w-full overflow-auto outline-none"
    >
      {/* Pages wider than the screen start at its left edge, so all of them can be scrolled to. */}
      <div className={`flex flex-col ${gaps ? "gap-3 pb-24" : "pb-20"}`}>
        {items.map((item, i) => {
          const d = dims[item.path];
          const ratio = d ? d.w / d.h : guess;
          return (
            <div
              key={item.path}
              ref={(el) => {
                boxes.current[i] = el;
              }}
              data-index={i}
              className="mx-auto flex max-w-none shrink-0 items-center justify-center"
              style={{ width: pageWidth(sizing, ratio, d?.w ?? first?.w), aspectRatio: ratio }}
            >
              {near.has(i) &&
                (isZipVideo(item) ? (
                  <ZipVideo drive={drive} archive={archive} item={item} autoPlay={false} onSize={onSize(item.path)} />
                ) : (
                  <ZipImage drive={drive} archive={archive} item={item} onSize={onSize(item.path)} />
                ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** Reads images (and videos) from a zip without fetching it whole: a page at
 * a time, or scrolling down through them all. The place is remembered per file. */
function ZipReader({
  drive,
  archive,
  items,
  initial,
  pager,
  idle,
  extra,
  comic = false,
}: {
  drive: string;
  archive: Entry;
  items: ZipEntry[];
  /** Where to open instead of the remembered place. */
  initial?: number;
  pager: RefObject<Pager | null>;
  idle: boolean;
  /** Shown at the start of the controls. */
  extra?: ReactNode;
  /** A comic: two pages side by side can be chosen. */
  comic?: boolean;
}) {
  const [saved, setMode] = useReadMode();
  const mode = saved === "spread" && !comic ? "pages" : saved;
  const vertical = mode === "scroll" || mode === "strip";
  const [sizing, setSizing] = useSizing(vertical ? "scroll" : "pages");
  const [coverPaired, setCoverPaired] = useSavedFlag(COVER_PAIRED_KEY);

  // Full screen: the reader alone, without the viewer around it.
  const root = useRef<HTMLDivElement>(null);
  const [full, setFull] = useState(false);
  useEffect(() => {
    const onChange = () => setFull(document.fullscreenElement === root.current);
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, []);
  const canFull = document.fullscreenEnabled;
  const fullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void root.current?.requestFullscreen().catch(() => undefined);
  };
  // "f", as in the video player, which handles it itself when a video is focused.
  useEffect(() => {
    if (!canFull) return;
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key !== "f" || e.ctrlKey || e.metaKey || e.altKey || (e.target && typing(e.target))) return;
      e.preventDefault();
      fullscreen();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [canFull]);
  // Each page's natural size, once seen: it shapes the page in either mode.
  const [dims, setDims] = useState<Record<string, Dims>>({});
  const onSize = useCallback(
    (path: string) => (d: Dims) =>
      setDims((was) =>
        d.w > 0 && d.h > 0 && (was[path]?.w !== d.w || was[path]?.h !== d.h) ? { ...was, [path]: d } : was,
      ),
    [],
  );
  const [page, setPage] = useState(() => {
    if (initial !== undefined) return initial;
    try {
      return Number(localStorage.getItem(PAGE_KEY(archive.id))) || 0;
    } catch {
      return 0;
    }
  });
  const current = Math.min(page, items.length - 1);
  // In two-page view: the spreads, and which one the current page is in.
  const groups = useMemo(
    () => (mode === "spread" ? spreads(items, dims, coverPaired) : null),
    [mode, items, dims, coverPaired],
  );
  const at = groups ? groups.findIndex((g) => g.includes(current)) : -1;
  const shown = groups ? groups[at] : [current];
  const first = groups ? at <= 0 : current === 0;
  const last = groups ? at === groups.length - 1 : current === items.length - 1;
  const scroller = useRef<HTMLDivElement>(null);
  const boxes = useRef<(HTMLDivElement | null)[]>([]);

  useEffect(() => {
    try {
      localStorage.setItem(PAGE_KEY(archive.id), String(current));
    } catch {
      /* private mode: the place just isn't remembered */
    }
  }, [archive.id, current]);

  // Switching to scrolling starts where the reader was, with the keyboard scrolling it.
  useLayoutEffect(() => {
    if (!vertical) return;
    boxes.current[current]?.scrollIntoView({ block: "start" });
    scroller.current?.focus({ preventScroll: true });
  }, [mode]);
  // Resizing the pages keeps the one being read in place.
  useLayoutEffect(() => {
    if (vertical) boxes.current[current]?.scrollIntoView({ block: "start" });
  }, [sizing]);

  function jump(to: number) {
    setPage(to);
    if (vertical) boxes.current[to]?.scrollIntoView({ block: "start" });
  }
  // Past the first or last page nothing happens, rather than leaving for another
  // file: a note says so, and [ ] still go on to the next file.
  const [edge, setEdge] = useState<-1 | 1 | null>(null);
  useEffect(() => {
    if (edge === null) return;
    const timer = setTimeout(() => setEdge(null), 1500);
    return () => clearTimeout(timer);
  }, [edge]);
  const turn = (dir: -1 | 1) => {
    const to = groups ? (groups[at + dir]?.[0] ?? -1) : current + dir;
    if (to < 0 || to >= items.length) {
      if (items.length > 0) setEdge(dir);
      return true;
    }
    setEdge(null);
    jump(to);
    return true;
  };
  useEffect(() => {
    pager.current = turn;
    return () => {
      pager.current = null;
    };
  });

  return (
    <div ref={root} className={`relative h-full w-full ${full ? "bg-black" : ""}`}>
      {vertical ? (
        <ScrollPages
          drive={drive}
          archive={archive}
          items={items}
          gaps={mode === "scroll"}
          current={current}
          onPage={setPage}
          scroller={scroller}
          boxes={boxes}
          sizing={sizing}
          dims={dims}
          onSize={onSize}
        />
      ) : shown.length === 2 ? (
        <SpreadPages
          drive={drive}
          archive={archive}
          items={items}
          pair={shown}
          turn={turn}
          sizing={sizing}
          dims={dims}
          onSize={onSize}
        />
      ) : (
        <SinglePage
          drive={drive}
          archive={archive}
          items={items}
          current={shown[0]}
          turn={turn}
          sizing={sizing}
          dims={dims}
          onSize={onSize}
        />
      )}
      <div
        className={`pointer-events-none absolute inset-x-0 bottom-0 flex justify-center bg-linear-to-t from-black/80 to-transparent px-2 pb-2 pt-10 ${fade(idle)}`}
      >
        <div className="flex w-full max-w-2xl flex-col gap-1">
          <p
            title={items[current]?.path}
            className={`truncate px-1 text-center text-xs text-white/60 ${idle ? "" : "pointer-events-auto"}`}
          >
            {shown.map((k) => (items[k] ? baseName(items[k].path) : "")).join("  ·  ")}
          </p>
          <div
            data-control
            className={`flex w-full items-center gap-1 text-sm text-white/75 sm:gap-2 ${idle ? "" : "pointer-events-auto"}`}
          >
            {extra}
            <button
              type="button"
              onClick={() => turn(-1)}
              disabled={first}
              aria-label="Previous page"
              title="Previous page (←)"
              className={`${DARK_BUTTON} hidden disabled:opacity-30 sm:inline-flex`}
            >
              <ChevronLeft size={18} />
            </button>
            <input
              type="range"
              min={1}
              max={items.length}
              value={current + 1}
              onChange={(e) => jump(Number(e.target.value) - 1)}
              aria-label="Page"
              className="min-w-0 flex-1 accent-[var(--accent)]"
            />
            <span className={`${shown.length === 2 ? "w-28" : "w-20"} shrink-0 text-center tabular-nums`}>
              {shown.length === 2 ? `${shown[0] + 1}–${shown[1] + 1}` : shown[0] + 1} / {items.length}
            </span>
            <button
              type="button"
              onClick={() => turn(1)}
              disabled={last}
              aria-label="Next page"
              title="Next page (→)"
              className={`${DARK_BUTTON} hidden disabled:opacity-30 sm:inline-flex`}
            >
              <ChevronRight size={18} />
            </button>
            <div role="group" aria-label="Reading mode" className="flex shrink-0 border-l border-white/15 pl-1 sm:pl-2">
              <SizingMenu sizing={sizing} onChange={setSizing} />
              {MODES.filter(({ mode: m }) => comic || m !== "spread").map(({ mode: m, label, Icon }) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setMode(m)}
                  aria-pressed={mode === m}
                  aria-label={label}
                  title={label}
                  className={`${DARK_BUTTON} ${mode === m ? "bg-white/15 text-white" : ""}`}
                >
                  <Icon size={18} />
                </button>
              ))}
              {mode === "spread" && (
                <button
                  type="button"
                  onClick={() => setCoverPaired(!coverPaired)}
                  aria-pressed={!coverPaired}
                  aria-label="First page alone, as a cover"
                  title="First page alone, as a cover"
                  className={`${DARK_BUTTON} ${coverPaired ? "" : "bg-white/15 text-white"}`}
                >
                  <BookImage size={18} />
                </button>
              )}
              {canFull && (
                <button
                  type="button"
                  onClick={fullscreen}
                  aria-label={full ? "Exit full screen" : "Full screen"}
                  title={full ? "Exit full screen (f)" : "Full screen (f)"}
                  className={DARK_BUTTON}
                >
                  {full ? <Minimize size={18} /> : <Maximize size={18} />}
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
      {edge !== null && (
        <span
          role="status"
          className="pointer-events-none absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 rounded-md bg-black/70 px-3 py-1.5 text-sm text-white/90"
        >
          {edge > 0 ? "Last page · ] for next file" : "First page · [ for previous file"}
        </span>
      )}
    </div>
  );
}

/** A .cbz: the zip's index, then its page images. */
function ComicPreview({
  drive,
  entry,
  pager,
  idle,
}: {
  drive: string;
  entry: Entry;
  pager: RefObject<Pager | null>;
  idle: boolean;
}) {
  const listing = useQuery({
    queryKey: ["zip", drive, entry.id],
    queryFn: ({ signal }) => listZip(api.fileUrl(drive, entry.id), entry.size, signal),
    staleTime: Infinity,
    retry: false,
  });
  const pages = useMemo(() => readable(listing.data ?? [], false), [listing.data]);

  if (listing.isPending) return <Loading label="Reading the comic's index…" />;
  if (listing.error) return <p className="text-sm text-white/75">{listing.error.message}</p>;
  if (pages.length === 0) return <p className="text-sm text-white/75">There are no pages in this file.</p>;
  return <ZipReader drive={drive} archive={entry} items={pages} pager={pager} idle={idle} comic />;
}

// --- the viewer --------------------------------------------------------------

/** PDFs up to this size are fetched whole first, with progress; bigger ones stream into the browser's viewer. */
const PDF_IN_MEMORY = 200 * 1024 * 1024;

/** The song's cover: its own picture, else the thumbnail made of it, else an icon. */
function useCover(drive: string, entry: Entry, picture: Blob | null) {
  const [thumb, setThumb] = useState<string | null>(() => (entry.thumb ? cachedThumbnail(drive, entry.id) ?? null : null));
  useEffect(() => {
    if (!entry.thumb) return;
    let live = true;
    void loadThumbnail(drive, entry.id).then((u) => live && setThumb(u));
    return () => {
      live = false;
    };
  }, [drive, entry.id, entry.thumb]);
  const [own, setOwn] = useState<string | null>(null);
  useEffect(() => {
    if (!picture) return setOwn(null);
    const url = URL.createObjectURL(picture);
    setOwn(url);
    return () => URL.revokeObjectURL(url);
  }, [picture]);
  return own ?? thumb;
}

/** A song: its cover, title, artist and album above the browser's player.
 * The tags are read from the file while it starts playing (only the part that
 * holds them), and saved so the details panel knows them too. */
function AudioPreview({ drive, entry, url, learn }: {
  drive: string; entry: Entry; url: string; learn: (fields: FileInfo) => void;
}) {
  const known = useFileInfo(drive, entry).data;
  const [failed, setFailed] = useState(false);
  const [tags, setTags] = useState<{ picture: Blob | null; song: SongInfo } | null>(null);
  const learnRef = useRef(learn);
  learnRef.current = learn;
  useEffect(() => {
    const controller = new AbortController();
    void import("../player/cover")
      .then(({ songTags }) => songTags(api.fileUrl(drive, entry.id), entry.size, controller.signal))
      .then(
        ({ images, song }) => {
          setTags({ picture: images[0] ?? null, song });
          if (Object.keys(song).length > 0) learnRef.current(song);
        },
        () => undefined,   // not readable here, or closed: what is known already is shown
      );
    return () => controller.abort();
  }, [drive, entry.id, entry.size]);
  const cover = useCover(drive, entry, tags?.picture ?? null);
  const song = { ...known, ...tags?.song };
  const title = song.title ?? entry.name;
  const artist = song.artist ?? song.album_artist;
  const more = [
    song.album,
    song.year,
    song.track && `Track ${song.track}`,
    song.disc && song.disc !== "1" && song.disc !== "1/1" && `Disc ${song.disc}`,
    song.genre,
  ].filter(Boolean);
  if (failed) return <Unplayable what="audio file" />;
  return (
    <div className="flex w-full max-w-lg flex-col items-center gap-5 px-4">
      <div className="flex aspect-square w-full max-w-[min(20rem,45vh)] items-center justify-center overflow-hidden rounded-2xl bg-white/5 shadow-2xl">
        {cover ? (
          <img src={cover} alt="" className="h-full w-full object-cover" />
        ) : (
          <Music size={72} className="text-white/40" aria-hidden="true" />
        )}
      </div>
      <div className="w-full min-w-0 text-center">
        <h2 className="break-words text-xl font-semibold text-white" title={title}>{title}</h2>
        {artist && <p className="mt-1 break-words text-base text-white/75">{artist}</p>}
        {more.length > 0 && <p className="mt-1 break-words text-sm text-white/50">{more.join(" · ")}</p>}
      </div>
      <audio
        src={url}
        controls
        autoPlay
        className="w-full"
        onError={() => setFailed(true)}
        onLoadedMetadata={(e) => learn({ duration: seconds(e.currentTarget.duration) })}
      />
    </div>
  );
}

/** What fills the stage for one file. Keyed by file, so each starts afresh. */
function Stage({
  drive,
  entry,
  from,
  subtitles,
  pager,
  idle,
  onSettled,
}: {
  drive: string;
  entry: Entry;
  /** Where a video starts, in seconds. */
  from?: number;
  subtitles: SubtitleFile[];
  pager: RefObject<Pager | null>;
  idle: boolean;
  /** This file is in (or has a head start), so the next one can be fetched without slowing it. */
  onSettled: () => void;
}) {
  const kind = previewKind(entry.name, entry.size);
  const inlineUrl = api.fileUrl(drive, entry.id, true);
  // The browser is loading the file to show it anyway, so what it finds out is kept.
  const learn = useLearn(drive, entry.id);
  const [failed, setFailed] = useState(false);
  const queryClient = useQueryClient();
  const pictured = useRef(entry.thumb);
  // Images, and PDFs small enough to hold in memory, are fetched here so progress can be shown.
  const pdfInMemory = kind === "pdf" && entry.size <= PDF_IN_MEMORY;
  // HEIC is converted on the server: nothing arrives until it is done, and the JPEG is a size of its own.
  const converted = kind === "image" && isConvertedImage(entry.name);
  const file = useLoadedFile(
    converted ? api.previewUrl(drive, entry.id) : inlineUrl,
    kind === "image" || pdfInMemory,
    pdfInMemory ? "application/pdf" : undefined,
  );
  const [framed, setFramed] = useState(false);

  const fetchedWhole = kind === "image" || pdfInMemory;
  const inHand = !!file.blob || file.failed;
  useEffect(() => {
    if (fetchedWhole && !inHand) return;
    // Anything streamed gets a moment to itself first.
    const timer = setTimeout(onSettled, fetchedWhole ? 0 : SETTLE_DELAY);
    return () => clearTimeout(timer);
  }, [fetchedWhole, inHand]);

  // A PDF opened without a thumbnail: the file is here, so make it one.
  const pdf = pdfInMemory ? file.blob : null;
  useEffect(() => {
    if (!pdf || pictured.current) return;
    pictured.current = true;
    void sendPdfPage(drive, entry.id, pdf).then((sent) => {
      if (sent) void queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
    });
  }, [drive, entry.id, pdf, queryClient]);

  if (kind === "image") {
    if (failed || file.failed) return <Unplayable what="image" />;
    if (!file.src) {
      return converted ? <Loading label="Converting…" /> : <Loading loaded={file.loaded} total={entry.size} />;
    }
    return (
      <ImageView
        src={file.src}
        alt={entry.name}
        idle={idle}
        onError={() => setFailed(true)}
        onLoad={(e) => {
          const img = e.currentTarget;
          // A converted image may be scaled down; the server read the real size while converting.
          if (!converted) learn({ width: img.naturalWidth, height: img.naturalHeight });
          // Opened without a thumbnail: the image is here, so make it one.
          if (pictured.current) return;
          pictured.current = true;
          void sendPicture(drive, entry.id, img).then((sent) => {
            if (sent) void queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
          });
        }}
      />
    );
  }
  if (kind === "video") return <VideoPreview drive={drive} entry={entry} url={inlineUrl} from={from} subtitles={subtitles} learn={learn} />;
  if (kind === "audio") return <AudioPreview drive={drive} entry={entry} url={inlineUrl} learn={learn} />;
  if (kind === "pdf") {
    if (file.failed) return <Unplayable what="PDF" />;
    if (pdfInMemory && !file.src) return <Loading loaded={file.loaded} total={entry.size} />;
    return (
      <div className="relative flex h-full w-full items-center justify-center">
        <iframe
          src={file.src ?? inlineUrl}
          title={entry.name}
          className="h-full w-full bg-white"
          onLoad={() => setFramed(true)}
        />
        {!pdfInMemory && !framed && (
          <div className="absolute inset-0 flex items-center justify-center bg-[#0f0f0f]">
            <Loading />
          </div>
        )}
      </div>
    );
  }
  if (kind === "text") return <TextPreview url={api.fileUrl(drive, entry.id)} name={entry.name} size={entry.size} />;
  if (kind === "archive") return <ArchivePreview drive={drive} entry={entry} pager={pager} idle={idle} />;
  if (kind === "comic") return <ComicPreview drive={drive} entry={entry} pager={pager} idle={idle} />;
  return <Unplayable what="file" />;
}

const SETTLE_DELAY = 1500;
/** Larger images aren't fetched ahead: the next one may never be looked at. */
const IMAGE_AHEAD_LIMIT = 16 * 1024 * 1024;
/** How much of the next video is read ahead, so it starts playing at once. */
const VIDEO_AHEAD = 2 * 1024 * 1024;

/** Starts fetching the file shown after this one, as far as is worth it. */
function prefetch(drive: string, entry: Entry) {
  const kind = previewKind(entry.name, entry.size);
  if (kind === "image" && entry.size <= IMAGE_AHEAD_LIMIT) {
    fetchAhead(isConvertedImage(entry.name) ? api.previewUrl(drive, entry.id) : api.fileUrl(drive, entry.id, true));
  } else if (kind === "video" && !isTransportStream(entry.name)) {
    warmVideo(api.fileUrl(drive, entry.id, true), entry.size, VIDEO_AHEAD);
  }
}

// --- thumbnail strip -------------------------------------------------------------

/** One file in the strip: its thumbnail is asked for once it scrolls into view. */
function StripThumb({
  drive,
  entry,
  current,
  onPick,
}: {
  drive: string;
  entry: Entry;
  current: boolean;
  onPick: () => void;
}) {
  const ref = useRef<HTMLButtonElement>(null);
  const wanted = hasThumbnail(entry);
  const [seen, setSeen] = useState(false);
  const [url, setUrl] = useState<string | null | undefined>(() => (wanted ? cachedThumbnail(drive, entry.id) : null));
  const version = useThumbnailVersion(drive, entry.id);

  useEffect(() => {
    const el = ref.current;
    if (!el || seen) return;
    const observer = new IntersectionObserver(
      (records) => {
        if (records.some((r) => r.isIntersecting)) setSeen(true);
      },
      { rootMargin: "0px 200px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [seen]);

  useEffect(() => {
    if (!wanted) return setUrl(null);
    const cached = cachedThumbnail(drive, entry.id);
    if (cached !== undefined) return setUrl(cached);
    if (!seen) return;
    let live = true;
    void loadThumbnail(drive, entry.id).then((u) => live && setUrl(u));
    return () => {
      live = false;
    };
  }, [drive, entry.id, entry.thumb, wanted, seen, version]);

  useEffect(() => {
    if (current) ref.current?.scrollIntoView({ block: "nearest", inline: "center", behavior: "smooth" });
  }, [current]);

  return (
    <button
      ref={ref}
      type="button"
      onClick={onPick}
      aria-label={entry.name}
      aria-current={current || undefined}
      title={entry.name}
      className={`relative flex h-14 w-14 shrink-0 items-center justify-center overflow-hidden rounded-md bg-white/5 outline-none transition focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${
        current ? "ring-2 ring-[var(--accent)]" : "opacity-60 hover:opacity-100"
      }`}
    >
      {url ? (
        <img src={url} alt="" className="h-full w-full object-cover" draggable={false} />
      ) : (
        <KindIcon entry={entry} size={20} className="text-white/60" />
      )}
      {url && previewKind(entry.name, entry.size) === "video" && (
        <span className="absolute bottom-0.5 right-0.5 rounded bg-black/60 p-0.5 text-white">
          <Play size={10} fill="currentColor" />
        </span>
      )}
    </button>
  );
}

/** Every file the viewer steps through, along the bottom; the one on screen is marked. */
function ThumbStrip({
  drive,
  items,
  current,
  collapsed,
  onCollapse,
  onPick,
}: {
  drive: string;
  items: Entry[];
  current: string;
  collapsed: boolean;
  onCollapse: (collapsed: boolean) => void;
  onPick: (entry: Entry) => void;
}) {
  const index = items.findIndex((e) => e.id === current);
  return (
    <div className="shrink-0 border-t border-white/10 bg-black/40">
      <div className="flex items-center gap-2 px-2">
        <button
          type="button"
          onClick={() => onCollapse(!collapsed)}
          aria-expanded={!collapsed}
          aria-label={collapsed ? "Show thumbnails" : "Collapse thumbnails"}
          title={collapsed ? "Show thumbnails" : "Collapse thumbnails"}
          className="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-1 text-xs text-white/60 hover:bg-white/10 hover:text-white"
        >
          {collapsed ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
          {collapsed && index >= 0 && <span>{`${index + 1} of ${items.length}`}</span>}
        </button>
        {!collapsed && (
          <div role="list" aria-label="Files" className="flex min-w-0 flex-1 gap-1.5 overflow-x-auto px-1 py-2">
            {items.map((e) => (
              <div role="listitem" key={e.id} className="flex">
                <StripThumb drive={drive} entry={e} current={e.id === current} onPick={() => onPick(e)} />
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

const typing = (target: EventTarget) =>
  target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLMediaElement;

/** Full-window viewer, stepping through the files in `entries` it can show. */
export function Viewer({
  drive,
  entries,
  nearby,
  start,
  pathOf,
  onClose,
  onStar,
  onTrash,
  onSimilar,
  startOf,
}: {
  drive: string;
  entries: Entry[];
  /** Everything listed, whatever tab is open: where a video's subtitle files are looked for. */
  nearby: Entry[];
  start: Entry;
  /** The folders a file is in, from the top of the drive. */
  pathOf: (entry: Entry) => Crumb[];
  onClose: () => void;
  /** Given, a Star button (and `s`) stars or unstars the file on screen. */
  onStar?: (entry: Entry, starred: boolean) => Promise<boolean>;
  /** Given, a Trash button (and Delete) moves the file on screen to the trash; true once it is there. */
  onTrash?: (entry: Entry) => Promise<boolean>;
  /** Given, a button finds photos and videos that look like the file on screen. */
  onSimilar?: (entry: Entry) => void;
  /** Where to start a video, in seconds, if not at its start. */
  startOf?: (entry: Entry) => number | undefined;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [entry, setEntry] = useState(start);
  const [showInfo, setShowInfo] = useSavedFlag(INFO_KEY);
  const [stripHidden, setStripHidden] = useSavedFlag(STRIP_HIDDEN_KEY);
  const [stripCollapsed, setStripCollapsed] = useSavedFlag(STRIP_COLLAPSED_KEY);
  const swipe = useRef<number | null>(null);
  /** Set while a comic is open: arrows turn its pages before moving between files. */
  const pager = useRef<Pager | null>(null);
  const [idle, wake] = useIdle(ref);

  useEffect(() => {
    const el = ref.current;
    if (el && !el.open) el.showModal();
    return () => el?.close();
  }, []);

  const items = entries.filter((e) => e.kind === "file" && previewKind(e.name, e.size));
  const index = items.findIndex((e) => e.id === entry.id);
  // A file deleted or renamed meanwhile stays on screen; stepping goes on from where it was.
  const prev = index > 0 ? items[index - 1] : null;
  const next = index >= 0 && index < items.length - 1 ? items[index + 1] : null;

  // Which file's stage has what it needs, so the next one can be fetched.
  const [settled, setSettled] = useState<string | null>(null);
  useEffect(() => {
    if (next && settled === entry.id) prefetch(drive, next);
  }, [drive, settled, entry.id, next]);
  useEffect(
    () => () => {
      dropAhead();
      dropWarmVideo();
    },
    [],
  );

  // "Film.en.srt" in the same folder as "Film.mkv".
  const folderOf = (e: Entry) => pathOf(e).at(-1)?.id ?? null;
  const place = folderOf(entry);
  const subtitles = nearby
    .filter((e) => e.kind === "file" && sidecarTag(entry.name, e.name) !== null && folderOf(e) === place)
    .map((e) => ({ id: e.id, name: e.name, url: api.fileUrl(drive, e.id) }));

  // A star shows at once, before the list comes back with it.
  const [stars, setStars] = useState<Record<string, boolean>>({});
  const starred = stars[entry.id] ?? items[index]?.starred ?? entry.starred ?? false;
  const [busy, setBusy] = useState(false);

  async function toggleStar() {
    if (!onStar) return;
    const id = entry.id;
    setStars((s) => ({ ...s, [id]: !starred }));
    if (!(await onStar(entry, !starred))) setStars((s) => ({ ...s, [id]: starred }));
  }

  async function trash() {
    if (!onTrash || busy) return;
    // Where to go next, chosen now: once the list refreshes this file is gone from it.
    const after = next ?? prev;
    setBusy(true);
    try {
      if (!(await onTrash(entry))) return;
    } finally {
      setBusy(false);
    }
    if (after) setEntry(after);
    else onClose();
  }

  /** `skipPages`: straight to the next file, past a comic's remaining pages. */
  function step(dir: -1 | 1, skipPages = false) {
    if (!skipPages && pager.current?.(dir)) return;
    const to = dir < 0 ? prev : next;
    if (to) setEntry(to);
  }

  // On the document, not the dialog: an image leaves nothing in the dialog focused (a click on it,
  // or the focused video going away, puts focus on the body), and keys would never reach it.
  // What the player handles stops before it gets here.
  function onKeyDown(e: globalThis.KeyboardEvent) {
    if (e.key === "Tab") wake();
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const field = e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement;
    // [ and ] always move between files, even from a focused video: arrows seek a video and turn a comic's pages.
    if (!field && (e.key === "[" || e.key === "]")) {
      step(e.key === "[" ? -1 : 1, true);
      e.preventDefault();
      return;
    }
    if (!e.target || typing(e.target)) return;
    // Not from a dialog opened over it.
    const dialog = e.target instanceof Element ? e.target.closest("dialog") : null;
    if (dialog && dialog !== ref.current) return;
    if (e.key === "ArrowLeft") step(-1);
    else if (e.key === "ArrowRight") step(1);
    else if (e.key === "i") setShowInfo(!showInfo);
    else if (e.key === "t") setStripHidden(!stripHidden);
    else if (e.key === "s" && onStar) void toggleStar();
    else if (e.key === "Delete" && onTrash) void trash();
    else return;
    e.preventDefault();
  }

  const keys = useRef(onKeyDown);
  keys.current = onKeyDown;
  useEffect(() => {
    const listener = (e: globalThis.KeyboardEvent) => keys.current(e);
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);

  // A horizontal swipe on a touch screen steps, as photo apps do.
  function onPointerDown(e: PointerEvent) {
    swipe.current = e.pointerType === "touch" ? e.clientX : null;
  }
  function onPointerUp(e: PointerEvent) {
    if (swipe.current === null) return;
    const dx = e.clientX - swipe.current;
    swipe.current = null;
    if (dx > 60) step(-1);
    else if (dx < -60) step(1);
  }

  const kind = previewKind(entry.name, entry.size);
  const swipeable = kind === "image" || kind === "audio" || kind === "comic" || kind === "archive";
  // With a mouse, shown only while it is over them (a larger area than the button,
  // short of the edge, where scrollbars are). On a touch screen they fade with the other controls.
  const arrow = `group absolute top-1/2 flex -translate-y-1/2 items-center outline-none ${fade(idle)} mouse:pointer-events-auto mouse:h-64 mouse:w-24 mouse:opacity-0 mouse:hover:opacity-100 mouse:focus-visible:opacity-100`;
  const disc =
    "rounded-full border border-white/10 bg-black/55 p-2.5 text-white/80 group-hover:bg-black/75 group-hover:text-white group-focus-visible:outline-2 group-focus-visible:outline-[var(--accent)]";

  return (
    <dialog
      ref={ref}
      aria-label={entry.name}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onPointerMove={wake}
      onPointerDown={wake}
      className="m-0 h-dvh max-h-none w-dvw max-w-none flex-col bg-[#0f0f0f] open:flex p-0 text-white backdrop:bg-black"
    >
      <header className="flex shrink-0 items-center gap-2 border-b border-white/10 px-3 py-2">
        <div className="min-w-0 flex-1 pl-1">
          <h2 className="truncate text-sm font-medium">{entry.name}</h2>
          <p className="text-xs text-white/60">
            {formatSize(entry.size)}
            {index >= 0 && items.length > 1 && ` · ${index + 1} of ${items.length}`}
          </p>
        </div>
        {items.length > 1 && (
          <button
            type="button"
            onClick={() => setStripHidden(!stripHidden)}
            aria-pressed={!stripHidden}
            aria-label="Thumbnails"
            title="Thumbnails (t)"
            className={`${DARK_BUTTON} ${stripHidden ? "" : "bg-white/15 text-white"}`}
          >
            <GalleryThumbnails size={18} />
          </button>
        )}
        {onSimilar && (kind === "image" || kind === "video") && (
          <button type="button" onClick={() => onSimilar(entry)} aria-label="Find similar" title="Find similar" className={DARK_BUTTON}>
            <ScanSearch size={18} />
          </button>
        )}
        {onStar && (
          <button
            type="button"
            onClick={() => void toggleStar()}
            aria-pressed={starred}
            aria-label={starred ? "Unstar" : "Star"}
            title={starred ? "Unstar (s)" : "Star (s)"}
            className={DARK_BUTTON}
          >
            <Star size={18} className={starred ? "fill-current text-accent" : ""} />
          </button>
        )}
        {onTrash && (
          <button
            type="button"
            onClick={() => void trash()}
            disabled={busy}
            aria-label="Move to trash"
            title="Move to trash (Delete)"
            className={`${DARK_BUTTON} disabled:opacity-50`}
          >
            <Trash2 size={18} />
          </button>
        )}
        <button
          type="button"
          onClick={() => setShowInfo(!showInfo)}
          aria-pressed={showInfo}
          aria-label="Details"
          title="Details (i)"
          className={`${DARK_BUTTON} ${showInfo ? "bg-white/15 text-white" : ""}`}
        >
          <Info size={18} />
        </button>
        <a
          href={api.fileUrl(drive, entry.id)}
          download={entry.name}
          aria-label="Download"
          title="Download"
          className={DARK_BUTTON}
        >
          <Download size={18} />
        </a>
        <button type="button" onClick={onClose} aria-label="Close" title="Close (Esc)" className={DARK_BUTTON}>
          <X size={20} />
        </button>
      </header>

      <div className="relative flex min-h-0 flex-1">
        <div
          className="relative flex min-w-0 flex-1 items-center justify-center"
          onPointerDown={swipeable ? onPointerDown : undefined}
          onPointerUp={swipeable ? onPointerUp : undefined}
        >
          <Stage
            key={entry.id}
            drive={drive}
            entry={entry}
            from={startOf?.(entry)}
            subtitles={subtitles}
            pager={pager}
            idle={idle}
            onSettled={() => setSettled(entry.id)}
          />
          {prev && (
            <button
              type="button"
              data-control
              onClick={() => setEntry(prev)}
              aria-label={`Previous: ${prev.name}`}
              title="Previous file ([)"
              className={`${arrow} left-4 justify-start`}
            >
              <span className={disc}>
                <ChevronLeft size={24} />
              </span>
            </button>
          )}
          {next && (
            <button
              type="button"
              data-control
              onClick={() => setEntry(next)}
              aria-label={`Next: ${next.name}`}
              title="Next file (])"
              className={`${arrow} right-4 justify-end`}
            >
              <span className={disc}>
                <ChevronRight size={24} />
              </span>
            </button>
          )}
        </div>
        {showInfo && (
          <aside
            aria-label="Details"
            className="absolute inset-y-0 right-0 z-10 w-80 max-w-full overflow-y-auto border-l border-line bg-paper px-5 py-5 text-ink lg:static"
          >
            <EntryDetails drive={drive} entry={entry} path={pathOf(entry)} onLeave={onClose} />
          </aside>
        )}
      </div>
      {!stripHidden && items.length > 1 && (
        <ThumbStrip
          drive={drive}
          items={items}
          current={entry.id}
          collapsed={stripCollapsed}
          onCollapse={setStripCollapsed}
          onPick={setEntry}
        />
      )}
    </dialog>
  );
}
