import { useQuery } from "@tanstack/react-query";
import { Check, FolderOpen, Link as LinkIcon, Link2, Magnet, RotateCw, Trash2, Upload, X, type LucideIcon } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { api, type Task, type TaskActionName, type UploadWait } from "../api";
import { usingLabel } from "../components/linkDialogs";
import { ListSection, Rows } from "../components/more";
import { PageHeader, Trail } from "../components/pageBars";
import { Main, Page, Topbar } from "../components/shell";
import { Empty, RowsSkeleton } from "../components/states";
import { Button, Dialog, DialogActions, ErrorNote } from "../components/ui";
import { ACTIVE, percentOf, tally, useUploadList, useUploads, type Item, type UploadRow } from "../components/uploads";
import { ActionButton, GroupRow, RowButton, together, useTaskActions, useTasks } from "../components/work";
import { formatDuration, formatSize } from "../format";

/** What of a waiting upload only the server's list of tasks knows how to do. */
const ON_TASKS: TaskActionName[] = ["pause", "resume", "first"];
const POLL_MS = 1000;

const files = (n: number) => (n === 1 ? "1 file" : `${n.toLocaleString()} files`);

/** Every upload, from this tab and others, and what the server downloads from links and torrents: what goes
 * on, what failed or was left unfinished, and what is done. They go on when this page is left. */
export default function UploadsPage() {
  const list = useUploadList();
  const { adopt } = useUploads();
  const { rows } = list;
  const [asking, setAsking] = useState<"cancel" | "discard" | null>(null);
  const { error, busy: acting, run } = useTaskActions();
  const tasks = useTasks(POLL_MS).data?.tasks;

  // Those left unfinished in any drive that is open.
  const drives = useQuery({ queryKey: ["drives"], queryFn: api.drives });
  const open = drives.data?.filter((d) => d.unlocked).map((d) => d.name).join("\n");
  const [looked, setLooked] = useState(false);
  useEffect(() => {
    if (open === undefined) return;
    let over = false;
    void Promise.all(open.split("\n").filter(Boolean).map(adopt)).then(() => !over && setLooked(true));
    return () => {
      over = true;
    };
  }, [open, adopt]);
  const loading = rows.length === 0 && !(list.known && (looked || drives.isError));

  const going = rows.filter((r) => ACTIVE.includes(r.item.status));
  const failed = rows.filter((r) => r.item.status === "error");
  const unfinished = rows.filter((r) => r.item.status === "interrupted");
  const over = rows.filter((r) => r.item.status === "done" || r.item.status === "cancelled");
  const retriable = failed.filter((r) => !r.other);

  const taskOf = new Map((tasks ?? []).map((t) => [t.id, t]));
  const act = (id: string, action: TaskActionName) => void run(() => api.taskAction(id, action)).then(list.sync);
  const rowFor = (row: UploadRow) => <Row key={row.key} row={row} task={taskOf.get(row.task)} busy={acting} onAct={(a) => act(row.task, a)} />;

  return (
    <Page>
      <Topbar>
        <Trail steps={[{ name: "All drives", to: "/" }, { name: "Uploads" }]} />
      </Topbar>
      <Main narrow>
        <PageHeader
          title="Uploads"
          actions={
            going.length > 0 && (
              <Button size="sm" onClick={() => setAsking("cancel")}>
                <X size={14} aria-hidden="true" />
                Cancel all
              </Button>
            )
          }
        >
          <span className="truncate">{loading ? "Loading…" : headline(rows)}</span>
        </PageHeader>
        <Overall />
        <div className="mt-5 space-y-6">
          <ErrorNote>{error}</ErrorNote>
          {loading && <RowsSkeleton count={4} />}
          {rows.length === 0 && !loading && (
            <Empty title="Nothing to upload" Icon={Upload}>
              Drop files or folders on a folder’s page, or add links there. How far they are shows here, and they go on while you look at other pages.
            </Empty>
          )}
          {failed.length > 0 && (
            <ListSection
              title={`Failed · ${failed.length.toLocaleString()}`}
              actions={
                retriable.length > 1 && (
                  <>
                    <Button size="sm" onClick={() => retriable.forEach(list.retry)}>
                      <RotateCw size={14} aria-hidden="true" />
                      Retry all
                    </Button>
                    <Button size="sm" onClick={() => setAsking("discard")}>
                      <Trash2 size={14} aria-hidden="true" />
                      Discard all
                    </Button>
                  </>
                )
              }
            >
              <Rows items={failed} row={rowFor} />
            </ListSection>
          )}
          {unfinished.length > 0 && (
            <ListSection title={`Unfinished · ${unfinished.length.toLocaleString()}`}>
              <Rows items={unfinished} row={rowFor} />
            </ListSection>
          )}
          {going.length > 0 && (
            <ListSection title="Going on">
              <Rows
                items={gathered(going, taskOf)}
                row={(r) =>
                  "rows" in r ? <Group key={r.id} group={r} all={rows} taskOf={taskOf} busy={acting} onAct={(a) => act(r.id, a)} row={rowFor} /> : rowFor(r)
                }
              />
            </ListSection>
          )}
          {over.length > 0 && (
            <ListSection
              title="Finished"
              actions={
                <Button size="sm" onClick={list.clearFinished}>
                  Clear
                </Button>
              }
            >
              <Rows items={over} row={rowFor} />
            </ListSection>
          )}
        </div>
      </Main>
      {asking === "cancel" && (
        <Confirm
          title="Cancel all uploads?"
          action="Cancel them all"
          keep="Keep uploading"
          onClose={() => setAsking(null)}
          onConfirm={list.cancelAll}
        >
          {files(going.length)} won’t be uploaded, here and in other tabs and devices. What is done already stays in your drives.
        </Confirm>
      )}
      {asking === "discard" && (
        <Confirm
          title="Discard all failed uploads?"
          action="Discard them all"
          keep="Keep them"
          onClose={() => setAsking(null)}
          onConfirm={() => retriable.forEach(list.discard)}
        >
          What is stored of {files(retriable.length)} goes, so they can’t be resumed from where they stopped.
        </Confirm>
      )}
    </Page>
  );
}

