import { ArrowDown, ArrowUp, BookOpen, Download, FileText, Music, Play, Star } from "lucide-react";
import {
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
  type Ref,
  type RefObject,
} from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { api, type Entry } from "../api";
import { infoKey } from "../fileinfo";
import { driveUrl, formatDate, formatSize, previewKind, typeName } from "../format";
import { canSheet, FIRST_LEVELS, frameAt, useSheetsVersion } from "../sheets";
import type { Sort, SortKey } from "../sorting";
import { cachedThumbnail, hasThumbnail, loadThumbnail, useThumbnailVersion } from "../thumbs";
import { KindIcon } from "./details";
import { scrollToRow, useVisibleRows } from "./rows";
import { SheetFrame } from "./SheetFrame";
import { ICON_BUTTON, type TileSize } from "./ui";

/** A row scrolled straight past doesn't ask for its thumbnail. */
const THUMB_DELAY = 100;

/** Fetched once it has been in view for a moment, a few at a time; an icon until then or if there is none. */
export function Thumb({ drive, entry, large = false, size = "large" }: { drive: string; entry: Entry; large?: boolean; size?: TileSize }) {
  const wanted = hasThumbnail(entry);
  const [url, setUrl] = useState<string | null | undefined>(() => (wanted ? cachedThumbnail(drive, entry.id) : null));
  const version = useThumbnailVersion(drive, entry.id);

  useEffect(() => {
    if (!wanted) return setUrl(null);
    const cached = cachedThumbnail(drive, entry.id);
    if (cached !== undefined) return setUrl(cached);
    let live = true;
    const timer = setTimeout(() => {
      void loadThumbnail(drive, entry.id).then((u) => live && setUrl(u));
    }, THUMB_DELAY);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [drive, entry.id, entry.thumb, wanted, version]);

  const box = large ? "aspect-[4/3] w-full rounded-t-[11px] bg-ink/4" : "h-9 w-9 rounded-lg bg-ink/5";
  return (
    <span className={`relative flex shrink-0 items-center justify-center overflow-hidden ${box}`}>
      {url ? (
        <>
          <img src={url} alt="" className="h-full w-full object-contain" draggable={false} />
          <KindBadge entry={entry} large={large && size !== "small"} />
        </>
      ) : (
        <KindIcon entry={entry} size={large ? (size === "small" ? 26 : size === "medium" ? 32 : size === "xlarge" ? 48 : 38) : 17} className="shrink-0" />
      )}
      {large && entry.sheet && canSheet(entry) && <Scrub drive={drive} entry={entry} />}
    </span>
  );
}

/** How long a finger rests on a video's tile before sliding it scrubs, rather than scrolls. */
const HOLD = 350;
/** How far a finger may drift while held before it counts as scrolling. */
const DRIFT = 10;

/** On a video's tile, the frame where the mouse is across it, from its
 * preview sheets: the coarse levels only, which a run over a folder makes.
 * On a touch screen, press and hold the tile, then slide: a finger that
 * moves at once scrolls the page as usual, and a tap still opens it. */
function Scrub({ drive, entry }: { drive: string; entry: Entry }) {
  const [at, setAt] = useState<number | null>(null);
  const box = useRef<HTMLSpanElement>(null);
  // A hold-and-slide ends without opening the video: the click after it is swallowed.
  const swallowUntil = useRef(0);
  // Its details say how the sheets are laid out; asked for the first time it's pointed at.
  const info = useQuery({
    queryKey: infoKey(drive, entry.id),
    queryFn: () => api.fileInfo(drive, entry.id),
    enabled: at !== null,
    staleTime: Infinity,
  });
  useSheetsVersion(at !== null);
  const sheets = info.data?.sheets;
  const frame =
    at !== null && sheets && sheets.levels > 0
      ? frameAt(drive, entry.id, { ...sheets, levels: Math.min(sheets.levels, FIRST_LEVELS) }, at)
      : null;

  const place = (clientX: number) => {
    const r = box.current?.getBoundingClientRect();
    if (r) setAt(Math.min(1, Math.max(0, (clientX - r.left) / r.width)));
  };

  // Touch, by hand: only a non-passive touchmove can keep the page from scrolling once the hold has begun.
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    let timer = 0;
    let start: { x: number; y: number } | null = null;
    let holding = false;
    const stop = () => {
      clearTimeout(timer);
      start = null;
      if (!holding) return;
      holding = false;
      swallowUntil.current = Date.now() + 600;
      setAt(null);
    };
    const onStart = (e: TouchEvent) => {
      if (e.touches.length !== 1) return stop();
      const t = e.touches[0];
      const at = { x: t.clientX, y: t.clientY };
      start = at;
      timer = window.setTimeout(() => {
        holding = true;
        navigator.vibrate?.(10);
        place(at.x);
      }, HOLD);
    };
    const onMove = (e: TouchEvent) => {
      const t = e.touches[0];
      if (holding) {
        e.preventDefault();
        place(t.clientX);
      } else if (start && Math.hypot(t.clientX - start.x, t.clientY - start.y) > DRIFT) {
        clearTimeout(timer);   // scrolling
        start = null;
      }
    };
    // A long press would otherwise bring up the browser's own menu, or select text.
    const onMenu = (e: Event) => {
      if (start || holding) e.preventDefault();
    };
    el.addEventListener("touchstart", onStart, { passive: true });
    el.addEventListener("touchmove", onMove, { passive: false });
    el.addEventListener("touchend", stop);
    el.addEventListener("touchcancel", stop);
    el.addEventListener("contextmenu", onMenu);
    return () => {
      clearTimeout(timer);
      el.removeEventListener("touchstart", onStart);
      el.removeEventListener("touchmove", onMove);
      el.removeEventListener("touchend", stop);
      el.removeEventListener("touchcancel", stop);
      el.removeEventListener("contextmenu", onMenu);
    };
  }, []);

  return (
    <span
      ref={box}
      aria-hidden="true"
      className="absolute inset-0 select-none [-webkit-touch-callout:none]"
      onPointerMove={(e) => e.pointerType === "mouse" && place(e.clientX)}
      onPointerLeave={(e) => e.pointerType === "mouse" && setAt(null)}
      onClickCapture={(e) => {
        if (Date.now() > swallowUntil.current) return;
        swallowUntil.current = 0;
        e.preventDefault();
        e.stopPropagation();
      }}
    >
      {frame && <SheetFrame frame={frame} className="absolute inset-0 h-full w-full bg-black object-contain" />}
      {frame && (
        <span className="absolute inset-x-0 bottom-0 h-0.5 bg-black/40">
          <span className="block h-full bg-accent" style={{ width: `${at! * 100}%` }} />
        </span>
      )}
    </span>
  );
}

