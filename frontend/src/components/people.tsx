import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, FolderPlus, ScanFace, UserRound, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";

import { api, ApiError, type DriveFaces, type Faces, type FileFace, type Person } from "../api";
import { useFacePicture } from "../facePictures";
import { formatSize, personUrl } from "../format";
import { compareNames } from "../sorting";
import { countText, foldersKey } from "./albums";
import { FolderList, FolderPicker, ROOT } from "./FolderPicker";
import { Menu, MENU_ROW, MenuDivider, MenuItem } from "./menu";
import { DialogSkeleton, PicksSkeleton } from "./states";
import { arrowKeys, Button, Dialog, DialogActions, ErrorNote, ICON_BUTTON, useSubmit } from "./ui";
import { Progress, waitText } from "./work";

// People: who is in the photos. Setting it up, a face, saying who someone is,
// and the people in one file. Shared by the gallery and the details.

export const facesKey = ["faces"];
const driveFacesKey = (drive: string) => ["faces", drive];
export const peopleKey = (drive: string) => ["people", drive];

const running = (job: DriveFaces["job"] | undefined) => !!job && ["running", "waiting"].includes(job.state);
const working = (d: DriveFaces | undefined) => !!d && (running(d.job) || running(d.full_job) || d.grouping);

/** Refreshes all that shows who is in what, after a correction or once faces were grouped. */
export function useRefreshPeople(drive: string) {
  const queryClient = useQueryClient();
  return useCallback(
    () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: peopleKey(drive) }),
        queryClient.invalidateQueries({ queryKey: driveFacesKey(drive) }),
        queryClient.invalidateQueries({ queryKey: ["nodes", drive, "gallery"] }),
        queryClient.invalidateQueries({ queryKey: foldersKey(drive) }),
      ]),
    [queryClient, drive],
  );
}

/** The most faces one request may say something of. */
export const FACES_AT_ONCE = 1000;

/** Says whose all these faces are, someone new being made once; null: no one's. */
export async function assignAll(drive: string, ids: string[], to: { person: string } | { name: string } | null) {
  for (let i = 0; i < ids.length; i += FACES_AT_ONCE) {
    const { person } = await api.assignFaces(drive, ids.slice(i, i + FACES_AT_ONCE), to);
    if (person) to = { person };
  }
}

/** Says of all these faces that they aren't of who they are with. */
export async function rejectAll(drive: string, ids: string[]) {
  for (let i = 0; i < ids.length; i += FACES_AT_ONCE) await api.rejectFaces(drive, ids.slice(i, i + FACES_AT_ONCE));
}

/** Takes back what was said of all these faces: they are only maybe this person's again. */
export async function unsayAll(drive: string, ids: string[], person: string) {
  for (let i = 0; i < ids.length; i += FACES_AT_ONCE) await api.unsayFaces(drive, ids.slice(i, i + FACES_AT_ONCE), person);
}

/** Says that none of these is a face at all: they are gone from everywhere. */
export async function removeAll(drive: string, ids: string[]) {
  for (let i = 0; i < ids.length; i += FACES_AT_ONCE) await api.removeFaces(drive, ids.slice(i, i + FACES_AT_ONCE));
}

export async function restoreAll(drive: string, ids: string[]) {
  for (let i = 0; i < ids.length; i += FACES_AT_ONCE) await api.restoreFaces(drive, ids.slice(i, i + FACES_AT_ONCE));
}

/** Takes back removing these faces, as they were then: with whoever they were with, for sure or maybe. */
export async function putBack(drive: string, faces: FileFace[]) {
  await restoreAll(drive, faces.map((f) => f.id));
  const nobody = faces.filter((f) => f.nobody).map((f) => f.id);
  if (nobody.length > 0) await assignAll(drive, nobody, null);
  for (const person of new Set(faces.flatMap((f) => f.person ?? []))) {
    const theirs = (maybe: boolean) => faces.filter((f) => f.person === person && f.maybe === maybe).map((f) => f.id);
    try {
      await assignAll(drive, theirs(false), { person });
      await unsayAll(drive, theirs(true), person);
    } catch (e) {
      // Someone without a name is gone with their last face: these are grouped afresh.
      if (!(e instanceof ApiError && e.status === 404)) throw e;
    }
  }
}

/** Whether the server can get a frame of a video, to ask whether it should. */
export const useFrames = () => useQuery({ queryKey: ["features"], queryFn: api.features, staleTime: Infinity }).data?.ffmpeg === true;

/** Shows someone by a face in a video: by the small picture there is of it, or by the frame itself? */
export function FrameDialog({ drive, person, name, face, onClose, onDone }: {
  drive: string;
  /** Their id. */
  person: string;
  name: string | null;
  face: FileFace;
  /** Neither, after all. */
  onClose: () => void;
  /** It is chosen. The frame, if asked for, comes later: a task says how that goes. */
  onDone: () => void;
}) {
  const refresh = useRefreshPeople(drive);
  const { busy, error, run } = useSubmit();
  const choose = (frame: boolean) =>
    void run(async () => {
      await api.chooseCover(drive, person, face.id, frame);
      void refresh();
      onDone();
    });
  return (
    <Dialog title="Get the frame from the video?" onClose={onClose}>
      <div className="flex items-center gap-4">
        <FacePicture drive={drive} id={face.id} className="h-20 w-20" />
        <p className="min-w-0 flex-1 text-pretty text-sm text-muted">
          This face is from a video’s small preview. The frame itself gives a sharper picture of {name ?? "them"}. For that, part of the video is read
          from Telegram, in the background; the small picture shows until then.
        </p>
      </div>
      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        <Button disabled={busy} onClick={() => choose(false)}>
          Use the small picture
        </Button>
        <Button variant="primary" disabled={busy} onClick={() => choose(true)}>
          Get the frame
        </Button>
      </DialogActions>
    </Dialog>
  );
}

