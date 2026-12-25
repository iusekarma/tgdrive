import { useInfiniteQuery } from "@tanstack/react-query";
import { Check, Plus, ScanFace, UserRoundPen, UserX } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { api, ApiError, type FoundFace } from "../api";
import { BarButton, SelectionFrame } from "./browserBars";
import { Empty } from "./galleryBars";
import { FacePicture, peopleKey, useRefreshPeople, WhoDialog } from "./people";
import { ErrorNote } from "./ui";
import { Viewer } from "./viewer";

const PAGE = 200;
/** The most faces one request may say something of. */
const AT_ONCE = 1000;

const facesText = (n: number) => `${n.toLocaleString()} ${n === 1 ? "face" : "faces"}`;

/** Named already, or said to be no one's: left as it is unless asked for. */
const settled = (face: FoundFace) => face.name !== null || face.nobody;

/** All of them, not only those the page has come to. */
async function everyFace(drive: string, folder: string | null, loose: boolean): Promise<FoundFace[]> {
  const all = new Map<string, FoundFace>();
  for (let offset = 0, total = 1; offset < total; offset += AT_ONCE) {
    const page = await api.foundFaces(drive, folder, loose, offset, AT_ONCE);
    for (const f of page.faces) all.set(f.id, f);
    total = page.total;
  }
  return [...all.values()];
}

/** Whose a face is, in a few words. */
function whose(face: FoundFace): string {
  if (face.person) return face.name ?? "No name";
  if (face.nobody) return "No one";
  return face.known ? "Not grouped" : "Too small to tell";
}

function FaceCard({ drive, face, selected, selecting, onToggle, onOpen }: {
  drive: string;
  face: FoundFace;
  selected: boolean;
  /** Some are selected, so a click selects too. */
  selecting: boolean;
  onToggle: (range: boolean) => void;
  onOpen: () => void;
}) {
  const label = whose(face);
  return (
    <li className="group relative min-w-0 select-none text-center">
      <button
        type="button"
        title="Show the photo or video"
        aria-label={`${label}: show the photo or video`}
        onClick={(e) => (selecting || e.ctrlKey || e.metaKey || e.shiftKey ? onToggle(e.shiftKey) : onOpen())}
        className="block w-full rounded-full outline-none focus-visible:ring-2 focus-visible:ring-accent"
      >
        <FacePicture drive={drive} id={face.id} className={`aspect-square w-full transition group-hover:brightness-95 ${face.nobody ? "opacity-50" : ""} ${selected ? "ring-4 ring-accent" : ""}`} />
      </button>
      <button
        type="button"
        role="checkbox"
        aria-checked={selected}
        aria-label={`Select ${label}`}
        onClick={(e) => onToggle(e.shiftKey)}
        className={`absolute left-0 top-0 flex h-6 w-6 items-center justify-center rounded-full border-2 shadow transition-opacity focus-visible:opacity-100 ${
          selected ? "border-accent bg-accent text-paper" : `border-white bg-black/30 text-transparent ${selecting ? "" : "opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100"}`
        }`}
      >
        <Check size={14} strokeWidth={3} aria-hidden="true" />
      </button>
      <span className={`mt-1.5 block truncate text-xs ${face.name ? "font-medium" : "text-muted"}`}>{label}</span>
    </li>
  );
}

/**
 * Every face found in a drive or a folder, those of no one too, to look at and
 * to say whose they are. In parts, for the page to put where they belong:
 * `text` says how many, `list` goes in the page, `bar` in its dock and `over`
 * after it. `selectAll` and `nameAll` take every face there is, loaded or not,
 * but those settled; `nameAll` works without the list too (`enabled` off).
 */
