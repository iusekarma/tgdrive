import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Folder, FolderOpen, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { api, type DuplicateGroup, type DuplicateScope, type SearchResult } from "../api";
import { Breadcrumbs } from "../components/browserBars";
import { HashDialog } from "../components/driveDialogs";
import { SearchDrive } from "../components/finds";
import { FolderDuplicates } from "../components/FolderDuplicates";
import { Thumb } from "../components/listing";
import { Pages, usePage } from "../components/more";
import { PageHeader } from "../components/pageBars";
import { SimilarFiles } from "../components/SimilarFiles";
import { Dock, Main, Notice, Page, Toast, Topbar } from "../components/shell";
import { dimmed, Empty, RowsSkeleton } from "../components/states";
import { Button, ErrorNote, ICON_BUTTON, Segmented } from "../components/ui";
import { Viewer } from "../components/viewer";
import { Offer, useWork, WorkChip } from "../components/work";
import { driveUrl, formatDate, formatSize, previewKind } from "../format";

/** Groups on a page. */
const SIZE = 20;
/** Copies of a group shown at first: there can be hundreds. */
const FEW = 10;

const files = (n: number) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;
const locationOf = (drive: string, e: SearchResult) => [drive, ...e.path.map((c) => c.name)].join(" › ");

/** A drive's files that have the same contents as another: file by file, or
 * (`?view=folders`) the folders that have files in common; or (`?view=similar`)
 * photos and videos that only look alike. In the whole drive,
 * or in one folder (`?folder=`), with (`&elsewhere=1`) or without the copies
 * its files have outside it. */
export default function DuplicatesPage() {
  const { drive = "" } = useParams();
  return <Duplicates key={drive} drive={drive} />;
}

