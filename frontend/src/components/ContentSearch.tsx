import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { api, type DriveVision, type Vision, type VisionModel } from "../api";
import { formatSize } from "../format";
import { useMinimumMatch } from "../saved";
import { DialogSkeleton } from "./states";
import { Button, Dialog, DialogActions, ErrorNote, useSubmit } from "./ui";
import { Progress, waitText } from "./work";

const visionKey = ["vision"];
const driveVisionKey = (drive: string) => ["vision", drive];
const files = (n: number) => (n === 1 ? "1 photo or video" : `${n.toLocaleString()} photos and videos`);

const working = (d: DriveVision | undefined) => !!d?.job && ["running", "waiting"].includes(d.job.state);

/** Whether photos can be searched by what is in them: on this server, and in
 * the drive. Kept up to date while a model downloads or files are looked at. */
export function useContentSearch(drive: string) {
  const queryClient = useQueryClient();
  const server = useQuery({
    queryKey: visionKey,
    queryFn: api.vision,
    refetchInterval: (q) => (q.state.data?.models.some((m) => m.download?.running) ? 1000 : false),
  });
  const here = useQuery({
    queryKey: driveVisionKey(drive),
    queryFn: () => api.driveVision(drive),
    enabled: server.data?.available === true,
    refetchInterval: (q) => (working(q.state.data) ? 2000 : q.state.data?.enabled && q.state.data.auto && q.state.data.missing > 0 ? 5000 : false),
  });
  const ready = server.data?.ready === true && here.data?.enabled === true;
  // What a search finds changes as files are looked at: refreshed once that is done, or the model has come.
  const busy = working(here.data) || !server.data?.ready;
  const wasBusy = useRef(false);
  useEffect(() => {
    if (wasBusy.current && !busy) {
      void queryClient.invalidateQueries({ queryKey: ["nodes", drive, "gallery"] });
      void queryClient.invalidateQueries({ queryKey: driveVisionKey(drive) });
    }
    wasBusy.current = busy;
  }, [busy, drive, queryClient]);
  return { server: server.data, here: here.data, ready, error: server.error ?? here.error };
}

function ModelChoice({ model, chosen, current, recommended, onChoose }: {
  model: VisionModel;
  chosen: boolean;
  current: boolean;
  recommended: boolean;
  onChoose: () => void;
}) {
  return (
    <label className={`block cursor-pointer rounded-xl border p-3 transition-colors has-focus-visible:border-accent ${chosen ? "border-accent bg-accent/8" : "border-line hover:border-ink/25"}`}>
      <span className="flex items-center gap-2">
        <input type="radio" name="vision-model" checked={chosen} onChange={onChoose} className="accent-[var(--accent)]" />
        <span className="flex-1 text-sm font-medium">
          {model.name}
          {recommended && <span className="ml-2 text-xs font-normal text-accent">Recommended</span>}
        </span>
        <span className="inline-flex items-center gap-1 text-xs text-muted">
          {model.installed && <Check size={13} aria-hidden="true" />}
          {current ? "In use" : model.installed ? "Downloaded" : formatSize(model.size)}
        </span>
      </span>
      <span className="mt-1 block pl-6 text-[13px] text-muted">
        {model.about} {model.license} licence,{" "}
        <a href={model.source} target="_blank" rel="noreferrer" className="underline underline-offset-2 hover:text-ink">
          source
        </a>
        .
      </span>
    </label>
  );
}

/** How close a match has to be; the middle is what is usual for the model. */
function MinimumMatch() {
  const [match, setMatch] = useMinimumMatch();
  return (
    <div className="border-t border-line pt-4">
      <span className="flex h-8 items-center justify-between">
        <label htmlFor="minimum-match" className="font-medium">
          Minimum match
        </label>
        {match !== 0 && (
          <Button size="sm" onClick={() => setMatch(0)}>
            Reset
          </Button>
        )}
      </span>
      <input
        id="minimum-match"
        type="range"
        min={-1}
        max={1}
        step={0.25}
        value={match}
        aria-valuetext={match === 0 ? "As usual" : match < 0 ? "More results" : "Closer matches"}
        onChange={(e) => setMatch(Number(e.target.value))}
        className="mt-2 block w-full accent-accent"
      />
      <span aria-hidden="true" className="mt-1 flex justify-between text-[13px] text-muted">
        <span>More results</span>
        <span>Closer matches</span>
      </span>
      <p className="mt-2 text-[13px] text-muted">For searching by content and Find similar, in every drive, in this browser.</p>
    </div>
  );
}