/** Wait this long on a tile before its frames start: the mouse passing over a grid fetches nothing. */
const CYCLE_DELAY = 250;
/** How long each frame shows. */
const CYCLE_STEP = 700;

/** While `active` (the mouse is over the tile), a video's preview frames one
 * after another, round and round, from the coarse levels a run over a folder
 * makes. Nothing until the first has arrived, so the thumbnail shows till then. */
export function Cycle({ drive, entry, active, className = "object-cover" }: { drive: string; entry: Entry; active: boolean; className?: string }) {
  const [step, setStep] = useState<number | null>(null);
  useEffect(() => {
    if (!active) return setStep(null);
    let timer = 0;
    let ticker = 0;
    timer = window.setTimeout(() => {
      setStep(1);   // the thumbnail is about the first: the second shows something has changed
      ticker = window.setInterval(() => setStep((s) => (s ?? 0) + 1), CYCLE_STEP);
    }, CYCLE_DELAY);
    return () => {
      clearTimeout(timer);
      clearInterval(ticker);
    };
  }, [active]);

  const on = step !== null;
  const info = useQuery({
    queryKey: infoKey(drive, entry.id),
    queryFn: () => api.fileInfo(drive, entry.id),
    enabled: on,
    staleTime: Infinity,
  });
  useSheetsVersion(on);
  const sheets = info.data?.sheets;
  if (!on || !sheets || sheets.levels <= 0) return null;
  const levels = Math.min(sheets.levels, FIRST_LEVELS);
  const count = sheets.base * 2 ** (levels - 1);
  const k = step % count;
  const frame = frameAt(drive, entry.id, { ...sheets, levels }, k / count);
  // Ask for the next one now, so it is there when its turn comes.
  frameAt(drive, entry.id, { ...sheets, levels }, ((k + 1) % count) / count);
  if (!frame) return null;
  return (
    <span aria-hidden="true" className="pointer-events-none absolute inset-0">
      <SheetFrame frame={frame} className={`h-full w-full bg-black ${className}`} />
      <span className="absolute inset-x-0 bottom-0 h-0.5 bg-black/40">
        <span className="block h-full bg-accent" style={{ width: `${((k + 1) / count) * 100}%` }} />
      </span>
    </span>
  );
}