function Duplicates({ drive }: { drive: string }) {
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const asked = params.get("view");
  const view = asked === "folders" || asked === "similar" ? asked : "files";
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
        next.delete("page");   // it is of the list that was shown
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
  const unfinished = !!job && job.state !== "done";
  const work = useWork(drive, ["hashes"], job?.state);
  const unknown = hashes.data?.twins.files ?? 0;
  const note = (
    <>
      <PageHeader
        title="Duplicate files"
        actions={
          <Segmented
            label="Show duplicates by"
            value={view}
            onChange={(v) => change("view", v === "files" ? null : v)}
            options={[
              { value: "files", label: "Files" },
              { value: "folders", label: "Folders" },
              { value: "similar", label: "Similar" },
            ]}
          />
        }
      >
        <span className="truncate">{view === "folders" ? "Folders with files in common" : view === "similar" ? "Photos and videos that look alike" : "Files with the same contents"}, in {folder === null ? `all of ${drive}` : folderName}</span>
      </PageHeader>
      {folder !== null && (
        <Offer>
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
          <Button size="sm" onClick={() => setParams(view === "files" ? {} : { view })}>
            Look in whole drive
          </Button>
        </Offer>
      )}
      {view !== "similar" && (unknown > 0 || unfinished) && (
        <Offer>
          <p className="min-w-0 flex-1 basis-64">
            {unfinished
              ? "Older files are hashed to tell which are copies. Those show here as they are found."
              : `${files(unknown)}${folder !== null ? " in the drive" : ""} could also be ${unknown === 1 ? "a copy" : "copies"}, but ${unknown === 1 ? "has" : "have"} to be hashed first to tell.`}
          </p>
          {work.length > 0 ? (
            <WorkChip tasks={work} onDetails={() => setHashing(true)} />
          ) : (
            <Button size="sm" onClick={() => setHashing(true)}>
              {unfinished ? "Details" : "Hash them"}
            </Button>
          )}
        </Offer>
      )}
      <ErrorNote>{hashes.error?.message}</ErrorNote>
    </>
  );

  return (
    <>
      <Page>
        <Topbar>
          <div className="flex min-w-0 flex-1">
            <Breadcrumbs drive={drive} path={path ?? []} end="Duplicate files" />
          </div>
          <SearchDrive drive={drive} />
        </Topbar>
        {view === "folders" ? (
          <FolderDuplicates key={folder} drive={drive} scope={scope} note={note} />
        ) : view === "similar" ? (
          <SimilarFiles key={`${folder} ${scope.elsewhere}`} drive={drive} scope={scope} note={note} />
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
  const [page, go] = usePage();
  // Under "nodes", so anything moved, renamed or deleted refreshes it.
  const found = useQuery({
    queryKey: ["nodes", drive, "duplicates", page, scope],
    queryFn: () => api.duplicates(drive, (page - 1) * SIZE, SIZE, scope),
    placeholderData: keepPreviousData,
  });
  // The files themselves, as they can be on other pages than the one shown.
  const [selected, setSelected] = useState<Map<string, SearchResult>>(() => new Map());
  const [viewing, setViewing] = useState<{ entry: SearchResult; group: DuplicateGroup } | null>(null);
  const [trashed, setTrashed] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const d = found.data;
  const groups = d?.groups ?? [];
  const chosen = [...selected.values()];
  const chosenSize = chosen.reduce((sum, e) => sum + e.size, 0);

  function toggle(e: SearchResult) {
    setSelected((prev) => {
      const next = new Map(prev);
      if (!next.delete(e.id)) next.set(e.id, e);
      return next;
    });
  }

  /** Selects these of the files on this page, and no others on it. What is selected on other pages stays. */
  function selectHere(entries: SearchResult[]) {
    setSelected((prev) => {
      const next = new Map(prev);
      for (const e of groups.flatMap((g) => g.entries)) next.delete(e.id);
      for (const e of entries) next.set(e.id, e);
      return next;
    });
  }

  /** Selects every copy shown but one of each: the first uploaded, or the last. */
  function selectExtras(keep: "oldest" | "newest") {
    selectHere(groups.flatMap((g) => (keep === "oldest" ? g.entries.slice(1) : g.entries.slice(0, -1))));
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
    selectHere(groups.flatMap((g) => {
      const here = g.entries.filter((e) => e.path.some((c) => c.id === scope.folder));
      if (where === "elsewhere") return g.entries.filter((e) => !here.includes(e));
      return here.length < g.entries.length ? here : here.slice(1);
    }));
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
      setSelected(new Map());
      setTrashed(ids);
    });

  const undo = (ids: string[]) =>
    run(async () => {
      await api.restore(drive, ids);
      setTrashed(null);
    });

  return (
    <>
      <Main narrow className="space-y-4">
        {note}
        <ErrorNote>{error ?? found.error?.message}</ErrorNote>
        {!d ? (
          found.isPending && <RowsSkeleton />
        ) : d.total === 0 ? (
          <Empty title={`No duplicates found${scope.folder && !scope.elsewhere ? " in here" : ""}`} Icon={Copy} />
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <p className="min-w-0 flex-1 basis-64 text-sm text-muted">
                {files(d.copies)} could go with one copy of each kept, freeing {formatSize(d.wasted)}.
                {d.total > SIZE && " The buttons select on this page only."}
              </p>
              <Button
                size="sm"
                disabled={sameFolder.length === 0}
                title={
                  sameFolder.length === 0
                    ? "None of the files shown have a copy in the same folder"
                    : "Keeps the oldest copy in each folder. Copies in different folders are not selected."
                }
                onClick={() => selectHere(sameFolder)}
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
            <div className={`space-y-4 ${dimmed(found.isPlaceholderData)}`}>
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
            </div>
            <Pages page={page} size={SIZE} total={d.total} onGo={go} />
          </>
        )}
      </Main>
      <Dock>
        {chosen.length > 0 ? (
          <Toast>
            <span>
              {files(chosen.length)} selected, {formatSize(chosenSize)}
            </span>
            <span className="flex items-center gap-1.5">
              <Button size="sm" onClick={() => setSelected(new Map())}>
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
            <Notice busy={busy} onUndo={() => void undo(trashed)} onDismiss={() => setTrashed(null)}>
              {files(trashed.length)} moved to the trash
            </Notice>
          )
        )}
      </Dock>
      {viewing && (
        <Viewer
          drive={drive}
          entries={viewing.group.entries}
          nearby={viewing.group.entries}
          start={viewing.entry}
          pathOf={(e) => viewing.group.entries.find((x) => x.id === e.id)?.path ?? []}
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
  selected: Map<string, SearchResult>;
  onToggle: (entry: SearchResult) => void;
  onOpen: (entry: SearchResult) => void;
}) {
  const [all, setAll] = useState(false);
  const shown = all ? group.entries : group.entries.slice(0, FEW);
  const kept = group.entries.filter((e) => !selected.has(e.id)).length;
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-surface">
      <h2 className="border-b border-line bg-ink/3 px-3 py-1.5 text-[13px] text-muted">
        {group.entries.length} copies, {formatSize(group.size)} each
      </h2>
      <ul className="divide-y divide-line">
        {shown.map((e) => {
          const last = kept === 1 && !selected.has(e.id);
          return (
            <li key={e.id} className="flex items-center gap-3 px-3 py-2">
              <input
                type="checkbox"
                checked={selected.has(e.id)}
                disabled={last}
                onChange={() => onToggle(e)}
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
      {group.entries.length > shown.length && (
        <div className="flex justify-center border-t border-line py-2">
          <Button size="sm" onClick={() => setAll(true)}>
            Show all {group.entries.length.toLocaleString()}
          </Button>
        </div>
      )}
    </section>
  );
}
