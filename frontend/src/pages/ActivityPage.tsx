import { useQuery } from "@tanstack/react-query";
import { Activity as ActivityIcon, ArrowDown, ArrowUp, Copy, Pause, Play } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";

import { api, type DebugActivity, type DebugTransfer, type Traffic } from "../api";
import { PageHeader, Trail } from "../components/pageBars";
import { Main, Page, Topbar } from "../components/shell";
import { Empty, RowsSkeleton } from "../components/states";
import { Button, ErrorNote, Segmented } from "../components/ui";
import { formatElapsed, useDebug } from "../debug";
import { formatDateTime, formatSize } from "../format";

const POLL_MS = 1000;

/** For testing: what the server is doing right now. Every message being sent
 * to or read from Telegram, the last ones that finished, the retries Telegram
 * asked for, uploads in progress, what waits to be sent, the caches, the
 * database snapshot and how late the event loop runs. TGDRIVE_DEBUG only. */
export default function ActivityPage() {
  const debug = useDebug();
  const [paused, setPaused] = useState(false);
  const query = useQuery({
    queryKey: ["debug-activity"],
    queryFn: api.debugActivity,
    enabled: debug,
    refetchInterval: paused ? false : POLL_MS,
    staleTime: 0,
  });
  const rates = useRates(query.data);
  const d = query.data;

  return (
    <Page>
      <Topbar>
        <Trail steps={[{ name: "All drives", to: "/" }, { name: "Server activity" }]} />
      </Topbar>
      <Main className="text-[13px]">
        <PageHeader
          title="Server activity"
          actions={
            debug && (
              <>
                {d && <CopyJson data={d} />}
                <Button size="sm" onClick={() => setPaused((p) => !p)}>
                  {paused ? <Play size={14} aria-hidden="true" /> : <Pause size={14} aria-hidden="true" />}
                  {paused ? "Resume" : "Pause"}
                </Button>
              </>
            )
          }
        >
          <span className="truncate">{!debug ? "Off" : paused ? "Paused" : "What the server is doing now, every second"}</span>
        </PageHeader>
        <div className="mt-5">
          {!debug ? (
            <Empty title="Server activity is off" Icon={ActivityIcon}>Start the server with TGDRIVE_DEBUG=true.</Empty>
          ) : query.error ? (
            <ErrorNote>{query.error.message}</ErrorNote>
          ) : !d ? (
            <RowsSkeleton />
          ) : (
            <Activity d={d} rates={rates} />
          )}
        </div>
      </Main>
    </Page>
  );
}

/** Bytes per second up and down, from the change in the totals since the last poll. */
function useRates(d: DebugActivity | undefined): { up: number; down: number } | null {
  const last = useRef<{ at: number; total: Traffic; rates: { up: number; down: number } | null } | null>(null);
  if (!d) return null;
  const prev = last.current;
  if (prev && prev.at === d.now) return prev.rates;
  let rates: { up: number; down: number } | null = null;
  if (prev && d.now > prev.at && d.total.up >= prev.total.up) {
    const dt = d.now - prev.at;
    rates = { up: (d.total.up - prev.total.up) / dt, down: (d.total.down - prev.total.down) / dt };
  }
  last.current = { at: d.now, total: d.total, rates };
  return rates;
}