const BADGES = {
  video: { Icon: Play, label: "Video" },
  comic: { Icon: BookOpen, label: "Comic" },
  audio: { Icon: Music, label: "Audio" },
  pdf: { Icon: FileText, label: "PDF" },
} as const;

/** On a thumbnail, says it isn't simply a picture: a video, the cover of a comic or album, or a PDF's first page. */
function KindBadge({ entry, large }: { entry: Entry; large: boolean }) {
  const kind = previewKind(entry.name, entry.size);
  if (kind !== "video" && kind !== "comic" && kind !== "audio" && kind !== "pdf") return null;
  const { Icon, label } = BADGES[kind];
  return (
    <span
      title={label}
      className={`absolute flex items-center rounded bg-black/65 text-white ${large ? "bottom-1.5 left-1.5 gap-1 px-1.5 py-0.5 text-xs" : "bottom-0.5 left-0.5 p-0.5"}`}
    >
      <Icon size={large ? 12 : 9} className={kind === "video" ? "fill-current" : ""} aria-hidden="true" />
      {large ? label : <span className="sr-only">{label}</span>}
    </span>
  );
}

/** Opens a folder, previews a file it can show, or downloads it. A click that
 * the parent claims for selection (preventDefault) does none of those. */
function Opener({
  drive,
  entry,
  onClick,
  onPreview,
  className,
  children,
}: {
  drive: string;
  entry: Entry;
  onClick: (e: MouseEvent) => void;
  onPreview: () => void;
  className: string;
  children: ReactNode;
}) {
  if (entry.kind === "dir") {
    return (
      <Link to={driveUrl(drive, entry.id)} onClick={onClick} className={className}>
        {children}
      </Link>
    );
  }
  if (previewKind(entry.name, entry.size)) {
    return (
      <button
        type="button"
        onClick={(e) => {
          onClick(e);
          if (!e.defaultPrevented) onPreview();
        }}
        className={`${className} text-left`}
      >
        {children}
      </button>
    );
  }
  return (
    <a href={api.fileUrl(drive, entry.id)} download={entry.name} onClick={onClick} className={className}>
      {children}
    </a>
  );
}

/** What the page asks of a listing, whose items may not all be drawn. */
export type ListingHandle = {
  /** Scrolls an item into view. */
  reveal: (index: number) => void;
  /** The item a row up or down from another; on the first or last row, the first or last item. */
  rowAway: (dir: 1 | -1, from: number) => number;
};

