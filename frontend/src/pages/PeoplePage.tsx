import { useQuery } from "@tanstack/react-query";
import { ArrowDownWideNarrow, Check, Eye, EyeOff, ScanFace, UserRound, UserRoundPen, X } from "lucide-react";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import { Link, useParams } from "react-router-dom";

import { api, type Person } from "../api";
import { countText } from "../components/albums";
import { Bar, Empty, Tabs } from "../components/galleryBars";
import { Menu, MENU_ROW, MenuHeading, MenuItem } from "../components/menu";
import { FacePicture, FacesDialog, useFaces, usePeople, useRefreshPeople, WhoDialog } from "../components/people";
import { Dock, Page, Toast } from "../components/shell";
import { Button, ErrorNote, ICON_BUTTON } from "../components/ui";
import { driveUrl, peopleUrl, personUrl } from "../format";
import { compareNames } from "../sorting";

const ORDERS = { files: "Most photos", name: "Name", alike: "Similar faces" };
type Order = keyof typeof ORDERS;
const ORDER_KEY = "tgdrive.peopleOrder";

/** How people are sorted, remembered in this browser for every drive. */
function useSavedOrder(): [Order, (order: Order) => void] {
  const [order, setOrder] = useState<Order>(() => {
    try {
      const saved = localStorage.getItem(ORDER_KEY);
      return saved !== null && Object.hasOwn(ORDERS, saved) ? (saved as Order) : "files";
    } catch {
      return "files";
    }
  });
  function change(next: Order) {
    setOrder(next);
    try {
      localStorage.setItem(ORDER_KEY, next);
    } catch {
      /* private mode: just not remembered */
    }
  }
  return [order, change];
}

/** By name, those without one after the others, in the order they were. */
const byName = (people: Person[]) =>
  [...people].sort((a, b) => (a.name && b.name ? compareNames(a.name, b.name) : a.name ? -1 : b.name ? 1 : 0));

function OrderMenu({ order, onChange }: { order: Order; onChange: (order: Order) => void }) {
  return (
    <Menu
      label={`Sorted by ${ORDERS[order].toLowerCase()}`}
      width="w-52"
      buttonClass="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-line px-2 text-[13px] text-muted transition-colors hover:text-ink"
      trigger={
        <>
          <ArrowDownWideNarrow size={15} aria-hidden="true" />
          <span className="hidden @2xl:inline">{ORDERS[order]}</span>
        </>
      }
    >
      {(close) => (
        <>
          <MenuHeading>Sort by</MenuHeading>
          {(Object.keys(ORDERS) as Order[]).map((key) => (
            <button
              key={key}
              type="button"
              role="menuitemradio"
              aria-checked={order === key}
              className={MENU_ROW}
              onClick={() => (close(), onChange(key))}
            >
              <Check size={15} className={order === key ? "text-accent" : "invisible"} aria-hidden="true" />
              {ORDERS[key]}
            </button>
          ))}
        </>
      )}
    </Menu>
  );
}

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
  const label = person.name ?? `Someone in ${countText(person.files)}`;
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
        <FacePicture drive={drive} id={person.cover} className={`aspect-square w-full transition group-hover:brightness-95 ${person.hidden ? "opacity-50" : ""} ${selected ? "ring-4 ring-accent" : ""}`} />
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
      <span className="block text-xs text-muted">{person.files.toLocaleString()}</span>
    </li>
  );
}

/** Everyone found in a drive's photos: those in the most first, by name, or by who looks like whom.
 * Under a folder (:folderId), only who is in it, at any depth. */
