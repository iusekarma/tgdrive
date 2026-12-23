import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { Lock, Music, Pause, Settings2 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  api,
  ApiError,
  type Album,
  type AlbumSort,
  type Artist,
  type ArtistSort,
  type MusicOverview,
  type ScanJob,
  type Song,
  type SongSort,
} from "../api";
import { SearchBox } from "../components/browserBars";
import { Page, Topbar } from "../components/shell";
import { Button, ICON_BUTTON } from "../components/ui";
import { driveUrl, formatDuration } from "../format";
import { Cover } from "../music/Cover";
import { FavouritesView, PlaylistsView, PlaylistView, QueuesView, QueueView } from "../music/CollectionViews";
import { HistoryView, StatsView } from "../music/HistoryViews";
import { HomeView, MixView } from "../music/HomeViews";
import { YearView } from "../music/YearView";
import { LibraryDialog } from "../music/LibraryDialog";
import { artistUrl, genreUrl, musicUrl } from "../music/links";
import { AlbumTile, ArtistTile, Back, Empty, Grid, Heading, Hero, HERO_ART, More, PlayButtons, plural, Sort } from "../music/pieces";
import { Rating, StarButton } from "../music/marks";
import { QUEUE_MAX, usePlayer } from "../music/player";
import { useFuzzySearch } from "../saved";
import { SongList } from "../music/SongList";

const PAGE = 300;
const VIEWS = [
  { view: "home", label: "Home" },
  { view: "albums", label: "Albums" },
  { view: "artists", label: "Artists" },
  { view: "songs", label: "Songs" },
  { view: "genres", label: "Genres" },
  { view: "playlists", label: "Playlists" },
  { view: "queues", label: "Queues" },
  { view: "history", label: "History" },
  { view: "stats", label: "Stats" },
] as const;
type View = (typeof VIEWS)[number]["view"];

// --- the library's own views --------------------------------------------------------