function Activity({ d, rates }: { d: DebugActivity; rates: { up: number; down: number } | null }) {
  const s = d.storage;
  const name = (id: string | undefined | null) => nodeName(d, id);
  const snap = s.snapshot;
  const vectors = s.vectors;

  return (
    <>
      <div className="grid grid-cols-2 gap-3 @2xl:grid-cols-4">
        <Tile label="From Telegram now" value={rates ? `${formatSize(rates.down)}/s` : "…"}
          note={`${formatSize(d.total.down)} in ${d.total.requests.toLocaleString()} requests`} />
        <Tile label="To Telegram now" value={rates ? `${formatSize(rates.up)}/s` : "…"}
          note={`${formatSize(d.total.up)} in ${d.total.sent.toLocaleString()} messages`} />
        <Tile label="Event loop late by" value={d.loop ? ms(d.loop.now) : "—"}
          warn={!!d.loop && d.loop.worst_minute > 0.25}
          note={d.loop ? `worst ${ms(d.loop.worst_minute)} this minute, ${ms(d.loop.worst_ever)} ever` : "not measured"}>
          {d.loop && <Spark values={d.loop.history} />}
        </Tile>
        <Tile label="Telegram failures" value={d.failed.toLocaleString()} warn={d.failed > 0}
          note={`up ${formatElapsed(d.now - d.started)} · ${d.waits.length} recent retries`} />
      </div>

      <Section title="Telegram right now" aside={telegramText(d)}>
        <Transfers rows={d.active} name={name} live empty="Nothing is being sent or read." />
      </Section>

      {d.waits.length > 0 && (
        <Section title="Retries Telegram asked for" aside="newest first">
          <Table head={["When", "Why", "Error", "Waited", "Attempt", "Of"]}>
            {d.waits.map((w, i) => (
              <tr key={i}>
                <Td>{ago(d.now - w.at)}</Td>
                <Td>{w.reason.replace("_", " ")}</Td>
                <Td mono>{w.error || "—"}</Td>
                <Td>{w.seconds.toFixed(1)} s</Td>
                <Td>{w.attempt} of {w.attempts}</Td>
                <Td>{w.what ? describe(w.what, name) : "a read or other call"}</Td>
              </tr>
            ))}
          </Table>
        </Section>
      )}

      <Section title="Uploads in progress on the server" aside={lineText(d.jobs.line)}>
        {s.uploads.length === 0 ? (
          <p className="text-muted">None.</p>
        ) : (
          <Table head={["File", "Stored", "Chunk", "Doing", "Idle"]}>
            {s.uploads.map((u) => (
              <tr key={u.id}>
                <Td>{name(u.id)}</Td>
                <Td><Bar part={u.stored} whole={u.size} /> {formatSize(u.stored)} of {formatSize(u.size)}</Td>
                <Td>
                  {Math.min(u.chunk + 1, u.chunks)} of {u.chunks}
                  {u.ahead > 0 && <span className="text-muted"> · {u.ahead} stored past a gap</span>}
                </Td>
                <Td>
                  {u.phase}
                  {u.wait && ` (${u.wait.reason.replace("_", " ")}, retry in ${u.wait.retry_in.toFixed(0)} s, ${u.wait.attempt}/${u.wait.attempts})`}
                </Td>
                <Td>{u.idle < 2 ? "—" : formatElapsed(u.idle)}</Td>
              </tr>
            ))}
          </Table>
        )}
      </Section>

      <Section title="Waiting and background work">
        <Pairs rows={[
          ["Small files waiting", `${s.pack.files} (${formatSize(s.pack.bytes)} of a ${formatSize(s.pack.limit)} pack)${s.pack.sending ? `, ${s.pack.sending} being sent` : ""}`],
          ["Thumbnails waiting", s.thumb_cache.waiting],
          ["Chunks being fetched", s.fetching],
          ["Song being cached", s.caching_file ? name(s.caching_file) : null],
          ["Background tasks", s.background],
          ["Rewrites queued", s.reformat_queued],
          ["Messages to delete", `${s.retired} (after the next snapshot)`],
          ["Link downloads", counts(d.jobs.imports)],
          ["Torrents", counts(d.jobs.torrents)],
          ["Server previews", d.jobs.sheets
            ? `${counts(d.jobs.sheets.states)}${d.jobs.sheets.current ? ` · now ${name(d.jobs.sheets.current.node)} ${Math.round(d.jobs.sheets.current.progress * 100)}%` : ""}`
            : "ffmpeg off"],
        ]} />
      </Section>

      <Section title="Caches">
        <Pairs rows={[
          ["Chunks in memory", <Use key="m" used={s.memory_cache.bytes} limit={s.memory_cache.limit}
            text={`${s.memory_cache.chunks} chunks, ${s.memory_cache.heads} starts (${formatSize(s.memory_cache.head_bytes)})`} />],
          ["Songs on disk", s.disk_cache
            ? <Use key="d" used={s.disk_cache.bytes} limit={s.disk_cache.limit} text={`${s.disk_cache.chunks} chunks`} />
            : "off"],
          ["Thumbnails on disk", <Use key="t" used={s.thumb_cache.bytes} limit={s.thumb_cache.limit} />],
          ["Chunk size", `${formatSize(s.chunk_size)} (a message holds at most ${formatSize(s.max_blob)})`],
        ]} />
      </Section>

      <Section title="Database snapshot">
        <Pairs rows={[
          ["Last stored", snap ? `${ago(d.now - snap.at)} (${formatDateTime(new Date(snap.at * 1000))})` : "not since the server started"],
          ["Size", snap
            ? `${formatSize(snap.bytes)} from ${formatSize(snap.raw)} uncompressed, in ${snap.parts === 1 ? "one message" : `${snap.parts} parts and a manifest`}`
            : null],
          ["Took", snap ? `${snap.pack_seconds.toFixed(2)} s to pack (off the event loop), ${snap.send_seconds.toFixed(1)} s to send` : null],
          ["Changes not in it", s.unsaved],
          ["Next one", d.backup.due_in === null ? "nothing to save" : d.backup.held ? "held while a big upload goes on" : `in ${formatElapsed(d.backup.due_in)}`],
          ["Last failure", d.backup.error ? <span key="e" className="text-danger">{ago(d.now - d.backup.error.at)}: {d.backup.error.why}</span> : null],
          ["Another server's snapshot", s.conflict],
        ]} />
      </Section>

      <Section title="Photo search backup">
        <Pairs rows={[
          ["Last stored", vectors ? `${ago(d.now - vectors.at)} (${formatDateTime(new Date(vectors.at * 1000))})` : "never"],
          ["Size", vectors ? `${formatSize(vectors.bytes)} in ${vectors.parts === 1 ? "one message" : `${vectors.parts} messages`}` : null],
          ["Next one", d.vector_backup.due_in === null ? "nothing to save" : d.vector_backup.held ? "held while a big upload goes on" : `in ${formatElapsed(d.vector_backup.due_in)}`],
          ["Last failure", d.vector_backup.error ? <span key="e" className="text-danger">{ago(d.now - d.vector_backup.error.at)}: {d.vector_backup.error.why}</span> : null],
        ]} />
      </Section>

      <Recent d={d} name={name} />
    </>
  );
}

