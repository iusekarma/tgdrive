import { useInfiniteQuery } from "@tanstack/react-query";
import { Check, CircleSlash, Plus, RotateCcw, ScanFace, ScanSearch, UserRoundCheck, UserRoundPen, UserX } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { api, ApiError, type FaceOrder, type FoundFace, type FoundFile, type Person, type WhichFaces } from "../api";
import { useSavedChoice } from "../saved";
import { BarButton, SelectionFrame } from "./browserBars";
import { CardsSkeleton, Empty } from "./states";
import { assignAll, faceName, FacePicture, FACES_AT_ONCE as AT_ONCE, LookAgainDialog, peopleKey, putBack, rejectAll, removeAll, restoreAll, unsayAll, useRefreshPeople, WhoDialog, whyMaybe, withWhy } from "./people";
import { ErrorNote } from "./ui";
import { Viewer } from "./viewer";

const PAGE = 200;

export const FACE_ORDERS: Record<FaceOrder, string> = { files: "Newest file", files_alike: "Newest file, similar in each", alike: "Similar faces" };
/** How faces are sorted, wherever they are listed. */
export const useFaceOrder = () => useSavedChoice("tgdrive.faceOrder", FACE_ORDERS, "files");

export const facesText = (n: number) => `${n.toLocaleString()} ${n === 1 ? "face" : "faces"}`;

/** Named already, or said to be no one's: left as it is unless asked for. */
const settled = (face: FoundFace) => face.name !== null || face.nobody;

/** All of them, not only those the page has come to, and the files they are in. */
export async function everyFace(drive: string, which: WhichFaces): Promise<{ faces: FoundFace[]; files: FoundFile[] }> {
  const all = new Map<string, FoundFace>();
  const files = new Map<string, FoundFile>();
  for (let offset = 0, total = 1; offset < total; offset += AT_ONCE) {
    const page = await api.foundFaces(drive, which, offset, AT_ONCE);
    for (const f of page.faces) all.set(f.id, f);
    for (const f of page.files) files.set(f.id, f);
    total = page.total;
  }
  return { faces: [...all.values()], files: [...files.values()] };
}

/** The photo or video a face is in, at the moment it is at. */
export function FaceViewer({ drive, files, face, onClose }: { drive: string; files: FoundFile[]; face: FoundFace; onClose: () => void }) {
  const opened = files.find((f) => f.id === face.file);
  if (!opened) return null;
  return (
    <Viewer
      drive={drive}
      entries={files}
      nearby={files}
      start={opened}
      pathOf={(e) => files.find((f) => f.id === e.id)?.path ?? []}
      onClose={onClose}
      startOf={(e) => (e.id === face.file ? (face.moment ?? undefined) : undefined)}
    />
  );
}

const COLUMNS = { gridTemplateColumns: "repeat(auto-fill, minmax(80px, 1fr))" };

/** Faces to look at while the list of them loads. */
export const FacesSkeleton = () => <CardsSkeleton columns={COLUMNS} count={24} round lines={1} />;

/** Whose a face is, in a few words. */
function whose(face: FoundFace): string {
  if (face.person) return faceName(face) ?? "No name";
  if (face.nobody) return "No one";
  return face.known ? "Not grouped" : "Too small to tell";
}

