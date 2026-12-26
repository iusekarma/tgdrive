import { Pause, Play } from "lucide-react";

import { api, type Task, type TaskActionName } from "../api";
import { Rows } from "../components/more";
import { Page, Topbar } from "../components/shell";
import { Button, ErrorNote } from "../components/ui";
import { grouped, isStopped, Offer, TaskGroupRow, TaskRow, useTaskActions, useTasks } from "../components/work";

const POLL_MS = 1000;

/** Everything the server and the browsers are working on, in one list:
 * uploads, downloads from links and torrents, rewriting, tag reading, video
 * previews, and what waits to go to Telegram. Each task offers what it can do;
 * those started together are one row, which opens to them. */
export default function TasksPage() {
  const query = useTasks(POLL_MS);
  const { error, busy, run, act, actTogether } = useTaskActions();
  const d = query.data;

  const going = d?.tasks.filter((t) => !isStopped(t)) ?? [];
  const stopped = d?.tasks.filter((t) => isStopped(t)) ?? [];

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
              <Offer>Background work is paused. Uploads and downloads go on.</Offer>
            )}
            <Section title="Going on" tasks={going} empty="Nothing is going on." busy={busy} act={act} actTogether={actTogether} />
            {stopped.length > 0 && <Section title="Stopped" tasks={stopped} busy={busy} act={act} actTogether={actTogether} />}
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
  act,
  actTogether,
}: {
  title: string;
  tasks: Task[];
  empty?: string;
  busy: boolean;
  act: (task: Task, action: TaskActionName) => Promise<void>;
  actTogether: (group: string, action: TaskActionName) => Promise<void>;
}) {
  return (
    <section>
      <h2 className="mb-2 text-[13px] font-semibold text-muted">{title}</h2>
      {tasks.length === 0 ? (
        <p className="text-sm text-muted">{empty}</p>
      ) : (
        <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
          <Rows
            items={grouped(tasks)}
            row={(t) =>
              "tasks" in t ? (
                <TaskGroupRow key={t.id} group={t} busy={busy} onAct={(task, a) => void act(task, a)} onActAll={(a) => void actTogether(t.id, a)} />
              ) : (
                <TaskRow key={t.id} task={t} busy={busy} onAct={(a) => void act(t, a)} />
              )
            }
          />
        </ul>
      )}
    </section>
  );
}
