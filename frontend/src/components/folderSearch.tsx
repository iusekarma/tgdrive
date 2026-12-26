import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Folder, Search, X } from "lucide-react";
import { useEffect, useRef, useState, type RefObject } from "react";

import { api, type SearchResult } from "../api";
import { useFuzzySearch } from "../saved";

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

/** The box, with a switch for fuzzy search in it. Enter opens the best match, down goes into the `list`. */
export function FolderSearchBox({ search, list }: { search: FolderSearch; list: RefObject<HTMLElement | null> }) {
  const input = useRef<HTMLInputElement>(null);
  const { fuzzy } = search;
  return (
    <div className="relative">
      <Search size={15} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" aria-hidden="true" />
      <input
        ref={input}
        type="text"
        role="searchbox"
        aria-label="Search folders"
        placeholder="Search folders"
        maxLength={200}
        value={search.typed}
        onChange={(e) => search.type(e.target.value)}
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
        className="h-9 w-full rounded-lg border border-line bg-transparent pl-8 pr-16 text-base text-ink placeholder:text-muted hover:border-ink/25 focus:border-accent sm:text-sm"
      />
      <button
        type="button"
        aria-label="Fuzzy search"
        aria-pressed={fuzzy}
        title={`Fuzzy search is ${fuzzy ? "on" : "off"}: ${fuzzy ? "names close to what you type match too" : "words have to be in the name as typed"}`}
        // The cursor stays in the box.
        onMouseDown={(e) => e.preventDefault()}
        onClick={() => search.setFuzzy(!fuzzy)}
        className={`absolute right-8 top-1 inline-flex h-7 w-7 items-center justify-center rounded-md text-base leading-none transition-colors ${
          fuzzy ? "bg-accent/15 text-accent" : "text-muted hover:bg-ink/5 hover:text-ink"
        }`}
      >
        <span aria-hidden="true">≈</span>
      </button>
      {search.typed !== "" && (
        <button
          type="button"
          aria-label="Clear search"
          title="Clear search (Esc)"
          onClick={() => {
            search.clear();
            input.current?.focus();
          }}
          className="absolute right-1 top-1 inline-flex h-7 w-7 items-center justify-center rounded-md text-muted hover:bg-ink/5 hover:text-ink"
        >
          <X size={15} aria-hidden="true" />
        </button>
      )}
    </div>
  );
}

/** What was found, or how the search is going, as items for a <ul>. */
export function FoundFolders({ drive, search }: { drive: string; search: FolderSearch }) {
  if (search.error) return <li className="p-2 text-sm text-danger">{search.error.message}</li>;
  if (search.found.length === 0) return <li className="p-2 text-sm text-muted">{search.settled ? "No folders found." : "Searching…"}</li>;
  return (
    <>
      {search.found.map((f) => (
        <li key={f.id}>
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
