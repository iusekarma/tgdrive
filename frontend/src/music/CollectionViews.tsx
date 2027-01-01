import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { CopyPlus, Download, Heart, ListMinus, Music, Pencil, Play, Plus, Sparkles, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, type PlaylistDetail, type PlaylistImport, type QueueSummary } from "../api";
import { MenuItem } from "../components/menu";
import { Empty } from "../components/states";
import { Button, Dialog, DialogActions, ErrorNote, Field, ICON_BUTTON, useSubmit } from "../components/ui";
import { formatDate, formatDuration } from "../format";
import { musicUrl, playlistUrl, queueUrl } from "./links";
import { useRefreshMarks } from "./marks";
import { AlbumTile, ArtistTile, Grid, Heading, Hero, HERO_ART, LibrarySkeleton, More, Mosaic, PlayButtons, plural } from "./pieces";
import { usePlayer } from "./player";
import { describeRules, SmartPlaylistDialog } from "./SmartDialog";
import { SongList } from "./SongList";

// Playlists, favourites and queues: the songs you gather yourself.

const facts = (...parts: (string | number | null | false | undefined)[]) => parts.filter(Boolean).join(" · ");

// --- playlists ------------------------------------------------------------------------------

function PlaylistDialog({ drive, playlist, onClose }: { drive: string; playlist?: PlaylistDetail; onClose: () => void }) {
  const [name, setName] = useState(playlist?.name ?? "");
  const [comment, setComment] = useState(playlist?.comment ?? "");
  const { busy, error, run } = useSubmit();
  const navigate = useNavigate();
  const refresh = useRefreshMarks(drive);
  const save = () =>
    void run(async () => {
      if (playlist) {
        await api.editPlaylist(drive, playlist.id, { name: name.trim(), comment: comment.trim() });
        refresh();
        onClose();
      } else {
        const p = await api.createPlaylist(drive, name.trim(), [], comment.trim() || null);
        refresh();
        navigate(playlistUrl(drive, p.id));
      }
    });
  return (
    <Dialog title={playlist ? "Edit playlist" : "New playlist"} onClose={onClose}>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) save();
        }}
      >
        <Field label="Name" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoFocus />
        <Field label="Description" value={comment} maxLength={2000} onChange={(e) => setComment(e.target.value)} placeholder="Optional" />
        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim()}>{playlist ? "Save" : "Make playlist"}</Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}

/** What an M3U import found: how many matched, and which entries didn't. */
function ImportReport({ drive, report, onClose }: { drive: string; report: PlaylistImport; onClose: () => void }) {
  const { playlist, entries, missing, ambiguous } = report;
  return (
    <Dialog title={`Imported ${playlist.name}`} onClose={onClose}>
      <p className="text-sm">
        {plural(playlist.songs, "song")} of {entries.toLocaleString()} found in the library.
      </p>
      {ambiguous.length > 0 && (
        <details className="mt-4 text-sm">
          <summary className="cursor-pointer text-muted">{plural(ambiguous.length, "entry", "entries")} matched more than one song, so were left out</summary>
          <ul className="mt-2 max-h-40 overflow-y-auto break-all text-xs text-muted">{ambiguous.map((e, i) => <li key={i}>{e}</li>)}</ul>
        </details>
      )}
      {missing.length > 0 && (
        <details className="mt-4 text-sm">
          <summary className="cursor-pointer text-muted">{plural(missing.length, "entry", "entries")} matched no song</summary>
          <ul className="mt-2 max-h-40 overflow-y-auto break-all text-xs text-muted">{missing.map((e, i) => <li key={i}>{e}</li>)}</ul>
        </details>
      )}
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
        <Link to={playlistUrl(drive, playlist.id)} onClick={onClose} className="inline-flex h-9 items-center rounded-lg bg-ink px-3.5 text-sm font-medium text-paper hover:bg-ink/85">
          Open playlist
        </Link>
      </DialogActions>
    </Dialog>
  );
}