export function useFoundFaces({ drive, folder, loose, enabled, onNotice }: {
  drive: string;
  folder: string | null;
  loose: boolean;
  enabled: boolean;
  /** Told what was done, or why not; null: nothing any more. */
  onNotice: (notice: string | null) => void;
}) {
  const refresh = useRefreshPeople(drive);
  const query = useInfiniteQuery({
    queryKey: [...peopleKey(drive), "found", folder, loose],
    queryFn: ({ pageParam }) => api.foundFaces(drive, folder, loose, pageParam, PAGE),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => (last.faces.length > 0 && pages.length * PAGE < last.total ? pages.length * PAGE : undefined),
    enabled,
  });
  // The faces themselves, as some may not be loaded in the list.
  const [selected, setSelected] = useState<Map<string, FoundFace>>(() => new Map());
  /** Settled ones that selecting all left out. */
  const [left, setLeft] = useState<FoundFace[]>([]);
  const anchor = useRef<string | null>(null);
  const [naming, setNaming] = useState<{ faces: FoundFace[]; left: number } | null>(null);
  const [gathering, setGathering] = useState(false);
  /** What is looked at now: faces gathered for something else come too late. */
  const place = [drive, folder, loose, enabled].join("\n");
  const now = useRef(place);
  now.current = place;
  const [viewing, setViewing] = useState<FoundFace | null>(null);
  const end = useRef<HTMLDivElement>(null);

  // Once each: one that moved between pages meanwhile may come twice.
  const faces = enabled ? [...new Map(query.data?.pages.flatMap((p) => p.faces).map((f) => [f.id, f])).values()] : [];
  const files = [...new Map(query.data?.pages.flatMap((p) => p.files).map((f) => [f.id, f])).values()];
  const total = query.data?.pages[0]?.total ?? 0;
  const chosen = [...selected.values()];
  const selecting = chosen.length > 0;
  // Whom they are like is told by one of them, if any is large enough.
  const first = naming && (naming.faces.find((f) => f.known) ?? naming.faces[0]);
  const opened = viewing && files.find((f) => f.id === viewing.file);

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
      const all = await everyFace(drive, folder, loose && enabled);
      if (now.current === place) use(all.filter((f) => !settled(f)), all.filter(settled));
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
      for (let i = 0; i < ids.length; i += AT_ONCE) {
        const { person } = await api.assignFaces(drive, ids.slice(i, i + AT_ONCE), to);
        if (person) to = { person };   // someone new is made once
      }
      setNaming(null);
      clear();
      onNotice(`${facesText(ids.length)} ${ids.length === 1 ? "is" : "are"} ${name} now`);
    } finally {
      await refresh();   // after a failure too: some may have been done, and someone new made
    }
  }

  const list = enabled && (
    <>
      <ErrorNote>{query.error?.message}</ErrorNote>
      {query.isSuccess && faces.length === 0 && (
        <Empty title={loose ? "No ungrouped faces" : "No faces found"} Icon={ScanFace}>
          {loose ? "Faces that aren’t anyone’s yet show up here." : "Faces show up here as photos are looked at."}
        </Empty>
      )}
      <ul className="mt-5 grid gap-x-4 gap-y-5" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(80px, 1fr))" }}>
        {faces.map((f) => (
          <FaceCard key={f.id} drive={drive} face={f} selected={selected.has(f.id)} selecting={selecting} onToggle={(range) => toggle(f.id, range)} onOpen={() => setViewing(f)} />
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
      {selecting && (
        <>
          <BarButton Icon={UserRoundPen} label="Who is this…" onClick={() => (onNotice(null), setNaming({ faces: chosen, left: 0 }))} />
          <BarButton
            Icon={UserX}
            label="No one"
            title="No one to know, or not a face"
            onClick={() => void assign(chosen, null, "no one’s").catch((e) => onNotice(e instanceof ApiError ? e.message : "Couldn’t change whose they are."))}
          />
        </>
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
      {viewing && opened && (
        <Viewer
          drive={drive}
          entries={files}
          nearby={files}
          start={opened}
          pathOf={(e) => files.find((f) => f.id === e.id)?.path ?? []}
          onClose={() => setViewing(null)}
          startOf={(e) => (e.id === viewing.file ? (viewing.moment ?? undefined) : undefined)}
        />
      )}
    </>
  );
  return { text: query.isPending ? "Loading…" : facesText(total), total: enabled ? total : 0, list, bar, over, gathering, selectAll, nameAll };
}
