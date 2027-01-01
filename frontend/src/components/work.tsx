import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CalendarClock,
  ChevronRight,
  ChevronsUp,
  Copy, Database,
  Download,
  Film,
  Fingerprint,
  Image,
  Images,
  Info,
  Link as LinkIcon,
  ListChecks,
  Magnet,
  Music,
  Package,
  Pause,
  Play,
  RefreshCw,
  RotateCw,
  ScanFace,
  ScanSearch,
  Tag,
  Timer,
  Upload,
  X,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";

import { api, type ScanJob, type Task, type TaskActionName, type TaskList } from "../api";
import { formatSize } from "../format";
import { stopRun, useRuns, type Run } from "../runs";
import { Menu, MenuDivider, MenuItem } from "./menu";
import { Rows } from "./more";
import { Button, ErrorNote } from "./ui";

// What the server is working on, shown the same way everywhere: a chip under a
// page's title (WorkChip), a row in a list (TaskRow), how many (taskCounts), and
// the bar (Progress).

/** `short` is what a chip says while it runs. */
const KINDS: Record<Task["kind"], { icon: LucideIcon; label: string; short: string }> = {
  upload: { icon: Upload, label: "Upload", short: "Uploading" },
  import: { icon: LinkIcon, label: "Download from a link", short: "Downloading" },
  torrent: { icon: Magnet, label: "Torrent", short: "Downloading" },
  reformat: { icon: RefreshCw, label: "Rewrite", short: "Rewriting older files" },
  tags: { icon: Tag, label: "Music tags", short: "Reading songs" },
  dates: { icon: CalendarClock, label: "Photo dates", short: "Reading dates" },
  hashes: { icon: Fingerprint, label: "File hashes", short: "Hashing files" },
  lengths: { icon: Timer, label: "Video lengths", short: "Reading video lengths" },
  vision: { icon: ScanSearch, label: "Photo search", short: "Looking at photos" },
  alike: { icon: Copy, label: "Similar photos", short: "Comparing photos" },
  faces: { icon: ScanFace, label: "Faces", short: "Looking for faces" },
  fullfaces: { icon: ScanFace, label: "Faces", short: "Looking for faces" },
  cover: { icon: ScanFace, label: "Face picture", short: "Getting a sharper picture" },
  model: { icon: Download, label: "Model", short: "Downloading the model" },
  preview: { icon: Film, label: "Video preview", short: "Making a preview" },
  pack: { icon: Package, label: "Waiting to send", short: "Waiting to send" },
  thumbs: { icon: Image, label: "Waiting to send", short: "Waiting to send" },
  backup: { icon: Database, label: "Snapshot", short: "Saving the database" },
  makethumbs: { icon: Images, label: "Thumbnails", short: "Making thumbnails" },
  makepreviews: { icon: Film, label: "Video previews", short: "Making previews" },
  readsongs: { icon: Music, label: "Song details", short: "Reading songs" },
};

const STATES: Record<Task["state"], string> = {
  running: "Running",
  waiting: "Trying again soon",
  queued: "Waiting",
  held: "Held",
  paused: "Paused",
  error: "Failed",
  done: "Done",
  cancelled: "Cancelled",
};

const ACTIONS: Record<TaskActionName, { icon: LucideIcon; label: string }> = {
  first: { icon: ChevronsUp, label: "Do next" },
  now: { icon: Upload, label: "Save now" },
  pause: { icon: Pause, label: "Pause" },
  resume: { icon: Play, label: "Resume" },
  retry: { icon: RotateCw, label: "Retry" },
  cancel: { icon: X, label: "Cancel" },
  dismiss: { icon: X, label: "Dismiss" },
};

const STOPPED: Task["state"][] = ["error", "done", "cancelled"];
export const isStopped = (t: Task) => STOPPED.includes(t.state);

const WAIT_REASONS: Record<string, string> = {
  rate_limited: "Telegram asked to slow down",
  unreachable: "Telegram can't be reached",
  server_error: "Telegram had an error",
};
export const waitText = (wait: { reason: string; retry_in: number }) =>
  `${WAIT_REASONS[wait.reason] ?? "Waiting for Telegram"}, trying again in ${Math.ceil(wait.retry_in)} s`;

