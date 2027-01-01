import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Folder } from "lucide-react";
import { useEffect, useState, type RefObject } from "react";

import { api, type SearchResult } from "../api";
import { useFuzzySearch } from "../saved";
import { PlainSearchBox } from "./search";
import { dimmed, PicksSkeleton } from "./states";

export type FolderSearch = ReturnType<typeof useFolderSearch>;

/** A search of all the drive's folders, for a list to pick one in: the box is
 * FolderSearchBox, and FoundFolders stand in for the list while it is `on`.
 * `onOpen` is given the one picked; `offer` says which may be, if not all. */
export function useFolderSearch(drive: string, onOpen: (id: string | null) => void, offer?: (folder: SearchResult) => boolean) {
  const [typed, type] = useState("");
  const [query, setQuery] = useState("");
  const [fuzzy, setFuzzy] = useFuzzySearch();
  useEffect(() => {
    const timer = setTimeout(() => setQuery(typed.trim()), 250);
    return () => clearTimeout(timer);
  }, [typed]);
  const on = typed.trim() !== "";
  const results = useQuery({
    queryKey: ["nodes", drive, "search-folders", query, fuzzy],
    queryFn: () => api.searchFolders(drive, query, fuzzy),
    enabled: on && query !== "",
    placeholderData: keepPreviousData,
  });
  const all = results.data?.results ?? [];
  function clear() {
    type("");
    setQuery("");
  }
  return {
    typed,
    type,
    fuzzy,
    setFuzzy,
    on,
    clear,
    /** Goes to a folder (null: the top of the drive), ending the search. */
    open(id: string | null) {
      clear();
      onOpen(id);
    },
    found: offer ? all.filter(offer) : all,
    error: results.error,
    /** Whether what is shown is for what is typed now, not for what was before. */
    settled: query === typed.trim() && results.isSuccess && !results.isPlaceholderData,
  };
}

/** The box. Enter opens the best match, down goes into the `list`. */
export function FolderSearchBox({ search, list }: { search: FolderSearch; list: RefObject<HTMLElement | null> }) {
  return (
    <PlainSearchBox
      label="Search folders"
      value={search.typed}
      onChange={search.type}
      onClear={search.clear}
      fuzzy={search.fuzzy}
      onFuzzy={search.setFuzzy}
      busy={search.on && !search.settled && !search.error}
      onKeyDown={(e) => {
        if (e.key === "Escape" && search.typed !== "") {
          e.preventDefault();   // clears the box; the dialog stays open
          search.clear();
        } else if (e.key === "Enter" && !e.nativeEvent.isComposing) {
          e.preventDefault();   // a form this is in isn't sent
          if (search.on && search.settled && search.found.length > 0) {
            list.current?.focus();
            search.open(search.found[0].id);
          }
        } else if (e.key === "ArrowDown") {
          e.preventDefault();
          list.current?.querySelector<HTMLElement>("li button")?.focus();
        }
      }}
    />
  );
}

/** What was found, or how the search is going, as items for a <ul>. */
export function FoundFolders({ drive, search }: { drive: string; search: FolderSearch }) {
  if (search.error) return <li className="p-2 text-sm text-danger">{search.error.message}</li>;
  if (search.found.length === 0) return search.settled ? <li className="p-2 text-sm text-muted">No folders found.</li> : <li><PicksSkeleton /></li>;
  return (
    <>
      {search.found.map((f) => (
        <li key={f.id} className={dimmed(!search.settled)}>
          <button
            type="button"
            onClick={() => search.open(f.id)}
            className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-1.5 text-left text-sm hover:bg-ink/5"
          >
            <Folder size={16} className="shrink-0 fill-current text-muted" aria-hidden="true" />
            <span className="min-w-0">
              <span className="block truncate">{f.name}</span>
              <span className="block truncate text-xs text-muted">{[drive, ...f.path.map((c) => c.name)].join(" / ")}</span>
            </span>
          </button>
        </li>
      ))}
    </>
  );
}
