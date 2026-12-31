import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, Music, Plus } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api, type YourYear } from "../api";
import { Empty } from "../components/states";
import { Button, ErrorNote, ICON_BUTTON } from "../components/ui";
import { formatDuration } from "../format";
import { SaveAsPlaylist } from "./CollectionViews";
import { Cover } from "./Cover";
import { Figure, useTip } from "./HistoryViews";
import { artistNames, genreUrl, yearUrl } from "./links";
import { AlbumTile, ArtistTile, Grid, Heading, LibrarySkeleton, PlayButtons, plural } from "./pieces";
import { usePlayer } from "./player";
import { SongList } from "./SongList";

// Your year: a calendar year of listening, summed up (see backend/app/music/year.py).

const tz = () => -new Date().getTimezoneOffset();
const listens = (n: number) => plural(n, "listen");
const time = (seconds: number) => (seconds >= 60 ? formatDuration(seconds) : seconds > 0 ? "under a minute" : "nothing");
const monthName = (m: number, style: "long" | "short" = "long") => new Date(2000, m - 1, 1).toLocaleDateString(undefined, { month: style });
const dayName = (key: string) => {
  const [y, m, d] = key.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
};
const hourName = (h: number) => new Date(2000, 0, 1, h).toLocaleTimeString(undefined, { hour: "numeric" });
const WEEKDAYS = Array.from({ length: 7 }, (_, i) => new Date(2024, 0, 1 + i).toLocaleDateString(undefined, { weekday: "long" })); // 1 Jan 2024 is a Monday

