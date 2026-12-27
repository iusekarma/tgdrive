import { useQuery } from "@tanstack/react-query";
import { Check, X } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api, ApiError, type FoundFace, type Person } from "../api";
import { peopleUrl, personUrl, photoFoldersUrl } from "../format";
import { everyFace, facesText, FaceViewer, useFoundFaces } from "./foundFaces";
import { Bar } from "./galleryBars";
import { assignAll, FacePicture, peopleKey, useFaces, unsayAll, usePeople, useRefreshPeople, whyMaybe } from "./people";
import { Dock, Page, Toast } from "./shell";
import { Button, Dialog, DialogActions, ErrorNote, ICON_BUTTON, useSubmit } from "./ui";

// The blurry faces that are only maybe someone's: a few above their photos, to
// say yes or no to, and all of them on a page of their own.

/** How many the strip has. As they are answered, the next come. */
const FEW = 30;

export const maybesUrl = (drive: string, person: string, folder: string | null) => `${personUrl(drive, person, folder)}?show=maybe`;

/** Something that was said, and how to take it back. */
type Said = { text: string; undo: () => Promise<void> };

/** What was said, the last first, with a button to take each back: `said` adds one, `toast` goes in the page's dock. */
export function useUndo() {
  const [all, setAll] = useState<Said[]>([]);
  const { busy, error, setError, run } = useSubmit();
  const last = all.at(-1);
  const said = (text: string, undo: () => Promise<void>) => {
    setError(null);
    setAll((was) => [...was, { text, undo }]);
  };
  const toast = last && (
    <Toast>
      <span className="min-w-0">{error ?? last.text}</span>
      <Button size="sm" disabled={busy} onClick={() => void run(async () => (await last.undo(), setAll((was) => was.filter((s) => s !== last))))}>
        Undo
      </Button>
      <button type="button" onClick={() => setAll([])} aria-label="Dismiss" className={ICON_BUTTON}>
        <X size={16} />
      </button>
    </Toast>
  );
  return { said, toast };
}

const ANSWER = "flex h-8 w-8 items-center justify-center rounded-full border border-line bg-surface text-muted transition-colors hover:border-current focus-visible:ring-2 focus-visible:ring-accent outline-none";

/** One row of them, and the way to the others. Nothing where there are none. */
export function MaybeStrip({ drive, person, folder, onSaid }: {
  drive: string;
  person: Person;
  /** Only those in it, at any depth. */
  folder: string | null;
  /** Told what was said, and how to take it back. */
  onSaid: (text: string, undo: () => Promise<void>) => void;
}) {
  const refresh = useRefreshPeople(drive);
  const which = { folder, person: person.id, maybe: true };
  const { data } = useQuery({
    queryKey: [...peopleKey(drive), "found", "strip", which],
    queryFn: () => api.foundFaces(drive, which, 0, FEW),
  });
  /** Answered: gone from here at once, and back if that fails. */
  const [answered, setAnswered] = useState<Set<string>>(() => new Set());
  const [viewing, setViewing] = useState<FoundFace | null>(null);
  const [sure, setSure] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const confirming = useSubmit();
  const faces = (data?.faces ?? []).filter((f) => !answered.has(f.id));
  const total = data ? data.total - (data.faces.length - faces.length) : 0;
  const whom = person.name ?? "them";
  if (total === 0 && !error && !viewing) return null;

  const back = (ids: string[]) => setAnswered((was) => new Set([...was].filter((id) => !ids.includes(id))));
  const undo = (ids: string[]) => async () => {
    await unsayAll(drive, ids, person.id);
    back(ids);
    await refresh();
  };

  async function answer(face: FoundFace, yes: boolean) {
    setError(null);
    setAnswered((was) => new Set(was).add(face.id));
    try {
      await (yes ? api.assignFaces(drive, [face.id], { person: person.id }) : api.rejectFaces(drive, [face.id]));
      onSaid(yes ? `That is ${whom} for sure now` : `That is not ${whom}`, undo([face.id]));
    } catch (e) {
      back([face.id]);
      setError(e instanceof ApiError ? e.message : "Couldn’t change that.");
    }
    await refresh();
  }

  return (
    <section aria-labelledby="maybe-them" className="mt-5 rounded-xl border border-line bg-surface p-3">
      <div className="flex min-h-8 flex-wrap items-center gap-2">
        <h2 id="maybe-them" className="min-w-0 flex-1 truncate text-sm font-semibold">
          Maybe {whom}
          <span className="ml-2 font-normal text-muted">{total.toLocaleString()}</span>
        </h2>
        {person.maybe > person.files && total > 0 && (
          <Button size="sm" onClick={() => setSure(true)}>
            Confirm all…
          </Button>
        )}
        {total > 0 && (
          <Link to={maybesUrl(drive, person.id, folder)} className="shrink-0 px-1 text-[13px] text-accent underline underline-offset-2">
            Review all
          </Link>
        )}
      </div>
      <ul className="-mx-1 mt-2 flex gap-3 overflow-x-auto px-1 pb-1">
        {faces.map((f) => (
          <li key={f.id} className="shrink-0">
            <button
              type="button"
              aria-label={`Maybe ${whom} (${whyMaybe(f)?.toLowerCase()}): show the photo or video`}
              onClick={() => setViewing(f)}
              className="block rounded-full outline-none focus-visible:ring-2 focus-visible:ring-accent"
            >
              <FacePicture drive={drive} id={f.id} maybe title={whyMaybe(f)} className="h-[4.5rem] w-[4.5rem]" />
            </button>
            <span className="mt-1.5 flex justify-between">
              <button type="button" aria-label={`Yes, this is ${whom}`} title={`Yes, this is ${whom}`} onClick={() => void answer(f, true)} className={`${ANSWER} hover:text-accent`}>
                <Check size={16} aria-hidden="true" />
              </button>
              <button type="button" aria-label={`Not ${whom}`} title={`Not ${whom}`} onClick={() => void answer(f, false)} className={`${ANSWER} hover:text-danger`}>
                <X size={16} aria-hidden="true" />
              </button>
            </span>
          </li>
        ))}
      </ul>
      <ErrorNote>{error}</ErrorNote>
      {viewing && data && <FaceViewer drive={drive} files={data.files} face={viewing} onClose={() => setViewing(null)} />}
      {sure && (
        <Dialog title={`${total === 1 ? "Is this face" : `Are all ${facesText(total)}`} ${person.name ? `${person.name}’s` : "theirs"}?`} onClose={() => setSure(false)}>
          <p className="text-pretty text-sm text-muted">
            They are too blurry to tell for sure, so some may be someone else’s. Review all shows every one of them. A face that is wrong can still be taken out later.
          </p>
          <div className="mt-4">
            <ErrorNote>{confirming.error}</ErrorNote>
          </div>
          <DialogActions>
            <Button onClick={() => setSure(false)}>Cancel</Button>
            <Button
              variant="primary"
              disabled={confirming.busy}
              onClick={() =>
                void confirming.run(async () => {
                  try {
                    const ids = (await everyFace(drive, which)).faces.map((f) => f.id);
                    await assignAll(drive, ids, { person: person.id });
                    setSure(false);
                    onSaid(`${facesText(ids.length)} ${ids.length === 1 ? "is" : "are"} ${person.name ? `${person.name}’s` : "theirs"} for sure now`, undo(ids));
                  } finally {
                    await refresh();   // after a failure too: some may have been done
                  }
                })
              }
            >
              Confirm all
            </Button>
          </DialogActions>
        </Dialog>
      )}
    </section>
  );
}