/** What the list and the grid both need from the page. */
export type ListingProps = {
  handle: Ref<ListingHandle>;
  drive: string;
  entries: Entry[];
  selected: Set<string>;
  /** The item the keyboard is on. */
  cursor: string | null;
  claimClick: (index: number) => (e: MouseEvent) => void;
  onToggle: (index: number, range: boolean) => void;
  onPreview: (entry: Entry) => void;
  /** Where a search result lives; null in a folder. */
  locationOf: (entry: Entry) => string | null;
  menu: (entry: Entry) => ReactNode;
  onStar: (entry: Entry, starred: boolean) => void;
};

function SelectBox({ entry, checked, onToggle }: { entry: Entry; checked: boolean; onToggle: (range: boolean) => void }) {
  return (
    <input
      type="checkbox"
      aria-label={`Select ${entry.name}`}
      checked={checked}
      // A checkbox's change event is a click, so it carries the Shift key.
      onChange={(e) => onToggle((e.nativeEvent as unknown as globalThis.MouseEvent).shiftKey)}
    />
  );
}

/** Shown on hover or keyboard focus; always where there is no hover. */
const ON_HOVER =
  "opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 [@media(hover:none)]:opacity-100";

/** Stars an item, or takes its star off. A filled one always shows; an empty one as ON_HOVER does. */
function ItemStar({ entry, onStar, className = "" }: { entry: Entry; onStar: ListingProps["onStar"]; className?: string }) {
  const on = !!entry.starred;
  return (
    <button
      type="button"
      aria-pressed={on}
      aria-label={`Star ${entry.name}`}
      title={on ? "Remove from starred" : "Add to starred"}
      onClick={() => onStar(entry, !on)}
      className={`${ICON_BUTTON} ${on ? "" : ON_HOVER} ${className}`}
    >
      <Star size={16} className={on ? "fill-current text-accent" : ""} aria-hidden="true" />
    </button>
  );
}

/** Below these widths a column's contents move under the name, or go. */
const TYPE_COLUMN = "hidden w-40 shrink-0 truncate @4xl:block";
const SIZE_COLUMN = "hidden w-20 shrink-0 text-right @xl:block";
const ADDED_COLUMN = "hidden w-28 shrink-0 text-right @3xl:block";

/** A list row's height, and the space above the first. */
const ROW = 52;
const LIST_TOP = 4;

