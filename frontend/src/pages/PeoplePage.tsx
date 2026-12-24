import { ArrowDownWideNarrow, Check, Eye, EyeOff, ScanFace, UserRound } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api, type Person } from "../api";
import { countText } from "../components/albums";
import { Bar, Empty, Tabs } from "../components/galleryBars";
import { Menu, MENU_ROW, MenuHeading, MenuItem } from "../components/menu";
import { FacePicture, FacesDialog, useFaces, usePeople, useRefreshPeople, WhoDialog } from "../components/people";
import { Page } from "../components/shell";
import { Button, ErrorNote } from "../components/ui";
import { personUrl } from "../format";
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

function Card({ drive, person, onName }: { drive: string; person: Person; onName: () => void }) {
  return (
    <li className="min-w-0 text-center">
      <Link
        to={personUrl(drive, person.id)}
        aria-label={person.name ?? `Someone in ${countText(person.files)}`}
        className="group block rounded-full outline-none focus-visible:ring-2 focus-visible:ring-accent"
      >
        <FacePicture drive={drive} id={person.cover} className={`aspect-square w-full transition group-hover:brightness-95 ${person.hidden ? "opacity-50" : ""}`} />
      </Link>
      {person.name ? (
        <Link to={personUrl(drive, person.id)} tabIndex={-1} className="mt-2 block truncate text-sm font-medium">
          {person.name}
        </Link>
      ) : (
        <button type="button" onClick={onName} className="mt-2 block w-full truncate text-sm text-accent hover:underline">
          Add a name
        </button>
      )}
      <span className="block text-xs text-muted">{person.files.toLocaleString()}</span>
    </li>
  );
}

/** Everyone found in a drive's photos: those in the most first, by name, or by who looks like whom. */
export default function PeoplePage() {
  const { drive = "" } = useParams();
  const { server, here, error: failed } = useFaces(drive);
  const [order, setOrder] = useSavedOrder();
  const people = usePeople(drive, here?.enabled === true, order === "alike");
  const refresh = useRefreshPeople(drive);
  const [setup, setSetup] = useState(false);
  const [showHidden, setShowHidden] = useState(false);
  const [naming, setNaming] = useState<Person | null>(null);
  const found = here?.enabled ? (people.data?.people ?? []) : [];
  const all = order === "name" ? byName(found) : found;
  const shown = all.filter((p) => !p.hidden);
  const hidden = all.filter((p) => p.hidden);
  const looking = here?.enabled && here.missing > 0;
  const grid = "mt-5 grid gap-x-5 gap-y-6";
  const columns = { gridTemplateColumns: "repeat(auto-fill, minmax(96px, 1fr))" };
  const cards = (list: Person[]) => (
    <ul className={grid} style={columns}>
      {list.map((p) => (
        <Card key={p.id} drive={drive} person={p} onName={() => setNaming(p)} />
      ))}
    </ul>
  );

  return (
    <>
      <Page>
        <Bar drive={drive} title="People" />
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <div className="flex items-end gap-4">
            <div className="min-w-0 flex-1">
              <h1 className="text-2xl font-semibold tracking-tight">People</h1>
              <p className="mt-1 flex h-7 items-center gap-3 text-sm text-muted" aria-live="polite">
                {!here?.enabled
                  ? server?.available && !here ? "Loading…" : "Who is in your photos and videos"
                  : people.isPending ? "Loading…" : `${shown.length.toLocaleString()} ${shown.length === 1 ? "person" : "people"}`}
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
          <ErrorNote>{(failed ?? people.error)?.message}</ErrorNote>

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
      </Page>
      {setup && <FacesDialog drive={drive} onClose={() => setSetup(false)} />}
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
            await refresh();
            setNaming(null);
          }}
        />
      )}
    </>
  );
}