/** One series of bars in the accent, with a tooltip per bar and the numbers as a table. */
function Bars({ title, bars, unit }: { title: string; bars: { key: string; label: string; tick: string; value: number; text: string }[]; unit: (v: number) => string }) {
  const tip = useTip();
  const max = Math.max(1, ...bars.map((b) => b.value));
  return (
    <figure className="mb-10">
      <figcaption className="mb-3 text-sm font-medium">{title}</figcaption>
      <div ref={tip.box} className="relative">
        <div className="relative flex h-40 items-end gap-[2px] border-b border-line" onMouseLeave={tip.hide}>
          {bars.map((b) => (
            <div
              key={b.key}
              role="img"
              aria-label={`${b.label}: ${b.text}`}
              className="flex h-full min-w-0 flex-1 items-end"
              onMouseEnter={(e) => tip.show(e.currentTarget.firstElementChild ?? e.currentTarget, `${b.label}: ${b.text}`)}
            >
              <span className={`block w-full rounded-t-[4px] bg-accent ${b.value ? "" : "opacity-0"}`} style={{ height: `${Math.max(b.value ? 1.5 : 0, (b.value / max) * 100)}%` }} />
            </div>
          ))}
        </div>
        <div className="mt-1.5 flex gap-[2px] text-[11px] text-muted" aria-hidden="true">
          {bars.map((b) => <span key={b.key} className="min-w-0 flex-1 truncate text-center">{b.tick}</span>)}
        </div>
        {tip.view}
      </div>
      <details className="mt-4 text-sm">
        <summary className="cursor-pointer text-muted hover:text-ink">Show as a table</summary>
        <table className="mt-2 w-full max-w-md text-left tabular-nums">
          <tbody>
            {bars.filter((b) => b.value).map((b) => (
              <tr key={b.key} className="border-t border-line"><td className="py-1">{b.label}</td><td className="py-1">{unit(b.value)}</td></tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0 rounded-xl border border-line bg-surface px-4 py-3">
      <p className="text-xs text-muted">{label}</p>
      <div className="mt-0.5 text-sm">{children}</div>
    </div>
  );
}

function Highlights({ drive, y }: { drive: string; y: YourYear }) {
  const peakHour = y.hours.indexOf(Math.max(...y.hours));
  const peakDay = y.weekdays.indexOf(Math.max(...y.weekdays));
  const topMonth = [...y.months].sort((a, b) => b.seconds - a.seconds || b.plays - a.plays)[0];
  return (
    <div className="mb-10 grid gap-3 @xl:grid-cols-2 @4xl:grid-cols-3">
      {y.first && (
        <Fact label="First song of the year">
          <span className="flex items-center gap-2.5">
            <Cover drive={drive} id={y.first.song.thumb ? y.first.song.id : null} kind="song" className="h-9 w-9" rounded="rounded-md" />
            <span className="min-w-0">
              <span className="block truncate font-medium">{y.first.song.title}</span>
              <span className="block truncate text-xs text-muted">
                {[artistNames(y.first.song), new Date(y.first.at * 1000).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })].filter(Boolean).join(" · ")}
              </span>
            </span>
          </span>
        </Fact>
      )}
      {y.streak && (
        <Fact label="Longest run of days in a row">
          <span className="font-medium">{plural(y.streak.days, "day")}</span>
          <span className="block text-xs text-muted">{y.streak.days > 1 ? `${dayName(y.streak.from)} to ${dayName(y.streak.to)}` : dayName(y.streak.from)}</span>
        </Fact>
      )}
      {y.busiest_day && (
        <Fact label="Busiest day">
          <span className="font-medium">{dayName(y.busiest_day.day)}</span>
          <span className="block text-xs text-muted">{listens(y.busiest_day.plays)}, {time(y.busiest_day.seconds)}</span>
        </Fact>
      )}
      {topMonth && (topMonth.seconds > 0 || topMonth.plays > 0) && (
        <Fact label="Month with the most music">
          <span className="font-medium">{monthName(topMonth.month)}</span>
          <span className="block text-xs text-muted">{time(topMonth.seconds)}, {listens(topMonth.plays)}</span>
        </Fact>
      )}
      {y.hours.some(Boolean) && (
        <Fact label="Listening most">
          <span className="font-medium">{WEEKDAYS[peakDay]}s, around {hourName(peakHour)}</span>
          <span className="block text-xs text-muted">{listens(y.weekdays[peakDay])} on {WEEKDAYS[peakDay]}s; {listens(y.hours[peakHour])} in that hour</span>
        </Fact>
      )}
    </div>
  );
}

/** /d/:drive/music/year/:year */
export function YearView({ drive, year }: { drive: string; year: number }) {
  const data = useQuery({ queryKey: ["music", drive, "year", year], queryFn: () => api.yourYear(drive, year, tz()), placeholderData: (prev) => prev });
  const [more, setMore] = useState(false);
  const [saving, setSaving] = useState(false);
  const player = usePlayer();
  const y = data.data;
  const years = y?.years ?? [];
  const nav = (to: number | undefined, label: string, Icon: typeof ChevronLeft) =>
    to === undefined ? (
      <span className={`${ICON_BUTTON} opacity-30`} aria-hidden="true"><Icon size={18} /></span>
    ) : (
      <Link to={yearUrl(drive, to)} aria-label={label} title={label} className={ICON_BUTTON}><Icon size={18} aria-hidden="true" /></Link>
    );
  const earlier = years.filter((x) => x < year).at(-1);
  const later = years.find((x) => x > year);
  const source = `stats Your ${year}`;
  const top = y?.top_songs ?? [];

  return (
    <>
      <div className="mb-8 flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-muted">Your year</p>
          <h1 className="mt-1 text-4xl font-semibold tracking-tight tabular-nums">{year}</h1>
        </div>
        <div className="flex items-center gap-1">
          {nav(earlier, `Your ${earlier}`, ChevronLeft)}
          {nav(later, `Your ${later}`, ChevronRight)}
        </div>
      </div>
      {!y ? (
        data.error ? <ErrorNote>{data.error.message}</ErrorNote> : <LibrarySkeleton of="songs" />
      ) : y.plays === 0 && y.seconds === 0 ? (
        <Empty title={`Nothing listened to in ${year}`} Icon={Music} />
      ) : (
        <>
          <div className="mb-8 grid grid-cols-2 gap-3 @xl:grid-cols-3 @4xl:grid-cols-5">
            <Figure value={y.plays.toLocaleString()} label={y.plays === 1 ? "listen" : "listens"} />
            <Figure value={y.seconds >= 60 ? formatDuration(y.seconds) : "0 min"} label="listened" />
            <Figure value={y.days.toLocaleString()} label={y.days === 1 ? "day with music" : "days with music"} />
            <Figure value={y.songs.toLocaleString()} label={`songs, ${y.new_songs.toLocaleString()} new to you`} />
            <Figure value={y.artists.toLocaleString()} label={`artists, ${y.new_artists.toLocaleString()} new to you`} />
          </div>
          <Highlights drive={drive} y={y} />
          <Bars
            title="Time listened per month"
            unit={time}
            bars={y.months.map((m) => ({ key: String(m.month), label: monthName(m.month), tick: monthName(m.month, "short"), value: m.seconds, text: `${time(m.seconds)}, ${listens(m.plays)}` }))}
          />
          <Bars
            title="Listens by hour of the day"
            unit={listens}
            bars={y.hours.map((n, h) => ({ key: String(h), label: hourName(h), tick: h % 6 === 0 ? hourName(h) : "", value: n, text: listens(n) }))}
          />

          {top.length > 0 && (
            <>
              <Heading action={top.length > 10 && <button type="button" className="text-sm text-muted hover:text-ink" onClick={() => setMore(!more)}>{more ? "Show fewer" : `Show ${top.length}`}</button>}>
                Top songs
              </Heading>
              <div className="mb-4 flex flex-wrap items-center gap-2">
                <PlayButtons drive={drive} source={source} songs={async () => top.map((x) => x.song)} />
                <Button onClick={() => setSaving(true)}>
                  <Plus size={15} aria-hidden="true" />
                  Save as playlist
                </Button>
              </div>
              <SongList drive={drive} songs={top.slice(0, more ? top.length : 10).map((x) => x.song)} source={source} aside={(_, i) => listens(top[i].plays)} />
            </>
          )}
          {y.top_artists.length > 0 && (
            <>
              <Heading>Top artists</Heading>
              <Grid>
                {y.top_artists.map((x) => (
                  <div key={x.artist.id} className="min-w-0 text-center">
                    <ArtistTile drive={drive} artist={x.artist} />
                    <p className="text-xs tabular-nums text-muted">{listens(x.plays)}</p>
                  </div>
                ))}
              </Grid>
            </>
          )}
          {y.top_albums.length > 0 && (
            <>
              <Heading>Top albums</Heading>
              <Grid>
                {y.top_albums.map((x) => (
                  <div key={x.album.id} className="min-w-0">
                    <AlbumTile drive={drive} album={x.album} />
                    <p className="text-xs tabular-nums text-muted">{listens(x.plays)}</p>
                  </div>
                ))}
              </Grid>
            </>
          )}
          {y.months.some((m) => m.song) && (
            <>
              <Heading>Each month's song</Heading>
              <ol className="-mx-2">
                {y.months.filter((m) => m.song).map((m, i, list) => (
                  <li key={m.month}>
                    <button
                      type="button"
                      onClick={() => player.play(drive, list.map((x) => x.song!), i, source)}
                      title={`Play ${m.song!.title}`}
                      className="flex h-14 w-full items-center gap-3 rounded-lg px-2 text-left hover:bg-ink/4"
                    >
                    <span className="w-24 shrink-0 text-sm text-muted">{monthName(m.month)}</span>
                    <Cover drive={drive} id={m.song!.thumb ? m.song!.id : null} kind="song" className="h-10 w-10" rounded="rounded-md" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm">{m.song!.title}</span>
                      <span className="block truncate text-xs text-muted">{artistNames(m.song!) ?? m.song!.album}</span>
                    </span>
                    <span className="shrink-0 text-sm tabular-nums text-muted">{listens(m.song_plays)}</span>
                    </button>
                  </li>
                ))}
              </ol>
            </>
          )}
          {y.discoveries.length > 0 && (
            <>
              <Heading>New to you</Heading>
              <p className="-mt-2 mb-3 text-sm text-muted">Songs first heard in {year}, the ones listened to most.</p>
              <SongList drive={drive} songs={y.discoveries.map((x) => x.song)} source={source} aside={(_, i) => listens(y.discoveries[i].plays)} />
            </>
          )}
          {y.top_genres.length > 0 && (
            <>
              <Heading>Top genres</Heading>
              <ol className="-mx-2">
                {y.top_genres.map((x, i) => (
                  <li key={x.genre.name}>
                    <Link to={genreUrl(drive, x.genre.name)} className="flex h-11 items-center gap-3 rounded-lg px-2 hover:bg-ink/4">
                      <span className="w-7 text-center text-sm tabular-nums text-muted">{i + 1}</span>
                      <span className="min-w-0 flex-1 truncate text-sm">{x.genre.name}</span>
                      <span className="text-sm tabular-nums text-muted">{listens(x.plays)}</span>
                    </Link>
                  </li>
                ))}
              </ol>
            </>
          )}
          {saving && <SaveAsPlaylist drive={drive} name={`Your ${year}`} songs={top.map((x) => x.song.id)} onClose={() => setSaving(false)} />}
        </>
      )}
    </>
  );
}
