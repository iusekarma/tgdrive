import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, Folder, Image as ImageIcon, ImageOff, Images, Users, type LucideIcon } from "lucide-react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { albumsUrl, driveUrl, peopleUrl, photoFoldersUrl, photosUrl } from "../format";
import { facesKey } from "./people";
import { Topbar } from "./shell";
import { ICON_BUTTON } from "./ui";

/** Photos, People, Folders and Albums, as tabs under the title. */
export function Tabs({ drive, here }: { drive: string; here: "photos" | "people" | "folders" | "albums" }) {
  const tab = (on: boolean) =>
    `inline-flex h-8 items-center gap-1.5 rounded-lg px-3 text-[13px] transition-colors ${on ? "bg-ink/9 text-ink" : "text-muted hover:text-ink"}`;
  const faces = useQuery({ queryKey: facesKey, queryFn: api.faces, staleTime: 60_000 }).data;
  // Not where finding faces was turned off for the whole server.
  const people = faces !== undefined && (faces.available || faces.lacking.length > 0);
  return (
    <nav aria-label="Gallery" className="flex gap-1">
      <Link to={photosUrl(drive)} aria-current={here === "photos" ? "page" : undefined} className={tab(here === "photos")}>
        <ImageIcon size={15} aria-hidden="true" />
        Photos
      </Link>
      {people && (
        <Link to={peopleUrl(drive)} aria-current={here === "people" ? "page" : undefined} className={tab(here === "people")}>
          <Users size={15} aria-hidden="true" />
          People
        </Link>
      )}
      <Link to={photoFoldersUrl(drive)} aria-current={here === "folders" ? "page" : undefined} className={tab(here === "folders")}>
        <Folder size={15} aria-hidden="true" />
        Folders
      </Link>
      <Link to={albumsUrl(drive)} aria-current={here === "albums" ? "page" : undefined} className={tab(here === "albums")}>
        <Images size={15} aria-hidden="true" />
        Albums
      </Link>
    </nav>
  );
}

/** `children` go at the end; `covered` while they need the title's room on a narrow bar. */
export function Bar({
  drive,
  title,
  back,
  covered = false,
  children,
}: {
  drive: string;
  title: string;
  back?: { to: string; label: string };
  covered?: boolean;
  children?: React.ReactNode;
}) {
  const label = back?.label ?? `Back to ${drive}`;
  return (
    <Topbar>
      <Link to={back?.to ?? driveUrl(drive)} className={ICON_BUTTON} aria-label={label} title={label}>
        <ChevronLeft size={18} aria-hidden="true" />
      </Link>
      <span className={`min-w-0 flex-1 truncate px-1 text-[15px] font-semibold tracking-tight ${covered ? "@max-2xl:hidden" : ""}`}>
        {title}
      </span>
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
