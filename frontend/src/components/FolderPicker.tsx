import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Folder, FolderPlus, X } from "lucide-react";
import { useRef, useState } from "react";

import { api } from "../api";
import { FolderSearchBox, FoundFolders, useFolderSearch } from "./folderSearch";
import { PicksSkeleton } from "./states";
import { arrowKeys, Button, ICON_BUTTON, useListFocus } from "./ui";

/** The top of the drive, which has no id. */
export const ROOT = "";

/** A chosen folder's place in the drive, "Music / Albums", from its own listing. */
export function FolderName({ drive, id }: { drive: string; id: string }) {
  const listing = useQuery({ queryKey: ["nodes", drive, id], queryFn: () => api.list(drive, id), enabled: id !== ROOT });
  if (id === ROOT) return <span>All of {drive}</span>;
  if (listing.error) return <span className="text-danger">A folder that no longer exists</span>;
  if (!listing.data) return <span role="status" aria-label="Loading" className="inline-block h-2.5 w-28 animate-pulse rounded bg-ink/8" />;
  return <span>{listing.data.path.map((c) => c.name).join(" / ")}</span>;
}

/** The folders chosen, each with a button to take it out. */
export function FolderList({ drive, folders, onChange }: { drive: string; folders: string[]; onChange: (folders: string[]) => void }) {
  if (folders.length === 0) return null;
  return (
    <ul className="divide-y divide-line rounded-xl border border-line">
      {folders.map((id) => (
        <li key={id} className="flex items-center gap-2.5 py-1.5 pl-3 pr-1.5 text-sm">
          <Folder size={16} className="shrink-0 fill-current text-muted" aria-hidden="true" />
          <span className="min-w-0 flex-1 truncate">
            <FolderName drive={drive} id={id} />
          </span>
          <button type="button" aria-label="Remove this folder" title="Remove" onClick={() => onChange(folders.filter((f) => f !== id))} className={ICON_BUTTON}>
            <X size={15} aria-hidden="true" />
          </button>
        </li>
      ))}
    </ul>
  );
}

/** Walks or searches the drive's folders to pick one that isn't `chosen`. `label`: what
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
  const search = useFolderSearch(drive, setAt);
  return (
    <div className="rounded-xl border border-line bg-paper p-3">
      <FolderSearchBox search={search} list={list} />
      <nav aria-label="Folder" className="mt-2 flex flex-wrap items-center gap-1 text-sm">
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
      <ul
        ref={list}
        aria-label={search.on ? "Folders found" : "Folders"}
        tabIndex={-1}
        data-autofocus
        onKeyDown={(e) => {
          if (!search.on && (e.key === "ArrowLeft" || e.key === "Backspace") && at !== null && listing.data) {
            e.preventDefault();
            setAt(crumbs.length > 1 ? crumbs[crumbs.length - 2].id : null);
          } else arrowKeys(e, "list");
        }}
        className="mt-2 h-44 overflow-y-auto"
      >
        {search.on ? (
          <FoundFolders drive={drive} search={search} />
        ) : (
          <>
            {listing.isPending && <li><PicksSkeleton /></li>}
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
          </>
        )}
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
