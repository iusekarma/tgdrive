import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderOpen, Images, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api, type DuplicateScope, type SimilarEntry, type SimilarGroup } from "../api";
import { driveUrl, formatDate, formatLength, formatSize } from "../format";
import { ContentSearchDialog } from "./ContentSearch";
import { InView } from "./FolderDuplicates";
import { Thumb } from "./listing";
import { Dock, Main, Notice, Toast } from "./shell";
import { dimmed, Empty, RowsSkeleton } from "./states";
import { Button, ErrorNote, ICON_BUTTON, Segmented } from "./ui";
import { Viewer } from "./viewer";
import { Offer, useWork, WorkChip } from "./work";

/** Groups shown at first, and added by each "Show more". */
const STEP = 50;
/** Files of a group shown at first: a burst can be long. */
const FEW = 24;

const files = (n: number) => `${n.toLocaleString()} ${n === 1 ? "file" : "files"}`;
const placeOf = (drive: string, e: SimilarEntry) => [drive, ...e.path.map((c) => c.name)].join(" › ");

const CLOSENESS = { loose: -1, usual: 0, close: 1 };
type Closeness = keyof typeof CLOSENESS;

/** Photos and videos that are alike but not identical, in groups, to compare in
 * the viewer and move to the trash. One of each group shown can't be selected. */
