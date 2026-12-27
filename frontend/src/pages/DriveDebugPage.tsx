import { useQuery } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useParams } from "react-router-dom";

import { api, type DriveDebug } from "../api";
import { Trail } from "../components/pageBars";
import { Page, Topbar } from "../components/shell";
import { Button, ErrorNote } from "../components/ui";
import { Progress } from "../components/work";
import { debugPath, trafficText, useDebug } from "../debug";
import { canHaveThumbnail, driveUrl, formatSize, isTransportStream, previewKind, type PreviewKind } from "../format";
import { bytes, CopyJson, Json, Pairs, Section, when } from "./DebugPage";

/** For testing: what the whole drive is made of, counted from the server's
 * database. Only with TGDRIVE_DEBUG. */
export default function DriveDebugPage() {
  const { drive = "" } = useParams();
  const debug = useDebug();
  const query = useQuery({
    queryKey: ["debug", drive],
    queryFn: () => api.debugDrive(drive),
    enabled: debug,
    staleTime: Infinity,   // every name in the drive is decrypted for it: only when opened, or asked to
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const features = useQuery({ queryKey: ["features"], queryFn: api.features, staleTime: Infinity });
  const d = query.data;
  return (
    <Page>
      <Topbar>
        <Trail steps={[{ name: drive, to: driveUrl(drive) }, { name: "Technical details" }]} />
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
          <p className="text-muted">Counting…</p>
        ) : (
          <Details drive={drive} d={d} ffmpeg={features.data?.ffmpeg ?? false} />
        )}
      </main>
    </Page>
  );
}

type Extension = DriveDebug["kinds"][number];
type Kind = PreviewKind | "other";
const KIND_NAMES: Record<Kind, string> = {
  image: "Images", video: "Videos", audio: "Audio", pdf: "PDFs", comic: "Comics", text: "Text", archive: "Archives", other: "Other",
};

const sum = <T,>(list: T[], of: (item: T) => number) => list.reduce((total, item) => total + of(item), 0);
const n = (value: number) => value.toLocaleString();
const plural = (value: number, one: string) => `${n(value)} ${value === 1 ? one : `${one}s`}`;
const percent = (part: number, whole: number) => {
  if (whole === 0) return "—";
  const p = (part / whole) * 100;
  // Neither said while some are missing, or some are there.
  return `${p > 99 && part < whole ? ">99" : p < 1 && part > 0 ? "<1" : Math.round(p)}%`;
};
const hours = (seconds: number) =>
  seconds >= 3600 ? `${n(Math.floor(seconds / 3600))} h ${Math.floor((seconds % 3600) / 60)} min` : `${Math.round(seconds / 60)} min`;

/** An extension's kind, as the file list has it. Its largest file tells a video .ts from TypeScript, which are apart. */
const kindOf = (e: Extension): Kind => (e.ext ? (previewKind(`x.${e.ext}`, e.largest) ?? "other") : "other");

