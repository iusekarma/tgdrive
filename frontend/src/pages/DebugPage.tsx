import { useQuery } from "@tanstack/react-query";
import { Copy, RefreshCw } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useParams } from "react-router-dom";

import { api, type DebugDetails, type DebugSlot } from "../api";
import { Trail } from "../components/pageBars";
import { Page, Topbar } from "../components/shell";
import { Button, ErrorNote } from "../components/ui";
import { useDebug, VISION_STATES } from "../debug";
import { driveUrl, formatDateTime, formatSize, typeName } from "../format";

/** Stored like a level of the preview sheets, but isn't one: the faces cut from the file (thumbs.FACES_LEVEL). */
const FACES_LEVEL = 99;

/** For testing: everything the server stores about one file or folder, read
 * from its database and caches. Only reachable with TGDRIVE_DEBUG. */
export default function DebugPage() {
  const { drive = "", nodeId = "" } = useParams();
  const debug = useDebug();
  const query = useQuery({
    queryKey: ["debug", drive, nodeId],
    queryFn: () => api.debugDetails(drive, nodeId),
    enabled: debug,
    staleTime: 0,
  });
  const d = query.data;

  return (
    <Page>
      <Topbar>
        <Trail
          steps={[
            { name: drive, to: driveUrl(drive) },
            ...(d?.node.parent_id ? [{ name: "Its folder", to: driveUrl(drive, d.node.parent_id) }] : []),
            { name: "Technical details" },
          ]}
        />
        <div className="ml-auto flex items-center gap-1">
          {d && <CopyJson data={d} />}
          <Button size="sm" onClick={() => void query.refetch()} disabled={query.isFetching}>
            <RefreshCw size={14} aria-hidden="true" className={query.isFetching ? "animate-spin" : ""} />
            Refresh
          </Button>
        </div>
      </Topbar>
      <main className="mx-auto w-full max-w-6xl px-4 pb-24 pt-6 text-[13px] @3xl:px-8">
        {!debug ? (
          <p className="text-muted">Technical details are off. Start the server with TGDRIVE_DEBUG=true.</p>
        ) : query.error ? (
          <ErrorNote>{query.error.message}</ErrorNote>
        ) : !d ? (
          <p className="text-muted">Loading…</p>
        ) : (
          <Details drive={drive} d={d} />
        )}
      </main>
    </Page>
  );
}

