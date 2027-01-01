import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CalendarClock,
  Copy,
  EyeOff,
  ImagePlus,
  Fingerprint,
  GalleryVerticalEnd,
  HardDrive,
  KeyRound,
  Layers,
  Library,
  Network,
  ScanFace,
  ScanSearch,
  Smartphone,
  Tag,
  Trash2,
  UserRoundPlus,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api, type DriveFaces, type DriveInfo, type DriveVision } from "../api";
import { countText, hiddenKey } from "../components/albums";
import { ContentSearchDialog, useContentSearch } from "../components/ContentSearch";
import {
  DeleteDriveDialog, DrivePasswordDialog, HashDialog, RecoveryKeyDialog, ReformatDialog, RenameDriveDialog,
  useRewrite, WebDavDialog, type PasswordAction,
} from "../components/driveDialogs";
import { SearchDrive } from "../components/finds";
import { FolderName } from "../components/FolderPicker";
import { MusicAppsDialog } from "../components/MusicAppsDialog";
import { PageHeader, Trail } from "../components/pageBars";
import { FeedSettingsDialog, useFeedSettings } from "../components/feed";
import { FacesDialog, facesWaiting, useFaces } from "../components/people";
import { Main, Page, Topbar } from "../components/shell";
import { Button, ErrorNote, Switch, useSubmit } from "../components/ui";
import { useUploads } from "../components/uploads";
import { useWork, WorkChip } from "../components/work";
import { driveDebugPath, useDebug } from "../debug";
import { driveUrl, duplicatesUrl, feedUrl, photoFoldersUrl, settingsUrl } from "../format";
import { LibraryDialog } from "../music/LibraryDialog";
import { plural } from "../music/pieces";
import { forgetThumbnails } from "../thumbs";

type Open =
  | { type: "faces" | "content" | "feed" | "library" | "apps" | "hashes" | "reformat" | "rename" | "webdav" | "delete" }
  | { type: "password"; action: PasswordAction }
  | { type: "recoveryKey"; recoveryKey: string }
  | null;

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h2 className="mb-2 text-[13px] font-semibold text-muted">{title}</h2>
      <ul className="divide-y divide-line rounded-xl border border-line bg-surface">{children}</ul>
    </section>
  );
}

/** One thing to set: what it is, how it is now (`state`; undefined while that loads), and what changes it. */
function Setting({ Icon, title, state, children }: { Icon: LucideIcon; title: string; state: ReactNode; children?: ReactNode }) {
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3">
      <Icon size={17} className="shrink-0 text-muted" aria-hidden="true" />
      <div className="min-w-0 flex-1 basis-36">
        <h3 className="text-sm font-medium">{title}</h3>
        <p className="break-words text-[13px] text-muted">
          {state ?? (
            <span role="status" aria-label="Loading" className="inline-block h-2.5 w-40 max-w-full animate-pulse rounded bg-ink/8" />
          )}
        </p>
      </div>
      {children && <div className="flex shrink-0 items-center gap-1.5 @max-md:pl-[29px]">{children}</div>}
    </li>
  );
}

/** What a look at the photos (by content, or for faces) is up to in the drive. */
function lookState(server: { available: boolean; lacking: string[] } | undefined, here: DriveVision | undefined, on: ReactNode): ReactNode {
  if (!server) return undefined;
  if (!server.available) return server.lacking.length ? "This server doesn’t have the software for it yet" : "Turned off on this server";
  if (!here) return undefined;
  if (!here.enabled) return "Off";
  return (
    <>
      {on}
      {here.missing > 0 && ` · ${here.missing.toLocaleString()} still to look at`}
    </>
  );
}

/** Whether new files are looked at by themselves, said for its switch. */
function autoState(server: { available: boolean } | undefined, here: DriveVision | undefined, feature: string): ReactNode {
  if (!server) return undefined;
  if (!server.available) return "Not available on this server";
  if (!here) return undefined;
  if (!here.enabled) return `Set up “${feature}” first`;
  return here.auto ? "On: soon after they are added" : "Off: they wait until you choose Look now";
}

/** Everything that can be set for a drive, with how each is now: /d/:drive/settings. The
 * dialogs that change them are those the drive's other pages open too. */
