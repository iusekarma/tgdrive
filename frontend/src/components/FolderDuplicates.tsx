import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Folder, Folders, Merge } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api, type DuplicateScope, type Entry, type FolderPair, type MergeDone, type PairedFolder, type PlannedFile, type PlannedFiles } from "../api";
import { driveUrl, formatSize, previewKind } from "../format";
import { Thumb } from "./listing";
import { Dock, Toast } from "./shell";
import { Button, Dialog, DialogActions, ErrorNote, useSubmit } from "./ui";
import { Viewer } from "./viewer";

/** Pairs shown at first, and added by each "Show more". */
const STEP = 50;

const files = (n: number) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;
const idOf = (f: PairedFolder) => f.path.at(-1)?.id ?? null;
const placeOf = (drive: string, f: PairedFolder) => [drive, ...f.path.map((c) => c.name)].join(" › ");

/** What to call each of the two: their names, with as much of where they are as tells them apart. */
function namesOf(drive: string, pair: FolderPair): [string, string] {
  const [a, b] = pair.folders.map((f) => [drive, ...f.path.map((c) => c.name)]);
  for (let n = 1; ; n++) {
    const names: [string, string] = [a.slice(-n).join(" › "), b.slice(-n).join(" › ")];
    if (names[0] !== names[1] || n >= Math.max(a.length, b.length)) return names;
  }
}

/** Folders that have files in common, two by two, to merge one into the other
 * or only clear the copies out of one. */
export function FolderDuplicates({ drive, scope, note }: { drive: string; scope: DuplicateScope; note: ReactNode }) {
  const queryClient = useQueryClient();
  const [limit, setLimit] = useState(STEP);
  // Under "nodes", so anything moved, renamed or deleted refreshes it.
  const found = useQuery({
    queryKey: ["nodes", drive, "duplicates", "folders", limit, scope],
    queryFn: () => api.duplicateFolders(drive, limit, scope),
    placeholderData: keepPreviousData,
  });
  const [merging, setMerging] = useState<FolderPair | null>(null);
  const [done, setDone] = useState<{ result: MergeDone; text: string } | null>(null);
  const { busy, error, run } = useSubmit();

  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ["nodes", drive] }),
      queryClient.invalidateQueries({ queryKey: ["trash", drive] }),
    ]);
  const undo = (result: MergeDone) =>
    run(async () => {
      try {
        await api.undoMerge(drive, result);
        setDone(null);
      } finally {
        await refresh();
      }
    });

  const d = found.data;
  return (
    <>
      <main className="mx-auto w-full max-w-5xl space-y-4 px-4 pb-24 pt-4 @3xl:px-8">
        {note}
        <ErrorNote>{error ?? found.error?.message}</ErrorNote>
        {!d ? (
          found.isPending && <p className="text-sm text-muted">Loading…</p>
        ) : (
          <>
            {d.total === 0 ? (
              <div className="flex flex-col items-center px-4 py-20 text-center">
                <span className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink/6 text-muted">
                  <Folders size={22} aria-hidden="true" />
                </span>
                <p className="mt-4 text-sm font-medium">No folders with files in common{scope.folder && !scope.elsewhere ? " in here" : ""}</p>
              </div>
            ) : (
              d.pairs.map((pair) => (
                <Pair
                  key={pair.folders.map((f) => idOf(f) ?? "").join(" ")}
                  drive={drive}
                  pair={pair}
                  onMerge={() => setMerging(pair)}
                />
              ))
            )}
            {d.common > 0 && (
              <p className="text-sm text-muted">
                {files(d.common)} with copies in very many folders {d.common === 1 ? "isn't" : "aren't"} used to match folders here.
              </p>
            )}
            {d.total > d.pairs.length && limit < 1000 && (
              <div className="flex justify-center">
                <Button disabled={found.isFetching} onClick={() => setLimit(Math.min(limit + STEP, 1000))}>
                  Show more ({(d.total - d.pairs.length).toLocaleString()} left)
                </Button>
              </div>
            )}
          </>
        )}
      </main>
      <Dock>
        {done && (
          <Toast>
            <span>{done.text}</span>
            <span className="flex items-center">
              <Button size="sm" disabled={busy} onClick={() => void undo(done.result)}>
                Undo
              </Button>
              <Button size="sm" onClick={() => setDone(null)}>
                Dismiss
              </Button>
            </span>
          </Toast>
        )}
      </Dock>
      {merging && (
        <MergeDialog
          drive={drive}
          pair={merging}
          onClose={() => setMerging(null)}
          onDone={(result, text) => {
            setMerging(null);
            setDone({ result, text });
            void refresh();
          }}
        />
      )}
    </>
  );
}