// --- the list, shared by all that shows it ------------------------------------------

const tasksKey = ["tasks"];

/** What Uploads lists, and so Tasks doesn't. */
export const isUpload = (t: Task) => t.kind === "upload" || t.kind === "import" || t.kind === "torrent";

/** Always going on by itself: not what someone would look for in a count. */
const ITS_OWN: Task["kind"][] = ["pack", "thumbs", "backup"];

export function taskCounts(list: TaskList | undefined): { going: number; failed: number } {
  const tasks = list?.tasks.filter((t) => !ITS_OWN.includes(t.kind) && !isUpload(t)) ?? [];
  return {
    going: tasks.filter((t) => ["running", "waiting", "queued"].includes(t.state)).length,
    // One that stopped itself is paused, with why.
    failed: tasks.filter((t) => t.state === "error" || (t.state === "paused" && t.error !== null)).length,
  };
}

/** What this tab is making itself, as a task. */
const HERE = "here:";
const fromRun = (run: Run): Task => ({
  id: `${HERE}${run.id}`,
  kind: run.kind,
  drive: run.drive,
  name: `${run.what.replace(/…$/, "")} in ${run.where}`,
  state: "running",
  progress: run.total > 0 ? { done: run.done, total: run.total, unit: "files" } : null,
  speed: null,
  note: "Done by this browser tab: closing it stops this",
  error: null,
  actions: ["cancel"],
  group: null,
});

/** Every task, as last asked for, and those of this tab. `poll` asks again and again: the shell does, for
 * every page, so nothing else has to (the Tasks page does it faster). */
export function useTasks(poll?: number | "calm") {
  const query = useQuery({
    queryKey: tasksKey,
    queryFn: api.tasks,
    enabled: poll !== undefined,
    staleTime: poll === "calm" ? 1000 : 0,
    refetchInterval: (q) => (poll === "calm" ? (taskCounts(q.state.data).going > 0 ? 2000 : 5000) : (poll ?? false)),
  });
  const runs = useRuns();
  const list = query.data;
  const data = useMemo(() => {
    const here = runs.filter((r) => !r.onServer).map(fromRun);
    return list && here.length > 0 ? { ...list, tasks: [...here, ...list.tasks] } : list;
  }, [list, runs]);
  return { data, error: query.error };
}

/** What a page itself knows of a kind of task: asked for again when the task changes. */
const PAGES: Partial<Record<Task["kind"], (drive: string) => string[]>> = {
  reformat: (drive) => ["reformat", drive],
  tags: (drive) => ["music", drive, "overview"],
  dates: (drive) => ["dates", drive],
  hashes: (drive) => ["hashes", drive],
  vision: (drive) => ["vision", drive],
  alike: (drive) => ["nodes", drive, "similar"],
  faces: (drive) => ["faces", drive],
  fullfaces: (drive) => ["faces", drive],
};

/** `run` does something to the tasks; `act`, one of a task's own actions. */
export function useTaskActions() {
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (what: () => Promise<unknown>) => {
    setError(null);
    setBusy(true);
    try {
      await what();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
      void queryClient.invalidateQueries({ queryKey: tasksKey });
    }
  };
  /** On every task of a group that takes it now. */
  const actTogether = (group: string, action: TaskActionName) => run(() => api.taskAction(group, action));
  const act = (t: Task, action: TaskActionName) =>
    run(async () => {
      if (t.id.startsWith(HERE)) return stopRun(Number(t.id.slice(HERE.length)));
      await api.taskAction(t.id, action);
      if (t.kind === "model") {
        void queryClient.invalidateQueries({ queryKey: ["vision"] });
        void queryClient.invalidateQueries({ queryKey: ["faces"] });
      }
    });
  return { error, busy, run, act, actTogether };
}

// --- one task -----------------------------------------------------------------------

