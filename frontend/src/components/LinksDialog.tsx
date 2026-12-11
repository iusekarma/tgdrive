import { FileUp } from "lucide-react";
import { useId, useRef, useState, type FormEvent } from "react";

import { Button, Dialog, DialogActions, ErrorNote, useSubmit } from "./ui";

/** Paste links, curl commands or magnet links for the server to download into this folder, or choose a .torrent file. */
export function LinksDialog({
  here,
  torrents,
  onClose,
  onSubmit,
  onTorrent,
}: {
  /** The folder's name, to say where the files go. */
  here: string;
  /** Whether the server can download torrents. */
  torrents: boolean;
  onClose: () => void;
  /** Resolves with why any line was left out. */
  onSubmit: (text: string) => Promise<string[]>;
  onTorrent: (file: File) => Promise<void>;
}) {
  const id = useId();
  const picker = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [skipped, setSkipped] = useState<string[]>([]);
  const { busy, error, setError, run } = useSubmit();

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!text.trim()) return setError("Paste at least one link.");
    void run(async () => {
      const left = await onSubmit(text);
      if (left.length === 0) return onClose();
      // Keep the dialog open to say what wasn't used; the rest has started.
      setSkipped(left);
      setText("");
    });
  }

  function picked(files: FileList | null) {
    const chosen = [...(files ?? [])];
    if (picker.current) picker.current.value = "";
    if (chosen.length === 0) return;
    void run(async () => {
      for (const file of chosen) await onTorrent(file);
      if (!text.trim()) onClose();
    });
  }

  return (
    <Dialog title="Add from links" onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <div className="space-y-1.5">
          <label htmlFor={id} className="block text-sm font-medium">
            {torrents ? "Links, curl commands or magnet links" : "Links or curl commands"}
          </label>
          <textarea
            id={id}
            autoFocus
            data-autofocus
            rows={7}
            spellCheck={false}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={"https://example.com/file.zip\ncurl 'https://example.com/get?id=1' -H 'cookie: …'"}
            className="w-full resize-y rounded-lg border border-line bg-paper px-3 py-2 font-mono text-[13px] leading-5 text-ink placeholder:text-muted hover:border-ink/25 focus:border-accent"
          />
          <p className="text-sm text-muted">
            One per line. The server downloads each one into {here}, so you can close this tab. For a download that
            needs you to be signed in, use your browser's <em>Copy as cURL</em> from the Network tab of its developer
            tools.
            {torrents && " Torrents download in full on the server, then are stored; nothing is seeded afterwards."}
          </p>
        </div>
        {skipped.length > 0 && (
          <div role="status" className="rounded-lg border border-brass/40 bg-brass/10 px-3 py-2 text-sm">
            <p>The rest started. These lines were left out:</p>
            <ul className="mt-1 list-disc space-y-0.5 pl-5 text-muted">
              {skipped.slice(0, 10).map((why, i) => (
                <li key={i} className="break-words">
                  {why}
                </li>
              ))}
              {skipped.length > 10 && <li>and {skipped.length - 10} more</li>}
            </ul>
          </div>
        )}
        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          {torrents && (
            <>
              <input
                ref={picker}
                type="file"
                accept=".torrent,application/x-bittorrent"
                multiple
                hidden
                onChange={(e) => picked(e.target.files)}
              />
              <Button className="mr-auto" disabled={busy} onClick={() => picker.current?.click()}>
                <FileUp size={16} aria-hidden="true" />
                .torrent file
              </Button>
            </>
          )}
          <Button onClick={onClose}>{skipped.length > 0 ? "Close" : "Cancel"}</Button>
          <Button variant="primary" type="submit" disabled={busy}>
            {busy ? "Starting…" : "Download"}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}