/** Its children once it has been scrolled to: a thumbnail not made yet can cost a download. */
function InView({ className, children }: { className: string; children: ReactNode }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [seen, setSeen] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el || seen) return;
    const observer = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && setSeen(true), {
      rootMargin: "100px",
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [seen]);
  return (
    <span ref={ref} className={className}>
      {seen && children}
    </span>
  );
}

function Pair({ drive, pair, onMerge }: { drive: string; pair: FolderPair; onMerge: () => void }) {
  const [a, b] = pair.folders;
  const [nameA, nameB] = namesOf(drive, pair);
  return (
    <section aria-label={`${nameA} and ${nameB}`} className="overflow-hidden rounded-xl border border-line bg-surface">
      <div className="flex items-center gap-3 border-b border-line py-2.5 pl-4 pr-2.5">
        <div className="grid min-w-0 flex-1 gap-x-6 gap-y-2 @2xl:grid-cols-2">
          <FolderLink drive={drive} folder={a} name={nameA} />
          <FolderLink drive={drive} folder={b} name={nameB} />
        </div>
        <Button size="sm" onClick={onMerge} aria-label={`Merge ${nameA} and ${nameB}`}>
          <Merge size={14} aria-hidden="true" />
          Merge…
        </Button>
      </div>
      <div className="grid divide-y divide-line @2xl:grid-cols-3 @2xl:divide-x @2xl:divide-y-0">
        <Side drive={drive} title={`Only in ${nameA}`} count={a.files - a.copies} sample={a.sample} />
        <Side drive={drive} title="In both" detail={formatSize(pair.size)} count={Math.min(a.copies, b.copies)} sample={pair.sample} shared />
        <Side drive={drive} title={`Only in ${nameB}`} count={b.files - b.copies} sample={b.sample} />
      </div>
    </section>
  );
}

function FolderLink({ drive, folder, name }: { drive: string; folder: PairedFolder; name: string }) {
  return (
    <div className="flex min-w-0 items-center gap-2.5">
      <Folder size={18} className="shrink-0 text-muted" aria-hidden="true" />
      <div className="min-w-0">
        <Link to={driveUrl(drive, idOf(folder))} title={placeOf(drive, folder)} className="block truncate text-sm font-medium hover:underline">
          {name}
        </Link>
        <p className="truncate text-xs text-muted">
          {files(folder.files)}, {formatSize(folder.size)}
          {folder.direct ? ", without its subfolders" : ""}
        </p>
      </div>
    </div>
  );
}

/** One part of a pair: how many files, and what a few of them look like. */
function Side({
  drive,
  title,
  detail,
  count,
  sample,
  shared = false,
}: {
  drive: string;
  title: string;
  detail?: string;
  count: number;
  sample: Entry[];
  shared?: boolean;
}) {
  return (
    <div className={`min-w-0 px-4 py-3 ${shared ? "bg-accent/6" : ""}`}>
      <p className="truncate text-[13px] font-medium" title={title}>
        {title}
      </p>
      <p className="text-xs text-muted">
        {count === 0 ? "Nothing" : files(count)}
        {detail && `, ${detail}`}
      </p>
      {count > 0 && (
        <>
          <div className="mt-2 grid max-w-80 grid-cols-5 gap-1.5">
            {sample.map((e) => (
              <InView key={e.id} className="block aspect-[4/3] min-w-0 overflow-hidden rounded-lg bg-ink/4">
                <Thumb drive={drive} entry={{ ...e, sheet: false }} large size="small" />
              </InView>
            ))}
          </div>
          <p className="mt-1.5 truncate text-xs text-muted">
            {sample.map((e) => e.name).join(", ")}
            {count > sample.length && "…"}
          </p>
        </>
      )}
    </div>
  );
}