export function ListView({
  handle,
  drive,
  entries,
  selected,
  cursor,
  claimClick,
  onToggle,
  onPreview,
  locationOf,
  menu,
  onStar,
  sort,
  onSort,
  onSelectAll,
  onDownloadZip,
}: ListingProps & {
  sort: Sort | null;
  onSort: (key: SortKey) => void;
  onSelectAll: () => void;
  onDownloadZip: (entry: Entry) => void;
}) {
  const count = entries.reduce((n, e) => n + Number(selected.has(e.id)), 0);
  const all = count === entries.length;
  const list = useRef<HTMLUListElement>(null);
  const { from, to } = useVisibleRows(list, entries.length, ROW, LIST_TOP);

  useImperativeHandle(
    handle,
    () => ({
      reveal: (index) => list.current && scrollToRow(list.current, LIST_TOP + index * ROW, ROW),
      rowAway: (dir, at) => Math.min(Math.max(at + dir, 0), entries.length - 1),
    }),
    [entries.length],
  );

  /** A header that sorts by its column; clicking it again flips the direction. */
  function column(key: SortKey, label: string) {
    const active = sort?.key === key;
    const Arrow = sort?.desc ? ArrowDown : ArrowUp;
    return (
      <button
        type="button"
        onClick={() => onSort(key)}
        aria-label={active ? `${label}, sorted ${sort?.desc ? "descending" : "ascending"}` : `Sort by ${label.toLowerCase()}`}
        title={`Sort by ${label.toLowerCase()}`}
        className={`inline-flex h-6 items-center gap-1 rounded hover:text-ink ${active ? "text-ink" : ""}`}
      >
        {label}
        {active && <Arrow size={12} aria-hidden="true" />}
      </button>
    );
  }

  return (
    <>
      <div className="sticky top-[6.5rem] z-10 -mx-2 flex h-9 items-center gap-3 border-b border-line bg-paper px-2 text-xs text-muted">
        <input
          type="checkbox"
          aria-label="Select all"
          checked={all}
          ref={(el) => {
            if (el) el.indeterminate = count > 0 && !all;
          }}
          onChange={onSelectAll}
        />
        <span className="min-w-0 flex-1 pl-12">{column("name", "Name")}</span>
        <span className={TYPE_COLUMN}>{column("type", "Type")}</span>
        <span className={SIZE_COLUMN}>{column("size", "Size")}</span>
        <span className={ADDED_COLUMN}>{column("created", "Added")}</span>
        <span className="w-8 shrink-0 @2xl:w-[104px]" aria-hidden="true" />
      </div>
      <ul
        ref={list}
        className="-mx-2 [overflow-anchor:none]"
        style={{ paddingTop: LIST_TOP + from * ROW, paddingBottom: (entries.length - to) * ROW }}
      >
        {entries.slice(from, to).map((entry, n) => {
          const i = from + n;
          const place = locationOf(entry);
          const size = entry.kind === "file" ? formatSize(entry.size) : null;
          return (
            <li
              key={entry.id}
              data-entry={entry.id}
              aria-current={cursor === entry.id || undefined}
              aria-setsize={entries.length}
              aria-posinset={i + 1}
              className={`group relative flex h-[52px] select-none items-center gap-3 rounded-lg px-2 ${selected.has(entry.id) ? "bg-accent/12" : "hover:bg-ink/4"} ${cursor === entry.id ? "outline-2 -outline-offset-2 outline-accent/70" : ""}`}
            >
              <span className="relative z-[1] flex">
                <SelectBox entry={entry} checked={selected.has(entry.id)} onToggle={(range) => onToggle(i, range)} />
              </span>
              {/* Its ::after covers the row, so anywhere on it opens the item. */}
              <Opener
                drive={drive}
                entry={entry}
                onClick={claimClick(i)}
                onPreview={() => onPreview(entry)}
                className="flex min-w-0 flex-1 items-center gap-3 outline-none after:absolute after:inset-0 after:rounded-lg focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-accent"
              >
                <Thumb drive={drive} entry={entry} />
                <span className="min-w-0">
                  <Name entry={entry} className="text-sm" starClass="@2xl:hidden" />
                  {place ? (
                    <span className="block truncate text-xs text-muted">{place}</span>
                  ) : (
                    <span className="block truncate text-xs text-muted @xl:hidden">
                      {[size, formatDate(entry.created_at)].filter(Boolean).join(" · ")}
                    </span>
                  )}
                </span>
              </Opener>

              <span className={`${TYPE_COLUMN} text-[13px] text-muted`}>
                {entry.kind === "dir" ? "Folder" : typeName(entry.name, entry.size)}
              </span>
              <span className={`${SIZE_COLUMN} text-[13px] tabular-nums text-muted`}>{size}</span>
              <span className={`${ADDED_COLUMN} text-[13px] tabular-nums text-muted`}>{formatDate(entry.created_at)}</span>

              <span className="relative z-[1] flex shrink-0 items-center gap-1">
                <ItemStar entry={entry} onStar={onStar} className="@max-2xl:hidden" />
                {entry.kind === "file" ? (
                  <a
                    href={api.fileUrl(drive, entry.id)}
                    download={entry.name}
                    aria-label={`Download ${entry.name}`}
                    title="Download"
                    className={`${ICON_BUTTON} ${ON_HOVER} @max-2xl:hidden`}
                  >
                    <Download size={16} />
                  </a>
                ) : (
                  <button
                    type="button"
                    onClick={() => onDownloadZip(entry)}
                    aria-label={`Download ${entry.name} as zip`}
                    title="Download as zip"
                    className={`${ICON_BUTTON} ${ON_HOVER} @max-2xl:hidden`}
                  >
                    <Download size={16} />
                  </button>
                )}
                {menu(entry)}
              </span>
            </li>
          );
        })}
      </ul>
    </>
  );
}

