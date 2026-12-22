import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Folder, FolderPlus, Plus, Upload, X } from "lucide-react";
import { useRef, useState, type KeyboardEvent } from "react";

import { api, type MusicSettings } from "../api";
import { arrowKeys, Button, Dialog, DialogActions, ErrorNote, ICON_BUTTON, useListFocus, useSubmit } from "../components/ui";
import { NamidaImportDialog } from "./NamidaImport";

const DEFAULTS: MusicSettings = {
  folders: [],
  artist_separators: [";", " feat. ", " ft. ", " feat ", " ft "],
  artist_keep: [],
  genre_separators: [";", ",", "/"],
  min_duration: 5,
  min_size: 100 * 1024,
  listen_seconds: 40,
  listen_percent: 40,
  top_recents_days: 3,
  mix_length: 50,
};

/** How the library's folders name the top of the drive, which has no id. */
const ROOT = "";

/** A chosen folder's place in the drive, "Music / Albums", from its own listing. */
function FolderName({ drive, id }: { drive: string; id: string }) {
  const listing = useQuery({ queryKey: ["nodes", drive, id], queryFn: () => api.list(drive, id), enabled: id !== ROOT });
  if (id === ROOT) return <span>All of {drive}</span>;
  if (listing.error) return <span className="text-danger">A folder that no longer exists</span>;
  if (!listing.data) return <span className="text-muted">Loading…</span>;
  return <span>{listing.data.path.map((c) => c.name).join(" / ")}</span>;
}

/** Walks the drive's folders to pick one more. */
function FolderPicker({ drive, chosen, onPick, onCancel }: {
  drive: string; chosen: string[]; onPick: (id: string) => void; onCancel: () => void;
}) {
  const [at, setAt] = useState<string | null>(null);
  const listing = useQuery({ queryKey: ["nodes", drive, at], queryFn: () => api.list(drive, at) });
  const folders = listing.data?.entries.filter((e) => e.kind === "dir") ?? [];
  const crumbs = listing.data?.path ?? [];
  const id = at ?? ROOT;
  const list = useRef<HTMLUListElement>(null);
  useListFocus(list, at, listing.isSuccess);
  return (
    <div className="rounded-xl border border-line bg-paper p-3">
      <nav aria-label="Folder" className="flex flex-wrap items-center gap-1 text-sm">
        <button type="button" className="rounded px-1 py-0.5 hover:bg-ink/5" onClick={() => setAt(null)}>
          {drive}
        </button>
        {crumbs.map((c) => (
          <span key={c.id} className="flex items-center gap-1">
            <ChevronRight size={14} className="text-muted" aria-hidden="true" />
            <button type="button" className="rounded px-1 py-0.5 hover:bg-ink/5" onClick={() => setAt(c.id)}>
              {c.name}
            </button>
          </span>
        ))}
      </nav>
      <ul
        ref={list}
        aria-label="Folders"
        tabIndex={-1}
        data-autofocus
        onKeyDown={(e) => {
          if ((e.key === "ArrowLeft" || e.key === "Backspace") && at !== null && listing.data) {
            e.preventDefault();
            setAt(crumbs.length > 1 ? crumbs[crumbs.length - 2].id : null);
          } else arrowKeys(e, "list");
        }}
        className="mt-2 h-44 overflow-y-auto"
      >
        {listing.isPending && <li className="p-2 text-sm text-muted">Loading…</li>}
        {listing.data && folders.length === 0 && <li className="p-2 text-sm text-muted">No folders in here.</li>}
        {folders.map((f) => (
          <li key={f.id}>
            <button
              type="button"
              onClick={() => setAt(f.id)}
              className="flex w-full items-center gap-2.5 rounded-md px-2 py-1.5 text-left text-sm hover:bg-ink/5"
            >
              <Folder size={16} className="shrink-0 fill-current text-muted" aria-hidden="true" />
              <span className="truncate">{f.name}</span>
            </button>
          </li>
        ))}
      </ul>
      <div className="mt-2 flex justify-end gap-2">
        <Button size="sm" onClick={onCancel}>Cancel</Button>
        <Button size="sm" variant="primary" disabled={chosen.includes(id)} onClick={() => onPick(id)}>
          <FolderPlus size={15} aria-hidden="true" />
          {chosen.includes(id) ? "Added already" : at === null ? "Add the whole drive" : `Add ${crumbs[crumbs.length - 1]?.name ?? "folder"}`}
        </Button>
      </div>
    </div>
  );
}

/** Spaces matter in a separator (" feat. "), so they are shown. */
const shown = (sep: string) => sep.replace(/ /g, "␣");

