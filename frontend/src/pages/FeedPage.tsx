import { useInfiniteQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import {
  Download, FolderInput, ImagePlus, Pause, Settings2, Shuffle, SquareArrowOutUpRight, Star, Trash, Trash2, Volume2, VolumeX, X,
} from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { api, ApiError, type FeedEntry, type FeedOrder, type FeedScope } from "../api";
import { AddToAlbumDialog } from "../components/albums";
import { FeedOrderMenu, FeedSettingsDialog, savedFeedOrder, saveFeedOrder, useFeedSettings } from "../components/feed";
import { usePeople } from "../components/people";
import { DeleteNodeDialog } from "../components/fileDialogs";
import { FolderName } from "../components/FolderPicker";
import { useLoadedFile } from "../components/loadedFile";
import { Loading } from "../components/loading";
import { Menu, MenuItem } from "../components/menu";
import { Viewer } from "../components/viewer";
import { driveUrl, isConvertedImage, isTransportStream, photosUrl } from "../format";
import { useSavedFlag } from "../saved";
import { cachedThumbnail, loadThumbnail, useThumbnailVersion } from "../thumbs";
import { useReturnedVideo, useVideoAway } from "../videoHost";

/** How many are fetched at a time. */
const PAGE = 20;
/** Slides this far from the one on screen have their media; the others are empty boxes. */
const MOUNTED = 2;
/** More is fetched once this few are left. */
const LEFT = 6;
/** Larger photos are fetched only once on screen, not one ahead. */
const PHOTO_AHEAD_LIMIT = 16 * 1024 * 1024;
/** How much of a video's start the server fetches from Telegram before it is scrolled to. */
const VIDEO_AHEAD = 4 * 1024 * 1024;

type Feed = InfiniteData<{ total: number; entries: FeedEntry[] }, number>;
const newSeed = () => Math.floor(Math.random() * 2 ** 31);
/** The seed is only part of it for a shuffle. */
const feedKey = (drive: string, scope: FeedScope, order: FeedOrder, seed: number) =>
  ["nodes", drive, "feed", scope, order.by === "shuffle" ? seed : order];

/** How long a feed left for another page is kept, to go on from where it was. */
const HELD = 30 * 60 * 1000;
/** Where each feed was left, by its address: `id` was on screen, `at` places down of `total`. Only in memory, so a refresh starts afresh. */
type Place = { order: FeedOrder; seed: number; id: string | null; at: number; total: number; left: number };
const places = new Map<string, Place>();

function heldPlace(address: string): Place | null {
  const place = places.get(address);
  return place && Date.now() - place.left < HELD ? place : null;
}

function useThumb(drive: string, id: string): string | null {
  const [url, setUrl] = useState(() => cachedThumbnail(drive, id) ?? null);
  const version = useThumbnailVersion(drive, id);
  useEffect(() => {
    let live = true;
    void loadThumbnail(drive, id).then((u) => live && setUrl(u));
    return () => {
      live = false;
    };
  }, [drive, id, version]);
  return url;
}

/** The thumbnail, blurred to fill the screen behind what is shown. */
function Backdrop({ thumb }: { thumb: string | null }) {
  if (!thumb) return null;
  return <img src={thumb} alt="" aria-hidden="true" className="absolute inset-0 h-full w-full scale-110 object-cover opacity-40 blur-2xl" />;
}

function FeedPhoto({ drive, entry, active, near }: { drive: string; entry: FeedEntry; active: boolean; near: boolean }) {
  const thumb = useThumb(drive, entry.id);
  const [loaded, setLoaded] = useState(false);
  const wanted = active || (near && entry.size <= PHOTO_AHEAD_LIMIT);
  const url = isConvertedImage(entry.name) ? api.previewUrl(drive, entry.id) : api.fileUrl(drive, entry.id, true);
  const { src } = useLoadedFile(url, wanted, undefined, true);
  return (
    <>
      <Backdrop thumb={thumb} />
      {thumb && !loaded && <img src={thumb} alt="" className="absolute inset-0 h-full w-full object-contain" />}
      {wanted && src && (
        <img
          src={src}
          alt={entry.name}
          onLoad={() => setLoaded(true)}
          className={`absolute inset-0 h-full w-full object-contain ${loaded ? "" : "opacity-0"}`}
        />
      )}
    </>
  );
}

function FeedVideo({ drive, entry, active, near, sound, paused, onTap, onOpen }: {
  drive: string;
  entry: FeedEntry;
  active: boolean;
  near: boolean;
  sound: boolean;
  paused: boolean;
  onTap: () => void;
  onOpen: () => void;
}) {
  const ref = useRef<HTMLVideoElement>(null);
  const thumb = useThumb(drive, entry.id);
  const [failed, setFailed] = useState(isTransportStream(entry.name));
  const [shown, setShown] = useState(0);
  const [waiting, setWaiting] = useState(true);

  useEffect(() => {
    const video = ref.current;
    if (!video) return;
    if (active && !paused) void video.play().catch(() => undefined);
    else video.pause();
  }, [active, paused, failed]);
  // Each time it comes on screen, from the start.
  useEffect(() => {
    if (!active && ref.current && ref.current.currentTime > 0) ref.current.currentTime = 0;
  }, [active]);

  if (failed) {
    return (
      <>
        <Backdrop thumb={thumb} />
        {thumb && <img src={thumb} alt="" className="absolute inset-0 h-full w-full object-contain opacity-60" />}
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 text-center text-white">
          <p className="text-sm">This video can’t play here.</p>
          <button type="button" onClick={onOpen} className="rounded-lg bg-white/15 px-3 py-1.5 text-sm hover:bg-white/25">
            Open it in the viewer
          </button>
        </div>
      </>
    );
  }
  return (
    <>
      <Backdrop thumb={thumb} />
      <video
        ref={ref}
        src={api.fileUrl(drive, entry.id, true)}
        poster={thumb ?? undefined}
        loop
        playsInline
        muted={!sound || !active}
        preload={active ? "auto" : near ? "metadata" : "none"}
        onClick={onTap}
        onError={() => setFailed(true)}
        onWaiting={() => setWaiting(true)}
        onPlaying={() => setWaiting(false)}
        onTimeUpdate={(e) => {
          const v = e.currentTarget;
          if (active && v.duration > 0) setShown(v.currentTime / v.duration);
        }}
        onLoadedMetadata={(e) => {
          // Learned here, a video's shape lets the feed keep to upright ones; it is sent only if not known.
          const v = e.currentTarget;
          if ((entry.width && entry.duration) || !v.videoWidth || !Number.isFinite(v.duration)) return;
          void api.putFileInfo(drive, entry.id, { width: v.videoWidth, height: v.videoHeight, duration: Math.round(v.duration * 1000) / 1000 })
            .catch(() => undefined);
        }}
        className="absolute inset-0 h-full w-full object-contain"
      />
      {active && paused && (
        <span className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <span className="rounded-full bg-black/45 p-4 text-white">
            <Pause size={34} className="fill-current" aria-hidden="true" />
          </span>
        </span>
      )}
      {active && waiting && !paused && (
        <span className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <Loading />
        </span>
      )}
      {active && (
        <span className="absolute inset-x-0 bottom-0 h-0.5 bg-white/20">
          <span className="block h-full bg-white" style={{ width: `${shown * 100}%` }} />
        </span>
      )}
    </>
  );
}

/** One of the buttons down the right side. */
function Side({ label, onClick, children }: { label: string; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      title={label}
      className="flex h-11 w-11 items-center justify-center rounded-full bg-black/35 text-white backdrop-blur transition-colors hover:bg-black/55"
    >
      {children}
    </button>
  );
}

const TOP_BUTTON = "inline-flex rounded-lg p-2 text-white/85 hover:bg-white/10 hover:text-white";

/** Photos and videos one at a time, full screen, shuffled or in order: /d/:drive/photos/feed, and
 * `?folder=ID` for only what is in one folder, at any depth, `?person=ID` for only what they are in,
 * and `?starred=true` for only what is starred. */
export default function FeedPage() {
  const { drive = "" } = useParams();
  const [params] = useSearchParams();
  const scope = { folder: params.get("folder"), person: params.get("person"), starred: params.get("starred") === "true" };
  const address = JSON.stringify([drive, scope]);
  return <FeedOf key={address} address={address} drive={drive} scope={scope} />;
}

function FeedOf({ address, drive, scope }: { address: string; drive: string; scope: FeedScope }) {
  const { folder, person, starred } = scope;
  const people = usePeople(drive, person !== null);
  const personName = person ? (people.data?.people.find((p) => p.id === person)?.name ?? "No name yet") : null;
  const navigate = useNavigate();
  // Back where it was opened from: Files, a folder in Gallery, the timeline.
  const leave = () => ((window.history.state?.idx ?? 0) > 0 ? navigate(-1) : navigate(photosUrl(drive)));
  const queryClient = useQueryClient();
  const settings = useFeedSettings(drive);
  // Back where it was left, if that wasn't long ago and what it showed is still here.
  const [held] = useState(() => {
    const place = heldPlace(address);
    if (!place) return null;
    const had = queryClient.getQueryData<Feed>(feedKey(drive, scope, place.order, place.seed))?.pages.flatMap((p) => p.entries) ?? [];
    const index = had.findIndex((e) => e.id === place.id);
    return { ...place, at: index >= 0 ? index : Math.max(0, Math.min(place.at, had.length - 1)) };
  });
  const [order, setOrder] = useState(() => held?.order ?? savedFeedOrder());
  const [seed, setSeed] = useState(() => held?.seed ?? newSeed());
  const [at, setAt] = useState(held?.at ?? 0);
  /** The one on screen, kept there when others come or go before it. */
  const onScreen = useRef<string | null>(held?.id ?? null);
  /** How many there were when it was last found. */
  const totalThen = useRef(held?.total ?? 0);
  const [paused, setPaused] = useState(false);
  const [sound, setSound] = useSavedFlag("tgdrive.feedSound");
  // Silent beside a video playing picture in picture; still while that one is back in a viewer over the feed.
  const away = useVideoAway();
  const returned = useReturnedVideo() !== null;
  const [dialog, setDialog] = useState<"settings" | "album" | "delete" | "view" | null>(null);
  /** What was just taken out of the feed, and how to put it back. */
  const [undo, setUndo] = useState<{ message: string; id: string; failed: string; run: () => Promise<unknown> } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const warmed = useRef(new Set<string>());

  const feed = useInfiniteQuery({
    queryKey: feedKey(drive, scope, order, seed),
    queryFn: ({ pageParam }) => api.galleryFeed(drive, scope, order, seed, pageParam, PAGE),
    gcTime: HELD,
    initialPageParam: 0,
    getNextPageParam: (last, all) => {
      const had = all.reduce((n, p) => n + p.entries.length, 0);
      return had < last.total && last.entries.length > 0 ? had : undefined;
    },
  });
  const entries = feed.data?.pages.flatMap((p) => p.entries) ?? [];
  const total = feed.data?.pages[0]?.total ?? 0;
  const entry: FeedEntry | undefined = entries[Math.min(at, entries.length - 1)];

  // The place, for coming back to it.
  const place = useRef({ order, seed, at });
  place.current = { order, seed, at };
  useEffect(() => () => void places.set(address, { ...place.current, id: onScreen.current, total: totalThen.current, left: Date.now() }), [address]);

  // Fetched again, the list may have changed before the one on screen: stay with it, or, if it is gone, at its place.
  const shown = !feed.isPending && !feed.isError && !settings.isPending && entries.length > 0;
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!shown || !el) return;
    const index = entries.findIndex((e) => e.id === onScreen.current);
    // It may be further down than is loaded, by as many as were added.
    const added = onScreen.current && totalThen.current ? total - totalThen.current : 0;
    if (index < 0 && feed.hasNextPage && entries.length <= at + added) {
      if (!feed.isFetchingNextPage) void feed.fetchNextPage();
      return;
    }
    const to = index >= 0 ? index : Math.min(at, entries.length - 1);
    totalThen.current = total;
    onScreen.current = entries[to]!.id;
    if (to !== at) setAt(to);
    if (Math.round(el.scrollTop / Math.max(1, el.clientHeight)) !== to) el.scrollTo({ top: to * el.clientHeight, behavior: "instant" });
    // Only as the list changes: scrolling sets both itself.
  }, [feed.data, shown]);

  const { hasNextPage, isFetchingNextPage, fetchNextPage } = feed;
  useEffect(() => {
    if (hasNextPage && !isFetchingNextPage && at >= entries.length - LEFT) void fetchNextPage();
  }, [at, entries.length, hasNextPage, isFetchingNextPage, fetchNextPage]);

  // The server starts on the next videos' starts, from Telegram, before they are scrolled to.
  useEffect(() => {
    for (const next of entries.slice(at + 1, at + 3)) {
      if (next.media !== "video" || warmed.current.has(next.id)) continue;
      warmed.current.add(next.id);
      void api.fetchAhead(drive, next.id, VIDEO_AHEAD).catch(() => undefined);
    }
  }, [drive, at, entries]);

  useEffect(() => setPaused(false), [at]);

  const go = useCallback((index: number) => {
    const el = scroller.current;
    if (el) el.scrollTo({ top: index * el.clientHeight, behavior: "smooth" });
  }, []);

  /** From the top, shuffled anew if it is shuffled. */
  function restart() {
    setSeed(newSeed());
    setAt(0);
    onScreen.current = null;
    scroller.current?.scrollTo({ top: 0 });
  }

  function reorder(next: FeedOrder) {
    setOrder(next);
    saveFeedOrder(next);
    restart();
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
      await queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
    }
  }

  async function star(e: FeedEntry, on = !e.starred) {
    // At once here; the feed is fetched again after.
    queryClient.setQueryData<Feed>(feedKey(drive, scope, order, seed), (old) => old && {
      ...old,
      pages: old.pages.map((p) => ({ ...p, entries: p.entries.map((x) => (x.id === e.id ? { ...x, starred: on } : x)) })),
    });
    const failed = "Couldn't change the star.";
    const done = await act(() => api.starMany(drive, [e.id], on), failed);
    // Without its star it leaves the feed of what is starred.
    if (done && starred && !on) {
      setUndo({ message: "Removed from starred", id: e.id, failed, run: () => api.starMany(drive, [e.id], true) });
    }
    return done;
  }

  async function trash(e: FeedEntry) {
    const done = await act(() => api.trashMany(drive, [e.id]), "Couldn't move that to the trash.");
    if (done) {
      setUndo({
        message: "Moved to the trash", id: e.id, failed: "Couldn't take that out of the trash.",
        run: () => api.restore(drive, [e.id]),
      });
    }
    return done;
  }

  async function putBack({ id, failed, run }: NonNullable<typeof undo>) {
    await act(async () => {
      await run();
      onScreen.current = id;   // shown again once the feed is fetched
    }, failed);
    setUndo(null);
  }

  function showInFolder(e: FeedEntry) {
    navigate(driveUrl(drive, e.path.at(-1)?.id ?? null), { state: { show: e.id } });
  }

  function download(e: FeedEntry) {
    const a = document.createElement("a");
    a.href = api.fileUrl(drive, e.id);
    a.download = e.name;
    a.click();
  }

  // Keys, when nothing is open over the feed.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (dialog || e.altKey || e.ctrlKey || e.metaKey || document.querySelector("dialog[open], :popover-open")) return;
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement) return;
      const keys: Record<string, () => void> = {
        ArrowDown: () => go(at + 1),
        PageDown: () => go(at + 1),
        j: () => go(at + 1),
        ArrowUp: () => go(at - 1),
        PageUp: () => go(at - 1),
        k: () => go(at - 1),
        " ": () => setPaused((p) => !p),
        m: () => setSound(!sound),
        s: () => entry && void star(entry),
        Delete: () => entry && void trash(entry),
        Escape: leave,
      };
      const run = keys[e.key];
      if (!run) return;
      e.preventDefault();
      run();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  let body: ReactNode = null;
  if (feed.isPending || settings.isPending) body = <Middle><Loading /></Middle>;
  else if (feed.isError) body = <Middle>The feed couldn’t be loaded. <button type="button" className="underline" onClick={() => void feed.refetch()}>Try again</button></Middle>;
  else if (entries.length === 0) {
    body = (
      <Middle>
        <p className="font-medium">Nothing to show</p>
        <p className="mt-1 max-w-xs text-white/70">
          {person
            ? "No photos or videos they are in are what the feed is set to show."
            : folder
              ? "No photos or videos in this folder are what the feed is set to show."
              : starred
                ? "Nothing starred, or in a starred folder, is what the feed is set to show."
                : "No photos or videos are what the feed is set to show."}
        </p>
        {settings.data && (
          <button type="button" onClick={() => setDialog("settings")} className="mt-4 rounded-lg bg-white/15 px-3 py-1.5 hover:bg-white/25">
            Change what it shows
          </button>
        )}
      </Middle>
    );
  }

  return (
    // Above everything else that floats, like the music player bar. It carries on underneath.
    <div className="fixed inset-0 z-50 bg-black text-white">
      {body ?? (
        <div
          ref={scroller}
          onScroll={(e) => {
            const el = e.currentTarget;
            const index = Math.round(el.scrollTop / Math.max(1, el.clientHeight));
            if (index === at) return;
            const to = Math.max(0, Math.min(index, entries.length - 1));
            onScreen.current = entries[to]?.id ?? null;
            setAt(to);
          }}
          className="h-dvh snap-y snap-mandatory overflow-y-scroll overscroll-contain [scrollbar-width:none]"
        >
          {entries.map((e, i) => {
            const near = Math.abs(i - at) <= MOUNTED;
            return (
              <section key={e.id} aria-label={e.name} className="relative h-dvh snap-start snap-always overflow-hidden">
                {near && (e.media === "video" ? (
                  <FeedVideo
                    drive={drive}
                    entry={e}
                    active={i === at && !dialog && !returned}
                    near={Math.abs(i - at) <= 1}
                    sound={sound && !away}
                    paused={paused}
                    onTap={() => setPaused((p) => !p)}
                    onOpen={() => setDialog("view")}
                  />
                ) : (
                  <FeedPhoto drive={drive} entry={e} active={i === at} near={Math.abs(i - at) <= 1} />
                ))}
              </section>
            );
          })}
        </div>
      )}

      <div className="pointer-events-none absolute inset-x-0 top-0 flex items-center gap-1 bg-gradient-to-b from-black/60 to-transparent p-2 pb-8 *:pointer-events-auto">
        <button type="button" onClick={leave} aria-label="Close the feed" title="Close (Esc)" className={TOP_BUTTON}>
          <X size={20} />
        </button>
        <span className="!pointer-events-none flex-1 truncate px-1 text-sm font-medium">
          Feed
          {personName !== null && people.data && <span className="font-normal text-white/80">{" · "}{personName}</span>}
          {starred && <span className="font-normal text-white/80">{" · Starred"}</span>}
          {folder && folder !== "root" && (
            <span className="font-normal text-white/80">
              {" · "}
              <FolderName drive={drive} id={folder} />
            </span>
          )}
          {entries.length > 0 && <span className="ml-2 font-normal text-white/60 tabular-nums">{(at + 1).toLocaleString()} of {total.toLocaleString()}</span>}
        </span>
        {order.by === "shuffle" && (
          <button type="button" onClick={restart} aria-label="Shuffle again" title="Shuffle again" className={TOP_BUTTON}>
            <Shuffle size={19} />
          </button>
        )}
        <FeedOrderMenu order={order} onChange={reorder} buttonClass={TOP_BUTTON} />
        {settings.data && (
          <button type="button" onClick={() => setDialog("settings")} aria-label="What the feed shows" title="What the feed shows" className={TOP_BUTTON}>
            <Settings2 size={19} />
          </button>
        )}
      </div>

      {entry && !body && (
        <>
          <div className="absolute bottom-6 right-3 flex flex-col items-center gap-3">
            <Side label={entry.starred ? "Remove from starred (s)" : "Add to starred (s)"} onClick={() => void star(entry)}>
              <Star size={20} className={entry.starred ? "fill-current text-amber-300" : ""} aria-hidden="true" />
            </Side>
            {entry.media === "video" && (
              <Side label={sound ? "Mute (m)" : "Sound on (m)"} onClick={() => setSound(!sound)}>
                {sound ? <Volume2 size={20} aria-hidden="true" /> : <VolumeX size={20} aria-hidden="true" />}
              </Side>
            )}
            <Side label="Add to album" onClick={() => setDialog("album")}>
              <ImagePlus size={20} aria-hidden="true" />
            </Side>
            <Side label="Open in the viewer" onClick={() => setDialog("view")}>
              <SquareArrowOutUpRight size={19} aria-hidden="true" />
            </Side>
            <Side label="Move to the trash (Delete)" onClick={() => void trash(entry)}>
              <Trash size={19} aria-hidden="true" />
            </Side>
            <Menu
              label="More"
              align="end"
              buttonClass="flex h-11 w-11 items-center justify-center rounded-full bg-black/35 text-white backdrop-blur transition-colors hover:bg-black/55"
            >
              {(close) => (
                <>
                  <MenuItem onSelect={() => (close(), showInFolder(entry))}>
                    <FolderInput size={16} />
                    Show in folder
                  </MenuItem>
                  <MenuItem onSelect={() => (close(), download(entry))}>
                    <Download size={16} />
                    Download
                  </MenuItem>
                  <MenuItem danger onSelect={() => (close(), setDialog("delete"))}>
                    <Trash2 size={16} />
                    Delete permanently…
                  </MenuItem>
                </>
              )}
            </Menu>
          </div>

          <div className="pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/60 to-transparent px-4 pb-5 pr-20 pt-12">
            <p className="truncate text-sm font-medium">{entry.name}</p>
            {entry.path.length > 0 && (
              <Link
                to={driveUrl(drive, entry.path.at(-1)!.id)}
                state={{ show: entry.id }}
                className="pointer-events-auto block truncate text-[13px] text-white/70 hover:text-white hover:underline"
              >
                {entry.path.map((c) => c.name).join(" › ")}
              </Link>
            )}
          </div>
        </>
      )}

      {(undo || notice) && (
        <div className="absolute inset-x-0 bottom-24 flex justify-center px-3">
          <div role="status" className="flex max-w-full items-center gap-3 rounded-xl bg-neutral-900/95 py-1.5 pl-4 pr-1.5 text-sm shadow-xl">
            <span className="min-w-0 truncate">{notice ?? undo?.message}</span>
            {undo && !notice && (
              <button
                type="button"
                className="rounded-lg px-2.5 py-1 font-medium hover:bg-white/10"
                onClick={() => void putBack(undo)}
              >
                Undo
              </button>
            )}
            <button type="button" aria-label="Dismiss" className={TOP_BUTTON} onClick={() => (setUndo(null), setNotice(null))}>
              <X size={16} />
            </button>
          </div>
        </div>
      )}

      {dialog === "settings" && settings.data && (
        <FeedSettingsDialog drive={drive} settings={settings.data} onClose={() => setDialog(null)} onSaved={restart} />
      )}
      {dialog === "album" && entry && (
        <AddToAlbumDialog
          drive={drive}
          ids={[entry.id]}
          onClose={() => setDialog(null)}
          onDone={(message) => {
            setDialog(null);
            setNotice(message);
          }}
        />
      )}
      {dialog === "delete" && entry && (
        <DeleteNodeDialog
          entries={[entry]}
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api.removeMany(drive, [entry.id]);
            setDialog(null);
            await queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
          }}
        />
      )}
      {dialog === "view" && entry && (
        <Viewer
          drive={drive}
          entries={[entry]}
          nearby={[entry]}
          start={entry}
          pathOf={(e) => (e as FeedEntry).path}
          onClose={() => setDialog(null)}
          onStar={async (e, on) => {
            const done = await star(e as FeedEntry, on);
            if (done && starred && !on) setDialog(null);
            return done;
          }}
          onTrash={async (e) => {
            const done = await trash(e as FeedEntry);
            if (done) setDialog(null);
            return done;
          }}
        />
      )}
    </div>
  );
}

function Middle({ children }: { children: ReactNode }) {
  return <div className="flex h-dvh flex-col items-center justify-center px-6 text-center text-sm">{children}</div>;
}