export default function SettingsPage() {
  const { drive = "" } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const uploads = useUploads();
  const [open, setOpen] = useState<Open>(null);
  const close = () => setOpen(null);
  const { busy, error, run } = useSubmit();
  const debug = useDebug();

  const info = useQuery({ queryKey: ["drives"], queryFn: api.drives }).data?.find((d) => d.name === drive);
  const faces = useFaces(drive);
  const vision = useContentSearch(drive);
  const dates = useQuery({ queryKey: ["dates", drive], queryFn: () => api.datesJob(drive) });
  const hidden = useQuery({ queryKey: hiddenKey(drive), queryFn: () => api.galleryHidden(drive) });
  const feed = useFeedSettings(drive);
  const music = useQuery({ queryKey: ["music", drive, "overview"], queryFn: () => api.music(drive) });
  const apps = useQuery({ queryKey: ["music-access", drive], queryFn: () => api.musicAccess(drive) });
  const hashes = useQuery({ queryKey: ["hashes", drive], queryFn: () => api.hashes(drive) });
  const older = useRewrite(drive);
  const failed = faces.error ?? vision.error ?? dates.error ?? hidden.error ?? music.error ?? apps.error ?? hashes.error;

  const jobs = [faces.here?.job, faces.here?.full_job, vision.here?.job, dates.data?.job, music.data?.scan, hashes.data?.job, older.job];
  const work = useWork(
    drive,
    ["faces", "fullfaces", "vision", "model", "dates", "tags", "hashes", "reformat"],
    jobs.map((j) => j?.state).join(),
  );
  const doing = (kind: string) => work.some((t) => t.kind === kind);

  // Navigation is a transition: dropping the old name's cache any sooner would refetch it under that name.
  const renamedFrom = useRef<string | null>(null);
  useEffect(() => {
    const old = renamedFrom.current;
    if (old === null || old === drive) return;
    renamedFrom.current = null;
    queryClient.removeQueries({ queryKey: ["nodes", old] });
    forgetThumbnails(old);
  }, [drive, queryClient]);

  const refresh = (key: string[]) => queryClient.invalidateQueries({ queryKey: key });
  const set = (type: Exclude<NonNullable<Open>["type"], "password" | "recoveryKey">) => () => setOpen({ type });
  const button = (label: string, title: string, onClick: () => void) => (
    <Button size="sm" aria-label={`${label}: ${title}`} disabled={busy} onClick={onClick}>
      {label}
    </Button>
  );

  const setFaces = (d: DriveFaces) => queryClient.setQueryData(["faces", drive], d);
  const setVision = (d: DriveVision) => queryClient.setQueryData(["vision", drive], d);
  const visionWaiting = !!vision.here?.enabled && !vision.here.auto && vision.here.missing > 0;

  const library = music.data?.settings;
  const counts = music.data?.counts;
  const undated = dates.data?.undated ?? 0;
  const untagged = counts?.untagged ?? 0;
  const hiddenCount = hidden.data?.folders.length ?? 0;
  const appKeys = apps.data?.keys.length ?? 0;
  const unhashed = hashes.data?.unhashed.files;

  return (
    <>
      <Page>
        <Topbar>
          <div className="flex min-w-0 flex-1">
            <Trail steps={[{ name: drive, to: driveUrl(drive) }, { name: "Settings" }]} />
          </div>
          <SearchDrive drive={drive} />
        </Topbar>
        <Main narrow className="space-y-7">
          <div>
            <PageHeader title="Settings">
              <span className="truncate">For {drive} only</span>
              <WorkChip tasks={work} />
            </PageHeader>
            <ErrorNote>{error ?? failed?.message}</ErrorNote>
          </div>

          <Section title="Gallery">
            <Setting
              Icon={ScanFace}
              title="Find people"
              state={lookState(faces.server, faces.here, faces.here?.folders ? (faces.here.folders.length === 1 ? <>Looks in <FolderName drive={drive} id={faces.here.folders[0]} /></> : `Looks in ${plural(faces.here.folders.length, "folder")}`) : `Looks in all of ${drive}`)}
            >
              {faces.server?.ready && facesWaiting(faces.here) && !doing("faces") && !doing("fullfaces") &&
                button("Look now", "Find people", () => void run(async () => void setFaces(await api.lookForFaces(drive))))}
              {button(!faces.server?.available ? "About" : faces.here?.enabled ? "Change" : "Set up", "Find people", set("faces"))}
            </Setting>
            <Setting Icon={UserRoundPlus} title="Find people in new files automatically" state={autoState(faces.server, faces.here, "Find people")}>
              <Switch
                label="Find people in new files automatically"
                on={!!faces.here?.enabled && faces.here.auto}
                disabled={busy || !faces.server?.available || !faces.here?.enabled}
                onChange={(auto) => void run(async () => void setFaces(await api.setFacesAuto(drive, auto)))}
              />
            </Setting>
            <Setting
              Icon={ScanSearch}
              title="Search by content"
              state={lookState(vision.server, vision.here, vision.here && `Finds ${countText(vision.here.total - vision.here.blank - vision.here.missing)}`)}
            >
              {vision.server?.ready && visionWaiting && !doing("vision") &&
                button("Look now", "Search by content", () => void run(async () => void setVision(await api.lookAtPhotos(drive))))}
              {button(!vision.server?.available ? "About" : vision.here?.enabled ? "Change" : "Set up", "Search by content", set("content"))}
            </Setting>
            <Setting Icon={ImagePlus} title="Recognise what is in new files automatically" state={autoState(vision.server, vision.here, "Search by content")}>
              <Switch
                label="Recognise what is in new files automatically"
                on={!!vision.here?.enabled && vision.here.auto}
                disabled={busy || !vision.server?.available || !vision.here?.enabled}
                onChange={(auto) => void run(async () => void setVision(await api.setVisionAuto(drive, auto)))}
              />
            </Setting>
            <Setting
              Icon={CalendarClock}
              title="Dates"
              state={dates.data && (undated > 0 ? `${countText(undated)} without a date read from the file` : "Read from every photo and video")}
            >
              {undated > 0 && !doing("dates") &&
                button("Read them", "Dates", () => void run(async () => {
                  await api.readDates(drive);
                  await refresh(["dates", drive]);
                }))}
            </Setting>
            <Setting
              Icon={EyeOff}
              title="Hidden folders"
              state={hidden.data && (hiddenCount > 0 ? `${plural(hiddenCount, "folder")} kept out of Gallery` : "None. A folder’s menu in Files hides it from Gallery")}
            >
              {hiddenCount > 0 && button("See them", "Hidden folders", () => navigate(`${photoFoldersUrl(drive)}?hidden=1#hidden-folders`))}
            </Setting>
            <Setting
              Icon={GalleryVerticalEnd}
              title="Feed"
              state={feed.data && (feed.data.enabled ? `On: ${countText(feed.data.count)}, shuffled, one at a time` : "Off")}
            >
              {feed.data?.enabled && button("Open", "Feed", () => navigate(feedUrl(drive)))}
              {feed.data && button("Change", "Feed", set("feed"))}
            </Setting>
          </Section>

          <Section title="Music">
            <Setting
              Icon={Library}
              title="Music library"
              state={music.data && (library && counts ? `${plural(counts.songs, "song")} from ${plural(library.folders.length, "folder")}` : "Not set up")}
            >
              {music.data && button(library ? "Change" : "Set up", "Music library", set("library"))}
            </Setting>
            {library && (
              <Setting Icon={Tag} title="Song details" state={untagged > 0 ? `${plural(untagged, "song has", "songs have")} none read yet` : "Read from every song"}>
                {untagged > 0 && !doing("tags") &&
                  button("Read them", "Song details", () => void run(async () => {
                    await api.startScan(drive, null);
                    await refresh(["music", drive]);
                  }))}
              </Setting>
            )}
            <Setting
              Icon={Smartphone}
              title="Music apps"
              state={apps.data && ([appKeys > 0 && plural(appKeys, "key"), apps.data.password && "a password"].filter(Boolean).join(" and ") || "None can sign in")}
            >
              {button("Manage", "Music apps", set("apps"))}
            </Setting>
          </Section>

          <Section title="Files">
            <Setting Icon={Copy} title="Duplicate files" state="Files with the same contents, and folders with files in common">
              {button("Find them", "Duplicate files", () => navigate(duplicatesUrl(drive)))}
            </Setting>
            <Setting
              Icon={Fingerprint}
              title="File hashes"
              state={unhashed === undefined ? undefined : unhashed > 0 ? `${plural(unhashed, "older file")} without one, so copies of ${unhashed === 1 ? "it" : "them"} can’t be found` : "Every file has one, so all copies can be found"}
            >
              {unhashed !== undefined && (unhashed > 0 || doing("hashes")) && button(doing("hashes") ? "Details" : "Hash them", "File hashes", set("hashes"))}
            </Setting>
            {(older.legacy > 0 || older.unfinished) && (
              <Setting Icon={Layers} title="Storage format" state={older.legacy > 0 ? `${plural(older.legacy, "piece")} left in the old format, which can’t start playing at once` : "Rewriting the last of the old format"}>
                {button(older.unfinished ? "Details" : "Rewrite", "Storage format", set("reformat"))}
              </Setting>
            )}
          </Section>

          <Section title="Drive">
            <Setting Icon={HardDrive} title="Name" state={drive}>
              {button("Rename", "Name", set("rename"))}
            </Setting>
            <Setting Icon={KeyRound} title="Password" state={info && (info.protected ? "Opens with the master password and its own" : "Opens with the master password alone")}>
              {info?.protected ? (
                <>
                  {button("Change", "Password", () => setOpen({ type: "password", action: "change" }))}
                  {button("Remove", "Password", () => setOpen({ type: "password", action: "remove" }))}
                </>
              ) : (
                info && button("Add", "Password", () => setOpen({ type: "password", action: "add" }))
              )}
            </Setting>
            <Setting Icon={Network} title="WebDAV access" state={info && (info.webdav ? "On: it can be mounted as a network drive" : "Off")}>
              {info && button(info.webdav ? "Change" : "Turn on", "WebDAV access", set("webdav"))}
            </Setting>
            {debug && (
              <Setting Icon={Wrench} title="Technical details" state="What the drive is made of, and what its files lack">
                {button("See them", "Technical details", () => navigate(driveDebugPath(drive)))}
              </Setting>
            )}
            <Setting Icon={Trash2} title="Delete drive" state="With everything in it">
              <Button size="sm" variant="danger" onClick={set("delete")}>
                Delete…
              </Button>
            </Setting>
          </Section>
          <p className="text-[13px] text-muted">
            The master password and how tgdrive looks are in the menu at the foot of the sidebar. What goes on in every drive is in{" "}
            <Link to="/uploads" className="underline underline-offset-2 hover:text-ink">
              Uploads
            </Link>{" "}
            and{" "}
            <Link to="/tasks" className="underline underline-offset-2 hover:text-ink">
              Tasks
            </Link>
            .
          </p>
        </Main>
      </Page>

      {open?.type === "faces" && <FacesDialog drive={drive} onClose={close} />}
      {open?.type === "content" && <ContentSearchDialog drive={drive} onClose={close} />}
      {open?.type === "feed" && feed.data && <FeedSettingsDialog drive={drive} settings={feed.data} onClose={close} />}
      {open?.type === "library" && music.data && <LibraryDialog drive={drive} settings={music.data.settings} onClose={close} />}
      {open?.type === "apps" && <MusicAppsDialog drive={drive} isProtected={info?.protected ?? true} onClose={close} />}
      {open?.type === "hashes" && <HashDialog drive={drive} onClose={close} />}
      {open?.type === "reformat" && <ReformatDialog drive={drive} onClose={close} />}
      {open?.type === "webdav" && (
        <WebDavDialog drive={drive} isProtected={info?.protected ?? true} onClose={close} onChanged={() => void refresh(["drives"])} />
      )}
      {open?.type === "rename" && (
        <RenameDriveDialog
          drive={drive}
          onClose={close}
          onRenamed={(name) => {
            uploads.renameDrive(drive, name);
            // The list shows the new name straight away; the old name's cache goes once the page has moved.
            queryClient.setQueryData<DriveInfo[]>(["drives"], (list) => list?.map((d) => (d.name === drive ? { ...d, name } : d)));
            renamedFrom.current = drive;
            navigate(settingsUrl(name), { replace: true });
            close();
          }}
        />
      )}
      {open?.type === "password" && (
        <DrivePasswordDialog
          drive={drive}
          action={open.action}
          onClose={close}
          onDone={(recoveryKey) => {
            void refresh(["drives"]);
            if (recoveryKey) setOpen({ type: "recoveryKey", recoveryKey });
            else close();
          }}
        />
      )}
      {open?.type === "recoveryKey" && (
        <RecoveryKeyDialog title={`Save the recovery key for ${drive}`} recoveryKey={open.recoveryKey} action="Done" onDone={close}>
          If you forget this drive's password, this key is the only way back into it.
        </RecoveryKeyDialog>
      )}
      {open?.type === "delete" && (
        <DeleteDriveDialog
          drive={drive}
          isProtected={info?.protected ?? true}
          onClose={close}
          onDeleted={() => {
            queryClient.removeQueries({ queryKey: ["nodes", drive] });
            forgetThumbnails(drive);
            void refresh(["drives"]);
            navigate("/");
          }}
        />
      )}
    </>
  );
}