export function Progress({ done, total, label, paused = false, className = "" }: {
  done: number;
  total: number;
  label: string;
  paused?: boolean;
  className?: string;
}) {
  const percent = total ? Math.min(100, (done / total) * 100) : 0;
  return (
    <span
      className={`block h-1 overflow-hidden rounded-full bg-ink/10 ${className}`}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(percent)}
      aria-label={label}
    >
      <span className={`block h-full rounded-full transition-[width] ${paused ? "bg-muted" : "bg-accent"}`} style={{ width: `${percent}%` }} />
    </span>
  );
}

/** How far a drive's job is, in the dialog that starts and stops it. `count` says "12 pieces". */
export function JobProgress({ job, label, count }: { job: ScanJob; label: string; count: (n: number) => string }) {
  const done = job.done + job.skipped + job.failed;
  return (
    <div>
      <Progress done={done} total={job.total} label={label} paused={job.state === "paused"} />
      <p className="mt-2 text-[13px] tabular-nums text-muted">
        {done.toLocaleString()} of {count(job.total)}
        {job.state === "paused" && " · paused"}
        {job.state === "waiting" && job.wait && ` · ${waitText(job.wait)}`}
      </p>
    </div>
  );
}

function progressText(t: Task): string | null {
  const p = t.progress;
  if (!p) return null;
  if (p.unit === "bytes") return p.total !== null ? `${formatSize(p.done)} of ${formatSize(p.total)}` : formatSize(p.done);
  if (p.unit === "%") return t.state === "running" ? `${p.done}%` : null;
  const total = p.total?.toLocaleString();
  if (p.done === 0) return `${total} ${p.unit}`;
  return `${p.done.toLocaleString()} of ${total} ${p.unit}`;
}

/** One of a row's buttons: only its icon where there is no room for the word. */
export function RowButton({ Icon, label, of, title = label, disabled, always = false, role, onClick }: {
  Icon: LucideIcon;
  label: string;
  /** What it is done to. */
  of: string;
  title?: string;
  disabled?: boolean;
  /** Says the word whatever the room. */
  always?: boolean;
  role?: "menuitem";
  onClick: () => void;
}) {
  return (
    <Button size="sm" role={role} disabled={disabled} aria-label={`${label}: ${of}`} title={title} onClick={onClick}>
      <Icon size={14} aria-hidden="true" />
      <span className={always ? "" : "hidden @2xl:inline"}>{label}</span>
    </Button>
  );
}

/** The button for a task's own action. `all`: for each of a group's. */
export function ActionButton({ action, of, all = false, inMenu = false, disabled, onAct }: {
  action: TaskActionName;
  of: string;
  all?: boolean;
  inMenu?: boolean;
  disabled: boolean;
  onAct: (action: TaskActionName) => void;
}) {
  const { icon, label } = ACTIONS[action];
  return (
    <RowButton
      Icon={icon}
      label={all && action !== "first" ? `${label} all` : label}
      of={of}
      title={all && action === "pause" ? "Pause all that haven’t started. Those being worked on finish first." : undefined}
      disabled={disabled}
      always={inMenu}
      role={inMenu ? "menuitem" : undefined}
      onClick={() => onAct(action)}
    />
  );
}

/** A task, and a button for each action it takes. `inMenu`: in a chip's menu, where
 * the page already says which drive and what kind. */
export function TaskRow({ task: t, busy, inMenu = false, onAct }: {
  task: Task;
  busy: boolean;
  inMenu?: boolean;
  onAct: (action: TaskActionName) => void;
}) {
  const kind = KINDS[t.kind];
  const Icon = kind.icon;
  const p = t.progress;
  const facts = [
    inMenu ? null : t.drive,
    inMenu ? null : kind.label,
    STATES[t.state],
    progressText(t),
    t.speed && t.state === "running" ? `${formatSize(t.speed)}/s` : null,
  ].filter(Boolean);
  const buttons = t.actions.length > 0 && (
    <div className={`flex shrink-0 items-center gap-1 ${inMenu ? "mt-2" : ""}`}>
      {t.actions.map((a) => (
        <ActionButton key={a} action={a} of={t.name} inMenu={inMenu} disabled={busy} onAct={onAct} />
      ))}
    </div>
  );
  return (
    <li className="flex items-start gap-3 px-3 py-2.5">
      <Icon size={16} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium" title={t.name}>
          {t.name}
        </div>
        <div className={`text-[12px] tabular-nums text-muted ${inMenu ? "" : "truncate"}`}>{facts.join(" · ")}</div>
        {!!p?.total && !isStopped(t) && (
          <Progress done={p.done} total={p.total} label={t.name} paused={t.state === "paused" || t.state === "held"} className="mt-1.5" />
        )}
        {(t.error || t.note) && (
          <div className={`mt-1 text-[12px] ${t.error ? "text-danger" : "text-muted"}`}>
            {t.error ?? WAIT_REASONS[t.note ?? ""] ?? t.note}
          </div>
        )}
        {inMenu && buttons}
      </div>
      {!inMenu && buttons}
    </li>
  );
}

