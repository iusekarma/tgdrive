import { useQuery } from "@tanstack/react-query";
import {
  Download,
  FolderInput,
  FolderPlus,
  FolderUp,
  ImagePlus,
  Layers,
  Link as LinkIcon,
  Pencil,
  PencilRuler,
  Plus,
  ScanSearch,
  Search,
  SquareCheck,
  SquareDashed,
  Star,
  StarOff,
  Trash2,
  Upload,
  X,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";

import { api, type Crumb, type Entry } from "../api";
import { CATEGORY_LABELS, type Category } from "../filters";
import { driveUrl } from "../format";
import { Menu, MenuItem } from "./menu";
import { Trail } from "./pageBars";
import { Dialog, ICON_BUTTON, useShiftHeld } from "./ui";

/** The way to a folder; `end` is what the page shows instead of the folder's contents. */
export function Breadcrumbs({ drive, path, end }: { drive: string; path: Crumb[]; end?: string }) {
  const steps = [{ name: drive, to: driveUrl(drive) }, ...path.map((c) => ({ name: c.name, to: driveUrl(drive, c.id) }))];
  return <Trail label="Folder path" steps={end ? [...steps, { name: end }] : steps} />;
}

/**
 * The search box, with a switch for fuzzy search in it. On a narrow bar it is a
 * button, until pressed or in use; then it takes the bar over (`expanded`).
 */
export function SearchBox({
  label,
  value,
  onChange,
  onClear,
  fuzzy,
  onFuzzy,
  content,
  onContent,
  expanded,
  onExpand,
  inputRef,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  onClear: () => void;
  fuzzy: boolean;
  onFuzzy: (fuzzy: boolean) => void;
  /** Searching by what is in photos, not by names; the button for it is there with `onContent`. */
  content?: boolean;
  onContent?: () => void;
  expanded: boolean;
  onExpand: (expanded: boolean) => void;
  inputRef: RefObject<HTMLInputElement | null>;
}) {
  return (
    <>
      {!expanded && (
        <button
          type="button"
          aria-label={label}
          title={`${label} (/)`}
          onClick={() => {
            onExpand(true);
            requestAnimationFrame(() => inputRef.current?.focus());
          }}
          className={`${ICON_BUTTON} @2xl:hidden`}
        >
          <Search size={17} aria-hidden="true" />
        </button>
      )}
      <label
        // Moving on to the buttons inside keeps it open.
        onBlur={(e) => value === "" && !e.currentTarget.contains(e.relatedTarget) && onExpand(false)}
        className={`group relative @2xl:block @2xl:w-52 @2xl:flex-none @4xl:w-72 ${expanded ? "block min-w-0 flex-1" : "hidden"}`}
      >
        <span className="sr-only">{label}</span>
        <Search
          size={15}
          className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted"
          aria-hidden="true"
        />
        <input
          ref={inputRef}
          type="text"
          role="searchbox"
          aria-label={label}
          placeholder={label}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              onClear();
              e.currentTarget.blur();
            }
          }}
          className={`h-9 w-full rounded-lg border border-line bg-transparent pl-8 ${onContent && !content ? "pr-24" : "pr-16"} text-base text-ink placeholder:text-muted hover:border-ink/25 focus:border-accent sm:text-sm`}
        />
        {onContent && (
          <button
            type="button"
            aria-label="Search by content"
            aria-pressed={content}
            title={content ? "Searching by what is in the photos; click to search names" : "Search by what is in the photos, like “dog on a beach”"}
            onMouseDown={(e) => e.preventDefault()}
            onClick={onContent}
            className={`absolute ${content ? "right-8" : "right-15"} top-1 inline-flex h-7 w-7 items-center justify-center rounded-md transition-colors ${
              content ? "bg-accent/15 text-accent" : "text-muted hover:bg-ink/5 hover:text-ink"
            }`}
          >
            <ScanSearch size={15} aria-hidden="true" />
          </button>
        )}
        {!content && <button
          type="button"
          aria-label="Fuzzy search"
          aria-pressed={fuzzy}
          title={`Fuzzy search is ${fuzzy ? "on" : "off"}: ${fuzzy ? "names close to what you type match too" : "words have to be in the name as typed"}`}
          // The cursor stays in the box.
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => onFuzzy(!fuzzy)}
          className={`absolute right-8 top-1 inline-flex h-7 w-7 items-center justify-center rounded-md text-base leading-none transition-colors ${
            fuzzy ? "bg-accent/15 text-accent" : "text-muted hover:bg-ink/5 hover:text-ink"
          }`}
        >
          <span aria-hidden="true">≈</span>
        </button>}
        {value ? (
          <button
            type="button"
            aria-label="Clear search"
            onClick={() => {
              onClear();
              onExpand(false);
            }}
            className="absolute right-1 top-1 inline-flex h-7 w-7 items-center justify-center rounded-md text-muted hover:text-ink"
          >
            <X size={14} />
          </button>
        ) : (
          <kbd className="pointer-events-none absolute right-2.5 top-1/2 hidden -translate-y-1/2 rounded border border-line px-1.5 font-sans text-[11px] leading-4 text-muted group-focus-within:hidden @4xl:block">
            /
          </kbd>
        )}
      </label>
    </>
  );
}

