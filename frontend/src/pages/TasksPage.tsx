import { ListChecks, Pause, Play } from "lucide-react";

import { api, type Task, type TaskActionName } from "../api";
import { ListSection, Rows } from "../components/more";
import { PageHeader, Trail } from "../components/pageBars";
import { Main, Page, Topbar } from "../components/shell";
import { Empty, RowsSkeleton } from "../components/states";
import { Button, ErrorNote } from "../components/ui";
import { grouped, isStopped, isUpload, Offer, TaskGroupRow, TaskRow, useTaskActions, useTasks } from "../components/work";

const POLL_MS = 1000;

/** Everything the server and the browsers are working on but the uploads, which have
 * a page of their own: rewriting, tag reading, video previews, and what waits to go to Telegram. Each task offers what it can do;
 * those started together are one row, which opens to them. */
export default function TasksPage() {
  const query = useTasks(POLL_MS);
  const { error, busy, run, act, actTogether } = useTaskActions();
  const d = query.data;

  const tasks = d?.tasks.filter((t) => !isUpload(t)) ?? [];
  const going = tasks.filter((t) => !isStopped(t));
  const stopped = tasks.filter(isStopped);

  return (
    <Page>
      <Topbar>
        <Trail steps={[{ name: "All drives", to: "/" }, { name: "Tasks" }]} />
      </Topbar>
      <Main narrow>
        <PageHeader
          title="Tasks"
          actions={
            d && (
              <Button
                size="sm"
                disabled={busy}
                onClick={() => void run(() => api.holdTasks(!d.held))}
                title="Rewriting, tag reading, hashing and video previews, and their sends to Telegram. Uploads and downloads go on."
              >
                {d.held ? <Play size={14} aria-hidden="true" /> : <Pause size={14} aria-hidden="true" />}
                {d.held ? "Resume background work" : "Pause background work"}
              </Button>
            )
          }
        >
          <span className="truncate">
            {!d ? !query.error && "Loading…" : [going.length > 0 && `${going.length.toLocaleString()} going on`, stopped.length > 0 && `${stopped.length.toLocaleString()} stopped`].filter(Boolean).join(" · ") || "Nothing is going on"}
          </span>
        </PageHeader>
        <div className="mt-5 space-y-6">
          <ErrorNote>{error ?? query.error?.message}</ErrorNote>
          {!d ? (
            !query.error && <RowsSkeleton count={4} />
          ) : (
            <>
              {d.held && (
                <Offer>Background work is paused. Uploads and downloads go on.</Offer>
              )}
              {tasks.length === 0 && (
                <Empty title="Nothing is going on" Icon={ListChecks}>
                  What the server works on in the background shows here: previews, faces, music tags, and what waits to go to Telegram.
                </Empty>
              )}
              {going.length > 0 && <Section title="Going on" tasks={going} busy={busy} act={act} actTogether={actTogether} />}
              {stopped.length > 0 && <Section title="Stopped" tasks={stopped} busy={busy} act={act} actTogether={actTogether} />}
              {d.hidden > 0 && (
                <p className="text-sm text-muted">
                  {d.hidden === 1 ? "1 task is" : `${d.hidden} tasks are`} in a locked drive. Unlock it to see{" "}
                  {d.hidden === 1 ? "it" : "them"}.
                </p>
              )}
            </>
          )}
        </div>
      </Main>
    </Page>
  );
}

function Section({
  title,
  tasks,
  busy,
  act,
  actTogether,
}: {
  title: string;
  tasks: Task[];
  busy: boolean;
  act: (task: Task, action: TaskActionName) => Promise<void>;
  actTogether: (group: string, action: TaskActionName) => Promise<void>;
}) {
  return (
    <ListSection title={title}>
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
    </ListSection>
  );
}
