import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Folder } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";

import { api, type Entry } from "../api";
import { FolderSearchBox, FoundFolders, useFolderSearch } from "./folderSearch";
import { PicksSkeleton } from "./states";
import { arrowKeys, Button, Dialog, DialogActions, ErrorNote, Field, useListFocus, useSubmit } from "./ui";

/** One text field and a confirm button: used for "New folder" and "Rename". */
export function NameDialog({
  title,
  label,
  initial = "",
  action,
  busyAction,
  onClose,
  onSubmit,
}: {
  title: string;
  label: string;
  initial?: string;
  action: string;
  busyAction: string;
  onClose: () => void;
  onSubmit: (name: string) => Promise<void>;
}) {
  const [name, setName] = useState(initial);
  const { busy, error, setError, run } = useSubmit();

  function submit(e: FormEvent) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return setError("Enter a name.");
    if (trimmed.includes("/")) return setError("Names can't contain a slash.");
    void run(() => onSubmit(trimmed));
  }

  return (
    <Dialog title={title} onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <Field
          label={label}
          autoFocus
          required
          maxLength={255}
          value={name}
          onChange={(e) => setName(e.target.value)}
          onFocus={(e) => {
            // Preselect the name but not the extension, as file managers do.
            const dot = e.target.value.lastIndexOf(".");
            e.target.setSelectionRange(0, dot > 0 ? dot : e.target.value.length);
          }}
        />
        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" disabled={busy}>
            {busy ? busyAction : action}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}

function describe(entries: Entry[]): string {
  if (entries.length === 1) return entries[0].name;
  const folders = entries.filter((e) => e.kind === "dir").length;
  const files = entries.length - folders;
  const parts = [];
  if (files) parts.push(`${files} ${files === 1 ? "file" : "files"}`);
  if (folders) parts.push(`${folders} ${folders === 1 ? "folder" : "folders"}`);
  return parts.join(" and ");
}

export function DeleteNodeDialog({
  entries,
  onClose,
  onConfirm,
}: {
  entries: Entry[];
  onClose: () => void;
  onConfirm: () => Promise<void>;
}) {
  const { busy, error, run } = useSubmit();
  const anyFolder = entries.some((e) => e.kind === "dir");
  return (
    <Dialog title={`Delete ${describe(entries)} permanently?`} onClose={onClose}>
      <p className="text-sm text-muted">
        {anyFolder
          ? "Folders are deleted with everything inside them. "
          : ""}
        This skips the trash: the copies in your Telegram channel are deleted too, and it can't be undone.
      </p>
      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="danger" disabled={busy} onClick={() => void run(onConfirm)}>
          {busy ? "Deleting…" : "Delete permanently"}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

/** A small folder browser for choosing where to move something, with a search of all the drive's folders. */
export function MoveDialog({
  drive,
  entries,
  from,
  onClose,
  onMoved,
}: {
  drive: string;
  entries: Entry[];
  /** The folder the items are in; leave out when they come from several. */
  from?: string | null;
  onClose: () => void;
  onMoved: () => void;
}) {
  const [target, setTarget] = useState<string | null>(from ?? null);
  const listing = useQuery({ queryKey: ["nodes", drive, target], queryFn: () => api.list(drive, target) });
  const { busy, error, run } = useSubmit();

  // A folder that is being moved can't be the destination, so it isn't offered.
  const moving = new Set(entries.map((e) => e.id));
  const folders = listing.data?.entries.filter((e) => e.kind === "dir" && !moving.has(e.id)) ?? [];
  const crumbs = listing.data?.path ?? [];
  const here = crumbs.length > 0 ? crumbs[crumbs.length - 1].name : drive;
  const list = useRef<HTMLDivElement>(null);
  useListFocus(list, target, listing.isSuccess);

  // Nor can a folder inside one being moved.
  const search = useFolderSearch(drive, setTarget, (e) => !moving.has(e.id) && !e.path.some((c) => moving.has(c.id)));

  return (
    <Dialog title={`Move ${describe(entries)}`} onClose={onClose}>
      <div className="mb-3">
        <FolderSearchBox search={search} list={list} />
      </div>

      <nav aria-label="Destination" className="flex flex-wrap items-center gap-1 text-sm">
        <button type="button" className="rounded px-1 py-0.5 hover:bg-ink/5" onClick={() => search.open(null)}>
          {drive}
        </button>
        {crumbs.map((c) => (
          <span key={c.id} className="flex items-center gap-1">
            <ChevronRight size={14} className="text-muted" aria-hidden="true" />
            <button type="button" className="rounded px-1 py-0.5 hover:bg-ink/5" onClick={() => search.open(c.id)}>
              {c.name}
            </button>
          </span>
        ))}
      </nav>

      {/* Enter opens a folder; the left arrow or Backspace goes back up. */}
      <div
        ref={list}
        role="group"
        aria-label={search.on ? "Folders found" : `Folders in ${here}`}
        tabIndex={-1}
        data-autofocus
        onKeyDown={(e) => {
          if (!search.on && (e.key === "ArrowLeft" || e.key === "Backspace") && target !== null && listing.data) {
            e.preventDefault();
            setTarget(crumbs.length > 1 ? crumbs[crumbs.length - 2].id : null);
          } else arrowKeys(e, "list");
        }}
        className="mt-3 h-56 overflow-y-auto rounded-lg border border-line bg-paper p-1"
      >
        {search.on ? (
          <ul>
            <FoundFolders drive={drive} search={search} />
          </ul>
        ) : (
          <>
            {listing.isPending && <PicksSkeleton />}
            {listing.error && <p className="p-3 text-sm text-danger">{listing.error.message}</p>}
            {listing.data && folders.length === 0 && <p className="p-3 text-sm text-muted">No folders in here.</p>}
            <ul>
              {folders.map((f) => (
                <li key={f.id}>
                  <button
                    type="button"
                    onClick={() => setTarget(f.id)}
                    className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-sm hover:bg-ink/5"
                  >
                    <Folder size={16} className="shrink-0 fill-current text-muted" aria-hidden="true" />
                    <span className="truncate">{f.name}</span>
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>

      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button
          variant="primary"
          disabled={busy || target === from || !listing.data}
          onClick={() =>
            void run(async () => {
              await api.moveMany(
                drive,
                entries.map((e) => e.id),
                target,
              );
              onMoved();
            })
          }
        >
          {busy ? "Moving…" : `Move to ${here}`}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
