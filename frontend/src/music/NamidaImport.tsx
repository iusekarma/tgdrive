import { useQueryClient } from "@tanstack/react-query";
import { Upload } from "lucide-react";
import { useRef, useState, type ReactNode } from "react";

import { api, type MusicSettings, type NamidaReport } from "../api";
import { Button, Dialog, DialogActions, ErrorNote, Field, useSubmit } from "../components/ui";
import { formatDate, formatSize } from "../format";
import { plural } from "./pieces";

// Importing a Namida backup: a look at what would come in, then the import.
// See backend/app/music/namida.py.

const SETTING_NAMES: Record<keyof MusicSettings, string> = {
  folders: "Folders",
  artist_separators: "Split artists on",
  artist_keep: "Never split",
  genre_separators: "Split genres on",
  min_duration: "Shortest song",
  min_size: "Smallest file",
  listen_seconds: "A listen after (seconds)",
  listen_percent: "A listen after (percent)",
  top_recents_days: "Top Recents days",
  mix_length: "Mix length",
};

function settingValue(key: string, value: unknown): string {
  if (Array.isArray(value)) return value.length ? value.map((v) => `“${v}”`).join(" ") : "none";
  if (key === "min_size" && typeof value === "number") return formatSize(value);
  if (key === "min_duration" && typeof value === "number") return `${value} s`;
  return String(value);
}

const hours = (seconds: number) => `${Math.round(seconds / 3600).toLocaleString()} h`;

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex gap-3 py-1.5 text-sm">
      <dt className="w-28 shrink-0 text-muted">{label}</dt>
      <dd className="min-w-0 flex-1">{children}</dd>
    </div>
  );
}