function AlbumsView({ drive }: { drive: string }) {
  const [sort, setSort] = useState<AlbumSort>("name");
  const albums = useInfiniteQuery({
    queryKey: ["music", drive, "albums", sort],
    queryFn: ({ pageParam }) => api.albums(drive, { sort, desc: sort === "added", offset: pageParam, limit: PAGE }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (pages.length * PAGE < last.total ? pages.length * PAGE : undefined),
  });
  const list = albums.data?.pages.flatMap((p) => p.albums) ?? [];
  return (
    <>
      <div className="mb-5 flex items-center justify-between gap-3">
        <p className="text-sm text-muted">{albums.data && plural(albums.data.pages[0].total, "album")}</p>
        <Sort value={sort} onChange={setSort} options={[["name", "Name"], ["artist", "Artist"], ["year", "Year"], ["added", "Recently added"]]} />
      </div>
      {albums.data && list.length === 0 && <Empty>No albums yet.</Empty>}
      <Grid>{list.map((a) => <AlbumTile key={a.id} drive={drive} album={a} />)}</Grid>
      <More hasMore={!!albums.hasNextPage} loading={albums.isFetchingNextPage} onMore={() => void albums.fetchNextPage()} />
    </>
  );
}

function ArtistsView({ drive }: { drive: string }) {
  const [sort, setSort] = useState<ArtistSort>("name");
  const artists = useInfiniteQuery({
    queryKey: ["music", drive, "artists", sort],
    queryFn: ({ pageParam }) => api.artists(drive, { sort, desc: sort !== "name", offset: pageParam, limit: PAGE }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (pages.length * PAGE < last.total ? pages.length * PAGE : undefined),
  });
  const list = artists.data?.pages.flatMap((p) => p.artists) ?? [];
  return (
    <>
      <div className="mb-5 flex items-center justify-between gap-3">
        <p className="text-sm text-muted">{artists.data && plural(artists.data.pages[0].total, "artist")}</p>
        <Sort value={sort} onChange={setSort} options={[["name", "Name"], ["songs", "Most songs"], ["albums", "Most albums"]]} />
      </div>
      {artists.data && list.length === 0 && <Empty>No artists yet.</Empty>}
      <Grid>{list.map((a) => <ArtistTile key={a.id} drive={drive} artist={a} />)}</Grid>
      <More hasMore={!!artists.hasNextPage} loading={artists.isFetchingNextPage} onMore={() => void artists.fetchNextPage()} />
    </>
  );
}

/** Songs, paged; `filter` narrows them (a search, a genre). Play and Shuffle take up to a full queue. */
function Songs({ drive, filter, source }: { drive: string; filter: { q?: string; fuzzy?: boolean; genre?: string }; source: string }) {
  const [sort, setSort] = useState<SongSort>("album");
  const desc = sort === "added" || sort === "plays" || sort === "last_played" || sort === "first_played";
  const songs = useInfiniteQuery({
    queryKey: ["music", drive, "songs", filter, sort],
    queryFn: ({ pageParam }) => api.songs(drive, { ...filter, sort, desc, offset: pageParam, limit: PAGE }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (pages.length * PAGE < last.total ? pages.length * PAGE : undefined),
  });
  const list = songs.data?.pages.flatMap((p) => p.songs) ?? [];
  const total = songs.data?.pages[0].total ?? 0;
  const all = async () =>
    total <= list.length ? list : (await api.songs(drive, { ...filter, sort, desc, limit: QUEUE_MAX })).songs;
  return (
    <>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <PlayButtons drive={drive} source={source} songs={all} />
        <div className="flex items-center gap-3">
          <p className="text-sm text-muted">{songs.data && plural(total, "song")}</p>
          <Sort
            value={sort}
            onChange={setSort}
            options={[["album", "Album"], ["title", "Title"], ["artist", "Artist"], ["year", "Year"], ["added", "Recently added"], ["duration", "Length"], ["plays", "Most played"], ["last_played", "Last played"], ["first_played", "First played"]]}
          />
        </div>
      </div>
      {songs.data && list.length === 0 && <Empty>No songs here.</Empty>}
      <SongList drive={drive} songs={list} source={source} />
      <More hasMore={!!songs.hasNextPage} loading={songs.isFetchingNextPage} onMore={() => void songs.fetchNextPage()} />
    </>
  );
}

function GenresView({ drive }: { drive: string }) {
  const genres = useQuery({ queryKey: ["music", drive, "genres"], queryFn: () => api.genres(drive) });
  const list = genres.data?.genres ?? [];
  return (
    <>
      {genres.data && list.length === 0 && <Empty>No genres yet: none of the songs have a genre tag.</Empty>}
      <Grid>
        {list.map((g) => (
          <Link key={g.name} to={genreUrl(drive, g.name)} className="group min-w-0" title={g.name}>
            <Cover drive={drive} id={g.cover} className="aspect-square w-full" rounded="rounded-xl" />
            <p className="mt-2 truncate text-sm font-medium">{g.name}</p>
            <p className="truncate text-xs text-muted">{plural(g.songs, "song")}</p>
          </Link>
        ))}
      </Grid>
    </>
  );
}

function AlbumView({ drive, id }: { drive: string; id: string }) {
  const album = useQuery({ queryKey: ["music", drive, "album", id], queryFn: () => api.album(drive, id) });
  if (album.error) return <Empty>{album.error.message}</Empty>;
  if (!album.data) return <Empty>Loading…</Empty>;
  const a = album.data;
  const discs = [...new Set(a.tracks.map((t) => t.disc ?? 1))];
  const source = `album ${a.name}`;
  return (
    <>
      <Back to={musicUrl(drive, "albums")}>Albums</Back>
      <Hero
        art={<Cover drive={drive} id={a.cover} kind="album" className={HERO_ART} rounded="rounded-2xl" />}
        eyebrow={a.from_folder ? "Folder" : "Album"}
        title={a.name}
        facts={
          <>
            {a.artist_id ? <Link to={artistUrl(drive, a.artist_id)} className="font-medium text-ink hover:underline">{a.artist}</Link> : a.artist}
            {[a.year, plural(a.songs, "song"), a.duration ? formatDuration(a.duration) : null]
              .filter(Boolean)
              .map((f) => <span key={String(f)}> · {f}</span>)}
          </>
        }
      >
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <PlayButtons drive={drive} source={source} songs={async () => a.tracks} />
          <StarButton drive={drive} target={{ kind: "album", id: a.id }} starred={!!a.starred} label={a.name} />
          <Rating drive={drive} id={a.id} rating={a.rating} label={a.name} />
        </div>
      </Hero>
      {discs.map((disc) => {
        const tracks = a.tracks.filter((t) => (t.disc ?? 1) === disc);
        return (
          <section key={disc}>
            {discs.length > 1 && <h2 className="mb-1 mt-6 text-sm font-medium text-muted">Disc {disc}</h2>}
            <SongList
              drive={drive}
              songs={tracks}
              source={source}
              columns={{ track: a.tracks.some((t) => t.track), artist: a.artist === "Various Artists" || tracks.some((t) => t.artist && t.artist !== a.artist) }}
            />
          </section>
        );
      })}
    </>
  );
}

function ArtistView({ drive, id }: { drive: string; id: string }) {
  const artist = useQuery({ queryKey: ["music", drive, "artist", id], queryFn: () => api.artist(drive, id) });
  if (artist.error) return <Empty>{artist.error.message}</Empty>;
  if (!artist.data) return <Empty>Loading…</Empty>;
  const a = artist.data;
  const source = `artist ${a.name}`;
  return (
    <>
      <Back to={musicUrl(drive, "artists")}>Artists</Back>
      <Hero
        art={<Cover drive={drive} id={a.cover} kind="artist" className={HERO_ART} rounded="rounded-full" />}
        eyebrow="Artist"
        title={a.name}
        facts={[a.albums && plural(a.albums, "album"), plural(a.songs, "song")].filter(Boolean).join(" · ")}
      >
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <PlayButtons drive={drive} source={source} songs={async () => a.tracks} />
          <StarButton drive={drive} target={{ kind: "artist", id: a.id }} starred={!!a.starred} label={a.name} />
        </div>
      </Hero>
      {a.album_list.length > 0 && (
        <>
          <Heading>Albums</Heading>
          <Grid>{a.album_list.map((x) => <AlbumTile key={x.id} drive={drive} album={x} showArtist={false} />)}</Grid>
        </>
      )}
      {a.appears_on_list.length > 0 && (
        <>
          <Heading>Appears on</Heading>
          <Grid>{a.appears_on_list.map((x) => <AlbumTile key={x.id} drive={drive} album={x} />)}</Grid>
        </>
      )}
      <Heading>Songs</Heading>
      <SongList drive={drive} songs={a.tracks} source={source} />
    </>
  );
}

function GenreView({ drive, name }: { drive: string; name: string }) {
  const albums = useQuery({ queryKey: ["music", drive, "albums", "genre", name], queryFn: () => api.albums(drive, { genre: name, sort: "artist", limit: 2000 }) });
  return (
    <>
      <Back to={musicUrl(drive, "genres")}>Genres</Back>
      <h1 className="mb-6 text-3xl font-semibold tracking-tight">{name}</h1>
      {albums.data && albums.data.albums.length > 0 && (
        <>
          <Heading>Albums</Heading>
          <Grid>{albums.data.albums.map((a) => <AlbumTile key={a.id} drive={drive} album={a} />)}</Grid>
        </>
      )}
      <Heading>Songs</Heading>
      <Songs drive={drive} filter={{ genre: name }} source={`genre ${name}`} />
    </>
  );
}

function SearchResults({ drive, q, fuzzy }: { drive: string; q: string; fuzzy: boolean }) {
  const results = useQuery({ queryKey: ["music", drive, "search", q, fuzzy], queryFn: () => api.searchMusic(drive, q, fuzzy, 12), placeholderData: (prev) => prev });
  const data = results.data;
  if (!data) return <Empty>Searching…</Empty>;
  const { totals } = data;
  if (!totals.songs && !totals.albums && !totals.artists) {
    return (
      <Empty>
        Nothing matches “{q}”.
        {!fuzzy && " Fuzzy search (≈ in the search box) also finds names spelled a little differently."}
      </Empty>
    );
  }
  return (
    <>
      <h1 className="mb-6 truncate text-2xl font-semibold tracking-tight">Results for “{q}”</h1>
      {data.artists.length > 0 && (
        <>
          <Heading>Artists</Heading>
          <Grid>{data.artists.map((a) => <ArtistTile key={a.id} drive={drive} artist={a} />)}</Grid>
        </>
      )}
      {data.albums.length > 0 && (
        <>
          <Heading>Albums</Heading>
          <Grid>{data.albums.map((a) => <AlbumTile key={a.id} drive={drive} album={a} />)}</Grid>
        </>
      )}
      {totals.songs > 0 && (
        <>
          <Heading>Songs</Heading>
          <Songs drive={drive} filter={{ q, fuzzy }} source={`search “${q}”`} />
        </>
      )}
    </>
  );
}

// --- the library as a whole ------------------------------------------------------------

/** Reading songs' tags on the server: how far along, or that some still need reading. */
function ScanBanner({ drive, overview }: { drive: string; overview: MusicOverview }) {
  const queryClient = useQueryClient();
  const job: ScanJob | null = overview.scan;
  const untagged = overview.counts?.untagged ?? 0;
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["music", drive] });
  const act = (fn: () => Promise<unknown>) => () => void fn().then(refresh, refresh);
  const box = "mb-6 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-line bg-surface px-4 py-3 text-sm";

  if (job && (job.state === "running" || job.state === "waiting")) {
    const seen = job.done + job.skipped + job.failed;
    const pct = job.total ? Math.floor((seen / job.total) * 100) : 0;
    return (
      <div className={box} role="status">
        <div className="min-w-0 flex-1 space-y-1.5">
          <p>
            Reading song details… <span className="tabular-nums text-muted">{seen.toLocaleString()} of {job.total.toLocaleString()}</span>
            {job.wait && <span className="text-muted"> · Telegram asked to wait; trying again in {Math.ceil(job.wait.retry_in)} s</span>}
          </p>
          <span className="block h-1 overflow-hidden rounded-full bg-ink/10">
            <span className="block h-full rounded-full bg-accent transition-[width]" style={{ width: `${pct}%` }} />
          </span>
        </div>
        <Button size="sm" onClick={act(() => api.pauseScan(drive))}>
          <Pause size={14} aria-hidden="true" />
          Pause
        </Button>
      </div>
    );
  }
  if (job && job.state === "paused") {
    return (
      <div className={box}>
        <p className="min-w-0 flex-1">
          Reading song details is paused, {plural(job.left, "song")} to go.
          {job.error && <span className="block text-xs text-danger">{job.error}</span>}
        </p>
        <Button size="sm" variant="primary" onClick={act(() => api.resumeScan(drive))}>Resume</Button>
        <Button size="sm" onClick={act(() => api.cancelScan(drive))}>Stop</Button>
      </div>
    );
  }
  if (untagged > 0) {
    return (
      <div className={box}>
        <p className="min-w-0 flex-1">
          {plural(untagged, "song has", "songs have")} no details yet, so {untagged === 1 ? "it shows its" : "they show their"} file name.
          <span className="block text-xs text-muted">Reading them fetches the start and end of each song from Telegram.</span>
        </p>
        <Button size="sm" variant="primary" onClick={act(() => api.startScan(drive, null))}>Read details</Button>
      </div>
    );
  }
  if (job && job.state === "done" && job.failed > 0) {
    return (
      <div className={box}>
        <p className="min-w-0 flex-1 text-danger">{plural(job.failed, "song")} couldn't be read: {job.failed === 1 ? "its" : "their"} stored data failed its integrity check.</p>
      </div>
    );
  }
  return null;
}

/** While tags are being read, the lists catch up every few seconds. */
function useRefreshWhileScanning(drive: string, job: ScanJob | null | undefined) {
  const queryClient = useQueryClient();
  const running = job?.state === "running" || job?.state === "waiting";
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) void queryClient.invalidateQueries({ queryKey: ["music", drive] });
    wasRunning.current = running;
    if (!running) return;
    const timer = setInterval(() => {
      void queryClient.invalidateQueries({ queryKey: ["music", drive], predicate: (q) => q.queryKey[2] !== "overview" });
    }, 8000);
    return () => clearInterval(timer);
  }, [drive, running, queryClient]);
}