/** Every face that is maybe someone's, to select and say yes or no to, or to look at in the photo itself. */
export function MaybeReview() {
  const { drive = "", personId = "", folderId: folder = null } = useParams();
  const { here } = useFaces(drive);   // refreshes the faces once photos were read, and they were grouped
  const people = usePeople(drive);
  const person = people.data?.people.find((p) => p.id === personId);
  const [notice, setNotice] = useState<string | null>(null);
  const undo = useUndo();
  const faces = useFoundFaces({
    drive, folder, maybe: person, enabled: person !== undefined,
    onNotice: (text, back) => (text && back ? undo.said(text, back) : setNotice(text)),
  });
  const back = personUrl(drive, personId, folder);
  const name = person ? (person.name ?? "No name yet") : "Person";
  const reading = here?.full_job && ["running", "waiting"].includes(here.full_job.state) ? here.full_job.left : 0;
  return (
    <>
      <Page>
        <Bar
          drive={drive}
          steps={[...(folder ? [{ name: "Folders", to: photoFoldersUrl(drive) }] : []), { name: "People", to: peopleUrl(drive, folder) }, { name, to: back }, { name: "Maybe" }]}
        />
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <div className="flex flex-wrap items-end gap-x-2 gap-y-3">
            <div className="min-w-0 flex-1 basis-72">
              <h1 className="truncate text-2xl font-semibold tracking-tight">Maybe {person?.name ?? "them"}</h1>
              <p className="mt-1 flex h-7 items-center gap-3 text-sm text-muted" aria-live="polite">
                {person && faces.text}
                <Link to={back} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                  Back to their photos
                </Link>
                {reading > 0 && <span className="truncate">Reading {reading === 1 ? "1 photo" : `${reading.toLocaleString()} photos`}…</span>}
              </p>
            </div>
            {faces.total > 0 && (
              <Button size="sm" disabled={faces.gathering} title="Every face here (Ctrl+A)" onClick={() => void faces.selectAll()}>
                Select all
              </Button>
            )}
          </div>
          <ErrorNote>{people.error?.message ?? (people.isSuccess && !person ? "This person is no longer here. Their photos may be with someone else now." : null)}</ErrorNote>
          {faces.list}
        </main>
        <Dock>
          {notice && (
            <Toast>
              <span className="min-w-0">{notice}</span>
              <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss" className={ICON_BUTTON}>
                <X size={16} />
              </button>
            </Toast>
          )}
          {undo.toast}
          {faces.bar}
        </Dock>
      </Page>
      {faces.over}
    </>
  );
}
