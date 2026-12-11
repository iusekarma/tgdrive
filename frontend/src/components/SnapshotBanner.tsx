import { useQuery } from "@tanstack/react-query";
import { TriangleAlert } from "lucide-react";
import { useState } from "react";

import { api } from "../api";

/** How often the server is asked again. It checks the channel at most every 30 s itself. */
const POLL_MS = 60_000;

/**
 * Shown on every page while another server, sharing the channel, has stored
 * a snapshot of the database since this one did: this server then backs up
 * nothing until someone chooses which database to keep.
 */
export default function SnapshotBanner() {
  const status = useQuery({ queryKey: ["snapshot"], queryFn: api.snapshot, refetchInterval: POLL_MS });
  const [open, setOpen] = useState(false);
  const s = status.data;
  if (!s?.conflict) return null;
  return (
    <div role="alert" className="mx-2 mt-2 rounded-xl border border-danger/40 bg-danger/10 px-3 py-2 text-sm text-danger">
      <div className="flex items-start gap-2">
        <TriangleAlert size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
        <p className="min-w-0 flex-1">
          <strong>Not backed up.</strong> Another server has stored a newer snapshot in the channel.{" "}
          {s.unsaved
            ? "This server has changes that aren't in any snapshot, so it won't replace that one."
            : "Nothing here is unsaved: restart this server and it loads the newer one."}
        </p>
        <button type="button" className="shrink-0 underline underline-offset-2" onClick={() => setOpen(!open)}>
          {open ? "Hide" : "What to do"}
        </button>
      </div>
      {open && (
        <div className="mt-2 space-y-1 pl-6 text-ink">
          <p>Stop this server, then run one of these where it runs:</p>
          <p>
            <code className="rounded bg-surface px-1">python -m app.cli restore --overwrite</code> takes the channel's
            snapshot{s.unsaved ? ", and loses the changes made here" : ""}.
          </p>
          <p>
            <code className="rounded bg-surface px-1">python -m app.cli backup --force</code> replaces it with this
            server's database, and loses the other server's changes.
          </p>
          <p className="text-muted">
            In Docker: <code>docker compose run --rm tgdrive python -m app.cli …</code>.{" "}
            {`The channel's snapshot is ${s.pinned ?? "gone"}; this server's last was ${s.mine}.`}
          </p>
        </div>
      )}
    </div>
  );
}
