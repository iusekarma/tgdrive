import { ListEnd, ListStart, Play, Shuffle } from "lucide-react";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import type { Album, Artist, Song } from "../api";
import { CardsSkeleton, RowsSkeleton } from "../components/states";
import { Button, ICON_BUTTON } from "../components/ui";
import { Cover } from "./Cover";
import { albumUrl, artistUrl } from "./links";
import { usePlayer } from "./player";

// Pieces the music pages share.

export const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

export function Grid({ children }: { children: ReactNode }) {
  return (
    <div className="grid grid-cols-2 gap-x-4 gap-y-6 @xl:grid-cols-3 @3xl:grid-cols-4 @5xl:grid-cols-5 @7xl:grid-cols-6 @[96rem]:grid-cols-8">
      {children}
    </div>
  );
}

export function AlbumTile({ drive, album, showArtist = true }: { drive: string; album: Album; showArtist?: boolean }) {
  return (
    <Link to={albumUrl(drive, album.id)} className="group min-w-0" title={album.name}>
      <Cover drive={drive} id={album.cover} className="aspect-square w-full shadow-sm transition-transform group-hover:-translate-y-0.5" rounded="rounded-xl" />
      <p className="mt-2 truncate text-sm font-medium">{album.name}</p>
      <p className="truncate text-xs text-muted">
        {[showArtist && album.artist, album.year].filter(Boolean).join(" · ") || plural(album.songs, "song")}
      </p>
    </Link>
  );
}

export function ArtistTile({ drive, artist }: { drive: string; artist: Artist }) {
  return (
    <Link to={artistUrl(drive, artist.id)} className="group min-w-0 text-center" title={artist.name}>
      <Cover drive={drive} id={artist.cover} kind="artist" className="mx-auto aspect-square w-full" rounded="rounded-full" />
      <p className="mt-2 truncate text-sm font-medium">{artist.name}</p>
      <p className="truncate text-xs text-muted">
        {artist.albums ? plural(artist.albums, "album") : plural(artist.songs, "song")}
      </p>
    </Link>
  );
}

/** Play, shuffle, and the two ways into the queue, for a set of songs fetched when wanted. */
export function PlayButtons({ drive, source, songs }: { drive: string; source: string; songs: () => Promise<Song[]> }) {
  const player = usePlayer();
  const [busy, setBusy] = useState(false);
  const act = (fn: (list: Song[]) => void) => async () => {
    setBusy(true);
    try {
      const list = await songs();
      if (list.length) fn(list);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button variant="primary" disabled={busy} onClick={() => void act((l) => player.play(drive, l, 0, source, false))()}>
        <Play size={15} className="fill-current" aria-hidden="true" />
        Play
      </Button>
      <Button disabled={busy} onClick={() => void act((l) => player.play(drive, l, Math.floor(Math.random() * l.length), source, true))()}>
        <Shuffle size={15} aria-hidden="true" />
        Shuffle
      </Button>
      <button type="button" disabled={busy} onClick={() => void act((l) => player.playNext(drive, l))()} title="Play next" aria-label="Play next" className={ICON_BUTTON}>
        <ListStart size={17} aria-hidden="true" />
      </button>
      <button type="button" disabled={busy} onClick={() => void act((l) => player.addToQueue(drive, l))()} title="Add to queue" aria-label="Add to queue" className={ICON_BUTTON}>
        <ListEnd size={17} aria-hidden="true" />
      </button>
    </div>
  );
}

/** Asks for the next page once the end of the list scrolls into view. */
export function More({ hasMore, loading, onMore }: { hasMore: boolean; loading: boolean; onMore: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const more = useRef(onMore);
  more.current = onMore;
  useEffect(() => {
    const el = ref.current;
    if (!el || !hasMore) return;
    const observer = new IntersectionObserver((seen) => seen.some((s) => s.isIntersecting) && more.current(), { rootMargin: "400px" });
    observer.observe(el);
    return () => observer.disconnect();
  }, [hasMore]);
  if (!hasMore) return null;
  return (
    <div ref={ref} className="flex justify-center py-6">
      <Button size="sm" disabled={loading} onClick={onMore}>{loading ? "Loading…" : "Show more"}</Button>
    </div>
  );
}

/** What a page of the library is like, to look at while it loads: covers, songs, or a cover and its songs. */
export function LibrarySkeleton({ of }: { of: "covers" | "songs" | "one" }) {
  if (of === "covers") return <CardsSkeleton columns={{ gridTemplateColumns: "repeat(auto-fill, minmax(min(150px, calc((100% - 1rem) / 2)), 1fr))" }} />;
  if (of === "songs") return <RowsSkeleton />;
  return (
    <>
      <div className="flex animate-pulse flex-col gap-5 @2xl:flex-row @2xl:items-end" aria-hidden="true">
        <span className="block aspect-square w-44 rounded-2xl bg-ink/6 @2xl:w-52" />
        <span className="block flex-1 space-y-3">
          <span className="block h-7 w-1/2 rounded bg-ink/8" />
          <span className="block h-3 w-1/4 rounded bg-ink/6" />
          <span className="block h-9 w-40 rounded-lg bg-ink/6" />
        </span>
      </div>
      <RowsSkeleton />
    </>
  );
}

export function Heading({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="mb-3 mt-10 flex items-center justify-between gap-3 first:mt-0">
      <h2 className="text-lg font-semibold tracking-tight">{children}</h2>
      {action}
    </div>
  );
}

/** Tells the page what is shown, for the way to it in the top bar. */
export const NameShown = createContext<(name: string | null) => void>(() => undefined);

/** The size of a Hero's cover. */
export const HERO_ART = "aspect-square w-44 shadow-lg @2xl:w-52";

/** Big cover, name and facts, and the buttons to play it. */
export function Hero({ art, eyebrow, title, facts, children }: {
  art: ReactNode; eyebrow: string; title: string; facts: ReactNode; children: ReactNode;
}) {
  const say = useContext(NameShown);
  useEffect(() => {
    say(title);
    return () => say(null);
  }, [say, title]);
  return (
    <div className="mb-8 flex flex-col gap-5 @2xl:flex-row @2xl:items-end">
      {art}
      <div className="min-w-0 space-y-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-muted">{eyebrow}</p>
          <h1 className="mt-1 break-words text-3xl font-semibold tracking-tight">{title}</h1>
          <div className="mt-1.5 text-sm text-muted">{facts}</div>
        </div>
        {children}
      </div>
    </div>
  );
}

/** Up to four covers in a square, for a playlist or a queue. */
export function Mosaic({ drive, covers, className = "", rounded = "rounded-xl" }: { drive: string; covers: string[]; className?: string; rounded?: string }) {
  if (covers.length < 4) {
    return <Cover drive={drive} id={covers[0] ?? null} kind="album" className={className} rounded={rounded} />;
  }
  return (
    <div className={`grid grid-cols-2 overflow-hidden ${rounded} ${className}`}>
      {covers.map((id) => <Cover key={id} drive={drive} id={id} kind="album" className="aspect-square w-full" rounded="rounded-none" />)}
    </div>
  );
}