type Adds = { onUpload: () => void; onUploadFolder: () => void; onImport: () => void; onNewFolder: () => void };

const ADDS: { key: keyof Adds; label: string; hint: string; Icon: LucideIcon }[] = [
  { key: "onUpload", label: "Upload files", hint: "or drop them anywhere", Icon: Upload },
  { key: "onUploadFolder", label: "Upload folder", hint: "with everything inside", Icon: FolderUp },
  { key: "onImport", label: "Add from links", hint: "links, curl or torrents", Icon: LinkIcon },
  { key: "onNewFolder", label: "New folder", hint: "in this folder", Icon: FolderPlus },
];

/** The ways to add something, at the top of a folder. Says when it scrolls away, so the top bar can stand in. */
export function AddCards({ onVisible, ...adds }: Adds & { onVisible: (visible: boolean) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const report = useRef(onVisible);
  report.current = onVisible;
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    // Out of sight once it's behind the top bar. Also when hidden, on narrow pages.
    const observer = new IntersectionObserver(([e]) => report.current(e.isIntersecting), { rootMargin: "-72px 0px 0px" });
    observer.observe(el);
    return () => {
      observer.disconnect();
      report.current(false);
    };
  }, []);
  return (
    <div ref={ref} className="mt-5 hidden grid-cols-2 gap-3 @2xl:grid @5xl:grid-cols-4">
      {ADDS.map(({ key, label, hint, Icon }) => (
        <button
          key={key}
          type="button"
          onClick={adds[key]}
          className="group flex min-w-0 items-center gap-3 rounded-xl border border-line p-3 text-left transition-colors hover:border-ink/25 hover:bg-surface"
        >
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-ink/6 text-ink/80">
            <Icon size={18} aria-hidden="true" />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm">{label}</span>
            <span className="block truncate text-xs text-muted">{hint}</span>
          </span>
          <Plus size={16} className="shrink-0 self-start text-muted group-hover:text-ink" aria-hidden="true" />
        </button>
      ))}
    </div>
  );
}

/** The same, behind one button: in the top bar once the cards are out of sight, and floating on narrow pages. */
export function AddMenu({ floating = false, ...adds }: Adds & { floating?: boolean }) {
  return (
    <Menu
      label="Add to this folder"
      width="w-48"
      trigger={
        <>
          <Plus size={floating ? 22 : 16} aria-hidden="true" />
          {!floating && "Add"}
        </>
      }
      buttonClass={
        floating
          ? "inline-flex h-13 w-13 items-center justify-center rounded-2xl !bg-ink !text-paper shadow-xl shadow-black/30"
          : "inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg !bg-ink pl-2.5 pr-3.5 text-sm font-medium !text-paper transition-opacity hover:opacity-85"
      }
    >
      {(close) =>
        ADDS.map(({ key, label, Icon }) => (
          <MenuItem
            key={key}
            onSelect={() => {
              close();
              adds[key]();
            }}
          >
            <Icon size={16} />
            {label}
          </MenuItem>
        ))
      }
    </Menu>
  );
}

/** One tab per sort of thing in the listing. Scrolls sideways rather than wrapping. */
export function FilterTabs({
  counts,
  total,
  value,
  onChange,
}: {
  counts: [Category, number][];
  total: number;
  value: Category | null;
  onChange: (value: Category | null) => void;
}) {
  const tabs: [Category | null, string, number][] = [
    [null, "All", total],
    ...counts.map(([c, n]) => [c, CATEGORY_LABELS[c], n] as [Category, string, number]),
  ];
  return (
    <div role="group" aria-label="Show" className="no-scrollbar -my-1 flex min-w-0 flex-1 gap-0.5 overflow-x-auto py-1">
      {tabs.map(([c, label, n]) => (
        <button
          key={label}
          type="button"
          aria-pressed={value === c}
          onClick={() => onChange(c)}
          className={`inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-2.5 text-[13px] transition-colors -outline-offset-2 ${value === c ? "bg-ink/9 text-ink" : "text-muted hover:text-ink"}`}
        >
          {label}
          <span className="text-xs tabular-nums text-muted">{n.toLocaleString()}</span>
        </button>
      ))}
    </div>
  );
}