export function CopyJson({ data }: { data: unknown }) {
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

export function Section({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="mt-8">
      <div className="mb-2 flex items-baseline justify-between gap-4">
        <h2 className="text-sm font-semibold">{title}</h2>
        {aside && <span className="text-xs text-muted">{aside}</span>}
      </div>
      {children}
    </section>
  );
}

type Value = ReactNode | string | number | boolean | null | undefined;

const show = (v: Value): ReactNode =>
  v === null || v === undefined ? <span className="text-muted">—</span> : typeof v === "boolean" ? (v ? "yes" : "no") : v;

export function Pairs({ rows }: { rows: [string, Value][] }) {
  return (
    <dl className="grid grid-cols-1 gap-x-8 rounded-xl border border-line @2xl:grid-cols-2">
      {rows.map(([k, v]) => (
        <div key={k} className="grid grid-cols-[10rem_1fr] gap-3 border-b border-line px-3 py-1.5 last:border-b-0">
          <dt className="text-muted">{k}</dt>
          <dd className="min-w-0 break-all font-mono text-xs leading-5">{show(v)}</dd>
        </div>
      ))}
    </dl>
  );
}

export const bytes = (n: number | null | undefined) =>
  n === null || n === undefined ? null : `${n.toLocaleString()} B${n >= 1024 ? ` (${formatSize(n)})` : ""}`;
export const when = (s: number) => `${formatDateTime(new Date(s * 1000))} (${s})`;

function Flag({ on, children }: { on: boolean; children: ReactNode }) {
  if (!on) return null;
  return <span className="rounded bg-ink/8 px-1.5 py-px text-[11px] text-ink">{children}</span>;
}

function SlotFlags({ slot }: { slot: DebugSlot }) {
  return (
    <span className="flex flex-wrap gap-1">
      <Flag on={!!slot.telegram}>telegram</Flag>
      <Flag on={slot.cached}>cached {slot.cached_bytes !== null && formatSize(slot.cached_bytes)}</Flag>
      <Flag on={slot.queued}>queued</Flag>
      {!slot.telegram && !slot.cached && !slot.queued && <span className="text-muted">nowhere</span>}
    </span>
  );
}

const where = (t: DebugSlot["telegram"]) =>
  t ? `${t.chat_id} / msg ${t.message_id} @ ${t.pack_offset.toLocaleString()} +${t.pack_length.toLocaleString()}` : null;

function Details({ drive, d }: { drive: string; d: DebugDetails }) {
  const n = d.node;
  const file = n.kind === "file";
  const chunks = d.chunks ?? [];
  const cachedBytes = (d.cached_ranges ?? []).reduce((sum, [a, b]) => sum + (b - a), 0);
  const formats = chunks.reduce<Record<number, number>>((acc, c) => ({ ...acc, [c.format]: (acc[c.format] ?? 0) + 1 }), {});
  const messages = new Set(chunks.map((c) => `${c.chat_id}/${c.message_id}`)).size;

  return (
    <>
      <h1 className="break-words text-xl font-semibold tracking-tight">{n.name}</h1>
      <p className="mt-1 text-muted">
        {file ? typeName(n.name, n.size) : "Folder"} · /{[...d.path.map((p) => p.name), n.name].join("/")}
      </p>

      <Section title="Node">
        <Pairs
          rows={[
            ["id", n.id],
            ["kind", n.kind],
            ["state", n.state],
            ["parent_id", n.parent_id],
            ["size", bytes(n.size)],
            ["chunk_size", bytes(n.chunk_size)],
            ["created_at", when(n.created_at)],
            ["wrapped_key", bytes(n.wrapped_key_bytes)],
            ["name_enc", bytes(n.name_enc_bytes)],
            ["info_enc", bytes(n.info_enc_bytes)],
            ["drive", `${d.drive.name} (${d.drive.id})`],
            ["drive protected", d.drive.protected],
            ...(file ? [] : ([["children", d.children]] as [string, Value][])),
          ]}
        />
      </Section>

      {file && (
        <Section title="Storage">
          <Pairs
            rows={[
              ["chunks", chunks.length],
              ["expected chunks", n.chunk_size ? Math.max(1, Math.ceil(n.size / n.chunk_size)) : null],
              ["chunk formats", Object.entries(formats).map(([f, c]) => `v${f}: ${c}`).join(", ") || null],
              ["legacy (v1)", d.formats?.legacy],
              ["messages", d.formats?.messages ?? messages],
              ["packed", d.formats?.packed],
              ["shares pack with", d.formats?.shared],
              ["sealed total", bytes(chunks.reduce((s, c) => s + c.sealed_size, 0))],
              ["waiting for pack", d.waiting ? `v${d.waiting.format}, ${bytes(d.waiting.sealed_size)}, ${d.waiting.in_current_pack ? "in current pack" : "being sent"}` : false],
              ["waiting file", d.waiting?.path],
              ["uploading", d.upload],
              ["cached here", `${bytes(cachedBytes)} of ${n.size.toLocaleString()} (${n.size ? Math.round((cachedBytes / n.size) * 100) : 100}%)`],
              ["cached ranges", (d.cached_ranges ?? []).map(([a, b]) => `${a}–${b}`).join(", ") || null],
            ]}
          />
        </Section>
      )}

      {file && (
        <Section title="Chunks" aside={`${chunks.length.toLocaleString()} rows`}>
          {chunks.length === 0 ? (
            <p className="text-muted">No chunk rows{d.waiting ? ": the file is waiting on local disk for its pack." : "."}</p>
          ) : (
            <div className="overflow-x-auto rounded-xl border border-line">
              <table className="w-full whitespace-nowrap text-left font-mono text-xs">
                <thead className="bg-ink/4 text-muted">
                  <tr>
                    {["idx", "fmt", "size", "sealed", "chat / message", "pack offset +len", "shared", "file_id", "state"].map((h) => (
                      <th key={h} className="px-3 py-2 font-medium">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {chunks.map((c) => (
                    <tr key={c.idx} className={c.format === 1 ? "bg-danger/5" : undefined}>
                      <td className="px-3 py-1.5">{c.idx}</td>
                      <td className="px-3 py-1.5">v{c.format}</td>
                      <td className="px-3 py-1.5">{c.size.toLocaleString()}</td>
                      <td className="px-3 py-1.5">{c.sealed_size.toLocaleString()}</td>
                      <td className="px-3 py-1.5">
                        {c.chat_id} / {c.message_id}
                      </td>
                      <td className="px-3 py-1.5">
                        {c.pack_offset === null ? "—" : `${c.pack_offset.toLocaleString()} +${(c.pack_length ?? 0).toLocaleString()}`}
                      </td>
                      <td className="px-3 py-1.5">{c.message_shared_with || "—"}</td>
                      <td className="max-w-48 truncate px-3 py-1.5" title={c.file_id}>
                        {c.file_id}
                      </td>
                      <td className="px-3 py-1.5">
                        <span className="flex gap-1 font-sans">
                          <Flag on={c.in_memory}>memory</Flag>
                          <Flag on={c.on_disk}>disk</Flag>
                          <Flag on={c.fetching}>fetching</Flag>
                          <Flag on={c.head_bytes > 0}>head {formatSize(c.head_bytes)}</Flag>
                          <Flag on={c.reformat_queued}>rewrite queued</Flag>
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>
      )}

      {file && d.thumbnail && (
        <Section title="Thumbnail">
          <div className="flex flex-col gap-4 @2xl:flex-row">
            <div className="flex h-48 w-full shrink-0 items-center justify-center overflow-hidden rounded-xl bg-ink/5 @2xl:w-80">
              {d.thumbnail.telegram || d.thumbnail.cached || d.thumbnail.queued ? (
                <img src={api.thumbnailUrl(drive, n.id)} alt="Thumbnail" className="h-full w-full object-contain" />
              ) : (
                <span className="text-muted">No thumbnail</span>
              )}
            </div>
            <div className="min-w-0 flex-1">
              <Pairs
                rows={[
                  ["where", <SlotFlags key="f" slot={d.thumbnail} />],
                  ["telegram", where(d.thumbnail.telegram)],
                  ["file_id", d.thumbnail.telegram?.file_id],
                  ["failed to make", d.thumbnail.failed],
                ]}
              />
            </div>
          </div>
        </Section>
      )}

      {file && (d.sheets?.length || d.info?.sheets) ? (
        <Section title="Preview sheets" aside={`${d.sheets?.length ?? 0} parts`}>
          {d.info?.sheets && (
            <div className="mb-3">
              <Pairs
                rows={Object.entries(d.info.sheets).map(([k, v]) => [`sheets.${k}`, String(v)] as [string, Value])}
              />
            </div>
          )}
          <div className="grid grid-cols-1 items-start gap-3 @2xl:grid-cols-2 @5xl:grid-cols-3">
            {(d.sheets ?? []).map((s) => (
              <figure key={`${s.level}.${s.part}`} className="overflow-hidden rounded-xl border border-line">
                {s.level !== FACES_LEVEL && (
                  <img
                    src={api.sheetUrl(drive, n.id, s.level, s.part)}
                    alt={`Level ${s.level}, part ${s.part}`}
                    loading="lazy"
                    className="w-full bg-ink/5"
                  />
                )}
                <figcaption className="space-y-1 px-3 py-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium">
                      {s.level === FACES_LEVEL ? "Faces cut from it" : `Level ${s.level}`} · part {s.part}
                    </span>
                    <SlotFlags slot={s} />
                  </div>
                  {s.telegram && <div className="truncate font-mono text-[11px] text-muted">{where(s.telegram)}</div>}
                </figcaption>
              </figure>
            ))}
          </div>
        </Section>
      ) : null}

      {d.vision && (
        <Section title="Vision index">
          <Pairs
            rows={[
              ["state", VISION_STATES[d.vision.state]],
              ["on in this drive", d.vision.enabled],
              ["indexed with", d.vision.model],
              ["model in use", d.vision.model_in_use],
              ["vectors", d.vision.vectors],
              ["dimensions", d.vision.dimensions],
              ["vectors_enc", bytes(d.vision.sealed_bytes)],
              ["video frames seen", d.vision.frames],
              ["moments kept", d.vision.moments.map((s) => `${s} s`).join(", ") || null],
              ...(d.vision.error ? ([["error", d.vision.error]] as [string, Value][]) : []),
            ]}
          />
        </Section>
      )}

      {file && (
        <Section title="Details (info)">
          {d.info_error ? (
            <ErrorNote>{d.info_error}</ErrorNote>
          ) : (
            <Json data={d.info ?? {}} />
          )}
        </Section>
      )}

      <Section title="Rewrite job (drive)">
        <Json data={d.reformat} />
      </Section>

      <Section title="Raw">
        <details className="rounded-xl border border-line">
          <summary className="cursor-pointer px-3 py-2 text-muted">Everything the server returned</summary>
          <Json data={d} bare />
        </details>
      </Section>
    </>
  );
}

export function Json({ data, bare = false }: { data: unknown; bare?: boolean }) {
  return (
    <pre className={`overflow-x-auto p-3 font-mono text-xs leading-5 ${bare ? "border-t border-line" : "rounded-xl border border-line"}`}>
      {JSON.stringify(data, null, 2)}
    </pre>
  );
}
