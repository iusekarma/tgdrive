import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, Copy, Folder, FolderOpen, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { api, type DuplicateGroup, type DuplicateScope, type SearchResult } from "../api";
import { HashDialog } from "../components/driveDialogs";
import { FolderDuplicates } from "../components/FolderDuplicates";
import { Thumb } from "../components/listing";
import { Dock, Page, Toast, Topbar } from "../components/shell";
import { Button, ErrorNote, ICON_BUTTON, Segmented } from "../components/ui";
import { Viewer } from "../components/viewer";
import { driveUrl, formatDate, formatSize, previewKind } from "../format";

/** Groups shown at first, and added by each "Show more". */
const STEP = 100;

const files = (n: number) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;
const locationOf = (drive: string, e: SearchResult) => [drive, ...e.path.map((c) => c.name)].join(" › ");

/** A drive's files that have the same contents as another: file by file, or
 * (`?view=folders`) the folders that have files in common. In the whole drive,
 * or in one folder (`?folder=`), with (`&elsewhere=1`) or without the copies
 * its files have outside it. */
export default function DuplicatesPage() {
  const { drive = "" } = useParams();
  return <Duplicates key={drive} drive={drive} />;
}

function Duplicates({ drive }: { drive: string }) {
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const view = params.get("view") === "folders" ? "folders" : "files";
  const folder = params.get("folder");
  const scope: DuplicateScope = { folder, elsewhere: folder !== null && params.get("elsewhere") === "1" };
  const listing = useQuery({
    queryKey: ["nodes", drive, folder],
    queryFn: () => api.list(drive, folder),
    enabled: folder !== null,
  });
  const path = folder !== null ? listing.data?.path : undefined;
  const folderName = path?.at(-1)?.name ?? "this folder";
  const change = (key: string, value: string | null) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value === null) next.delete(key);
        else next.set(key, value);
        return next;
      },
      { replace: true },
    );
  const hashes = useQuery({
    queryKey: ["hashes", drive],
    queryFn: () => api.hashes(drive),
    staleTime: 0,
    refetchInterval: (query) => {
      const state = query.state.data?.job?.state;
      return state === "running" || state === "waiting" ? 2000 : false;
    },
  });
  const [hashing, setHashing] = useState(false);

  // Files hashed since may be copies too.
  const unhashed = hashes.data?.unhashed.files;
  const before = useRef(unhashed);
  useEffect(() => {
    if (before.current !== undefined && unhashed !== before.current) {
      void queryClient.invalidateQueries({ queryKey: ["nodes", drive, "duplicates"] });
    }
    before.current = unhashed;
  }, [unhashed, drive, queryClient]);

  const job = hashes.data?.job;
  const working = job?.state === "running" || job?.state === "waiting";
  const unknown = hashes.data?.twins.files ?? 0;
  const note = (
    <>
      {folder !== null && (
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border border-line px-3 py-2 text-sm">
          <p className="flex min-w-0 flex-1 basis-64 items-center gap-2">
            <Folder size={16} className="shrink-0 text-muted" aria-hidden="true" />
            <span className="min-w-0 break-words">
              <span className="text-muted">Looking in </span>
              {path ? [drive, ...path.map((c) => c.name)].join(" › ") : folderName}
            </span>
          </p>
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              checked={scope.elsewhere}
              onChange={(e) => change("elsewhere", e.target.checked ? "1" : null)}
              className="h-4 w-4 shrink-0 accent-accent"
            />
            Include copies elsewhere in the drive
          </label>
          <Button size="sm" onClick={() => setParams(view === "folders" ? { view } : {})}>
            Look in whole drive
          </Button>
        </div>
      )}
      {(unknown > 0 || working) && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-ink/4 px-3 py-2 text-sm">
          <p className="min-w-0 flex-1 basis-64">
            {working
              ? "Older files are being hashed. Copies show here as they are found."
              : `${files(unknown)}${folder !== null ? " in the drive" : ""} could also be ${unknown === 1 ? "a copy" : "copies"}, but ${unknown === 1 ? "has" : "have"} to be hashed first to tell.`}
          </p>
          <Button size="sm" onClick={() => setHashing(true)}>
            {working ? "Progress" : "Hash them"}
          </Button>
        </div>
      )}
      <ErrorNote>{hashes.error?.message}</ErrorNote>
    </>
  );

  return (
    <>
      <Page>
        <Topbar>
          <Link
            to={driveUrl(drive, folder)}
            className={ICON_BUTTON}
            aria-label={`Back to ${folder !== null ? folderName : drive}`}
            title={`Back to ${folder !== null ? folderName : drive}`}
          >
            <ChevronLeft size={18} aria-hidden="true" />
          </Link>
          <span className="min-w-0 flex-1 truncate px-1 text-[15px] font-semibold tracking-tight">Duplicate files</span>
          <Segmented
            label="Show duplicates by"
            value={view}
            onChange={(v) => change("view", v === "folders" ? v : null)}
            options={[
              { value: "files", label: "Files" },
              { value: "folders", label: "Folders" },
            ]}
          />
        </Topbar>
        {view === "folders" ? (
          <FolderDuplicates key={folder} drive={drive} scope={scope} note={note} />
        ) : (
          <FileDuplicates key={`${folder} ${scope.elsewhere}`} drive={drive} scope={scope} folderName={folderName} note={note} />
        )}
      </Page>
      {hashing && <HashDialog drive={drive} onClose={() => setHashing(false)} />}
    </>
  );
}

