import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { ListEnd, ListStart, Music, Trash2, X } from "lucide-react";
import { useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api, type ListenDay, type Play as PlayRow, type Song } from "../api";
import { Menu, MenuDivider, MenuItem } from "../components/menu";
import { OrderMenu } from "../components/SortMenu";
import { Empty } from "../components/states";
import { ErrorNote, Segmented } from "../components/ui";
import { formatDuration } from "../format";
import { Cover } from "./Cover";
import { artistNames, genreUrl, yearUrl } from "./links";
import { AlbumTile, ArtistTile, Grid, Heading, LibrarySkeleton, More, plural } from "./pieces";
import { usePlayer } from "./player";
import { SongList } from "./SongList";

// The listening history (every listen, by day, with a year's calendar) and
// the stats made from it (what was played most, and how long, per day).
// Days are the listener's own: the server is told this browser's offset.

const DAY = 86_400_000;
const tz = () => -new Date().getTimezoneOffset();

/** "2026-03-04" for a local date. */
function dayKey(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
function fromKey(key: string): Date {
  const [y, m, d] = key.split("-").map(Number);
  return new Date(y, m - 1, d);
}
function startOfDay(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}
const addDays = (d: Date, n: number) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
const unix = (d: Date) => Math.floor(d.getTime() / 1000);

function dayLabel(key: string): string {
  const today = dayKey(new Date());
  if (key === today) return "Today";
  if (key === dayKey(addDays(new Date(), -1))) return "Yesterday";
  const d = fromKey(key);
  const thisYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long", year: thisYear ? undefined : "numeric" });
}

const hours = (seconds: number) => (seconds >= 60 ? formatDuration(seconds) : seconds > 0 ? "under a minute" : "nothing");

/** A small label that follows the hovered mark inside a `relative` box. */
type Tip = { x: number; y: number; text: ReactNode } | null;
export function useTip() {
  const box = useRef<HTMLDivElement>(null);
  const [tip, setTip] = useState<Tip>(null);
  const show = (el: Element, text: ReactNode) => {
    const outer = box.current?.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    if (outer) setTip({ x: r.left + r.width / 2 - outer.left, y: r.top - outer.top, text });
  };
  const view = tip && (
    <div
      role="tooltip"
      className="pointer-events-none absolute z-10 -translate-x-1/2 -translate-y-full whitespace-nowrap rounded-md border border-line bg-surface px-2 py-1 text-xs shadow-md"
      style={{ left: tip.x, top: tip.y - 6 }}
    >
      {tip.text}
    </div>
  );
  return { box, show, hide: () => setTip(null), view };
}

// --- the year's calendar --------------------------------------------------------------

const WEEKS = 53;
/** Steps of the one hue, lightest to darkest, by share of the busiest day. */
const SHADES = ["bg-accent/25", "bg-accent/45", "bg-accent/70", "bg-accent"];
const shade = (plays: number, max: number) =>
  plays <= 0 ? "bg-ink/6" : SHADES[Math.min(SHADES.length - 1, Math.floor((plays / Math.max(1, max)) * SHADES.length))];

/** A year of days, a column per week, shaded by listens; choosing a day shows only it. */
function Calendar({ drive, selected, onSelect }: { drive: string; selected: string | null; onSelect: (day: string | null) => void }) {
  const today = startOfDay(new Date());
  // Weeks start on Monday; the last column is this week.
  const first = addDays(today, -((today.getDay() + 6) % 7) - (WEEKS - 1) * 7);
  const days = useQuery({
    queryKey: ["music", drive, "days", "calendar", dayKey(first)],
    queryFn: () => api.listenDays(drive, { since: unix(first), tz: tz() }),
  });
  const byDay = useMemo(() => new Map((days.data?.days ?? []).map((d) => [d.day, d])), [days.data]);
  const max = Math.max(0, ...[...byDay.values()].map((d) => d.plays));
  const total = [...byDay.values()].reduce((n, d) => n + d.plays, 0);
  const tip = useTip();

  const columns: Date[][] = [];
  for (let w = 0; w < WEEKS; w += 1) columns.push(Array.from({ length: 7 }, (_, i) => addDays(first, w * 7 + i)));

  return (
    <section className="mb-8">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm text-muted">{days.data ? `${plural(total, "listen")} in the last year` : " "}</p>
        <div className="flex items-center gap-1.5 text-xs text-muted" aria-hidden="true">
          Less
          {["bg-ink/6", ...SHADES].map((c) => <span key={c} className={`h-[11px] w-[11px] rounded-[2px] ${c}`} />)}
          More
        </div>
      </div>
      <div ref={tip.box} className="relative">
        <div className="no-scrollbar flex gap-[3px] overflow-x-auto pb-1" onMouseLeave={tip.hide}>
          {columns.map((week) => (
            <div key={dayKey(week[0])} className="flex shrink-0 flex-col gap-[3px]">
              {week.map((d) => {
                const key = dayKey(d);
                if (d > today) return <span key={key} className="h-[11px] w-[11px]" />;
                const info = byDay.get(key);
                const plays = info?.plays ?? 0;
                const label = `${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" })}: ${plural(plays, "listen")}${info?.seconds ? `, ${hours(info.seconds)}` : ""}`;
                return (
                  <button
                    key={key}
                    type="button"
                    aria-label={label}
                    aria-pressed={selected === key}
                    onClick={() => onSelect(selected === key ? null : key)}
                    onMouseEnter={(e) => tip.show(e.currentTarget, label)}
                    onFocus={(e) => tip.show(e.currentTarget, label)}
                    onBlur={tip.hide}
                    className={`h-[11px] w-[11px] rounded-[2px] ${shade(plays, max)} ${selected === key ? "outline-2 outline-offset-1 outline-ink" : ""}`}
                  />
                );
              })}
            </div>
          ))}
        </div>
        {tip.view}
      </div>
    </section>
  );
}

// --- history ------------------------------------------------------------------------

const isSong = (song: PlayRow["song"]): song is Song => !!song && !("missing" in song);

function PlayMenu({ drive, play, onRemove }: { drive: string; play: PlayRow; onRemove: () => void }) {
  const player = usePlayer();
  const song = play.song;
  return (
    <Menu label="More for this listen" width="w-60">
      {(close) => {
        const pick = (action: () => void) => () => {
          close();
          action();
        };
        return (
          <>
            {isSong(song) && (
              <>
                <MenuItem onSelect={pick(() => player.playNext(drive, [song]))}>
                  <ListStart size={16} />
                  Play next
                </MenuItem>
                <MenuItem onSelect={pick(() => player.addToQueue(drive, [song]))}>
                  <ListEnd size={16} />
                  Add to queue
                </MenuItem>
                <MenuDivider />
              </>
            )}
            <MenuItem onSelect={pick(onRemove)}>
              <Trash2 size={16} />
              Remove from history
            </MenuItem>
          </>
        );
      }}
    </Menu>
  );
}

/** Every listen, newest first (or oldest), under a heading per day. */
export function HistoryView({ drive }: { drive: string }) {
  const player = usePlayer();
  const queryClient = useQueryClient();
  const [order, setOrder] = useState<"newest" | "oldest">("newest");
  const [day, setDay] = useState<string | null>(null);
  const range = day ? { since: unix(fromKey(day)), until: unix(addDays(fromKey(day), 1)) } : {};
  const history = useInfiniteQuery({
    queryKey: ["music", drive, "history", order, day],
    queryFn: ({ pageParam }) => api.history(drive, { ...range, order, after: pageParam ?? undefined, limit: 200 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next,
  });
  const plays = history.data?.pages.flatMap((p) => p.plays) ?? [];
  const songs = plays.map((p) => p.song).filter(isSong);

  const groups: { day: string; plays: PlayRow[] }[] = [];
  for (const p of plays) {
    const key = dayKey(new Date(p.started_at * 1000));
    if (groups.at(-1)?.day !== key) groups.push({ day: key, plays: [] });
    groups.at(-1)!.plays.push(p);
  }

  const remove = async (play: PlayRow) => {
    await api.removePlay(drive, play.id, tz()).catch(() => undefined);
    void queryClient.invalidateQueries({
      predicate: (q) => q.queryKey[0] === "music" && q.queryKey[1] === drive && ["history", "days", "stats", "songs"].includes(String(q.queryKey[2])),
    });
  };

  return (
    <>
      <Calendar drive={drive} selected={day} onSelect={setDay} />
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        {day ? (
          <button type="button" onClick={() => setDay(null)} className="inline-flex items-center gap-1.5 rounded-full border border-line px-3 py-1 text-sm hover:bg-ink/5">
            {dayLabel(day)}
            <X size={14} aria-label="Show every day" />
          </button>
        ) : (
          <span />
        )}
        <OrderMenu value={order} onChange={setOrder} options={[["newest", "Newest first"], ["oldest", "Oldest first"]]} />
      </div>
      {history.isPending && <LibrarySkeleton of="songs" />}
      <ErrorNote>{history.error?.message}</ErrorNote>
      {history.data && plays.length === 0 && (
        <Empty title={day ? "Nothing was listened to that day" : "Nothing listened to yet"} Icon={Music}>{!day && "A song counts once enough of it has been heard: 40 seconds or 40 % unless the library settings say otherwise."}</Empty>
      )}
      {groups.map((g) => (
        <section key={g.day}>
          <h2 className="mb-1 mt-6 text-sm font-medium text-muted first:mt-0">{dayLabel(g.day)}</h2>
          <ol className="-mx-2">
            {g.plays.map((p) => {
              const song = p.song;
              const playable = isSong(song);
              const time = new Date(p.started_at * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
              const body = (
                <>
                  <span className="w-16 shrink-0 text-xs tabular-nums text-muted">{time}</span>
                  <Cover drive={drive} id={playable && song.thumb ? song.id : null} kind="song" className="h-10 w-10" rounded="rounded-md" />
                  <span className="min-w-0 flex-1">
                    <span className={`block truncate text-sm ${song ? "" : "italic text-muted"}`}>{song ? song.title : "A deleted song"}</span>
                    <span className="block truncate text-xs text-muted">
                      {playable
                        ? [artistNames(song) ?? "Unknown artist", song.album].join(" · ")
                        : song?.path
                          ? `From Namida, not matched to a song here${song.artist ? ` · ${song.artist}` : ""}`
                          : song ? "No longer in the library" :" "}
                    </span>
                  </span>
                </>
              );
              return (
                <li key={p.id} className="group flex h-14 items-center gap-3 rounded-lg px-2 hover:bg-ink/4">
                  {playable ? (
                    <button
                      type="button"
                      onClick={() => player.play(drive, songs, songs.indexOf(song), "history")}
                      title={`Play ${song.title}`}
                      className="flex min-w-0 flex-1 items-center gap-3 text-left"
                    >
                      {body}
                    </button>
                  ) : (
                    <div className="flex min-w-0 flex-1 items-center gap-3">{body}</div>
                  )}
                  <PlayMenu drive={drive} play={p} onRemove={() => void remove(p)} />
                </li>
              );
            })}
          </ol>
        </section>
      ))}
      <More hasMore={!!history.hasNextPage} loading={history.isFetchingNextPage} onMore={() => void history.fetchNextPage()} />
    </>
  );
}

// --- stats ----------------------------------------------------------------------------

type Range = "7" | "30" | "365" | "all" | "custom";
const RANGES: { value: Range; label: string }[] = [
  { value: "7", label: "7 days" },
  { value: "30", label: "30 days" },
  { value: "365", label: "Year" },
  { value: "all", label: "All time" },
  { value: "custom", label: "Custom" },
];

/** Listening time per day, or per month over long ranges; one series, so no legend. */
function TimeChart({ days, from, to }: { days: ListenDay[]; from: Date; to: Date }) {
  const tip = useTip();
  const byDay = new Map(days.map((d) => [d.day, d]));
  const span = Math.round((to.getTime() - from.getTime()) / DAY);
  const monthly = span > 92;
  const bars: { key: string; label: string; seconds: number; plays: number }[] = [];
  if (monthly) {
    for (let m = new Date(from.getFullYear(), from.getMonth(), 1); m < to; m = new Date(m.getFullYear(), m.getMonth() + 1, 1)) {
      const prefix = dayKey(m).slice(0, 7);
      const inMonth = days.filter((d) => d.day.startsWith(prefix));
      bars.push({
        key: prefix,
        label: m.toLocaleDateString(undefined, { month: "long", year: "numeric" }),
        seconds: inMonth.reduce((n, d) => n + d.seconds, 0),
        plays: inMonth.reduce((n, d) => n + d.plays, 0),
      });
    }
  } else {
    for (let d = from; d < to; d = addDays(d, 1)) {
      const key = dayKey(d);
      const info = byDay.get(key);
      bars.push({ key, label: d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" }), seconds: info?.seconds ?? 0, plays: info?.plays ?? 0 });
    }
  }
  const maxMinutes = Math.max(1, ...bars.map((b) => b.seconds / 60));
  // Gridlines at round minutes or hours.
  const step = [5, 10, 15, 30, 60, 120, 180, 300, 600, 1200, 3000, 6000].find((s) => maxMinutes / s <= 4) ?? 12000;
  const top = Math.ceil(maxMinutes / step) * step;
  const ticks = Array.from({ length: Math.round(top / step) + 1 }, (_, i) => i * step);
  const tickLabel = (m: number) => (m === 0 ? "0" : m % 60 === 0 ? `${m / 60} h` : `${m} min`);
  // Days: the ends and a few between. Months: every one while they fit, with the year where it changes.
  const edge = (i: number) =>
    monthly ? bars.length <= 14 || i % Math.ceil(bars.length / 12) === 0
      : i === 0 || i === bars.length - 1 || (bars.length > 14 && i % Math.ceil(bars.length / 6) === 0);
  const tickText = (key: string, i: number) => {
    if (!monthly) return fromKey(key).toLocaleDateString(undefined, { day: "numeric", month: "short" });
    const d = fromKey(`${key}-01`);
    return d.toLocaleDateString(undefined, i === 0 || d.getMonth() === 0 ? { month: "short", year: "numeric" } : { month: "short" });
  };

  return (
    <figure className="mb-10">
      <figcaption className="mb-3 text-sm font-medium">Time listened {monthly ? "per month" : "per day"}</figcaption>
      <div ref={tip.box} className="relative">
        <div className="flex h-44 gap-3">
          <div className="relative w-12 shrink-0 text-right text-[11px] tabular-nums text-muted" aria-hidden="true">
            {ticks.map((t) => (
              <span key={t} className="absolute right-0" style={{ bottom: `${(t / top) * 100}%`, transform: "translateY(50%)" }}>{tickLabel(t)}</span>
            ))}
          </div>
          <div className="relative min-w-0 flex-1" onMouseLeave={tip.hide}>
            {ticks.map((t) => (
              <span key={t} className="absolute inset-x-0 border-t border-line" style={{ bottom: `${(t / top) * 100}%` }} aria-hidden="true" />
            ))}
            <div className="absolute inset-0 flex items-end gap-[2px]">
              {bars.map((b) => {
                const label = `${b.label}: ${hours(b.seconds)}, ${plural(b.plays, "listen")}`;
                return (
                  <div
                    key={b.key}
                    className="flex h-full min-w-0 flex-1 items-end"
                    onMouseEnter={(e) => tip.show(e.currentTarget.firstElementChild ?? e.currentTarget, label)}
                    aria-label={label}
                    role="img"
                  >
                    <span
                      className={`block w-full rounded-t-[4px] bg-accent ${b.seconds ? "" : "opacity-0"}`}
                      style={{ height: `${Math.max(b.seconds ? 1.5 : 0, (b.seconds / 60 / top) * 100)}%` }}
                    />
                  </div>
                );
              })}
            </div>
          </div>
        </div>
        <div className="ml-15 mt-1.5 flex gap-[2px] text-[11px] text-muted" aria-hidden="true">
          {bars.map((b, i) => (
            <span key={b.key} className="relative min-w-0 flex-1">
              {edge(i) && (
                <span className="absolute left-1/2 -translate-x-1/2 whitespace-nowrap">
                  {tickText(b.key, i)}
                </span>
              )}
            </span>
          ))}
        </div>
        {tip.view}
      </div>
      <details className="mt-7 text-sm">
        <summary className="cursor-pointer text-muted hover:text-ink">Show as a table</summary>
        <table className="mt-2 w-full max-w-md text-left tabular-nums">
          <thead className="text-xs text-muted">
            <tr><th className="py-1 font-normal">{monthly ? "Month" : "Day"}</th><th className="py-1 font-normal">Listens</th><th className="py-1 font-normal">Time</th></tr>
          </thead>
          <tbody>
            {bars.filter((b) => b.seconds || b.plays).map((b) => (
              <tr key={b.key} className="border-t border-line"><td className="py-1">{b.label}</td><td className="py-1">{b.plays}</td><td className="py-1">{hours(b.seconds)}</td></tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}

export function Figure({ value, label }: { value: string; label: string }) {
  return (
    <div className="min-w-0 rounded-xl border border-line bg-surface px-4 py-3">
      <p className="truncate text-2xl font-semibold tracking-tight tabular-nums">{value}</p>
      <p className="text-xs text-muted">{label}</p>
    </div>
  );
}

const listens = (n: number) => plural(n, "listen");

/** What was listened to most, and how long, over a range of days. */
export function StatsView({ drive }: { drive: string }) {
  const [range, setRange] = useState<Range>("30");
  const today = startOfDay(new Date());
  const [custom, setCustom] = useState({ from: dayKey(addDays(today, -29)), to: dayKey(today) });
  const [more, setMore] = useState(false);

  let from: Date | null, to: Date;
  if (range === "custom") {
    from = fromKey(custom.from);
    to = addDays(fromKey(custom.to), 1);
  } else {
    from = range === "all" ? null : addDays(today, 1 - Number(range));
    to = addDays(today, 1);
  }
  const stats = useQuery({
    queryKey: ["music", drive, "stats", from && dayKey(from), dayKey(to)],
    queryFn: () => api.musicStats(drive, { since: from ? unix(from) : undefined, until: unix(to), tz: tz(), limit: 50 }),
    placeholderData: (prev) => prev,
  });
  const data = stats.data;
  // All time starts at the first day anything was heard.
  const chartFrom = from ?? (data?.days.length ? fromKey(data.days[0].day) : today);
  const shown = more ? 50 : 10;
  const activeDays = data?.days.filter((d) => d.plays || d.seconds).length ?? 0;

  return (
    <>
      <div className="mb-6 flex flex-wrap items-center gap-3">
        <Segmented label="Range" value={range} onChange={setRange} options={RANGES} />
        <Link to={yearUrl(drive, today.getFullYear())} className="ml-auto text-sm font-medium text-accent hover:underline">
          Your {today.getFullYear()} →
        </Link>
        {range === "custom" && (
          <span className="flex items-center gap-2 text-sm">
            <input type="date" aria-label="From" value={custom.from} max={custom.to} onChange={(e) => e.target.value && setCustom((c) => ({ ...c, from: e.target.value }))} className="h-8 rounded-lg border border-line bg-surface px-2" />
            <span className="text-muted">to</span>
            <input type="date" aria-label="To" value={custom.to} min={custom.from} onChange={(e) => e.target.value && setCustom((c) => ({ ...c, to: e.target.value }))} className="h-8 rounded-lg border border-line bg-surface px-2" />
          </span>
        )}
      </div>
      {!data ? (
        stats.error ? <ErrorNote>{stats.error.message}</ErrorNote> : <LibrarySkeleton of="songs" />
      ) : data.plays === 0 && data.seconds === 0 ? (
        <Empty title={`Nothing listened to ${range === "all" ? "yet" : "in this time"}`} Icon={Music} />
      ) : (
        <>
          <div className="mb-8 grid grid-cols-3 gap-3">
            <Figure value={data.plays.toLocaleString()} label={data.plays === 1 ? "listen" : "listens"} />
            <Figure value={data.seconds >= 60 ? formatDuration(data.seconds) : "0 min"} label="listened" />
            <Figure value={activeDays.toLocaleString()} label={activeDays === 1 ? "day with music" : "days with music"} />
          </div>
          <TimeChart days={data.days} from={chartFrom} to={to} />

          {data.songs.length > 0 && (
            <>
              <Heading action={data.songs.length > 10 && <button type="button" className="text-sm text-muted hover:text-ink" onClick={() => setMore(!more)}>{more ? "Show fewer" : "Show more"}</button>}>
                Top songs
              </Heading>
              <SongList
                drive={drive}
                songs={data.songs.slice(0, shown).map((x) => x.song)}
                source="stats"
                aside={(_, i) => listens(data.songs[i].plays)}
              />
            </>
          )}
          {data.albums.length > 0 && (
            <>
              <Heading>Top albums</Heading>
              <Grid>
                {data.albums.slice(0, shown).map((x) => (
                  <div key={x.album.id} className="min-w-0">
                    <AlbumTile drive={drive} album={x.album} />
                    <p className="text-xs tabular-nums text-muted">{listens(x.plays)}</p>
                  </div>
                ))}
              </Grid>
            </>
          )}
          {data.artists.length > 0 && (
            <>
              <Heading>Top artists</Heading>
              <Grid>
                {data.artists.slice(0, shown).map((x) => (
                  <div key={x.artist.id} className="min-w-0 text-center">
                    <ArtistTile drive={drive} artist={x.artist} />
                    <p className="text-xs tabular-nums text-muted">{listens(x.plays)}</p>
                  </div>
                ))}
              </Grid>
            </>
          )}
          {data.genres.length > 0 && (
            <>
              <Heading>Top genres</Heading>
              <ol className="-mx-2">
                {data.genres.slice(0, shown).map((x, i) => (
                  <li key={x.genre.name}>
                    <Link to={genreUrl(drive, x.genre.name)} className="flex h-11 items-center gap-3 rounded-lg px-2 hover:bg-ink/4">
                      <span className="w-7 text-center text-sm tabular-nums text-muted">{i + 1}</span>
                      <span className="min-w-0 flex-1 truncate text-sm">{x.genre.name}</span>
                      <span className="text-sm tabular-nums text-muted">{listens(x.plays)}</span>
                      <span className="w-20 text-right text-sm tabular-nums text-muted">{hours(x.seconds)}</span>
                    </Link>
                  </li>
                ))}
              </ol>
            </>
          )}
        </>
      )}
    </>
  );
}
