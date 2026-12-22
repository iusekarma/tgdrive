import { useId, useState, type FormEvent } from "react";

import { api, type ImportMode, type LinkImport } from "../api";
import { formatSize } from "../format";
import { Button, Dialog, DialogActions, ErrorNote, useSubmit } from "./ui";

const MODES: { mode: ImportMode; label: string; text: string }[] = [
  {
    mode: "auto",
    label: "Let the server choose",
    text: "Big files go via the server's disk when there's room for them; the rest go straight to Telegram.",
  },
  {
    mode: "disk",
    label: "Via the server's disk",
    text: "Downloads at full speed to the server's disk while it's stored in Telegram from there, so the link is needed for less time. Needs room on disk for the whole file.",
  },
  {
    mode: "stream",
    label: "Straight to Telegram",
    text: "Sent on as it arrives, using no disk. It downloads only as fast as Telegram takes it (about 5 MB/s at most), so a link that expires soon may run out first.",
  },
];

/** What the server is doing with it now, in a few words. */
export function usingLabel(using: LinkImport["using"]): string {
  if (using === "disk") return "Via the server's disk";
  if (using === "stream") return "Straight to Telegram";
  return "Not chosen yet";
}

/** How a download from a link gets to Telegram: what the server chose, and why, with a way to change it. */
export function ModeDialog({ job, onClose }: { job: LinkImport; onClose: () => void }) {
  const [mode, setMode] = useState<ImportMode>(job.mode ?? "auto");
  const { busy, error, run } = useSubmit();
  const running = ["queued", "uploading", "finishing", "retrying"].includes(job.status);
  const name = useId();

  function submit(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      await api.setImportMode(job.id, mode);
      onClose();
    });
  }

  return (
    <Dialog title={`How ${job.name} gets to Telegram`} onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <div className="rounded-lg border border-line bg-paper px-3 py-2 text-sm">
          <p className="font-medium">Now: {usingLabel(job.using)}</p>
          {job.reason && <p className="mt-0.5 text-muted">{job.reason}</p>}
        </div>
        <fieldset className="space-y-2">
          <legend className="sr-only">How it gets to Telegram</legend>
          {MODES.map((option) => (
            <label
              key={option.mode}
              className={`flex cursor-pointer gap-3 rounded-lg border px-3 py-2.5 ${
                mode === option.mode ? "border-accent bg-accent/5" : "border-line hover:border-ink/25"
              }`}
            >
              <input
                type="radio"
                name={name}
                value={option.mode}
                checked={mode === option.mode}
                data-autofocus={mode === option.mode || undefined}
                onChange={() => setMode(option.mode)}
                className="mt-1 accent-accent"
              />
              <span>
                <span className="block text-sm font-medium">{option.label}</span>
                <span className="block text-[13px] text-muted">{option.text}</span>
              </span>
            </label>
          ))}
        </fieldset>
        {running && (
          <p className="text-[13px] text-muted">
            Changing it starts this download over the new way, from what is already stored; nothing stored is lost.
          </p>
        )}
        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" disabled={busy || mode === (job.mode ?? "auto")}>
            {busy ? "Saving…" : "Save"}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}

/** A new link for a download whose link stopped working: it goes on from what the server already has. */
export function RelinkDialog({ job, onClose }: { job: LinkImport; onClose: () => void }) {
  const id = useId();
  const [text, setText] = useState("");
  const { busy, error, setError, run } = useSubmit();
  const have = Math.max(job.on_disk ?? 0, job.stored);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!text.trim()) return setError("Paste the new link.");
    void run(async () => {
      await api.relinkImport(job.id, text);
      onClose();
    });
  }

  return (
    <Dialog title={`New link for ${job.name}`} onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        {(job.link_error || job.error) && (
          <p className="rounded-lg border border-brass/40 bg-brass/10 px-3 py-2 text-sm">{job.link_error ?? job.error}</p>
        )}
        <div className="space-y-1.5">
          <label htmlFor={id} className="block text-sm font-medium">
            Link or curl command
          </label>
          <textarea
            id={id}
            autoFocus
            data-autofocus
            rows={4}
            spellCheck={false}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="https://example.com/file.zip?token=…"
            className="w-full resize-y rounded-lg border border-line bg-paper px-3 py-2 font-mono text-[13px] leading-5 text-ink placeholder:text-muted hover:border-ink/25 focus:border-accent"
          />
          <p className="text-sm text-muted">
            It must be for the same file.{" "}
            {have > 0
              ? `The server already has ${formatSize(have)} of it, and asks the new link only for the rest.`
              : "Nothing of it was kept, so it starts from the beginning."}
          </p>
        </div>
        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" disabled={busy}>
            {busy ? "Starting…" : "Continue"}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}