function Details({ drive, d, ffmpeg }: { drive: string; d: DriveDebug; ffmpeg: boolean }) {
  const { totals: t, telegram: tg, photos, music } = d;
  const byKind = new Map<Kind, Extension[]>();
  for (const e of d.kinds) byKind.set(kindOf(e), [...(byKind.get(kindOf(e)) ?? []), e]);
  const of = (...kinds: Kind[]) => kinds.flatMap((k) => byKind.get(k) ?? []);
  const files = (list: Extension[]) => sum(list, (e) => e.files);

  const canThumb = d.kinds.filter((e) => e.ext && canHaveThumbnail(`x.${e.ext}`, e.largest));
  // The browser can't seek in a transport stream, so without ffmpeg on the server those get no preview.
  const canPreview = of("video").filter((e) => ffmpeg || !isTransportStream(`x.${e.ext}`));
  const media = of("image", "video");
  const songs = of("audio");
  const timed = of("video", "audio");
  const kinds = [...byKind].sort(([, a], [, b]) => sum(b, (e) => e.bytes) - sum(a, (e) => e.bytes));
  const months = d.months.slice(-24);
  const mostAdded = Math.max(1, ...months.map((m) => m.bytes));

  return (
    <>
      <h1 className="break-words text-xl font-semibold tracking-tight">{drive}</h1>
      <p className="mt-1 text-muted">
        {plural(t.files, "file")} in {plural(t.folders, "folder")}, {formatSize(t.bytes)}, in {plural(tg.messages, "Telegram message")}
      </p>

      <Section title="What has been made" aside="Of the files that could have it; the trash left out">
        <div className="divide-y divide-line rounded-xl border border-line">
          <Coverage
            title="Thumbnails"
            have={sum(canThumb, (e) => e.thumbs)}
            total={files(canThumb)}
            note={[
              `${n(sum(canThumb, (e) => e.thumbs_failed))} found impossible to make`,
              songs.length > 0 && "audio with no cover art counts as missing, and as impossible once looked at",
            ]}
            parts={(["image", "video", "audio", "pdf", "comic"] as const).map((k) => {
              const list = canThumb.filter((e) => kindOf(e) === k);
              return [KIND_NAMES[k], sum(list, (e) => e.thumbs), files(list)];
            })}
          />
          <Coverage
            title="Video previews"
            have={sum(canPreview, (e) => e.previews)}
            total={files(canPreview)}
            note={[
              d.preview_levels.length > 0 &&
                `levels made: ${d.preview_levels.map((l) => `${l.levels || "unknown"} in ${n(l.videos)}`).join(", ")}`,
              !ffmpeg && "transport streams are left out: they need ffmpeg on the server",
            ]}
          />
          <Coverage title="Dates taken, of photos and videos" have={sum(media, (e) => e.taken)} total={files(media)} note={["many files have none in them"]} />
          <Coverage title="Song titles" have={sum(songs, (e) => e.titled)} total={files(songs)} />
          <Coverage title="Lengths, of videos and audio" have={sum(timed, (e) => e.timed)} total={files(timed)} />
          <Coverage title="Content hashes" have={sum(d.kinds, (e) => e.hashed)} total={t.files} />
        </div>
      </Section>

      <Section title="Kinds of file">
        <Table
          head={["Kind", "Files", "Size", "Average", "Largest", "Thumbnails", "Previews", "Extensions"]}
          rows={kinds.map(([kind, list]) => [
            KIND_NAMES[kind],
            n(files(list)),
            formatSize(sum(list, (e) => e.bytes)),
            formatSize(sum(list, (e) => e.bytes) / files(list)),
            formatSize(Math.max(...list.map((e) => e.largest))),
            list.some((e) => canThumb.includes(e)) ? `${n(sum(list, (e) => e.thumbs))} of ${n(files(list))}` : "—",
            kind === "video" ? `${n(sum(canPreview, (e) => e.previews))} of ${n(files(canPreview))}` : "—",
            list.map((e) => `${e.ext || "none"} ${n(e.files)}`).join(", "),
          ])}
        />
      </Section>

      <Section title="Files and folders">
        <Pairs
          rows={[
            ["files", n(t.files)],
            ["folders", n(t.folders)],
            ["size", bytes(t.bytes)],
            ["average file", t.files ? bytes(Math.round(t.bytes / t.files)) : null],
            ["largest file", bytes(t.largest)],
            ["deepest item", `${n(t.deepest)} ${t.deepest === 1 ? "level" : "levels"} down`],
            ["empty files", n(t.empty_files)],
            ["empty folders", n(t.empty_folders)],
            ["starred", n(d.starred)],
            ["being uploaded", n(t.uploading)],
            ["in the trash", `${plural(t.trashed_files, "file")}, ${plural(t.trashed_folders, "folder")}, ${formatSize(t.trashed_bytes)}`],
            ["extra copies", `${plural(d.copies.files, "file")}, ${formatSize(d.copies.bytes)}`],
            ["to watch", hours(sum(of("video"), (e) => e.seconds))],
            ["to listen to", hours(sum(songs, (e) => e.seconds))],
            ["first file added", t.first_added === null ? null : when(t.first_added)],
            ["last file added", t.last_added === null ? null : when(t.last_added)],
            ["drive made", when(d.created_at)],
            ["drive id", d.drive.id],
            ["password of its own", d.drive.protected],
          ]}
        />
      </Section>

      <Section title="In Telegram" aside="The trash included">
        <Pairs
          rows={[
            ["messages", n(tg.messages)],
            ["with a piece of one file", n(tg.single)],
            ["packs of small files", `${n(tg.packs)}, ${n(tg.shared_packs)} shared with other drives`],
            ["packs of pictures", `${n(tg.pictures)} (thumbnails, previews, faces)`],
            ["files in packs", `${n(tg.packed_files)}${tg.packs ? `, ${(tg.packed_files / tg.packs).toFixed(1)} to a pack` : ""}`],
            ["chunks", n(tg.chunks)],
            ["chunk formats", Object.entries(tg.formats).map(([f, c]) => `v${f}: ${n(c)}`).join(", ") || null],
            ["sealed size of files", bytes(tg.sealed_bytes)],
            ["thumbnails sent", n(tg.thumb_rows)],
            ["preview parts sent", n(tg.sheet_rows)],
            ["face grids sent", n(tg.face_rows)],
            ["size of pictures", bytes(tg.picture_bytes)],
            ["message ids", tg.first_message === null ? null : `${tg.first_message} to ${tg.last_message}`],
            ["channels", tg.chats.map((c) => `${c.chat_id}: ${n(c.messages)}`).join(", ") || null],
          ]}
        />
      </Section>

      <Section title="On this server">
        <Pairs
          rows={[
            ["waiting for a pack", `${n(d.here.waiting_files)} files, ${formatSize(d.here.waiting_bytes)}`],
            ["pictures to send", n(d.here.queued_pictures)],
            ["pictures cached", `${n(d.here.cached_pictures)}, ${formatSize(d.here.cached_bytes)}`],
            ["database rows", `${n(d.database.nodes)} files and folders`],
            ["names in database", bytes(d.database.names)],
            ["details in database", bytes(d.database.info)],
            ["search data in database", bytes(d.database.vectors)],
            ["faces in database", bytes(d.database.faces)],
            ["files’ traffic", trafficText(d.traffic)],
            ["served to browsers", bytes(d.traffic.served)],
            ["both counted since", when(Math.round(d.traffic.since))],
          ]}
        />
      </Section>

      <Section title="Trouble">
        {d.trouble.broken === 0 && d.trouble.info_unreadable === 0 ? (
          <p className="text-muted">None found: every file has all its pieces, and all details can be read.</p>
        ) : (
          <>
            <p className="mb-2">
              {plural(d.trouble.broken, "file")} with pieces missing from the database, {n(d.trouble.info_unreadable)} whose details can’t be read.
            </p>
            {d.trouble.files.length > 0 && (
              <Table
                head={["File", "Size", "Stored"]}
                rows={d.trouble.files.map((f) => [
                  <Link key={f.id} to={debugPath(drive, f.id)} className="underline underline-offset-2">{f.name}</Link>,
                  bytes(f.size),
                  bytes(f.stored),
                ])}
              />
            )}
          </>
        )}
      </Section>

      <Section title="Photos and music">
        <Pairs
          rows={[
            ["search by content", photos.search_on],
            ["model", photos.model],
            ...photos.indexed.map((m) => [`indexed, ${m.model}`, `${n(m.files)} files, ${n(m.blank)} unreadable`] as [string, ReactNode]),
            ["find people", photos.faces_on],
            ["looked at for faces", `${n(photos.scanned)}, ${n(photos.scanned_full)} in full, ${n(photos.unreadable)} unreadable`],
            ["faces", `${n(photos.faces)}, ${n(photos.faces_known)} with a person`],
            ["people", `${n(photos.people)}, ${n(photos.people_named)} named`],
            ["albums", `${n(photos.albums)}, ${n(photos.in_albums)} photos in them`],
            ["music library", music.library],
            ["plays", n(music.plays)],
            ["playlists", n(music.playlists)],
            ["starred music", n(music.starred)],
            ["rated music", n(music.rated)],
          ]}
        />
      </Section>

      <Section title="Sizes">
        <Table
          head={["Size", "Files", "Of all", "Together"]}
          rows={d.sizes.map((s, i) => [
            s.below === null ? `${formatSize(d.sizes[i - 1].below ?? 0)} or more` : `Under ${formatSize(s.below)}`,
            n(s.files),
            percent(s.files, t.files),
            formatSize(s.bytes),
          ])}
        />
      </Section>

      {months.length > 0 && (
        <Section title="Added by month" aside={d.months.length > months.length ? `The last ${months.length}` : undefined}>
          <Table
            head={["Month", "Files", "Size", ""]}
            rows={[...months].reverse().map((m) => [
              m.month,
              n(m.files),
              formatSize(m.bytes),
              <Progress key={m.month} done={m.bytes} total={mostAdded} label={`Added in ${m.month}`} className="w-40" />,
            ])}
          />
        </Section>
      )}

      <Section title="Rewrite job">
        <Json data={d.reformat} />
      </Section>
    </>
  );
}