/** Both grids share their columns, so folders line up with the files below them. Thumbnails are made
 * 320px across, so even the largest tiles stay about that size. */
const GRID: Record<TileSize, string> = {
  small: "grid grid-cols-[repeat(auto-fill,minmax(5.5rem,1fr))] gap-2 @3xl:grid-cols-[repeat(auto-fill,minmax(7.5rem,1fr))]",
  medium: "grid grid-cols-[repeat(auto-fill,minmax(7rem,1fr))] gap-2.5 @3xl:grid-cols-[repeat(auto-fill,minmax(9.75rem,1fr))]",
  large: "grid grid-cols-[repeat(auto-fill,minmax(8.75rem,1fr))] gap-3 @3xl:grid-cols-[repeat(auto-fill,minmax(12.5rem,1fr))]",
  xlarge: "grid grid-cols-[repeat(auto-fill,minmax(12rem,1fr))] gap-4 @3xl:grid-cols-[repeat(auto-fill,minmax(17rem,1fr))]",
};

/** How a grid is laid out now: its columns, how tall a tile is (they all are the
 * same), and from the top of one row to the top of the next. */
function gridShape(grid: HTMLElement): { columns: number; height: number; stride: number } {
  const style = getComputedStyle(grid);
  const height = grid.firstElementChild?.getBoundingClientRect().height ?? 0;
  return {
    columns: style.gridTemplateColumns.split(" ").length,
    height,
    stride: height && height + parseFloat(style.rowGap),
  };
}