/** From which width of the page a button in the selection bar shows its label. */
const LABEL = { always: "", early: "hidden @2xl:inline", middle: "hidden @3xl:inline", late: "hidden @5xl:inline" };
type LabelFrom = keyof typeof LABEL;
const BAR_BUTTON =
  "inline-flex h-9 shrink-0 items-center gap-2 rounded-lg px-2.5 text-sm transition-colors hover:bg-ink/7 disabled:opacity-45 @max-sm:px-1.5";

/** One thing to do with the selection. A label that may be hidden is its tooltip too; one always there needn't be said twice. */
export function BarButton({ Icon, label, from = "always", title = from === "always" ? undefined : label, danger = false, onClick }: {
  Icon: LucideIcon;
  label: string;
  title?: string;
  from?: LabelFrom;
  danger?: boolean;
  onClick: () => void;
}) {
  return (
    <button type="button" onClick={onClick} aria-label={label} title={title} className={`${BAR_BUTTON} ${danger ? "text-danger hover:bg-danger/12" : ""}`}>
      <Icon size={16} className="shrink-0" aria-hidden="true" />
      <span className={`max-w-56 truncate ${LABEL[from]}`}>{label}</span>
    </button>
  );
}

/** The bar in the dock while something is selected: how many, and what is in it.
 * One row, unless it may `wrap`. */
export function SelectionFrame({ count, onClear, wrap = false, children }: { count: number; onClear: () => void; wrap?: boolean; children: ReactNode }) {
  return (
    <div
      role="toolbar"
      aria-label="Selection"
      className={`flex max-w-full items-center rounded-2xl border border-line bg-surface p-1.5 shadow-xl shadow-black/25 ${wrap ? "flex-wrap" : ""}`}
    >
      <button type="button" onClick={onClear} aria-label="Clear selection" title="Clear selection (Esc)" className={`${ICON_BUTTON} !h-9 !w-9`}>
        <X size={17} />
      </button>
      <span className="whitespace-nowrap pl-1 pr-3 text-sm tabular-nums @max-sm:pl-0 @max-sm:pr-2" aria-live="polite">
        {count.toLocaleString()}
        <span className={wrap ? "" : "@max-md:sr-only"}> selected</span>
      </span>
      <span className="mr-1 h-5 w-px shrink-0 bg-line" aria-hidden="true" />
      {children}
    </div>
  );
}

/** Has the server make a zip of the items and hands it to the browser. */
export async function downloadZip(drive: string, items: Entry[], name: string) {
  const { url } = await api.createZip(drive, items.map((e) => e.id), name);
  const link = document.createElement("a");
  link.href = url;
  link.click();
}

/** "Rewrite in new format", shown only once the server says these items (folders'
 * contents included) still have pieces in the old format. Asks when the menu
 * opens, so a file rewritten since (by a rewrite, or by being read) drops it. */
export function RewriteMenuItem({ drive, entries, onSelect }: { drive: string; entries: Entry[]; onSelect: () => void }) {
  const ids = entries.map((e) => e.id);
  const totals = useQuery({
    queryKey: ["chunks", drive, "totals", ids.join(",")],
    queryFn: () => api.chunkTotals(drive, ids),
    enabled: ids.length > 0,
    staleTime: 0,
  });
  if (!totals.data || totals.data.legacy === 0) return null;
  return (
    <MenuItem onSelect={onSelect}>
      <Layers size={16} />
      Rewrite in new format
    </MenuItem>
  );
}

