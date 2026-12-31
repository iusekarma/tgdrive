import { useQuery } from "@tanstack/react-query";
import { ImageOff, type LucideIcon } from "lucide-react";

import { api } from "../api";
import { albumsUrl, driveUrl, peopleUrl, personFacesUrl, personFoldersInUrl, personFoldersUrl, personUrl, photoFoldersUrl, photoFolderUrl, photosUrl } from "../format";
import { TabRow, Trail, type Step } from "./pageBars";
import { usePeopleHere } from "./people";
import { Topbar } from "./shell";

/** The way to a folder in Gallery, from the top of the drive, for `Bar`; and its name. Null: nowhere. */
export function useFolderWay(drive: string, folder: string | null) {
  const listing = useQuery({ queryKey: ["nodes", drive, folder], queryFn: () => api.list(drive, folder), enabled: folder !== null });
  const path = listing.data?.path ?? [];
  const steps: Step[] = folder === null ? [] : [
    { name: "Folders", to: photoFoldersUrl(drive) },
    ...(path.length > 0 ? path.map((c) => ({ name: c.name, to: photoFolderUrl(drive, c.id) })) : [{ name: "Folder", to: photoFolderUrl(drive, folder) }]),
  ];
  return { path, steps, name: path.at(-1)?.name ?? "Folder", error: listing.error, known: listing.isSuccess };
}

/** Gallery, People, Folders and Albums, with the page's own controls after them: those of the
 * whole drive, or of what is in `folder`. With `person`, Gallery, Faces and Folders are theirs, and People is back to everyone. */
export function Tabs({ drive, here, folder = null, person = null, children }: {
  drive: string;
  here: "photos" | "faces" | "people" | "folders" | "albums";
  folder?: string | null;
  person?: string | null;
  children?: React.ReactNode;
}) {
  const people = usePeopleHere();
  const photos = person ? personUrl(drive, person, folder) : folder ? photoFolderUrl(drive, folder) : photosUrl(drive);
  const folders = !person ? photoFoldersUrl(drive, folder) : folder ? personFoldersInUrl(drive, person, folder) : personFoldersUrl(drive, person);
  return (
    <TabRow
      label="Gallery"
      here={here}
      tabs={[
        { key: "photos", label: "Gallery", to: photos },
        ...(person ? [{ key: "faces", label: "Faces", to: personFacesUrl(drive, person, folder) }] : []),
        ...(people ? [{ key: "people", label: "People", to: peopleUrl(drive, folder) }] : []),
        { key: "folders", label: "Folders", to: folders },
        ...(person ? [] : [{ key: "albums", label: "Albums", to: albumsUrl(drive, folder) }]),
      ]}
    >
      {children}
    </TabRow>
  );
}

/** `steps`: the way to the page from Gallery. `children` go at the end; `covered`
 * while they need the room on a narrow bar. */
export function Bar({ drive, steps = [], covered = false, children }: { drive: string; steps?: Step[]; covered?: boolean; children?: React.ReactNode }) {
  return (
    <Topbar>
      <div className={`flex min-w-0 flex-1 ${covered ? "@max-2xl:hidden" : ""}`}>
        <Trail most={4} steps={[{ name: drive, to: driveUrl(drive) }, { name: "Gallery", to: photosUrl(drive) }, ...steps]} />
      </div>
      {children}
    </Topbar>
  );
}

export function Empty({ title, Icon = ImageOff, children }: { title: string; Icon?: LucideIcon; children: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center px-4 py-20 text-center">
      <span className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink/6 text-muted">
        <Icon size={22} aria-hidden="true" />
      </span>
      <p className="mt-4 text-sm font-medium">{title}</p>
      <div className="mt-1 max-w-sm text-pretty text-sm text-muted">{children}</div>
    </div>
  );
}

/** Photo tiles to look at while the first page loads, under a month heading, laid out as the real ones are. */
export function TilesSkeleton({ columns, count = 24 }: { columns: React.CSSProperties; count?: number }) {
  return (
    <div role="status" aria-label="Loading" className="mt-5 animate-pulse">
      <span className="mb-3 block h-3.5 w-32 rounded bg-ink/8" />
      <ul className="grid gap-1" style={columns}>
        {Array.from({ length: count }, (_, i) => (
          <li key={i} className="aspect-square rounded-md bg-ink/6" />
        ))}
      </ul>
    </div>
  );
}

/** Folder, album or person cards to look at while they load: a square (`round` for a face) and a line or two. */
export function CardsSkeleton({ columns, count = 8, round = false, lines = 2 }: {
  columns: React.CSSProperties;
  count?: number;
  round?: boolean;
  lines?: 1 | 2;
}) {
  return (
    <ul role="status" aria-label="Loading" className="mt-5 grid animate-pulse gap-x-4 gap-y-6" style={columns}>
      {Array.from({ length: count }, (_, i) => (
        <li key={i}>
          <span className={`block aspect-square w-full bg-ink/6 ${round ? "rounded-full" : "rounded-xl"}`} />
          <span className={`mt-2.5 block h-3 rounded bg-ink/8 ${round ? "mx-auto w-2/3" : "w-3/4"}`} />
          {lines === 2 && <span className="mt-1.5 block h-2.5 w-1/3 rounded bg-ink/6" />}
        </li>
      ))}
    </ul>
  );
}