/** Has photos and videos looked at for faces again: quickly, or as well as can be? */
export function LookAgainDialog({ drive, files, onClose, onDone }: {
  drive: string;
  files: { id: string; video: boolean; size: number }[];
  onClose: () => void;
  /** They are queued. Told what there is to say. */
  onDone: (notice: string) => void;
}) {
  const refresh = useRefreshPeople(drive);
  const frames = useFrames();
  const { busy, error, run } = useSubmit();
  const [full, setFull] = useState(true);
  const photos = files.filter((f) => !f.video);
  const videos = files.length - photos.length;
  const cost = [
    photos.length > 0 && `Downloads ${photos.length === 1 ? "the photo" : `${photos.length.toLocaleString()} photos`} from Telegram, ${formatSize(photos.reduce((n, f) => n + f.size, 0))}.`,
    videos > 0 && (frames
      ? `Gets up to 64 larger frames of ${videos === 1 ? "the video" : `each of ${videos.toLocaleString()} videos`} again, reading parts of it from Telegram, which takes a while.`
      : `${videos === 1 ? "The video is" : "Videos are"} still looked at by the preview, as this server has no ffmpeg to get larger frames with.`),
  ].filter(Boolean).join(" ");
  const look = () =>
    run(async () => {
      let [queued, paused] = [0, false];
      try {
        for (let i = 0; i < files.length; i += FACES_AT_ONCE) {
          const got = await api.lookAgain(drive, files.slice(i, i + FACES_AT_ONCE).map((f) => f.id), full);
          queued += got.queued;
          paused ||= got.paused;
        }
      } finally {
        await refresh();
      }
      const what = countText(queued);
      onDone(queued === 0 ? "There is nothing to look at there" : paused ? `${what} will be looked at once looking for faces is resumed in Tasks` : `Looking for faces in ${what} again`);
    });
  return (
    <Dialog title={files.length === 1 ? `Look for faces in this ${videos ? "video" : "photo"} again` : `Look for faces in ${countText(files.length)} again`} onClose={onClose}>
      <fieldset className="space-y-2">
        <legend className="sr-only">What to look at</legend>
        <Choice name="faces-again" chosen={full} onChoose={() => setFull(true)} title="High resolution" about={`Finds the most faces, and shows best who they are. ${cost}`} />
        <Choice
          name="faces-again"
          chosen={!full}
          onChoose={() => setFull(false)}
          title={photos.length === 0 ? "Preview" : videos === 0 ? "Thumbnail" : "Thumbnails and previews"}
          about="Quick, with almost nothing to download. Misses small faces, and those found are only maybe someone."
        />
      </fieldset>
      <p className="mt-4 text-pretty text-[13px] text-muted">
        What is found takes the place of the faces there now. What you said stays: names, and what isn’t a face.
      </p>
      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={busy} onClick={() => void look()}>
          Look again
        </Button>
      </DialogActions>
    </Dialog>
  );
}

/** Whether there is anything to say about people: not where finding faces was
 * turned off for the whole server. */
export function usePeopleHere(): boolean {
  const faces = useQuery({ queryKey: facesKey, queryFn: api.faces, staleTime: 60_000 }).data;
  return faces !== undefined && (faces.available || faces.lacking.length > 0);
}

/** Whether there are files to look through that wait to be asked for. */
export const facesWaiting = (d: DriveFaces | undefined) =>
  !!d && d.enabled && !d.auto && (d.missing > 0 || (d.full && d.photos.files > 0)) &&
  [d.job, d.full_job].every((j) => !j || j.state === "done");

/** Finding faces: on this server, and in the drive. Kept up to date while the
 * model downloads, or photos are looked at. */
export function useFaces(drive: string) {
  const refresh = useRefreshPeople(drive);
  const server = useQuery({
    queryKey: facesKey,
    queryFn: api.faces,
    refetchInterval: (q) => (q.state.data?.model.download?.running ? 1000 : false),
  });
  const here = useQuery({
    queryKey: driveFacesKey(drive),
    queryFn: () => api.driveFaces(drive),
    enabled: server.data?.available === true,
    refetchInterval: (q) => (working(q.state.data) ? 2000 : q.state.data?.enabled && q.state.data.auto && q.state.data.missing > 0 ? 5000 : false),
  });
  // Who is who changes when faces were grouped, and which there are when files were looked at; nothing else tells.
  const state = here.data && `${here.data.people}:${here.data.grouping}:${server.data?.ready}:${running(here.data.job)}:${running(here.data.full_job)}`;
  const last = useRef(state);
  useEffect(() => {
    if (last.current !== undefined && state !== undefined && last.current !== state) void refresh();
    last.current = state;
  }, [state, refresh]);
  return { server: server.data, here: here.data, error: server.error ?? here.error };
}

export const usePeople = (drive: string, enabled = true, { alike = false, folder = null }: { alike?: boolean; folder?: string | null } = {}) =>
  useQuery({
    queryKey: alike || folder ? [...peopleKey(drive), "list", folder, alike] : peopleKey(drive),
    queryFn: () => api.people(drive, alike, folder),
    enabled,
    // A sharper picture shows once it is there.
    refetchInterval: (query) => (query.state.data?.people.some((p) => p.getting) ? 2000 : false),
    // The same people in the order before, while another is fetched.
    placeholderData: (before, query) => (query?.queryKey[1] === drive && (query.queryKey[3] ?? null) === folder ? before : undefined),
  });

