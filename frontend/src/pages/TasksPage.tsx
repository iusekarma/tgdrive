import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronsUp,
  Database,
  Download,
  Film,
  Fingerprint,
  Image,
  Link as LinkIcon,
  Magnet,
  Package,
  Pause,
  Play,
  RefreshCw,
  RotateCw,
  ScanFace,
  ScanSearch,
  Tag,
  CalendarClock,
  Upload,
  X,
  type LucideIcon,
} from "lucide-react";
import { useState } from "react";

import { api, type Task, type TaskActionName } from "../api";
import { Page, Topbar } from "../components/shell";
import { Button, ErrorNote } from "../components/ui";
import { formatSize } from "../format";

const POLL_MS = 1000;

const KINDS: Record<Task["kind"], { icon: LucideIcon; label: string }> = {
  upload: { icon: Upload, label: "Upload" },
  import: { icon: LinkIcon, label: "Download from a link" },
  torrent: { icon: Magnet, label: "Torrent" },
  reformat: { icon: RefreshCw, label: "Rewrite" },
  tags: { icon: Tag, label: "Music tags" },
  dates: { icon: CalendarClock, label: "Photo dates" },
  hashes: { icon: Fingerprint, label: "File hashes" },
  vision: { icon: ScanSearch, label: "Photo search" },
  faces: { icon: ScanFace, label: "Faces" },
  fullfaces: { icon: ScanFace, label: "Faces" },
  model: { icon: Download, label: "Model" },
  preview: { icon: Film, label: "Video preview" },
  pack: { icon: Package, label: "Waiting to send" },
  thumbs: { icon: Image, label: "Waiting to send" },
  backup: { icon: Database, label: "Snapshot" },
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
  pause: { icon: Pause, label: "Pause" },
  resume: { icon: Play, label: "Resume" },
  retry: { icon: RotateCw, label: "Retry" },
  cancel: { icon: X, label: "Cancel" },
  dismiss: { icon: X, label: "Dismiss" },
};

const STOPPED: Task["state"][] = ["error", "done", "cancelled"];

/** Everything the server and the browsers are working on, in one list:
 * uploads, downloads from links and torrents, rewriting, tag reading, video
 * previews, and what waits to go to Telegram. Each task offers what it can do. */
export default function TasksPage() {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: ["tasks"], queryFn: api.tasks, refetchInterval: POLL_MS, staleTime: 0 });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const d = query.data;

  const run = async (what: () => Promise<unknown>) => {
    setError(null);
    setBusy(true);
    try {
      await what();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
      void queryClient.invalidateQueries({ queryKey: ["tasks"] });
    }
  };

  const going = d?.tasks.filter((t) => !STOPPED.includes(t.state)) ?? [];
  const stopped = d?.tasks.filter((t) => STOPPED.includes(t.state)) ?? [];

  return (
    <Page>
      <Topbar>
        <span className="min-w-0 truncate px-1 text-[15px] font-semibold tracking-tight">Tasks</span>
        {d && (
          <div className="ml-auto flex items-center gap-1">
            <Button
              size="sm"
              disabled={busy}
              onClick={() => void run(() => api.holdTasks(!d.held))}
              title="Rewriting, tag reading, hashing and video previews, and their sends to Telegram. Uploads and downloads go on."
            >
              {d.held ? <Play size={14} aria-hidden="true" /> : <Pause size={14} aria-hidden="true" />}
              {d.held ? "Resume background work" : "Pause background work"}
            </Button>
          </div>
        )}
      </Topbar>
      <main className="mx-auto w-full max-w-4xl space-y-6 px-4 pb-24 pt-6 @3xl:px-8">
        <ErrorNote>{error ?? query.error?.message}</ErrorNote>
        {!d ? (
          !query.error && <p className="text-sm text-muted">Loading…</p>
        ) : (
          <>
            {d.held && (
              <p className="rounded-lg border border-line bg-ink/4 px-3 py-2 text-sm">
                Background work is paused. Uploads and downloads go on.
              </p>
            )}
            <Section title="Going on" tasks={going} empty="Nothing is going on." busy={busy} run={run} />
            {stopped.length > 0 && <Section title="Stopped" tasks={stopped} busy={busy} run={run} />}
            {d.hidden > 0 && (
              <p className="text-sm text-muted">
                {d.hidden === 1 ? "1 task is" : `${d.hidden} tasks are`} in a locked drive. Unlock it to see{" "}
                {d.hidden === 1 ? "it" : "them"}.
              </p>
            )}
          </>
        )}
      </main>
    </Page>
  );
}

function Section({
  title,
  tasks,
  empty,
  busy,
  run,
}: {
  title: string;
  tasks: Task[];
  empty?: string;
  busy: boolean;
  run: (what: () => Promise<unknown>) => Promise<void>;
}) {
  return (
    <section>
      <h2 className="mb-2 text-[13px] font-semibold text-muted">{title}</h2>
      {tasks.length === 0 ? (
        <p className="text-sm text-muted">{empty}</p>
      ) : (
        <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
          {tasks.map((t) => (
            <Row key={t.id} task={t} busy={busy} run={run} />
          ))}
        </ul>
      )}
    </section>
  );
}

function Row({
  task: t,
  busy,
  run,
}: {
  task: Task;
  busy: boolean;
  run: (what: () => Promise<unknown>) => Promise<void>;
}) {
  const kind = KINDS[t.kind];
  const Icon = kind.icon;
  const p = t.progress;
  const share = p && p.total ? Math.min(1, p.done / p.total) : null;
  const facts = [
    t.drive,
    kind.label,
    STATES[t.state],
    progressText(t),
    t.speed && t.state === "running" ? `${formatSize(t.speed)}/s` : null,
  ].filter(Boolean);
  return (
    <li className="flex items-start gap-3 px-3 py-2.5">
      <Icon size={16} className="mt-0.5 shrink-0 text-muted" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium" title={t.name}>
          {t.name}
        </div>
        <div className="truncate text-[12px] text-muted">{facts.join(" · ")}</div>
        {share !== null && !STOPPED.includes(t.state) && (
          <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-ink/8">
            <div className="h-full rounded-full bg-accent" style={{ width: `${share * 100}%` }} />
          </div>
        )}
        {(t.error || t.note) && (
          <div className={`mt-1 text-[12px] ${t.error ? "text-danger" : "text-muted"}`}>{t.error ?? t.note}</div>
        )}
      </div>
      {t.actions.length > 0 && (
        <div className="flex shrink-0 items-center gap-1">
          {t.actions.map((a) => {
            const { icon: ActionIcon, label } = ACTIONS[a];
            return (
              <Button
                key={a}
                size="sm"
                disabled={busy}
                aria-label={`${label} ${t.name}`}
                title={label}
                onClick={() => void run(() => api.taskAction(t.id, a))}
              >
                <ActionIcon size={14} aria-hidden="true" />
                <span className="hidden @2xl:inline">{label}</span>
              </Button>
            );
          })}
        </div>
      )}
    </li>
  );
}

function progressText(t: Task): string | null {
  const p = t.progress;
  if (!p) return null;
  if (p.unit === "bytes") return p.total !== null ? `${formatSize(p.done)} of ${formatSize(p.total)}` : formatSize(p.done);
  if (p.unit === "%") return t.state === "running" ? `${p.done}%` : null;
  if (p.done === 0) return `${p.total} ${p.unit}`;
  return `${p.done} of ${p.total} ${p.unit}`;
}