/** Files with the same contents, in groups, to move the extra copies to the
 * trash. One copy of each can't be selected, so none is lost. */
function FileDuplicates({
  drive,
  scope,
  folderName,
  note,
}: {
  drive: string;
  scope: DuplicateScope;
  folderName: string;
  note: ReactNode;
}) {
  const queryClient = useQueryClient();
  const [limit, setLimit] = useState(STEP);
  // Under "nodes", so anything moved, renamed or deleted refreshes it.
  const found = useQuery({
    queryKey: ["nodes", drive, "duplicates", limit, scope],
    queryFn: () => api.duplicates(drive, limit, scope),
    placeholderData: keepPreviousData,
  });
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [viewing, setViewing] = useState<{ entry: SearchResult; group: DuplicateGroup } | null>(null);
  const [trashed, setTrashed] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const d = found.data;
  const groups = d?.groups ?? [];
  const chosen = groups.flatMap((g) => g.entries.filter((e) => selected.has(e.id)));
  const chosenSize = chosen.reduce((sum, e) => sum + e.size, 0);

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

  /** Copies in the same folder as an older one. The oldest in each folder stays, so copies in different folders do too. */
  const sameFolder = groups.flatMap((g) => {
    const seen = new Set<string | undefined>();
    return g.entries.filter((e) => {
      const parent = e.path.at(-1)?.id;
      if (seen.has(parent)) return true;
      seen.add(parent);
      return false;
    });
  });

  /** With copies from the whole drive shown: selects those in the folder, or those outside it. One of
   * each stays, so where every copy is in the folder, that is the first uploaded. */
  function selectWhere(where: "here" | "elsewhere") {
    const ids = groups.flatMap((g) => {
      const here = g.entries.filter((e) => e.path.some((c) => c.id === scope.folder));
      if (where === "elsewhere") return g.entries.filter((e) => !here.includes(e));
      return here.length < g.entries.length ? here : here.slice(1);
    });
    setSelected(new Set(ids.map((e) => e.id)));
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
      <main className="mx-auto w-full max-w-5xl space-y-4 px-4 pb-24 pt-4 @3xl:px-8">
        {note}
        <ErrorNote>{error ?? found.error?.message}</ErrorNote>
        {!d ? (
          found.isPending && <p className="text-sm text-muted">Loading…</p>
        ) : d.total === 0 ? (
          <div className="flex flex-col items-center px-4 py-20 text-center">
            <span className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink/6 text-muted">
              <Copy size={22} aria-hidden="true" />
            </span>
            <p className="mt-4 text-sm font-medium">No duplicates found{scope.folder && !scope.elsewhere ? " in here" : ""}</p>
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <p className="min-w-0 flex-1 basis-64 text-sm text-muted">
                {files(d.copies)} could go with one copy of each kept, freeing {formatSize(d.wasted)}.
              </p>
              <Button
                size="sm"
                disabled={sameFolder.length === 0}
                title={
                  sameFolder.length === 0
                    ? "None of the files shown have a copy in the same folder"
                    : "Keeps the oldest copy in each folder. Copies in different folders are not selected."
                }
                onClick={() => setSelected(new Set(sameFolder.map((e) => e.id)))}
              >
                Select extras in the same folder
              </Button>
              {scope.elsewhere ? (
                <>
                  <Button size="sm" className="max-w-full" onClick={() => selectWhere("here")}>
                    <span className="truncate">Select copies in {folderName}</span>
                  </Button>
                  <Button size="sm" onClick={() => selectWhere("elsewhere")}>
                    Select copies elsewhere
                  </Button>
                </>
              ) : (
                <>
                  <Button size="sm" onClick={() => selectExtras("oldest")}>
                    Select all but the oldest
                  </Button>
                  <Button size="sm" onClick={() => selectExtras("newest")}>
                    Select all but the newest
                  </Button>
                </>
              )}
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