function Paths({ label, paths }: { label: string; paths: { path: string; plays: number }[] }) {
  if (!paths.length) return null;
  return (
    <details className="mt-3 text-sm">
      <summary className="cursor-pointer text-muted">{label}</summary>
      <ul className="mt-2 max-h-44 overflow-y-auto text-xs text-muted">
        {paths.map((p) => (
          <li key={p.path} className="flex gap-2 py-0.5">
            <span className="min-w-0 flex-1 break-all">{p.path}</span>
            <span className="shrink-0 tabular-nums">{plural(p.plays, "play")}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

function Report({ report }: { report: NamidaReport }) {
  const { plays, songs, queues, favourites, listen_time } = report;
  const range = plays.first && plays.last ? ` from ${formatDate(plays.first)} to ${formatDate(plays.last)}` : "";
  return (
    <>
      <dl className="divide-y divide-line">
        <Row label="Listens">
          {plays.matched.toLocaleString()} of {plays.total.toLocaleString()} found{range}
          {plays.total > 0 && plays.new < plays.total && <span className="text-muted"> · {plays.new ? `${plays.new.toLocaleString()} new` : "all imported already"}</span>}
          <span className="block text-xs text-muted">
            {songs.matched.toLocaleString()} of {plural(songs.total, "song")} matched
            {songs.matched > 0 && ` (${[songs.by.path && `${songs.by.path} by path`, songs.by.name && `${songs.by.name} by file name`, songs.by.details && `${songs.by.details} by size, length or tags`].filter(Boolean).join(", ")})`}
          </span>
        </Row>
        <Row label="Queues">
          {plural(queues.kept, "queue")}
          {queues.kept < queues.total && <span className="text-muted"> of {queues.total.toLocaleString()} (the newest 200, and starred ones, with songs here)</span>}
          {queues.latest && <span className="block text-xs text-muted">Namida's current queue among them, where it was.</span>}
        </Row>
        <Row label="Favourites">{favourites.matched.toLocaleString()} of {favourites.total.toLocaleString()} found</Row>
        {report.playlists.length > 0 && (
          <Row label="Playlists">
            <ul>
              {report.playlists.map((p) => (
                <li key={p.name}>
                  {p.name} <span className="text-muted">· {p.matched} of {plural(p.songs, "song")}{p.exists ? " · imported before, left as it is" : p.matched === 0 ? " · left out" : ""}</span>
                </li>
              ))}
            </ul>
          </Row>
        )}
        {listen_time.days > 0 && (
          <Row label="Listening time">
            {hours(listen_time.seconds)} over {plural(listen_time.days, "day")}
            {listen_time.total && listen_time.total > listen_time.seconds * 1.05 && (
              <span className="block text-xs text-muted">Namida counted {hours(listen_time.total)} in all, but keeps the time per day only for these.</span>
            )}
          </Row>
        )}
      </dl>
      <Paths label={`${plural(songs.missing, "song")} not found in the library`} paths={report.missing} />
      <Paths label={`${plural(songs.ambiguous, "song")} matching several files equally well`} paths={report.ambiguous} />
      {(songs.missing > 0 || songs.ambiguous > 0) && (
        <p className="mt-2 text-xs text-muted">Their listens are kept, and join their songs once those are in the library.</p>
      )}
    </>
  );
}

export function NamidaImportDialog({ drive, onClose }: { drive: string; onClose: () => void }) {
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [report, setReport] = useState<NamidaReport | null>(null);
  const [prefix, setPrefix] = useState("");
  const [checked, setChecked] = useState("");
  const [useSettings, setUseSettings] = useState(true);
  const { busy, error, run } = useSubmit();

  const preview = (f: File, p = prefix) =>
    void run(async () => {
      setReport(await api.importNamida(drive, f, { commit: false, prefix: p.trim(), settings: true }));
      setChecked(p.trim());
    });
  const commit = () =>
    void run(async () => {
      if (!file) return;
      setReport(await api.importNamida(drive, file, { commit: true, prefix: prefix.trim(), settings: useSettings }));
      await queryClient.invalidateQueries({ queryKey: ["music", drive] });
    });

  const done = report?.imported;
  const changes = Object.entries(report?.settings_changes ?? {});
  return (
    <Dialog title={done ? "Imported from Namida" : "Import a Namida backup"} onClose={onClose} wide>
      {!report && (
        <div className="space-y-3 text-sm">
          <p>
            Brings Namida's listening history, queues, favourites, playlists and settings into this library. Make a backup in Namida (Settings › Backup &amp; restore) and choose the zip here.
          </p>
          <p className="text-muted">
            Namida knows songs by where they were on the phone, so each is matched to a song here by its path, else its file name, else its size and length. You'll see how many matched before anything is imported.
          </p>
          <input
            ref={input}
            type="file"
            accept=".zip,application/zip"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              if (f) {
                setFile(f);
                preview(f);
              }
            }}
          />
          <Button variant="primary" data-autofocus disabled={busy} onClick={() => input.current?.click()}>
            <Upload size={15} aria-hidden="true" />
            {busy ? `Reading ${file?.name ?? "the backup"}…` : "Choose the backup"}
          </Button>
        </div>
      )}

      {report && done && (
        <div className="space-y-3 text-sm">
          <p>
            {[plural(done.plays, "listen"), plural(done.queues, "queue"), plural(done.favourites, "favourite"), plural(done.playlists, "playlist")].join(", ")} added
            {done.days > 0 && `, and the listening time of ${plural(done.days, "day")}`}.
          </p>
          {report.plays.missing + report.plays.ambiguous > 0 && (
            <p className="text-muted">
              {plural(report.plays.missing + report.plays.ambiguous, "listen")} of songs not in the library are kept, and join their songs once those are added.
            </p>
          )}
          <p className="text-muted">The mixes on the Home page are made from it now.</p>
        </div>
      )}

      {report && !done && (
        <>
          <Report report={report} />
          <form
            className="mt-5 space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (file) preview(file);
            }}
          >
            <div className="flex items-end gap-2">
              <div className="min-w-0 flex-1">
                <Field
                  label="Folders above Namida's"
                  hint="If the phone's Songs/a.mp3 is Music/Songs/a.mp3 here, enter Music. Only needed when the same path is in several places."
                  value={prefix}
                  maxLength={1000}
                  placeholder="None"
                  onChange={(e) => setPrefix(e.target.value)}
                />
              </div>
              {prefix.trim() !== checked && <Button type="submit" disabled={busy}>Check again</Button>}
            </div>
          </form>
          {changes.length > 0 && (
            <label className="mt-4 flex items-start gap-2.5 text-sm">
              <input type="checkbox" checked={useSettings} onChange={(e) => setUseSettings(e.target.checked)} className="mt-0.5" />
              <span>
                Use Namida's settings for this library
                <span className="mt-1 block text-xs text-muted">
                  {changes.map(([k, v]) => (
                    <span key={k} className="block">{SETTING_NAMES[k as keyof MusicSettings] ?? k}: {settingValue(k, v)}</span>
                  ))}
                </span>
              </span>
            </label>
          )}
        </>
      )}

      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        {done ? (
          <Button variant="primary" onClick={onClose}>Done</Button>
        ) : (
          <>
            <Button onClick={onClose}>Cancel</Button>
            {report && (
              <Button variant="primary" disabled={busy || prefix.trim() !== checked} onClick={commit}>
                {busy ? "Importing…" : "Import"}
              </Button>
            )}
          </>
        )}
      </DialogActions>
    </Dialog>
  );
}
