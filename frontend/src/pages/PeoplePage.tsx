import { Check, CircleSlash, Eye, EyeOff, FolderInput, ScanFace, UserRound, UserRoundPen, X } from "lucide-react";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { api, type FaceOrder, type Person } from "../api";
import { countText } from "../components/albums";
import { Bar, CardsSkeleton, Empty, Tabs, useFolderWay } from "../components/galleryBars";
import { Menu, MenuChoice, MenuItem } from "../components/menu";
import { BarButton, SelectionFrame } from "../components/browserBars";
import { OrderMenu } from "../components/SortMenu";
import { ShowMenu } from "../components/pageBars";
import { SearchDrive } from "../components/finds";
import { FACE_ORDERS, useFaceOrder, useFoundFaces } from "../components/foundFaces";
import { useUndo } from "../components/maybeFaces";
import { confirmShown, FacesDialog, PersonPicture, useFaces, usePeople, useRefreshPeople, WhoDialog } from "../components/people";
import { Dock, Page, Toast } from "../components/shell";
import { Button, ErrorNote, ICON_BUTTON, Segmented } from "../components/ui";
import { useWork, WorkChip } from "../components/work";
import { driveUrl, peopleUrl, personUrl } from "../format";
import { useSavedChoice } from "../saved";
import { compareNames } from "../sorting";

const ORDERS = { files: "Most photos", name: "Name", alike: "Similar faces" };
type Order = keyof typeof ORDERS;

/** By name, those without one after the others, in the order they were. */
const byName = (people: Person[]) =>
  [...people].sort((a, b) => (a.name && b.name ? compareNames(a.name, b.name) : a.name ? -1 : b.name ? 1 : 0));

/** How many photos and videos: all of them for someone less certain, as their page shows them all. */
const cardCount = (p: Person) =>
  !p.sure || p.maybe === 0
    ? (p.files + p.maybe).toLocaleString()
    : p.files === 0 ? `${p.maybe.toLocaleString()} maybe` : `${p.files.toLocaleString()} · ${p.maybe.toLocaleString()} maybe`;

function Card({ drive, person, folder, selected, selecting, onToggle, onName }: {
  drive: string;
  person: Person;
  folder: string | null;
  selected: boolean;
  /** Some are selected, so a click selects too. */
  selecting: boolean;
  onToggle: (range: boolean) => void;
  onName: () => void;
}) {
  const to = personUrl(drive, person.id, folder);
  const label = person.name ?? `${person.sure ? "Someone" : "Someone, less certain,"} in ${countText(person.files + person.maybe)}`;
  function click(e: MouseEvent) {
    if (!selecting && !e.ctrlKey && !e.metaKey && !e.shiftKey) return;
    e.preventDefault();
    onToggle(e.shiftKey);
  }
  return (
    <li className="group/card relative min-w-0 select-none text-center">
      <Link
        to={to}
        aria-label={label}
        onClick={click}
        draggable={false}
        className="group block rounded-full outline-none focus-visible:ring-2 focus-visible:ring-accent"
      >
        <PersonPicture drive={drive} person={person} className={`aspect-square w-full transition group-hover:brightness-95 ${person.hidden ? "opacity-50" : ""} ${selected ? "ring-4 ring-accent" : ""}`} />
      </Link>
      <button
        type="button"
        role="checkbox"
        aria-checked={selected}
        aria-label={`Select ${label}`}
        onClick={(e) => onToggle(e.shiftKey)}
        className={`absolute left-0 top-0 flex h-6 w-6 items-center justify-center rounded-full border-2 shadow transition-opacity focus-visible:opacity-100 ${
          selected ? "border-accent bg-accent text-paper" : `border-white bg-black/30 text-transparent ${selecting ? "" : "opacity-0 group-hover/card:opacity-100 [@media(hover:none)]:opacity-100"}`
        }`}
      >
        <Check size={14} strokeWidth={3} aria-hidden="true" />
      </button>
      {person.name ? (
        <Link to={to} tabIndex={-1} onClick={click} className="mt-2 block truncate text-sm font-medium">
          {person.name}
        </Link>
      ) : (
        <button type="button" onClick={(e) => (selecting ? onToggle(e.shiftKey) : onName())} className="mt-2 block w-full truncate text-sm text-accent hover:underline">
          Add a name
        </button>
      )}
      <span className="block text-xs text-muted">{cardCount(person)}</span>
    </li>
  );
}