function Confirm({ title, action, keep, onClose, onConfirm, children }: {
  title: string;
  action: string;
  keep: string;
  onClose: () => void;
  onConfirm: () => void;
  children: ReactNode;
}) {
  return (
    <Dialog title={title} onClose={onClose}>
      <p className="text-pretty text-sm text-muted">{children}</p>
      <DialogActions>
        <Button onClick={onClose}>{keep}</Button>
        <Button variant="danger" onClick={() => (onConfirm(), onClose())}>
          {action}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

function headline(rows: UploadRow[]): string {
  const { count, done } = tally(rows.map((r) => r.item));
  if (rows.some((r) => ACTIVE.includes(r.item.status))) return `${done.toLocaleString()} of ${files(count)} done`;
  const need = rows.filter((r) => r.item.status === "error" || r.item.status === "interrupted").length;
  if (need > 0) return `${need === 1 ? "1 needs" : `${need.toLocaleString()} need`} something from you`;
  return done > 0 ? `${files(done)} uploaded` : "Nothing going on";
}

/** How far the whole lot has got, how fast, and how long it takes. */
function Overall() {
  const { rows, clock } = useUploadList();
  const items = rows.map((r) => r.item);
  const busy = items.some((item) => ACTIVE.includes(item.status));
  const now = useNow(busy);
  const { count, total, sent, stored } = tally(items);
  if (count === 0) return null;
  const moved = clock.moved + items.reduce((sum, item) => sum + item.moved, 0);
  const ms = clock.spent + (clock.since === null ? 0 : now - clock.since);
  const speed = ms >= 1000 && moved > 0 ? (moved * 1000) / ms : null;
  const facts = [
    `${formatSize(stored)} of ${formatSize(total)}`,
    speed && `${formatSize(speed)}/s${busy ? "" : " on average"}`,
    speed && busy && `${formatDuration((total - stored) / speed)} left`,
    // Only while something was going: time with nothing to upload isn't counted.
    ms >= 1000 && (busy ? `${formatDuration(ms / 1000)} so far` : `took ${formatDuration(ms / 1000)}`),
  ].filter(Boolean);
  return (
    <div className="mt-3">
      {busy && <Bar sent={percentOf(sent, total)} stored={percentOf(stored, total)} label="Overall upload progress" text={`${formatSize(stored)} of ${formatSize(total)} stored`} />}
      <p className="mt-2 text-[13px] tabular-nums text-muted">{facts.join(" · ")}</p>
    </div>
  );
}

/** Sent, then the part of it already safe in Telegram. */
function Bar({ sent, stored, label, text }: { sent: number; stored: number; label: string; text: string }) {
  return (
    <span
      className="relative mt-1.5 block h-1 overflow-hidden rounded-full bg-ink/10"
      role="progressbar"
      aria-valuenow={Math.round(stored)}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuetext={text}
      aria-label={label}
    >
      <span className="absolute inset-y-0 left-0 rounded-full bg-accent/35" style={{ width: `${sent}%` }} />
      <span className="absolute inset-y-0 left-0 rounded-full bg-accent" style={{ width: `${stored}%` }} />
    </span>
  );
}

// --- those started together ---------------------------------------------------------

type Gathered = { id: string; name: string; rows: UploadRow[] };

/** In order, those the server says were started together as one where the first of them is. */
function gathered(rows: UploadRow[], taskOf: Map<string, Task>): (UploadRow | Gathered)[] {
  const groups = new Map<string, Gathered>();
  for (const row of rows) {
    const g = taskOf.get(row.task)?.group;
    if (!g) continue;
    const had = groups.get(g.id);
    if (had) had.rows.push(row);
    else groups.set(g.id, { ...g, rows: [row] });
  }
  const out: (UploadRow | Gathered)[] = [];
  for (const row of rows) {
    const g = groups.get(taskOf.get(row.task)?.group?.id ?? "");
    if (!g || g.rows.length === 1) out.push(row);
    else if (g.rows[0] === row) out.push(g);
  }
  return out;
}

function Group({ group, all, taskOf, busy, onAct, row }: {
  group: Gathered;
  all: UploadRow[];
  taskOf: Map<string, Task>;
  busy: boolean;
  onAct: (action: TaskActionName) => void;
  row: (row: UploadRow) => ReactNode;
}) {
  // With those of it that are done, which are listed further down.
  const { count, done, total, sent, stored } = tally(all.filter((r) => taskOf.get(r.task)?.group?.id === group.id).map((r) => r.item));
  const paused = group.rows.filter((r) => r.item.paused).length;
  const first = group.rows[0].item;
  return (
    <GroupRow
      Icon={kindOf(first)}
      name={group.name}
      facts={[
        ...(first.drive ? [first.drive] : []),
        `${done.toLocaleString()} of ${files(count)} done`,
        `${formatSize(stored)} of ${formatSize(total)}`,
        ...(paused > 0 ? [`${paused.toLocaleString()} paused`] : []),
      ]}
      progress={<Bar sent={percentOf(sent, total)} stored={percentOf(stored, total)} label={`Upload progress for ${group.name}`} text={`${formatSize(stored)} of ${formatSize(total)} stored`} />}
      actions={together(group.rows.flatMap((r) => taskOf.get(r.task) ?? [])).map((a) => (
        <ActionButton key={a} action={a} all of={group.name} disabled={busy} onAct={onAct} />
      ))}
    >
      {() => <Rows items={group.rows} row={row} />}
    </GroupRow>
  );
}

// --- one of them ----------------------------------------------------------------------

const kindOf = (item: Item): LucideIcon => (item.link?.torrent ? Magnet : item.link ? LinkIcon : Upload);

/** The current time, ticking each second while `ticking`, for countdowns. */
function useNow(ticking: boolean): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!ticking) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [ticking]);
  return now;
}

