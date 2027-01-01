import { useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import {
  AtSign,
  CalendarClock,
  Check,
  Eye,
  EyeOff,
  Folder,
  GalleryVerticalEnd,
  FolderInput,
  Image as ImageIcon,
  ImageMinus,
  ImagePlus,
  Pencil,
  Play,
  RotateCcw,
  ScanFace,
  ScanSearch,
  Star,
  Trash2,
  UserRound,
  Users,
  UserX,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { api, ApiError, type Entry, type FileFace, type GalleryEntry, type GalleryPage as GalleryResults, type Task } from "../api";
import {
  AddToAlbumDialog, albumsKey, countText, DeleteAlbumDialog, foldersKey, hiddenKey, Picture, useHideFolder,
} from "../components/albums";
import { BarButton, downloadZip, SelectionBar } from "../components/browserBars";
import { BulkRenameDialog, type Renamed } from "../components/BulkRenameDialog";
import { ContentSearchDialog, useContentSearch } from "../components/ContentSearch";
import { FeedLink, FeedMenuItem, FeedSettingsDialog, useFeedSettings } from "../components/feed";
import { DeleteNodeDialog, MoveDialog, NameDialog } from "../components/fileDialogs";
import { Menu, MenuDivider, MenuItem } from "../components/menu";
import { PageHeader } from "../components/pageBars";
import { SearchBox, type SearchMode } from "../components/search";
import { Bar, Tabs, useFolderWay } from "../components/galleryBars";
import { CardsSkeleton, dimmed, Empty, TilesSkeleton } from "../components/states";
import { FolderName } from "../components/FolderPicker";
import { MaybeReview, MaybeStrip, useUndo } from "../components/maybeFaces";
import { ChoosePictureDialog } from "../components/ChoosePicture";
import { confirmShown, FrameDialog, LookAgainDialog, OtherNamesDialog, PersonPicture, useFrames, usePeople, useFaces, useRefreshPeople, WhoDialog } from "../components/people";
import { Dock, Main, Notice, Page } from "../components/shell";
import { Button, Dialog, DialogActions, ErrorNote, useSavedTileSize, type TileSize } from "../components/ui";
import { Cycle } from "../components/listing";
import { canSheet } from "../sheets";
import { Viewer } from "../components/viewer";
import { VisibleGrid } from "../components/VisibleGrid";
import { useWork, WorkChip } from "../components/work";
import { SearchAll } from "../components/finds";
import { AlbumsView, CARDS, columnsOf, FolderCard, FoldersView, useFolderMenu, useFolderOrder } from "../components/places";
import { choice, order, ViewControls } from "../components/viewControls";
import { useFuzzySearch, useMinimumMatch, useSavedFlag } from "../saved";
import { albumsUrl, albumUrl, driveUrl, feedUrl, formatLength, photoFoldersUrl, peopleUrl, personFoldersUrl, personUrl } from "../format";

/** How many are fetched at a time, as the page nears the end of what it has. */
const PAGE = 300;
/** At least this wide, but no wider than leaves room for so many in a row (on phones). */
const TILES: Record<TileSize, [px: number, row: number]> = { small: [96, 5], medium: [136, 4], large: [184, 3], xlarge: [260, 2] };
/** The most the server finds by content: there are no more to ask for then. */
const MOST_FOUND = 300;
const parentOf = (e: GalleryEntry) => e.path.at(-1)?.id ?? null;
/** The other names in the folders of what is renamed aren't known here: the server checks. */
const NO_OTHERS = new Map<string | null, Set<string>>();
type Kind = "all" | "image" | "video";

/** "December 2026", from "2026-12". */
function monthName(month: string): string {
  const [y, m] = month.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString(undefined, { month: "long", year: "numeric", timeZone: "UTC" });
}

/** The gallery's months are in UTC, as the server counts them. */
const monthOf = (at: number) => new Date(at * 1000).toISOString().slice(0, 7);

/**
 * Every photo and video in a drive, newest first and by month (`photos`),
 * the folders they are in (`folders`) and one of them (`folder`), one
 * person's (`person`; with ?show=maybe the faces that are only maybe theirs), the
 * folders these are in (`personFolders`) and theirs in one of them (`personFolder`), the
 * drive's albums (`albums`) or one album (`album`).
 *
 * Under a folder (:folderId) all of these are of what is in it, at any depth: its
 * photos (`folder`), its folders, albums with some of it, and who is in it.
 */
export default function GalleryPage({ view }: { view: "photos" | "folders" | "folder" | "person" | "personFolders" | "personFolder" | "albums" | "album" }) {
  const { drive = "", albumId = "", folderId = "", personId = "" } = useParams();
  const [params] = useSearchParams();
  if (view === "person" && params.get("show") === "maybe") return <MaybeReview key={`${folderId}:${personId}`} />;
  const inside = folderId || null;
  if (view === "albums") return <AlbumsView drive={drive} within={inside} />;
  if (view === "folders") return <FoldersView drive={drive} within={inside} />;
  return (
    <PhotosView
      key={`${view}:${albumId}:${folderId}:${personId}`}
      drive={drive}
      albumId={view === "album" ? albumId : null}
      folderId={view === "folder" || view === "personFolder" ? folderId : null}
      personId={personId || null}
      byFolder={view === "personFolders"}
      within={view === "person" || view === "personFolders" || view === "album" ? inside : null}
    />
  );
}

// --- the photos, all of them or one album's --------------------------------------

function PhotosView({ drive, albumId, folderId, personId, byFolder, within }: {
  drive: string;
  albumId: string | null;
  folderId: string | null;
  /** With `folderId`, theirs right in that folder. */
  personId: string | null;
  /** The folders the person is in, in place of their photos, until something is searched for. */
  byFolder: boolean;
  /** Only the person's or album's photos in this folder, at any depth. */
  within: string | null;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<Kind>("all");
  const [starredOnly, setStarredOnly] = useState(false);
  // Newest first, or oldest first; remembered in this browser, for the timeline, folders and albums alike.
  const [oldestFirst, setOldestFirst] = useSavedFlag("tgdrive.photosOldestFirst");
  const [tileSize, setTileSize] = useSavedTileSize("tgdrive.galleryTileSize");
  // The search lives in the URL, a moment after typing stops, as the file browser's does.
  const [params, setParams] = useSearchParams();
  const q = (params.get("q") ?? "").trim();
  // By what is in the photos (?by=content), or like one of them (?like=its id), the best match first.
  const vision = useContentSearch(drive);
  const like = params.get("like");
  // A search that is on is what the URL says; the next one, as was last chosen.
  const [preferContent, setPreferContent] = useSavedFlag("tgdrive.contentSearch");
  const byContent = params.get("by") === "content" || (q === "" && preferContent && vision.ready);
  const ranked = like !== null || (byContent && q !== "");
  // How close a match has to be: as set, or less for this search, once weaker ones were asked for.
  const [minimum] = useMinimumMatch();
  const searched = [q, byContent, like, minimum].join("\n");
  const [loosened, setLoosened] = useState({ searched, by: 0 });
  const weaker = loosened.searched === searched ? loosened.by : 0;
  const match = ranked ? Math.max(-1, minimum - weaker) : 0;
  const [typed, setTyped] = useState(q);
  const [searchOpen, setSearchOpen] = useState(false);
  const [fuzzy, setFuzzy] = useFuzzySearch();
  const searchInput = useRef<HTMLInputElement>(null);
  // Follow the URL (Back) without undoing a space typed between words.
  useEffect(() => setTyped((t) => (t.trim() === q ? t : q)), [q]);
  useEffect(() => {
    const next = typed.trim();
    if (next === q) return;
    const by: Record<string, string> = byContent ? { by: "content" } : {};
    const timer = setTimeout(() => setParams(next ? { q: next, ...by } : {}, { replace: true }), byContent ? 400 : 250);
    return () => clearTimeout(timer);
  }, [typed, q, byContent, setParams]);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const anchor = useRef<number | null>(null);
  const [viewing, setViewing] = useState<Entry | null>(null);
  const [dialog, setDialog] = useState<"add" | "feed" | "rename" | "delete" | "content" | "who" | "otherNames" | "merge" | "faces" | "picture" | "regroup" | "renameFiles" | "bulkRename" | "move" | "deleteFiles" | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [trashed, setTrashed] = useState<string[] | null>(null);
  const [renamed, setRenamed] = useState<Renamed[] | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const timeline = albumId === null && folderId === null && personId === null;
  const feedSettings = useFeedSettings(drive);

  // A folder's page has all that is in it, unless only what is right in it was asked for. The top of the drive has only that.
  const page = folderId !== null && folderId !== "root" && personId === null ? folderId : null;
  /** The folder this is inside of: its tabs, and the way here, are that folder's. */
  const scope = page ?? within;
  const way = useFolderWay(drive, scope);
  const [rightHere, setRightHere] = useSavedFlag("tgdrive.photosRightInFolder");
  const inner = useQuery({ queryKey: [...foldersKey(drive), null, page], queryFn: () => api.galleryFolders(drive, null, page), enabled: page !== null });
  const hasInner = (inner.data?.folders.length ?? 0) > 0;
  const right = page !== null && !rightHere ? null : folderId;
  const inside = page !== null && !rightHere ? page : within;

  const folders = useQuery({ queryKey: foldersKey(drive), queryFn: () => api.galleryFolders(drive), enabled: folderId !== null && page === null });
  const folder = folders.data?.folders.find((f) => f.id === folderId);
  const hidden = useQuery({ queryKey: hiddenKey(drive), queryFn: () => api.galleryHidden(drive), enabled: folderId !== null });
  const hideFolder = useHideFolder(drive);
  const folderHidden = folderId !== null && (hidden.data?.folders.some((f) => f.id === folderId) ?? false);

  const foldersShown = byFolder && !q && !like;
  const theirFolders = useQuery({
    queryKey: [...foldersKey(drive), personId, within],
    queryFn: () => api.galleryFolders(drive, personId, within),
    enabled: foldersShown,
  });
  const sorted = useFolderOrder(theirFolders.data?.folders);

  const people = usePeople(drive, personId !== null);
  const person = people.data?.people.find((p) => p.id === personId);
  const refreshPeople = useRefreshPeople(drive);
  const pictures = useWork(drive, ["cover"], String(person?.getting)).filter((t) => t.id === `cover:${personId}`);
  const maybes = useUndo();
  const folderMenu = useFolderMenu(drive, maybes.said, setNotice);
  const frames = useFrames();
  /** A face in a video to show this person by, to ask whether to get its frame. */
  const [framing, setFraming] = useState<FileFace | null>(null);
  const { here: faces } = useFaces(drive);   // refreshes the photos when faces were grouped

  const album = useQuery({
    queryKey: [...albumsKey(drive), albumId],
    queryFn: () => api.photoAlbum(drive, albumId ?? ""),
    enabled: albumId !== null,
  });
  // Under "nodes", so a change anywhere in the drive (a move, the trash) refreshes it.
  const listKey = ["nodes", drive, "gallery", kind, albumId, right, personId, inside, starredOnly, oldestFirst];
  const gallery = useInfiniteQuery({
    queryKey: [...listKey, q, q !== "" && !byContent && fuzzy, byContent && q !== "", like, match],
    queryFn: ({ pageParam }) =>
      api.gallery(
        drive,
        { kind: kind === "all" ? null : kind, album: albumId, folder: right, person: personId, within: inside, starred: starredOnly, q: byContent ? "" : q, content: byContent ? q : "", like, match, fuzzy, oldestFirst },
        pageParam,
        PAGE,
      ),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.entries.length, 0);
      return loaded < last.total && last.entries.length > 0 ? loaded : undefined;
    },
    // While only the search changes, what was found last stays up until the next is in.
    placeholderData: (prev: InfiniteData<GalleryResults, number> | undefined, prevQuery) =>
      prevQuery && listKey.every((part, i) => prevQuery.queryKey[i] === part) ? prev : undefined,
  });

  // Dates are read on the server, on their own after an upload or when asked: polled quickly
  // while that runs, slowly while some are still undated, and the gallery refreshed as dates come in.
  const undated = timeline ? (gallery.data?.pages[0]?.undated ?? 0) : 0;
  const dates = useQuery({
    queryKey: ["dates", drive],
    queryFn: () => api.datesJob(drive),
    enabled: timeline,
    refetchInterval: (q) =>
      q.state.data?.job && ["running", "waiting"].includes(q.state.data.job.state) ? 1500 : undated > 0 ? 10_000 : false,
  });
  const datesJob = dates.data?.job ?? null;
  const reading = datesJob !== null && ["running", "waiting"].includes(datesJob.state);
  const work = useWork(drive, ["dates", "vision", "model"], `${datesJob?.state} ${vision.here?.job?.state}`);
  const doing = (kind: Task["kind"]) => work.some((t) => t.kind === kind);
  const wasReading = useRef(false);
  // A short job can start and end between two polls: fewer undated files in the whole drive
  // than the timeline shows means what it shows is old. Looked at after each poll.
  const unread = dates.data?.undated;
  const polledAt = dates.dataUpdatedAt;
  useEffect(() => {
    if (!reading && (wasReading.current || (unread !== undefined && unread < undated))) {
      void queryClient.invalidateQueries({ queryKey: ["nodes", drive, "gallery"] });
    }
    wasReading.current = reading;
  }, [reading, unread, undated, polledAt, drive, queryClient]);

  // None while folders are shown: nothing to select, nor more to load.
  const entries = useMemo(() => (foldersShown ? [] : (gallery.data?.pages.flatMap((p) => p.entries) ?? [])), [gallery.data, foldersShown]);
  const total = gallery.data?.pages[0]?.total ?? 0;
  const counts = useMemo(
    () => new Map((gallery.data?.pages[0]?.months ?? []).map((m) => [m.month, m.count])),
    [gallery.data],
  );
  const months = useMemo(() => {
    if (ranked) return entries.length ? [{ month: "", items: entries.map((entry, index) => ({ entry, index })) }] : [];
    const out: { month: string; items: { entry: GalleryEntry; index: number }[] }[] = [];
    entries.forEach((entry, index) => {
      const month = monthOf(entry.at);
      if (out.length === 0 || out[out.length - 1].month !== month) out.push({ month, items: [] });
      out[out.length - 1].items.push({ entry, index });
    });
    return out;
  }, [entries, ranked]);

  const chosen = useMemo(() => entries.filter((e) => selected.has(e.id)), [entries, selected]);
  const toRename = useMemo(() => chosen.map((entry) => ({ entry, parent: parentOf(entry), parentName: entry.path.at(-1)?.name ?? drive })), [chosen, drive]);
  const selecting = chosen.length > 0;

  useEffect(() => {
    setSelected(new Set());
    anchor.current = null;
  }, [drive, albumId, kind, starredOnly, rightHere, q, ranked, like]);

  // Fetch more as the end of what is loaded comes near.
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = gallery;
  useEffect(() => {
    const el = end.current;
    if (!el || !hasNextPage || foldersShown) return;
    const observer = new IntersectionObserver(
      ([e]) => {
        if (e.isIntersecting && !isFetchingNextPage) void fetchNextPage();
      },
      { rootMargin: "1500px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage, entries.length, foldersShown]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (viewing || document.querySelector("dialog[open]")) return;
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      if (e.key === "/") {
        e.preventDefault();
        setSearchOpen(true);
        requestAnimationFrame(() => searchInput.current?.focus());
      } else if (e.key === "Escape" && selecting) setSelected(new Set());
      else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a" && entries.length > 0) {
        e.preventDefault();
        setSelected(new Set(entries.map((x) => x.id)));
        // Not silently: there are more than what the page has come to.
        if (hasNextPage) setNotice(`Selected the ${entries.length.toLocaleString()} loaded so far, of ${total.toLocaleString()}. Scroll down for more.`);
      } else if (e.key === "F2" && selecting) {
        e.preventDefault();
        setDialog(chosen.length === 1 ? "renameFiles" : "bulkRename");
      } else if (e.key === "Delete" && selecting) {
        if (e.shiftKey) setDialog("deleteFiles");
        else void trash(chosen);
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["nodes", drive] });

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

  function click(index: number, e: MouseEvent) {
    if (selecting || e.ctrlKey || e.metaKey || e.shiftKey) toggle(index, e.shiftKey);
    else setViewing(entries[index]);
  }

  async function act(what: () => Promise<unknown>, failed: string) {
    setNotice(null);
    try {
      await what();
      return true;
    } catch (err) {
      setNotice(err instanceof ApiError ? err.message : failed);
      return false;
    } finally {
      await refresh();
    }
  }

  async function trash(items: Entry[]) {
    const ids = items.map((e) => e.id);
    if (!(await act(() => api.trashMany(drive, ids), "Couldn't move that to the trash."))) return false;
    setSelected(new Set());
    setTrashed(ids);
    return true;
  }

  async function star(items: Entry[]) {
    const on = !items.every((e) => e.starred);
    await act(
      () =>
        api.starMany(
          drive,
          items.map((e) => e.id),
          on,
        ),
      "Couldn't change the stars.",
    );
  }

  async function removeFromAlbum(items: Entry[]) {
    if (!albumId) return;
    const ids = items.map((e) => e.id);
    if (await act(() => api.removeFromAlbum(drive, albumId, ids), "Couldn't take them out of the album.")) {
      setSelected(new Set());
      setNotice(`Took ${ids.length === 1 ? "1 item" : `${ids.length} items`} out of ${album.data?.name ?? "the album"}`);
    }
  }

  async function setCover(entry: Entry | null) {
    if (!albumId) return;
    if (await act(() => api.updateAlbum(drive, albumId, { cover_id: entry?.id ?? null }), "Couldn't change the cover.")) {
      setSelected(new Set());
      setNotice(entry ? `${entry.name} is now the cover` : "The newest is the cover again");
    }
  }

  /** Changes something of the person, or of who is in what. */
  async function say(what: () => Promise<unknown>, failed: string) {
    const ok = await act(what, failed);
    await refreshPeople();
    return ok;
  }

  async function notThem(items: Entry[]) {
    if (!personId) return;
    const ids = items.map((e) => e.id);
    if (await say(() => api.removeFromPerson(drive, personId, ids), "Couldn't change who that is.")) {
      setSelected(new Set());
      setNotice(`${ids.length === 1 ? "1 item is" : `${ids.length} items are`} no longer with ${person?.name ?? "this person"}`);
    }
  }

  async function showThemBy(entry: GalleryEntry) {
    if (!personId) return;
    const done = await say(async () => {
      const { faces } = await api.fileFaces(drive, entry.id);
      const theirs = faces.filter((f) => f.person === personId);
      const face = theirs.find((f) => !f.maybe) ?? theirs[0];
      if (face && entry.media === "video" && frames) setFraming(face);
      else if (face) await api.chooseCover(drive, personId, face.id);
    }, "Couldn't change their picture.");
    if (done) setSelected(new Set());
  }

  const title = personId ? (person ? (person.name ?? "No name yet") : "Person") : albumId ? (album.data?.name ?? "Album") : page ? way.name : folderId ? (folder?.name ?? "Folder") : "Gallery";
  const missing =
    (albumId !== null && album.error instanceof ApiError && album.error.status === 404) ||
    ((folderId !== null || personId !== null || within !== null) && gallery.error instanceof ApiError && gallery.error.status === 404);
  const columns = columnsOf(TILES[tileSize], "0.25rem");
  const steps =
    personId
      ? [
          ...way.steps,
          { name: "People", to: peopleUrl(drive, within) },
          ...(byFolder || folderId ? [{ name: title, to: personUrl(drive, personId, within) }] : [{ name: title }]),
          ...(byFolder ? [{ name: "Folders" }] : []),
          ...(folderId ? [{ name: "Folders", to: personFoldersUrl(drive, personId) }, { name: folder?.name ?? "Folder" }] : []),
        ]
      : albumId
        ? [...way.steps, { name: "Albums", to: albumsUrl(drive, within) }, { name: title }]
        : page
          ? way.steps
          : folderId
            ? [{ name: "Folders", to: photoFoldersUrl(drive) }, { name: title }]
            : [];

  /** Changes how to search, what is typed looked for again. */
  function changeMode(next: SearchMode) {
    if (next === "content" && !vision.ready) return setDialog("content");
    setPreferContent(next === "content");
    if (next !== "content") setFuzzy(next === "similar");
    const words = typed.trim();
    if (words) setParams({ q: words, ...(next === "content" ? { by: "content" } : {}) }, { replace: true });
    else if (params.has("by")) setParams({}, { replace: true });
  }

  /** Shows what looks like a file, with Back to where this was. */
  function similar(entry: Entry) {
    setViewing(null);
    setSelected(new Set());
    setTyped("");
    setParams({ like: entry.id });
    window.scrollTo({ top: 0 });
  }

  async function readDates() {
    if (await act(() => api.readDates(drive), "Couldn't start reading dates.")) {
      await queryClient.invalidateQueries({ queryKey: ["dates", drive] });
    }
  }

  /** Under what was found, or in place of it. */
  const showWeaker =
    total >= MOST_FOUND ? null : match > -1 ? (
      <Button size="sm" disabled={gallery.isPlaceholderData} onClick={() => setLoosened({ searched, by: weaker + 0.5 })}>
        Show weaker matches
      </Button>
    ) : (
      weaker > 0 && <span className="text-sm text-muted">There are no weaker matches to show.</span>
    );
  const controls = [
    choice({
      label: "Show",
      value: kind,
      onChange: setKind,
      options: [
        { value: "all", label: "All", long: "Photos and videos" },
        { value: "image", label: "Photos", long: "Only photos" },
        { value: "video", label: "Videos", long: "Only videos" },
      ],
    }),
    { kind: "flag", label: "Starred", long: "Only starred", title: starredOnly ? "Show everything" : "Only what is starred, or in a starred folder", Icon: Star, on: starredOnly, onChange: setStarredOnly } as const,
    page !== null && hasInner && ({ kind: "flag", label: "This folder only", title: rightHere ? "Show what is in the folders inside this one too" : "Leave out what is in the folders inside this one", Icon: Folder, on: rightHere, onChange: setRightHere } as const),
    !ranked && order({ value: oldestFirst ? "oldest" : "newest", options: [["newest", "Newest first"], ["oldest", "Oldest first"]], onChange: (v) => setOldestFirst(v === "oldest") }),
    { kind: "size", value: tileSize, onChange: setTileSize } as const,
  ];

  return (
    <>
      <Page>
        <Bar drive={drive} steps={steps} covered={searchOpen || typed !== ""}>
          <SearchBox
            label={byContent ? "Describe a photo" : timeline ? "Search photos" : `Search ${title}`}
            value={typed}
            onChange={setTyped}
            onClear={() => setTyped("")}
            mode={byContent ? "content" : fuzzy ? "similar" : "exact"}
            modes={vision.server ? ["exact", "similar", "content"] : undefined}
            onMode={changeMode}
            busy={typed.trim() !== q || ((q !== "" || like !== null) && (gallery.isPending || gallery.isPlaceholderData))}
            expanded={searchOpen || typed !== ""}
            onExpand={setSearchOpen}
            inputRef={searchInput}
          />
        </Bar>
        <Main>
          <PageHeader
            title={title}
            picture={person && <PersonPicture drive={drive} person={person} className="h-16 w-16 shrink-0" />}
            also={
              person && person.other_names.length > 0 && (
                <p className="truncate text-sm text-muted" title={person.other_names.join(", ")}>
                  Also {person.other_names.join(", ")}
                </p>
              )
            }
            actions={
              <>
                {(timeline || (folderId && folderId !== "root" && !personId) || (personId && folderId === null && !byFolder)) && (
                  <FeedLink
                    drive={drive}
                    to={personId ? feedUrl(drive, within, personId, starredOnly) : feedUrl(drive, timeline ? null : folderId, null, starredOnly)}
                    title={
                      personId
                        ? "The photos and videos they are in, one at a time"
                        : timeline
                          ? "Photos and videos one at a time"
                          : "This folder’s photos and videos, and those of the folders in it, one at a time"
                    }
                  />
                )}
                {timeline && (
                  <Menu label="Gallery settings">
                    {(close) => (
                      <>
                        {vision.server && (
                          <MenuItem onSelect={() => (close(), setDialog("content"))}>
                            <ScanSearch size={16} />
                            Search by content…
                          </MenuItem>
                        )}
                        <MenuItem onSelect={() => (close(), setDialog("feed"))}>
                          <GalleryVerticalEnd size={16} />
                          Feed…
                        </MenuItem>
                      </>
                    )}
                  </Menu>
                )}
                {person && (
                  <Menu label="Person actions">
                    {(close) => (
                      <>
                        <MenuItem onSelect={() => (close(), setDialog("who"))}>
                          <Pencil size={16} />
                          {person.name ? "Rename…" : "Add a name…"}
                        </MenuItem>
                        {person.name && (
                          <MenuItem onSelect={() => (close(), setDialog("otherNames"))}>
                            <AtSign size={16} />
                            Other names…
                          </MenuItem>
                        )}
                        <MenuItem onSelect={() => (close(), setDialog("picture"))}>
                          <ImageIcon size={16} />
                          Choose their picture…
                        </MenuItem>
                        <MenuItem onSelect={() => (close(), setDialog("merge"))}>
                          <Users size={16} />
                          Same person as…
                        </MenuItem>
                        <MenuItem onSelect={() => (close(), void say(() => api.updatePerson(drive, person.id, { hidden: !person.hidden }), "Couldn't change that."))}>
                          {person.hidden ? <Eye size={16} /> : <EyeOff size={16} />}
                          {person.hidden ? "Show in People" : "Hide from People"}
                        </MenuItem>
                        <MenuDivider />
                        <MenuItem onSelect={() => (close(), setDialog("regroup"))}>
                          <RotateCcw size={16} />
                          Forget and regroup…
                        </MenuItem>
                      </>
                    )}
                  </Menu>
                )}
                {folderId && !personId && (
                  <Menu label="Folder actions">
                    {(close) => (
                      <>
                        <MenuItem
                          onSelect={() => {
                            close();
                            navigate(driveUrl(drive, folderId === "root" ? null : folderId));
                          }}
                        >
                          <FolderInput size={16} />
                          Open in Files
                        </MenuItem>
                        {folderId !== "root" && <FeedMenuItem drive={drive} folder={folderId} close={close} />}
                        {folderId !== "root" && (
                          <MenuItem onSelect={() => (close(), void hideFolder(folderId, !folderHidden).catch((e) => setNotice(e.message)))}>
                            {folderHidden ? <Eye size={16} /> : <EyeOff size={16} />}
                            {folderHidden ? "Show in Gallery" : "Hide from Gallery"}
                          </MenuItem>
                        )}
                      </>
                    )}
                  </Menu>
                )}
                {albumId && album.data && (
                  <Menu label="Album actions">
                    {(close) => (
                      <>
                        <MenuItem onSelect={() => (close(), setDialog("rename"))}>
                          <Pencil size={16} />
                          Rename album
                        </MenuItem>
                        <MenuItem onSelect={() => (close(), void setCover(null))}>
                          <ImageIcon size={16} />
                          Use the newest as cover
                        </MenuItem>
                        <MenuDivider />
                        <MenuItem danger onSelect={() => (close(), setDialog("delete"))}>
                          <Trash2 size={16} />
                          Delete album
                        </MenuItem>
                      </>
                    )}
                  </Menu>
                )}
              </>
            }
          >
            <span className="truncate">
              {folder && personId && `${folder.name} · `}
              {foldersShown && (theirFolders.data ? `In ${theirFolders.data.folders.length.toLocaleString()} ${theirFolders.data.folders.length === 1 ? "folder" : "folders"} · ` : "")}
              {gallery.isPending ? "Loading…" : gallery.isPlaceholderData ? "Searching…" : countText(total)}
              {like && " like the one you chose"}
              {q && !gallery.isPending && !gallery.isPlaceholderData && ` matching “${q}”`}
              {kind !== "all" && ` (${kind === "image" ? "photos" : "videos"} only)`}
              {starredOnly && " · starred"}
              {within && (
                <>
                  {" in "}
                  <FolderName drive={drive} id={within} />
                </>
              )}
              {page && rightHere && hasInner && " right in this folder"}
              {folderHidden && " · hidden from Gallery"}
            </span>
            {within && (
              <Link to={personId ? personUrl(drive, personId) : albumUrl(drive, albumId ?? "")} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                Show all
              </Link>
            )}
            {person && !person.name && (
              <button type="button" onClick={() => setDialog("who")} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                Add a name
              </button>
            )}
            {timeline && q && !byContent && <SearchAll drive={drive} q={q} />}
            {like && (
              <button type="button" onClick={() => setParams({})} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                Show all
              </button>
            )}
            {ranked && !doing("vision") && vision.here?.enabled && vision.here.missing > 0 && (
              <button type="button" onClick={() => setDialog("content")} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                {vision.here.missing.toLocaleString()} not searchable yet
              </button>
            )}
            {person && !ranked && <WorkChip tasks={pictures} />}
            {(timeline || ranked) && <WorkChip tasks={work} onDetails={work[0]?.kind === "dates" ? undefined : () => setDialog("content")} />}
            {!reading && !doing("dates") && (
              undated > 0 && (
                <button
                  type="button"
                  onClick={() => void readDates()}
                  title="Read when they were taken from the files themselves, on the server: photos' EXIF, and MP4 and MOV videos' creation time"
                  className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-ink/6 px-2.5 text-[13px] text-ink transition-colors hover:bg-ink/10"
                >
                  <CalendarClock size={14} aria-hidden="true" />
                  Read dates of {undated.toLocaleString()}
                </button>
              )
            )}
          </PageHeader>

          <Tabs drive={drive} folder={scope} person={personId} here={albumId ? "albums" : byFolder || (folderId && !page) ? "folders" : "photos"}>
            <ViewControls controls={foldersShown ? [sorted.control] : controls} />
          </Tabs>

          {missing ? (
            <ErrorNote>{personId ? "This person is no longer here. Their photos may be with someone else now." : albumId ? "This album no longer exists." : "This folder no longer exists."}</ErrorNote>
          ) : (
            <ErrorNote>{(gallery.error ?? theirFolders.error)?.message}</ErrorNote>
          )}

          {person && !person.sure && (
            <p className="mt-4 text-pretty text-sm text-muted">
              These faces are blurry, seen mostly in thumbnails and video previews, so some may be someone else’s.
            </p>
          )}
          {person?.sure && !q && !like && !byFolder && !folderId && <MaybeStrip drive={drive} person={person} folder={within} onSaid={maybes.said} />}

          {foldersShown && theirFolders.data?.folders.length === 0 && !missing && (
            <Empty title="In no folder yet" Icon={Folder}>
              {within ? `Folders in ${way.name} with photos or videos they are in for sure show up here.` : "Folders with photos or videos they are in for sure show up here, except those hidden from Gallery."}
            </Empty>
          )}
          {foldersShown && personId && (
            <ul className="mt-5 grid gap-x-4 gap-y-6" style={CARDS}>
              {sorted.list.map((f) => (
                <FolderCard key={f.id} drive={drive} folder={f} to={within ? personUrl(drive, personId, f.id) : personFoldersUrl(drive, personId, f.id)} menu={folderMenu.menu(f)} />
              ))}
            </ul>
          )}

          {!foldersShown && gallery.isSuccess && !gallery.isPlaceholderData && entries.length === 0 && !missing &&
            (like ? (
              <Empty title="Nothing else looks like it">
                Only photos and videos that look a lot like it are shown.
                {showWeaker && <span className="mt-4 block">{showWeaker}</span>}
              </Empty>
            ) : byContent && q ? (
              <Empty title={`Nothing looks like “${q}”`}>
                Try other words, or describe the whole picture, like “two people at a table outside”.
                {vision.here && vision.here.missing > 0 && " Some photos and videos haven’t been looked at yet."}
                {showWeaker && <span className="mt-4 block">{showWeaker}</span>}
              </Empty>
            ) : q ? (
              <Empty title={`Nothing matches “${q}”`}>
                {right
                  ? `Every word has to ${fuzzy ? "be close to one" : "be"} in the file’s name.`
                  : `Every word has to ${fuzzy ? "be close to one" : "be"} in the file’s name, in the name of a folder it is in, or in that of someone in it.`}
                {!fuzzy && " “Similar names” in the search box also finds those spelled a little differently."}
                {timeline && !starredOnly && " Folders hidden from Gallery aren’t searched."}
              </Empty>
            ) : starredOnly ? (
              <Empty title="Nothing starred here">
                Star photos, videos or whole folders, from their menu or the selection, to find them with this filter.
              </Empty>
            ) : albumId && within ? (
              <Empty title="Nothing here">Nothing in this album is from {way.name}.</Empty>
            ) : albumId ? (
              <Empty title="This album is empty">
                Select photos or videos in Gallery or in a folder, then choose Add to album.
              </Empty>
            ) : person?.sure && person.maybe > 0 ? (
              <Empty title="None for sure yet">Photos and videos show up here once you say which of the faces above are {person.name ?? "theirs"}.</Empty>
            ) : personId ? (
              <Empty title="No photos or videos of them">They may be in the trash, or in a folder hidden from Gallery.</Empty>
            ) : page && rightHere && hasInner ? (
              <Empty title="None right in this folder">
                They are in the folders inside it.
                <span className="mt-4 block">
                  <Button onClick={() => setRightHere(false)}>Show them too</Button>
                </span>
              </Empty>
            ) : folderId ? (
              <Empty title="No photos or videos here">They may have been moved, or put in the trash.</Empty>
            ) : (
              <Empty title={kind === "video" ? "No videos yet" : kind === "image" ? "No photos yet" : "No photos or videos yet"}>
                Photos and videos uploaded anywhere in {drive} show up here, newest first, except in folders hidden from
                Gallery.
              </Empty>
            ))}

          {!foldersShown && gallery.isPending && !missing && <TilesSkeleton columns={columns} />}
          {foldersShown && theirFolders.isPending && <CardsSkeleton columns={CARDS} />}

          {months.map(({ month, items }) => (
            // No scroll anchoring: it would move the page as the grids are measured, and Back would lose its place.
            <section key={month} className={`mt-5 [overflow-anchor:none] ${dimmed(gallery.isPlaceholderData)}`} aria-label={month ? monthName(month) : "Best matches"}>
              <h2 className="mb-2 text-sm font-semibold">
                {month ? monthName(month) : "Best matches first"}
                {month && (
                  <span className="ml-2 font-normal text-muted">{(counts.get(month) ?? items.length).toLocaleString()}</span>
                )}
              </h2>
              <VisibleGrid count={items.length} className="grid gap-1" style={columns} first={1}>
                {(from, to) => items.slice(from, to).map(({ entry, index }) => (
                  <Tile
                    key={entry.id}
                    drive={drive}
                    entry={entry}
                    selected={selected.has(entry.id)}
                    selecting={selecting}
                    onClick={(e) => click(index, e)}
                    onToggle={(range) => toggle(index, range)}
                    onStar={() => void star([entry])}
                  />
                ))}
              </VisibleGrid>
            </section>
          ))}
          {ranked && entries.length > 0 && !hasNextPage && <div className="mt-6 flex h-8 items-center justify-center">{showWeaker}</div>}
          <div ref={end} aria-hidden="true" />
          {isFetchingNextPage && <p className="mt-6 text-center text-sm text-muted">Loading more…</p>}
        </Main>

        <Dock>
          {notice && (
            <Notice onDismiss={() => setNotice(null)}>{notice}</Notice>
          )}
          {maybes.toast}
          {renamed && (
            <Notice
              onUndo={() =>
                void act(() => api.renameMany(drive, renamed.map((r) => ({ id: r.id, name: r.from }))), "Couldn't undo the rename.").then((ok) => ok && setRenamed(null))
              }
              onDismiss={() => setRenamed(null)}
            >
              Renamed {renamed.length.toLocaleString()} {renamed.length === 1 ? "item" : "items"}
            </Notice>
          )}
          {trashed && (
            <Notice
              onUndo={() => void act(() => api.restore(drive, trashed), "Couldn't take that out of the trash.").then(() => setTrashed(null))}
              onDismiss={() => setTrashed(null)}
            >
              Moved {trashed.length === 1 ? "1 item" : `${trashed.length} items`} to the trash
            </Notice>
          )}
          {selecting && (
            <SelectionBar
              drive={drive}
              chosen={chosen}
              onClear={() => setSelected(new Set())}
              onDownloadZip={() => void act(() => downloadZip(drive, chosen, title), "The zip couldn't be started.")}
              onRename={() => setDialog("renameFiles")}
              onBulkRename={() => setDialog("bulkRename")}
              onMove={() => setDialog("move")}
              onTrash={() => void trash(chosen)}
              onDelete={() => setDialog("deleteFiles")}
              onStar={() => void star(chosen)}
              extra={
                <>
                  <BarButton Icon={ImagePlus} label="Add to album" from="middle" onClick={() => setDialog("add")} />
                  {personId && <BarButton Icon={UserX} label={`Not ${person?.name ?? "this person"}`} from="middle" onClick={() => void notThem(chosen)} />}
                  {albumId && <BarButton Icon={ImageMinus} label="Remove from album" from="middle" onClick={() => void removeFromAlbum(chosen)} />}
                </>
              }
              extraItems={(close) => (
                <>
                  {chosen.length === 1 && (
                    <MenuItem
                      onSelect={() => {
                        close();
                        const path = chosen[0].path;
                        navigate(driveUrl(drive, path.length ? path[path.length - 1].id : null), { state: { show: chosen[0].id } });
                      }}
                    >
                      <FolderInput size={16} />
                      Show in folder
                    </MenuItem>
                  )}
                  {vision.ready && chosen.length === 1 && (
                    <MenuItem onSelect={() => (close(), similar(chosen[0]))}>
                      <ScanSearch size={16} />
                      Find similar
                    </MenuItem>
                  )}
                  {faces?.enabled && (
                    <MenuItem onSelect={() => (close(), setDialog("faces"))}>
                      <ScanFace size={16} />
                      Look for faces again…
                    </MenuItem>
                  )}
                  {personId && chosen.length === 1 && (
                    <MenuItem onSelect={() => (close(), void showThemBy(chosen[0]))}>
                      <UserRound size={16} />
                      Use as their picture
                    </MenuItem>
                  )}
                  {albumId && chosen.length === 1 && (
                    <MenuItem onSelect={() => (close(), void setCover(chosen[0]))}>
                      <ImageIcon size={16} />
                      Use as album cover
                    </MenuItem>
                  )}
                </>
              )}
            />
          )}
        </Dock>
      </Page>

      {viewing && (
        <Viewer
          drive={drive}
          entries={entries}
          nearby={entries}
          start={viewing}
          pathOf={(e) => (e as GalleryEntry).path}
          onClose={() => setViewing(null)}
          onStar={(e, on) => act(() => api.starMany(drive, [e.id], on), "Couldn't change the star.")}
          onTrash={(e) => trash([e])}
          onSimilar={vision.ready ? similar : undefined}
          startOf={(e) => (e as GalleryEntry).moment ?? undefined}
        />
      )}
      {folderMenu.over}
      {person && dialog === "who" && (
        <WhoDialog
          drive={drive}
          title={person.name ? `Rename ${person.name}` : "Who is this?"}
          face={person.cover}
          of={person.id}
          not={person.id}
          initial={person.name ?? ""}
          confirm
          onClose={() => setDialog(null)}
          onName={async (name) => {
            await api.updatePerson(drive, person.id, { name });
            await confirmShown(drive, person, person.id);
            await refreshPeople();
            setDialog(null);
          }}
          onPerson={async (p) => {
            await api.mergePeople(drive, p.id, [person.id]);
            await confirmShown(drive, person, p.id);
            navigate(personUrl(drive, p.id, within), { replace: true });
            await refreshPeople();
          }}
        />
      )}
      {person && dialog === "otherNames" && <OtherNamesDialog drive={drive} person={person} onClose={() => setDialog(null)} />}
      {person && framing && (
        <FrameDialog
          drive={drive}
          person={person.id}
          name={person.name}
          face={framing}
          onClose={() => setFraming(null)}
          onDone={() => setFraming(null)}
        />
      )}
      {person && dialog === "picture" && <ChoosePictureDialog drive={drive} person={person} onClose={() => setDialog(null)} onDone={setNotice} />}
      {person && dialog === "merge" && (
        <WhoDialog
          drive={drive}
          title="Who are they the same person as?"
          face={person.cover}
          of={person.id}
          not={person.id}
          confirm
          keeps={person.name}
          onClose={() => setDialog(null)}
          onPerson={async (p) => {
            await api.mergePeople(drive, person.id, [p.id]);
            await refreshPeople();
            setDialog(null);
          }}
        />
      )}
      {person && dialog === "regroup" && (
        <Dialog title={`Forget ${person.name ?? "this person"}?`} onClose={() => setDialog(null)}>
          <p className="text-pretty text-sm text-muted">
            {person.name ? "The name goes, and so does what you corrected here. " : "What you corrected here goes. "}
            Their photos stay, and the faces in them are put together again from the start, which can undo a wrong merge.
          </p>
          <DialogActions>
            <Button onClick={() => setDialog(null)}>Cancel</Button>
            <Button
              variant="danger"
              onClick={() => {
                setDialog(null);
                // Left first: there is nothing to refresh here once they are gone.
                api.forgetPerson(drive, person.id).then(
                  () => {
                    navigate(peopleUrl(drive, within), { replace: true });
                    void refreshPeople();
                  },
                  (e: Error) => setNotice(e.message),
                );
              }}
            >
              Forget and regroup
            </Button>
          </DialogActions>
        </Dialog>
      )}
      {dialog === "faces" && chosen.length > 0 && (
        <LookAgainDialog
          drive={drive}
          files={chosen.map((e) => ({ id: e.id, video: e.media === "video", size: e.size }))}
          onClose={() => setDialog(null)}
          onDone={(message) => {
            setDialog(null);
            setSelected(new Set());
            setNotice(message);
          }}
        />
      )}
      {dialog === "content" && <ContentSearchDialog drive={drive} onClose={() => setDialog(null)} />}
      {dialog === "renameFiles" && chosen[0] && (
        <NameDialog
          title={`Rename ${chosen[0].name}`}
          label="New name"
          initial={chosen[0].name}
          action="Rename"
          busyAction="Renaming…"
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            await api.rename(drive, chosen[0].id, name);
            await refresh();
            setDialog(null);
          }}
        />
      )}
      {dialog === "bulkRename" && chosen.length > 0 && (
        <BulkRenameDialog
          drive={drive}
          items={toRename}
          others={NO_OTHERS}
          onClose={() => setDialog(null)}
          onRenamed={(done) => {
            setRenamed(done);
            setDialog(null);
            void refresh();
          }}
        />
      )}
      {dialog === "move" && chosen.length > 0 && (
        <MoveDialog
          drive={drive}
          entries={chosen}
          from={chosen.every((e) => parentOf(e) === parentOf(chosen[0])) ? parentOf(chosen[0]) : undefined}
          onClose={() => setDialog(null)}
          onMoved={() => {
            setNotice(`Moved ${chosen.length === 1 ? "1 item" : `${chosen.length.toLocaleString()} items`}`);
            setDialog(null);
            setSelected(new Set());
            void refresh();
          }}
        />
      )}
      {dialog === "feed" && feedSettings.data && (
        <FeedSettingsDialog drive={drive} settings={feedSettings.data} onClose={() => setDialog(null)} />
      )}
      {dialog === "deleteFiles" && chosen.length > 0 && (
        <DeleteNodeDialog
          entries={chosen}
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api.removeMany(drive, chosen.map((e) => e.id));
            setSelected(new Set());
            setDialog(null);
            await refresh();
          }}
        />
      )}
      {dialog === "add" && (
        <AddToAlbumDialog
          drive={drive}
          ids={chosen.map((e) => e.id)}
          onClose={() => setDialog(null)}
          onDone={(message) => {
            setDialog(null);
            setSelected(new Set());
            setNotice(message);
          }}
        />
      )}
      {dialog === "rename" && album.data && (
        <NameDialog
          title={`Rename ${album.data.name}`}
          label="Album name"
          initial={album.data.name}
          action="Rename"
          busyAction="Renaming…"
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            await api.updateAlbum(drive, album.data.id, { name });
            await refresh();
            setDialog(null);
          }}
        />
      )}
      {dialog === "delete" && album.data && (
        <DeleteAlbumDialog
          album={album.data}
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api.deleteAlbum(drive, album.data.id);
            navigate(albumsUrl(drive, within), { replace: true });
            await refresh();
          }}
        />
      )}
    </>
  );
}