function Separators({ label, hint, value, onChange }: {
  label: string; hint: string; value: string[]; onChange: (value: string[]) => void;
}) {
  const [typed, setTyped] = useState("");
  const add = () => {
    if (typed && !value.includes(typed)) onChange([...value, typed]);
    setTyped("");
  };
  return (
    <div className="space-y-1.5">
      <p className="text-sm font-medium">{label}</p>
      <div className="flex flex-wrap gap-1.5">
        {value.map((sep) => (
          <span key={sep} className="inline-flex h-7 items-center gap-1 rounded-md border border-line bg-paper pl-2 pr-1 font-mono text-[13px]">
            {shown(sep)}
            <button type="button" aria-label={`Remove “${sep}”`} onClick={() => onChange(value.filter((s) => s !== sep))} className="rounded p-0.5 text-muted hover:text-ink">
              <X size={12} aria-hidden="true" />
            </button>
          </span>
        ))}
        <span className="inline-flex items-center gap-1">
          <input
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => {
              if (e.key === "Enter") {
                e.preventDefault();
                add();
              }
            }}
            onBlur={add}
            maxLength={20}
            aria-label={`Add to ${label.toLowerCase()}`}
            placeholder="Add…"
            className="h-7 w-24 rounded-md border border-line bg-paper px-2 font-mono text-[13px] placeholder:font-sans placeholder:text-muted focus:border-accent"
          />
          <button type="button" onClick={add} disabled={!typed} aria-label="Add" className={`${ICON_BUTTON} !h-7 !w-7`}>
            <Plus size={14} aria-hidden="true" />
          </button>
        </span>
      </div>
      <p className="text-xs text-muted">{hint}</p>
    </div>
  );
}

/**
 * Sets up a drive's music library, or changes it: the folders it covers and
 * how tags are split. New songs' tags can be read straight after.
 */
