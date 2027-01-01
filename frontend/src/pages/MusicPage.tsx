import { useInfiniteQuery, useQuery, useQueryClient, useIsFetching } from "@tanstack/react-query";
import { Music, Settings2 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router-dom";

import {
  api,
  type Album,
  type AlbumSort,
  type Artist,
  type ArtistSort,
  type MusicOverview,
  type ScanJob,
  type Song,
  type SongSort,
} from "../api";
import { SearchBox, useSearchKey } from "../components/search";
import { dimmed, Empty } from "../components/states";
import { PageHeader, TabRow, Trail, type Step } from "../components/pageBars";
import { OrderMenu } from "../components/SortMenu";
import { Main, Page, Topbar } from "../components/shell";
import { Button, ErrorNote, ICON_BUTTON, useSubmit } from "../components/ui";
import { Offer, useWork, WorkChip } from "../components/work";
import { driveUrl, formatDuration } from "../format";
import { Cover } from "../music/Cover";
import { FavouritesView, PlaylistsView, PlaylistView, QueuesView, QueueView } from "../music/CollectionViews";
import { HistoryView, StatsView } from "../music/HistoryViews";
import { HomeView, MixView } from "../music/HomeViews";
import { YearView } from "../music/YearView";
import { LibraryDialog } from "../music/LibraryDialog";
import { artistUrl, genreUrl, musicUrl } from "../music/links";
import { AlbumTile, ArtistTile, Grid, Heading, Hero, HERO_ART, LibrarySkeleton, More, NameShown, PlayButtons, plural } from "../music/pieces";
import { Rating, StarButton } from "../music/marks";
import { QUEUE_MAX, usePlayer } from "../music/player";
import { SearchAll } from "../components/finds";
import { useFuzzySearch } from "../saved";
import { SongList } from "../music/SongList";

const PAGE = 300;
type View = "home" | "albums" | "artists" | "songs" | "genres" | "playlists" | "queues" | "history" | "stats";
const VIEWS: Record<View, string> = {
  home: "Home", albums: "Albums", artists: "Artists", songs: "Songs", playlists: "Playlists",
  genres: "Genres", queues: "Queues", history: "History", stats: "Stats",
};
/** Those with a tab of their own; the others are under More. */
const TABS: View[] = ["home", "albums", "artists", "songs", "playlists"];
const MORE: View[] = ["genres", "queues", "history", "stats"];
/** Pages that belong to another's tab. */
const UNDER: Record<string, View> = { favourites: "playlists", mixes: "home", year: "stats" };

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
        <OrderMenu value={sort} onChange={setSort} options={[["name", "Name"], ["artist", "Artist"], ["year", "Year"], ["added", "Recently added"]]} />
      </div>
      {albums.isPending && <LibrarySkeleton of="covers" />}
      <ErrorNote>{albums.error?.message}</ErrorNote>
      {albums.data && list.length === 0 && <Empty title="No albums yet" Icon={Music} />}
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
        <OrderMenu value={sort} onChange={setSort} options={[["name", "Name"], ["songs", "Most songs"], ["albums", "Most albums"]]} />
      </div>
      {artists.isPending && <LibrarySkeleton of="covers" />}
      <ErrorNote>{artists.error?.message}</ErrorNote>
      {artists.data && list.length === 0 && <Empty title="No artists yet" Icon={Music} />}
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
          <OrderMenu
            value={sort}
            onChange={setSort}
            options={[["album", "Album"], ["title", "Title"], ["artist", "Artist"], ["year", "Year"], ["added", "Recently added"], ["duration", "Length"], ["plays", "Most played"], ["last_played", "Last played"], ["first_played", "First played"]]}
          />
        </div>
      </div>
      {songs.isPending && <LibrarySkeleton of="songs" />}
      <ErrorNote>{songs.error?.message}</ErrorNote>
      {songs.data && list.length === 0 && <Empty title="No songs here" Icon={Music} />}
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
      {genres.isPending && <LibrarySkeleton of="covers" />}
      <ErrorNote>{genres.error?.message}</ErrorNote>
      {genres.data && list.length === 0 && <Empty title="No genres yet" Icon={Music}>None of the songs have a genre tag.</Empty>}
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
  if (album.error) return <ErrorNote>{album.error.message}</ErrorNote>;
  if (!album.data) return <LibrarySkeleton of="one" />;
  const a = album.data;
  const discs = [...new Set(a.tracks.map((t) => t.disc ?? 1))];
  const source = `album ${a.name}`;
  return (
    <>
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
  if (artist.error) return <ErrorNote>{artist.error.message}</ErrorNote>;
  if (!artist.data) return <LibrarySkeleton of="one" />;
  const a = artist.data;
  const source = `artist ${a.name}`;
  return (
    <>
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
      <PageHeader title={name}>Genre</PageHeader>
      <div className="h-5" />
      <ErrorNote>{albums.error?.message}</ErrorNote>
      {albums.isPending && (
        <>
          <Heading>Albums</Heading>
          <LibrarySkeleton of="covers" />
        </>
      )}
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
  if (results.error) return <ErrorNote>{results.error.message}</ErrorNote>;
  if (!data) return <LibrarySkeleton of="covers" />;
  const { totals } = data;
  const none = !totals.songs && !totals.albums && !totals.artists;
  return (
    <div className={dimmed(results.isPlaceholderData)}>
      <PageHeader title={`Results for “${q}”`}>
        <span className="truncate">In Music</span>
        <SearchAll drive={drive} q={q} />
      </PageHeader>
      <div className="h-5" />
      {none && (
        <Empty title={`Nothing matches “${q}”`} Icon={Music}>
          {!fuzzy && "“Similar names” in the search box also finds those spelled a little differently."}
        </Empty>
      )}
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
    </div>
  );
}

// --- the library as a whole ------------------------------------------------------------

/** That some songs' tags still have to be read, or couldn't be. While they are, the page's chip says how far. */
function ScanOffer({ drive, overview }: { drive: string; overview: MusicOverview }) {
  const queryClient = useQueryClient();
  const { busy, error, run } = useSubmit();
  const job = overview.scan;
  const untagged = overview.counts?.untagged ?? 0;
  const failed = job?.state === "done" ? job.failed : 0;
  if ((job && job.state !== "done") || (untagged === 0 && failed === 0)) return null;
  const start = () =>
    run(async () => {
      await api.startScan(drive, null);
      await queryClient.invalidateQueries({ queryKey: ["music", drive] });
    });
  return (
    <div className="mb-6">
      <Offer>
        {untagged > 0 ? (
          <>
            <p className="min-w-0 flex-1 basis-64">
              {plural(untagged, "song has", "songs have")} no details yet, so {untagged === 1 ? "it shows its" : "they show their"} file name.
              <span className="block text-xs text-muted">Reading them fetches the start and end of each song from Telegram.</span>
            </p>
            <Button size="sm" disabled={busy} onClick={() => void start()}>Read details</Button>
          </>
        ) : (
          <p className="min-w-0 flex-1 text-danger">{plural(failed, "song")} couldn't be read: {failed === 1 ? "its" : "their"} stored data failed its integrity check.</p>
        )}
      </Offer>
      <ErrorNote>{error}</ErrorNote>
    </div>
  );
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
  useSearchKey(searchInput, setSearchOpen);
  const looking = useIsFetching({ queryKey: ["music", drive, "search"] }) > 0;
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
  const work = useWork(drive, ["tags"], overview.data?.scan?.state);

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

  const data = overview.data;
  const counts = data?.counts;
  const tab: View = view === undefined ? "home" : (UNDER[view] ?? (Object.hasOwn(VIEWS, view) ? (view as View) : "home"));
  const [shown, setShown] = useState<string | null>(null);
  const detail = id !== undefined;

  const viewUrl = (v: View) => musicUrl(drive, v === "home" ? undefined : v);
  // What is open within a tab: named by its page once loaded.
  const item = q ? null : view === "year" ? String(Number(id) || new Date().getFullYear()) : view === "genres" && detail ? id : detail || view === "favourites" ? (shown ?? "…") : null;
  const steps: Step[] = [
    { name: drive, to: driveUrl(drive) },
    { name: "Music", to: musicUrl(drive) },
    ...(q ? [{ name: "Search" }] : tab === "home" ? [] : [{ name: VIEWS[tab], to: viewUrl(tab) }]),
    ...(item ? [{ name: item }] : []),
  ];
  const asTab = (v: View) => ({ key: v, label: VIEWS[v], to: viewUrl(v) });
  const tabs = data?.settings && counts?.songs !== 0 && (
    <TabRow label="Library" tabs={TABS.map(asTab)} more={MORE.map(asTab)} here={q ? null : tab} />
  );

  let body: ReactNode;
  if (overview.error) body = <ErrorNote>{overview.error.message}</ErrorNote>;
  else if (!data) body = <LibrarySkeleton of={q ? "covers" : view === "favourites" || (detail && view !== "genres" && view !== "year") ? "one" : ["songs", "queues", "history", "stats", "year"].includes(view ?? "") ? "songs" : "covers"} />;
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
        <PageHeader title="Music">
          <span className="truncate">
            {counts &&
              [plural(counts.songs, "song"), plural(counts.albums, "album"), plural(counts.artists, "artist"),
                counts.duration ? formatDuration(counts.duration) : null].filter(Boolean).join(" · ")}
          </span>
          <WorkChip tasks={work} />
        </PageHeader>
        {tabs}
        <div className="h-5" />
        <ScanOffer drive={drive} overview={data} />
        {counts && counts.songs === 0 ? (
          <Empty title="No songs yet" Icon={Music}>Songs in the library’s folders show up here.</Empty>
        ) : (
          <>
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
        <div className={`flex min-w-0 flex-1 ${searchOpen || typed ? "@max-2xl:hidden" : ""}`}>
          <Trail most={4} steps={steps} />
        </div>
        {data?.settings && (
          <>
            <SearchBox
              label="Search music"
              value={typed}
              onChange={setTyped}
              onClear={() => setTyped("")}
              mode={fuzzy ? "similar" : "exact"}
              onMode={(mode) => setFuzzy(mode === "similar")}
              busy={typed !== q || (q !== "" && looking)}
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
      <Main>
        {/* A page within a tab, or a search, has its own title below the tabs. */}
        {(q || item) && tabs}
        {(q || item) && tabs && <div className="h-5" />}
        <NameShown value={setShown}>{body}</NameShown>
      </Main>
      {setup && data && <LibraryDialog drive={drive} settings={data.settings} onClose={() => setSetup(false)} />}
    </Page>
  );
}
