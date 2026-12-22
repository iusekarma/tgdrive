import { useQuery } from "@tanstack/react-query";
import {
  GripVertical,
  ListMusic,
  MicVocal,
  Pause,
  Play,
  Repeat,
  Repeat1,
  Shuffle,
  SkipBack,
  SkipForward,
  Volume1,
  Volume2,
  VolumeX,
  X,
} from "lucide-react";
import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api, type Lyrics } from "../api";
import { formatLength } from "../format";
import { ICON_BUTTON, Segmented } from "../components/ui";
import { SaveAsPlaylist, sourceName } from "./CollectionViews";
import { Cover } from "./Cover";
import { albumUrl, artistNames, artistUrl } from "./links";
import { StarButton, useStarred } from "./marks";
import { useClock, usePlayer, type Queued, type Span } from "./player";

const ROUND = "inline-flex shrink-0 items-center justify-center rounded-full transition-colors";

function Toggle({ on, label, onClick, children }: { on: boolean; label: string; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={on}
      aria-label={label}
      title={label}
      onClick={onClick}
      className={`${ICON_BUTTON} relative ${on ? "!text-accent" : ""}`}
    >
      {children}
      {on && <span className="absolute bottom-0.5 h-1 w-1 rounded-full bg-accent" aria-hidden="true" />}
    </button>
  );
}

/** Previous, play or pause, next; shuffle and repeat either side when `full`. */
function Controls({ full = false, big = false }: { full?: boolean; big?: boolean }) {
  const player = usePlayer();
  const { playing, waiting } = useClock();
  const size = big ? 22 : 18;
  return (
    <div className={`flex items-center ${big ? "gap-3" : "gap-1"}`}>
      {full && (
        <Toggle on={player.shuffle} label={player.shuffle ? "Shuffle is on" : "Shuffle"} onClick={() => player.setShuffle(!player.shuffle)}>
          <Shuffle size={16} aria-hidden="true" />
        </Toggle>
      )}
      <button type="button" onClick={player.previous} aria-label="Previous" title="Previous" className={ICON_BUTTON}>
        <SkipBack size={size} className="fill-current" aria-hidden="true" />
      </button>
      <button
        type="button"
        onClick={player.toggle}
        aria-label={playing ? "Pause" : "Play"}
        title={playing ? "Pause" : "Play"}
        className={`${ROUND} bg-ink text-paper hover:bg-ink/85 ${big ? "h-14 w-14" : "h-9 w-9"}`}
      >
        {playing ? (
          <Pause size={big ? 24 : 17} className={`fill-current ${waiting ? "animate-pulse" : ""}`} aria-hidden="true" />
        ) : (
          <Play size={big ? 24 : 17} className="translate-x-px fill-current" aria-hidden="true" />
        )}
      </button>
      <button type="button" onClick={player.next} aria-label="Next" title="Next" className={ICON_BUTTON}>
        <SkipForward size={size} className="fill-current" aria-hidden="true" />
      </button>
      {full && (
        <Toggle
          on={player.repeat !== "off"}
          label={player.repeat === "one" ? "Repeating this song" : player.repeat === "all" ? "Repeating the queue" : "Repeat"}
          onClick={() => player.setRepeat(player.repeat === "off" ? "all" : player.repeat === "all" ? "one" : "off")}
        >
          {player.repeat === "one" ? <Repeat1 size={16} aria-hidden="true" /> : <Repeat size={16} aria-hidden="true" />}
        </Toggle>
      )}
    </div>
  );
}

