import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CircleHelp,
  Download,
  Eye,
  EyeOff,
  Film,
  Folder,
  FolderInput,
  HardDrive,
  Images,
  Info,
  KeyRound,
  Copy,
  Fingerprint,
  Layers,
  Lock,
  LockOpen,
  MoreHorizontal,
  Music,
  Network,
  PanelRight,
  Pencil,
  RefreshCw,
  SearchX,
  ShieldPlus,
  Star,
  StarOff,
  Trash2,
  Upload,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { api, ApiError, type Crumb, type DriveInfo, type Entry, type FileInfo } from "../api";
import { infoKey } from "../fileinfo";
import { musicUrl } from "../music/links";
import {
  DeleteDriveDialog,
  DrivePasswordDialog,
  HashDialog,
  RecoveryKeyDialog,
  ReformatDialog,
  RenameDriveDialog,
  RewriteToast,
  WebDavDialog,
  type PasswordAction,
} from "../components/driveDialogs";
import { AddCards, AddMenu, Breadcrumbs, FilterTabs, RewriteMenuItem, SearchBox, SelectionBar, ShortcutsDialog } from "../components/browserBars";
import { AddToAlbumDialog, hiddenKey, useHideFolder } from "../components/albums";
import { usePeopleHere } from "../components/people";
import { DetailsDialog, DetailsPanel } from "../components/details";
import { BulkRenameDialog, type Renamed } from "../components/BulkRenameDialog";
import { DeleteNodeDialog, MoveDialog, NameDialog } from "../components/fileDialogs";
import { GridView, ListingSkeleton, ListView, type ListingHandle, type ListingProps } from "../components/listing";
import { DeleteMenuItem, Menu, MENU_ROW, MenuDivider, MenuItem } from "../components/menu";
import { Dock, Page, Toast, Topbar } from "../components/shell";
import { SortMenu } from "../components/SortMenu";
import { Viewer } from "../components/viewer";
import { Button, ErrorNote, ICON_BUTTON, TileSizeToggle, useSavedTileSize, useSavedView, ViewToggle } from "../components/ui";
import { LinksDialog } from "../components/LinksDialog";
import { pickedFromInput, readDropped, useUploads, type Picked } from "../components/uploads";
import { category, countCategories, type Category } from "../filters";
import { refreshSoon } from "../refresh";
import type { RenameItem } from "../rename";
import { useFuzzySearch, useSavedFlag } from "../saved";
import {
  canSheet, checkOldFormat, doneWaiting, FIRST_LEVELS, forgetSheets, isOldFormat, makeStoredSheets, rewrittenVideos,
  sheetsAfterRewrite, useWaitingForRewrite, type Waiting,
} from "../sheets";
import { startMeasuring, useDebug } from "../debug";
import { DEFAULT_SORT, sortByColumn, sortEntries, useSavedSort, type Sort } from "../sorting";
import { driveUrl, duplicatesUrl, formatSize, peopleUrl, previewKind, trashUrl } from "../format";
import {
  forgetThumbnails, hasNoCover, hasNoTags, hasSongInfo, inMakeLane, makeThumbnail, MAKE_PARALLEL, readSongDetails,
  regenerateThumbnail,
} from "../thumbs";

type Open =
  | { type: "newFolder" }
  | { type: "links" }
  | { type: "rename"; entry: Entry }
  | { type: "bulkRename"; items: RenameItem[]; others: Map<string | null, Set<string>> }
  | { type: "move"; entries: Entry[] }
  | { type: "delete"; entries: Entry[] }
  | { type: "preview"; entry: Entry }
  | { type: "details"; entry: Entry }
  | { type: "password"; action: PasswordAction }
  | { type: "recoveryKey"; recoveryKey: string }
  | { type: "renameDrive" }
  | { type: "deleteDrive" }
  | { type: "webdav" }
  | { type: "reformat" }
  | { type: "hashes" }
  | { type: "shortcuts" }
  | { type: "addToAlbum"; entries: Entry[] }
  | null;

/** Where a search result lives, e.g. "Photos › Trips › Italy". */
function where(drive: string, path: Crumb[]): string {
  return [drive, ...path.map((c) => c.name)].join(" › ");
}

/** The search as the URL has it. Clearing it forgets that it was widened to the whole drive. */
function searchParams(typed: string, wide: boolean): Record<string, string> {
  const q = typed.trim();
  if (!q) return {};
  return wide ? { q, in: "drive" } : { q };
}

/** "6 folders, 14 files, 8.1 MB". */
function summarize(entries: Entry[]): string {
  const files = entries.filter((e) => e.kind === "file");
  const folders = entries.length - files.length;
  const parts = [];
  if (folders) parts.push(`${folders.toLocaleString()} ${folders === 1 ? "folder" : "folders"}`);
  if (files.length) {
    parts.push(`${files.length.toLocaleString()} ${files.length === 1 ? "file" : "files"}`);
    parts.push(formatSize(files.reduce((sum, e) => sum + e.size, 0)));
  }
  return parts.join(", ") || "Empty";
}

/** In place of a listing there is nothing in. */
function Empty({ icon, title, children }: { icon: ReactNode; title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center px-4 py-20 text-center">
      <span className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink/6 text-muted">{icon}</span>
      <p className="mt-4 max-w-full break-words text-sm font-medium">{title}</p>
      {children && <p className="mt-1 max-w-sm text-pretty text-sm text-muted">{children}</p>}
    </div>
  );
}

/** Shortcuts stay off while typing, but not while a selection checkbox has focus. */
const typingIn = (target: EventTarget | null) => {
  if (target instanceof HTMLInputElement) return !["checkbox", "radio", "button", "submit"].includes(target.type);
  return target instanceof HTMLElement && (target.isContentEditable || ["TEXTAREA", "SELECT"].includes(target.tagName));
};