function waitText(wait: UploadWait, seconds: number): string {
  const when = seconds > 0 ? `in ${seconds} s` : "now";
  if (wait.reason === "rate_limited") return `Telegram asked to slow down. Trying again ${when}.`;
  const what = wait.reason === "unreachable" ? "Can't reach Telegram." : "Telegram had an error.";
  return `${what} Try ${wait.attempt + 1} of ${wait.attempts} ${when}.`;
}

/** How it is going, in words. */
function progressText(item: Item, secondsTo: (until: number) => number): string {
  const speed = item.speed ? `${formatSize(item.speed)}/s` : null;
  const link = item.link;
  const join = (...facts: (string | null | undefined)[]) => facts.filter(Boolean).join(" · ");
  switch (item.status) {
    case "queued":
      return item.paused ? "Paused" : "Waiting";
    case "uploading":
    case "finishing": {
      if (item.wait) return waitText(item.wait, secondsTo(item.wait.until));
      if (link && !link.sized) {
        if (link.torrent) return item.note ?? "Starting";
        return join(`${formatSize(item.sent)} downloaded`, speed);
      }
      const of = (bytes: number) => `${formatSize(bytes)} of ${formatSize(item.size)}`;
      const left = (bytes: number) => (item.speed ? `${formatDuration((item.size - bytes) / item.speed)} left` : null);
      if (link?.linkError) return `The link stopped working, so only what came is being stored: ${of(item.stored)}. Give a new link for the rest.`;
      if (link && !link.torrent && link.using === "disk") {
        if (link.completeOnDisk) return `All of it is on the server · storing in Telegram: ${of(item.stored)}`;
        const time = left(item.sent);
        return join(`Downloaded ${of(item.sent)}`, speed, time && `${time} to download`, `stored ${formatSize(item.stored)}`, item.note);
      }
      if (link?.torrent && item.status === "uploading") return join(of(item.sent), speed, left(item.sent), item.note);
      if (item.status === "finishing") return join(`Storing in Telegram: ${of(item.stored)}`, speed, left(item.stored));
      return join(of(item.sent), speed, left(item.stored));
    }
    case "retrying": {
      const from = item.stored > 0 ? `Resuming from ${formatSize(item.stored)}` : "Trying again";
      const seconds = item.until ? secondsTo(item.until) : 0;
      return `${item.note ?? ""} ${from} ${seconds > 0 ? `in ${seconds} s` : "now"}.`.trim();
    }
    case "offline":
      return "You're offline. The upload resumes when the connection is back.";
    case "done":
      return join(formatSize(item.size), speed && `${speed} on average`);
    case "error":
      return item.error ?? "Upload failed.";
    case "cancelled":
      return "Cancelled";
    case "interrupted":
      return `Stopped at ${formatSize(item.stored)} of ${formatSize(item.size)}. Choose the file again to resume.`;
  }
}