export default function PeoplePage() {
  const { drive = "", folderId: folder = null } = useParams();
  const listing = useQuery({ queryKey: ["nodes", drive, folder], queryFn: () => api.list(drive, folder), enabled: folder !== null });
  const path = listing.data?.path ?? [];
  const name = path[path.length - 1]?.name ?? "folder";
  const { server, here, error: failed } = useFaces(drive);
  const [order, setOrder] = useSavedOrder();
  const people = usePeople(drive, here?.enabled === true, { alike: order === "alike", folder });
  // Whether this folder is among what is looked through.
  const covered = !here?.folder || path.some((c) => c.id === here.folder) || (folder !== null && !listing.data);
  const refresh = useRefreshPeople(drive);
  const [setup, setSetup] = useState(false);
  const [showHidden, setShowHidden] = useState(false);
  const [naming, setNaming] = useState<Person | null>(null);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const anchor = useRef<string | null>(null);
  const [joining, setJoining] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const found = here?.enabled ? (people.data?.people ?? []) : [];
  const all = order === "name" ? byName(found) : found;
  const shown = all.filter((p) => !p.hidden);
  const hidden = all.filter((p) => p.hidden);
  const listed = showHidden ? [...shown, ...hidden] : shown;
  // In the order they are shown; anyone gone since, or hidden from view, isn't among them.
  const chosen = listed.filter((p) => selected.has(p.id));
  const selecting = chosen.length > 0;
  // Who the others become: someone with a name first, then whoever is in the most.
  const into = [...chosen].sort((a, b) => Number(b.name !== null) - Number(a.name !== null) || b.files - a.files)[0];
  const rest = chosen.filter((p) => p !== into);
  const looking = here?.enabled && here.missing > 0;

  useEffect(() => {
    setSelected(new Set());
    anchor.current = null;
  }, [drive, folder]);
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
        <Bar drive={drive} title="People" back={folder ? { to: driveUrl(drive, folder), label: `Back to ${name}` } : undefined} />
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <div className="flex items-end gap-4">
            <div className="min-w-0 flex-1">
              <h1 className="text-2xl font-semibold tracking-tight">{folder ? `People in ${name}` : "People"}</h1>
              <p className="mt-1 flex h-7 items-center gap-3 text-sm text-muted" aria-live="polite">
                {!here?.enabled
                  ? server?.available && !here ? "Loading…" : "Who is in your photos and videos"
                  : people.isPending ? "Loading…" : `${shown.length.toLocaleString()} ${shown.length === 1 ? "person" : "people"}`}
                {folder && (
                  <Link to={peopleUrl(drive)} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                    Show all of {drive}
                  </Link>
                )}
                {here?.enabled && (server?.ready === false || looking) && (
                  <button type="button" onClick={() => setSetup(true)} className="shrink-0 text-[13px] text-accent underline underline-offset-2">
                    {server?.ready === false ? "The model isn’t here yet" : `${here.missing.toLocaleString()} still to look at`}
                  </button>
                )}
              </p>
            </div>
            {all.length > 1 && <OrderMenu order={order} onChange={setOrder} />}
            {here?.enabled && (
              <Menu label="People settings">
                {(close) => (
                  <>
                    <MenuItem onSelect={() => (close(), setSetup(true))}>
                      <ScanFace size={16} />
                      Find people…
                    </MenuItem>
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
          <div className="sticky top-14 z-20 -mx-4 mt-3 flex h-12 items-center bg-paper px-4 @3xl:-mx-8 @3xl:px-8">
            <Tabs drive={drive} here="people" />
          </div>
          <ErrorNote>{(failed ?? listing.error ?? people.error)?.message}</ErrorNote>
          {folder && here?.enabled && !covered && (
            <p className="mt-4 flex flex-wrap items-center gap-3 text-sm text-muted">
              New photos in this folder aren’t looked at: only another folder’s are.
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
          {here?.enabled && people.isSuccess && all.length === 0 && (
            <Empty title={looking || here.grouping || !server?.ready ? "No one yet" : "No one found"} Icon={UserRound}>
              {looking || here.grouping || !server?.ready
                ? "People show up here as photos are looked at."
                : folder
                  ? "No one is in this folder’s photos who is in at least three in the drive."
                  : "Someone shows up here once they are in at least three photos."}
            </Empty>
          )}
          {shown.length > 0 && cards(shown)}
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
          {selecting && (
            <div
              role="toolbar"
              aria-label="Selection"
              className="flex max-w-full flex-wrap items-center gap-1 rounded-2xl border border-line bg-surface p-1.5 shadow-xl shadow-black/25"
            >
              <button type="button" onClick={() => setSelected(new Set())} aria-label="Clear selection" title="Clear selection (Esc)" className={ICON_BUTTON}>
                <X size={17} />
              </button>
              <span className="pl-1 pr-2 text-sm tabular-nums" aria-live="polite">
                {chosen.length.toLocaleString()} selected
              </span>
              <Button size="sm" onClick={() => (setNotice(null), setJoining(true))}>
                <UserRoundPen size={14} aria-hidden="true" />
                {chosen.length === 1 ? "Name or merge…" : "Same person…"}
              </Button>
            </div>
          )}
        </Dock>
      </Page>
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
            await joined(name);
          }}
          onPerson={async (p) => {
            await api.mergePeople(drive, p.id, chosen.map((c) => c.id));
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
            await refresh();
            setNaming(null);
          }}
          onPerson={async (p) => {
            await api.mergePeople(drive, p.id, [naming.id]);
            setNaming(null);
            await refresh();
          }}
        />
      )}
    </>
  );
}