function FaceCard({ drive, face, removed, selected, selecting, onToggle, onOpen }: {
  drive: string;
  face: FoundFace;
  /** Said not to be one. */
  removed: boolean;
  selected: boolean;
  /** Some are selected, so a click selects too. */
  selecting: boolean;
  onToggle: (range: boolean) => void;
  onOpen: () => void;
}) {
  const label = removed ? "Not a face" : whose(face);
  return (
    <li className="group relative min-w-0 select-none text-center">
      <button
        type="button"
        title="Show the photo or video"
        aria-label={`${withWhy(face, label)}: show the photo or video`}
        onClick={(e) => (selecting || e.ctrlKey || e.metaKey || e.shiftKey ? onToggle(e.shiftKey) : onOpen())}
        className="block w-full rounded-full outline-none focus-visible:ring-2 focus-visible:ring-accent"
      >
        <FacePicture drive={drive} id={face.id} maybe={face.maybe} title={whyMaybe(face)} className={`aspect-square w-full transition group-hover:brightness-95 ${face.nobody && !removed ? "opacity-50" : ""} ${selected ? "ring-4 ring-accent" : ""}`} />
      </button>
      <button
        type="button"
        role="checkbox"
        aria-checked={selected}
        aria-label={`Select ${withWhy(face, label)}`}
        onClick={(e) => onToggle(e.shiftKey)}
        className={`absolute left-0 top-0 flex h-6 w-6 items-center justify-center rounded-full border-2 shadow transition-opacity focus-visible:opacity-100 ${
          selected ? "border-accent bg-accent text-paper" : `border-white bg-black/30 text-transparent ${selecting ? "" : "opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100"}`
        }`}
      >
        <Check size={14} strokeWidth={3} aria-hidden="true" />
      </button>
      <span className={`mt-1.5 text-xs ${face.maybe && face.name ? "line-clamp-2 break-words" : "block truncate"} ${face.name ? "font-medium" : "text-muted"}`}>{label}</span>
    </li>
  );
}

/**
 * Every face found in a drive or a folder, those of no one too, to look at and
 * to say whose they are. In parts, for the page to put where they belong:
 * `text` says how many, `list` goes in the page, `bar` in its dock and `over`
 * after it. `selectAll` and `nameAll` take every face there is, loaded or not,
 * but those settled; `nameAll` works without the list too (`enabled` off).
 *
 * With `unnamed`, those of no one yet and of anyone without a name. With `person`, only theirs, to take out what is
 * someone else's.
 * With `maybe`, only the faces that are maybe of that person, to say yes or no to. With
 * `removed`, only what was said not to be a face, to put back.
 */