export function LibraryDialog({ drive, settings, onClose }: { drive: string; settings: MusicSettings | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const creating = settings === null;
  const [form, setForm] = useState<MusicSettings>(settings ?? DEFAULTS);
  const [keep, setKeep] = useState((settings ?? DEFAULTS).artist_keep.join("\n"));
  const [picking, setPicking] = useState(creating);
  const [read, setRead] = useState(true);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [importing, setImporting] = useState(false);
  const { busy, error, run } = useSubmit();
  const set = (patch: Partial<MusicSettings>) => setForm((f) => ({ ...f, ...patch }));

  const done = async () => {
    await queryClient.invalidateQueries({ queryKey: ["music", drive] });
    onClose();
  };

  return (
    <Dialog title={creating ? "Set up the music library" : "Music library"} onClose={onClose}>
      <form
        className="space-y-5"
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () => {
            const artist_keep = keep.split("\n").map((k) => k.trim()).filter(Boolean);
            const overview = await api.saveMusic(drive, { ...form, artist_keep });
            if (read && overview.counts && overview.counts.untagged > 0) await api.startScan(drive, null);
            await done();
          });
        }}
      >
        <div className="space-y-2">
          <p className="text-sm text-muted">
            Songs in these folders, and all the folders inside them, make up the library. Nothing is moved or copied.
          </p>
          {form.folders.length > 0 && (
            <ul className="divide-y divide-line rounded-xl border border-line">
              {form.folders.map((id) => (
                <li key={id} className="flex items-center gap-2.5 py-1.5 pl-3 pr-1.5 text-sm">
                  <Folder size={16} className="shrink-0 fill-current text-muted" aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">
                    <FolderName drive={drive} id={id} />
                  </span>
                  <button type="button" aria-label="Remove this folder" title="Remove" onClick={() => set({ folders: form.folders.filter((f) => f !== id) })} className={ICON_BUTTON}>
                    <X size={15} aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          )}
          {picking ? (
            <FolderPicker
              drive={drive}
              chosen={form.folders}
              onPick={(id) => {
                set({ folders: [...form.folders, id] });
                setPicking(false);
              }}
              onCancel={() => setPicking(false)}
            />
          ) : (
            <Button size="sm" data-autofocus onClick={() => setPicking(true)}>
              <FolderPlus size={15} aria-hidden="true" />
              Add a folder
            </Button>
          )}
        </div>

        <details className="group rounded-xl border border-line px-3 py-2">
          <summary className="text-sm font-medium">How tags are read</summary>
          <div className="space-y-4 pb-2 pt-3">
            <Separators
              label="Split artists on"
              hint="“A; B” and “A feat. B” become two artists. ␣ is a space."
              value={form.artist_separators}
              onChange={(artist_separators) => set({ artist_separators })}
            />
            <div className="space-y-1.5">
              <label htmlFor="keep" className="block text-sm font-medium">Never split</label>
              <textarea
                id="keep"
                value={keep}
                onChange={(e) => setKeep(e.target.value)}
                rows={2}
                placeholder={"AC/DC\nSimon & Garfunkel"}
                className="w-full rounded-lg border border-line bg-paper px-3 py-2 text-sm placeholder:text-muted focus:border-accent"
              />
              <p className="text-xs text-muted">One artist per line, kept whole whatever separators they contain.</p>
            </div>
            <Separators
              label="Split genres on"
              hint="“Rock; Pop” is in both genres."
              value={form.genre_separators}
              onChange={(genre_separators) => set({ genre_separators })}
            />
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1.5 text-sm">
                <span className="block font-medium">Shortest song</span>
                <span className="flex items-center gap-2">
                  <input
                    type="number"
                    min={0}
                    max={3600}
                    value={form.min_duration}
                    onChange={(e) => set({ min_duration: Math.max(0, Number(e.target.value) || 0) })}
                    className="h-9 w-20 rounded-lg border border-line bg-paper px-2 focus:border-accent"
                  />
                  <span className="text-muted">seconds</span>
                </span>
              </label>
              <label className="space-y-1.5 text-sm">
                <span className="block font-medium">Smallest file</span>
                <span className="flex items-center gap-2">
                  <input
                    type="number"
                    min={0}
                    max={102400}
                    value={Math.round(form.min_size / 1024)}
                    onChange={(e) => set({ min_size: Math.max(0, Number(e.target.value) || 0) * 1024 })}
                    className="h-9 w-20 rounded-lg border border-line bg-paper px-2 focus:border-accent"
                  />
                  <span className="text-muted">KB</span>
                </span>
              </label>
            </div>
            <div className="space-y-1.5 text-sm">
              <span className="block font-medium">Counts as a listen after</span>
              <span className="flex flex-wrap items-center gap-2">
                <input
                  type="number"
                  min={1}
                  max={3600}
                  aria-label="Seconds heard"
                  value={form.listen_seconds}
                  onChange={(e) => set({ listen_seconds: Math.min(3600, Math.max(1, Number(e.target.value) || 1)) })}
                  className="h-9 w-20 rounded-lg border border-line bg-paper px-2 focus:border-accent"
                />
                <span className="text-muted">seconds or</span>
                <input
                  type="number"
                  min={1}
                  max={100}
                  aria-label="Percent of the song heard"
                  value={form.listen_percent}
                  onChange={(e) => set({ listen_percent: Math.min(100, Math.max(1, Number(e.target.value) || 1)) })}
                  className="h-9 w-16 rounded-lg border border-line bg-paper px-2 focus:border-accent"
                />
                <span className="text-muted">% of the song, whichever comes first</span>
              </span>
              <p className="text-xs text-muted">Only time actually heard counts: skipping ahead doesn't.</p>
            </div>
          </div>
        </details>

        <details className="group rounded-xl border border-line px-3 py-2">
          <summary className="text-sm font-medium">Mixes</summary>
          <div className="grid grid-cols-2 gap-3 pb-2 pt-3">
            <label className="space-y-1.5 text-sm">
              <span className="block font-medium">Top Recents covers</span>
              <span className="flex items-center gap-2">
                <input
                  type="number"
                  min={1}
                  max={60}
                  value={form.top_recents_days}
                  onChange={(e) => set({ top_recents_days: Math.min(60, Math.max(1, Number(e.target.value) || 1)) })}
                  className="h-9 w-20 rounded-lg border border-line bg-paper px-2 focus:border-accent"
                />
                <span className="text-muted">days</span>
              </span>
            </label>
            <label className="space-y-1.5 text-sm">
              <span className="block font-medium">Supremacy holds</span>
              <span className="flex items-center gap-2">
                <input
                  type="number"
                  min={10}
                  max={500}
                  value={form.mix_length}
                  onChange={(e) => set({ mix_length: Math.min(500, Math.max(10, Number(e.target.value) || 10)) })}
                  className="h-9 w-20 rounded-lg border border-line bg-paper px-2 focus:border-accent"
                />
                <span className="text-muted">songs</span>
              </span>
            </label>
          </div>
        </details>

        {!creating && (
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span className="text-muted">Coming from Namida? Bring its history, queues and playlists.</span>
            <Button size="sm" onClick={() => setImporting(true)}>
              <Upload size={14} aria-hidden="true" />
              Import a Namida backup
            </Button>
          </div>
        )}

        <label className="flex items-start gap-2.5 text-sm">
          <input type="checkbox" checked={read} onChange={(e) => setRead(e.target.checked)} className="mt-0.5" />
          <span>
            Read the details of songs that have none
            <span className="block text-xs text-muted">
              Titles, artists, albums and covers come from the songs themselves. The server fetches the start and end of each from Telegram, usually a few hundred KB.
            </span>
          </span>
        </label>

        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          {!creating && (
            confirmRemove ? (
              <Button
                variant="danger"
                disabled={busy}
                className="mr-auto"
                onClick={() => void run(async () => {
                  await api.removeMusic(drive);
                  await done();
                })}
              >
                Turn off the library
              </Button>
            ) : (
              <Button className="mr-auto" onClick={() => setConfirmRemove(true)}>Turn off…</Button>
            )
          )}
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" disabled={busy || form.folders.length === 0}>
            {busy ? "Saving…" : creating ? "Create library" : "Save"}
          </Button>
        </DialogActions>
      </form>
      {importing && <NamidaImportDialog drive={drive} onClose={() => setImporting(false)} />}
    </Dialog>
  );
}