/** A face, round. `id` null, or no picture of it: an outline. */
export function FacePicture({ drive, id, maybe = false, sharp = false, title, className = "" }: {
  drive: string;
  id: string | null;
  /** Only maybe theirs. Whatever names it has to say so too. */
  maybe?: boolean;
  /** The larger picture there is of a face chosen to show someone by. */
  sharp?: boolean;
  title?: string;
  className?: string;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  const src = useFacePicture(ref, drive, id, sharp);
  // The dashes take their room from the picture, so what is put around it (selected) stays apart from them.
  return (
    <span ref={ref} title={title} className={`relative flex shrink-0 rounded-full ${maybe ? "border-2 border-dashed border-muted p-0.5" : ""} ${className}`}>
      <span className="flex h-full w-full items-center justify-center overflow-hidden rounded-full bg-ink/6">
        {src ? (
          <img src={src} alt="" draggable={false} className="h-full w-full object-cover" />
        ) : src === null ? (
          <UserRound className="h-1/2 w-1/2 text-muted" aria-hidden="true" />
        ) : null}
      </span>
      {maybe && (
        <span aria-hidden="true" className="absolute -bottom-0.5 -right-0.5 flex h-4 w-4 items-center justify-center rounded-full bg-ink text-[11px] font-bold leading-none text-paper">
          ?
        </span>
      )}
    </span>
  );
}

const blurryCover = (p: Person) => p.files === 0 && p.maybe > 0;

/** Someone was named, or said to be `to`, by the face they are shown by: that face is `to`'s for sure. */
export const confirmShown = async (drive: string, shown: Person, to: string) => {
  if (blurryCover(shown) && shown.cover) await api.assignFaces(drive, [shown.cover], { person: to });
};

/** Someone, by the face they are shown by: a blurry one only if they have no other. */
export const PersonPicture = ({ drive, person, className }: { drive: string; person: Person; className?: string }) => (
  <FacePicture drive={drive} id={person.cover} sharp={person.sharp} maybe={blurryCover(person)} className={className} />
);

/** How many photos and videos someone is in, for sure or maybe. */
export const personCount = (p: Person) =>
  p.maybe === 0 ? countText(p.files) : p.files === 0 ? `Maybe in ${countText(p.maybe)}` : `${p.files.toLocaleString()} · ${p.maybe.toLocaleString()} maybe`;

/** The other names of someone with a word of `typed` that their name lacks: why they were found, if not by their name. */
export function foundBy(p: Person, typed: string): string[] {
  const words = typed.toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const missing = words.filter((w) => !p.name?.toLocaleLowerCase().includes(w));
  return p.other_names.filter((n) => missing.some((w) => n.toLocaleLowerCase().includes(w)));
}

const goesBy = (p: Person, name: string) => p.other_names.some((n) => n.toLocaleLowerCase() === name.toLocaleLowerCase());

/** The name of who a face is, or is maybe; null without one. */
export const faceName = (f: FileFace) => (f.name && f.maybe ? `Maybe ${f.name}` : f.name);

/** Why it is only maybe theirs. */
export const whyMaybe = (f: FileFace) =>
  f.maybe ? (f.seen === "video" ? "Seen only in a video preview" : "Seen only in a thumbnail") : undefined;

/** `label`, and why it is only maybe so, for whoever can't see the picture. */
export const withWhy = (f: FileFace, label: string) => (f.maybe ? `${label} (${whyMaybe(f)?.toLowerCase()})` : label);

// --- setting it up ---------------------------------------------------------------

function Choice({ name, chosen, title, about, onChoose }: { name: string; chosen: boolean; title: string; about?: string; onChoose: () => void }) {
  return (
    <label className={`block cursor-pointer rounded-xl border p-3 transition-colors has-focus-visible:border-accent ${chosen ? "border-accent bg-accent/8" : "border-line hover:border-ink/25"}`}>
      <span className="flex items-center gap-2">
        <input type="radio" name={name} checked={chosen} onChange={onChoose} className="accent-[var(--accent)]" />
        <span className="text-sm font-medium">{title}</span>
      </span>
      {about && <span className="mt-1 block pl-6 text-[13px] text-muted">{about}</span>}
    </label>
  );
}

function Look({ label, job, done, total, busy, onResume }: {
  label: string;
  job: DriveFaces["job"];
  done: number;
  total: number;
  busy: boolean;
  onResume: () => void;
}) {
  return (
    <div>
      <p className="mb-2">
        {label}, {done.toLocaleString()} of {total.toLocaleString()}
      </p>
      <Progress done={done} total={total} label={label} paused={job?.state === "paused"} />
      {(job?.state === "paused" || job?.wait) && (
        <p className="mt-2 flex items-center gap-2 text-[13px] text-muted">
          {job.state === "paused" ? "Paused." : job.wait && `${waitText(job.wait)}.`}
          {job.state === "paused" && (
            <Button size="sm" disabled={busy} onClick={onResume}>
              Resume
            </Button>
          )}
        </p>
      )}
      <ErrorNote>{job?.error}</ErrorNote>
    </div>
  );
}

/** Sets up finding people in photos: the model, once for the server, and
 * turning it on in this drive. Later, how far it is, and changing it. */
export function FacesDialog({ drive, folder: opened, onClose }: {
  drive: string;
  /** Picked to begin with, besides those there are. */
  folder?: string;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const refresh = useRefreshPeople(drive);
  const { server, here, error: failed } = useFaces(drive);
  const { busy, error, run } = useSubmit();
  const [picked, setPicked] = useState<boolean | null>(null);
  const [turningOff, setTurningOff] = useState(false);
  const [asked, setAsked] = useState<number | null>(null);
  const features = useQuery({ queryKey: ["features"], queryFn: api.features, staleTime: Infinity });
  const setServer = (v: Faces) => queryClient.setQueryData(facesKey, v);
  const setHere = (v: DriveFaces) => queryClient.setQueryData(driveFacesKey(drive), v);
  const full = picked ?? here?.full ?? false;
  const model = server?.model;
  const waiting = facesWaiting(here);
  // undefined: as it is now.
  const [pickedFolders, setPickedFolders] = useState<string[] | null | undefined>();
  const [adding, setAdding] = useState(opened);
  const [choosing, setChoosing] = useState(false);
  const now = here?.folders ?? null;
  const folders = pickedFolders !== undefined ? pickedFolders : adding ? [...new Set([...(now ?? []), adding])] : now;
  const pickFolders = (next: string[] | null | undefined) => {
    setPickedFolders(next);
    setAdding(undefined);
  };
  const none = folders?.length === 0;
  const elsewhere = here !== undefined && !none && [...(folders ?? [ROOT])].sort().join() !== [...(now ?? [ROOT])].sort().join();
  const there = useQuery({ queryKey: [...driveFacesKey(drive), "photos", folders], queryFn: () => api.photosForFaces(drive, folders), enabled: elsewhere });
  const photos = elsewhere ? there.data : here?.photos;
  const toRead = photos && (photos.files > 0
    ? `Downloads what is left to read from Telegram: ${photos.files.toLocaleString()} ${photos.files === 1 ? "photo" : "photos"}, ${formatSize(photos.size)}.`
    : "There is nothing left to read.");
  const resume = (task: string | null) => () =>
    void run(async () => {
      if (task) await api.taskAction(task, "resume");
      setHere(await api.driveFaces(drive));
    });

  const choice = here && (
    <div className="space-y-4">
      <fieldset className="space-y-2">
        <legend className="mb-2 text-sm font-medium">Where to look</legend>
        <Choice name="faces-where" chosen={folders === null && !choosing} onChoose={() => (pickFolders(null), setChoosing(false))} title={`All of ${drive}`} />
        <Choice name="faces-where" chosen={folders !== null || choosing} onChoose={() => folders === null && setChoosing(true)} title="Only some folders" about="With the folders in them." />
        {folders !== null && <FolderList drive={drive} folders={folders} onChange={(next) => (pickFolders(next), next.length === 0 && setChoosing(true))} />}
        {choosing ? (
          <FolderPicker
            drive={drive}
            chosen={[ROOT, ...(folders ?? [])]}
            label={(name, chosen) => (name === null ? "Open a folder" : chosen ? "Added already" : `Add ${name}`)}
            onPick={(id) => (pickFolders([...(folders ?? []), id]), setChoosing(false))}
            // With none left, back to how it is now.
            onCancel={() => (none && pickFolders(undefined), setChoosing(false))}
          />
        ) : (
          folders !== null && (
            <Button size="sm" onClick={() => setChoosing(true)}>
              <FolderPlus size={15} aria-hidden="true" />
              Add a folder
            </Button>
          )
        )}
        {here.enabled && elsewhere && folders !== null && (
          <p className="text-[13px] text-muted">New photos elsewhere won’t be looked at. People already found there stay.</p>
        )}
      </fieldset>
      <fieldset className="space-y-2">
        <legend className="mb-2 text-sm font-medium">What to look at</legend>
        <Choice name="faces-depth" chosen={!full} onChoose={() => setPicked(false)} title="Thumbnails" about="Quick, with almost nothing to download. Misses people who are small in the picture." />
        <Choice
          name="faces-depth"
          chosen={full}
          onChoose={() => setPicked(true)}
          title="Thumbnails, then the photos themselves"
          about={`Finds more people, in the background. ${toRead ?? ""}`}
        />
      </fieldset>
    </div>
  );
  const save = async () => {
    setHere(await api.setDriveFaces(drive, true, full, folders));
    setPicked(null);
    pickFolders(undefined);
  };

  return (
    <Dialog title="Find people in photos" onClose={onClose}>
      <ErrorNote>{failed?.message}</ErrorNote>
      {!failed && (!server || (server.available && !here)) && <DialogSkeleton />}
      {server && !server.available && (
        <div className="space-y-3 text-sm">
          {server.lacking.length > 0 ? (
            <>
              <p>This server doesn’t have the software for it yet: {server.lacking.join(", ")}.</p>
              <p className="text-muted">
                With Docker, set <code>TGDRIVE_VISION=true</code> in the .env next to compose.yaml and rebuild. Without it,
                install <code>backend/requirements-search.txt</code>. Then restart, and turn it on here.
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

      {server?.available && here && model && !here.enabled && (
        <div className="space-y-4">
          <p className="text-sm text-muted">
            Finds the faces in your photos and videos, and puts those of the same person together for you to name.
            It runs on your server: no face or name leaves it unencrypted.
          </p>
          {choice}
          {!model.installed && (
            <p className="text-[13px] text-muted">
              Needs a model, {formatSize(model.size)}, once for the server: {model.name},{" "}
              <a href={model.source} target="_blank" rel="noreferrer" className="underline underline-offset-2 hover:text-ink">
                {model.license}
              </a>
              .
            </p>
          )}
          <ErrorNote>{error}</ErrorNote>
          <DialogActions>
            <Button onClick={onClose}>Cancel</Button>
            <Button
              variant="primary"
              disabled={busy || choosing}
              onClick={() =>
                void run(async () => {
                  if (!model.installed) setServer(await api.downloadFacesModel());
                  await save();
                })
              }
            >
              {model.installed ? `Turn on in ${drive}` : "Download and turn on"}
            </Button>
          </DialogActions>
        </div>
      )}

      {server?.available && here && model && here.enabled && (
        <div className="space-y-4 text-sm">
          {model.download?.running ? (
            <div>
              <p className="mb-2">Downloading the model. You can close this.</p>
              <Progress done={model.download.done} total={model.download.total} label="Downloaded" />
              <p className="mt-2 text-[13px] tabular-nums text-muted">
                {formatSize(model.download.done)} of {formatSize(model.download.total)}
              </p>
            </div>
          ) : !model.installed ? (
            <div className="space-y-3">
              <ErrorNote>{model.download?.error && `The model couldn’t be downloaded: ${model.download.error}.`}</ErrorNote>
              <p>The model isn’t on this server.</p>
              <Button disabled={busy} onClick={() => void run(async () => void setServer(await api.downloadFacesModel()))}>
                Download it ({formatSize(model.size)})
              </Button>
            </div>
          ) : (
            <>
              {waiting && (
                <div>
                  <p>{countText(Math.max(here.missing, here.full ? here.photos.files : 0))} still to look at. They wait until you ask.</p>
                  <Button size="sm" className="mt-2" disabled={busy} onClick={() => void run(async () => void setHere(await api.lookForFaces(drive)))}>
                    Look now
                  </Button>
                </div>
              )}
              {!waiting && here.missing > 0 && (
                <Look label="Looking at thumbnails" job={here.job} busy={busy} onResume={resume(here.task)}
                  done={here.total - here.blank - here.missing} total={here.total - here.blank} />
              )}
              {!waiting && here.full && here.missing === 0 && here.photos.files > 0 && here.full_job && (
                <Look label="Reading photos" job={here.full_job} busy={busy} onResume={resume(here.full_task)}
                  done={Math.max(0, here.full_job.total - here.photos.files)} total={Math.max(here.full_job.total, here.photos.files)} />
              )}
              <p className="text-muted">
                Faces are in {countText(here.with_faces)} so far.
                {here.grouping && " Those of the same person are being put together."}
                {!waiting && here.missing > 0 && " You can close this."}
              </p>
              {here.folders !== null && here.total === 0 && <p>There are no photos or videos in the folders chosen, or they are in the trash.</p>}
              {here.unframed > 0 && (
                <div className="text-[13px] text-muted">
                  <p>
                    {here.unframed === 1 ? "1 video has" : `${here.unframed.toLocaleString()} videos have`} no preview yet, which
                    is what is looked at. A video gets one when it is played here{features.data?.ffmpeg ? ", or the server can make them." : "."}
                  </p>
                  {features.data?.ffmpeg &&
                    (asked === null ? (
                      <Button size="sm" className="mt-2" disabled={busy} onClick={() => void run(async () => setAsked((await api.makeFacePreviews(drive)).queued))}>
                        Make previews of the videos
                      </Button>
                    ) : (
                      <p className="mt-1 text-ink">Making previews of {asked === 1 ? "1 video" : `${asked.toLocaleString()} videos`}. See Tasks.</p>
                    ))}
                </div>
              )}
            </>
          )}
          <div className="border-t border-line pt-4">{choice}</div>
          <ErrorNote>{error}</ErrorNote>
          {turningOff && (
            <p className="text-[13px]">Every person found in {drive} is deleted, with the names you gave. Photos stay. Turning it on again starts over.</p>
          )}
          <DialogActions>
            {/* First, so it has the focus: not the one that turns it off. */}
            <Button onClick={onClose}>Close</Button>
            {(full !== here.full || elsewhere) && (
              <Button variant="primary" disabled={busy || choosing} onClick={() => void run(save)}>
                Save
              </Button>
            )}
            <Button
              variant={turningOff ? "danger" : undefined}
              className="order-first mr-auto"
              disabled={busy}
              onClick={() =>
                turningOff
                  ? void run(async () => {
                      setHere(await api.setDriveFaces(drive, false));
                      await refresh();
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

// --- saying who someone is -------------------------------------------------------

const OTHER_NAMES_MAX = 50;

/** What else someone with a name goes by: a pet name, a handle. Searches find them by these too.
 * Each is saved as it is added or removed. */
export function OtherNamesDialog({ drive, person, onClose }: { drive: string; person: Person; onClose: () => void }) {
  const refresh = useRefreshPeople(drive);
  const [names, setNames] = useState(person.other_names);
  const [typed, setTyped] = useState("");
  const { busy, error, run } = useSubmit();
  const input = useRef<HTMLInputElement>(null);
  const next = typed.trim().replace(/\s+/g, " ");
  const same = (a: string) => a.toLocaleLowerCase() === next.toLocaleLowerCase();
  const all = next && !names.some(same) && !same(person.name ?? "") ? [...names, next] : names;
  const full = names.length >= OTHER_NAMES_MAX;

  async function save(changed: string[]) {
    if (changed !== names) {
      await api.updatePerson(drive, person.id, { other_names: changed });
      setNames(changed);
      void refresh();
    }
  }
  function add(e: FormEvent) {
    e.preventDefault();
    input.current?.focus();
    void run(async () => {
      await save(all);
      // Unless the next one is being typed already.
      setTyped((now) => (now === typed ? "" : now));
    });
  }
  function remove(name: string) {
    input.current?.focus();
    void run(() => save(names.filter((other) => other !== name)));
  }
  return (
    <Dialog title={`Other names for ${person.name ?? "them"}`} onClose={onClose}>
      <p className="text-pretty text-sm text-muted">
        A pet name, a maiden name, a social handle. Searching for any of them finds {person.name ?? "them"} too, who is still shown as{" "}
        {person.name ?? "before"}.
      </p>
      {names.length > 0 && (
        <ul className="mt-4 flex flex-wrap gap-2">
          {names.map((n) => (
            <li key={n} className="flex max-w-full items-center rounded-lg bg-ink/6 pl-3 text-sm">
              <span className="min-w-0 truncate" title={n}>
                {n}
              </span>
              <button
                type="button"
                aria-label={`Remove ${n}`}
                disabled={busy}
                onClick={() => remove(n)}
                className={ICON_BUTTON}
              >
                <X size={14} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={add} className="mt-4 flex items-center gap-3">
        <input
          ref={input}
          data-autofocus
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
          placeholder={full ? `At most ${OTHER_NAMES_MAX}` : "Another name or @handle"}
          aria-label="Another name"
          autoComplete="off"
          maxLength={100}
          disabled={full}
          className="h-9 min-w-0 flex-1 rounded-lg border border-line bg-paper px-3 text-sm outline-none focus:border-accent"
        />
        <Button type="submit" disabled={busy || !next || full}>
          Add
        </Button>
      </form>
      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        {/* A name typed but not added yet is saved too. */}
        <Button
          variant="primary"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              await save(all);
              onClose();
            })
          }
        >
          Done
        </Button>
      </DialogActions>
    </Dialog>
  );
}

/** How many of several people's faces are shown when they are made one. */
const FACES_SHOWN = 14;

/** Says who a face, or everyone in a group, is: someone new by name, or one
 * of the people there are, those who look most like them first. */
export function WhoDialog({
  drive,
  title,
  face,
  others: also = [],
  note = "Their photos are put together under one name, and any other name they had still finds them. To undo it later, their faces have to be grouped from the start.",
  of,
  not,
  initial = "",
  confirm = false,
  keeps,
  onName,
  onPerson,
  onClose,
}: {
  drive: string;
  title: string;
  /** Whom it is about. */
  face: string | null;
  /** More of them, if it is about several people who are one. */
  others?: { id: string; cover: string | null }[];
  /** What happens to several, if they aren't people but only faces. */
  note?: string;
  /** The id of that face or person, for whoever is most like them to come first. */
  of: string;
  /** A person who can't be chosen: the one it is about. */
  not?: string;
  initial?: string;
  /** Ask once more when someone is chosen, as it can't be undone. */
  confirm?: boolean;
  /** The name that stays then, if not that of the one chosen. */
  keeps?: string | null;
  /** Left out where only someone there is can be chosen. */
  onName?: (name: string) => Promise<void>;
  onPerson: (person: Person) => Promise<void>;
  onClose: () => void;
}) {
  const people = usePeople(drive);
  const near = useQuery({ queryKey: [...peopleKey(drive), "likeness", of], queryFn: () => api.peopleLikeness(drive, of) });
  const [name, setName] = useState(initial);
  const [same, setSame] = useState<Person | null>(null);
  /** Whether that one was only found by another name of theirs, so someone else may well have it as their name. */
  const [byOther, setByOther] = useState(false);
  const { busy, error, setError, run } = useSubmit();
  const typed = name.trim();
  const wanted = typed === initial ? "" : typed.toLocaleLowerCase();
  const others = (people.data?.people ?? []).filter((p) => p.id !== not && !also.some((a) => a.id === p.id));
  const likeness = (p: Person) => near.data?.likeness[p.id] ?? -2; // less than any
  // Not before their order is known, for no one to move away from under the pointer.
  const shown = (near.isPending ? [] : others)
    .filter((p) => (wanted ? [p.name ?? "", ...p.other_names].some((n) => n.toLocaleLowerCase().includes(wanted)) : p.name || !onName))
    .sort((a, b) => likeness(b) - likeness(a) || (a.name && b.name ? compareNames(a.name, b.name) : a.name ? -1 : b.name ? 1 : b.files - a.files || b.maybe - a.maybe));

  const choose = (person: Person, other = false) => (confirm ? (setSame(person), setByOther(other)) : void run(() => onPerson(person)));

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!typed) return setError("Enter a name.");
    const known = typed === initial ? undefined : others.find((p) => p.name?.toLocaleLowerCase() === typed.toLocaleLowerCase());
    const also = known || typed === initial ? undefined : others.find((p) => goesBy(p, typed));
    if (known) choose(known);
    else if (also) choose(also, true);
    else if (onName) void run(() => onName(typed));
    else if (shown.length === 1) choose(shown[0]);
    else setError("Choose someone from the list.");
  }

  if (same) {
    return (
      <Dialog title="The same person?" onClose={onClose}>
        <div className="flex items-center justify-center gap-4 py-2">
          <FacePicture drive={drive} id={face} className="h-24 w-24" />
          {also.length > 0 && <span className="text-sm text-muted">+{also.length.toLocaleString()}</span>}
          <PersonPicture drive={drive} person={same} className="h-24 w-24" />
        </div>
        <p className="mt-3 text-pretty text-center text-sm text-muted">
          {byOther && `${same.name} also goes by ${typed}. `}
          Their photos are put together{(keeps ?? same.name) ? `, as ${keeps ?? same.name}` : ""}, and any other name they had still finds them. To
          undo it later, their faces have to be grouped from the start.
        </p>
        <div className="mt-4">
          <ErrorNote>{error}</ErrorNote>
        </div>
        <DialogActions>
          <Button onClick={() => setSame(null)}>Back</Button>
          {byOther && onName && (
            <Button disabled={busy} onClick={() => void run(() => onName(typed))}>
              No, another {typed}
            </Button>
          )}
          <Button variant="primary" disabled={busy} onClick={() => void run(() => onPerson(same))}>
            Same person
          </Button>
        </DialogActions>
      </Dialog>
    );
  }
  return (
    <Dialog title={title} onClose={onClose}>
      <div onKeyDown={(e) => arrowKeys(e, "list", "li button:enabled")}>
        {also.length > 0 && (
          <div className="mb-4">
            <div className="flex flex-wrap items-center gap-1.5">
              {[face, ...also.map((p) => p.cover)].slice(0, FACES_SHOWN).map((id, i) => (
                <FacePicture key={i} drive={drive} id={id} className="h-12 w-12" />
              ))}
              {also.length + 1 > FACES_SHOWN && <span className="pl-1 text-sm text-muted">+{(also.length + 1 - FACES_SHOWN).toLocaleString()}</span>}
            </div>
            <p className="mt-3 text-pretty text-sm text-muted">{note}</p>
          </div>
        )}
        <form onSubmit={submit} className="flex items-center gap-3">
          {also.length === 0 && <FacePicture drive={drive} id={face} className="h-14 w-14" />}
          <input
            data-autofocus
            value={name}
            onChange={(e) => (setName(e.target.value), setError(null))}
            placeholder={onName ? "Name" : "Find someone"}
            aria-label={onName ? "Name" : "Find someone"}
            autoComplete="off"
            maxLength={100}
            className="h-9 min-w-0 flex-1 rounded-lg border border-line bg-paper px-3 text-sm outline-none focus:border-accent"
          />
          {onName && (
            <Button type="submit" variant="primary" disabled={busy}>
              Save
            </Button>
          )}
        </form>
        {(people.isPending || near.isPending) && (
          <div className={`-mx-2 ${onName ? "mt-5" : "mt-4"}`}>
            <PicksSkeleton picture="round" />
          </div>
        )}
        {shown.length > 0 && (
          <>
            {onName && <p className="mb-2 mt-5 text-xs font-medium uppercase tracking-wide text-muted">Or someone you named</p>}
            <ul className={`-mx-2 max-h-80 overflow-y-auto ${onName ? "" : "mt-4"}`}>
              {shown.map((p) => (
                <li key={p.id}>
                  <button type="button" disabled={busy} onClick={() => choose(p)} className="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left hover:bg-ink/6 disabled:opacity-50">
                    <PersonPicture drive={drive} person={p} className="h-10 w-10" />
                    <span className="min-w-0">
                      <span className={`block truncate text-sm ${p.name ? "" : "text-muted"}`}>{p.name ?? "No name"}</span>
                      <span className="block truncate text-xs text-muted">{[...(wanted ? foundBy(p, wanted) : []), personCount(p)].join(" · ")}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}
        {!onName && people.isSuccess && !near.isPending && shown.length === 0 && <p className="mt-4 text-sm text-muted">No one else{wanted ? " by that name" : ""}.</p>}
      </div>
      <div className="mt-4">
        <ErrorNote>{error ?? people.error?.message}</ErrorNote>
      </div>
    </Dialog>
  );
}

// --- the people in one file --------------------------------------------------------

/** The faces found in a file, each to say who it is, or several at once (a video
 * can have many of one person), and to look for them again. Null where faces aren't looked for. */
export function FilePeople({ drive, id, video, size, onLeave }: { drive: string; id: string; video: boolean; size: number; onLeave?: () => void }) {
  const frames = useFrames();
  /** One in a video to show its person by. */
  const [framing, setFraming] = useState<FileFace | null>(null);
  const refresh = useRefreshPeople(drive);
  const { here } = useFaces(drive);   // refreshes them once the file was looked at again
  /** Asking how to look again; what came of it; and the faces just removed, to take that back. */
  const [again, setAgain] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [removed, setRemoved] = useState<FileFace[]>([]);
  const faces = useQuery({ queryKey: [...peopleKey(drive), "file", id], queryFn: () => api.fileFaces(drive, id), enabled: here?.enabled === true });
  const [naming, setNaming] = useState<FileFace[] | null>(null);
  /** The ids selected; null while not selecting. */
  const [selected, setSelected] = useState<Set<string> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const list = faces.data?.faces ?? [];
  const chosen = list.filter((f) => selected?.has(f.id));
  const open = list.filter((f) => !f.name && !f.nobody);
  // Whom they are like is told by one of them, if any is large enough.
  const first = naming && (naming.find((f) => f.known) ?? naming[0]);
  if (!here?.enabled || !faces.data) return null;

  const say = (what: () => Promise<unknown>) => {
    setError(null);
    setNotice(null);
    setRemoved([]);
    void what()
      .then(refresh)
      .catch((e: Error) => setError(e.message));
  };
  const save = async (whose: { person: string } | { name: string }) => {
    if (!naming) return;
    try {
      await assignAll(drive, naming.map((f) => f.id), whose);
      setNaming(null);
      setSelected(null);
    } finally {
      await refresh();   // after a failure too: some may have been done
    }
  };
  const remove = (gone: FileFace[]) => say(() => removeAll(drive, gone.map((f) => f.id)).then(() => (setSelected(null), setRemoved(gone))));
  const toggle = (face: string) =>
    setSelected((was) => {
      const next = new Set(was);
      if (!next.delete(face)) next.add(face);
      return next;
    });

  return (
    <section aria-label="People" className="mt-4">
      <div className="mb-2 flex min-h-7 items-center justify-between gap-2">
        <h4 className="text-[13px] text-muted">{selected ? `${chosen.length.toLocaleString()} selected` : "People"}</h4>
        {selected ? (
            <span className="flex gap-1">
              <Button size="sm" onClick={() => setSelected(new Set(chosen.length === list.length ? [] : list.map((f) => f.id)))}>
                {chosen.length === list.length ? "Select none" : "Select all"}
              </Button>
              <Button size="sm" onClick={() => setSelected(null)}>
                Cancel
              </Button>
            </span>
          ) : (
            <span className="flex gap-1">
              {list.length > 1 && (
                // Those without a name to begin with: they are what is left to say.
                <Button size="sm" title="Give several faces one name" onClick={() => (setError(null), setSelected(new Set(open.map((f) => f.id))))}>
                  Name several
                </Button>
              )}
              <Button size="sm" title="Look for faces here again" onClick={() => (setNotice(null), setAgain(true))}>
                <ScanFace size={14} aria-hidden="true" />
                Look again…
              </Button>
            </span>
          )}
      </div>
      {list.length === 0 && <p className="text-sm text-muted">No faces found.</p>}
      <ul className="flex flex-wrap gap-2">
        {list.map((f) => {
          const label = faceName(f) ?? (f.nobody ? "No one" : "Someone without a name");
          // On two lines if need be, for the name not to be lost after "Maybe".
          const caption = (
            <span className={`mt-1 text-center text-xs ${f.maybe && f.name ? "line-clamp-2 break-words" : "block truncate"} ${f.name ? "" : "text-muted"}`}>
              {faceName(f) ?? (f.nobody ? "No one" : "Who?")}
            </span>
          );
          return (
            <li key={f.id} className="w-16">
              {selected ? (
                <button
                  type="button"
                  role="checkbox"
                  aria-checked={selected.has(f.id)}
                  aria-label={withWhy(f, label)}
                  onClick={() => toggle(f.id)}
                  className="relative block w-full rounded-lg p-1 outline-none hover:bg-ink/6 focus-visible:ring-2 focus-visible:ring-accent"
                >
                  <FacePicture drive={drive} id={f.id} maybe={f.maybe} title={whyMaybe(f)} className={`mx-auto h-12 w-12 ${f.nobody ? "opacity-40" : ""} ${selected.has(f.id) ? "ring-2 ring-accent" : ""}`} />
                  {selected.has(f.id) && (
                    <span className="absolute right-1.5 top-1 flex h-4 w-4 items-center justify-center rounded-full bg-accent text-paper">
                      <Check size={11} strokeWidth={3} aria-hidden="true" />
                    </span>
                  )}
                  {caption}
                </button>
              ) : (
                <Menu
                  label={withWhy(f, label)}
                  align="start"
                  buttonClass="block w-full rounded-lg p-1 outline-none hover:bg-ink/6 focus-visible:ring-2 focus-visible:ring-accent"
                  trigger={
                    <>
                      <FacePicture drive={drive} id={f.id} maybe={f.maybe} className={`mx-auto h-12 w-12 ${f.nobody ? "opacity-40" : ""}`} />
                      {caption}
                    </>
                  }
                >
                  {(close) => (
                    <>
                      {f.maybe && f.name && (
                        <MenuItem onSelect={() => (close(), say(() => api.assignFaces(drive, [f.id], { person: f.person! })))}>Yes, this is {f.name}</MenuItem>
                      )}
                      {f.person && (
                        <Link to={personUrl(drive, f.person)} role="menuitem" onClick={() => (close(), onLeave?.())} className={MENU_ROW}>
                          See their photos
                        </Link>
                      )}
                      {f.person && <MenuItem onSelect={() => (close(), video && frames ? setFraming(f) : say(() => api.chooseCover(drive, f.person!, f.id)))}>Use as their picture</MenuItem>}
                    <MenuItem onSelect={() => (close(), setNaming([f]))}>{f.name ? "This is someone else…" : "Who is this?…"}</MenuItem>
                      {(f.person || !f.nobody) && <MenuDivider />}
                      {f.person && <MenuItem onSelect={() => (close(), say(() => api.rejectFaces(drive, [f.id])))}>Not {f.name ?? "this person"}</MenuItem>}
                      {!f.nobody && <MenuItem onSelect={() => (close(), say(() => api.assignFaces(drive, [f.id], null)))}>No one to know</MenuItem>}
                      <MenuItem onSelect={() => (close(), remove([f]))}>Not a face, remove it</MenuItem>
                    </>
                  )}
                </Menu>
              )}
            </li>
          );
        })}
      </ul>
      {selected && (
        <div className="mt-2 flex flex-wrap gap-2">
          <Button size="sm" variant="primary" disabled={chosen.length === 0} onClick={() => setNaming(chosen)}>
            Who is this?…
          </Button>
          <Button size="sm" disabled={chosen.length === 0} title="These aren’t faces at all. They won’t come back" onClick={() => remove(chosen)}>
            Not {chosen.length === 1 ? "a face" : "faces"}
          </Button>
          <Button
            size="sm"
            disabled={chosen.length === 0}
            title="People, but no one to know"
            onClick={() => say(() => assignAll(drive, chosen.map((f) => f.id), null).then(() => setSelected(null)))}
          >
            No one to know
          </Button>
        </div>
      )}
      <ErrorNote>{error}</ErrorNote>
      <p role="status" className="text-[13px] text-muted">
        {notice}
        {removed.length > 0 && (
          <>
            {removed.length === 1 ? "1 face removed." : `${removed.length.toLocaleString()} faces removed.`}{" "}
            <button type="button" onClick={() => say(() => putBack(drive, removed))} className="text-accent underline underline-offset-2">
              Undo
            </button>
          </>
        )}
      </p>
      {again && (
        <LookAgainDialog drive={drive} files={[{ id, video, size }]} onClose={() => setAgain(false)} onDone={(text) => (setAgain(false), setNotice(text))} />
      )}
      {framing?.person && (
        <FrameDialog
          drive={drive}
          person={framing.person}
          name={framing.name}
          face={framing}
          onClose={() => setFraming(null)}
          onDone={() => setFraming(null)}
        />
      )}
      {naming && first && (
        <WhoDialog
          drive={drive}
          title={naming.length === 1 ? "Who is this?" : `Whose are these ${naming.length.toLocaleString()} faces?`}
          face={first.id}
          others={naming.filter((f) => f !== first).map((f) => ({ id: f.id, cover: f.id }))}
          note="Only these faces are put with them, not others of the same people."
          of={first.id}
          not={naming.length === 1 && !first.maybe ? (first.person ?? undefined) : undefined}
          onClose={() => setNaming(null)}
          onName={(name) => save({ name })}
          onPerson={(p) => save({ person: p.id })}
        />
      )}
    </section>
  );
}
