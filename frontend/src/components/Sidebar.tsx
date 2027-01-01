import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ChevronRight,
  Files,
  Folder,
  HardDrive,
  Image as ImageIcon,
  KeyRound,
  LayoutGrid,
  ListChecks,
  LocateFixed,
  Lock,
  Music,
  PanelLeft,
  Plus,
  Settings,
  SlidersHorizontal,
  Star,
  Trash2,
  X,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useMatch, useNavigate } from "react-router-dom";

import { api, type DriveInfo } from "../api";
import { useDebug } from "../debug";
import { driveUrl, photosUrl, settingsUrl, starredUrl, trashUrl } from "../format";
import { musicUrl } from "../music/links";
import { forgetThumbnails } from "../thumbs";
import { useTheme } from "../theme";
import { Mark } from "./LockDial";
import { Menu, MenuDivider, MenuHeading, MenuItem } from "./menu";
import { ICON_BUTTON, Segmented } from "./ui";
import { UploadsLink } from "./UploadsLink";
import { useLockEverything } from "./VaultGate";
import { taskCounts, useTasks } from "./work";

/** How many tasks are going on, or have failed. Small enough for the rail's icon. */
function TaskCount({ className = "" }: { className?: string }) {
  const { going, failed } = taskCounts(useTasks().data);
  const n = failed || going;
  if (n === 0) return null;
  return (
    <span className={`rounded-full px-1.5 text-center text-[11px] font-medium leading-[18px] tabular-nums ${failed ? "bg-danger text-white" : "bg-accent text-accent-ink"} ${className}`}>
      {n > 99 ? "99+" : n}
      <span className="sr-only">{failed ? " failed" : " going on"}</span>
    </span>
  );
}

/** Tree rows are keyed by drive and folder; a drive's own row uses an empty folder id. */
const key = (drive: string, id: string | null) => `${drive}\n${id ?? ""}`;

const ROW = "flex h-8 min-w-0 flex-1 items-center gap-2.5 rounded-lg pr-2 text-sm transition-colors";
const state = (here: boolean) => (here ? "bg-ink/9 text-ink" : "text-ink/75 hover:bg-ink/5 hover:text-ink");

/** The parts of a drive, above its folders. */
type Section = "files" | "photos" | "music" | "starred" | "trash" | "settings";
const SECTIONS: { section: Section; label: string; Icon: LucideIcon; to: (drive: string) => string }[] = [
  { section: "files", label: "Files", Icon: Files, to: driveUrl },
  { section: "photos", label: "Gallery", Icon: ImageIcon, to: photosUrl },
  { section: "music", label: "Music", Icon: Music, to: (drive) => musicUrl(drive) },
  { section: "starred", label: "Starred", Icon: Star, to: starredUrl },
  { section: "trash", label: "Trash", Icon: Trash2, to: trashUrl },
  { section: "settings", label: "Settings", Icon: SlidersHorizontal, to: settingsUrl },
];

/** Where the page is: in which drive (none on the drives page), and which part
 * of it. `folder` is the one being viewed. */
function usePlace(): { drive: string | null; section: Section; folder: string | null } {
  const match = useMatch("/d/:drive/*");
  const drive = match?.params.drive ?? null;
  const [first = "", ...rest] = (match?.params["*"] ?? "").split("/");
  const part = SECTIONS.find((s) => s.section === first);
  if (part) return { drive, section: part.section, folder: null };
  // Duplicates and a file's technical details are about the files, but in no folder.
  const folder = first === "" || first === "duplicates" || (first === "debug" && rest.length > 0) ? null : first;
  return { drive, section: "files", folder };
}

/** What is highlighted: a part of a drive, or, in Files, the row of a folder. That
 * is the one being viewed, or the closest above it that the tree shows. A count is
 * bumped each time it is asked to be shown. */
type Current = { drive: string | null; section: Section; row: string | null; exact: boolean; reveal: number };