type Filter = "all" | "send" | "read" | "failed";

function Recent({ d, name }: { d: DebugActivity; name: (id: string | undefined | null) => string }) {
  const [filter, setFilter] = useState<Filter>("all");
  const rows = d.recent.filter((t) =>
    filter === "all" ? true : filter === "failed" ? !!t.error && t.error !== "stopped" : t.op === filter);
  return (
    <Section
      title="Recently finished"
      aside={
        <Segmented<Filter>
          label="Show"
          value={filter}
          onChange={setFilter}
          options={[
            { value: "all", label: "All" },
            { value: "send", label: "Sent" },
            { value: "read", label: "Read" },
            { value: "failed", label: "Failed" },
          ]}
        />
      }
    >
      <Transfers rows={rows} name={name} empty="None yet." now={d.now} />
    </Section>
  );
}

function Transfers({ rows, name, live, empty, now }: {
  rows: DebugTransfer[];
  name: (id: string | undefined | null) => string;
  live?: boolean;
  empty: string;
  now?: number;
}) {
  if (rows.length === 0) return <p className="text-muted">{empty}</p>;
  return (
    <Table head={["", "What", "Message", live ? "Progress" : "Size", "Speed", live ? "For" : "Ended"]}>
      {rows.map((t) => (
        <tr key={t.id} className={t.error && t.error !== "stopped" ? "text-danger" : undefined}>
          <Td>
            {t.op === "send"
              ? <ArrowUp size={14} aria-label="sent" />
              : <ArrowDown size={14} aria-label="read" />}
          </Td>
          <Td>
            {t.what ? describe(t.what, name) : <span className="text-muted">unknown message</span>}
            {t.error && <div className="text-xs">{t.error === "stopped" ? <span className="text-muted">stopped by the reader</span> : t.error}</div>}
          </Td>
          <Td mono>{t.message_id === null ? "…" : `${t.message_id}${t.offset ? ` @${formatSize(t.offset)}` : ""}`}</Td>
          <Td>
            {live && t.size > 0 && <Bar part={t.done} whole={t.size} />}
            {live ? `${formatSize(t.done)} of ${t.size ? formatSize(t.size) : "?"}` : formatSize(t.done)}
          </Td>
          <Td>{t.done > 0 ? `${formatSize(t.speed)}/s` : "—"}</Td>
          <Td>{live || t.ended === null || now === undefined ? formatElapsed(t.seconds) : `${ago(now - t.ended)} · ${formatElapsed(t.seconds)}`}</Td>
        </tr>
      ))}
    </Table>
  );
}