export function PlaylistsView({ drive }: { drive: string }) {
  const lists = useQuery({ queryKey: ["music", drive, "playlists"], queryFn: () => api.playlists(drive) });
  const starred = useQuery({ queryKey: ["music", drive, "starred"], queryFn: () => api.starred(drive) });
  const [creating, setCreating] = useState<"manual" | "smart" | null>(null);
  const [report, setReport] = useState<PlaylistImport | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const refresh = useRefreshMarks(drive);

  const importFile = async (f: File) => {
    setImportError(null);
    try {
      const name = f.name.replace(/\.m3u8?$/i, "") || "Imported";
      setReport(await api.importPlaylist(drive, name, await f.text()));
      refresh();
    } catch (e) {
      setImportError(e instanceof Error ? e.message : "The playlist couldn't be imported.");
    }
  };

  const list = lists.data?.playlists ?? [];
  const favourites = starred.data?.songs ?? [];
  return (
    <>
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <p className="text-sm text-muted">{lists.data && plural(list.length, "playlist")}</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => file.current?.click()} title="Import an M3U or M3U8 playlist">
            <Upload size={14} aria-hidden="true" />
            Import M3U
          </Button>
          <Button size="sm" onClick={() => setCreating("smart")} title="A playlist whose songs are picked by rules: a genre, years, how often you listen…">
            <Sparkles size={14} aria-hidden="true" />
            New smart playlist
          </Button>
          <Button size="sm" variant="primary" onClick={() => setCreating("manual")}>
            <Plus size={14} aria-hidden="true" />
            New playlist
          </Button>
          <input
            ref={file}
            type="file"
            accept=".m3u,.m3u8,audio/x-mpegurl,audio/mpegurl"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              if (f) void importFile(f);
            }}
          />
        </div>
      </div>
      {importError && <div className="mb-5"><ErrorNote>{importError}</ErrorNote></div>}
      {lists.error && <div className="mb-5"><ErrorNote>{lists.error.message}</ErrorNote></div>}
      {lists.isPending && <span role="status" className="sr-only">Loading…</span>}
      <Grid>
        <Link to={musicUrl(drive, "favourites")} className="group min-w-0" title="Favourites">
          <span className="flex aspect-square w-full items-center justify-center rounded-xl bg-accent/12 shadow-sm transition-transform group-hover:-translate-y-0.5">
            <Heart size={44} className="fill-current text-accent" aria-hidden="true" />
          </span>
          <p className="mt-2 truncate text-sm font-medium">Favourites</p>
          <p className="truncate text-xs text-muted">{starred.data ? plural(favourites.length, "song") : " "}</p>
        </Link>
        {/* Beside Favourites, which is always there. */}
        {lists.isPending && [0, 1, 2, 3].map((i) => (
          <span key={i} className="block animate-pulse" aria-hidden="true">
            <span className="block aspect-square w-full rounded-xl bg-ink/6" />
            <span className="mt-2.5 block h-3 w-3/4 rounded bg-ink/8" />
            <span className="mt-1.5 block h-2.5 w-1/3 rounded bg-ink/6" />
          </span>
        ))}
        {list.map((p) => (
          <Link key={p.id} to={playlistUrl(drive, p.id)} className="group relative min-w-0" title={p.name}>
            <Mosaic drive={drive} covers={p.covers} className="aspect-square w-full shadow-sm transition-transform group-hover:-translate-y-0.5" />
            {p.kind === "smart" && (
              <span className="absolute right-2 top-2 flex h-7 w-7 items-center justify-center rounded-full bg-surface/90 text-accent shadow-sm transition-transform group-hover:-translate-y-0.5" title="Smart playlist">
                <Sparkles size={14} aria-label="Smart playlist" />
              </span>
            )}
            <p className="mt-2 truncate text-sm font-medium">{p.name}</p>
            <p className="truncate text-xs text-muted">{plural(p.songs, "song")}</p>
          </Link>
        ))}
      </Grid>
      {creating === "manual" && <PlaylistDialog drive={drive} onClose={() => setCreating(null)} />}
      {creating === "smart" && <SmartPlaylistDialog drive={drive} onClose={() => setCreating(null)} />}
      {report && <ImportReport drive={drive} report={report} onClose={() => setReport(null)} />}
    </>
  );
}