const EXPANDED_KEY = "tgdrive.expanded";
/** The rows opened by hand, remembered in this browser: drives by name, folders by id. */
function savedExpanded(): Set<string> {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(EXPANDED_KEY) ?? "[]");
    return new Set(Array.isArray(saved) ? saved.filter((k) => typeof k === "string") : []);
  } catch {
    return new Set();
  }
}

/** Scrolls the current row into view once it is asked to be shown. The row may
 * only appear after its parents load, so this also runs when it mounts. */
function useReveal<T extends HTMLElement>(here: boolean, reveal: number) {
  const ref = useRef<T>(null);
  useEffect(() => {
    if (here && reveal) ref.current?.scrollIntoView({ block: "nearest" });
  }, [here, reveal]);
  return ref;
}

function Toggle({
  expanded,
  empty,
  label,
  onToggle,
}: {
  expanded: boolean;
  empty: boolean;
  label: string;
  onToggle: () => void;
}) {
  if (empty) return <span className="w-6 shrink-0" aria-hidden="true" />;
  return (
    <button
      type="button"
      aria-expanded={expanded}
      aria-label={`${expanded ? "Collapse" : "Expand"} ${label}`}
      onClick={onToggle}
      className="inline-flex h-8 w-6 shrink-0 items-center justify-center rounded-md text-muted hover:text-ink"
    >
      <ChevronRight size={14} className={`transition-transform ${expanded ? "rotate-90" : ""}`} />
    </button>
  );
}

/** The folders inside one folder, fetched only once it is expanded. Shares the
 * browser's cache, so the folder being viewed is never fetched twice. */
function Folders({
  drive,
  parent,
  depth,
  current,
  expanded,
  onToggle,
}: {
  drive: string;
  parent: string | null;
  depth: number;
  current: Current;
  expanded: Set<string>;
  onToggle: (k: string) => void;
}) {
  const listing = useQuery({ queryKey: ["nodes", drive, parent], queryFn: () => api.list(drive, parent) });
  if (listing.isPending) {
    return (
      <div role="status" aria-label="Loading" className="animate-pulse space-y-3 py-2.5 pr-3" style={{ paddingLeft: depth * 14 + 28 }}>
        <span className="block h-2.5 w-3/5 rounded bg-ink/8" />
        <span className="block h-2.5 w-2/5 rounded bg-ink/8" />
      </div>
    );
  }
  if (listing.error) return null;
  const folders = listing.data.entries.filter((e) => e.kind === "dir");
  return (
    <ul className="space-y-px pt-px">
      {folders.map((f) => (
        <FolderRow
          key={f.id}
          drive={drive}
          id={f.id}
          name={f.name}
          depth={depth}
          current={current}
          expanded={expanded}
          onToggle={onToggle}
        />
      ))}
    </ul>
  );
}

function FolderRow({
  drive,
  id,
  name,
  depth,
  current,
  expanded,
  onToggle,
}: {
  drive: string;
  id: string;
  name: string;
  depth: number;
  current: Current;
  expanded: Set<string>;
  onToggle: (k: string) => void;
}) {
  const k = key(drive, id);
  const open = expanded.has(k);
  // Known to be empty only once looked inside; until then it gets an arrow.
  const children = useQuery({ queryKey: ["nodes", drive, id], queryFn: () => api.list(drive, id), enabled: open });
  const empty = !!children.data && !children.data.entries.some((e) => e.kind === "dir");
  const here = current.drive === drive && current.row === id;
  const ref = useReveal<HTMLDivElement>(here, current.reveal);
  return (
    <li>
      <div ref={ref} className="flex items-center" style={{ paddingLeft: depth * 14 }}>
        <Toggle expanded={open} empty={empty} label={name} onToggle={() => onToggle(k)} />
        <Link
          to={driveUrl(drive, id)}
          aria-current={here ? (current.exact ? "page" : "true") : undefined}
          title={name}
          className={`${ROW} pl-1.5 ${state(here)}`}
        >
          <Folder size={15} className="shrink-0 fill-current opacity-55" aria-hidden="true" />
          <span className="truncate">{name}</span>
        </Link>
      </div>
      {open && !empty && (
        <Folders
          drive={drive}
          parent={id}
          depth={depth + 1}
          current={current}
          expanded={expanded}
          onToggle={onToggle}
        />
      )}
    </li>
  );
}

