import { useQuery } from "@tanstack/react-query";
import { Eye } from "lucide-react";
import { useSearchParams } from "react-router-dom";

import { api } from "../api";
import { albumsUrl, driveUrl, peopleUrl, personFacesUrl, personFoldersInUrl, personFoldersUrl, personUrl, photoFoldersUrl, photoFolderUrl, photosUrl } from "../format";
import { TabRow, Trail, type Step } from "./pageBars";
import { usePeopleHere } from "./people";
import type { Control } from "./viewControls";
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

/** Photos, People, Folders and Albums, with the page's own controls after them: those of the
 * whole drive, or of what is in `folder`. With `person`, Photos, Faces and Folders are theirs, and People is back to everyone. */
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
        { key: "photos", label: "Photos", to: photos },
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

/** Whether a page of folders or people has the `count` hidden ones too, below the others: in the
 * URL (?hidden=1), so Back returns to it. And the control for it, null with none hidden. */
export function useShowHidden(): { showHidden: boolean; setShowHidden: (on: boolean) => void; hiddenControl: (count: number) => Control | null } {
  const [params, setParams] = useSearchParams();
  const showHidden = params.has("hidden");
  function setShowHidden(on: boolean) {
    setParams((p) => {
      const next = new URLSearchParams(p);
      if (on) next.set("hidden", "1");
      else next.delete("hidden");
      return next;
    }, { replace: true });
  }
  const hiddenControl = (count: number): Control | null =>
    count === 0 ? null : { kind: "flag", label: `Show ${count.toLocaleString()} hidden`, title: showHidden ? "Leave out those that are hidden" : "Show those that are hidden too, below the others", Icon: Eye, on: showHidden, onChange: setShowHidden };
  return { showHidden, setShowHidden, hiddenControl };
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