export function useFoundFaces({ drive, folder, loose = false, unnamed = false, removed = false, order = "files", person, maybe, enabled, onNotice }: {
  drive: string;
  folder: string | null;
  loose?: boolean;
  unnamed?: boolean;
  removed?: boolean;
  order?: FaceOrder;
  person?: Person;
  maybe?: Person;
  enabled: boolean;
  /** Told what was done, or why not; null: nothing any more. `undo` takes it back, where it can be. */
  onNotice: (notice: string | null, undo?: () => Promise<void>) => void;
}) {
  const refresh = useRefreshPeople(drive);
  const theirs = maybe ?? person;
  const which: WhichFaces = { folder, loose, unnamed, person: theirs?.id ?? null, maybe: maybe !== undefined, removed, order };
  const whom = theirs?.name ?? "them";
  const query = useInfiniteQuery({
    queryKey: [...peopleKey(drive), "found", which],
    queryFn: ({ pageParam }) => api.foundFaces(drive, which, pageParam, PAGE),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (last.faces.length > 0 && pages.length * PAGE < last.total ? pages.length * PAGE : undefined),
    enabled,
  });
  // The faces themselves, as some may not be loaded in the list.
  const [selected, setSelected] = useState<Map<string, FoundFace>>(() => new Map());
  /** The files of faces fetched by selecting all, which the list may not have come to. */
  const [others, setOthers] = useState<FoundFile[]>([]);
  /** Settled ones that selecting all left out. */
  const [left, setLeft] = useState<FoundFace[]>([]);
  const anchor = useRef<string | null>(null);
  const [naming, setNaming] = useState<{ faces: FoundFace[]; left: number } | null>(null);
  const [gathering, setGathering] = useState(false);
  /** What is looked at now: faces gathered for something else come too late. */
  const place = [drive, folder, loose, unnamed, removed, maybe !== undefined, theirs?.id, enabled].join("\n");
  const now = useRef(place);
  now.current = place;
  const [viewing, setViewing] = useState<FoundFace | null>(null);
  /** Files to look at again. */
  const [again, setAgain] = useState<FoundFile[] | null>(null);
  const end = useRef<HTMLDivElement>(null);

  // Once each: one that moved between pages meanwhile may come twice.
  const faces = enabled ? [...new Map(query.data?.pages.flatMap((p) => p.faces).map((f) => [f.id, f])).values()] : [];
  const files = [...new Map(query.data?.pages.flatMap((p) => p.files).map((f) => [f.id, f])).values()];
  const total = query.data?.pages[0]?.total ?? 0;
  const chosen = [...selected.values()];
  const selecting = chosen.length > 0;
  // Whom they are like is told by one of them, if any is large enough.
  const first = naming && (naming.faces.find((f) => f.known) ?? naming.faces[0]);
  // What reading in full can help with: a video isn't, and a photo that was has shown all it can.
  const photos = new Set([...files, ...others].filter((f) => f.media === "image").map((f) => f.id));
  const originals = maybe ? [...new Set(chosen.filter((f) => f.seen === "thumbnail" && photos.has(f.file)).map((f) => f.file))] : [];

  function clear() {
    setSelected(new Map());
    setLeft([]);
  }
  useEffect(() => {
    clear();
    setNaming(null);
    anchor.current = null;
  }, [place]);

  const { hasNextPage, isFetchingNextPage, fetchNextPage } = query;
  useEffect(() => {
    const el = end.current;
    if (!el || !enabled || !hasNextPage) return;
    const observer = new IntersectionObserver(([e]) => e.isIntersecting && !isFetchingNextPage && void fetchNextPage(), { rootMargin: "1000px" });
    observer.observe(el);
    return () => observer.disconnect();
  }, [enabled, hasNextPage, isFetchingNextPage, fetchNextPage, faces.length]);

  useEffect(() => {
    if (!enabled) return;
    function onKey(e: KeyboardEvent) {
      if (document.querySelector("dialog[open]") || e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      if (e.key === "Escape" && (selecting || left.length > 0)) clear();
      else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a" && faces.length > 0) {
        e.preventDefault();
        void selectAll();
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  function toggle(id: string, range: boolean) {
    const from = faces.findIndex((f) => f.id === anchor.current);
    const to = faces.findIndex((f) => f.id === id);
    setSelected((prev) => {
      const next = new Map(prev);
      if (range && from >= 0) for (const f of faces.slice(Math.min(from, to), Math.max(from, to) + 1)) next.set(f.id, f);
      else if (!next.delete(id)) next.set(id, faces[to]);
      return next;
    });
    if (!range) anchor.current = id;
  }

  /** Fetches every face, for `use` unless the page has moved on meanwhile. */
  async function gather(use: (open: FoundFace[], settled: FoundFace[]) => void) {
    if (gathering) return;
    onNotice(null);
    setGathering(true);
    try {
      const { faces: all, files: found } = await everyFace(drive, { ...which, loose: loose && enabled, unnamed: unnamed && enabled, removed: removed && enabled });
      if (now.current !== place) return;
      setOthers(found);
      if (theirs || removed) use(all, []);   // named, and that is what is asked; or not faces at all
      else use(all.filter((f) => !settled(f)), all.filter(settled));
    } catch (e) {
      if (now.current === place) onNotice(e instanceof ApiError ? e.message : "Couldn’t get the faces.");
    } finally {
      setGathering(false);
    }
  }

  const selectAll = () =>
    gather((open, done) => {
      setSelected(new Map(open.map((f) => [f.id, f])));
      setLeft(done);
    });

  const nameAll = () =>
    gather((open, done) => {
      if (open.length > 0) setNaming({ faces: open, left: done.length });
      else onNotice(done.length > 0 ? "Every face here is already named, or marked as no one" : "No faces have been found here yet");
    });

  async function assign(whom: FoundFace[], to: { person: string } | { name: string } | null, name: string) {
    const ids = whom.map((f) => f.id);
    try {
      await assignAll(drive, ids, to);
      setNaming(null);
      clear();
      onNotice(`${facesText(ids.length)} ${ids.length === 1 ? "is" : "are"} ${name} now`);
    } finally {
      await refresh();   // after a failure too: some may have been done, and someone new made
    }
  }

  /** Something said or asked of the faces chosen, which says what to tell then. `undo` takes it back. */
  async function answer(what: () => Promise<string>, undo?: () => Promise<void>) {
    onNotice(null);
    try {
      const done = await what();
      clear();
      onNotice(done, undo && (() => undo().finally(refresh)));
    } catch (e) {
      onNotice(e instanceof ApiError ? e.message : "Couldn’t change that.");
    } finally {
      await refresh();
    }
  }
  const remove = () => answer(async () => (await removeAll(drive, chosen.map((f) => f.id)), `${facesText(chosen.length)} removed`), () => putBack(drive, chosen));
  const areNow = () => `${facesText(chosen.length)} ${chosen.length === 1 ? "is" : "are"}`;

  async function check() {
    let queued = 0;
    for (let i = 0; i < originals.length; i += AT_ONCE) queued += (await api.checkFaces(drive, originals.slice(i, i + AT_ONCE))).queued;
    return queued === 0
      ? "Those can’t be seen any better than this"
      : `Reading ${queued === 1 ? "1 photo" : `${queued.toLocaleString()} photos`}. Faces seen better there are sorted again.`;
  }

  const taken = (person: string) => () => unsayAll(drive, chosen.map((f) => f.id), person);
  const theirFiles = () => {
    const wanted = new Set(chosen.map((f) => f.file));
    return [...new Map([...files, ...others].map((f) => [f.id, f])).values()].filter((f) => wanted.has(f.id));
  };

  const list = enabled && (
    <>
      <ErrorNote>{query.error?.message}</ErrorNote>
      {query.isPending && <FacesSkeleton />}
      {query.isSuccess && faces.length === 0 && (
        <Empty title={maybe ? "Nothing left to check" : removed ? "Nothing removed" : loose ? "No ungrouped faces" : unnamed ? "Every face has a name" : "No faces found"} Icon={ScanFace}>
          {maybe ? `Blurry faces that may be ${maybe.name ?? "theirs"} show up here.` : removed ? "What you say is not a face shows up here, to put back if it was one." : loose ? "Faces that aren’t anyone’s yet show up here." : unnamed ? "Faces without a name show up here, grouped or not." : "Faces show up here as photos are looked at."}
        </Empty>
      )}
      <ul className="mt-5 grid gap-x-4 gap-y-5" style={COLUMNS}>
        {faces.map((f) => (
          <FaceCard key={f.id} drive={drive} face={f} removed={removed} selected={selected.has(f.id)} selecting={selecting} onToggle={(range) => toggle(f.id, range)} onOpen={() => setViewing(f)} />
        ))}
      </ul>
      <div ref={end} aria-hidden="true" />
      {isFetchingNextPage && <p className="mt-6 text-center text-sm text-muted">Loading more…</p>}
    </>
  );

  const bar = enabled && (selecting || left.length > 0) && (
    <SelectionFrame count={chosen.length} onClear={clear} wrap>
      {left.length > 0 && (
        <BarButton
          Icon={Plus}
          label={`Add ${left.length.toLocaleString()} already named or no one`}
          title="They were left out, as they are already named or marked as no one"
          onClick={() => {
            setSelected(new Map([...selected, ...left.map((f) => [f.id, f] as const)]));
            setLeft([]);
          }}
        />
      )}
      {selecting && maybe && (
        <>
          <BarButton
            Icon={UserRoundCheck}
            label={maybe.name ? `Yes, ${maybe.name}` : "Yes, it’s them"}
            onClick={() => void answer(async () => (await assignAll(drive, chosen.map((f) => f.id), { person: maybe.id }), `${areNow()} ${maybe.name ? `${maybe.name}’s` : "theirs"} for sure now`), taken(maybe.id))}
          />
          <BarButton Icon={UserX} label={`Not ${whom}`} onClick={() => void answer(async () => (await rejectAll(drive, chosen.map((f) => f.id)), `${areNow()} no longer with ${whom}`), taken(maybe.id))} />
          {originals.length > 0 && (
            <BarButton
              Icon={ScanSearch}
              label={originals.length === 1 ? "Check the original" : `Check ${originals.length.toLocaleString()} originals`}
              title={`Downloads ${originals.length === 1 ? "1 photo" : `${originals.length.toLocaleString()} photos`} from Telegram, to see these faces better than in a thumbnail`}
              onClick={() => void answer(check)}
            />
          )}
        </>
      )}
      {selecting && removed && (
        <BarButton
          Icon={RotateCcw}
          label="Put back"
          title="These are faces after all"
          onClick={() => void answer(async () => (await restoreAll(drive, chosen.map((f) => f.id)), `${facesText(chosen.length)} put back`), () => removeAll(drive, chosen.map((f) => f.id)))}
        />
      )}
      {selecting && person && (
        <>
          <BarButton
            Icon={UserX}
            label={`Not ${whom}`}
            title="They are put with someone else, or no one"
            onClick={() => void answer(async () => (await rejectAll(drive, chosen.map((f) => f.id)), `${areNow()} no longer with ${whom}`), () => putBack(drive, chosen))}
          />
          {chosen.some((f) => f.maybe) && (
            <BarButton
              Icon={UserRoundCheck}
              label={person.name ? `Yes, ${person.name}` : "Yes, it’s them"}
              onClick={() => void answer(async () => (await assignAll(drive, chosen.map((f) => f.id), { person: person.id }), `${areNow()} ${person.name ? `${person.name}’s` : "theirs"} for sure now`), () => putBack(drive, chosen))}
            />
          )}
        </>
      )}
      {selecting && !maybe && !removed && (
        <>
          <BarButton Icon={UserRoundPen} label="Who is this…" onClick={() => (onNotice(null), setNaming({ faces: chosen, left: 0 }))} />
          <BarButton
            Icon={UserX}
            label="No one"
            title="People, but no one to know"
            onClick={() => void assign(chosen, null, "no one’s").catch((e) => onNotice(e instanceof ApiError ? e.message : "Couldn’t change whose they are."))}
          />
        </>
      )}
      {selecting && !removed && (
        <BarButton Icon={CircleSlash} label="Not a face" title="Remove what isn’t a face at all. It won’t come back" onClick={() => void remove()} />
      )}
      {selecting && !maybe && !removed && (
        <BarButton Icon={ScanFace} label="Look again…" title="Look for faces in their photos and videos again" onClick={() => (onNotice(null), setAgain(theirFiles()))} />
      )}
    </SelectionFrame>
  );

  const over = (
    <>
      {naming && first && (
        <WhoDialog
          drive={drive}
          title={naming.faces.length === 1 ? "Who is this?" : `Whose are these ${facesText(naming.faces.length)}?`}
          face={first.id}
          others={naming.faces.filter((f) => f !== first).map((f) => ({ id: f.id, cover: f.id }))}
          note={`Only these faces are put with them, not others of the same people.${
            naming.left > 0 ? ` ${facesText(naming.left)} already named or marked as no one ${naming.left === 1 ? "stays as it is" : "stay as they are"}.` : ""
          }`}
          of={first.id}
          onClose={() => setNaming(null)}
          onName={(name) => assign(naming.faces, { name }, `${name}’s`)}
          onPerson={(p) => assign(naming.faces, { person: p.id }, `${p.name ?? "theirs"}${p.name ? "’s" : ""}`)}
        />
      )}
      {again && (
        <LookAgainDialog
          drive={drive}
          files={again.map((f) => ({ id: f.id, video: f.media === "video", size: f.size }))}
          onClose={() => setAgain(null)}
          onDone={(text) => (setAgain(null), clear(), onNotice(text))}
        />
      )}
      {viewing && <FaceViewer drive={drive} files={files} face={viewing} onClose={() => setViewing(null)} />}
    </>
  );
  return { text: query.isPending ? "Loading…" : facesText(total), total: enabled ? total : 0, list, bar, over, gathering, selectAll, nameAll };
}