function DriveIcon({ drive }: { drive: DriveInfo }) {
  return drive.unlocked ? (
    <HardDrive size={16} className="shrink-0 opacity-70" aria-hidden="true" />
  ) : (
    <Lock size={16} className="shrink-0 text-brass" aria-hidden="true" />
  );
}

/** The drives page asks for the password, then opens it. */
const unlockState = (drive: string) => ({ state: { unlock: drive } });

function DriveRow({
  drive,
  open,
  current,
  expanded,
  onToggle,
  onToggleDrive,
}: {
  drive: DriveInfo;
  open: boolean;
  current: Current;
  expanded: Set<string>;
  onToggle: (k: string) => void;
  onToggleDrive: () => void;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  // Its parts tell where in it the page is, while they show.
  const here = current.drive === drive.name && !open;
  const label = (
    <>
      <DriveIcon drive={drive} />
      <span className="truncate">{drive.name}</span>
    </>
  );
  const style = `${ROW} pl-1.5 ${state(here)}`;

  async function lock() {
    // Off the drive first, so its page doesn't ask for what was just locked.
    if (current.drive === drive.name) navigate("/");
    await api.lock(drive.name).catch(() => undefined);
    queryClient.removeQueries({ queryKey: ["nodes", drive.name] });
    forgetThumbnails(drive.name);
    await queryClient.invalidateQueries({ queryKey: ["drives"] });
  }

  return (
    <li>
      <div className="group/drive relative flex items-center">
        {drive.unlocked ? (
          <>
            <Toggle expanded={open} empty={false} label={drive.name} onToggle={onToggleDrive} />
            <Link
              to={driveUrl(drive.name)}
              aria-current={here ? "true" : undefined}
              title={drive.name}
              className={`${style} ${drive.protected ? "pr-8" : ""}`}
            >
              {label}
            </Link>
            {drive.protected && (
              <button
                type="button"
                onClick={() => void lock()}
                aria-label={`Lock ${drive.name}`}
                title={`Lock ${drive.name}`}
                className="absolute right-1 inline-flex h-6 w-6 items-center justify-center rounded-md text-muted hover:bg-ink/9 hover:text-ink mouse:opacity-0 mouse:focus-visible:opacity-100 mouse:group-hover/drive:opacity-100"
              >
                <Lock size={13} aria-hidden="true" />
              </button>
            )}
          </>
        ) : (
          <>
            <span className="w-6 shrink-0" aria-hidden="true" />
            <button
              type="button"
              title={`Unlock ${drive.name}`}
              onClick={() => navigate("/", unlockState(drive.name))}
              className={`${style} text-left`}
            >
              {label}
            </button>
          </>
        )}
      </div>
      {open && (
        <>
          <ul className="mb-1.5 space-y-px pt-px">
            {SECTIONS.map(({ section, label, Icon, to }) => {
              const on = current.drive === drive.name && current.section === section && current.row === null;
              return (
                <li key={section} style={{ paddingLeft: 38 }}>
                  <Link to={to(drive.name)} aria-current={on ? "page" : undefined} className={`${ROW} pl-1.5 ${state(on)}`}>
                    <Icon size={15} className="shrink-0 opacity-60" aria-hidden="true" />
                    <span className="truncate">{label}</span>
                  </Link>
                </li>
              );
            })}
          </ul>
          <Folders drive={drive.name} parent={null} depth={1} current={current} expanded={expanded} onToggle={onToggle} />
        </>
      )}
    </li>
  );
}

/** One drive in the rail: its icon, with its name as a tooltip. Under the one
 * the page is in, those of its parts, `section` being the one shown. */
function RailDrive({ drive, section }: { drive: DriveInfo; section: Section | null }) {
  const navigate = useNavigate();
  const item = (here: boolean) => `flex h-9 w-9 shrink-0 items-center justify-center rounded-lg transition-colors ${state(here)}`;
  const style = item(false);
  return drive.unlocked ? (
    <>
      <Link to={driveUrl(drive.name)} title={drive.name} aria-label={drive.name} className={style}>
        <DriveIcon drive={drive} />
      </Link>
      {section !== null && (
        <span role="group" aria-label={drive.name} className="flex shrink-0 flex-col gap-1 rounded-xl bg-ink/4">
          {SECTIONS.map(({ section: s, label, Icon, to }) => (
            <Link key={s} to={to(drive.name)} title={label} aria-label={label} aria-current={s === section ? "page" : undefined} className={item(s === section)}>
              <Icon size={16} className="opacity-70" aria-hidden="true" />
            </Link>
          ))}
        </span>
      )}
    </>
  ) : (
    <button
      type="button"
      title={`Unlock ${drive.name}`}
      aria-label={`Unlock ${drive.name}`}
      onClick={() => navigate("/", unlockState(drive.name))}
      className={style}
    >
      <DriveIcon drive={drive} />
    </button>
  );
}

function SettingsMenu({ onMasterPassword }: { onMasterPassword: () => void }) {
  const [theme, setTheme] = useTheme();
  return (
    <Menu label="Settings" align="start" width="w-60" trigger={<Settings size={17} aria-hidden="true" />}>
      {(close) => (
        <>
          <MenuHeading>Appearance</MenuHeading>
          <Segmented
            label="Appearance"
            className="mx-2 mb-1.5"
            value={theme}
            onChange={setTheme}
            options={[
              { value: "system", label: "System" },
              { value: "light", label: "Light" },
              { value: "dark", label: "Dark" },
            ]}
          />
          <MenuDivider />
          <MenuItem
            onSelect={() => {
              close();
              onMasterPassword();
            }}
          >
            <KeyRound size={16} />
            Change master password
          </MenuItem>
        </>
      )}
    </Menu>
  );
}

/**
 * On every page: all drives, the folder tree of the unlocked ones, and, at the
 * foot, locking everything and the settings. The drive the page is in is open
 * while it is; other drives, and folders, only when their arrow is pressed.
 * "Show current folder" opens the tree down to the folder being viewed. As a
 * rail (`rail`) it shows only icons; in a drawer (`onClose`), all of it.
 */
export default function Sidebar({
  rail = false,
  onToggleRail,
  onClose,
  onMasterPassword,
}: {
  rail?: boolean;
  onToggleRail?: () => void;
  onClose?: () => void;
  onMasterPassword: () => void;
}) {
  const navigate = useNavigate();
  const lockEverything = useLockEverything();
  const debug = useDebug();
  const inActivity = useMatch("/activity") !== null;
  const inTasks = useMatch("/tasks") !== null;
  const inUploads = useMatch("/uploads") !== null;
  const { drive, section, folder } = usePlace();
  // The page's own listing, shared through the cache: the folders above the one being viewed.
  const listing = useQuery({
    queryKey: ["nodes", drive, folder],
    queryFn: () => api.list(drive ?? "", folder),
    enabled: drive !== null,
  });
  const drives = useQuery({ queryKey: ["drives"], queryFn: api.drives });
  const [expanded, setExpanded] = useState(savedExpanded);
  useEffect(() => {
    try {
      localStorage.setItem(EXPANDED_KEY, JSON.stringify([...expanded]));
    } catch {
      /* private mode: just not remembered */
    }
  }, [expanded]);
  // The drive the page is in, if it was closed by hand: until another is gone to.
  const [closed, setClosed] = useState<string | null>(null);
  useEffect(() => setClosed(null), [drive]);
  const isOpen = (d: DriveInfo) => d.unlocked && (expanded.has(key(d.name, null)) || (d.name === drive && closed !== drive));
  const [reveal, setReveal] = useState(0);

  // The folder being viewed, or the closest one above it whose row shows.
  let row = folder;
  for (const c of (folder !== null && listing.data?.path) || []) {
    row = c.id;
    if (drive === null || !expanded.has(key(drive, c.id))) break;
  }

  // Opens the drive and every folder above the one being viewed; the viewed
  // folder itself stays as it was.
  function showCurrent() {
    if (drive === null) return;
    const above = (listing.data?.path ?? []).slice(0, -1);
    const wanted = above.map((c) => key(drive, c.id));
    setClosed(null);
    setExpanded((prev) => (wanted.every((k) => prev.has(k)) ? prev : new Set([...prev, ...wanted])));
    setReveal((n) => n + 1);
  }

  function toggle(k: string) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (!next.delete(k)) next.add(k);
      return next;
    });
  }

  function toggleDrive(d: DriveInfo) {
    const k = key(d.name, null);
    const open = isOpen(d);
    setClosed((was) => (d.name !== drive ? was : open ? drive : null));
    setExpanded((prev) => {
      const next = new Set(prev);
      if (open) next.delete(k);
      else next.add(k);
      return next;
    });
  }

  const createDrive = () => navigate("/", { state: { create: true } });
  const home = drive === null && !inUploads && !inTasks && !inActivity;

  if (rail) {
    return (
      <nav aria-label="Drives" className="flex h-full w-full flex-col items-center gap-1 px-2 py-3">
        <button
          type="button"
          onClick={onToggleRail}
          aria-label="Expand sidebar"
          title="Expand sidebar"
          className="group mb-3 inline-flex h-9 w-9 items-center justify-center rounded-lg text-ink hover:bg-ink/6"
        >
          <span className="group-hover:hidden group-focus-visible:hidden">
            <Mark />
          </span>
          <PanelLeft size={17} className="hidden group-hover:block group-focus-visible:block" aria-hidden="true" />
        </button>
        <Link
          to="/"
          title="All drives"
          aria-label="All drives"
          aria-current={home ? "page" : undefined}
          className={`flex h-9 w-9 items-center justify-center rounded-lg transition-colors ${state(home)}`}
        >
          <LayoutGrid size={16} className="opacity-70" aria-hidden="true" />
        </Link>
        <span className="my-2 h-px w-6 bg-line" />
        <div className="no-scrollbar flex min-h-0 flex-1 flex-col items-center gap-1 overflow-y-auto">
          {drives.data?.map((d) => <RailDrive key={d.name} drive={d} section={drive === d.name ? section : null} />)}
        </div>
        <UploadsLink rail look={(here) => `flex h-9 w-9 shrink-0 items-center justify-center rounded-lg transition-colors ${state(here)}`} />
        <Link
          to="/tasks"
          title="Tasks"
          aria-current={inTasks ? "page" : undefined}
          className={`relative flex h-9 w-9 items-center justify-center rounded-lg transition-colors ${state(inTasks)}`}
        >
          <ListChecks size={16} className="opacity-70" aria-hidden="true" />
          <span className="sr-only">Tasks </span>
          <TaskCount className="absolute -right-1 -top-0.5 min-w-[18px] !px-1" />
        </Link>
        {debug && (
          <Link
            to="/activity"
            title="Server activity"
            aria-label="Server activity"
            aria-current={inActivity ? "page" : undefined}
            className={`flex h-9 w-9 items-center justify-center rounded-lg transition-colors ${state(inActivity)}`}
          >
            <Activity size={16} className="opacity-70" aria-hidden="true" />
          </Link>
        )}
        <button
          type="button"
          onClick={() => void lockEverything()}
          aria-label="Lock tgdrive"
          title="Lock tgdrive"
          className={ICON_BUTTON}
        >
          <Lock size={17} aria-hidden="true" />
        </button>
        <SettingsMenu onMasterPassword={onMasterPassword} />
      </nav>
    );
  }

  return (
    <nav aria-label="Drives" className="flex h-full w-full flex-col">
      <div className="flex h-16 shrink-0 items-center justify-between pl-5 pr-3">
        <Link to="/" className="flex items-center gap-2.5 rounded-md text-[15px] font-semibold tracking-tight">
          <Mark />
          tgdrive
        </Link>
        {onToggleRail && (
          <button
            type="button"
            onClick={onToggleRail}
            aria-label="Collapse sidebar"
            title="Collapse sidebar"
            className={ICON_BUTTON}
          >
            <PanelLeft size={17} aria-hidden="true" />
          </button>
        )}
        {onClose && (
          <button type="button" onClick={onClose} aria-label="Close navigation" className={ICON_BUTTON}>
            <X size={18} aria-hidden="true" />
          </button>
        )}
      </div>

      <div className="px-3">
        <Link to="/" aria-current={home ? "page" : undefined} className={`${ROW} pl-2.5 ${state(home)}`}>
          <LayoutGrid size={16} className="shrink-0 opacity-70" aria-hidden="true" />
          All drives
        </Link>
      </div>

      <div className="mt-6 flex items-center justify-between pb-1 pl-5 pr-3">
        <h2 className="text-xs text-muted">Drives</h2>
        <span className="flex">
          {folder !== null && (
            <button
              type="button"
              title="Show current folder"
              aria-label="Show current folder in tree"
              onClick={showCurrent}
              className={`${ICON_BUTTON} !h-7 !w-7`}
            >
              <LocateFixed size={14} aria-hidden="true" />
            </button>
          )}
          <button
            type="button"
            title="Create drive"
            aria-label="Create drive"
            onClick={createDrive}
            className={`${ICON_BUTTON} !h-7 !w-7`}
          >
            <Plus size={15} aria-hidden="true" />
          </button>
        </span>
      </div>
      {/* Its own solid background: phones may draw a scrolling area apart from the drawer behind it, and lose that one. */}
      <div className="min-h-0 flex-1 overflow-y-auto bg-shell px-3 pb-4">
        {drives.isPending && (
          <div role="status" aria-label="Loading" className="animate-pulse space-y-5 px-2.5 py-2.5">
            {["w-3/5", "w-2/5", "w-1/2"].map((width) => (
              <span key={width} className={`block h-3 rounded bg-ink/8 ${width}`} />
            ))}
          </div>
        )}
        <ul className="space-y-px">
          {drives.data?.map((d) => (
            <DriveRow
              key={d.name}
              drive={d}
              open={isOpen(d)}
              current={{ drive, section, row, exact: row === folder, reveal }}
              expanded={expanded}
              onToggle={toggle}
              onToggleDrive={() => toggleDrive(d)}
            />
          ))}
        </ul>
      </div>

      {/* The row is flex-1 in its line, not in this column. */}
      <div className="flex shrink-0 px-3 pb-px pt-1">
        <UploadsLink look={(here) => `${ROW} pl-2.5 ${state(here)}`} />
      </div>
      <div className="shrink-0 px-3">
        <Link
          to="/tasks"
          aria-current={inTasks ? "page" : undefined}
          className={`${ROW} pl-2.5 ${state(inTasks)}`}
          title="Everything else being worked on"
        >
          <ListChecks size={16} className="shrink-0 opacity-70" aria-hidden="true" />
          <span className="flex-1">Tasks</span>
          <TaskCount />
        </Link>
      </div>
      {debug && (
        <div className="shrink-0 px-3">
          <Link
            to="/activity"
            aria-current={inActivity ? "page" : undefined}
            className={`${ROW} pl-2.5 ${state(inActivity)}`}
            title="What the server is sending and reading right now (TGDRIVE_DEBUG)"
          >
            <Activity size={16} className="shrink-0 opacity-70" aria-hidden="true" />
            Server activity
          </Link>
        </div>
      )}
      <div className="flex shrink-0 items-center gap-1 p-3">
        <button
          type="button"
          onClick={() => void lockEverything()}
          className={`${ROW} pl-2.5 ${state(false)}`}
          title="Lock every drive and ask for the master password again"
        >
          <Lock size={16} className="shrink-0 opacity-70" aria-hidden="true" />
          Lock tgdrive
        </button>
        <SettingsMenu onMasterPassword={onMasterPassword} />
      </div>
    </nav>
  );
}