function Row({ row, task, busy, onAct }: { row: UploadRow; task?: Task; busy: boolean; onAct: (action: TaskActionName) => void }) {
  const list = useUploadList();
  const { item, other } = row;
  const { status, link } = item;
  const now = useNow(item.until !== undefined || item.wait !== undefined);
  const picker = useRef<HTMLInputElement>(null);
  const [mismatch, setMismatch] = useState<string | null>(null);
  const Icon = kindOf(item);

  const waiting = status === "retrying" || status === "offline" || !!item.wait || !!mismatch || !!link?.linkError || (!!link?.onDisk && !!item.note);
  // Downloads from links say how they reach Telegram, with a way to change it, until they're stored.
  const showMode = !!link && !link.torrent && status !== "done" && status !== "cancelled";
  const canRelink = !!link && !link.torrent && (status === "error" || !!link.linkError);
  const canRetry = !other && (status === "error" || (status === "cancelled" && !!link));
  const showBar = ["uploading", "finishing", "retrying", "offline", "interrupted"].includes(status) && (!link || link.sized);

  function picked(chosen: FileList | null) {
    const file = chosen?.[0];
    if (picker.current) picker.current.value = "";
    if (file) setMismatch(list.resume(row, file));
  }

  return (
    <li className="flex items-start gap-3 px-3 py-2.5">
      <Icon size={16} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium" title={link?.url ?? item.name}>
          {item.name}
        </div>
        <div
          className={`break-words text-[12px] tabular-nums ${status === "error" ? "text-danger" : waiting ? "text-brass" : "text-muted"}`}
          aria-live={waiting ? "polite" : undefined}
        >
          {mismatch ?? progressText(item, (until) => Math.max(0, Math.ceil((until - now) / 1000)))}
          <span className="text-muted">
            {item.drive && ` · ${item.drive}`}
            {other && " · Another tab or device"}
            {link && ` · ${link.torrent ? "Torrent" : "From a link"}`}
          </span>
        </div>
        {showMode && (
          <button
            type="button"
            onClick={() => list.openLink(row, "mode")}
            className="mt-0.5 text-[12px] text-muted underline-offset-2 hover:text-ink hover:underline"
            title="How it gets to Telegram"
          >
            {usingLabel(link.using)} · <span className="text-accent">Change</span>
          </button>
        )}
        {showBar && (
          <Bar
            sent={percentOf(item.sent, item.size)}
            stored={percentOf(item.stored, item.size)}
            label={`Upload progress for ${item.name}`}
            text={`${formatSize(item.stored)} of ${formatSize(item.size)} stored`}
          />
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1">
        {status === "queued" &&
          task?.actions.filter((a) => ON_TASKS.includes(a)).map((a) => <ActionButton key={a} action={a} of={item.name} disabled={busy} onAct={onAct} />)}
        {canRelink && <RowButton Icon={Link2} label="New link" of={item.name} onClick={() => list.openLink(row, "relink")} />}
        {canRetry && <RowButton Icon={RotateCw} label="Retry" of={item.name} onClick={() => list.retry(row)} />}
        {status === "interrupted" && (
          <>
            <input ref={picker} type="file" hidden onChange={(e) => picked(e.target.files)} />
            <RowButton Icon={FolderOpen} label="Choose file" of={item.name} title="Choose the file again, to go on from where it stopped" onClick={() => picker.current?.click()} />
          </>
        )}
        {(status === "error" || status === "interrupted") && (
          <RowButton Icon={X} label={other ? "Dismiss" : "Discard"} of={item.name} onClick={() => list.discard(row)} />
        )}
        {ACTIVE.includes(status) && <RowButton Icon={X} label="Cancel" of={item.name} onClick={() => list.cancel(row)} />}
        {status === "done" && <Check size={16} className="mr-1 mt-0.5 text-accent" aria-label="Uploaded" />}
      </div>
    </li>
  );
}