/** A grid of which only the rows in or near view are drawn. */
function Grid({
  grid,
  size,
  count,
  children,
}: {
  grid: RefObject<HTMLUListElement | null>;
  size: TileSize;
  count: number;
  children: (from: number, to: number) => ReactNode;
}) {
  const [{ columns, stride }, setShape] = useState({ columns: 6, stride: 0 });

  useLayoutEffect(() => {
    const el = grid.current;
    if (!el) return;
    const measure = () => {
      const next = gridShape(el);
      setShape((old) => (old.columns === next.columns && old.stride === next.stride ? old : next));
    };
    measure();
    // The columns follow the width, and the tiles' height follows theirs.
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [grid, size]);

  const rows = Math.ceil(count / columns);
  const { from, to } = useVisibleRows(grid, rows, stride);
  return (
    <ul
      ref={grid}
      className={`${GRID[size]} [overflow-anchor:none]`}
      style={{ paddingTop: from * stride, paddingBottom: (rows - to) * stride }}
    >
      {children(from * columns, Math.min(to * columns, count))}
    </ul>
  );
}

/** Leading folders are small tiles, a name each; everything after them gets a picture. */
export function GridView({ size = "large", ...props }: ListingProps & { size?: TileSize }) {
  const { handle, entries, selected } = props;
  const firstOther = entries.findIndex((e) => e.kind !== "dir");
  const folders = firstOther < 0 ? entries.length : firstOther;
  const selecting = entries.some((e) => selected.has(e.id));
  const folderGrid = useRef<HTMLUListElement>(null);
  const fileGrid = useRef<HTMLUListElement>(null);

  useImperativeHandle(handle, () => {
    /** The grid an item is in, and which of the items are in it (`end` excluded). */
    const gridOf = (index: number) =>
      index < folders
        ? { el: folderGrid.current, start: 0, end: folders }
        : { el: fileGrid.current, start: folders, end: entries.length };
    return {
      reveal(index) {
        const { el, start } = gridOf(index);
        if (!el) return;
        const { columns, height, stride } = gridShape(el);
        scrollToRow(el, Math.floor((index - start) / columns) * stride, height);
      },
      rowAway(dir, at) {
        const { el, start, end } = gridOf(at);
        if (!el) return at;
        const { columns } = gridShape(el);
        const column = (at - start) % columns;
        // The row's first item. Both grids have the same columns, so a column carries over.
        const row = at - column + dir * columns;
        if (row >= start && row < end) return Math.min(row + column, end - 1);
        if (dir > 0) return end < entries.length ? Math.min(end + column, entries.length - 1) : entries.length - 1;
        if (start === 0) return 0;
        return Math.min(Math.floor((start - 1) / columns) * columns + column, start - 1);
      },
    };
  }, [folders, entries.length]);

  return (
    <div className="space-y-5 pt-3">
      {folders > 0 && (
        <Grid key="folders" grid={folderGrid} size={size} count={folders}>
          {(from, to) =>
            entries
              .slice(from, to)
              .map((entry, n) => (
                <FolderTile key={entry.id} {...props} entry={entry} index={from + n} selecting={selecting} />
              ))
          }
        </Grid>
      )}
      {folders < entries.length && (
        <Grid key="files" grid={fileGrid} size={size} count={entries.length - folders}>
          {(from, to) =>
            entries
              .slice(folders + from, folders + to)
              .map((entry, n) => (
                <Tile key={entry.id} {...props} entry={entry} index={folders + from + n} selecting={selecting} size={size} />
              ))
          }
        </Grid>
      )}
    </div>
  );
}

/** The item's name, with a star after it if it is starred. `starClass` hides that where an ItemStar shows it. */
function Name({ entry, className, starClass = "" }: { entry: Entry; className: string; starClass?: string }) {
  if (!entry.starred) return <span className={`block truncate ${className}`}>{entry.name}</span>;
  return (
    <span className={`flex min-w-0 items-center gap-1 ${className}`}>
      <span className="truncate">{entry.name}</span>
      <Star size={12} className={`shrink-0 fill-current text-accent ${starClass}`} aria-label="Starred" />
    </span>
  );
}

type TileProps = ListingProps & { entry: Entry; index: number; selecting: boolean };

const tile = (selected: boolean, cursor: boolean) =>
  `group relative select-none rounded-xl border transition-colors ${selected ? "border-accent bg-accent/12 ring-1 ring-accent" : "border-line bg-surface hover:border-ink/30"} ${cursor ? "outline-2 outline-offset-2 outline-accent/70" : ""}`;

function FolderTile({ drive, entries, entry, index, selecting, selected, cursor, claimClick, onToggle, onPreview, locationOf, menu }: TileProps) {
  const isSelected = selected.has(entry.id);
  const place = locationOf(entry);
  return (
    <li
      data-entry={entry.id}
      aria-current={cursor === entry.id || undefined}
      aria-setsize={entries.length}
      aria-posinset={index + 1}
      className={`${tile(isSelected, cursor === entry.id)} flex h-14 items-center pr-1.5`}
    >
      <Opener
        drive={drive}
        entry={entry}
        onClick={claimClick(index)}
        onPreview={() => onPreview(entry)}
        className="flex h-full min-w-0 flex-1 items-center gap-3 rounded-xl pl-3.5 outline-none after:absolute after:inset-0 after:rounded-xl focus-visible:after:outline-2 focus-visible:after:outline-accent"
      >
        <KindIcon
          entry={entry}
          size={20}
          className={`shrink-0 ${selecting ? "invisible" : "group-focus-within:invisible group-hover:invisible [@media(hover:none)]:visible!"}`}
        />
        <span className="min-w-0">
          <Name entry={entry} className="text-[13px]" />
          {place && <span className="block truncate text-xs text-muted">{place}</span>}
        </span>
      </Opener>
      {/* Takes the icon's place. */}
      <span
        className={`absolute left-4 top-1/2 z-[1] flex -translate-y-1/2 ${selecting ? "" : "opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 [@media(hover:none)]:hidden"}`}
      >
        <SelectBox entry={entry} checked={isSelected} onToggle={(range) => onToggle(index, range)} />
      </span>
      <span className="relative z-[1]">{menu(entry)}</span>
    </li>
  );
}

function Tile({ drive, entries, entry, index, selecting, selected, cursor, claimClick, onToggle, onPreview, locationOf, menu, onStar, size }: TileProps & { size: TileSize }) {
  const isSelected = selected.has(entry.id);
  // Too narrow for the menu beside the name: it sits on the picture, and the name goes alone.
  const small = size === "small";
  return (
    <li
      data-entry={entry.id}
      aria-current={cursor === entry.id || undefined}
      aria-setsize={entries.length}
      aria-posinset={index + 1}
      className={tile(isSelected, cursor === entry.id)}
    >
      <Opener
        drive={drive}
        entry={entry}
        onClick={claimClick(index)}
        onPreview={() => onPreview(entry)}
        className="block w-full rounded-xl"
      >
        <Thumb drive={drive} entry={entry} large size={size} />
        <span className={`block ${small ? "px-2 py-1.5" : size === "medium" ? "py-1.5 pl-2.5 pr-9" : "py-2 pl-3 pr-10"}`}>
          <Name entry={entry} className={small ? "text-xs" : "text-[13px]"} starClass={small ? "" : "hidden"} />
          {!small && (
            <span className="block truncate text-xs text-muted">
              {locationOf(entry) ?? (entry.kind === "file" ? formatSize(entry.size) : "Folder")}
            </span>
          )}
        </span>
      </Opener>
      <span className={`absolute flex rounded-md bg-surface/90 shadow-sm ${small ? "left-1.5 top-1.5 p-0.5" : "left-2 top-2 p-1"} ${selecting ? "" : ON_HOVER}`}>
        <SelectBox entry={entry} checked={isSelected} onToggle={(range) => onToggle(index, range)} />
      </span>
      {!small && (
        <span className={`absolute right-2 top-2 flex rounded-md bg-surface/90 shadow-sm ${entry.starred ? "" : ON_HOVER}`}>
          <ItemStar entry={entry} onStar={onStar} className="!h-6 !w-6" />
        </span>
      )}
      {small ? (
        <span className={`absolute right-1 top-1 flex rounded-md bg-surface/90 shadow-sm ${ON_HOVER} has-[[aria-expanded=true]]:opacity-100`}>
          {menu(entry)}
        </span>
      ) : (
        <span className={`absolute right-1.5 ${size === "medium" ? "bottom-2" : "bottom-2.5"}`}>{menu(entry)}</span>
      )}
    </li>
  );
}

/** Rows, or tiles of the `size` chosen, to look at while a folder loads. */
export function ListingSkeleton({ size }: { size?: TileSize }) {
  if (size) {
    return (
      <ul role="status" aria-label="Loading" className={`${GRID[size]} mt-18 animate-pulse`}>
        {Array.from({ length: 12 }, (_, i) => (
          <li key={i} className="rounded-xl border border-line">
            <span className="block aspect-[4/3] w-full rounded-t-[11px] bg-ink/6" />
            <span className={`block ${size === "small" ? "px-2 py-2.5" : "px-3 py-3"}`}>
              <span className="block h-2.5 w-3/4 rounded bg-ink/8" />
              {size !== "small" && <span className="mt-2 block h-2 w-1/3 rounded bg-ink/6" />}
            </span>
          </li>
        ))}
      </ul>
    );
  }
  return (
    <div role="status" aria-label="Loading" className="animate-pulse pt-10">
      {[46, 30, 58, 38, 50, 26].map((width) => (
        <div key={width} className="flex h-[52px] items-center gap-3">
          <span className="h-9 w-9 rounded-lg bg-ink/6" />
          <span className="h-3 rounded bg-ink/6" style={{ width: `${width}%` }} />
        </div>
      ))}
    </div>
  );
}
