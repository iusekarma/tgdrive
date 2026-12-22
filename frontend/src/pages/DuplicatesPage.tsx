import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, Copy, FolderOpen, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api, type DuplicateGroup, type SearchResult } from "../api";
import { HashDialog } from "../components/driveDialogs";
import { Thumb } from "../components/listing";
import { Dock, Page, Toast, Topbar } from "../components/shell";
import { Button, ErrorNote, ICON_BUTTON } from "../components/ui";
import { Viewer } from "../components/viewer";
import { driveUrl, formatDate, formatSize, previewKind } from "../format";

/** Groups shown at first, and added by each "Show more". */
const STEP = 100;

const files = (n: number) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;
const locationOf = (drive: string, e: SearchResult) => [drive, ...e.path.map((c) => c.name)].join(" › ");

/** A drive's files that have the same contents as another, to move the extra
 * copies to the trash. One copy of each can't be selected, so none is lost. */
export default function DuplicatesPage() {
  const { drive = "" } = useParams();
  return <Duplicates key={drive} drive={drive} />;
}

function Duplicates({ drive }: { drive: string }) {
  const queryClient = useQueryClient();
  const [limit, setLimit] = useState(STEP);
  // Under "nodes", so anything moved, renamed or deleted refreshes it.
  const found = useQuery({
    queryKey: ["nodes", drive, "duplicates", limit],
    queryFn: () => api.duplicates(drive, limit),
    placeholderData: keepPreviousData,
  });
  const hashes = useQuery({
    queryKey: ["hashes", drive],
    queryFn: () => api.hashes(drive),
    staleTime: 0,
    refetchInterval: (query) => {
      const state = query.state.data?.job?.state;
      return state === "running" || state === "waiting" ? 2000 : false;
    },
  });
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [hashing, setHashing] = useState(false);
  const [viewing, setViewing] = useState<{ entry: SearchResult; group: DuplicateGroup } | null>(null);
  const [trashed, setTrashed] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Files hashed since may be copies too.
  const unhashed = hashes.data?.unhashed.files;
  const before = useRef(unhashed);
  useEffect(() => {
    if (before.current !== undefined && unhashed !== before.current) {
      void queryClient.invalidateQueries({ queryKey: ["nodes", drive, "duplicates"] });
    }
    before.current = unhashed;
  }, [unhashed, drive, queryClient]);

  const d = found.data;
  const groups = d?.groups ?? [];
  const chosen = groups.flatMap((g) => g.entries.filter((e) => selected.has(e.id)));
  const chosenSize = chosen.reduce((sum, e) => sum + e.size, 0);
  const job = hashes.data?.job;
  const working = job?.state === "running" || job?.state === "waiting";
  const unknown = hashes.data?.twins.files ?? 0;

  function toggle(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  /** Selects every copy shown but one of each: the first uploaded, or the last. */
  function selectExtras(keep: "oldest" | "newest") {
    setSelected(
      new Set(groups.flatMap((g) => (keep === "oldest" ? g.entries.slice(1) : g.entries.slice(0, -1)).map((e) => e.id))),
    );
  }

  async function run(what: () => Promise<void>) {
    setError(null);
    setBusy(true);
    try {
      await what();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["nodes", drive] }),
      queryClient.invalidateQueries({ queryKey: ["trash", drive] }),
    ]);
    setBusy(false);
  }

  const trash = () =>
    run(async () => {
      const ids = chosen.map((e) => e.id);
      await api.trashDuplicates(drive, ids);
      setSelected(new Set());
      setTrashed(ids);
    });

  const undo = (ids: string[]) =>
    run(async () => {
      await api.restore(drive, ids);
      setTrashed(null);
    });

  return (
    <>
      <Page>
        <Topbar>
          <Link to={driveUrl(drive)} className={ICON_BUTTON} aria-label={`Back to ${drive}`} title={`Back to ${drive}`}>
            <ChevronLeft size={18} aria-hidden="true" />
          </Link>
          <span className="min-w-0 truncate px-1 text-[15px] font-semibold tracking-tight">Duplicate files</span>
        </Topbar>
        <main className="mx-auto w-full max-w-5xl space-y-4 px-4 pb-24 pt-4 @3xl:px-8">
          {(unknown > 0 || working) && (
            <div className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-ink/4 px-3 py-2 text-sm">
              <p className="min-w-0 flex-1 basis-64">
                {working
                  ? "Older files are being hashed. Copies show here as they are found."
                  : `${files(unknown)} could also be ${unknown === 1 ? "a copy" : "copies"}, but ${unknown === 1 ? "has" : "have"} to be hashed first to tell.`}
              </p>
              <Button size="sm" onClick={() => setHashing(true)}>
                {working ? "Progress" : "Hash them"}
              </Button>
            </div>
          )}
          <ErrorNote>{error ?? found.error?.message ?? hashes.error?.message}</ErrorNote>
          {!d ? (
            found.isPending && <p className="text-sm text-muted">Loading…</p>
          ) : d.total === 0 ? (
            <div className="flex flex-col items-center px-4 py-20 text-center">
              <span className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink/6 text-muted">
                <Copy size={22} aria-hidden="true" />
              </span>
              <p className="mt-4 text-sm font-medium">No duplicates found</p>
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <p className="min-w-0 flex-1 basis-64 text-sm text-muted">
                  {files(d.copies)} could go with one copy of each kept, freeing {formatSize(d.wasted)}.
                </p>
                <Button size="sm" onClick={() => selectExtras("oldest")}>
                  Select all but the oldest
                </Button>
                <Button size="sm" onClick={() => selectExtras("newest")}>
                  Select all but the newest
                </Button>
              </div>
              {groups.map((g) => (
                <Group
                  key={g.entries[0].id}
                  drive={drive}
                  group={g}
                  selected={selected}
                  onToggle={toggle}
                  onOpen={(entry) => setViewing({ entry, group: g })}
                />
              ))}
              {d.total > groups.length && (
                <div className="flex justify-center">
                  <Button disabled={found.isFetching} onClick={() => setLimit(limit + STEP)}>
                    Show more ({(d.total - groups.length).toLocaleString()} left)
                  </Button>
                </div>
              )}
            </>
          )}
        </main>
        <Dock>
          {chosen.length > 0 ? (
            <Toast>
              <span>
                {files(chosen.length)} selected, {formatSize(chosenSize)}
              </span>
              <span className="flex items-center">
                <Button size="sm" onClick={() => setSelected(new Set())}>
                  Clear
                </Button>
                <Button size="sm" variant="danger" disabled={busy} onClick={() => void trash()}>
                  <Trash2 size={14} aria-hidden="true" />
                  Move to trash
                </Button>
              </span>
            </Toast>
          ) : (
            trashed && (
              <Toast>
                <span>{files(trashed.length)} moved to the trash</span>
                <span className="flex items-center">
                  <Button size="sm" disabled={busy} onClick={() => void undo(trashed)}>
                    Undo
                  </Button>
                  <Button size="sm" onClick={() => setTrashed(null)}>
                    Dismiss
                  </Button>
                </span>
              </Toast>
            )
          )}
        </Dock>
      </Page>
      {hashing && <HashDialog drive={drive} onClose={() => setHashing(false)} />}
      {viewing && (
        <Viewer
          drive={drive}
          entries={viewing.group.entries}
          nearby={viewing.group.entries}
          start={viewing.entry}
          locationOf={(e) => {
            const at = viewing.group.entries.find((x) => x.id === e.id);
            return at ? locationOf(drive, at) : drive;
          }}
          onClose={() => setViewing(null)}
        />
      )}
    </>
  );
}