/** Where in the song, draggable, with the time either side. */
function Seek({ className = "" }: { className?: string }) {
  const player = usePlayer();
  const { time, duration, buffered, cached } = useClock();
  const [dragging, setDragging] = useState<number | null>(null);
  const shown = dragging ?? time;
  const pct = duration > 0 ? (shown / duration) * 100 : 0;
  // Bytes stand in for time: near enough to show what's ready.
  const onServer = cached.map(([a, b]): Span => [a * 100, b * 100]);
  const inBrowser = duration > 0 ? buffered.map(([a, b]): Span => [(a / duration) * 100, (b / duration) * 100]) : [];
  const ready = Math.round(onServer.reduce((n, [a, b]) => n + b - a, 0));
  const span = ([a, b]: Span, i: number, tone: string) => (
    <div key={i} className={`absolute inset-y-0 ${tone}`} style={{ left: `${a}%`, width: `${Math.max(0, Math.min(100, b) - a)}%` }} />
  );
  return (
    <div className={`flex items-center gap-2.5 text-[11px] tabular-nums text-muted ${className}`}>
      <span className="w-10 text-right">{formatLength(shown)}</span>
      <div className="group relative flex h-4 flex-1 items-center" title={cached.length ? `${ready}% of the song is on the server, ready to seek to` : undefined}>
        <div className="absolute inset-x-0 h-1 overflow-hidden rounded-full bg-ink/10">
          {onServer.map((s, i) => span(s, i, "bg-ink/15"))}
          {inBrowser.map((s, i) => span(s, i, "bg-ink/25"))}
          <div className="absolute inset-y-0 left-0 bg-ink group-hover:bg-accent" style={{ width: `${pct}%` }} />
        </div>
        <input
          type="range"
          aria-label="Seek"
          min={0}
          max={duration || 0}
          step={0.1}
          value={shown}
          disabled={!duration}
          onChange={(e) => setDragging(Number(e.target.value))}
          onPointerUp={() => {
            if (dragging !== null) player.seek(dragging);
            setDragging(null);
          }}
          onKeyUp={() => {
            if (dragging !== null) player.seek(dragging);
            setDragging(null);
          }}
          className="absolute inset-0 w-full cursor-pointer opacity-0"
        />
      </div>
      <span className="w-10">{duration ? formatLength(duration) : "–:––"}</span>
    </div>
  );
}

function VolumeControl() {
  const player = usePlayer();
  const level = player.muted ? 0 : player.volume;
  const Icon = level === 0 ? VolumeX : level < 0.5 ? Volume1 : Volume2;
  return (
    <div className="flex items-center gap-1">
      <button
        type="button"
        onClick={() => player.setMuted(!player.muted)}
        aria-label={player.muted ? "Unmute" : "Mute"}
        title={player.muted ? "Unmute" : "Mute"}
        className={ICON_BUTTON}
      >
        <Icon size={17} aria-hidden="true" />
      </button>
      <input
        type="range"
        aria-label="Volume"
        min={0}
        max={1}
        step={0.01}
        value={level}
        onChange={(e) => player.setVolume(Number(e.target.value))}
        className="h-1 w-24 cursor-pointer accent-[var(--ink)]"
      />
    </div>
  );
}

/** Title over artist, each a link when there is somewhere to go. */
function SongText({ q, big = false, onNavigate }: { q: Queued; big?: boolean; onNavigate?: () => void }) {
  const { song, drive } = q;
  return (
    <div className={`min-w-0 ${big ? "text-center" : ""}`}>
      <Link
        to={albumUrl(drive, song.album_id)}
        onClick={onNavigate}
        title={song.title}
        className={`block truncate font-medium hover:underline ${big ? "text-lg" : "text-sm"}`}
      >
        {song.title}
      </Link>
      {song.artists.length > 0 ? (
        <span title={artistNames(song) ?? undefined} className={`block truncate text-muted ${big ? "text-sm" : "text-xs"}`}>
          {song.artists.map((a, i) => (
            <Fragment key={a.id}>
              {i > 0 && ", "}
              <Link to={artistUrl(drive, a.id)} onClick={onNavigate} className="hover:text-ink hover:underline">
                {a.name}
              </Link>
            </Fragment>
          ))}
        </span>
      ) : (
        song.artist && <span className={`block truncate text-muted ${big ? "text-sm" : "text-xs"}`}>{song.artist}</span>
      )}
    </div>
  );
}

/** The heart for the song: whether it's a favourite, and the button to change that. */
function Favourite({ q, className, size, quiet = false }: {
  q: Queued;
  className?: string;
  size?: number;
  /** With a mouse, shown only while the row is hovered, unless it's a favourite. */
  quiet?: boolean;
}) {
  const on = useStarred(q.drive, { kind: "song", id: q.song.id }, !!q.song.starred);
  const hide = quiet && !on ? "mouse:opacity-0 mouse:group-hover:opacity-100 mouse:focus-visible:opacity-100" : "";
  return (
    <StarButton
      key={`${q.drive}\n${q.song.id}`}
      drive={q.drive}
      target={{ kind: "song", id: q.song.id }}
      starred={!!q.song.starred}
      label={q.song.title}
      className={`${className ?? ICON_BUTTON} ${hide}`}
      size={size}
    />
  );
}

