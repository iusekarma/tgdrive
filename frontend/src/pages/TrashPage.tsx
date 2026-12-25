import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Folder, RotateCcw, Trash2 } from "lucide-react";
import { useState } from "react";
import { useParams } from "react-router-dom";

import { api, type TrashEntry } from "../api";
import { DeleteNodeDialog } from "../components/fileDialogs";
import { SearchDrive } from "../components/finds";
import { Trail } from "../components/pageBars";
import { Page, Topbar } from "../components/shell";
import { Button, Dialog, DialogActions, ErrorNote, ICON_BUTTON, useSubmit } from "../components/ui";
import { driveUrl, formatDate, formatSize } from "../format";

/** "in 12 days", "today". */
function untilText(at: number): string {
  const days = Math.ceil((at * 1000 - Date.now()) / 86_400_000);
  return days <= 0 ? "today" : days === 1 ? "tomorrow" : `in ${days} days`;
}

/** A drive's trash: what was deleted from it, to restore or delete for good. */
export default function TrashPage() {
  const { drive = "" } = useParams();
  const queryClient = useQueryClient();
  const trash = useQuery({ queryKey: ["trash", drive], queryFn: () => api.trash(drive) });
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [deleting, setDeleting] = useState<TrashEntry[] | null>(null);
  const [emptying, setEmptying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const entries = trash.data?.entries ?? [];
  const chosen = entries.filter((e) => selected.has(e.id));
  const days = trash.data?.days ?? 0;

  async function refresh() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["trash", drive] }),
      queryClient.invalidateQueries({ queryKey: ["nodes", drive] }),
    ]);
  }

  async function restore(items: TrashEntry[]) {
    setError(null);
    try {
      await api.restore(
        drive,
        items.map((e) => e.id),
      );
      setSelected(new Set());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't restore that.");
    }
    await refresh();
  }

  function toggle(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  return (
    <Page>
      <Topbar>
        <Trail steps={[{ name: drive, to: driveUrl(drive) }, { name: "Trash" }]} />
        <div className="ml-auto flex items-center gap-1.5">
          {chosen.length === 0 && <SearchDrive drive={drive} />}
          {chosen.length > 0 && (
            <>
              <Button size="sm" onClick={() => void restore(chosen)}>
                <RotateCcw size={14} aria-hidden="true" />
                Restore {chosen.length}
              </Button>
              <Button size="sm" variant="danger" onClick={() => setDeleting(chosen)}>
                <Trash2 size={14} aria-hidden="true" />
                Delete {chosen.length} permanently
              </Button>
            </>
          )}
          {chosen.length === 0 && entries.length > 0 && (
            <Button size="sm" variant="danger" onClick={() => setEmptying(true)}>
              <Trash2 size={14} aria-hidden="true" />
              Empty trash
            </Button>
          )}
        </div>
      </Topbar>
      <main className="mx-auto w-full max-w-5xl px-4 pb-24 pt-6 @3xl:px-8">
        <h1 className="text-2xl font-semibold tracking-tight">Trash</h1>
        <p className="mb-4 mt-1 text-sm text-muted">
          {days
            ? `Items in the trash are deleted permanently after ${days} ${days === 1 ? "day" : "days"}.`
            : "Items stay in the trash until you empty it."}{" "}
          Hold Shift when deleting to skip the trash.
        </p>
        <ErrorNote>{error ?? (trash.error ? trash.error.message : null)}</ErrorNote>
        {trash.isPending ? (
          <p className="text-sm text-muted">Loading…</p>
        ) : entries.length === 0 ? (
          <div className="flex flex-col items-center px-4 py-20 text-center">
            <span className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink/6 text-muted">
              <Trash2 size={22} aria-hidden="true" />
            </span>
            <p className="mt-4 text-sm font-medium">The trash is empty</p>
          </div>
        ) : (
          <ul className="divide-y divide-line rounded-xl border border-line bg-surface">
            {entries.map((e) => (
              <li key={e.id} className="flex items-center gap-3 px-3 py-2">
                <input
                  type="checkbox"
                  checked={selected.has(e.id)}
                  onChange={() => toggle(e.id)}
                  aria-label={`Select ${e.name}`}
                  className="h-4 w-4 shrink-0 accent-accent"
                />
                {e.kind === "dir" ? (
                  <Folder size={18} className="shrink-0 text-muted" aria-hidden="true" />
                ) : (
                  <span className="w-[18px] shrink-0" aria-hidden="true" />
                )}
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm">{e.name}</p>
                  <p className="truncate text-xs text-muted">
                    From {[drive, ...e.path.map((c) => c.name)].join(" › ")} · deleted {formatDate(e.trashed_at)}
                    {e.kind === "file" ? ` · ${formatSize(e.size)}` : ""}
                    {e.expires_at ? ` · goes ${untilText(e.expires_at)}` : ""}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void restore([e])}
                  className={ICON_BUTTON}
                  aria-label={`Restore ${e.name}`}
                  title="Restore"
                >
                  <RotateCcw size={16} aria-hidden="true" />
                </button>
                <button
                  type="button"
                  onClick={() => setDeleting([e])}
                  className={`${ICON_BUTTON} hover:!text-danger`}
                  aria-label={`Delete ${e.name} permanently`}
                  title="Delete permanently"
                >
                  <Trash2 size={16} aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </main>
      {deleting && (
        <DeleteNodeDialog
          entries={deleting}
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await api.removeMany(
              drive,
              deleting.map((e) => e.id),
            );
            setSelected(new Set());
            setDeleting(null);
            await refresh();
          }}
        />
      )}
      {emptying && (
        <EmptyTrashDialog
          count={entries.length}
          onClose={() => setEmptying(false)}
          onConfirm={async () => {
            await api.emptyTrash(drive);
            setSelected(new Set());
            setEmptying(false);
            await refresh();
          }}
        />
      )}
    </Page>
  );
}

function EmptyTrashDialog({ count, onClose, onConfirm }: { count: number; onClose: () => void; onConfirm: () => Promise<void> }) {
  const { busy, error, run } = useSubmit();
  return (
    <Dialog title="Empty the trash?" onClose={onClose}>
      <p className="text-sm text-muted">
        {count === 1 ? "The item" : `All ${count} items`} in the trash, and everything inside folders there, are deleted
        permanently, with their copies in your Telegram channel. It can't be undone.
      </p>
      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="danger" disabled={busy} onClick={() => void run(onConfirm)}>
          {busy ? "Deleting…" : "Empty trash"}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
