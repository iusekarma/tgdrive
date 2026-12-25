import { ImageOff, type LucideIcon } from "lucide-react";

import { albumsUrl, driveUrl, peopleUrl, photoFoldersUrl, photosUrl } from "../format";
import { TabRow, Trail, type Step } from "./pageBars";
import { usePeopleHere } from "./people";
import { Topbar } from "./shell";

/** Photos, People, Folders and Albums, with the page's own controls after them. */
export function Tabs({ drive, here, children }: { drive: string; here: "photos" | "people" | "folders" | "albums"; children?: React.ReactNode }) {
  const people = usePeopleHere();
  return (
    <TabRow
      label="Gallery"
      here={here}
      tabs={[
        { key: "photos", label: "Photos", to: photosUrl(drive) },
        ...(people ? [{ key: "people", label: "People", to: peopleUrl(drive) }] : []),
        { key: "folders", label: "Folders", to: photoFoldersUrl(drive) },
        { key: "albums", label: "Albums", to: albumsUrl(drive) },
      ]}
    >
      {children}
    </TabRow>
  );
}

/** `steps`: the way to the page from Photos. `children` go at the end; `covered`
 * while they need the room on a narrow bar. */
export function Bar({ drive, steps = [], covered = false, children }: { drive: string; steps?: Step[]; covered?: boolean; children?: React.ReactNode }) {
  return (
    <Topbar>
      <div className={`flex min-w-0 flex-1 ${covered ? "@max-2xl:hidden" : ""}`}>
        <Trail most={4} steps={[{ name: drive, to: driveUrl(drive) }, { name: "Photos", to: photosUrl(drive) }, ...steps]} />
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