// --- those started together ---------------------------------------------------------

export type TaskGroup = { id: string; name: string; tasks: Task[] };

/** The tasks in order, those started together as one where the first of them is.
 * What is left of a group when one remains is that task. */
export function grouped(tasks: Task[]): (Task | TaskGroup)[] {
  const groups = new Map<string, TaskGroup>();
  for (const t of tasks) {
    if (!t.group) continue;
    const g = groups.get(t.group.id);
    if (g) g.tasks.push(t);
    else groups.set(t.group.id, { ...t.group, tasks: [t] });
  }
  const out: (Task | TaskGroup)[] = [];
  for (const t of tasks) {
    const g = t.group && groups.get(t.group.id);
    if (!g || g.tasks.length === 1) out.push(t);
    else if (g.tasks[0] === t) out.push(g);
  }
  return out;
}

const TOGETHER: TaskActionName[] = ["pause", "resume", "first", "retry", "cancel", "dismiss"];

/** The actions that make sense for a group: those one of its tasks takes now. */
export const together = (tasks: Task[]) => TOGETHER.filter((a) => tasks.some((t) => t.actions.includes(a)));

/** Things started together: folded to a line saying how they are (`facts`), with `actions` for all of them. */
export function GroupRow({ Icon, name, facts, actions, progress, children }: {
  Icon: LucideIcon;
  name: string;
  facts: string[];
  actions: ReactNode;
  progress?: ReactNode;
  /** Its rows, asked for once it is open. */
  children: () => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const list = useId();
  return (
    <li>
      <div className="flex items-start gap-3 px-3 py-2.5">
        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          aria-controls={list}
          className="flex min-w-0 flex-1 items-start gap-3 rounded text-left outline-none focus-visible:ring-2 focus-visible:ring-accent"
        >
          <Icon size={16} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            <span className="flex items-center gap-1 text-sm font-medium">
              <span className="truncate" title={name}>{name}</span>
              <ChevronRight size={14} className={`shrink-0 text-muted transition-transform ${open ? "rotate-90" : ""}`} aria-hidden="true" />
            </span>
            <span className="block truncate text-[12px] tabular-nums text-muted">{facts.join(" · ")}</span>
            {progress}
          </span>
        </button>
        <div className="flex shrink-0 items-center gap-1">{actions}</div>
      </div>
      <ul id={list} hidden={!open} className="divide-y divide-line border-t border-line bg-ink/3 pl-4">
        {open && children()}
      </ul>
    </li>
  );
}

export function TaskGroupRow({ group, busy, onAct, onActAll }: {
  group: TaskGroup;
  busy: boolean;
  onAct: (task: Task, action: TaskActionName) => void;
  onActAll: (action: TaskActionName) => void;
}) {
  const { tasks } = group;
  const drives = [...new Set(tasks.map((t) => t.drive))];
  const states = new Map<Task["state"], number>();
  for (const t of tasks) states.set(t.state, (states.get(t.state) ?? 0) + 1);
  const facts = [
    drives.length === 1 ? drives[0] : null,
    `${tasks.length.toLocaleString()} tasks`,
    ...[...states].map(([state, n]) => `${n.toLocaleString()} ${STATES[state].toLowerCase()}`),
  ].filter((f) => f !== null);
  return (
    <GroupRow
      Icon={KINDS[tasks[0].kind].icon}
      name={group.name}
      facts={facts}
      actions={together(tasks).map((a) => <ActionButton key={a} action={a} all of={group.name} disabled={busy} onAct={onActAll} />)}
    >
      {() => <Rows items={tasks} row={(t) => <TaskRow key={t.id} task={t} busy={busy} onAct={(a) => onAct(t, a)} />} />}
    </GroupRow>
  );
}

// --- on a page ----------------------------------------------------------------------

/** The tasks of these kinds in a drive, for a page's WorkChip. `known` is what the
 * page itself knows of its jobs (their states). When that changes the list is asked
 * for, and the other way round: a task may be started or stopped on another device. */
export function useWork(drive: string, kinds: Task["kind"][], known?: string | null): Task[] {
  const queryClient = useQueryClient();
  const list = useTasks().data;
  const tasks =
    list?.tasks.filter((t) => kinds.includes(t.kind) && (t.drive === null || t.drive === drive) && (!isStopped(t) || t.state === "error")) ?? [];
  useEffect(() => {
    void queryClient.invalidateQueries({ queryKey: tasksKey });
  }, [known, queryClient]);
  const states = list && tasks.map((t) => `${t.kind}:${t.state}`).join();
  const last = useRef({ drive, states });
  const mine = kinds.join();
  useEffect(() => {
    const was = last.current;
    last.current = { drive, states };
    if (was.drive !== drive || was.states === undefined || was.states === states) return;
    for (const kind of mine.split(",") as Task["kind"][]) {
      const key = PAGES[kind]?.(drive);
      if (key) void queryClient.invalidateQueries({ queryKey: key });
    }
  }, [drive, states, mine, queryClient]);
  return tasks;
}

/** What is being worked on for this page, in the line of a fixed height under its
 * title: it comes and goes without moving anything. Opens to how far each task is,
 * and what can be done about it. */
export function WorkChip({ tasks, details = "Details", onDetails }: { tasks: Task[]; details?: string; onDetails?: () => void }) {
  const navigate = useNavigate();
  const { busy, error, act } = useTaskActions();
  const t = tasks[0];
  if (!t) return null;
  const { icon: Icon, short } = KINDS[t.kind];
  const p = t.progress;
  const failed = t.error !== null;
  const how = failed ? (t.state === "error" ? "failed" : "stopped") : t.state === "paused" || t.state === "held" ? "paused" : p?.total ? `${Math.floor((p.done / p.total) * 100)}%` : "";
  const label = `${short}${how ? `, ${how}` : ""}${tasks.length > 1 ? `, and ${tasks.length - 1} more` : ""}`;
  return (
    <Menu
      label={label}
      align="start"
      width="w-80 max-w-[calc(100vw-1rem)]"
      buttonClass={`inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg bg-ink/6 px-2.5 text-[13px] tabular-nums transition-colors hover:bg-ink/10 ${failed ? "text-danger" : "text-ink"}`}
      trigger={
        <>
          <Icon size={14} className="shrink-0" aria-hidden="true" />
          <span className="hidden @lg:inline">{short}</span>
          {how && <span className={failed ? "" : "text-muted"}>{how}</span>}
          {tasks.length > 1 && <span className="text-muted">+{tasks.length - 1}</span>}
        </>
      }
    >
      {(close) => (
        <>
          <ul className="divide-y divide-line">
            {tasks.map((task) => (
              <TaskRow key={task.id} task={task} busy={busy} inMenu onAct={(a) => void act(task, a)} />
            ))}
          </ul>
          <ErrorNote>{error}</ErrorNote>
          <MenuDivider />
          {onDetails && (
            <MenuItem onSelect={() => (close(), onDetails())}>
              <Info size={16} />
              {details}
            </MenuItem>
          )}
          <MenuItem onSelect={() => (close(), navigate("/tasks"))}>
            <ListChecks size={16} />
            All tasks
          </MenuItem>
        </>
      )}
    </Menu>
  );
}

/** Something about the whole page to know or to start, above what it lists. */
export function Offer({ children }: { children: ReactNode }) {
  return <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-line bg-ink/4 px-3 py-2 text-sm">{children}</div>;
}