// --- words ---------------------------------------------------------------------

function nodeName(d: DebugActivity, id: string | undefined | null): string {
  if (!id) return "?";
  const n = d.nodes[id];
  if (!n) return `deleted file ${id.slice(0, 8)}`;
  return n.name ?? `${id.slice(0, 8)}… (locked drive)`;
}

function describe(what: NonNullable<DebugTransfer["what"]>, name: (id: string | undefined | null) => string): string {
  const files = what.nodes ?? [];
  const list = (ids: string[]) =>
    ids.slice(0, 3).map((id) => name(id)).join(", ") + (ids.length > 3 ? ` and ${ids.length - 3} more` : "");
  switch (what.kind) {
    case "chunk":
      return `chunk ${(what.idx ?? 0) + 1} of ${name(what.node ?? files[0])}`;
    case "rewrite":
      return `rewriting chunk ${(what.idx ?? 0) + 1} of ${name(what.node)}`;
    case "pack":
      return `pack of ${files.length} small files: ${list(files)}`;
    case "rewrite pack":
      return `rewriting a pack of ${files.length}: ${list(files)}`;
    case "combine":
      return `rewriting ${files.length} small files into one message: ${list(files)}`;
    case "thumbnails":
      return `${what.count ?? "some"} thumbnails and previews`;
    case "snapshot":
      return "database snapshot";
    case "snapshot part":
      return `database snapshot, part ${what.part ?? "?"} of ${what.parts ?? "?"}`;
    case "vectors part":
      return `photo search backup, part ${what.part ?? "?"} of ${what.parts ?? "?"}`;
  }
}

const counts = (c: Record<string, number>) => {
  const parts = Object.entries(c).filter(([, n]) => n > 0).map(([k, n]) => `${n} ${k}`);
  return parts.length ? parts.join(", ") : "none";
};

const lineText = (line: DebugActivity["jobs"]["line"]) =>
  `upload line: ${counts(line.states)} · ${line.tabs} ${line.tabs === 1 ? "tab" : "tabs"} reporting`;

function telegramText(d: DebugActivity): string {
  const parts = [`${d.active.length} in flight`];
  const t = d.telegram;
  if (t) {
    parts.push(`send slots ${t.sending} of ${t.slots}`);
    const waiting = counts(t.waiting);
    if (waiting !== "none") parts.push(`waiting for one: ${waiting}`);
    if (t.flood_wait > 0) parts.push(`Telegram asked to wait ${t.flood_wait.toFixed(0)} s more`);
    if (t.api_wait > 0) parts.push(`all calls wait ${t.api_wait.toFixed(0)} s more`);
  }
  return parts.join(" · ");
}

const ms = (seconds: number) => (seconds < 1 ? `${Math.round(seconds * 1000)} ms` : `${seconds.toFixed(2)} s`);