type Shown = "people" | "named" | "faces" | "unnamed" | "loose" | "removed";
const SHOWN: { value: Shown; label: string }[] = [
  { value: "people", label: "People" },
  { value: "named", label: "Named" },
  { value: "faces", label: "All faces" },
  { value: "unnamed", label: "No name" },
  { value: "loose", label: "Not grouped" },
];

/** Everyone found in a drive's photos: those in the most first, by name, or by who looks like whom,
 * and after them, on their own, those less certain, made of blurry faces.
 * Under a folder (:folderId), only who is in it, at any depth. With ?show=named, only those with a name; with ?show=faces,
 * every face instead, or (unnamed) those without a name, or (loose) in no group either, or (removed) what was said not to be a face. */
export default function PeoplePage() {
  const { drive = "", folderId: folder = null } = useParams();
  const navigate = useNavigate();
  const way = useFolderWay(drive, folder);
  const name = way.name;
  const { server, here, error: failed } = useFaces(drive);
  const [order, setOrder] = useSavedChoice("tgdrive.peopleOrder", ORDERS, "files");
  const [faceOrder, setFaceOrder] = useFaceOrder();
  const people = usePeople(drive, here?.enabled === true, { alike: order === "alike", folder });
  // Whether this folder is among what is looked through.
  const covered = !here?.folders || way.path.some((c) => here.folders?.includes(c.id)) || (folder !== null && !way.known);
  const refresh = useRefreshPeople(drive);
  const [params, setParams] = useSearchParams();
  const show = params.get("show");
  const byFace = here?.enabled === true && (show === "faces" || show === "unnamed" || show === "loose" || show === "removed");
  const removed = byFace && show === "removed";
  const named = here?.enabled === true && show === "named";
  const shownAs: Shown = byFace || named ? (show as Shown) : "people";
  const showAs = (next: Shown) => setParams(next === "people" ? {} : { show: next }, { replace: true });
  const [notice, setNotice] = useState<string | null>(null);
  const undo = useUndo();
  const faces = useFoundFaces({
    drive, folder, loose: show === "loose", unnamed: show === "unnamed", removed, order: faceOrder, enabled: byFace,
    onNotice: (text, back) => (text && back ? (setNotice(null), undo.said(text, back)) : setNotice(text)),
  });
  const [setup, setSetup] = useState(false);
  const [showHidden, setShowHidden] = useState(false);
  const [naming, setNaming] = useState<Person | null>(null);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const anchor = useRef<string | null>(null);
  const [joining, setJoining] = useState(false);
  const found = here?.enabled && !byFace ? (people.data?.people ?? []).filter((p) => !named || p.name !== null) : [];
  const all = order === "name" ? byName(found) : found;
  const shown = all.filter((p) => !p.hidden && p.sure);
  const unsure = all.filter((p) => !p.hidden && !p.sure);
  const hidden = all.filter((p) => p.hidden);
  const listed = [...shown, ...unsure, ...(showHidden ? hidden : [])];
  // In the order they are shown; anyone gone since, or hidden from view, isn't among them.
  const chosen = listed.filter((p) => selected.has(p.id));
  const selecting = chosen.length > 0;
  // Who the others become: someone with a name first, then someone certain, then whoever is in the most.
  const into = [...chosen].sort((a, b) => Number(b.name !== null) - Number(a.name !== null) || Number(b.sure) - Number(a.sure) || b.files - a.files || b.maybe - a.maybe)[0];
  const rest = chosen.filter((p) => p !== into);
  const looking = here?.enabled && here.missing > 0;
  const work = useWork(drive, ["faces", "fullfaces"], `${here?.job?.state} ${here?.full_job?.state}`);

  useEffect(() => {
    setSelected(new Set());
    anchor.current = null;
  }, [drive, folder, byFace, named]);
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (document.querySelector("dialog[open]") || e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      if (e.key === "Escape" && selecting) setSelected(new Set());
      else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a" && listed.length > 0) {
        e.preventDefault();
        setSelected(new Set(listed.map((p) => p.id)));
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  function toggle(id: string, range: boolean) {
    const from = listed.findIndex((p) => p.id === anchor.current);
    const to = listed.findIndex((p) => p.id === id);
    setSelected((prev) => {
      const next = new Set(prev);
      if (range && from >= 0) for (const p of listed.slice(Math.min(from, to), Math.max(from, to) + 1)) next.add(p.id);
      else if (!next.delete(id)) next.add(id);
      return next;
    });
    if (!range) anchor.current = id;
  }

  /** What was done to those selected, done. */
  async function joined(name: string | null) {
    const count = chosen.length;
    setJoining(false);   // first, as it asks about someone who may be gone
    setSelected(new Set());
    await refresh();
    setNotice(count === 1 ? `That is ${name ?? "one person"} now` : `${count.toLocaleString()} are now ${name ?? "one person"}`);
  }

  const grid = "mt-5 grid gap-x-5 gap-y-6";
  const columns = { gridTemplateColumns: "repeat(auto-fill, minmax(96px, 1fr))" };
  const cards = (list: Person[]) => (
    <ul className={grid} style={columns}>
      {list.map((p) => (
        <Card key={p.id} drive={drive} person={p} folder={folder} selected={selected.has(p.id)} selecting={selecting} onToggle={(range) => toggle(p.id, range)} onName={() => setNaming(p)} />
      ))}
    </ul>
  );

  return (
    <>
      <Page>
        <Bar
          drive={drive}
          steps={[...way.steps, { name: "People" }]}
        >
          <SearchDrive drive={drive} />
        </Bar>
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <div className="flex flex-wrap items-end gap-x-2 gap-y-3">
            <div className="min-w-0 flex-1 basis-72">
              <h1 className="text-2xl font-semibold tracking-tight">{`${removed ? "Not faces" : byFace ? "Faces" : "People"}${folder ? ` in ${name}` : ""}`}</h1>
              <p className="mt-1 flex h-7 items-center gap-3 text-sm text-muted" aria-live="polite">
                {!here?.enabled
                  ? server?.available && !here ? "Loading…" : "Who is in your photos and videos"
                  : byFace ? faces.text : people.isPending ? "Loading…" : [
                    (shown.length > 0 || unsure.length === 0) && `${shown.length.toLocaleString()} ${named ? "named" : shown.length === 1 ? "person" : "people"}`,
                    unsure.length > 0 && `${unsure.length.toLocaleString()} less certain`,
                  ].filter(Boolean).join(" · ")}
                {folder && (
                  <Link to={peopleUrl(drive)} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                    Show all of {drive}
                  </Link>
                )}
                <WorkChip tasks={work} onDetails={() => setSetup(true)} />
                {here?.enabled && work.length === 0 && (server?.ready === false || looking) && (
                  <button type="button" onClick={() => setSetup(true)} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                    {server?.ready === false ? "The model isn’t here yet" : `${here.missing.toLocaleString()} still to look at`}
                  </button>
                )}
              </p>
            </div>
            {byFace && faces.total > 0 && (
              <Button size="sm" disabled={faces.gathering} title={removed ? "All of these (Ctrl+A)" : "Every face but those already named or marked as no one (Ctrl+A)"} onClick={() => void faces.selectAll()}>
                Select all
              </Button>
            )}
            {folder && !removed && here?.enabled && here.with_faces > 0 && (
              <Button size="sm" disabled={faces.gathering} title="Give every face in this folder that has no name yet the same one" onClick={() => void faces.nameAll()}>
                <UserRoundPen size={14} aria-hidden="true" />
                Everyone here is…
              </Button>
            )}
            {here?.enabled && (
              <Menu label="People settings">
                {(close) => (
                  <>
                    <MenuItem onSelect={() => (close(), setSetup(true))}>
                      <ScanFace size={16} />
                      Find people…
                    </MenuItem>
                    <MenuItem onSelect={() => (close(), showAs(removed ? "people" : "removed"))}>
                      <CircleSlash size={16} />
                      {removed ? "Back to people" : "What you said isn’t a face"}
                    </MenuItem>
                    {folder && (
                      <MenuItem onSelect={() => (close(), navigate(driveUrl(drive, folder)))}>
                        <FolderInput size={16} />
                        Open {name} in Files
                      </MenuItem>
                    )}
                    {hidden.length > 0 && (
                      <MenuItem onSelect={() => (close(), setShowHidden(!showHidden))}>
                        {showHidden ? <EyeOff size={16} /> : <Eye size={16} />}
                        {showHidden ? "Don’t show hidden" : `Show ${hidden.length.toLocaleString()} hidden`}
                      </MenuItem>
                    )}
                  </>
                )}
              </Menu>
            )}
          </div>
          <Tabs drive={drive} folder={folder} here="people">
            {here?.enabled && (
              <>
                <span className="hidden @3xl:block">
                  <Segmented label="What to show" value={shownAs} onChange={showAs} options={SHOWN} />
                </span>
                <ShowMenu on={byFace || named} className="@3xl:hidden">
                  {(close) =>
                    SHOWN.map(({ value, label }) => (
                      <MenuChoice key={value} on={shownAs === value} onSelect={() => (close(), showAs(value))}>
                        {label}
                      </MenuChoice>
                    ))
                  }
                </ShowMenu>
              </>
            )}
            {all.length > 1 && <OrderMenu value={order} options={Object.entries(ORDERS) as [Order, string][]} onChange={setOrder} />}
            {byFace && faces.total > 1 && <OrderMenu value={faceOrder} options={Object.entries(FACE_ORDERS) as [FaceOrder, string][]} onChange={setFaceOrder} />}
          </Tabs>
          <ErrorNote>{(failed ?? way.error ?? people.error)?.message}</ErrorNote>
          {folder && here?.enabled && !covered && (
            <p className="mt-4 flex flex-wrap items-center gap-3 text-sm text-muted">
              New photos in this folder aren’t looked at, only those in the folders chosen.
              <Button size="sm" onClick={() => setSetup(true)}>
                Change
              </Button>
            </p>
          )}

          {((server && !server.available) || here?.enabled === false) && (
            <Empty title="See who is in your photos" Icon={UserRound}>
              Faces of the same person are put together, for you to name. Then find someone’s photos here, or by searching for their name.
              <span className="mt-4 block">
                <Button variant="primary" onClick={() => setSetup(true)}>
                  Set up
                </Button>
              </span>
            </Empty>
          )}
          {named && people.isSuccess && all.length === 0 && (
            <Empty title="No one has a name yet" Icon={UserRound}>
              {folder ? "Whoever you named shows up here if they are in this folder." : "Whoever you give a name shows up here."}
              <span className="mt-4 block">
                <Button onClick={() => showAs("people")}>Show everyone</Button>
              </span>
            </Empty>
          )}
          {here?.enabled && !byFace && !named && people.isSuccess && all.length === 0 && (
            <Empty title={looking || here.grouping || !server?.ready ? "No one yet" : "No one found"} Icon={UserRound}>
              {looking || here.grouping || !server?.ready
                ? "People show up here as photos are looked at."
                : folder
                  ? "No one is in this folder’s photos who is in at least three in the drive."
                  : "Someone shows up here once they are in at least three photos."}
              {here.with_faces > 0 && (
                <span className="mt-4 block">
                  <Button onClick={() => setParams({ show: "faces" }, { replace: true })}>See every face</Button>
                </span>
              )}
            </Empty>
          )}
          {faces.list}
          {here?.enabled && !byFace && people.isPending && <CardsSkeleton columns={columns} count={12} round lines={1} />}
          {shown.length > 0 && cards(shown)}
          {unsure.length > 0 && (
            <section className={shown.length > 0 ? "mt-12" : "mt-6"} aria-labelledby="unsure-people">
              <h2 id="unsure-people" className="text-sm font-semibold">
                Less certain
              </h2>
              <p className="mt-1 max-w-prose text-pretty text-sm text-muted">
                {here?.full
                  ? "Put together from blurry faces, so some may be of someone else."
                  : "Put together from blurry faces, as only thumbnails and video previews are looked at. The photos themselves show who is who more clearly."}
                {!here?.full && (
                  <>
                    {" "}
                    <button type="button" onClick={() => setSetup(true)} className="text-accent underline underline-offset-2">
                      Look at the photos too…
                    </button>
                  </>
                )}
              </p>
              {cards(unsure)}
            </section>
          )}
          {showHidden && hidden.length > 0 && (
            <section className="mt-12" aria-labelledby="hidden-people">
              <h2 id="hidden-people" className="text-sm font-semibold">
                Hidden
              </h2>
              {cards(hidden)}
            </section>
          )}
        </main>
        <Dock>
          {notice && (
            <Toast>
              <span className="min-w-0 truncate">{notice}</span>
              <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss" className={ICON_BUTTON}>
                <X size={16} />
              </button>
            </Toast>
          )}
          {undo.toast}
          {selecting && (
            <SelectionFrame count={chosen.length} onClear={() => setSelected(new Set())} wrap>
              <BarButton Icon={UserRoundPen} label={chosen.length === 1 ? "Name or merge…" : "Same person…"} onClick={() => (setNotice(null), setJoining(true))} />
            </SelectionFrame>
          )}
          {faces.bar}
        </Dock>
      </Page>
      {faces.over}
      {joining && into && (
        <WhoDialog
          drive={drive}
          title={rest.length > 0 ? `Who are these ${chosen.length.toLocaleString()}?` : "Who is this?"}
          face={into.cover}
          others={rest}
          of={into.id}
          not={into.id}
          initial={into.name ?? ""}
          confirm
          onClose={() => setJoining(false)}
          onName={async (name) => {
            if (name !== into.name) await api.updatePerson(drive, into.id, { name });
            if (rest.length > 0) await api.mergePeople(drive, into.id, rest.map((p) => p.id));
            await confirmShown(drive, into, into.id);
            await joined(name);
          }}
          onPerson={async (p) => {
            await api.mergePeople(drive, p.id, chosen.map((c) => c.id));
            await confirmShown(drive, into, p.id);
            await joined(p.name);
          }}
        />
      )}
      {setup && <FacesDialog drive={drive} folder={folder && !(here?.enabled && covered) ? folder : undefined} onClose={() => setSetup(false)} />}
      {naming && (
        <WhoDialog
          drive={drive}
          title="Who is this?"
          face={naming.cover}
          of={naming.id}
          not={naming.id}
          confirm
          onClose={() => setNaming(null)}
          onName={async (name) => {
            await api.updatePerson(drive, naming.id, { name });
            await confirmShown(drive, naming, naming.id);
            await refresh();
            setNaming(null);
          }}
          onPerson={async (p) => {
            await api.mergePeople(drive, p.id, [naming.id]);
            await confirmShown(drive, naming, p.id);
            setNaming(null);
            await refresh();
          }}
        />
      )}
    </>
  );
}