function Group({
  drive,
  group,
  selected,
  onToggle,
  onOpen,
}: {
  drive: string;
  group: DuplicateGroup;
  selected: Set<string>;
  onToggle: (id: string) => void;
  onOpen: (entry: SearchResult) => void;
}) {
  const kept = group.entries.filter((e) => !selected.has(e.id)).length;
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-surface">
      <h2 className="border-b border-line bg-ink/3 px-3 py-1.5 text-[13px] text-muted">
        {group.entries.length} copies, {formatSize(group.size)} each
      </h2>
      <ul className="divide-y divide-line">
        {group.entries.map((e) => {
          const last = kept === 1 && !selected.has(e.id);
          return (
            <li key={e.id} className="flex items-center gap-3 px-3 py-2">
              <input
                type="checkbox"
                checked={selected.has(e.id)}
                disabled={last}
                onChange={() => onToggle(e.id)}
                aria-label={`Select ${e.name} in ${locationOf(drive, e)}`}
                title={last ? "The last copy is kept" : undefined}
                className="h-4 w-4 shrink-0 accent-accent"
              />
              <Thumb drive={drive} entry={e} />
              <div className="min-w-0 flex-1">
                {previewKind(e.name, e.size) ? (
                  <button type="button" onClick={() => onOpen(e)} className="block max-w-full truncate text-left text-sm hover:underline">
                    {e.name}
                  </button>
                ) : (
                  <p className="truncate text-sm">{e.name}</p>
                )}
                <p className="truncate text-xs text-muted">
                  {locationOf(drive, e)} · added {formatDate(e.created_at)}
                  {e.starred ? " · starred" : ""}
                </p>
              </div>
              <Link
                to={driveUrl(drive, e.path.at(-1)?.id)}
                className={ICON_BUTTON}
                aria-label={`Open the folder ${e.name} is in`}
                title="Open its folder"
              >
                <FolderOpen size={16} aria-hidden="true" />
              </Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