const ago = (seconds: number) => (seconds < 1 ? "just now" : `${formatElapsed(seconds)} ago`);

// --- pieces --------------------------------------------------------------------

function Section({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="mt-8">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-4">
        <h2 className="text-sm font-semibold">{title}</h2>
        {aside && <span className="text-xs text-muted">{aside}</span>}
      </div>
      {children}
    </section>
  );
}

function Tile({ label, value, note, warn, children }: {
  label: string; value: string; note?: string; warn?: boolean; children?: ReactNode;
}) {
  return (
    <div className="rounded-xl border border-line px-3 py-2.5">
      <div className="text-xs text-muted">{label}</div>
      <div className={`mt-0.5 text-lg font-semibold tabular-nums ${warn ? "text-danger" : ""}`}>{value}</div>
      {children}
      {note && <div className="mt-0.5 text-xs text-muted">{note}</div>}
    </div>
  );
}

function Pairs({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-1 gap-x-8 rounded-xl border border-line @2xl:grid-cols-2">
      {rows.map(([k, v]) => (
        <div key={k} className="grid grid-cols-[10rem_1fr] gap-3 border-b border-line px-3 py-1.5 last:border-b-0">
          <dt className="text-muted">{k}</dt>
          <dd className="min-w-0 break-words leading-5 tabular-nums">
            {v === null || v === undefined ? <span className="text-muted">—</span> : typeof v === "boolean" ? (v ? "yes" : "no") : v}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Table({ head, children }: { head: string[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto rounded-xl border border-line">
      <table className="w-full text-left">
        <thead className="text-xs text-muted">
          <tr>{head.map((h, i) => <th key={i} className="border-b border-line px-3 py-1.5 font-normal">{h}</th>)}</tr>
        </thead>
        <tbody className="[&>tr:not(:last-child)>td]:border-b [&>tr>td]:border-line">{children}</tbody>
      </table>
    </div>
  );
}

function Td({ children, mono }: { children: ReactNode; mono?: boolean }) {
  return <td className={`px-3 py-1.5 align-top tabular-nums ${mono ? "font-mono text-xs" : ""}`}>{children}</td>;
}

function Bar({ part, whole, warn }: { part: number; whole: number; warn?: boolean }) {
  const share = whole > 0 ? Math.min(1, part / whole) : 0;
  return (
    <span className="mr-2 inline-block h-1.5 w-20 overflow-hidden rounded-full bg-ink/10 align-middle">
      <span className={`block h-full ${warn ? "bg-danger" : "bg-accent"}`} style={{ width: `${share * 100}%` }} />
    </span>
  );
}

/** How full something is: a bar, "12 MB of 128 MB", and any extra words. */
function Use({ used, limit, text }: { used: number; limit: number | null; text?: string }) {
  const share = limit ? used / limit : 0;
  return (
    <span>
      {limit ? <Bar part={used} whole={limit} /> : null}
      {formatSize(used)}
      {limit ? ` of ${formatSize(limit)} (${Math.round(share * 100)}%)` : " (no limit)"}
      {text && <span className="text-muted"> · {text}</span>}
    </span>
  );
}

/** The event loop's lateness over the last minute, in ms. */
function Spark({ values }: { values: number[] }) {
  if (values.length < 2) return null;
  const top = Math.max(50, ...values);
  const w = 160;
  const h = 24;
  const points = values.map((v, i) => `${(i / (values.length - 1)) * w},${h - (v / top) * h}`).join(" ");
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="mt-1 h-6 w-full text-accent" preserveAspectRatio="none" aria-hidden="true">
      <polyline points={points} fill="none" stroke="currentColor" strokeWidth="1.2" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function CopyJson({ data }: { data: unknown }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      size="sm"
      onClick={() =>
        void navigator.clipboard.writeText(JSON.stringify(data, null, 2)).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        })
      }
    >
      <Copy size={14} aria-hidden="true" />
      {copied ? "Copied" : "Copy JSON"}
    </Button>
  );
}