function MergeDialog({
  drive,
  pair,
  onClose,
  onDone,
}: {
  drive: string;
  pair: FolderPair;
  onClose: () => void;
  onDone: (result: MergeDone, text: string) => void;
}) {
  // The one with more files is kept, unless the other is picked.
  const [keep, setKeep] = useState<0 | 1>(pair.folders[1].files > pair.folders[0].files ? 1 : 0);
  const [move, setMove] = useState(true);
  const [viewing, setViewing] = useState<{ entry: PlannedFile; entries: PlannedFile[] } | null>(null);
  const names = namesOf(drive, pair);
  const target = pair.folders[keep];
  const source = pair.folders[1 - keep];
  const into = names[keep];
  const from = names[1 - keep];
  const own = source.files - source.copies;
  const { busy, error, run } = useSubmit();
  const plan = useQuery({
    queryKey: ["nodes", drive, "duplicates", "plan", idOf(source), idOf(target), move],
    queryFn: () => api.planMerge(drive, idOf(source), idOf(target), move),
    staleTime: 0,
    placeholderData: keepPreviousData,
  });
  const p = plan.data;
  const old = plan.isPlaceholderData; // still what the last choice would do

  const merge = () =>
    run(async () => {
      const result = await api.mergeFolders(drive, idOf(source), idOf(target), move);
      onDone(result, result.moved.length > 0 ? `${from} merged into ${into}` : `Copies in ${from} moved to the trash`);
    });
  /** Where the copy that stays is, if not at the same place in the other folder. */
  const keptAs = (e: PlannedFile) => {
    const top = target.path.map((c) => `${c.name}/`).join("");
    const kept = e.kept?.startsWith(top) ? e.kept.slice(top.length) : e.kept;
    return kept && kept !== e.place ? `Kept as ${kept}` : "";
  };
  const open = (entries: PlannedFile[]) => (entry: PlannedFile) => setViewing({ entry, entries });

  return (
    // Esc in the viewer reaches this dialog too, and is only for the viewer.
    <Dialog title="Merge folders" onClose={() => !viewing && onClose()} wide>
      <div className="space-y-5">
        <fieldset disabled={busy}>
          <legend className="mb-2 text-sm font-medium">Which folder do you want to keep?</legend>
          <div className="grid gap-2 sm:grid-cols-2">
            {pair.folders.map((f, i) => (
              <Option key={i} name="keep" checked={keep === i} onChange={() => setKeep(i as 0 | 1)} label={names[i]}>
                {placeOf(drive, f)}
                <br />
                {files(f.files)}, {formatSize(f.size)}
              </Option>
            ))}
          </div>
        </fieldset>
        {own > 0 && (
          <fieldset disabled={busy}>
            <legend className="mb-2 text-sm font-medium">
              What about the {files(own)} only in {from}?
            </legend>
            <div className="grid gap-2 sm:grid-cols-2">
              <Option name="rest" checked={move} onChange={() => setMove(true)} label={`Move ${own === 1 ? "it" : "them"} to ${into}`}>
                {into} ends up with everything.
              </Option>
              <Option name="rest" checked={!move} onChange={() => setMove(false)} label={`Leave ${own === 1 ? "it" : "them"} in ${from}`}>
                Only the copies are removed.
              </Option>
            </div>
          </fieldset>
        )}
        <ErrorNote>{error ?? plan.error?.message}</ErrorNote>
        {!p ? (
          plan.isPending && <p className="text-sm text-muted">Loading…</p>
        ) : (
          <div aria-busy={old} className={`space-y-5 transition-opacity ${old ? "opacity-50" : ""}`}>
            <Tiles
              key={`copies ${keep}`}
              drive={drive}
              title="Copies that go to the trash"
              part={p.copies}
              note={keptAs}
              onOpen={open(p.copies.entries)}
            />
            <Tiles
              key={`moves ${keep}`}
              drive={drive}
              title={`Files that move to ${into}`}
              part={p.moves}
              note={(e) => (e.new_name ? `Renamed ${e.new_name}, as that name is taken` : "")}
              onOpen={open(p.moves.entries)}
            />
            <Tiles key={`rest ${keep}`} drive={drive} title={`Files that stay in ${from}`} part={p.rest} onOpen={open(p.rest.entries)} />
            <ul className="space-y-1 text-sm text-muted">
              {p.moves.renamed > 0 && (
                <li>
                  {files(p.moves.renamed)} will be renamed, as {into} has {p.moves.renamed === 1 ? "another" : "others"} of the same name.
                </li>
              )}
              {p.unhashed > 0 && (
                <li>
                  {files(p.unhashed)} not hashed yet, so {p.unhashed === 1 ? "it isn't" : "they aren't"} treated as{" "}
                  {p.unhashed === 1 ? "a copy" : "copies"}.
                </li>
              )}
              {p.empties && <li>{from} will have nothing left, so it goes to the trash too.</li>}
              {source.direct && <li>Subfolders of {from} are left as they are.</li>}
            </ul>
          </div>
        )}
      </div>
      <div className="sticky bottom-0 -mx-5 -mb-5 mt-5 border-t border-line bg-surface px-5 pb-4 *:mt-4">
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={busy || !p || old || p.copies.files + p.moves.files === 0} onClick={() => void merge()}>
            {move && own > 0 ? "Merge" : `Move ${p && !old ? files(p.copies.files) : "copies"} to trash`}
          </Button>
        </DialogActions>
      </div>
      {viewing && (
        <Viewer
          drive={drive}
          entries={viewing.entries}
          nearby={viewing.entries}
          start={viewing.entry}
          locationOf={() => placeOf(drive, source)}
          onClose={() => setViewing(null)}
        />
      )}
    </Dialog>
  );
}

