import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  ChevronLeft,
  FolderInput,
  Image as ImageIcon,
  ImageOff,
  Images,
  ImagePlus,
  Pencil,
  Play,
  Plus,
  Star,
  StarOff,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api, ApiError, type PhotoAlbum, type Entry, type GalleryEntry } from "../api";
import { AddToAlbumDialog, albumsKey, countText, DeleteAlbumDialog, Picture } from "../components/albums";
import { NameDialog } from "../components/fileDialogs";
import { Menu, MenuDivider, MenuItem } from "../components/menu";
import { Dock, Page, Toast, Topbar } from "../components/shell";
import { Button, ErrorNote, ICON_BUTTON, Segmented, TileSizeToggle, useSavedTileSize, type TileSize } from "../components/ui";
import { Viewer } from "../components/viewer";
import { albumsUrl, albumUrl, driveUrl, photosUrl } from "../format";

/** How many are fetched at a time, as the page nears the end of what it has. */
const PAGE = 300;
const TILE_PX: Record<TileSize, number> = { small: 96, medium: 136, large: 184, xlarge: 260 };
type Kind = "all" | "image" | "video";

/** "December 2026", from "2026-12". */
function monthName(month: string): string {
  const [y, m] = month.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString(undefined, { month: "long", year: "numeric", timeZone: "UTC" });
}

/** The gallery's months are in UTC, as the server counts them. */
const monthOf = (at: number) => new Date(at * 1000).toISOString().slice(0, 7);

const where = (drive: string, e: GalleryEntry) => [drive, ...e.path.map((c) => c.name)].join(" › ");

/**
 * Every photo and video in a drive, newest first and by month (`photos`),
 * the drive's albums (`albums`), or one album (`album`).
 */
export default function GalleryPage({ view }: { view: "photos" | "albums" | "album" }) {
  const { drive = "", albumId = "" } = useParams();
  return view === "albums" ? <AlbumsView drive={drive} /> : <PhotosView drive={drive} albumId={view === "album" ? albumId : null} />;
}

/** Photos and Albums, as tabs under the title. */
function Tabs({ drive, here }: { drive: string; here: "photos" | "albums" }) {
  const tab = (on: boolean) =>
    `inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-[13px] transition-colors ${on ? "bg-ink/9 text-ink" : "text-muted hover:text-ink"}`;
  return (
    <nav aria-label="Gallery" className="flex gap-1">
      <Link to={photosUrl(drive)} aria-current={here === "photos" ? "page" : undefined} className={tab(here === "photos")}>
        <ImageIcon size={15} aria-hidden="true" />
        Photos
      </Link>
      <Link to={albumsUrl(drive)} aria-current={here === "albums" ? "page" : undefined} className={tab(here === "albums")}>
        <Images size={15} aria-hidden="true" />
        Albums
      </Link>
    </nav>
  );
}

function Bar({ drive, title, back }: { drive: string; title: string; back?: string }) {
  return (
    <Topbar>
      <Link
        to={back ?? driveUrl(drive)}
        className={ICON_BUTTON}
        aria-label={back ? "Back to albums" : `Back to ${drive}`}
        title={back ? "Back to albums" : `Back to ${drive}`}
      >
        <ChevronLeft size={18} aria-hidden="true" />
      </Link>
      <span className="min-w-0 truncate px-1 text-[15px] font-semibold tracking-tight">{title}</span>
    </Topbar>
  );
}

function Empty({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center px-4 py-20 text-center">
      <span className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink/6 text-muted">
        <ImageOff size={22} aria-hidden="true" />
      </span>
      <p className="mt-4 text-sm font-medium">{title}</p>
      <p className="mt-1 max-w-sm text-pretty text-sm text-muted">{children}</p>
    </div>
  );
}

// --- the photos, all of them or one album's --------------------------------------