/** How many have something, of those that could. */
function Coverage({ title, have, total, note = [], parts = [] }: {
  title: string;
  have: number;
  total: number;
  note?: (string | false)[];
  parts?: [string, number, number][];
}) {
  const kinds = parts.filter(([, , all]) => all > 0);
  const notes = total > 0 ? note.filter(Boolean) : [];
  return (
    <div className="px-3 py-2.5">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4">
        <h3 className="font-medium">{title}</h3>
        <p className="tabular-nums text-muted">
          {total === 0 ? (
            "No files that could have it"
          ) : (
            <>
              <span className="text-ink">{n(have)}</span> of {n(total)} ({percent(have, total)}) ·{" "}
              {have < total ? <span className="text-ink">{n(total - have)} missing</span> : "none missing"}
            </>
          )}
        </p>
      </div>
      {total > 0 && <Progress done={have} total={total} label={title} className="mt-1.5" />}
      {kinds.length > 1 && (
        <p className="mt-1.5 tabular-nums text-muted">
          {kinds.map(([name, some, all]) => `${name} ${n(some)} of ${n(all)}`).join(" · ")}
        </p>
      )}
      {notes.length > 0 && <p className="mt-0.5 text-xs text-muted">{notes.join(" · ")}</p>}
    </div>
  );
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="overflow-x-auto rounded-xl border border-line">
      <table className="w-full text-left tabular-nums">
        <thead className="bg-ink/4 text-xs text-muted">
          <tr>
            {head.map((h) => (
              <th key={h} className="whitespace-nowrap px-3 py-2 font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map((cells, i) => (
            <tr key={i}>
              {cells.map((cell, j) => (
                <td key={j} className={`px-3 py-1.5 ${j === cells.length - 1 ? "" : "whitespace-nowrap"}`}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