export function SimilarFiles({ drive, scope, note }: { drive: string; scope: DuplicateScope; note: ReactNode }) {
  const queryClient = useQueryClient();
  const [limit, setLimit] = useState(STEP);
  const [closeness, setCloseness] = useState<Closeness>("usual");
  // Under "nodes", so anything moved, renamed or deleted refreshes it.
  const found = useQuery({
    queryKey: ["nodes", drive, "similar", limit, closeness, scope],
    queryFn: () => api.similarFiles(drive, limit, CLOSENESS[closeness], scope),
    placeholderData: keepPreviousData,
    refetchInterval: (q) => {
      const d = q.state.data;
      return d?.listing ? 1000 : d?.job && ["running", "waiting"].includes(d.job.state) ? 3000 : false;
    },
  });
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [viewing, setViewing] = useState<{ entry: SimilarEntry; group: SimilarGroup } | null>(null);
  const [done, setDone] = useState<{ message: string; undo: () => Promise<unknown> } | null>(null);
  const [settingUp, setSettingUp] = useState(false);
  const [asked, setAsked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const d = found.data;
  const groups = d?.groups ?? [];
  // A file can be in several groups.
  const chosen = [...new Map(groups.flatMap((g) => g.entries.filter((e) => selected.has(e.id))).map((e) => [e.id, e])).values()];
  const unfinished = !!d?.job && d.job.state !== "done";
  const work = useWork(drive, ["alike"], d?.job?.state);
  const looking = !!d?.listing || unfinished;

  // Turned on in the dialog, or its model downloaded.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (wasOpen.current && !settingUp) void queryClient.invalidateQueries({ queryKey: ["nodes", drive, "similar"] });
    wasOpen.current = settingUp;
  }, [settingUp, drive, queryClient]);

  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  async function run(what: () => Promise<unknown>) {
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

  const look = () =>
    run(async () => {
      await api.findSimilar(drive);
      setAsked(true);
    });

  const trash = () =>
    run(async () => {
      const ids = chosen.map((e) => e.id);
      await api.trashSimilar(drive, ids, CLOSENESS[closeness]);
      setSelected(new Set());
      setDone({ message: `${files(ids.length)} moved to the trash`, undo: () => api.restore(drive, ids) });
    });

  const apart = (group: SimilarGroup) =>
    run(async () => {
      // By the pairs found: a long group has far fewer of them than it has pairs of files.
      await Promise.all(byFirst(group.pairs).map(([id, others]) => api.setApart(drive, [id], others, true)));
      setSelected((prev) => new Set([...prev].filter((id) => !group.entries.some((e) => e.id === id))));
      setDone({
        message: "Won’t be listed together again",
        undo: () => Promise.all(byFirst(group.pairs).map(([id, others]) => api.setApart(drive, [id], others, false))),
      });
    });

  return (
    <>
      <Main narrow className="space-y-4">
        {note}
        <ErrorNote>{error ?? found.error?.message ?? d?.error}</ErrorNote>
        {d && !d.ready && (
          <Offer>
            <p className="min-w-0 flex-1 basis-64">
              What looks alike is told by searching by content, which isn’t {d.available ? "on in this drive" : "set up on this server"} yet.
            </p>
            <Button size="sm" onClick={() => setSettingUp(true)}>
              Set up
            </Button>
          </Offer>
        )}
        {d?.ready && (
          <Offer>
            <p className="min-w-0 flex-1 basis-64">
              {d.listing
                ? "Working out what looks alike…"
                : unfinished
                  ? "Comparing photos that look alike. Those that are the same picture show here as they are found."
                  : d.checks
                    ? "Photos are compared closely, so those listed should be one picture. Videos are listed if they look alike."
                    : "Lists photos and videos that look alike, for you to compare. They may be different shots of the same thing."}
            </p>
            {work.length > 0 ? (
              <WorkChip tasks={work} />
            ) : (
              <Button size="sm" disabled={busy || d.listing} onClick={() => void look()}>
                {unfinished ? "Go on" : d.total > 0 || asked ? "Look again" : "Find similar files"}
              </Button>
            )}
          </Offer>
        )}
        {!d ? (
          found.isPending && <RowsSkeleton />
        ) : (
          <>
            {d.ready && (
              <div className="flex flex-wrap items-center gap-2">
                <p className="min-w-0 flex-1 basis-64 text-sm text-muted">
                  {d.total > 0 && `${d.total.toLocaleString()} ${d.total === 1 ? "group" : "groups"}. Open one to compare, with ← and →.`}
                </p>
                <Segmented
                  label="How alike"
                  value={closeness}
                  onChange={(v) => {
                    // Groups change with it: what was the last of one may not be in any now.
                    setSelected(new Set());
                    setCloseness(v);
                  }}
                  options={[
                    { value: "loose", label: "Looser" },
                    { value: "usual", label: "Usual" },
                    { value: "close", label: "Closer" },
                  ]}
                />
              </div>
            )}
            {d.total === 0 && d.ready && !looking && (
              <Empty title={asked ? "Nothing similar found" : "Nothing similar found yet"} Icon={Images} />
            )}
            <div className={`space-y-4 ${dimmed(found.isPlaceholderData)}`}>
              {groups.map((g) => (
                <Group
                  key={g.entries.map((e) => e.id).join()}
                  drive={drive}
                  group={g}
                  busy={busy}
                  selected={selected}
                  onToggle={toggle}
                  onSelectRest={() =>
                    setSelected((prev) => {
                      const next = new Set([...prev, ...g.entries.slice(1).map((e) => e.id)]);
                      next.delete(g.entries[0].id);
                      return next;
                    })
                  }
                  onApart={() => void apart(g)}
                  onOpen={(entry) => setViewing({ entry, group: g })}
                />
              ))}
            </div>
            {d.total > groups.length && (
              <div className="flex justify-center">
                <Button disabled={found.isFetching} onClick={() => setLimit(limit + STEP)}>
                  Show more ({(d.total - groups.length).toLocaleString()} left)
                </Button>
              </div>
            )}
          </>
        )}
      </Main>
      <Dock>
        {chosen.length > 0 ? (
          <Toast>
            <span>
              {files(chosen.length)} selected, {formatSize(chosen.reduce((sum, e) => sum + e.size, 0))}
            </span>
            <span className="flex items-center gap-1.5">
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
          done && (
            <Notice
              busy={busy}
              onUndo={() =>
                void run(async () => {
                  await done.undo();
                  setDone(null);
                })}
              onDismiss={() => setDone(null)}
            >
              {done.message}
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
      {settingUp && <ContentSearchDialog drive={drive} onClose={() => setSettingUp(false)} />}
    </>
  );
}

/** Pairs as one file and those it is paired with. */
function byFirst(pairs: [string, string][]): [string, string[]][] {
  const out = new Map<string, string[]>();
  for (const [a, b] of pairs) out.set(a, [...(out.get(a) ?? []), b]);
  return [...out];
}

function Group({ drive, group, busy, selected, onToggle, onSelectRest, onApart, onOpen }: {
  drive: string;
  group: SimilarGroup;
  busy: boolean;
  selected: Set<string>;
  onToggle: (id: string) => void;
  onSelectRest: () => void;
  onApart: () => void;
  onOpen: (entry: SimilarEntry) => void;
}) {
  const [all, setAll] = useState(false);
  const { entries } = group;
  const shown = all ? entries : entries.slice(0, FEW);
  const kept = entries.filter((e) => !selected.has(e.id)).length;
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-surface">
      <div className="flex flex-wrap items-center gap-2 border-b border-line bg-ink/3 px-3 py-1.5">
        <h2 className="min-w-0 flex-1 basis-40 text-[13px] text-muted">
          {group.checked ? "The same picture in" : "Look alike:"} {files(entries.length)}
        </h2>
        <Button size="sm" onClick={onSelectRest} title="Keeps the one with the most pixels, then the largest, then the oldest">
          Select all but the best
        </Button>
        <Button size="sm" disabled={busy} onClick={onApart} title="Don’t list these together again">
          Not alike
        </Button>
      </div>
      <ul className="grid grid-cols-[repeat(auto-fill,minmax(10rem,1fr))] gap-3 p-3">
        {shown.map((e, i) => {
          const on = selected.has(e.id);
          const last = kept === 1 && !on;
          return (
            <li key={e.id} className={`relative rounded-xl border ${on ? "border-accent" : "border-line"}`}>
              <button type="button" onClick={() => onOpen(e)} aria-label={`Open ${e.name}`} className="block w-full text-left">
                <InView className={`block aspect-[4/3] w-full overflow-hidden rounded-t-[11px] bg-ink/4 ${on ? "opacity-60" : ""}`}>
                  <Thumb drive={drive} entry={e} large size="medium" />
                </InView>
              </button>
              <input
                type="checkbox"
                checked={on}
                disabled={last}
                onChange={() => onToggle(e.id)}
                aria-label={`Select ${e.name} in ${placeOf(drive, e)}`}
                title={last ? "One of them is kept" : undefined}
                className="absolute left-2 top-2 h-5 w-5 accent-accent"
              />
              {i === 0 && (
                <span
                  title="The most pixels, then the largest, then the oldest"
                  className="pointer-events-none absolute right-2 top-2 rounded-md bg-black/65 px-1.5 py-0.5 text-xs text-white"
                >
                  Best
                </span>
              )}
              <div className="flex items-start gap-1 py-1.5 pl-2 pr-1">
                <div className="min-w-0 flex-1 text-xs text-muted">
                  <p className="truncate text-[13px] text-ink" title={e.name}>
                    {e.name}
                  </p>
                  <p className="truncate">
                    {[e.width && e.height && `${e.width} × ${e.height}`, e.duration && formatLength(e.duration), formatSize(e.size)]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                  <p className="truncate" title={`${placeOf(drive, e)}, added ${formatDate(e.created_at)}`}>
                    {placeOf(drive, e)}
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
              </div>
            </li>
          );
        })}
      </ul>
      {entries.length > shown.length && (
        <div className="flex justify-center pb-3">
          <Button size="sm" onClick={() => setAll(true)}>
            Show all {entries.length.toLocaleString()}
          </Button>
        </div>
      )}
    </section>
  );
}