/** A folder, search results, or (`starred`) what is starred in the drive. */
export default function BrowserPage({ starred = false }: { starred?: boolean }) {
  const { drive = "", folderId } = useParams();
  const parent = folderId ?? null;
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const uploads = useUploads();

  const [open, setOpen] = useState<Open>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const debug = useDebug();
  /** The last bulk rename, until something else happens, so it can be undone. */
  const [undoable, setUndoable] = useState<Renamed[] | null>(null);
  /** What was last moved to the trash, and from which drive, so it can be put back. */
  const [trashed, setTrashed] = useState<{ drive: string; entries: Entry[] } | null>(null);
  const [dragging, setDragging] = useState(false);
  const [filter, setFilter] = useState<Category | null>(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const [fuzzy, setFuzzy] = useFuzzySearch();
  /** The cards for adding files are in view, so the top bar needn't offer it too. */
  const [cardsInView, setCardsInView] = useState(true);
  const [view, changeView] = useSavedView("tgdrive.view");
  const [tileSize, changeTileSize] = useSavedTileSize("tgdrive.tileSize");
  const [folderSort, setFolderSort] = useSavedSort();
  /** Search results come ranked by relevance (null) unless a sort is picked; that choice lasts the search. */
  const [searchSort, setSearchSort] = useState<Sort | null>(null);
  const [showDetails, setShowDetails] = useSavedFlag("tgdrive.details");
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const anchor = useRef<number | null>(null);
  /** The item the keyboard is on (highlighted, not necessarily selected). */
  const [cursor, setCursor] = useState<string | null>(null);
  /** Set when the cursor moves by keyboard, so the item scrolls into view. */
  const reveal = useRef(false);
  const listingHandle = useRef<ListingHandle>(null);
  /** Type-ahead: letters typed in quick succession jump to a name starting with them. */
  const typeahead = useRef({ text: "", at: 0 });
  /** The folder just left, to land on it when its parent opens. */
  const lastFolder = useRef<string | null>(null);
  const returnTo = useRef<string | null>(null);
  const dragDepth = useRef(0);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);

  // The search lives in the URL, so Back returns to the results after opening one.
  const [params, setParams] = useSearchParams();
  const query = (params.get("q") ?? "").trim();
  /** The folder a search stays inside, at any depth; null for the whole drive, which `?in=drive` widens it to. */
  const wide = params.get("in") === "drive";
  const scope = wide ? null : parent;
  const [typed, setTyped] = useState(query);
  // Follow the URL (Back, opening a folder) without undoing a space typed between words.
  useEffect(() => setTyped((t) => (t.trim() === query ? t : query)), [query]);
  useEffect(() => {
    if (typed.trim() === query) return;
    const timer = setTimeout(() => setParams(searchParams(typed, wide), { replace: true }), 250);
    return () => clearTimeout(timer);
  }, [typed, query, wide, setParams]);
  const searching = query !== "";
  /** Items from all over the drive stand in for the folder: search results, or what is starred. */
  const gathered = searching || starred;
  useEffect(() => {
    if (!searching) setSearchSort(null);
  }, [searching]);
  const sort = gathered ? searchSort : folderSort;
  const changeSort = (next: Sort) => (gathered ? setSearchSort(next) : setFolderSort(next));

  const listing = useQuery({ queryKey: ["nodes", drive, parent], queryFn: () => api.list(drive, parent) });
  // Under "nodes", so every change that refreshes the folder refreshes the results too.
  const search = useQuery({
    queryKey: ["nodes", drive, "search", query, scope, fuzzy],
    queryFn: () => api.search(drive, query, scope, fuzzy),
    enabled: searching,
    placeholderData: keepPreviousData,
  });
  // Under "nodes" too, so starring, renaming or moving anything refreshes it.
  const starredList = useQuery({
    queryKey: ["nodes", drive, "starred"],
    queryFn: () => api.starredNodes(drive),
    enabled: starred && !searching,
  });
  const drives = useQuery({ queryKey: ["drives"], queryFn: api.drives });
  // Folders hidden from the gallery, for their menus to offer showing them again.
  const galleryHidden = useQuery({ queryKey: hiddenKey(drive), queryFn: () => api.galleryHidden(drive), enabled: !!drive });
  const hideFolder = useHideFolder(drive);
  // Older-format pieces left in the drive. New uploads are all in the current
  // format, so once none are left (and no rewrite is unfinished) the rewrite
  // options are hidden. RewriteToast keeps this fresh while a rewrite runs.
  const reformat = useQuery({ queryKey: ["reformat", drive], queryFn: () => api.reformat(drive) });
  const reformatJob = reformat.data?.job;
  const hasLegacy = (reformat.data?.legacy ?? 0) > 0 || (!!reformatJob && reformatJob.state !== "done");
  const info = drives.data?.find((d) => d.name === drive);
  const status = listing.error instanceof ApiError ? listing.error.status : null;
  const driveLocked = listing.error instanceof ApiError && listing.error.locked === "drive";

  // The drive was locked elsewhere or timed out: ask for its password, then come back here.
  // (A locked vault is handled above the router, by the login screen.)
  const settled = !listing.isFetching;
  useEffect(() => {
    if (driveLocked && settled) {
      navigate("/", { replace: true, state: { unlock: drive, from: location.pathname } });
    }
  }, [driveLocked, settled, drive, location.pathname, navigate]);

  // Uploads left unfinished (a closed tab, a reload) show up once the drive opens, to resume or discard.
  const opened = listing.isSuccess;
  const { adopt } = uploads;
  useEffect(() => {
    if (opened) adopt(drive);
  }, [opened, drive, adopt]);

  // Navigation is a transition: dropping the old name's cache any sooner would refetch it under that name.
  const renamedFrom = useRef<string | null>(null);
  useEffect(() => {
    const old = renamedFrom.current;
    if (old === null || old === drive) return;
    renamedFrom.current = null;
    queryClient.removeQueries({ queryKey: ["nodes", old] });
    forgetThumbnails(old);
  }, [drive, queryClient]);

  // Making a folder's thumbnails or video previews, or reading its songs' tags, a few files at a time. Leaving the folder stops it.
  // `progress` is files finished plus how far along those being worked on are, out of `total`.
  const [making, setMaking] = useState<{ what: string; Icon: LucideIcon; done: number; total: number; progress: number } | null>(null);
  const makingRun = useRef<AbortController | null>(null);

  useEffect(() => {
    setNotice(null);
    setUndoable(null);
    setSelected(new Set());
    setCursor(null);
    setFilter(null);
    anchor.current = null;
    returnTo.current = lastFolder.current;
    lastFolder.current = parent;
    return () => {
      makingRun.current?.abort();
      makingRun.current = null;
      setMaking(null);
    };
  }, [drive, parent, query, scope]);

  // While searching, results stand in for the folder: selection and actions work the same.
  const results = useMemo(
    () => (searching ? (search.data?.results ?? []) : starred ? (starredList.data?.entries ?? []) : []),
    [searching, starred, search.data, starredList.data],
  );
  const locations = new Map<string, Crumb[]>(results.map((r) => [r.id, r.path]));
  /** All of the folder, or of the results. `entries` is what the tabs leave of it. */
  const everything: Entry[] = useMemo(() => {
    const raw = gathered ? results : (listing.data?.entries ?? []);
    if (sort) return sortEntries(raw, sort);
    // By relevance (or newest star): kept in the server's order, but folders still come first.
    return [...raw.filter((e) => e.kind === "dir"), ...raw.filter((e) => e.kind !== "dir")];
  }, [gathered, results, listing.data, sort]);
  const counts = useMemo(() => countCategories(everything), [everything]);
  // The last of its kind may have been deleted, or moved.
  const shownFilter = counts.some(([c]) => c === filter) ? filter : null;
  const entries = useMemo(
    () => (shownFilter ? everything.filter((e) => category(e) === shownFilter) : everything),
    [everything, shownFilter],
  );
  const summary = useMemo(() => summarize(everything), [everything]);
  const crumbs = listing.data?.path ?? [];
  const chosen = entries.filter((e) => selected.has(e.id));
  const pathOf = (entry: Entry) => locations.get(entry.id) ?? crumbs;
  const selecting = chosen.length > 0;

  const cursorIndex = cursor === null ? -1 : entries.findIndex((e) => e.id === cursor);
  const cursorEntry = cursorIndex >= 0 ? entries[cursorIndex] : null;
  /** What an action applies to: the selection, or else the highlighted item. */
  const targets = selecting ? chosen : cursorEntry ? [cursorEntry] : [];

  // Come by a link to where an item is (its path in Details): highlight the item.
  const show = (location.state as { show?: string } | null)?.show;
  useEffect(() => {
    if (!show) return;
    setFilter(null);
    returnTo.current = show;
  }, [show, location.key]);

  // Back in a folder's parent: highlight the folder just left, as file managers do.
  useEffect(() => {
    const id = returnTo.current;
    if (id === null || gathered || !entries.some((e) => e.id === id)) return;
    returnTo.current = null;
    reveal.current = true;
    setCursor(id);
  }, [entries, gathered, location.key]);

  useEffect(() => {
    if (!reveal.current || cursor === null) return;
    reveal.current = false;
    if (cursorIndex >= 0) listingHandle.current?.reveal(cursorIndex);
  }, [cursor, cursorIndex]);

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
  const close = () => setOpen(null);
  const clearSelection = () => {
    setSelected(new Set());
    anchor.current = null;
  };

  function toggle(index: number, range: boolean) {
    const id = entries[index].id;
    setSelected((prev) => {
      const next = new Set(prev);
      if (range && anchor.current !== null) {
        const [from, to] = anchor.current < index ? [anchor.current, index] : [index, anchor.current];
        for (let i = from; i <= to; i += 1) next.add(entries[i].id);
      } else if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    if (!range) anchor.current = index;
  }

  /** While anything is selected, or with Ctrl/Cmd held, a click selects instead of opening. */
  const claimClick = (index: number) => (e: MouseEvent) => {
    setCursor(entries[index].id);
    if (selecting || e.ctrlKey || e.metaKey || e.shiftKey) {
      e.preventDefault();
      toggle(index, e.shiftKey);
    }
  };

  /** What clicking it does, without the click: folders open, files preview or download. */
  function openEntry(entry: Entry) {
    if (entry.kind === "dir") navigate(driveUrl(drive, entry.id));
    else if (previewKind(entry.name, entry.size)) setOpen({ type: "preview", entry });
    else {
      const link = document.createElement("a");
      link.href = api.fileUrl(drive, entry.id);
      link.download = entry.name;
      link.click();
    }
  }

  function goUp() {
    if (gathered || parent === null) return;
    navigate(driveUrl(drive, crumbs.length > 1 ? crumbs[crumbs.length - 2].id : null));
  }

  function rowsAway(dir: 1 | -1, rows: number): number {
    let at = cursorIndex;
    for (let n = 0; n < rows; n += 1) at = listingHandle.current?.rowAway(dir, at) ?? at;
    return at;
  }

  /** Moves the highlight; with Shift, the selection stretches from where it started to here. */
  function moveCursor(to: number, extend: boolean) {
    if (entries.length === 0) return;
    const index = Math.min(Math.max(to, 0), entries.length - 1);
    if (extend) {
      const from = anchor.current ?? (cursorIndex >= 0 ? cursorIndex : index);
      anchor.current = from;
      const [a, b] = from < index ? [from, index] : [index, from];
      setSelected(new Set(entries.slice(a, b + 1).map((x) => x.id)));
    }
    reveal.current = true;
    setCursor(entries[index].id);
    // Enter and Space are now for the highlighted item, not a button used before.
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
  }

  function jumpToTyped(key: string) {
    const now = Date.now();
    const t = typeahead.current;
    t.text = now - t.at < 800 ? t.text + key.toLocaleLowerCase() : key.toLocaleLowerCase();
    t.at = now;
    // A repeated single letter steps through the names starting with it.
    const cycling = t.text.length > 1 && [...t.text].every((c) => c === t.text[0]);
    const prefix = cycling ? t.text[0] : t.text;
    const start = cursorIndex < 0 ? 0 : cycling || t.text.length === 1 ? cursorIndex + 1 : cursorIndex;
    for (let k = 0; k < entries.length; k += 1) {
      const i = (start + k) % entries.length;
      if (entries[i].name.toLocaleLowerCase().startsWith(prefix)) return moveCursor(i, false);
    }
  }

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (open || typingIn(e.target) || document.querySelector("dialog[open]")) return;
      const mod = e.ctrlKey || e.metaKey;
      // Enter and Space on a focused button or link belong to it.
      const onControl =
        e.target instanceof HTMLElement && e.target !== document.body && e.target.closest("a, button, summary, input, [role=menu]");
      const page = view === "grid" ? 3 : 10;
      const here = cursorIndex;
      // The first arrow press lands on the first item (or the last, going up) rather than skipping it.
      const step = (by: number) => (here < 0 ? (by > 0 ? 0 : entries.length - 1) : here + by);
      const stepRows = (dir: 1 | -1, rows: number) => (here < 0 ? step(dir) : rowsAway(dir, rows));
      if (e.key === "/") {
        e.preventDefault();
        setSearchOpen(true);
        requestAnimationFrame(() => searchInput.current?.focus());
      } else if (e.key === "?") {
        e.preventDefault();
        setOpen({ type: "shortcuts" });
      } else if (mod && e.key.toLowerCase() === "a" && entries.length > 0) {
        e.preventDefault();
        setSelected(new Set(entries.map((x) => x.id)));
      } else if (e.key === "Escape" && (selecting || cursor !== null)) {
        if (selecting) clearSelection();
        else setCursor(null);
      } else if (e.key === "ArrowUp" && e.altKey) {
        e.preventDefault();
        goUp();
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        moveCursor(stepRows(e.key === "ArrowDown" ? 1 : -1, 1), e.shiftKey);
      } else if ((e.key === "ArrowRight" || e.key === "ArrowLeft") && view === "grid" && !e.altKey) {
        e.preventDefault();
        moveCursor(step(e.key === "ArrowRight" ? 1 : -1), e.shiftKey);
      } else if (e.key === "Home" || e.key === "End") {
        e.preventDefault();
        moveCursor(e.key === "Home" ? 0 : entries.length - 1, e.shiftKey);
      } else if (e.key === "PageDown" || e.key === "PageUp") {
        e.preventDefault();
        moveCursor(stepRows(e.key === "PageDown" ? 1 : -1, page), e.shiftKey);
      } else if (e.key === "Enter" && cursorEntry && !onControl) {
        e.preventDefault();
        openEntry(cursorEntry);
      } else if (e.key === " " && cursorEntry && !onControl) {
        e.preventDefault();
        toggle(cursorIndex, e.shiftKey);
      } else if ((e.key === "Delete" || (e.key === "Backspace" && selecting)) && targets.length > 0) {
        e.preventDefault();
        if (e.shiftKey) setOpen({ type: "delete", entries: targets });
        else void moveToTrash(targets);
      } else if (e.key === "Backspace") {
        e.preventDefault();
        goUp();
      } else if (e.key === "F2" && targets.length > 0) {
        e.preventDefault();
        setOpen(targets.length === 1 ? { type: "rename", entry: targets[0] } : { type: "bulkRename", ...renameItems(targets) });
      } else if (e.key.length === 1 && !mod && !e.altKey && e.key !== " " && entries.length > 0) {
        jumpToTyped(e.key);
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  function addFiles(files: Picked[], emptyFolders: string[][] = []) {
    if (files.length > 0 || emptyFolders.length > 0) uploads.enqueue(drive, parent, files, emptyFolders);
  }

  // Dropped anywhere in the window, the sidebar included: a miss would make the browser open the file.
  useEffect(() => {
    const hasFiles = (e: DragEvent) => !!e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files");
    function onEnter(e: DragEvent) {
      if (!hasFiles(e)) return;
      dragDepth.current += 1;
      setDragging(true);
    }
    function onLeave(e: DragEvent) {
      if (!hasFiles(e)) return;
      dragDepth.current = Math.max(0, dragDepth.current - 1);
      if (dragDepth.current === 0) setDragging(false);
    }
    function onOver(e: DragEvent) {
      if (hasFiles(e)) e.preventDefault();
    }
    function onDrop(e: DragEvent) {
      if (!e.dataTransfer || !hasFiles(e)) return;
      e.preventDefault();
      dragDepth.current = 0;
      setDragging(false);
      setNotice(null);
      // Folders are read in after the drop, so `parent` is captured now.
      const target = { drive, parent };
      readDropped(e.dataTransfer).then(
        ({ files, folders }) => {
          if (files.length > 0 || folders.length > 0) uploads.enqueue(target.drive, target.parent, files, folders);
        },
        () => setNotice("Some of what was dropped couldn't be read. Try choosing it with Upload instead."),
      );
    }
    window.addEventListener("dragenter", onEnter);
    window.addEventListener("dragleave", onLeave);
    window.addEventListener("dragover", onOver);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragenter", onEnter);
      window.removeEventListener("dragleave", onLeave);
      window.removeEventListener("dragover", onOver);
      window.removeEventListener("drop", onDrop);
    };
  });

  function leaveDrive() {
    queryClient.removeQueries({ queryKey: ["nodes", drive] });
    forgetThumbnails(drive);
    void queryClient.invalidateQueries({ queryKey: ["drives"] });
    navigate("/");
  }

  async function lockDrive() {
    await api.lock(drive).catch(() => undefined);
    leaveDrive();
  }

  /** Folders and multiple items arrive as one zip, named after a lone folder or the folder they are in. */
  async function downloadZip(items: Entry[]) {
    setNotice(null);
    try {
      const { url } = await api.createZip(
        drive,
        items.map((e) => e.id),
        crumbs.length ? crumbs[crumbs.length - 1].name : drive,
      );
      const link = document.createElement("a");
      link.href = url;
      link.click();
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : "The zip couldn't be started.");
    }
  }

  /** True once they are in the trash. */
  async function moveToTrash(items: Entry[]) {
    setNotice(null);
    let ok = false;
    try {
      await api.trashMany(
        drive,
        items.map((e) => e.id),
      );
      clearSelection();
      setTrashed({ drive, entries: items });
      ok = true;
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : "Couldn't move that to the trash.");
    }
    await Promise.all([refresh(), queryClient.invalidateQueries({ queryKey: ["trash", drive] })]);
    return ok;
  }

  /** Hides a folder from Photos, with the folders in it, or shows it again. */
  function toggleHidden(id: string, name: string) {
    const hidden = galleryHidden.data?.folders.some((f) => f.id === id) ?? false;
    void hideFolder(id, !hidden).then(
      () => setNotice(hidden ? `${name} shows in Photos again` : `${name} is hidden from Photos, with the folders in it`),
      (err) => setNotice(err instanceof Error ? err.message : "Couldn't change that."),
    );
  }

  /** Stars them, or takes their stars off. */
  async function setStar(items: { id: string }[], on: boolean) {
    setNotice(null);
    let ok = false;
    try {
      await api.starMany(
        drive,
        items.map((e) => e.id),
        on,
      );
      ok = true;
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : on ? "Couldn't star that." : "Couldn't take the star off.");
    }
    await refresh();
    return ok;
  }

  async function undoTrash(last: { drive: string; entries: Entry[] }) {
    setNotice(null);
    try {
      await api.restore(
        last.drive,
        last.entries.map((e) => e.id),
      );
      setTrashed(null);
    } catch (err) {
      setNotice(err instanceof ApiError ? `Couldn't undo: ${err.message}` : "Couldn't take that out of the trash.");
    }
    await Promise.all([refresh(), queryClient.invalidateQueries({ queryKey: ["trash", last.drive] })]);
  }

  /** Puts back the names a bulk rename replaced, if nothing has taken them since. */
  async function undoRename(renamed: Renamed[]) {
    setNotice(null);
    try {
      await api.renameMany(
        drive,
        renamed.map((r) => ({ id: r.id, name: r.from })),
      );
      setUndoable(null);
    } catch (err) {
      setNotice(err instanceof ApiError ? `Couldn't undo: ${err.message}` : "Couldn't undo the rename.");
    }
    await refresh();
  }

  /** What the bulk rename dialog needs: each item's folder, and the names there it mustn't take. */
  function renameItems(items: Entry[]) {
    const ids = new Set(items.map((e) => e.id));
    const list = items.map((entry) => {
      const path = gathered ? (locations.get(entry.id) ?? []) : crumbs;
      const last = path[path.length - 1];
      return { entry, parent: gathered ? (last?.id ?? null) : parent, parentName: last?.name ?? drive };
    });
    // Only the folder on screen is known in full; for search results the server checks.
    const others = new Map<string | null, Set<string>>();
    if (!gathered) others.set(parent, new Set(everything.filter((e) => !ids.has(e.id)).map((e) => e.name)));
    return { items: list, others };
  }

  /** Images, videos, comics, PDFs and audio (its cover art); others have nothing to draw one from. */
  const canThumbnail = (entry: Entry) =>
    entry.kind === "file" && ["image", "video", "comic", "pdf", "audio"].includes(previewKind(entry.name, entry.size) ?? "");

  const missingThumbnails = gathered ? [] : everything.filter((e) => canThumbnail(e) && !e.thumb && !hasNoCover(drive, e.id));

  // What is known of the songs here, in one request, to tell which have no details yet.
  const songIds = useMemo(
    () => (gathered ? [] : everything.filter((e) => e.kind === "file" && previewKind(e.name, e.size) === "audio").map((e) => e.id)),
    [gathered, everything],
  );
  const songsKey = ["songInfo", drive, parent, songIds];
  const songInfo = useQuery({
    queryKey: songsKey,
    queryFn: () => api.filesInfo(drive, songIds),
    enabled: songIds.length > 0,
    placeholderData: keepPreviousData,
  });
  const unreadSongs = songInfo.data
    ? everything.filter((e) => e.id in songInfo.data && !hasSongInfo(songInfo.data[e.id]) && !hasNoTags(drive, e.id))
    : [];

  /** Details found while reading a file (a song's tags), for the details panel and the count above. */
  const learned = (info: FileInfo, id: string) => {
    queryClient.setQueryData(infoKey(drive, id), info);
    queryClient.setQueryData<Record<string, FileInfo>>(songsKey, (old) => old && { ...old, [id]: info });
  };

  /** Videos with no preview sheets yet, other than those waiting to be rewritten. */
  const missingPreviews = gathered ? [] : everything.filter((e) => canSheet(e) && !e.sheet && !isOldFormat(drive, e.id));

  type Outcome = "done" | "bare" | "failed";
  type Job = {
    what: string;
    Icon: LucideIcon;
    /** Works on one file; "bare" when it has nothing to give (no cover art, no tags). */
    /** `progress` says how far along the file is, 0 to 1, for files that take a while. */
    step: (entry: Entry, signal: AbortSignal, progress: (fraction: number) => void) => Promise<Outcome>;
    notes: (failed: number, bare: number, total: number) => string[];
  };

  const THUMBNAILS: Job = {
    what: "Making thumbnails",
    Icon: Images,
    step: async (entry, signal) => {
      if (await makeThumbnail(drive, entry, signal, learned)) {
        refreshSoon(queryClient, drive);
        return "done";
      }
      return hasNoCover(drive, entry.id) ? "bare" : "failed";
    },
    notes: (failed, bare, total) => [
      failed ? `${failed} of ${total} files couldn't get a thumbnail.` : "",
      bare ? `${bare} audio ${bare === 1 ? "file has" : "files have"} no cover art.` : "",
    ],
  };

  const SONGS: Job = {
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
    what: exact ? "Making exact video previews" : "Making video previews",
    Icon: Film,
    step: (entry, signal, progress) =>
      inMakeLane(async (): Promise<Outcome> => {
        if (signal.aborted) return "failed";
        if (await checkOldFormat(drive, entry)) return "bare";
        const info = await makeStoredSheets(drive, entry, {
          upTo: FIRST_LEVELS,
          exact,
          signal,
          onProgress: progress,
        });
        if (!info) return "failed";
        queryClient.setQueryData(infoKey(drive, entry.id), info);
        refreshSoon(queryClient, drive);
        return "done";
      }),
    notes: (failed, bare, total) => [
      failed ? `${failed} of ${total} videos couldn't get a preview.` : "",
      bare === 1 ? "1 video is stored in the old format: it gets its preview once it's rewritten." : "",
      bare > 1 ? `${bare} videos are stored in the old format: they get their previews once they're rewritten.` : "",
    ],
  });
  const PREVIEWS = previewJob(false);

  /** Starts a run, unless one is going. Leaving the folder or Stop aborts it. */
  function startRun(job: Job, what = job.what): AbortController | null {
    if (makingRun.current) return null;
    const run = new AbortController();
    makingRun.current = run;
    setNotice(null);
    setMaking({ what, Icon: job.Icon, done: 0, total: 0, progress: 0 });
    return run;
  }

  function endRun(run: AbortController, note?: string) {
    if (run.signal.aborted) return;
    makingRun.current = null;
    setMaking(null);
    if (note) setNotice(note);
  }

  /** A few files at a time, so Telegram and the browser's connections stay free for browsing. */
  async function work(job: Job, todo: Entry[], run: AbortController) {
    // With TGDRIVE_DEBUG, what the run took and moved is said when it's over.
    const measured = debug ? await startMeasuring(drive, todo.map((e) => e.id)) : null;
    if (run.signal.aborted) return;
    const total = todo.length;
    const count = { done: 0, bare: 0, failed: 0 };
    let finished = 0;
    // How far along each file being worked on is.
    const partly = new Map<string, number>();
    const show = () => {
      if (run.signal.aborted) return;
      const progress = finished + [...partly.values()].reduce((a, b) => a + b, 0);
      setMaking({ what: job.what, Icon: job.Icon, done: finished, total, progress });
    };
    show();
    const rest = todo.values();   // shared: each worker takes the next file
    async function worker() {
      for (const entry of rest) {
        if (run.signal.aborted) return;
        const outcome = await job.step(entry, run.signal, (fraction) => {
          partly.set(entry.id, Math.min(1, Math.max(0, fraction)));
          show();
        });
        partly.delete(entry.id);
        if (run.signal.aborted) return;
        count[outcome] += 1;
        finished += 1;
        show();
      }
    }
    await Promise.all(Array.from({ length: MAKE_PARALLEL }, worker));
    const notes = job.notes(count.failed, count.bare, total).filter(Boolean);
    if (measured && !run.signal.aborted) notes.push(await measured(total));
    endRun(run, notes.join(" ") || undefined);
  }

  function runHere(job: Job, todo: Entry[]) {
    if (todo.length === 0) return;
    const run = startRun(job);
    if (run) void work(job, todo, run);
  }

  /** The same for every file under this folder, subfolders included. */
  async function runDeep(job: Job) {
    const run = startRun(job, "Looking through subfolders…");
    if (!run) return;
    let todo: Entry[];
    try {
      const { entries: files } = await api.tree(drive, parent);
      if (run.signal.aborted) return;
      if (job === THUMBNAILS) {
        todo = files.filter((e) => canThumbnail(e) && !e.thumb && !hasNoCover(drive, e.id));
      } else if (job === PREVIEWS) {
        todo = files.filter((e) => canSheet(e) && !e.sheet && !isOldFormat(drive, e.id));
      } else {
        const songs = files.filter((e) => previewKind(e.name, e.size) === "audio" && !hasNoTags(drive, e.id));
        const known: Record<string, FileInfo> = {};
        for (let i = 0; i < songs.length; i += 5000) {
          Object.assign(known, await api.filesInfo(drive, songs.slice(i, i + 5000).map((e) => e.id)));
          if (run.signal.aborted) return;
        }
        todo = songs.filter((e) => e.id in known && !hasSongInfo(known[e.id]));
      }
    } catch {
      return endRun(run, "The subfolders couldn't be looked through.");
    }
    if (todo.length === 0) {
      return endRun(run, job === THUMBNAILS
        ? "Everything here and in the subfolders already has a thumbnail."
        : job === PREVIEWS
          ? "Every video here and in the subfolders already has a preview."
          : "Every song here and in the subfolders already has its details.");
    }
    await work(job, todo, run);
  }

  function stopMakingThumbnails() {
    if (afterRewrite.current && afterRewrite.current.run === makingRun.current) {
      doneWaiting(drive, afterRewrite.current.waiting);
      afterRewrite.current = null;
    }
    makingRun.current?.abort();
    makingRun.current = null;
    setMaking(null);
  }

  async function remakeThumbnail(entry: Entry) {
    setNotice(null);
    const made = await regenerateThumbnail(drive, entry, learned);
    void refresh();
    if (made) return;
    setNotice(
      hasNoCover(drive, entry.id)
        ? `${entry.name} has no cover art.`
        : `A thumbnail couldn't be made for ${entry.name}.`,
    );
  }

  /** Throws a video's preview sheets away and makes its first levels again. */
  async function remakePreview(entry: Entry, exact = false) {
    setNotice(null);
    try {
      await api.deleteSheets(drive, entry.id);
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : `The preview of ${entry.name} couldn't be removed.`);
      return;
    }
    forgetSheets(drive, entry.id);
    queryClient.setQueryData<FileInfo>(infoKey(drive, entry.id), (old) => {
      if (!old) return old;
      const { sheets: _gone, ...rest } = old;
      return rest;
    });
    runHere(exact ? previewJob(true) : PREVIEWS, [{ ...entry, sheet: false }]);
  }

  // Videos asked to be rewritten get their previews once no rewrite is running:
  // when it finishes, or the next time the drive is open if this tab wasn't.
  // Only the server's word since they were asked for counts, so a rewrite that
  // has just been started isn't taken for one that's over.
  const waitingVideos = useWaitingForRewrite(drive);
  const rewriting = !!reformatJob && reformatJob.state !== "done";
  const rewriteSettled = !reformat.isFetching && reformat.dataUpdatedAt > (waitingVideos?.since ?? 0);
  const afterRewrite = useRef<{ run: AbortController; waiting: Waiting } | null>(null);
  useEffect(() => {
    if (!waitingVideos || rewriting || !rewriteSettled || making) return;
    void previewsAfterRewrite(waitingVideos);
    // previewsAfterRewrite is new each render; these say when to run.
  }, [waitingVideos, rewriting, rewriteSettled, making]);

  async function previewsAfterRewrite(waiting: Waiting) {
    const run = startRun(PREVIEWS, "Looking for rewritten videos…");
    if (!run) return;
    afterRewrite.current = { run, waiting };
    let todo: Entry[] | null = null;
    try {
      todo = await rewrittenVideos(drive, waiting);
    } catch {
      /* the server can't be reached: tried again the next time */
    }
    if (run.signal.aborted) return;
    if (todo === null) return endRun(run, "Rewritten videos couldn't be looked for; their previews will be made later.");
    if (todo.length > 0) await work(PREVIEWS, todo, run);
    else endRun(run);
    // Leaving the folder stops it and it starts again in the next; Stop gives up on them.
    if (!run.signal.aborted) doneWaiting(drive, waiting);
    if (afterRewrite.current?.run === run) afterRewrite.current = null;
  }

  /** Queues the old-format chunks of these items (folders' contents included) for rewriting. */
  async function rewrite(items: Entry[]) {
    setNotice(null);
    try {
      const { added, ...status } = await api.startReformat(drive, items.map((e) => e.id));
      queryClient.setQueryData(["reformat", drive], status);
      if (added > 0) sheetsAfterRewrite(drive, items);
      void queryClient.invalidateQueries({ queryKey: ["chunks", drive] });
      const which = items.length === 1 ? items[0].name : "Everything selected";
      setNotice(
        added === 0
          ? `${which} has nothing left to rewrite.`
          : `Rewriting ${added.toLocaleString()} ${added === 1 ? "piece" : "pieces"} in the background.`,
      );
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : "The rewrite couldn't be started.");
    }
  }

  const people = usePeopleHere();

  function itemMenu(entry: Entry) {
    return (
      <Menu label={`More actions for ${entry.name}`}>
        {(closeMenu) => {
          const pick = (next: Open) => () => {
            closeMenu();
            setOpen(next);
          };
          return (
            <>
              {entry.kind === "file" && (
                <a
                  role="menuitem"
                  href={api.fileUrl(drive, entry.id)}
                  download={entry.name}
                  onClick={closeMenu}
                  className={`${MENU_ROW} text-ink [&>svg]:text-muted`}
                >
                  <Download size={16} />
                  Download
                </a>
              )}
              {entry.kind === "dir" && (
                <MenuItem
                  onSelect={() => {
                    closeMenu();
                    void downloadZip([entry]);
                  }}
                >
                  <Download size={16} />
                  Download as zip
                </MenuItem>
              )}
              {entry.kind === "dir" && (
                <MenuItem
                  onSelect={() => {
                    closeMenu();
                    navigate(duplicatesUrl(drive, entry.id));
                  }}
                >
                  <Copy size={16} />
                  Find duplicates here
                </MenuItem>
              )}
              {entry.kind === "dir" && people && (
                <MenuItem onSelect={() => (closeMenu(), navigate(peopleUrl(drive, entry.id)))}>
                  <Users size={16} />
                  People here
                </MenuItem>
              )}
              {entry.kind === "dir" && galleryHidden.data && (
                <MenuItem
                  onSelect={() => {
                    closeMenu();
                    toggleHidden(entry.id, entry.name);
                  }}
                >
                  {galleryHidden.data.folders.some((f) => f.id === entry.id) ? <Eye size={16} /> : <EyeOff size={16} />}
                  {galleryHidden.data.folders.some((f) => f.id === entry.id) ? "Show in Photos" : "Hide from Photos"}
                </MenuItem>
              )}
              {locations.has(entry.id) && (
                <MenuItem
                  onSelect={() => {
                    closeMenu();
                    const path = locations.get(entry.id) ?? [];
                    navigate(driveUrl(drive, path.length ? path[path.length - 1].id : null));
                  }}
                >
                  <FolderInput size={16} />
                  Show in folder
                </MenuItem>
              )}
              <MenuItem onSelect={pick({ type: "details", entry })}>
                <Info size={16} />
                Details
              </MenuItem>
              {canThumbnail(entry) && (
                <MenuItem
                  onSelect={() => {
                    closeMenu();
                    void remakeThumbnail(entry);
                  }}
                >
                  <RefreshCw size={16} />
                  Regenerate thumbnail
                </MenuItem>
              )}
              {canSheet(entry) && !making && (
                <MenuItem
                  onSelect={() => {
                    closeMenu();
                    if (entry.sheet) void remakePreview(entry);
                    else runHere(PREVIEWS, [entry]);
                  }}
                >
                  <Film size={16} />
                  {entry.sheet ? "Regenerate video preview" : "Make video preview"}
                </MenuItem>
              )}
              {canSheet(entry) && !making && (
                <MenuItem
                  onSelect={() => {
                    closeMenu();
                    void remakePreview(entry, true);
                  }}
                >
                  <Film size={16} />
                  {entry.sheet ? "Regenerate exact video preview" : "Make exact video preview"}
                </MenuItem>
              )}
              {hasLegacy && (
                <RewriteMenuItem
                  drive={drive}
                  entries={[entry]}
                  onSelect={() => {
                    closeMenu();
                    void rewrite([entry]);
                  }}
                />
              )}
              <MenuItem
                onSelect={() => {
                  closeMenu();
                  void setStar([entry], !entry.starred);
                }}
              >
                {entry.starred ? <StarOff size={16} /> : <Star size={16} />}
                {entry.starred ? "Remove from starred" : "Add to starred"}
              </MenuItem>
              <MenuItem onSelect={pick({ type: "rename", entry })}>
                <Pencil size={16} />
                Rename
              </MenuItem>
              <MenuItem onSelect={pick({ type: "move", entries: [entry] })}>
                <FolderInput size={16} />
                Move
              </MenuItem>
              <MenuDivider />
              <DeleteMenuItem
                onTrash={() => {
                  closeMenu();
                  void moveToTrash([entry]);
                }}
                onDelete={pick({ type: "delete", entries: [entry] })}
              />
            </>
          );
        }}
      </Menu>
    );
  }

  const allSelected = entries.length > 0 && chosen.length === entries.length;
  const selectAll = () => setSelected(new Set(entries.map((e) => e.id)));
  const here = crumbs.length ? crumbs[crumbs.length - 1].name : drive;
  // The folder being looked at: starred? hidden from Photos, itself or with a folder it is in?
  const hereStarred = listing.data?.starred ?? false;
  const hiddenIds = new Set(galleryHidden.data?.folders.map((f) => f.id));
  const hereHidden = parent !== null && hiddenIds.has(parent);
  const hiddenWith = crumbs.slice(0, -1).findLast((c) => hiddenIds.has(c.id));
  /** What a search looks through, by name. */
  const searched = scope === null ? drive : crumbs.length ? here : "this folder";
  // Results of the last search stay up while the next one runs; what's said about them would be wrong.
  const stale = search.isPending || search.isPlaceholderData;
  const trouble = !gathered && listing.error && !driveLocked && status !== 401 ? listing.error : null;
  const adds = {
    onUpload: () => fileInput.current?.click(),
    onUploadFolder: () => folderInput.current?.click(),
    onImport: () => setOpen({ type: "links" }),
    onNewFolder: () => setOpen({ type: "newFolder" }),
  };
  const listingProps: ListingProps = {
    handle: listingHandle,
    drive,
    entries,
    selected,
    cursor,
    claimClick,
    onToggle: toggle,
    onPreview: (entry) => setOpen({ type: "preview", entry }),
    locationOf: (entry) => (locations.has(entry.id) ? where(drive, locations.get(entry.id) ?? []) : null),
    menu: itemMenu,
    onStar: (entry, on) => void setStar([entry], on),
  };

  function clearSearch() {
    setTyped("");
    setParams({}, { replace: true });
  }

  function driveMenu() {
    return (
      <Menu label="Drive settings">
        {(closeMenu) => {
          const pick = (next: Open) => () => {
            closeMenu();
            setOpen(next);
          };
          return (
            <>
              {info?.protected && (
                <MenuItem
                  onSelect={() => {
                    closeMenu();
                    void lockDrive();
                  }}
                >
                  <Lock size={16} />
                  Lock drive
                </MenuItem>
              )}
              <MenuItem onSelect={pick({ type: "renameDrive" })}>
                <Pencil size={16} />
                Rename drive
              </MenuItem>
              {info?.protected ? (
                <>
                  <MenuItem onSelect={pick({ type: "password", action: "change" })}>
                    <KeyRound size={16} />
                    Change password
                  </MenuItem>
                  <MenuItem onSelect={pick({ type: "password", action: "remove" })}>
                    <LockOpen size={16} />
                    Remove password
                  </MenuItem>
                </>
              ) : (
                <MenuItem onSelect={pick({ type: "password", action: "add" })}>
                  <ShieldPlus size={16} />
                  Add a password
                </MenuItem>
              )}
              <MenuItem
                onSelect={() => {
                  closeMenu();
                  navigate(trashUrl(drive));
                }}
              >
                <Trash2 size={16} />
                Trash
              </MenuItem>
              <MenuItem onSelect={pick({ type: "webdav" })}>
                <Network size={16} />
                WebDAV access
              </MenuItem>
              {hasLegacy && (
                <MenuItem onSelect={pick({ type: "reformat" })}>
                  <Layers size={16} />
                  Storage format
                </MenuItem>
              )}
              <MenuItem
                onSelect={() => {
                  closeMenu();
                  navigate(duplicatesUrl(drive));
                }}
              >
                <Copy size={16} />
                Duplicate files
              </MenuItem>
              <MenuItem onSelect={pick({ type: "hashes" })}>
                <Fingerprint size={16} />
                File hashes
              </MenuItem>
              <MenuItem onSelect={pick({ type: "shortcuts" })}>
                <CircleHelp size={16} />
                Keyboard shortcuts
              </MenuItem>
              <MenuDivider />
              <MenuItem danger onSelect={pick({ type: "deleteDrive" })}>
                <Trash2 size={16} />
                Delete drive
              </MenuItem>
            </>
          );
        }}
      </Menu>
    );
  }

  return (
    <>
      <Page>
        <Topbar>
          <div className={`flex min-w-0 flex-1 ${searchOpen || typed ? "@max-2xl:hidden" : ""}`}>
            <Breadcrumbs drive={drive} path={crumbs} />
          </div>
          <SearchBox
            label={`Search ${searched}`}
            value={typed}
            onChange={setTyped}
            onClear={clearSearch}
            fuzzy={fuzzy}
            onFuzzy={setFuzzy}
            expanded={searchOpen || typed !== ""}
            onExpand={setSearchOpen}
            inputRef={searchInput}
          />
          {!cardsInView && !gathered && !trouble && (
            <span className="hidden @2xl:block">
              <AddMenu {...adds} />
            </span>
          )}
          {info?.protected && (
            <button
              type="button"
              onClick={() => void lockDrive()}
              aria-label="Lock drive"
              title="Lock drive"
              className={`${ICON_BUTTON} @max-2xl:hidden`}
            >
              <Lock size={17} aria-hidden="true" />
            </button>
          )}
          <Link to={musicUrl(drive)} aria-label="Music" title="Music" className={`${ICON_BUTTON} @max-2xl:hidden`}>
            <Music size={17} aria-hidden="true" />
          </Link>
          <button
            type="button"
            aria-pressed={showDetails}
            aria-label="Details panel"
            title={showDetails ? "Hide details" : "Show details"}
            onClick={() => setShowDetails(!showDetails)}
            className={`${ICON_BUTTON} !hidden xl:!inline-flex ${showDetails ? "bg-ink/9 !text-ink" : ""}`}
          >
            <PanelRight size={17} aria-hidden="true" />
          </button>
          {driveMenu()}
        </Topbar>

        <main className="shrink-0 px-4 pb-32 pt-6 @3xl:px-8">
          {!trouble && (
            <>
              <div className="flex items-center gap-1.5">
                <h1 className="truncate text-2xl font-semibold tracking-tight" title={gathered ? undefined : here}>
                  {searching ? `Results for “${query}”` : starred ? "Starred" : here}
                </h1>
                {!gathered && parent !== null && listing.data && (
                  <button
                    type="button"
                    aria-pressed={hereStarred}
                    aria-label="Star this folder"
                    title={hereStarred ? "Remove from starred" : "Add to starred"}
                    onClick={() => void setStar([{ id: parent }], !hereStarred)}
                    className={`${ICON_BUTTON} !h-8 !w-8`}
                  >
                    <Star size={17} className={hereStarred ? "fill-current text-accent" : ""} aria-hidden="true" />
                  </button>
                )}
              </div>
              {/* One line of a fixed height: the thumbnails button comes and goes without moving anything. */}
              <div className="mt-1 flex h-7 items-center gap-3 text-sm text-muted">
                <p className="truncate" aria-live="polite">
                  {searching
                    ? stale
                      ? "Searching…"
                      : search.error
                        ? ""
                        : search.data && search.data.total > search.data.results.length
                          ? `The best ${search.data.results.length} of ${search.data.total} matches in ${searched}`
                          : `${search.data?.total ?? 0} ${search.data?.total === 1 ? "match" : "matches"} in ${searched}`
                    : (starred ? starredList.data : listing.data)
                      ? summary
                      : "Loading…"}
                </p>
                {searching && parent !== null && (
                  <button
                    type="button"
                    onClick={() => setParams(searchParams(typed, !wide), { replace: true })}
                    className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-ink/6 px-2.5 text-[13px] text-ink transition-colors hover:bg-ink/10"
                  >
                    {wide ? <Folder size={14} aria-hidden="true" /> : <HardDrive size={14} aria-hidden="true" />}
                    {wide ? "Search this folder only" : "Search whole drive"}
                  </button>
                )}
                {!making && missingThumbnails.length > 0 && (
                  <button
                    type="button"
                    onClick={() => runHere(THUMBNAILS, missingThumbnails)}
                    title={`${missingThumbnails.length} images, videos, comics, PDFs and audio files here have no thumbnail`}
                    className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-ink/6 px-2.5 text-[13px] text-ink transition-colors hover:bg-ink/10"
                  >
                    <Images size={14} aria-hidden="true" />
                    Make {missingThumbnails.length.toLocaleString()}{" "}
                    {missingThumbnails.length === 1 ? "thumbnail" : "thumbnails"}
                  </button>
                )}
                {!making && missingPreviews.length > 0 && (
                  <button
                    type="button"
                    onClick={() => runHere(PREVIEWS, missingPreviews)}
                    title={`Make frames to scrub through for ${missingPreviews.length} ${missingPreviews.length === 1 ? "video" : "videos"} here that don't have them yet`}
                    className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-ink/6 px-2.5 text-[13px] text-ink transition-colors hover:bg-ink/10"
                  >
                    <Film size={14} aria-hidden="true" />
                    Make {missingPreviews.length.toLocaleString()} video{" "}
                    {missingPreviews.length === 1 ? "preview" : "previews"}
                  </button>
                )}
                {!making && unreadSongs.length > 0 && (
                  <button
                    type="button"
                    onClick={() => runHere(SONGS, unreadSongs)}
                    title={`Read the title, artist and album of ${unreadSongs.length} ${unreadSongs.length === 1 ? "song" : "songs"} here that don't have them yet`}
                    className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-ink/6 px-2.5 text-[13px] text-ink transition-colors hover:bg-ink/10"
                  >
                    <Music size={14} aria-hidden="true" />
                    Read details of {unreadSongs.length.toLocaleString()} {unreadSongs.length === 1 ? "song" : "songs"}
                  </button>
                )}
                {!gathered && (!making || parent !== null) && (
                  <Menu label="More for this folder" trigger={<MoreHorizontal size={16} />} buttonClass={`${ICON_BUTTON} !h-7 !w-7`} width="w-72">
                    {(close) => (
                      <>
                        {parent !== null && (
                          <>
                            <MenuItem onSelect={() => (close(), navigate(duplicatesUrl(drive, parent)))}>
                              <Copy size={16} />
                              Find duplicates here
                            </MenuItem>
                            {people && (
                              <MenuItem onSelect={() => (close(), navigate(peopleUrl(drive, parent)))}>
                                <Users size={16} />
                                People here
                              </MenuItem>
                            )}
                            {galleryHidden.data &&
                              (hiddenWith && !hereHidden ? (
                                <p className={`${MENU_ROW} pointer-events-none text-muted`}>
                                  <EyeOff size={16} className="shrink-0" />
                                  <span className="min-w-0">
                                    Hidden from Photos with <span className="font-medium">{hiddenWith.name}</span>
                                  </span>
                                </p>
                              ) : (
                                <MenuItem onSelect={() => (close(), toggleHidden(parent, here))}>
                                  {hereHidden ? <Eye size={16} /> : <EyeOff size={16} />}
                                  {hereHidden ? "Show in Photos" : "Hide from Photos"}
                                </MenuItem>
                              ))}
                            {!making && <MenuDivider />}
                          </>
                        )}
                        {!making && (
                          <>
                            <MenuItem onSelect={() => (close(), void runDeep(THUMBNAILS))}>
                              <Images size={16} />
                              Make thumbnails, subfolders too
                            </MenuItem>
                            <MenuItem onSelect={() => (close(), void runDeep(PREVIEWS))}>
                              <Film size={16} />
                              Make video previews, subfolders too
                            </MenuItem>
                            <MenuItem onSelect={() => (close(), void runDeep(SONGS))}>
                              <Music size={16} />
                              Read song details, subfolders too
                            </MenuItem>
                          </>
                        )}
                      </>
                    )}
                  </Menu>
                )}
              </div>
            </>
          )}

          {!gathered && !trouble && <AddCards {...adds} onVisible={setCardsInView} />}
          <input
            ref={fileInput}
            type="file"
            multiple
            hidden
            onChange={(e) => {
              addFiles(pickedFromInput(e.target.files));
              e.target.value = "";
            }}
          />
          <input
            ref={(el) => {
              folderInput.current = el;
              // Not in React's types. The browser then hands over every file inside, each with its path.
              el?.setAttribute("webkitdirectory", "");
            }}
            type="file"
            hidden
            onChange={(e) => {
              addFiles(pickedFromInput(e.target.files));
              e.target.value = "";
            }}
          />

          {searching && search.error && <ErrorNote>{search.error.message}</ErrorNote>}
          {starred && !searching && starredList.error && <ErrorNote>{starredList.error.message}</ErrorNote>}

          {trouble && (
            <div className="max-w-lg space-y-3">
              <ErrorNote>{status === 404 ? "This folder no longer exists." : trouble.message}</ErrorNote>
              {status === 404 && (
                <Link to={driveUrl(drive)} className="text-sm text-accent underline underline-offset-2">
                  Go to the top of {drive}
                </Link>
              )}
            </div>
          )}

          {(searching ? search.isPending : starred ? starredList.isPending : listing.isPending) && <ListingSkeleton />}

          {everything.length > 0 && (
            <div className="sticky top-14 z-20 -mx-4 mt-3 flex h-12 items-center gap-2 bg-paper px-4 @3xl:-mx-8 @3xl:px-8">
              <FilterTabs
                counts={counts}
                total={everything.length}
                value={shownFilter}
                onChange={(next) => {
                  setFilter(next);
                  clearSelection();
                  setCursor(null);
                }}
              />
              <SortMenu
                sort={sort}
                onChange={changeSort}
                relevance={gathered}
                relevanceLabel={searching ? undefined : "Recently starred"}
                onRelevance={() => setSearchSort(null)}
              />
              {view === "grid" && <TileSizeToggle size={tileSize} onChange={changeTileSize} />}
              <ViewToggle view={view} onChange={changeView} />
            </div>
          )}

          {searching && search.data && !stale && entries.length === 0 && (
            <Empty icon={<SearchX size={20} aria-hidden="true" />} title="No matches">
              Nothing in {searched} has a name {fuzzy ? "close to" : "matching"} “{query}”.
              {!fuzzy && " Fuzzy search (≈ in the search box) also finds names spelled a little differently."}
            </Empty>
          )}

          {starred && !searching && starredList.data && entries.length === 0 && (
            <Empty icon={<Star size={20} aria-hidden="true" />} title="Nothing is starred yet">
              Star files and folders from their menu to keep them here, wherever they are in {drive}.
            </Empty>
          )}

          {!gathered && listing.data && entries.length === 0 && (
            <Empty icon={<Upload size={20} aria-hidden="true" />} title="This folder is empty">
              Drop files or folders anywhere on this page, or add some.
            </Empty>
          )}

          {entries.length > 0 && view === "list" && (
            <ListView
              {...listingProps}
              sort={sort}
              onSort={(key) => changeSort(sortByColumn(sort ?? { ...DEFAULT_SORT, key: "type" }, key))}
              onSelectAll={() => (allSelected ? clearSelection() : selectAll())}
              onDownloadZip={(entry) => void downloadZip([entry])}
            />
          )}

          {entries.length > 0 && view === "grid" && <GridView {...listingProps} size={tileSize} />}
        </main>

        <Dock>
          <RewriteToast drive={drive} onDetails={() => setOpen({ type: "reformat" })} />
          {notice && (
            <Toast>
              <span className="min-w-0">{notice}</span>
              <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss" className={ICON_BUTTON}>
                <X size={16} />
              </button>
            </Toast>
          )}
          {trashed && (
            <Toast>
              <span className="min-w-0 truncate">
                Moved {trashed.entries.length === 1 ? trashed.entries[0].name : `${trashed.entries.length} items`} to the trash
              </span>
              <span className="flex items-center">
                <Button size="sm" onClick={() => void undoTrash(trashed)}>
                  Undo
                </Button>
                <button type="button" onClick={() => setTrashed(null)} aria-label="Dismiss" className={`${ICON_BUTTON} ml-1`}>
                  <X size={16} />
                </button>
              </span>
            </Toast>
          )}
          {undoable && (
            <Toast>
              <span className="min-w-0 truncate">
                Renamed {undoable.length} {undoable.length === 1 ? "item" : "items"}
              </span>
              <span className="flex items-center">
                <Button size="sm" onClick={() => void undoRename(undoable)}>
                  Undo
                </Button>
                <button type="button" onClick={() => setUndoable(null)} aria-label="Dismiss" className={`${ICON_BUTTON} ml-1`}>
                  <X size={16} />
                </button>
              </span>
            </Toast>
          )}
          {making && (
            <Toast>
              <making.Icon size={16} className="shrink-0 text-muted" aria-hidden="true" />
              <span className="min-w-0 truncate tabular-nums">
                {making.total ? `${making.what}, ${making.done} of ${making.total}` : making.what}
              </span>
              {making.total > 0 && (
                <span
                  className="hidden h-1 w-28 shrink-0 overflow-hidden rounded-full bg-ink/10 @lg:block"
                  aria-hidden="true"
                >
                  <span
                    className="block h-full rounded-full bg-accent transition-[width]"
                    style={{ width: `${(making.progress / making.total) * 100}%` }}
                  />
                </span>
              )}
              <Button size="sm" onClick={stopMakingThumbnails}>
                Stop
              </Button>
            </Toast>
          )}
          {selecting ? (
            <SelectionBar
              drive={drive}
              chosen={chosen}
              allSelected={allSelected}
              onSelectAll={selectAll}
              onInvert={() => {
                setSelected((prev) => new Set(entries.filter((x) => !prev.has(x.id)).map((x) => x.id)));
                anchor.current = null;
              }}
              onClear={clearSelection}
              onDownloadZip={() => void downloadZip(chosen)}
              onRename={() => setOpen({ type: "rename", entry: chosen[0] })}
              onBulkRename={() => setOpen({ type: "bulkRename", ...renameItems(chosen) })}
              onMove={() => setOpen({ type: "move", entries: chosen })}
              onTrash={() => void moveToTrash(chosen)}
              onDelete={() => setOpen({ type: "delete", entries: chosen })}
              onStar={() => void setStar(chosen, !chosen.every((e) => e.starred))}
              onAddToAlbum={
                chosen.some((e) => e.kind === "file" && ["image", "video"].includes(previewKind(e.name, e.size) ?? ""))
                  ? () => setOpen({ type: "addToAlbum", entries: chosen })
                  : undefined
              }
              onRewrite={hasLegacy ? () => void rewrite(chosen) : undefined}
            />
          ) : (
            !gathered &&
            !trouble && (
              <span className="self-end @2xl:hidden">
                <AddMenu floating {...adds} />
              </span>
            )
          )}
        </Dock>
      </Page>

      {showDetails && (
        <DetailsPanel
          drive={drive}
          chosen={chosen}
          here={searching ? `Matches for “${query}”` : starred ? "Starred" : here}
          entries={entries}
          pathOf={pathOf}
          onClose={() => setShowDetails(false)}
        />
      )}

      {dragging && (
        <div className="pointer-events-none fixed inset-2 z-40 flex items-center justify-center rounded-2xl border-2 border-dashed border-accent bg-paper/85 lg:absolute lg:inset-0">
          <div className="max-w-full px-6 text-center">
            <Upload size={28} className="mx-auto text-accent" aria-hidden="true" />
            <p className="mt-3 truncate text-lg font-semibold">Drop to upload to {here}</p>
            <p className="mt-1 text-sm text-muted">Files, or whole folders.</p>
          </div>
        </div>
      )}

      {open?.type === "links" && (
        <LinksDialog
          here={here}
          torrents={uploads.torrents}
          onClose={close}
          onSubmit={(text) => uploads.importLinks(drive, parent, text)}
          onTorrent={(file) => uploads.addTorrent(drive, parent, file)}
        />
      )}
      {open?.type === "newFolder" && (
        <NameDialog
          title="New folder"
          label="Folder name"
          action="Create folder"
          busyAction="Creating…"
          onClose={close}
          onSubmit={async (name) => {
            await api.createFolder(drive, parent, name);
            await refresh();
            close();
          }}
        />
      )}
      {open?.type === "rename" && (
        <NameDialog
          title={`Rename ${open.entry.name}`}
          label="New name"
          initial={open.entry.name}
          action="Rename"
          busyAction="Renaming…"
          onClose={close}
          onSubmit={async (name) => {
            await api.rename(drive, open.entry.id, name);
            await refresh();
            close();
          }}
        />
      )}
      {open?.type === "bulkRename" && (
        <BulkRenameDialog
          drive={drive}
          items={open.items}
          others={open.others}
          onClose={close}
          onRenamed={(renamed) => {
            setUndoable(renamed);
            void refresh();
            close();
          }}
        />
      )}
      {open?.type === "move" && (
        <MoveDialog
          drive={drive}
          entries={open.entries}
          from={gathered ? undefined : parent}
          onClose={close}
          onMoved={() => {
            clearSelection();
            void refresh();
            close();
          }}
        />
      )}
      {open?.type === "delete" && (
        <DeleteNodeDialog
          entries={open.entries}
          onClose={close}
          onConfirm={async () => {
            await api.removeMany(
              drive,
              open.entries.map((e) => e.id),
            );
            clearSelection();
            await refresh();
            close();
          }}
        />
      )}
      {open?.type === "preview" && (
        <Viewer
          drive={drive}
          entries={entries}
          nearby={everything}
          start={open.entry}
          pathOf={pathOf}
          onClose={close}
          onStar={(e, on) => setStar([e], on)}
          onTrash={(e) => moveToTrash([e])}
        />
      )}
      {open?.type === "addToAlbum" && (
        <AddToAlbumDialog
          drive={drive}
          ids={open.entries.map((e) => e.id)}
          onClose={close}
          onDone={(message) => {
            close();
            clearSelection();
            setNotice(message);
          }}
        />
      )}
      {open?.type === "details" && (
        <DetailsDialog drive={drive} entry={open.entry} path={pathOf(open.entry)} onClose={close} />
      )}
      {open?.type === "password" && (
        <DrivePasswordDialog
          drive={drive}
          action={open.action}
          onClose={close}
          onDone={(recoveryKey) => {
            void queryClient.invalidateQueries({ queryKey: ["drives"] });
            if (recoveryKey) setOpen({ type: "recoveryKey", recoveryKey });
            else close();
          }}
        />
      )}
      {open?.type === "recoveryKey" && (
        <RecoveryKeyDialog
          title={`Save the recovery key for ${drive}`}
          recoveryKey={open.recoveryKey}
          action="Done"
          onDone={close}
        >
          If you forget this drive's password, this key is the only way back into it.
        </RecoveryKeyDialog>
      )}
      {open?.type === "renameDrive" && (
        <RenameDriveDialog
          drive={drive}
          onClose={close}
          onRenamed={(name) => {
            uploads.renameDrive(drive, name);
            // The list shows the new name straight away; the old name's cache goes once the page has moved.
            queryClient.setQueryData<DriveInfo[]>(["drives"], (list) =>
              list?.map((d) => (d.name === drive ? { ...d, name } : d)),
            );
            renamedFrom.current = drive;
            navigate(`${driveUrl(name, parent)}${location.search}`, { replace: true });
            close();
          }}
        />
      )}
      {open?.type === "webdav" && (
        <WebDavDialog
          drive={drive}
          isProtected={info?.protected ?? true}
          onClose={close}
          onChanged={() => void queryClient.invalidateQueries({ queryKey: ["drives"] })}
        />
      )}
      {open?.type === "hashes" && <HashDialog drive={drive} onClose={close} />}
      {open?.type === "reformat" && <ReformatDialog drive={drive} onClose={close} />}
      {open?.type === "deleteDrive" && (
        <DeleteDriveDialog drive={drive} isProtected={info?.protected ?? true} onClose={close} onDeleted={leaveDrive} />
      )}
      {open?.type === "shortcuts" && <ShortcutsDialog onClose={close} />}
    </>
  );
}