/** Synced lyrics: the line being sung stands out and stays in view; choosing a line goes there. */
function SyncedLines({ lyrics }: { lyrics: Lyrics }) {
  const player = usePlayer();
  const { time } = useClock();
  const list = useRef<HTMLOListElement>(null);
  const offset = lyrics.offset ?? 0;
  const now = time * 1000 + offset;
  let current = -1;
  for (let i = 0; i < lyrics.line.length && (lyrics.line[i].start ?? 0) <= now; i += 1) current = i;
  useEffect(() => {
    list.current?.querySelector("[aria-current]")?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [current]);
  return (
    <ol ref={list} className="space-y-1 py-[30vh] text-xl font-semibold leading-snug">
      {lyrics.line.map((line, i) => (
        <li key={i} aria-current={i === current ? "true" : undefined}>
          <button
            type="button"
            onClick={() => player.seek(Math.max(0, ((line.start ?? 0) - offset) / 1000))}
            className={`w-full rounded-lg px-2 py-1 text-left transition-colors hover:bg-ink/5 ${i === current ? "text-ink" : i < current ? "text-muted/70" : "text-muted"}`}
          >
            {line.value || "♪"}
          </button>
        </li>
      ))}
    </ol>
  );
}

/** The playing song's lyrics, synced or plain, from the server. */
function LyricsView({ q }: { q: Queued }) {
  const found = useQuery({
    queryKey: ["lyrics", q.drive, q.song.id],
    queryFn: () => api.lyrics(q.drive, q.song.id),
    staleTime: 30 * 60_000,
    retry: false,
  });
  const [which, setWhich] = useState(0);
  useEffect(() => setWhich(0), [q.song.id]);
  const all = found.data?.lyrics ?? [];
  const lyrics = all[Math.min(which, all.length - 1)];
  const note = "px-6 py-16 text-center text-sm text-muted";
  if (found.isPending) return <p className={note}>Looking for lyrics…</p>;
  if (found.error) return <p className={`${note} !text-danger`}>{found.error.message}</p>;
  if (!lyrics) {
    return (
      <p className={note}>
        No lyrics for this song.
        <span className="mt-2 block text-xs">
          Put an .lrc file with the song's name in its folder, or add lyrics to its tags.
        </span>
      </p>
    );
  }
  return (
    <div className="px-3">
      {all.length > 1 && (
        <div className="sticky top-0 z-10 flex justify-center bg-surface py-2">
          <Segmented
            label="Which lyrics"
            value={String(Math.min(which, all.length - 1))}
            onChange={(v) => setWhich(Number(v))}
            options={all.map((l, i) => ({ value: String(i), label: l.synced ? "Synced" : all.filter((x) => !x.synced).length > 1 ? `Text ${i + 1}` : "Text" }))}
          />
        </div>
      )}
      {lyrics.synced ? (
        <SyncedLines key={`${q.song.id}-${which}`} lyrics={lyrics} />
      ) : (
        <div className="whitespace-pre-line px-2 py-6 text-base leading-relaxed">
          {lyrics.line.map((l) => l.value).join("\n")}
        </div>
      )}
    </div>
  );
}

export type PanelTab = "queue" | "lyrics";

/** The queue or the lyrics, with what's playing on top: from the bar's queue and lyrics buttons. */
function QueuePanel({ tab, onTab, onClose }: { tab: PanelTab; onTab: (tab: PanelTab) => void; onClose: () => void }) {
  const player = usePlayer();
  const { queue, index, current } = player;
  const [dragged, setDragged] = useState<number | null>(null);
  const [over, setOver] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const list = useRef<HTMLOListElement>(null);
  // Only a queue from one drive can become a playlist, which is a drive's.
  const drive = queue[0]?.drive;
  const oneDrive = !!drive && queue.every((q) => q.drive === drive);

  useEffect(() => {
    // A dialog open over the panel takes its own Escape.
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && !document.querySelector("dialog[open]") && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  useEffect(() => {
    list.current?.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
  }, [tab]);

  return (
    <aside
      aria-label="Queue"
      className="fixed inset-x-0 bottom-[var(--player,0px)] top-0 z-40 flex flex-col border-line bg-surface shadow-2xl shadow-black/30 sm:left-auto sm:w-[26rem] sm:border-l lg:top-2 lg:bottom-[calc(var(--player,0px)+0.5rem)] lg:right-2 lg:rounded-2xl lg:border"
    >
      <div className="flex h-14 shrink-0 items-center justify-between gap-2 px-4">
        <h2 className="text-base font-semibold">Now playing</h2>
        <span className="flex items-center gap-2">
          <Segmented label="Show" value={tab} onChange={onTab} options={[{ value: "queue", label: "Queue" }, { value: "lyrics", label: "Lyrics" }]} />
          <button type="button" onClick={onClose} aria-label="Close" title="Close (Esc)" className={ICON_BUTTON}>
            <X size={18} aria-hidden="true" />
          </button>
        </span>
      </div>
      {tab === "lyrics" && current && (
        <>
          <div className="min-h-0 flex-1 overflow-y-auto border-t border-line">
            <LyricsView q={current} />
          </div>
          <div className="flex shrink-0 flex-col items-center gap-3 border-t border-line px-6 py-4 sm:hidden">
            <div className="flex w-full items-center gap-2">
              <span className="w-9 shrink-0" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <SongText q={current} big onNavigate={onClose} />
              </div>
              <Favourite q={current} size={20} />
            </div>
            <Seek className="w-full" />
            <Controls full />
          </div>
        </>
      )}
      {tab === "queue" && current && (
        <div className="flex shrink-0 flex-col items-center gap-4 px-6 pb-5 sm:hidden">
          <Cover drive={current.drive} id={current.song.thumb ? current.song.id : null} kind="song" className="aspect-square w-full max-w-[16rem]" rounded="rounded-2xl" />
          <div className="flex w-full items-center gap-2">
            <span className="w-9 shrink-0" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <SongText q={current} big onNavigate={onClose} />
            </div>
            <Favourite q={current} size={20} />
          </div>
          <Seek className="w-full" />
          <Controls full big />
        </div>
      )}
      {tab === "queue" && (
      <>
      <div className="flex shrink-0 items-center justify-between gap-2 border-t border-line px-4 py-2.5">
        <p className="min-w-0 truncate text-xs text-muted">
          {queue.length} {queue.length === 1 ? "song" : "songs"}
          {player.source && <> · from {player.source}</>}
        </p>
        <span className="flex shrink-0 gap-3">
          {oneDrive && (
            <button type="button" onClick={() => setSaving(true)} className="text-xs text-muted hover:text-ink">
              Save as playlist
            </button>
          )}
          {index < queue.length - 1 && (
            <button type="button" onClick={player.clearUpcoming} className="text-xs text-muted hover:text-ink">
              Clear upcoming
            </button>
          )}
        </span>
      </div>
      <ol ref={list} className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        {queue.map((q, i) => {
          const here = i === index;
          return (
            <li
              key={q.key}
              aria-current={here ? "true" : undefined}
              draggable
              onDragStart={(e) => {
                setDragged(i);
                e.dataTransfer.effectAllowed = "move";
              }}
              onDragOver={(e) => {
                if (dragged === null) return;
                e.preventDefault();
                setOver(i);
              }}
              onDrop={(e) => {
                e.preventDefault();
                if (dragged !== null) player.move(dragged, i);
                setDragged(null);
                setOver(null);
              }}
              onDragEnd={() => {
                setDragged(null);
                setOver(null);
              }}
              className={`group flex items-center gap-2 rounded-lg py-1.5 pl-1 pr-1.5 ${here ? "bg-accent/10" : "hover:bg-ink/5"} ${i < index ? "opacity-55" : ""} ${over === i && dragged !== i ? "outline-2 outline-accent" : ""}`}
            >
              <GripVertical size={14} className="shrink-0 cursor-grab text-muted/60" aria-hidden="true" />
              <button type="button" onClick={() => player.jump(i)} className="flex min-w-0 flex-1 items-center gap-2.5 text-left" title={`Play ${q.song.title}`}>
                <Cover drive={q.drive} id={q.song.thumb ? q.song.id : null} kind="song" className="h-9 w-9" rounded="rounded-md" />
                <span className="min-w-0 flex-1">
                  <span className={`block truncate text-sm ${here ? "font-medium text-accent" : ""}`}>{q.song.title}</span>
                  <span className="block truncate text-xs text-muted">{artistNames(q.song) ?? q.song.album}</span>
                </span>
              </button>
              <Favourite q={q} size={14} quiet className={`${ICON_BUTTON} !h-7 !w-7`} />
              <span className="shrink-0 text-xs tabular-nums text-muted">{q.song.duration ? formatLength(q.song.duration) : ""}</span>
              <button
                type="button"
                onClick={() => player.remove(i)}
                aria-label={`Remove ${q.song.title} from the queue`}
                title="Remove from queue"
                className={`${ICON_BUTTON} !h-7 !w-7 mouse:opacity-0 mouse:group-hover:opacity-100 mouse:focus-visible:opacity-100`}
              >
                <X size={14} aria-hidden="true" />
              </button>
            </li>
          );
        })}
      </ol>
      </>
      )}
      {saving && drive && (
        <SaveAsPlaylist drive={drive} name={sourceName(player.source)} songs={queue.map((q) => q.song.id)} onClose={() => setSaving(false)} />
      )}
    </aside>
  );
}

/**
 * Along the foot of the window while something is queued: what's playing,
 * the controls, and the queue. Its height is shared as --player, for what
 * floats over the window's foot (the uploads panel) to sit above it, and as
 * --player-over on narrow screens, where it covers the page too.
 */
export function PlayerBar() {
  const player = usePlayer();
  const { current } = player;
  const [panel, setPanel] = useState<PanelTab | null>(null);
  const shown = current !== null;
  /** Opens the panel on this tab, or closes it when it already shows it. */
  const toggle = (tab: PanelTab) => setPanel((open) => (open === tab ? null : tab));

  useEffect(() => {
    const root = document.documentElement;
    if (shown) root.dataset.player = "";
    else delete root.dataset.player;
    return () => {
      delete root.dataset.player;
    };
  }, [shown]);
  useEffect(() => {
    if (!shown) setPanel(null);
  }, [shown]);

  if (!current) return null;
  return (
    <>
      <div className="fixed inset-x-0 bottom-0 z-40 h-[4.5rem] border-t border-line bg-shell lg:static lg:z-auto lg:shrink-0 lg:border-t-0">
        <MobileProgress />
        <div className="grid h-full grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,38rem)_minmax(0,1fr)] lg:px-4">
          <div className="flex min-w-0 items-center gap-3">
            <button type="button" onClick={() => setPanel("queue")} className="shrink-0 lg:pointer-events-none" aria-label="Show what's playing" tabIndex={-1}>
              <Cover drive={current.drive} id={current.song.thumb ? current.song.id : null} kind="song" className="h-12 w-12" rounded="rounded-md" />
            </button>
            <div className="min-w-0">
              <SongText q={current} />
              {player.error && (
                <p role="status" className="truncate text-xs text-danger" title={player.error}>
                  {player.error}
                </p>
              )}
            </div>
            <Favourite q={current} className={`${ICON_BUTTON} hidden shrink-0 sm:inline-flex`} />
          </div>
          <div className="flex items-center gap-1 lg:flex-col lg:gap-0.5">
            <span className="lg:hidden">
              <Controls />
            </span>
            <span className="hidden lg:block">
              <Controls full />
            </span>
            <Seek className="hidden w-full lg:flex" />
            <button
              type="button"
              onClick={() => setPanel((open) => (open ? null : "queue"))}
              aria-label="Queue"
              aria-expanded={panel !== null}
              title="Queue"
              className={`${ICON_BUTTON} lg:hidden ${panel ? "bg-ink/8 text-ink" : ""}`}
            >
              <ListMusic size={18} aria-hidden="true" />
            </button>
          </div>
          <div className="hidden items-center justify-end gap-1 lg:flex">
            <VolumeControl />
            <button
              type="button"
              onClick={() => toggle("lyrics")}
              aria-label="Lyrics"
              aria-expanded={panel === "lyrics"}
              title="Lyrics"
              className={`${ICON_BUTTON} ${panel === "lyrics" ? "bg-ink/8 text-ink" : ""}`}
            >
              <MicVocal size={17} aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={() => toggle("queue")}
              aria-label="Queue"
              aria-expanded={panel === "queue"}
              title="Queue"
              className={`${ICON_BUTTON} ${panel === "queue" ? "bg-ink/8 text-ink" : ""}`}
            >
              <ListMusic size={18} aria-hidden="true" />
            </button>
            <button type="button" onClick={player.stop} aria-label="Stop and clear the queue" title="Stop and clear the queue" className={ICON_BUTTON}>
              <X size={17} aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>
      {panel && <QueuePanel tab={panel} onTab={setPanel} onClose={() => setPanel(null)} />}
    </>
  );
}

/** On narrow screens, a thin line along the bar's top edge shows how far in the song is. */
function MobileProgress() {
  const { time, duration } = useClock();
  return (
    <div className="absolute inset-x-0 top-0 h-0.5 bg-ink/8 lg:hidden" aria-hidden="true">
      <div className="h-full bg-accent" style={{ width: `${duration > 0 ? (time / duration) * 100 : 0}%` }} />
    </div>
  );
}