function PhotosView({ drive, albumId }: { drive: string; albumId: string | null }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<Kind>("all");
  const [tileSize, setTileSize] = useSavedTileSize("tgdrive.galleryTileSize");
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const anchor = useRef<number | null>(null);
  const [viewing, setViewing] = useState<Entry | null>(null);
  const [dialog, setDialog] = useState<"add" | "rename" | "delete" | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [trashed, setTrashed] = useState<string[] | null>(null);
  const end = useRef<HTMLDivElement>(null);

  const album = useQuery({
    queryKey: [...albumsKey(drive), albumId],
    queryFn: () => api.photoAlbum(drive, albumId ?? ""),
    enabled: albumId !== null,
  });
  // Under "nodes", so a change anywhere in the drive (a move, the trash) refreshes it.
  const gallery = useInfiniteQuery({
    queryKey: ["nodes", drive, "gallery", kind, albumId],
    queryFn: ({ pageParam }) => api.gallery(drive, { kind: kind === "all" ? null : kind, album: albumId }, pageParam, PAGE),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((n, p) => n + p.entries.length, 0);
      return loaded < last.total && last.entries.length > 0 ? loaded : undefined;
    },
  });

  const entries = useMemo(() => gallery.data?.pages.flatMap((p) => p.entries) ?? [], [gallery.data]);
  const total = gallery.data?.pages[0]?.total ?? 0;
  const counts = useMemo(
    () => new Map((gallery.data?.pages[0]?.months ?? []).map((m) => [m.month, m.count])),
    [gallery.data],
  );
  const months = useMemo(() => {
    const out: { month: string; items: { entry: GalleryEntry; index: number }[] }[] = [];
    entries.forEach((entry, index) => {
      const month = monthOf(entry.at);
      if (out.length === 0 || out[out.length - 1].month !== month) out.push({ month, items: [] });
      out[out.length - 1].items.push({ entry, index });
    });
    return out;
  }, [entries]);

  const chosen = entries.filter((e) => selected.has(e.id));
  const selecting = chosen.length > 0;

  useEffect(() => {
    setSelected(new Set());
    anchor.current = null;
  }, [drive, albumId, kind]);

  // Fetch more as the end of what is loaded comes near.
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = gallery;
  useEffect(() => {
    const el = end.current;
    if (!el || !hasNextPage) return;
    const observer = new IntersectionObserver(
      ([e]) => {
        if (e.isIntersecting && !isFetchingNextPage) void fetchNextPage();
      },
      { rootMargin: "1500px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage, entries.length]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (viewing || document.querySelector("dialog[open]")) return;
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      if (e.key === "Escape" && selecting) setSelected(new Set());
      else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a" && entries.length > 0) {
        e.preventDefault();
        setSelected(new Set(entries.map((x) => x.id)));
      } else if (e.key === "Delete" && selecting) void trash(chosen);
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
    if (await act(() => api.trashMany(drive, ids), "Couldn't move that to the trash.")) {
      setSelected(new Set());
      setTrashed(ids);
    }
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

  const title = albumId ? (album.data?.name ?? "Album") : "Photos";
  const missing = albumId !== null && album.error instanceof ApiError && album.error.status === 404;
  const px = TILE_PX[tileSize];

  return (
    <>
      <Page>
        <Bar drive={drive} title={title} back={albumId ? albumsUrl(drive) : undefined} />
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <div className="flex flex-wrap items-end gap-x-4 gap-y-3">
            <div className="min-w-0 flex-1">
              <h1 className="truncate text-2xl font-semibold tracking-tight">{title}</h1>
              <p className="mt-1 text-sm text-muted" aria-live="polite">
                {gallery.isPending ? "Loading…" : countText(total)}
                {kind !== "all" && ` (${kind === "image" ? "photos" : "videos"} only)`}
              </p>
            </div>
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
          </div>

          <div className="sticky top-14 z-20 -mx-4 mt-3 flex h-12 items-center gap-2 bg-paper px-4 @3xl:-mx-8 @3xl:px-8">
            {albumId ? <span className="flex-1" /> : <div className="flex-1"><Tabs drive={drive} here="photos" /></div>}
            <Segmented
              label="Show"
              value={kind}
              onChange={setKind}
              options={[
                { value: "all", label: "All" },
                { value: "image", label: "Photos" },
                { value: "video", label: "Videos" },
              ]}
            />
            <TileSizeToggle size={tileSize} onChange={setTileSize} />
          </div>

          {missing ? (
            <ErrorNote>This album no longer exists.</ErrorNote>
          ) : (
            <ErrorNote>{gallery.error ? gallery.error.message : null}</ErrorNote>
          )}

          {gallery.isSuccess && entries.length === 0 && !missing &&
            (albumId ? (
              <Empty title="This album is empty">
                Select photos or videos in Photos or in a folder, then choose Add to album.
              </Empty>
            ) : (
              <Empty title={kind === "video" ? "No videos yet" : kind === "image" ? "No photos yet" : "No photos or videos yet"}>
                Photos and videos uploaded anywhere in {drive} show up here, newest first.
              </Empty>
            ))}

          {months.map(({ month, items }) => (
            <section key={month} className="mt-5" aria-label={monthName(month)}>
              <h2 className="mb-2 text-sm font-semibold">
                {monthName(month)}
                <span className="ml-2 font-normal text-muted">{(counts.get(month) ?? items.length).toLocaleString()}</span>
              </h2>
              <ul className="grid gap-1" style={{ gridTemplateColumns: `repeat(auto-fill, minmax(${px}px, 1fr))` }}>
                {items.map(({ entry, index }) => (
                  <Tile
                    key={entry.id}
                    drive={drive}
                    entry={entry}
                    selected={selected.has(entry.id)}
                    selecting={selecting}
                    onClick={(e) => click(index, e)}
                    onToggle={(range) => toggle(index, range)}
                  />
                ))}
              </ul>
            </section>
          ))}
          <div ref={end} aria-hidden="true" />
          {isFetchingNextPage && <p className="mt-6 text-center text-sm text-muted">Loading more…</p>}
        </main>

        <Dock>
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
                Moved {trashed.length === 1 ? "1 item" : `${trashed.length} items`} to the trash
              </span>
              <Button
                size="sm"
                onClick={() =>
                  void act(() => api.restore(drive, trashed), "Couldn't take that out of the trash.").then(() => setTrashed(null))
                }
              >
                Undo
              </Button>
              <button type="button" onClick={() => setTrashed(null)} aria-label="Dismiss" className={ICON_BUTTON}>
                <X size={16} />
              </button>
            </Toast>
          )}
          {selecting && (
            <div
              role="toolbar"
              aria-label="Selection"
              className="flex max-w-full flex-wrap items-center gap-1 rounded-2xl border border-line bg-surface p-1.5 shadow-xl shadow-black/25"
            >
              <button type="button" onClick={() => setSelected(new Set())} aria-label="Clear selection" title="Clear selection (Esc)" className={ICON_BUTTON}>
                <X size={17} />
              </button>
              <span className="pl-1 pr-2 text-sm tabular-nums" aria-live="polite">
                {chosen.length.toLocaleString()} selected
              </span>
              <Button size="sm" onClick={() => setDialog("add")}>
                <ImagePlus size={14} aria-hidden="true" />
                Add to album
              </Button>
              {albumId && (
                <Button size="sm" onClick={() => void removeFromAlbum(chosen)}>
                  <X size={14} aria-hidden="true" />
                  Remove from album
                </Button>
              )}
              <Menu label="More for the selection">
                {(close) => (
                  <>
                    <MenuItem onSelect={() => (close(), void star(chosen))}>
                      {chosen.every((e) => e.starred) ? <StarOff size={16} /> : <Star size={16} />}
                      {chosen.every((e) => e.starred) ? "Remove from starred" : "Add to starred"}
                    </MenuItem>
                    {chosen.length === 1 && (
                      <MenuItem
                        onSelect={() => {
                          close();
                          const path = chosen[0].path;
                          navigate(driveUrl(drive, path.length ? path[path.length - 1].id : null));
                        }}
                      >
                        <FolderInput size={16} />
                        Show in folder
                      </MenuItem>
                    )}
                    {albumId && chosen.length === 1 && (
                      <MenuItem onSelect={() => (close(), void setCover(chosen[0]))}>
                        <ImageIcon size={16} />
                        Use as album cover
                      </MenuItem>
                    )}
                    <MenuDivider />
                    <MenuItem danger onSelect={() => (close(), void trash(chosen))}>
                      <Trash2 size={16} />
                      Move to trash
                    </MenuItem>
                  </>
                )}
              </Menu>
            </div>
          )}
        </Dock>
      </Page>

      {viewing && (
        <Viewer
          drive={drive}
          entries={entries}
          nearby={entries}
          start={viewing}
          locationOf={(e) => where(drive, e as GalleryEntry)}
          onClose={() => setViewing(null)}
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
            navigate(albumsUrl(drive), { replace: true });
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
}: {
  drive: string;
  entry: GalleryEntry;
  selected: boolean;
  selecting: boolean;
  onClick: (e: MouseEvent) => void;
  onToggle: (range: boolean) => void;
}) {
  return (
    <li className="group relative aspect-square select-none">
      <button
        type="button"
        onClick={onClick}
        aria-label={entry.name}
        title={entry.name}
        aria-pressed={selecting ? selected : undefined}
        className={`block h-full w-full overflow-hidden rounded-md outline-none transition focus-visible:ring-2 focus-visible:ring-accent ${selected ? "ring-2 ring-accent ring-offset-2 ring-offset-paper brightness-90" : ""}`}
      >
        <Picture drive={drive} id={entry.id} className="h-full w-full" />
        {entry.media === "video" && (
          <span className="absolute bottom-1.5 left-1.5 flex items-center rounded bg-black/65 p-1 text-white" title="Video">
            <Play size={11} className="fill-current" aria-hidden="true" />
            <span className="sr-only">Video</span>
          </span>
        )}
        {entry.starred && (
          <Star size={14} className="absolute bottom-1.5 right-1.5 fill-current text-white drop-shadow" aria-label="Starred" />
        )}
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

// --- the albums ----------------------------------------------------------------

function AlbumsView({ drive }: { drive: string }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const albums = useQuery({ queryKey: albumsKey(drive), queryFn: () => api.photoAlbums(drive) });
  const [creating, setCreating] = useState(false);
  const list: PhotoAlbum[] = albums.data?.albums ?? [];

  return (
    <>
      <Page>
        <Bar drive={drive} title="Albums" />
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <h1 className="text-2xl font-semibold tracking-tight">Albums</h1>
          <p className="mt-1 text-sm text-muted">
            {albums.isPending ? "Loading…" : `${list.length} ${list.length === 1 ? "album" : "albums"}`}
          </p>
          <div className="sticky top-14 z-20 -mx-4 mt-3 flex h-12 items-center gap-2 bg-paper px-4 @3xl:-mx-8 @3xl:px-8">
            <div className="flex-1">
              <Tabs drive={drive} here="albums" />
            </div>
            <Button size="sm" onClick={() => setCreating(true)}>
              <Plus size={14} aria-hidden="true" />
              New album
            </Button>
          </div>
          <ErrorNote>{albums.error ? albums.error.message : null}</ErrorNote>
          {albums.isSuccess && list.length === 0 && (
            <Empty title="No albums yet">
              Make one here, or select photos and videos in Photos or in a folder and choose Add to album.
            </Empty>
          )}
          <ul className="mt-5 grid gap-x-4 gap-y-6" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))" }}>
            {list.map((album) => (
              <li key={album.id}>
                <Link to={albumUrl(drive, album.id)} className="group block rounded-xl outline-none focus-visible:ring-2 focus-visible:ring-accent">
                  {album.cover ? (
                    <Picture drive={drive} id={album.cover} className="aspect-square w-full rounded-xl transition group-hover:brightness-95" />
                  ) : (
                    <span className="flex aspect-square w-full items-center justify-center rounded-xl bg-ink/5">
                      <Images size={32} className="text-muted" aria-hidden="true" />
                    </span>
                  )}
                  <span className="mt-2 block truncate text-sm font-medium">{album.name}</span>
                  <span className="block text-xs text-muted">{countText(album.count)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </main>
      </Page>
      {creating && (
        <NameDialog
          title="New album"
          label="Album name"
          action="Create album"
          busyAction="Creating…"
          onClose={() => setCreating(false)}
          onSubmit={async (name) => {
            const album = await api.createAlbum(drive, name);
            await queryClient.invalidateQueries({ queryKey: albumsKey(drive) });
            navigate(albumUrl(drive, album.id));
          }}
        />
      )}
    </>
  );
}