/** Sets up searching photos by what is in them: the model, once for the
 * server, and turning it on in this drive. Later, how far it is, and changing it. */
export function ContentSearchDialog({ drive, onClose }: { drive: string; onClose: () => void }) {
  const queryClient = useQueryClient();
  const { server, here, error: failed } = useContentSearch(drive);
  const features = useQuery({ queryKey: ["features"], queryFn: api.features, staleTime: Infinity });
  const { busy, error, run } = useSubmit();
  const [picked, setPicked] = useState<string | null>(null);
  const [changing, setChanging] = useState(false);
  const [turningOff, setTurningOff] = useState(false);
  const [asked, setAsked] = useState<number | null>(null);

  const setServer = (v: Vision) => queryClient.setQueryData(visionKey, v);
  const setHere = (v: DriveVision) => queryClient.setQueryData(driveVisionKey(drive), v);
  const current = server?.models.find((m) => m.id === server.model);
  const choosing = server !== undefined && (changing || !current || here?.enabled === false);
  const choice = picked ?? server?.model ?? server?.models[0]?.id ?? "";
  const chosen = server?.models.find((m) => m.id === choice);
  const spare = server?.models.filter((m) => m.installed && m.id !== server.model) ?? [];
  const job = here?.job;
  // New files wait to be asked for, and nothing is at them.
  const waiting = here !== undefined && !here.auto && here.missing > 0 && (!job || job.state === "done");

  const start = () =>
    run(async () => {
      if (choice !== server?.model || !current?.installed) setServer(await api.useVisionModel(choice));
      setHere(await api.setDriveVision(drive, true));
      setChanging(false);
    });

  return (
    <Dialog title="Search photos by what’s in them" onClose={onClose}>
      <ErrorNote>{failed?.message}</ErrorNote>
      {!failed && (!server || (server.available && !here)) && <DialogSkeleton />}
      {server && !server.available && (
        <div className="space-y-3 text-sm">
          {server.lacking.length > 0 ? (
            <>
              <p>This server doesn’t have the software for it yet: {server.lacking.join(", ")}.</p>
              <p className="text-muted">
                With Docker, set <code>TGDRIVE_VISION=true</code> in the .env next to compose.yaml and rebuild. Without it,
                install <code>backend/requirements-search.txt</code>. Then restart, and choose a model here.
              </p>
            </>
          ) : (
            <p>
              It is turned off on this server, by <code>TGDRIVE_VISION</code>.
            </p>
          )}
          <DialogActions>
            <Button onClick={onClose}>Close</Button>
          </DialogActions>
        </div>
      )}

      {server?.available && here && choosing && (
        <div className="space-y-4">
          <p className="text-sm text-muted">
            Find photos and videos by describing them, like “dog on a beach”. A model on your server looks at their
            thumbnails, so what is in them never leaves it. English works best.
          </p>
          <fieldset className="space-y-2">
            <legend className="mb-2 text-sm font-medium">Model, for every drive on this server</legend>
            {/* The server lists the one to start with first. */}
            {server.models.map((m, i) => (
              <ModelChoice key={m.id} model={m} recommended={i === 0} chosen={m.id === choice} current={m.id === server.model && m.installed} onChoose={() => setPicked(m.id)} />
            ))}
          </fieldset>
          {current && choice !== server.model && (
            <p className="text-[13px] text-muted">
              Every photo and video has to be looked at again with the new model, in all drives that use this. Until then
              a search only finds those done.
            </p>
          )}
          {!here.enabled && (
            <p className="text-[13px] text-muted">
              It will look at the {files(here.total)} already in {drive}, then at each new one.
            </p>
          )}
          <ErrorNote>{error}</ErrorNote>
          <DialogActions>
            <Button onClick={() => (changing ? setChanging(false) : onClose())}>Cancel</Button>
            <Button variant="primary" disabled={busy || (changing && choice === server.model)} onClick={() => void start()}>
              {chosen?.installed
                ? here.enabled ? "Use this model" : `Turn on in ${drive}`
                : here.enabled ? "Download and use" : "Download and turn on"}
            </Button>
          </DialogActions>
        </div>
      )}

      {server?.available && here && !choosing && current && (
        <div className="space-y-4 text-sm">
          {current.download?.running ? (
            <div>
              <p className="mb-2">Downloading {current.name}. You can close this.</p>
              <Progress done={current.download.done} total={current.download.total} label="Downloaded" />
              <p className="mt-2 text-[13px] tabular-nums text-muted">
                {formatSize(current.download.done)} of {formatSize(current.download.total)}
              </p>
            </div>
          ) : !current.installed ? (
            <div className="space-y-3">
              <ErrorNote>{current.download?.error && `The model couldn’t be downloaded: ${current.download.error}.`}</ErrorNote>
              <p>The model isn’t on this server.</p>
              <Button disabled={busy} onClick={() => void run(async () => void setServer(await api.useVisionModel(current.id)))}>
                Download {current.name}
              </Button>
            </div>
          ) : (
            <div>
              <p>
                {here.missing > 0
                  ? `${(here.total - here.missing - here.blank).toLocaleString()} of ${files(here.total)} can be found so far.`
                  : `${files(here.total - here.blank)} can be found.`}
              </p>
              {here.missing > 0 && (
                <div className="mt-2">
                  <Progress done={here.total - here.missing - here.blank} total={here.total - here.blank} label="Looked at" />
                  <p className="mt-2 text-[13px] text-muted">
                    {job?.state === "paused" ? "Paused." : job?.wait ? `${waitText(job.wait)}.` : waiting ? "The rest wait until you have them looked at." : "The rest are being looked at. You can close this."}
                  </p>
                </div>
              )}
              {waiting && (
                <Button size="sm" className="mt-2" disabled={busy} onClick={() => void run(async () => void setHere(await api.lookAtPhotos(drive)))}>
                  Look now
                </Button>
              )}
              {job?.error && <ErrorNote>{job.error}</ErrorNote>}
              {job?.state === "paused" && (
                <Button size="sm" className="mt-2" disabled={busy} onClick={() => void run(async () => {
                  if (here.task) await api.taskAction(here.task, "resume");
                  setHere(await api.driveVision(drive));
                })}>
                  Resume
                </Button>
              )}
            </div>
          )}

          {here.blank > 0 && current.installed && (
            <div className="text-[13px] text-muted">
              <p>
                {here.blank === 1 ? "1 file has" : `${here.blank.toLocaleString()} files have`} no picture to look at yet. A video gets one when it is played here{features.data?.ffmpeg ? ", or the server can make them." : "."}
              </p>
              {features.data?.ffmpeg &&
                (asked === null ? (
                  <Button size="sm" className="mt-2" disabled={busy} onClick={() => void run(async () => setAsked((await api.makeVisionPreviews(drive)).queued))}>
                    Make previews of the videos
                  </Button>
                ) : (
                  <p className="mt-1 text-ink">{asked === 0 ? "None of them is a video." : `Making previews of ${asked === 1 ? "1 video" : `${asked.toLocaleString()} videos`}. See Tasks.`}</p>
                ))}
            </div>
          )}

          <div className="flex items-center gap-2 border-t border-line pt-4">
            <span className="min-w-0 flex-1">
              <span className="block font-medium">{current.name}</span>
              <span className="block text-[13px] text-muted">The model used, in every drive</span>
            </span>
            <Button size="sm" onClick={() => (setPicked(null), setChanging(true))}>
              Change
            </Button>
          </div>
          <MinimumMatch />
          {spare.map((m) => (
            <div key={m.id} className="flex items-center gap-2 text-[13px] text-muted">
              <span className="flex-1">{m.name} is also downloaded, but not used.</span>
              <Button size="sm" disabled={busy} onClick={() => void run(async () => void setServer(await api.removeVisionModel(m.id)))}>
                <Trash2 size={14} aria-hidden="true" />
                Delete ({formatSize(m.size)})
              </Button>
            </div>
          ))}
          <ErrorNote>{error}</ErrorNote>
          {turningOff && <p className="text-[13px]">What was learned from {drive}’s photos is deleted. Turning it on again starts over.</p>}
          <DialogActions>
            {/* First, so it has the focus: not the one that turns it off. */}
            <Button onClick={onClose}>Close</Button>
            <Button
              variant={turningOff ? "danger" : undefined}
              className="order-first mr-auto"
              disabled={busy}
              onClick={() =>
                turningOff
                  ? void run(async () => {
                      setHere(await api.setDriveVision(drive, false));
                      onClose();
                    })
                  : setTurningOff(true)
              }
            >
              {turningOff ? "Delete and turn off" : `Turn off in ${drive}`}
            </Button>
          </DialogActions>
        </div>
      )}
    </Dialog>
  );
}