/** One of a few answers, as a card. */
function Option({
  name,
  checked,
  onChange,
  label,
  children,
}: {
  name: string;
  checked: boolean;
  onChange: () => void;
  label: string;
  children: ReactNode;
}) {
  return (
    <label
      className={`flex cursor-pointer items-start gap-3 rounded-xl border px-3 py-2.5 transition-colors has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-accent ${checked ? "border-accent bg-accent/6" : "border-line hover:border-ink/25"}`}
    >
      <input type="radio" name={name} checked={checked} onChange={onChange} className="sr-only" />
      <span className="min-w-0 flex-1 break-words text-sm font-medium">
        {label}
        <span className="block text-xs font-normal text-muted">{children}</span>
      </span>
      <Check size={16} className={`mt-0.5 shrink-0 text-accent ${checked ? "" : "invisible"}`} aria-hidden="true" />
    </label>
  );
}

/** Tiles shown before "Show all". */
const FEW = 12;

/** The files one thing happens to. Those the viewer can show open in it. */
function Tiles({
  drive,
  title,
  part,
  note,
  onOpen,
}: {
  drive: string;
  title: string;
  part: PlannedFiles;
  note?: (entry: PlannedFile) => string;
  onOpen: (entry: PlannedFile) => void;
}) {
  const [all, setAll] = useState(false);
  if (part.files === 0) return null;
  const shown = all ? part.entries : part.entries.slice(0, FEW);
  return (
    <section>
      <h3 className="text-sm font-medium">
        {title}{" "}
        <span className="font-normal text-muted">
          {files(part.files)}, {formatSize(part.size)}
        </span>
      </h3>
      <ul className="mt-2 grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-2">
        {shown.map((e) => {
          const about = note?.(e);
          const inside = (
            <>
              <InView className="block aspect-[4/3] w-full overflow-hidden rounded-t-[11px] bg-ink/4">
                <Thumb drive={drive} entry={e} large size="medium" />
              </InView>
              <span className="block px-2 py-1.5">
                <span className="block truncate text-[13px]" title={e.place}>
                  {e.place}
                </span>
                {about && (
                  <span className="block truncate text-xs text-muted" title={about}>
                    {about}
                  </span>
                )}
              </span>
            </>
          );
          const box = "block w-full rounded-xl border border-line text-left";
          return (
            <li key={e.id} className="min-w-0">
              {previewKind(e.name, e.size) ? (
                <button type="button" onClick={() => onOpen(e)} className={`${box} transition-colors hover:border-ink/25`}>
                  {inside}
                </button>
              ) : (
                <div className={box}>{inside}</div>
              )}
            </li>
          );
        })}
      </ul>
      {!all && part.entries.length > FEW && (
        <Button size="sm" className="mt-2" onClick={() => setAll(true)}>
          Show {part.entries.length < part.files ? `${part.entries.length} of ` : "all "}
          {part.files.toLocaleString()}
        </Button>
      )}
      {all && part.files > part.entries.length && (
        <p className="mt-2 text-xs text-muted">and {(part.files - part.entries.length).toLocaleString()} more</p>
      )}
    </section>
  );
}