/** What can be done with the files selected. Its labels go when there's no room for them, and it never wraps. */
export function SelectionBar({
  drive,
  chosen,
  allSelected,
  onSelectAll,
  onInvert,
  onClear,
  onDownloadZip,
  onRename,
  onBulkRename,
  onMove,
  onTrash,
  onDelete,
  onStar,
  onAddToAlbum,
  onRewrite,
  extra,
  extraItems,
}: {
  drive: string;
  chosen: Entry[];
  /** With `onSelectAll`, which goes once all are. */
  allSelected?: boolean;
  onSelectAll?: () => void;
  onInvert?: () => void;
  onClear: () => void;
  onDownloadZip: () => void;
  onRename: () => void;
  onBulkRename: () => void;
  onMove: () => void;
  onTrash: () => void;
  /** Delete for good, offered while Shift is held. */
  onDelete: () => void;
  /** Stars the selection, or takes the stars off when all of it is starred. */
  onStar: () => void;
  /** Left out when nothing selected is a photo or video. */
  onAddToAlbum?: () => void;
  /** Rewrite the selection's old-format chunks (folders' contents included);
   * left out when the drive has none. */
  onRewrite?: () => void;
  /** The page's own buttons (`BarButton`s from "middle"), after Move; the others then lose their labels sooner. */
  extra?: ReactNode;
  /** The page's own rows, first in the menu. */
  extraItems?: (close: () => void) => ReactNode;
}) {
  const from = extra ? "late" : "early";
  const one = chosen.length === 1 ? chosen[0] : null;
  const allStarred = chosen.every((e) => e.starred);
  const shift = useShiftHeld();
  return (
    <SelectionFrame count={chosen.length} onClear={onClear}>
      {one?.kind === "file" ? (
        <a href={api.fileUrl(drive, one.id)} download={one.name} aria-label="Download" title="Download" className={BAR_BUTTON}>
          <Download size={16} aria-hidden="true" />
          <span className={LABEL[from]}>Download</span>
        </a>
      ) : (
        <BarButton Icon={Download} label="Download zip" title="Download as one zip" from={from} onClick={onDownloadZip} />
      )}
      <BarButton
        Icon={Pencil}
        label={one ? "Rename" : "Rename all"}
        title={one ? "Rename (F2)" : "Rename them all at once: find and replace, numbering, patterns (F2)"}
        from={from}
        onClick={one ? onRename : onBulkRename}
      />
      <BarButton Icon={FolderInput} label="Move" from={from} onClick={onMove} />
      {extra}
      <BarButton
        Icon={Trash2}
        label={shift ? "Delete permanently" : "Trash"}
        title={shift ? "Delete permanently (Shift+Del)" : "Move to trash (Del); hold Shift to delete permanently"}
        from={from}
        danger
        onClick={shift ? onDelete : onTrash}
      />
      <Menu label="More for the selection" buttonClass={`${ICON_BUTTON} !h-9 !w-9`}>
        {(close) => {
          const pick = (action: () => void) => () => {
            close();
            action();
          };
          return (
            <>
              {extraItems?.(close)}
              {onSelectAll && !allSelected && (
                <MenuItem onSelect={pick(onSelectAll)}>
                  <SquareCheck size={16} />
                  Select all
                </MenuItem>
              )}
              {onInvert && (
                <MenuItem onSelect={pick(onInvert)}>
                  <SquareDashed size={16} />
                  Invert selection
                </MenuItem>
              )}
              {onAddToAlbum && (
                <MenuItem onSelect={pick(onAddToAlbum)}>
                  <ImagePlus size={16} />
                  Add to album
                </MenuItem>
              )}
              <MenuItem onSelect={pick(onStar)}>
                {allStarred ? <StarOff size={16} /> : <Star size={16} />}
                {allStarred ? "Remove from starred" : "Add to starred"}
              </MenuItem>
              {one && (
                <MenuItem onSelect={pick(onBulkRename)}>
                  <PencilRuler size={16} />
                  Advanced rename
                </MenuItem>
              )}
              {onRewrite && <RewriteMenuItem drive={drive} entries={chosen} onSelect={pick(onRewrite)} />}
            </>
          );
        }}
      </Menu>
    </SelectionFrame>
  );
}

const SHORTCUTS: [string[], string][] = [
  [["↑", "↓", "←", "→"], "Move the highlight"],
  [["Shift", "arrows"], "Select a range"],
  [["Enter"], "Open"],
  [["Space"], "Select"],
  [["Ctrl", "A"], "Select everything"],
  [["Ctrl", "click"], "Select several"],
  [["Esc"], "Clear the selection"],
  [["Backspace"], "Go up a folder"],
  [["F2"], "Rename, one or several"],
  [["Delete"], "Move to trash"],
  [["Shift", "Delete"], "Delete permanently"],
  [["/"], "Search"],
  [["A–Z"], "Jump to a name"],
  [["[", "]"], "Previous or next file, in the viewer"],
  [["?"], "Show these shortcuts"],
];

export function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Keyboard shortcuts" onClose={onClose}>
      <dl className="divide-y divide-line text-sm">
        {SHORTCUTS.map(([keys, what]) => (
          <div key={what} className="flex items-center justify-between gap-4 py-2">
            <dt className="text-muted">{what}</dt>
            <dd className="flex gap-1">
              {keys.map((k) => (
                <kbd key={k} className="rounded-md border border-line bg-paper px-1.5 py-0.5 font-sans text-xs">
                  {k}
                </kbd>
              ))}
            </dd>
          </div>
        ))}
      </dl>
      <p className="mt-3 text-xs text-muted">On a Mac, use ⌘ instead of Ctrl.</p>
    </Dialog>
  );
}