function Setup({ onSetUp }: { onSetUp: () => void }) {
  return (
    <div className="mx-auto max-w-md py-16 text-center">
      <span className="mx-auto mb-5 flex h-16 w-16 items-center justify-center rounded-2xl bg-ink/6">
        <Music size={28} className="text-muted" aria-hidden="true" />
      </span>
      <h1 className="text-2xl font-semibold tracking-tight">A music library for this drive</h1>
      <p className="mt-3 text-sm text-muted">
        Choose the folders your music is in. Their songs are sorted into albums, artists and genres from their own tags, and play here while you keep browsing.
      </p>
      <Button variant="primary" className="mt-6" onClick={onSetUp}>Choose folders</Button>
    </div>
  );
}

function Locked({ drive }: { drive: string }) {
  const navigate = useNavigate();
  return (
    <div className="mx-auto max-w-md py-16 text-center">
      <Lock size={28} className="mx-auto mb-4 text-brass" aria-hidden="true" />
      <h1 className="text-xl font-semibold">{drive} is locked</h1>
      <Button variant="primary" className="mt-5" onClick={() => navigate("/", { state: { unlock: drive } })}>Unlock</Button>
    </div>
  );
}

/** /d/:drive/music[/home|albums|artists|songs|genres|playlists|queues[/:id]|mixes/:id|year[/:year]|favourites|history|stats] */
export default function MusicPage() {
  const { drive = "", "*": rest = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const [view, id] = rest.split("/").map(decodeURIComponent) as [string | undefined, string | undefined];
  const [setup, setSetup] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [fuzzy, setFuzzy] = useFuzzySearch();
  const searchInput = useRef<HTMLInputElement>(null);
  const q = params.get("q") ?? "";
  const [typed, setTyped] = useState(q);

  const overview = useQuery({
    queryKey: ["music", drive, "overview"],
    queryFn: () => api.music(drive),
    refetchInterval: (query) => {
      const state = query.state.data?.scan?.state;
      return state === "running" || state === "waiting" ? 1500 : false;
    },
  });
  useRefreshWhileScanning(drive, overview.data?.scan);

  // Another device may have played on since: carry on with its queue here,
  // unless something is playing.
  const { syncFrom } = usePlayer();
  const hasLibrary = !!overview.data?.settings;
  useEffect(() => {
    if (hasLibrary) syncFrom(drive);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drive, hasLibrary]);

  // The search box drives ?q=, a moment after typing stops.
  useEffect(() => setTyped(q), [q, location.pathname]);
  useEffect(() => {
    if (typed === q) return;
    const timer = setTimeout(() => setParams(typed ? { q: typed } : {}, { replace: true }), 250);
    return () => clearTimeout(timer);
  }, [typed, q, setParams]);

  const locked = overview.error instanceof ApiError && overview.error.locked === "drive";
  const data = overview.data;
  const counts = data?.counts;
  const tab: View = view === "favourites" ? "playlists" : ((VIEWS.find((v) => v.view === view)?.view ?? "home") as View);
  const detail = id !== undefined;

  let body: ReactNode;
  if (locked) body = <Locked drive={drive} />;
  else if (overview.error) body = <Empty>{overview.error.message}</Empty>;
  else if (!data) body = <Empty>Loading…</Empty>;
  else if (!data.settings) body = <Setup onSetUp={() => setSetup(true)} />;
  else if (q) body = <SearchResults drive={drive} q={q} fuzzy={fuzzy} />;
  else if (detail && view === "albums") body = <AlbumView drive={drive} id={id} />;
  else if (detail && view === "artists") body = <ArtistView drive={drive} id={id} />;
  else if (detail && view === "genres") body = <GenreView drive={drive} name={id} />;
  else if (detail && view === "playlists") body = <PlaylistView drive={drive} id={id} />;
  else if (detail && view === "queues") body = <QueueView drive={drive} id={id} />;
  else if (detail && view === "mixes") body = <MixView drive={drive} id={id} />;
  else if (view === "year") body = <YearView drive={drive} year={Number(id) || new Date().getFullYear()} />;
  else if (view === "favourites") body = <FavouritesView drive={drive} />;
  else {
    body = (
      <>
        <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-2xl font-semibold tracking-tight">Music</h1>
            {counts && (
              <p className="mt-1 text-sm text-muted">
                {[plural(counts.songs, "song"), plural(counts.albums, "album"), plural(counts.artists, "artist"),
                  counts.duration ? formatDuration(counts.duration) : null].filter(Boolean).join(" · ")}
              </p>
            )}
          </div>
        </div>
        <ScanBanner drive={drive} overview={data} />
        {counts && counts.songs === 0 ? (
          <Empty>No songs in the library's folders yet.</Empty>
        ) : (
          <>
            <nav aria-label="Library" className="no-scrollbar -mx-1 mb-6 flex gap-1 overflow-x-auto border-b border-line">
              {VIEWS.map((v) => (
                <NavLink
                  key={v.view}
                  to={musicUrl(drive, v.view === "home" ? undefined : v.view)}
                  end
                  className={() =>
                    `-mb-px shrink-0 border-b-2 px-3 pb-2.5 pt-1 text-sm transition-colors ${tab === v.view ? "border-ink font-medium text-ink" : "border-transparent text-muted hover:text-ink"}`
                  }
                >
                  {v.label}
                </NavLink>
              ))}
            </nav>
            {tab === "home" && <HomeView drive={drive} />}
            {tab === "albums" && <AlbumsView drive={drive} />}
            {tab === "artists" && <ArtistsView drive={drive} />}
            {tab === "songs" && <Songs drive={drive} filter={{}} source="all songs" />}
            {tab === "genres" && <GenresView drive={drive} />}
            {tab === "playlists" && <PlaylistsView drive={drive} />}
            {tab === "queues" && <QueuesView drive={drive} />}
            {tab === "history" && <HistoryView drive={drive} />}
            {tab === "stats" && <StatsView drive={drive} />}
          </>
        )}
      </>
    );
  }

  return (
    <Page>
      <Topbar>
        <nav aria-label="Location" className={`flex min-w-0 flex-1 items-center gap-1 text-sm ${searchOpen || typed ? "@max-2xl:hidden" : ""}`}>
          <Link to={driveUrl(drive)} className="truncate rounded px-1.5 py-1 text-muted hover:bg-ink/5 hover:text-ink">{drive}</Link>
          <span className="text-muted" aria-hidden="true">/</span>
          <Link to={musicUrl(drive)} className="truncate rounded px-1.5 py-1 font-medium hover:bg-ink/5">Music</Link>
        </nav>
        {data?.settings && (
          <>
            <SearchBox
              label="Search music"
              value={typed}
              onChange={setTyped}
              onClear={() => setTyped("")}
              fuzzy={fuzzy}
              onFuzzy={setFuzzy}
              expanded={searchOpen || typed !== ""}
              onExpand={setSearchOpen}
              inputRef={searchInput}
            />
            <button type="button" onClick={() => setSetup(true)} aria-label="Library settings" title="Library settings" className={ICON_BUTTON}>
              <Settings2 size={17} aria-hidden="true" />
            </button>
          </>
        )}
      </Topbar>
      <main className="mx-auto w-full max-w-7xl shrink-0 px-4 pb-24 pt-6 @3xl:px-8 lg:pt-8">{body}</main>
      {setup && data && <LibraryDialog drive={drive} settings={data.settings} onClose={() => setSetup(false)} />}
    </Page>
  );
}
