import { Disc3, FolderOpen, GripVertical, Heart, ListEnd, ListPlus, ListStart, Play, Sparkles, User } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";

import { api, type Song } from "../api";
import { Menu, MenuDivider, MenuHeading, MenuItem } from "../components/menu";
import { driveUrl, formatLength } from "../format";
import { Cover } from "./Cover";
import { albumUrl, artistNames, artistUrl } from "./links";
import { AddToPlaylistDialog, FavouriteMark, Rating, useStar } from "./marks";
import { usePlayer } from "./player";

/** What a list of songs shows besides the title. */
type Columns = { cover?: boolean; track?: boolean; album?: boolean; artist?: boolean };

/** What else a list offers for its songs (taking one out of a playlist): menu items, given the menu's `close`. */
export type MenuExtra = (song: Song, i: number, close: () => void) => ReactNode;

type ItemsProps = { drive: string; song: Song; close: () => void };

/** Play next, and add to queue. */
export function QueueItems({ drive, song, close }: ItemsProps) {
  const player = usePlayer();
  const pick = (action: () => void) => () => (close(), action());
  return (
    <>
      <MenuItem onSelect={pick(() => player.playNext(drive, [song]))}>
        <ListStart size={16} />
        Play next
      </MenuItem>
      <MenuItem onSelect={pick(() => player.addToQueue(drive, [song]))}>
        <ListEnd size={16} />
        Add to queue
      </MenuItem>
    </>
  );
}

/** To its album, and each of its artists. */
export function GoItems({ drive, song, hide = {}, close }: ItemsProps & { hide?: { album?: boolean; artist?: boolean } }) {
  const navigate = useNavigate();
  const pick = (action: () => void) => () => (close(), action());
  return (
    <>
      {!hide.album && (
        <MenuItem onSelect={pick(() => navigate(albumUrl(drive, song.album_id)))}>
          <Disc3 size={16} />
          Go to album
        </MenuItem>
      )}
      {!hide.artist &&
        song.artists.map((a) => (
          <MenuItem key={a.id} onSelect={pick(() => navigate(artistUrl(drive, a.id)))}>
            <User size={16} />
            <span className="truncate">Go to {a.name}</span>
          </MenuItem>
        ))}
    </>
  );
}

/** Play next, add to queue, favourite, rate, add to a playlist, and where the song is. */
export function SongMenu({ drive, song, hide = {}, extra }: {
  drive: string;
  song: Song;
  hide?: { album?: boolean; artist?: boolean };
  extra?: (close: () => void) => ReactNode;
}) {
  const player = usePlayer();
  const navigate = useNavigate();
  const [starred, toggleStar] = useStar(drive, { kind: "song", id: song.id }, !!song.starred);
  const [adding, setAdding] = useState(false);
  return (
    <>
    <Menu label={`More for ${song.title}`} width="w-60">
      {(close) => {
        const pick = (action: () => void) => () => {
          close();
          action();
        };
        return (
          <>
            <QueueItems drive={drive} song={song} close={close} />
            <MenuItem onSelect={pick(() => setAdding(true))}>
              <ListPlus size={16} />
              Add to playlist…
            </MenuItem>
            <MenuItem
              onSelect={pick(() =>
                void api.similar(drive, song.id).then(
                  ({ songs }) => player.play(drive, [song, ...songs], 0, `mix More like ${song.title}`),
                  () => undefined,
                ),
              )}
            >
              <Sparkles size={16} />
              Play similar songs
            </MenuItem>
            <MenuItem onSelect={pick(toggleStar)}>
              <Heart size={16} className={starred ? "fill-current !text-accent" : ""} />
              {starred ? "Remove from favourites" : "Add to favourites"}
            </MenuItem>
            {extra?.(close)}
            <MenuDivider />
            <GoItems drive={drive} song={song} hide={hide} close={close} />
            <MenuItem onSelect={pick(() => navigate(driveUrl(drive, song.parent_id)))}>
              <FolderOpen size={16} />
              Show in folder
            </MenuItem>
            <MenuDivider />
            <MenuHeading>Rating</MenuHeading>
            <div className="px-2 pb-1.5">
              <Rating drive={drive} id={song.id} rating={song.rating} label={song.title} />
            </div>
          </>
        );
      }}
    </Menu>
    {adding && <AddToPlaylistDialog drive={drive} songs={[song.id]} onClose={() => setAdding(false)} />}
    </>
  );
}