function Tile({
  drive,
  entry,
  selected,
  selecting,
  onClick,
  onToggle,
  onStar,
}: {
  drive: string;
  entry: GalleryEntry;
  selected: boolean;
  selecting: boolean;
  onClick: (e: MouseEvent) => void;
  onToggle: (range: boolean) => void;
  onStar: () => void;
}) {
  const [hovered, setHovered] = useState(false);
  const cycles = entry.media === "video" && !!entry.sheet && canSheet(entry);
  return (
    <li
      className="group relative aspect-square select-none"
      onPointerEnter={cycles ? (e) => e.pointerType === "mouse" && setHovered(true) : undefined}
      onPointerLeave={cycles ? () => setHovered(false) : undefined}
    >
      <button
        type="button"
        onClick={onClick}
        aria-label={entry.name}
        title={entry.score === undefined ? entry.name : `${entry.name}\nMatch: ${entry.score.toFixed(2)}`}
        aria-pressed={selecting ? selected : undefined}
        className={`block h-full w-full overflow-hidden rounded-md outline-none transition focus-visible:ring-2 focus-visible:ring-accent ${selected ? "ring-2 ring-accent ring-offset-2 ring-offset-paper brightness-90" : ""}`}
      >
        <Picture drive={drive} id={entry.id} className="h-full w-full" />
        {cycles && <Cycle drive={drive} entry={entry} active={hovered} />}
        {entry.media === "video" && (
          <span className="absolute bottom-1.5 left-1.5 flex items-center gap-1 rounded bg-black/65 p-1 text-white" title="Video">
            <Play size={11} className="fill-current" aria-hidden="true" />
            <span className="sr-only">Video</span>
            {entry.moment != null && <span className="pr-0.5 text-[11px] leading-none tabular-nums">{formatLength(entry.moment)}</span>}
          </span>
        )}
      </button>
      {entry.score !== undefined && (
        <span className="pointer-events-none absolute right-1.5 top-1.5 rounded bg-black/65 px-1 py-0.5 text-[11px] leading-none tabular-nums text-white opacity-0 group-hover:opacity-100" aria-hidden="true">
          {entry.score.toFixed(2)}
        </span>
      )}
      {/* Without hover only a filled one shows; the viewer has the button too. */}
      <button
        type="button"
        onClick={onStar}
        aria-pressed={!!entry.starred}
        aria-label={`Star ${entry.name}`}
        title={entry.starred ? "Remove from starred" : "Add to starred"}
        className={`absolute bottom-0.5 right-0.5 flex h-7 w-7 items-center justify-center rounded-md text-white outline-none transition-opacity focus-visible:ring-2 focus-visible:ring-accent ${
          entry.starred ? "" : "opacity-0 group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:hidden"
        }`}
      >
        <Star size={16} className={`drop-shadow-[0_0_2px_rgb(0_0_0/0.8)] ${entry.starred ? "fill-current" : ""}`} aria-hidden="true" />
      </button>
      <button
        type="button"
        onClick={(e) => onToggle(e.shiftKey)}
        role="checkbox"
        aria-checked={selected}
        aria-label={`Select ${entry.name}`}
        className={`absolute left-1.5 top-1.5 flex h-6 w-6 items-center justify-center rounded-full border-2 transition-opacity ${
          selected
            ? "border-accent bg-accent text-paper opacity-100"
            : `border-white bg-black/25 text-transparent ${selecting ? "opacity-100" : "opacity-0 group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100"}`
        }`}
      >
        <Check size={14} strokeWidth={3} aria-hidden="true" />
      </button>
    </li>
  );
}
