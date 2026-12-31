import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Music, RefreshCw, Upload } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api, type Mix } from "../api";
import { Empty } from "../components/states";
import { Button, ErrorNote, ICON_BUTTON } from "../components/ui";
import { formatDuration } from "../format";
import { mixUrl, musicUrl, queueUrl } from "./links";
import { NamidaImportDialog } from "./NamidaImport";
import { AlbumTile, ArtistTile, Grid, Heading, Hero, HERO_ART, LibrarySkeleton, Mosaic, PlayButtons, plural } from "./pieces";
import { usePlayer } from "./player";
import { SongList } from "./SongList";

// The Home page: mixes made from the history, and what was played lately.

const tz = () => -new Date().getTimezoneOffset();

/** The song this player plays on this drive: Supremacy is made from it. */
function usePlaying(drive: string): string | null {
  const { current } = usePlayer();
  return current?.drive === drive ? current.song.id : null;
}

function MixTile({ drive, mix }: { drive: string; mix: Mix }) {
  const empty = mix.songs === 0;
  return (
    <Link to={mixUrl(drive, mix.id)} className={`group min-w-0 ${empty ? "opacity-55" : ""}`} title={mix.description}>
      <Mosaic drive={drive} covers={mix.covers} className="aspect-square w-full shadow-sm transition-transform group-hover:-translate-y-0.5" />
      <p className="mt-2 truncate text-sm font-medium">{mix.name}</p>
      <p className="line-clamp-2 text-xs text-muted">{empty ? "Nothing yet" : `${plural(mix.songs, "song")} · ${mix.description}`}</p>
    </Link>
  );
}

export function HomeView({ drive }: { drive: string }) {
  const playing = usePlaying(drive);
  const queryClient = useQueryClient();
  const [refreshing, setRefreshing] = useState(false);
  const [importing, setImporting] = useState(false);
  const home = useQuery({
    queryKey: ["music", drive, "home", playing],
    queryFn: () => api.musicHome(drive, { tz: tz(), playing }),
    placeholderData: (prev) => prev,
  });

  const refresh = async () => {
    setRefreshing(true);
    try {
      const fresh = await api.musicHome(drive, { tz: tz(), playing, refresh: true });
      queryClient.setQueryData(["music", drive, "home", playing], fresh);
      void queryClient.invalidateQueries({ queryKey: ["music", drive, "mix"] });
    } finally {
      setRefreshing(false);
    }
  };

  if (home.error) return <ErrorNote>{home.error.message}</ErrorNote>;
  const data = home.data;
  if (!data) return <LibrarySkeleton of="covers" />;
  return (
    <>
      {!data.listened && (
        <div className="mb-8 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-line bg-surface px-4 py-3 text-sm">
          <p className="min-w-0 flex-1">
            Most mixes come from what you listen to, so they fill up as you play music.
            <span className="block text-xs text-muted">Coming from Namida? Its history, queues, favourites and playlists can come along.</span>
          </p>
          <Button size="sm" onClick={() => setImporting(true)}>
            <Upload size={14} aria-hidden="true" />
            Import a Namida backup
          </Button>
        </div>
      )}
      <Heading
        action={
          <button type="button" onClick={() => void refresh()} disabled={refreshing} title="Make the mixes again" aria-label="Make the mixes again" className={ICON_BUTTON}>
            <RefreshCw size={16} className={refreshing ? "animate-spin" : ""} aria-hidden="true" />
          </button>
        }
      >
        Mixes
      </Heading>
      <Grid>{data.mixes.map((m) => <MixTile key={m.id} drive={drive} mix={m} />)}</Grid>

      {data.recent.length > 0 && (
        <>
          <Heading action={<Link to={musicUrl(drive, "history")} className="text-sm text-muted hover:text-ink">History</Link>}>Recent listens</Heading>
          <SongList drive={drive} songs={data.recent.slice(0, 6)} source="history" />
        </>
      )}
      {data.queues.length > 0 && (
        <>
          <Heading action={<Link to={musicUrl(drive, "queues")} className="text-sm text-muted hover:text-ink">All queues</Link>}>Recent queues</Heading>
          <Grid>
            {data.queues.map((q) => (
              <Link key={q.id} to={queueUrl(drive, q.id)} className="group min-w-0">
                <Mosaic drive={drive} covers={q.covers} className="aspect-square w-full shadow-sm transition-transform group-hover:-translate-y-0.5" />
                <p className="mt-2 truncate text-sm font-medium">{q.label ? q.label[0].toUpperCase() + q.label.slice(1) : "Queue"}</p>
                <p className="truncate text-xs text-muted">{plural(q.count, "song")}{q.current ? " · playing" : ""}</p>
              </Link>
            ))}
          </Grid>
        </>
      )}
      {data.top_albums.length > 0 && (
        <>
          <Heading>Top albums this month</Heading>
          <Grid>{data.top_albums.map((a) => <AlbumTile key={a.album.id} drive={drive} album={a.album} />)}</Grid>
        </>
      )}
      {data.top_artists.length > 0 && (
        <>
          <Heading>Top artists this month</Heading>
          <Grid>{data.top_artists.map((a) => <ArtistTile key={a.artist.id} drive={drive} artist={a.artist} />)}</Grid>
        </>
      )}
      {data.new_albums.length > 0 && (
        <>
          <Heading action={<Link to={musicUrl(drive, "albums")} className="text-sm text-muted hover:text-ink">All albums</Link>}>Recently added</Heading>
          <Grid>{data.new_albums.map((a) => <AlbumTile key={a.id} drive={drive} album={a} />)}</Grid>
        </>
      )}
      {importing && <NamidaImportDialog drive={drive} onClose={() => setImporting(false)} />}
    </>
  );
}

export function MixView({ drive, id }: { drive: string; id: string }) {
  const playing = usePlaying(drive);
  // Supremacy follows the song playing; the other mixes don't change with it.
  const seed = id === "mix-supremacy" ? playing : null;
  const mix = useQuery({
    queryKey: ["music", drive, "mix", id, seed],
    queryFn: () => api.mix(drive, id, { tz: tz(), playing: seed }),
    placeholderData: (prev) => prev,
  });
  if (mix.error) return <ErrorNote>{mix.error.message}</ErrorNote>;
  if (!mix.data) return <LibrarySkeleton of="one" />;
  const m = mix.data;
  const source = `mix ${m.name}`;
  return (
    <>
      <Hero
        art={<Mosaic drive={drive} covers={m.covers} className={HERO_ART} rounded="rounded-2xl" />}
        eyebrow="Mix"
        title={m.name}
        facts={[m.description, plural(m.songs, "song"), m.duration ? formatDuration(m.duration) : null].filter(Boolean).join(" · ")}
      >
        {m.songs > 0 && <PlayButtons drive={drive} source={source} songs={async () => m.tracks} />}
      </Hero>
      {m.songs === 0 && <Empty title="Nothing in this mix yet" Icon={Music}>It fills up as you listen.</Empty>}
      <SongList drive={drive} songs={m.tracks} source={source} />
    </>
  );
}
