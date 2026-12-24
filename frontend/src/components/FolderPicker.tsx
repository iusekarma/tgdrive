import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Folder, FolderPlus } from "lucide-react";
import { useRef, useState } from "react";

import { api } from "../api";
import { arrowKeys, Button, useListFocus } from "./ui";

/** The top of the drive, which has no id. */
export const ROOT = "";

/** A chosen folder's place in the drive, "Music / Albums", from its own listing. */
export function FolderName({ drive, id }: { drive: string; id: string }) {
  const listing = useQuery({ queryKey: ["nodes", drive, id], queryFn: () => api.list(drive, id), enabled: id !== ROOT });
  if (id === ROOT) return <span>All of {drive}</span>;
  if (listing.error) return <span className="text-danger">A folder that no longer exists</span>;
  if (!listing.data) return <span className="text-muted">Loading…</span>;
  return <span>{listing.data.path.map((c) => c.name).join(" / ")}</span>;
}

/** Walks the drive's folders to pick one that isn't `chosen`. `label`: what
 * picking a folder is called; its name is null for the whole drive. */
export function FolderPicker({ drive, chosen, label, onPick, onCancel }: {
  drive: string;
  chosen: string[];
  label: (name: string | null, chosen: boolean) => string;
  onPick: (id: string) => void;
  onCancel: () => void;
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
        <Button size="sm" variant="primary" disabled={chosen.includes(id) || !listing.data} onClick={() => onPick(id)}>
          <FolderPlus size={15} aria-hidden="true" />
          {label(at === null ? null : (crumbs[crumbs.length - 1]?.name ?? "folder"), chosen.includes(id))}
        </Button>
      </div>
    </div>
  );
}
