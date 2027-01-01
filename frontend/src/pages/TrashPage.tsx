import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Folder, RotateCcw, Trash2 } from "lucide-react";
import { useState } from "react";
import { useParams } from "react-router-dom";

import { api, type TrashEntry } from "../api";
import { DeleteNodeDialog } from "../components/fileDialogs";
import { SearchDrive } from "../components/finds";
import { Pages, usePage } from "../components/more";
import { PageHeader, Trail } from "../components/pageBars";
import { Dock, Main, Page, Toast, Topbar } from "../components/shell";
import { dimmed, Empty, RowsSkeleton } from "../components/states";
import { Button, Dialog, DialogActions, ErrorNote, ICON_BUTTON, useSubmit } from "../components/ui";
import { driveUrl, formatDate, formatSize } from "../format";

/** Items on a page. */
const SIZE = 50;

/** "in 12 days", "today". */
function untilText(at: number): string {
  const days = Math.ceil((at * 1000 - Date.now()) / 86_400_000);
  return days <= 0 ? "today" : days === 1 ? "tomorrow" : `in ${days} days`;
}

/** A drive's trash: what was deleted from it, to restore or delete for good. */
export default function TrashPage() {
  const { drive = "" } = useParams();
  return <Trash key={drive} drive={drive} />;
}

function Trash({ drive }: { drive: string }) {
  const queryClient = useQueryClient();
  const [page, go] = usePage();
  const trash = useQuery({
    queryKey: ["trash", drive, page],
    queryFn: () => api.trash(drive, (page - 1) * SIZE, SIZE),
    placeholderData: keepPreviousData,
  });
  // The items themselves, as they can be on other pages than the one shown.
  const [selected, setSelected] = useState<Map<string, TrashEntry>>(() => new Map());
  const [deleting, setDeleting] = useState<TrashEntry[] | null>(null);
  const [emptying, setEmptying] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const entries = trash.data?.entries ?? [];
  const total = trash.data?.total ?? 0;
  const chosen = [...selected.values()];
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
      setSelected(new Map());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't restore that.");
    }
    await refresh();
  }

  function toggle(e: TrashEntry) {
    setSelected((prev) => {
      const next = new Map(prev);
      if (!next.delete(e.id)) next.set(e.id, e);
      return next;
    });
  }

  return (
    <Page>
      <Topbar>
        <Trail steps={[{ name: drive, to: driveUrl(drive) }, { name: "Trash" }]} />
        <div className="ml-auto">
          <SearchDrive drive={drive} />
        </div>
      </Topbar>
      <Main narrow>
        <PageHeader
          title="Trash"
          actions={
            total > 0 && (
              <Button size="sm" variant="danger" onClick={() => setEmptying(true)}>
                <Trash2 size={14} aria-hidden="true" />
                Empty trash
              </Button>
            )
          }
        >
          <span className="truncate">{trash.isPending ? "Loading…" : `${total.toLocaleString()} ${total === 1 ? "item" : "items"}`}</span>
        </PageHeader>
        <p className="mb-4 mt-3 text-pretty text-sm text-muted">
          {days
            ? `Items in the trash are deleted permanently after ${days} ${days === 1 ? "day" : "days"}.`
            : "Items stay in the trash until you empty it."}{" "}
          Hold Shift when deleting to skip the trash.
        </p>
        <ErrorNote>{error ?? (trash.error ? trash.error.message : null)}</ErrorNote>
        {trash.isPending ? (
          <RowsSkeleton />
        ) : !trash.data ? null : total === 0 ? (
          <Empty title="The trash is empty" Icon={Trash2} />
        ) : (
          <div className="space-y-4">
            <ul className={`divide-y divide-line rounded-xl border border-line bg-surface ${dimmed(trash.isPlaceholderData)}`}>
              {entries.map((e) => (
                <li key={e.id} className="flex items-center gap-3 px-3 py-2">
                  <input
                    type="checkbox"
                    checked={selected.has(e.id)}
                    onChange={() => toggle(e)}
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
            <Pages page={page} size={SIZE} total={total} onGo={go} />
          </div>
        )}
      </Main>
      <Dock>
        {chosen.length > 0 && (
          <Toast>
            <span>{chosen.length.toLocaleString()} selected</span>
            <span className="flex items-center gap-1.5">
              <Button size="sm" onClick={() => setSelected(new Map())}>
                Clear
              </Button>
              <Button size="sm" onClick={() => void restore(chosen)}>
                <RotateCcw size={14} aria-hidden="true" />
                Restore
              </Button>
              <Button size="sm" variant="danger" onClick={() => setDeleting(chosen)}>
                <Trash2 size={14} aria-hidden="true" />
                Delete permanently
              </Button>
            </span>
          </Toast>
        )}
      </Dock>
      {deleting && (
        <DeleteNodeDialog
          entries={deleting}
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await api.removeMany(
              drive,
              deleting.map((e) => e.id),
            );
            setSelected(new Map());
            setDeleting(null);
            await refresh();
          }}
        />
      )}
      {emptying && (
        <EmptyTrashDialog
          count={total}
          onClose={() => setEmptying(false)}
          onConfirm={async () => {
            await api.emptyTrash(drive);
            setSelected(new Map());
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
        {count === 1 ? "The item" : `All ${count.toLocaleString()} items`} in the trash, and everything inside folders there, are deleted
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
