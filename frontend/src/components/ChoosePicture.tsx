import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, type FoundFace, type Person } from "../api";
import { FacePicture, FrameDialog, peopleKey, useFrames, useRefreshPeople, whyMaybe } from "./people";
import { Button, Dialog, DialogActions, ErrorNote, useSubmit } from "./ui";

const PAGE = 100;

/** Someone's faces, to choose the one to show them by. Its photo is only fetched once it is chosen,
 * and a video's frame only if asked for. */
export function ChoosePictureDialog({ drive, person, onClose, onDone }: {
  drive: string;
  person: Person;
  onClose: () => void;
  /** Told what there is to say, if it isn't as sharp as it could be. */
  onDone: (notice: string | null) => void;
}) {
  const refresh = useRefreshPeople(drive);
  const which = { folder: null, person: person.id };
  const query = useInfiniteQuery({
    queryKey: [...peopleKey(drive), "found", "pictures", which],
    queryFn: ({ pageParam }) => api.foundFaces(drive, which, pageParam, PAGE),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (last.faces.length > 0 && pages.length * PAGE < last.total ? pages.length * PAGE : undefined),
  });
  const all = [...new Map(query.data?.pages.flatMap((p) => p.faces).map((f) => [f.id, f])).values()];
  const faces = [...all.filter((f) => !f.maybe), ...all.filter((f) => f.maybe)];
  const videos = new Set(query.data?.pages.flatMap((p) => p.files).filter((f) => f.media === "video").map((f) => f.id));
  const frames = useFrames();
  /** One in a video, to ask about. */
  const [framing, setFraming] = useState<FoundFace | null>(null);
  const [picked, setPicked] = useState<FoundFace | null>(null);
  const { busy, error, run } = useSubmit();
  const whom = person.name ?? "them";

  const save = (what: () => Promise<string | null>) =>
    void run(async () => {
      try {
        onDone(await what());
        onClose();
      } finally {
        await refresh();
      }
    });
  const choose = (face: FoundFace) => {
    if (videos.has(face.file) && frames) return setFraming(face);
    save(async () => {
      const { sharp, getting } = await api.chooseCover(drive, person.id, face.id);
      return sharp || getting ? null : `That picture of ${whom} is as sharp as it gets${videos.has(face.file) ? ": it is from a video preview" : ""}`;
    });
  };

  if (framing) {
    return (
      <FrameDialog drive={drive} person={person.id} name={person.name} face={framing} onClose={() => setFraming(null)} onDone={onClose} />
    );
  }

  return (
    <Dialog title={`Choose a picture of ${whom}`} onClose={onClose} wide>
      <p className="text-pretty text-sm text-muted">
        The photo you choose is read in full once, in the background, for a sharper picture{frames ? "; for a face in a video you are asked first" : ""}. A face with a “?” is {person.name ? `${person.name}’s` : "theirs"} for sure once you choose it.
      </p>
      {query.isPending && <span role="status" className="sr-only">Loading…</span>}
      <ul className="-mx-2 mt-3 grid max-h-[50vh] gap-3 overflow-y-auto p-2" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(80px, 1fr))" }}>
        {query.isPending && Array.from({ length: 12 }, (_, i) => <li key={i} aria-hidden="true" className="aspect-square animate-pulse rounded-full bg-ink/6" />)}
        {faces.map((f) => {
          const on = picked ? picked.id === f.id : person.chosen && person.cover === f.id;
          return (
            <li key={f.id}>
              <button
                type="button"
                aria-pressed={on}
                aria-label={f.maybe ? `Maybe ${whom} (${whyMaybe(f)?.toLowerCase()})` : `Picture of ${whom}`}
                disabled={busy}
                onClick={() => setPicked(f)}
                onDoubleClick={() => choose(f)}
                className="block w-full rounded-full outline-none focus-visible:ring-2 focus-visible:ring-accent"
              >
                <FacePicture drive={drive} id={f.id} maybe={f.maybe} title={whyMaybe(f)} className={`aspect-square w-full ${on ? "ring-4 ring-accent" : ""}`} />
              </button>
            </li>
          );
        })}
      </ul>
      {query.hasNextPage && (
        <div className="mt-2 text-center">
          <Button size="sm" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            Show more
          </Button>
        </div>
      )}
      <div className="mt-4">
        <ErrorNote>{error ?? query.error?.message}</ErrorNote>
      </div>
      <DialogActions>
        {person.chosen && (
          <Button disabled={busy} onClick={() => save(async () => (await api.updatePerson(drive, person.id, { cover: null }), null))}>
            Pick one for me
          </Button>
        )}
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={busy || !picked} onClick={() => picked && choose(picked)}>
          Use this picture
        </Button>
      </DialogActions>
    </Dialog>
  );
}