export function PlaylistView({ drive, id }: { drive: string; id: string }) {
  const queryClient = useQueryClient();
  const key = ["music", drive, "playlist", id];
  const playlist = useQuery({ queryKey: key, queryFn: () => api.playlist(drive, id) });
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();
  const refresh = useRefreshMarks(drive);

  if (playlist.error) return <ErrorNote>{playlist.error.message}</ErrorNote>;
  if (!playlist.data) return <LibrarySkeleton of="one" />;
  const p = playlist.data;
  const isSmart = p.kind === "smart" && !!p.rules;
  const source = `playlist ${p.name}`;

  /** Saves a new order (or fewer songs), showing it straight away. */
  const reorder = (tracks: PlaylistDetail["tracks"]) => {
    setError(null);
    queryClient.setQueryData<PlaylistDetail>(key, { ...p, tracks, songs: tracks.length });
    void api.setPlaylistSongs(drive, id, tracks.map((t) => t.id)).then(
      (next) => {
        queryClient.setQueryData(key, next);
        refresh();
      },
      (e: unknown) => {
        setError(e instanceof Error ? e.message : "The playlist couldn't be saved.");
        void playlist.refetch();
      },
    );
  };

  return (
    <>
      <Hero
        art={<Mosaic drive={drive} covers={p.covers} className={HERO_ART} rounded="rounded-2xl" />}
        eyebrow={isSmart ? "Smart playlist" : "Playlist"}
        title={p.name}
        facts={
          <>
            {p.comment && <p className="mb-1 whitespace-pre-line text-ink">{p.comment}</p>}
            {isSmart && <p className="mb-1 text-ink">{describeRules(p.rules!)}</p>}
            <p>
              {facts(plural(p.songs, "song"), p.duration ? formatDuration(p.duration) : null)}
              {p.missing > 0 && <span title="Their files have left the library's folders"> · {plural(p.missing, "song")} not in the library</span>}
            </p>
          </>
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          {p.tracks.length > 0 && <PlayButtons drive={drive} source={source} songs={async () => p.tracks} />}
          <button type="button" onClick={() => setEditing(true)} title={isSmart ? "Edit name and rules" : "Edit"} aria-label="Edit playlist" className={ICON_BUTTON}>
            <Pencil size={16} aria-hidden="true" />
          </button>
          {isSmart && p.tracks.length > 0 && (
            <button type="button" onClick={() => setSaving(true)} title="Save these songs as a playlist that no longer changes" aria-label="Save as a playlist" className={ICON_BUTTON}>
              <CopyPlus size={16} aria-hidden="true" />
            </button>
          )}
          <a href={api.playlistM3uUrl(drive, id)} download title="Export as M3U" aria-label="Export as M3U" className={ICON_BUTTON}>
            <Download size={16} aria-hidden="true" />
          </a>
          <button type="button" onClick={() => setDeleting(true)} title="Delete" aria-label="Delete playlist" className={ICON_BUTTON}>
            <Trash2 size={16} aria-hidden="true" />
          </button>
        </div>
      </Hero>
      {error && <div className="mb-4"><ErrorNote>{error}</ErrorNote></div>}
      {p.tracks.length === 0 ? (
        <Empty title={isSmart ? "No songs match its rules yet" : "No songs yet"} Icon={Music}>{!isSmart && "Add some with “Add to playlist…” in a song’s menu."}</Empty>
      ) : isSmart ? (
        <SongList drive={drive} songs={p.tracks} source={source} />
      ) : (
        <SongList
          drive={drive}
          songs={p.tracks}
          source={source}
          onMove={(from, to) => {
            const tracks = [...p.tracks];
            const [moved] = tracks.splice(from, 1);
            tracks.splice(to, 0, moved);
            reorder(tracks);
          }}
          menuExtra={(_, i, close) => (
            <MenuItem
              onSelect={() => {
                close();
                reorder(p.tracks.filter((_, j) => j !== i));
              }}
            >
              <ListMinus size={16} />
              Remove from playlist
            </MenuItem>
          )}
        />
      )}
      {editing && (isSmart ? <SmartPlaylistDialog drive={drive} playlist={p} onClose={() => setEditing(false)} /> : <PlaylistDialog drive={drive} playlist={p} onClose={() => setEditing(false)} />)}
      {saving && <SaveAsPlaylist drive={drive} name={p.name} songs={p.tracks.map((t) => t.id)} onClose={() => setSaving(false)} />}
      {deleting && (
        <Dialog title={`Delete ${p.name}?`} onClose={() => setDeleting(false)}>
          <p className="text-sm text-muted">The songs themselves stay in the drive.</p>
          <DialogActions>
            <Button onClick={() => setDeleting(false)}>Cancel</Button>
            <Button
              variant="danger"
              onClick={() =>
                void api.deletePlaylist(drive, id).then(() => {
                  refresh();
                  navigate(musicUrl(drive, "playlists"));
                }, (e: unknown) => setError(e instanceof Error ? e.message : "The playlist couldn't be deleted."))
              }
            >
              Delete
            </Button>
          </DialogActions>
        </Dialog>
      )}
    </>
  );
}

// --- favourites ---------------------------------------------------------------------------

export function FavouritesView({ drive }: { drive: string }) {
  const starred = useQuery({ queryKey: ["music", drive, "starred"], queryFn: () => api.starred(drive) });
  if (starred.error) return <ErrorNote>{starred.error.message}</ErrorNote>;
  if (!starred.data) return <LibrarySkeleton of="one" />;
  const { songs, albums, artists } = starred.data;
  const duration = songs.reduce((n, s) => n + (s.duration ?? 0), 0);
  return (
    <>
      <Hero
        art={
          <span className={`flex items-center justify-center rounded-2xl bg-accent/12 ${HERO_ART}`}>
            <Heart size={72} className="fill-current text-accent" aria-hidden="true" />
          </span>
        }
        eyebrow="Playlist"
        title="Favourites"
        facts={facts(plural(songs.length, "song"), duration ? formatDuration(duration) : null)}
      >
        {songs.length > 0 && <PlayButtons drive={drive} source="favourites" songs={async () => songs} />}
      </Hero>
      {!songs.length && !albums.length && !artists.length && (
        <Empty title="No favourites yet" Icon={Heart}>The heart on a song, album or artist adds it here.</Empty>
      )}
      {artists.length > 0 && (
        <>
          <Heading>Artists</Heading>
          <Grid>{artists.map((a) => <ArtistTile key={a.id} drive={drive} artist={a} />)}</Grid>
        </>
      )}
      {albums.length > 0 && (
        <>
          <Heading>Albums</Heading>
          <Grid>{albums.map((a) => <AlbumTile key={a.id} drive={drive} album={a} />)}</Grid>
        </>
      )}
      {songs.length > 0 && (
        <>
          {(albums.length > 0 || artists.length > 0) && <Heading>Songs</Heading>}
          <SongList drive={drive} songs={songs} source="favourites" />
        </>
      )}
    </>
  );
}

// --- queues ------------------------------------------------------------------------------

const PAGE = 50;
/** A queue's label as a title: "album LP" is "Album LP". */
const queueName = (q: QueueSummary) => (q.label ? q.label[0].toUpperCase() + q.label.slice(1) : "Queue");
/** What a queue came from, without its kind: "album LP" is "LP"; a suggested playlist name. */
export const sourceName = (source: string | null) => {
  const [kind, ...rest] = (source ?? "").split(" ");
  const name = rest.join(" ").replace(/^“(.*)”$/, "$1");
  return name || (kind ? kind[0].toUpperCase() + kind.slice(1) : "Queue");
};

/** Loads a past queue into the player where it was left, and plays it. */
function useResume(drive: string) {
  const player = usePlayer();
  const refresh = useRefreshMarks(drive);
  return async (id: string) => {
    const q = await api.resumeQueue(drive, id);
    player.resume(drive, q, true);
    refresh();
  };
}

function QueueStar({ drive, q }: { drive: string; q: QueueSummary }) {
  const [on, setOn] = useState(q.starred);
  const refresh = useRefreshMarks(drive);
  const toggle = () => {
    const next = !on;
    setOn(next);
    void api.editQueue(drive, q.id, { starred: next }).then(refresh, () => setOn(!next));
  };
  const text = on ? "Unstar: may be cleared out with old queues" : "Star: kept, however many queues come after";
  return (
    <button type="button" onClick={toggle} aria-pressed={on} aria-label={on ? "Unstar queue" : "Star queue"} title={text} className={`${ICON_BUTTON} ${on ? "!text-accent" : ""}`}>
      <Heart size={16} className={on ? "fill-current" : ""} aria-hidden="true" />
    </button>
  );
}

export function QueuesView({ drive }: { drive: string }) {
  const queues = useInfiniteQuery({
    queryKey: ["music", drive, "queues"],
    queryFn: ({ pageParam }) => api.queues(drive, { offset: pageParam, limit: PAGE }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (pages.length * PAGE < last.total ? pages.length * PAGE : undefined),
  });
  const resume = useResume(drive);
  const list = queues.data?.pages.flatMap((p) => p.queues) ?? [];
  return (
    <>
      <p className="mb-5 text-sm text-muted">
        {queues.data && `${plural(queues.data.pages[0].total, "queue")} · `}
        Playing an album, playlist or search starts a new queue; starred ones are kept.
      </p>
      {queues.isPending && <LibrarySkeleton of="songs" />}
      <ErrorNote>{queues.error?.message}</ErrorNote>
      {queues.data && list.length === 0 && <Empty title="No queues yet" Icon={Music}>They appear here once something plays.</Empty>}
      <ol className="-mx-2">
        {list.map((q) => (
          <li key={q.id} className="group flex items-center gap-3 rounded-lg px-2 py-2 hover:bg-ink/4">
            <Link to={queueUrl(drive, q.id)} className="flex min-w-0 flex-1 items-center gap-3">
              <Mosaic drive={drive} covers={q.covers} className="h-12 w-12 shrink-0" rounded="rounded-md" />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm">
                  {queueName(q)}
                  {q.current && <span className="ml-2 rounded-full bg-accent/12 px-1.5 py-0.5 text-[11px] font-medium text-accent">Current</span>}
                </span>
                <span className="block truncate text-xs text-muted">
                  {facts(plural(q.count, "song"), q.duration ? formatDuration(q.duration) : null, formatDate(q.used_at))}
                </span>
              </span>
            </Link>
            <QueueStar drive={drive} q={q} />
            <button
              type="button"
              onClick={() => void resume(q.id)}
              disabled={!q.count}
              title={`Carry on from song ${q.index + 1}`}
              aria-label={`Resume ${queueName(q)}`}
              className={ICON_BUTTON}
            >
              <Play size={16} className="fill-current" aria-hidden="true" />
            </button>
          </li>
        ))}
      </ol>
      <More hasMore={!!queues.hasNextPage} loading={queues.isFetchingNextPage} onMore={() => void queues.fetchNextPage()} />
    </>
  );
}

function DeleteQueueDialog({ name, onClose, onConfirm }: { name: string; onClose: () => void; onConfirm: () => Promise<void> }) {
  const { busy, error, run } = useSubmit();
  return (
    <Dialog title={`Delete the queue ${name}?`} onClose={onClose}>
      <p className="text-sm text-muted">The songs themselves stay in the drive. The queue can't be brought back.</p>
      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="danger" disabled={busy} onClick={() => void run(onConfirm)}>
          {busy ? "Deleting…" : "Delete queue"}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

export function QueueView({ drive, id }: { drive: string; id: string }) {
  const queue = useQuery({ queryKey: ["music", drive, "queue", id], queryFn: () => api.queue(drive, id) });
  const resume = useResume(drive);
  const navigate = useNavigate();
  const refresh = useRefreshMarks(drive);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  if (queue.error) return <ErrorNote>{queue.error.message}</ErrorNote>;
  if (!queue.data) return <LibrarySkeleton of="one" />;
  const q = queue.data;
  return (
    <>
      <Hero
        art={<Mosaic drive={drive} covers={q.covers} className={HERO_ART} rounded="rounded-2xl" />}
        eyebrow={q.current ? "Current queue" : "Queue"}
        title={queueName(q)}
        facts={facts(plural(q.count, "song"), q.duration ? formatDuration(q.duration) : null, `last played ${formatDate(q.used_at)}`)}
      >
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="primary" disabled={!q.count} onClick={() => void resume(q.id).catch((e: unknown) => setError(e instanceof Error ? e.message : "Couldn't resume it."))}>
            <Play size={15} className="fill-current" aria-hidden="true" />
            Resume
          </Button>
          <Button disabled={!q.count} onClick={() => setSaving(true)}>
            <Plus size={15} aria-hidden="true" />
            Save as playlist
          </Button>
          <QueueStar drive={drive} q={q} />
          <button
            type="button"
            title="Delete"
            aria-label="Delete queue"
            className={ICON_BUTTON}
            onClick={() => setDeleting(true)}
          >
            <Trash2 size={16} aria-hidden="true" />
          </button>
        </div>
      </Hero>
      {error && <div className="mb-4"><ErrorNote>{error}</ErrorNote></div>}
      <SongList drive={drive} songs={q.songs} source={`queue ${queueName(q)}`} aside={(_, i) => (i === q.index ? "▶" : null)} />
      {saving && <SaveAsPlaylist drive={drive} name={sourceName(q.label)} songs={q.songs.map((s) => s.id)} onClose={() => setSaving(false)} />}
      {deleting && (
        <DeleteQueueDialog
          name={queueName(q)}
          onClose={() => setDeleting(false)}
          onConfirm={async () => {
            await api.deleteQueue(drive, q.id);
            refresh();
            navigate(musicUrl(drive, "queues"));
          }}
        />
      )}
    </>
  );
}

/** Makes a playlist of these songs: a queue's, or a smart playlist's as they are now. */
export function SaveAsPlaylist({ drive, name: suggested, songs, onClose }: { drive: string; name: string; songs: string[]; onClose: () => void }) {
  const [name, setName] = useState(suggested);
  const { busy, error, run } = useSubmit();
  const navigate = useNavigate();
  const refresh = useRefreshMarks(drive);
  return (
    <Dialog title="Save as playlist" onClose={onClose}>
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (!name.trim()) return;
          void run(async () => {
            const p = await api.createPlaylist(drive, name.trim(), songs);
            refresh();
            onClose();
            navigate(playlistUrl(drive, p.id));
          });
        }}
      >
        <Field label="Name" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoFocus />
        <p className="text-sm text-muted">{plural(songs.length, "song")}, in the order they are in now.</p>
        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim()}>Save</Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}