/**
 * Songs, one per row. Choosing one plays the whole list from it, so an
 * album plays on after the chosen song. `source` names the queue.
 */
export function SongList({
  drive,
  songs,
  source,
  columns = { cover: true, album: true, artist: true },
  start = 0,
  aside,
  menuExtra,
  onMove,
}: {
  drive: string;
  songs: Song[];
  source: string;
  columns?: Columns;
  /** The number shown on the first row, when not showing track numbers. */
  start?: number;
  /** Shown before the length, such as how often it was played. */
  aside?: (song: Song, i: number) => ReactNode;
  menuExtra?: MenuExtra;
  /** Songs can be dragged to a new place in the list. */
  onMove?: (from: number, to: number) => void;
}) {
  const player = usePlayer();
  const playing = player.current?.drive === drive ? player.current.song.id : null;
  const [dragged, setDragged] = useState<number | null>(null);
  const [over, setOver] = useState<number | null>(null);
  if (!songs.length) return null;
  const drag = (i: number) =>
    onMove && {
      draggable: true,
      onDragStart: (e: React.DragEvent) => {
        setDragged(i);
        e.dataTransfer.effectAllowed = "move";
      },
      onDragOver: (e: React.DragEvent) => {
        if (dragged === null) return;
        e.preventDefault();
        setOver(i);
      },
      onDrop: (e: React.DragEvent) => {
        e.preventDefault();
        if (dragged !== null && dragged !== i) onMove(dragged, i);
        setDragged(null);
        setOver(null);
      },
      onDragEnd: () => {
        setDragged(null);
        setOver(null);
      },
    };
  return (
    <ol className="-mx-2">
      {songs.map((song, i) => {
        const here = song.id === playing;
        return (
          <li
            key={`${song.id}-${i}`}
            {...drag(i)}
            className={`group flex h-14 items-center gap-3 rounded-lg px-2 ${here ? "bg-accent/8" : "hover:bg-ink/4"} ${over === i && dragged !== i ? "outline-2 outline-accent" : ""}`}
          >
            {onMove && <GripVertical size={14} className="-mr-2 shrink-0 cursor-grab text-muted/60" aria-hidden="true" />}
            <button
              type="button"
              onClick={() => player.play(drive, songs, i, source)}
              title={`Play ${song.title}`}
              className="flex min-w-0 flex-1 items-center gap-3 text-left"
            >
              <span className="relative flex w-7 shrink-0 justify-center text-sm tabular-nums text-muted">
                <span className={`mouse:group-hover:invisible ${here ? "text-accent" : ""}`}>
                  {columns.track ? song.track ?? "–" : start + i + 1}
                </span>
                <Play size={15} className="absolute top-0.5 hidden fill-current text-ink mouse:group-hover:block" aria-hidden="true" />
              </span>
              {columns.cover && (
                <Cover drive={drive} id={song.thumb ? song.id : null} kind="song" className="h-10 w-10" rounded="rounded-md" />
              )}
              <span className="min-w-0 flex-1">
                <span className={`block truncate text-sm ${here ? "font-medium text-accent" : ""}`}>{song.title}</span>
                {(columns.artist || !song.tagged) && (
                  <span className="block truncate text-xs text-muted">
                    {columns.artist ? artistNames(song) ?? "Unknown artist" : song.name}
                  </span>
                )}
              </span>
              {columns.album && (
                <span className="hidden w-[30%] min-w-0 truncate text-sm text-muted @3xl:block">{song.album}</span>
              )}
              {aside && <span className="shrink-0 text-right text-sm tabular-nums text-muted">{aside(song, i)}</span>}
              <FavouriteMark drive={drive} id={song.id} starred={!!song.starred} />
              <span className="w-12 shrink-0 text-right text-sm tabular-nums text-muted">
                {song.duration ? formatLength(song.duration) : ""}
              </span>
            </button>
            <SongMenu drive={drive} song={song} hide={{ album: !columns.album }} extra={menuExtra && ((close) => menuExtra(song, i, close))} />
          </li>
        );
      })}
    </ol>
  );
}
