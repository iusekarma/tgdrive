import {
  BookOpen,
  File as FileIcon,
  FileArchive,
  FileText,
  Film,
  Folder,
  Image as ImageIcon,
  Music,
  Wrench,
  X,
  type LucideIcon,
} from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useEffect, useState, type MouseEvent, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api, type ChunkFormats, type ChunkTotals, type Crumb, type Entry, type FileChunks, type ReformatJob } from "../api";
import { debugPath, useDebug, VISION_STATES } from "../debug";
import { useFileInfo } from "../fileinfo";
import { driveUrl, formatDateTime, formatLength, formatSize, previewKind, typeName, type PreviewKind } from "../format";
import { useSongsAmong } from "../music/files";
import { albumUrl, artistUrl, genreUrl } from "../music/links";
import { sheetsAfterRewrite } from "../sheets";
import { cachedThumbnail, hasThumbnail, loadThumbnail, useThumbnailVersion } from "../thumbs";
import { FilePeople } from "./people";
import { Button, Dialog, ICON_BUTTON, useSubmit } from "./ui";

const KIND_ICONS: Record<PreviewKind, LucideIcon> = {
  image: ImageIcon,
  video: Film,
  audio: Music,
  pdf: FileText,
  text: FileText,
  archive: FileArchive,
  comic: BookOpen,
};

/** The icon for a folder, or for a file by what the viewer would make of it. */
export function KindIcon({ entry, size, className = "" }: { entry: Entry; size: number; className?: string }) {
  if (entry.kind === "dir") return <Folder size={size} className={`fill-current text-muted ${className}`} aria-hidden="true" />;
  const kind = previewKind(entry.name, entry.size);
  const Icon = kind ? KIND_ICONS[kind] : FileIcon;
  return <Icon size={size} className={`text-muted ${className}`} aria-hidden="true" />;
}

/** The thumbnail the listing already loaded, or an icon. */
function Picture({ drive, entry }: { drive: string; entry: Entry }) {
  const wanted = hasThumbnail(entry);
  const [url, setUrl] = useState(() => (wanted ? cachedThumbnail(drive, entry.id) : null));
  const version = useThumbnailVersion(drive, entry.id);
  useEffect(() => {
    if (!wanted) return setUrl(null);
    let live = true;
    void loadThumbnail(drive, entry.id).then((u) => live && setUrl(u));
    return () => {
      live = false;
    };
  }, [drive, entry.id, entry.thumb, wanted, version]);
  return (
    <div className="flex aspect-video w-full items-center justify-center overflow-hidden rounded-xl bg-ink/5">
      {url ? <img src={url} alt="" className="h-full w-full object-contain" /> : <KindIcon entry={entry} size={44} />}
    </div>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[6rem_1fr] gap-3 py-2">
      <dt className="text-muted">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  );
}

const pieces = (n: number) => `${n.toLocaleString()} ${n === 1 ? "piece" : "pieces"}`;

/** "5 pieces: 2 current, 3 older". */
export function describeFormats(f: ChunkFormats): string {
  const older = f.legacy;
  const current = f.chunks - older;
  if (older === 0) return f.chunks === 1 ? "1 piece, current" : `${pieces(f.chunks)}, all current`;
  if (current === 0) return f.chunks === 1 ? "1 piece, older" : `${pieces(f.chunks)}, all older`;
  return `${pieces(f.chunks)}: ${current.toLocaleString()} current, ${older.toLocaleString()} older`;
}

const jobActive = (job: ReformatJob | null | undefined) => job?.state === "running" || job?.state === "waiting";

/** Starts rewriting `items` and follows the drive's rewrite while it runs, so the
 * counts shown can follow too. Their videos get previews when it's over. */
function useRewrite(drive: string, items: Entry[]) {
  const ids = items.map((e) => e.id);
  const queryClient = useQueryClient();
  const [watching, setWatching] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const key = ids.join(",");
  useEffect(() => {
    setWatching(false);
    setNote(null);
  }, [drive, key]);
  const job = useQuery({
    queryKey: ["reformat", drive],
    queryFn: () => api.reformat(drive),
    enabled: watching,
    refetchInterval: (query) => (jobActive(query.state.data?.job) ? 2000 : false),
  });
  const running = watching && jobActive(job.data?.job);
  useEffect(() => {
    if (!watching || running) return;
    void queryClient.invalidateQueries({ queryKey: ["chunks", drive] });
    void queryClient.invalidateQueries({ queryKey: ["info", drive] });   // videos got their previews from it
  }, [watching, running, drive, queryClient]);
  const { busy, error, run } = useSubmit();
  const start = () =>
    void run(async () => {
      const { added, ...status } = await api.startReformat(drive, ids);
      queryClient.setQueryData(["reformat", drive], status);
      if (added > 0) sheetsAfterRewrite(drive, items);
      setNote(added === 0 ? "Nothing here can be rewritten right now." : null);
      setWatching(true);
    });
  return { start, running, busy, error, note };
}

type Rewrite = ReturnType<typeof useRewrite>;

/** The Storage row's value, shown only while some pieces are in the older
 * format: the count of pieces in each, and Rewrite. */
function StorageValue({ f, rewrite, files }: { f: ChunkFormats; rewrite: Rewrite; files?: number }) {
  const older = f.legacy;
  const one = files === undefined;
  return (
    <>
      {older === f.chunks ? "Older format" : "Partly in the older format"}
      <span className="block text-xs text-muted">
        {describeFormats(f)}
        {!one && `, in ${files.toLocaleString()} ${files === 1 ? "file" : "files"}`}
      </span>
      {rewrite.running ? (
          <span className="mt-1.5 block text-xs text-muted">Rewriting in the background…</span>
        ) : (
          <>
            <span className="block text-xs text-muted">
              {one ? "It has" : "Older files have"} to arrive in full before {one ? "it plays" : "they play"}; rewriting
              lets {one ? "it" : "them"} stream.
            </span>
            <Button size="sm" className="mt-1.5 -ml-2.5" disabled={rewrite.busy} onClick={rewrite.start}>
              Rewrite
            </Button>
          </>
        )}
      {rewrite.note && <span className="block text-xs text-muted">{rewrite.note}</span>}
      {rewrite.error && <span className="block text-xs text-danger">{rewrite.error}</span>}
    </>
  );
}

const count = (n: number, one: string) => `${n.toLocaleString()} ${one}${n === 1 ? "" : "s"}`;

/** The Telegram row's value for one file: how many messages hold it, and
 * whether it shares one with other small files. */
function FileMessages({ f }: { f: FileChunks }) {
  if (f.waiting)
    return (
      <>
        Not sent yet
        <span className="block text-xs text-muted">Waiting on the server to go out with other small files</span>
      </>
    );
  return (
    <>
      {count(f.messages, "message")}
      {f.packed && (
        <span className="block text-xs text-muted">
          {f.shared > 0 ? `Shared with ${count(f.shared, "other file")}` : "Packed; the other files in it were deleted"}
        </span>
      )}
    </>
  );
}

/** The Telegram row's value for several items: the distinct messages they're
 * in, a pack of small files counting once. */
function TotalMessages({ t }: { t: ChunkTotals }) {
  const sent = t.files - t.waiting;
  return (
    <>
      {sent === 0 ? "Not sent yet" : count(t.messages, "message")}
      {t.packed > 0 && (
        <span className="block text-xs text-muted">
          {t.packed.toLocaleString()} of {count(sent, "file")} packed with other small files
        </span>
      )}
      {t.waiting > 0 && (
        <span className="block text-xs text-muted">{count(t.waiting, "file")} waiting on the server to be sent</span>
      )}
    </>
  );
}

/** While the file has pieces in the older format: how many Telegram messages
 * hold it, and the Storage row with a way to rewrite it. Everything new is in
 * the current format, so there's nothing to say otherwise. Only asks the
 * server's database; nothing is fetched from Telegram. */
function StorageRows({ drive, entry }: { drive: string; entry: Entry }) {
  const rewrite = useRewrite(drive, [entry]);
  const formats = useQuery({
    queryKey: ["chunks", drive, entry.id],
    queryFn: () => api.chunkFormats(drive, entry.id),
    staleTime: 0,
    refetchInterval: rewrite.running ? 2000 : false,
  });
  if (!formats.data || formats.data.legacy === 0) return null;
  return (
    <>
      <Row label="Telegram">
        <FileMessages f={formats.data} />
      </Row>
      <Row label="Storage">
        <StorageValue f={formats.data} rewrite={rewrite} />
      </Row>
    </>
  );
}

/** Whether a photo or video is indexed for searching by content, and with which model. */
function VisionRow({ drive, entry }: { drive: string; entry: Entry }) {
  const query = useQuery({
    queryKey: ["debug", drive, entry.id],
    queryFn: () => api.debugDetails(drive, entry.id),
    staleTime: 0,
  });
  const v = query.data?.vision;
  if (!v || (!v.enabled && v.state === "missing")) return null;
  return (
    <Row label="Vision">
      {VISION_STATES[v.state]}
      {v.model && (
        <span className="block text-xs text-muted">
          {v.model}
          {v.vectors > 0 && `, ${count(v.vectors, "vector")}`}
        </span>
      )}
    </Row>
  );
}

/** StorageRows for several items, folders' contents included at any depth. */
function ItemsStorageRows({ drive, entries }: { drive: string; entries: Entry[] }) {
  const ids = entries.map((e) => e.id);
  const rewrite = useRewrite(drive, entries);
  const totals = useQuery({
    queryKey: ["chunks", drive, "totals", ids.join(",")],
    queryFn: () => api.chunkTotals(drive, ids),
    enabled: ids.length > 0,
    staleTime: 0,
    refetchInterval: rewrite.running ? 2000 : false,
  });
  if (!totals.data || totals.data.legacy === 0) return null;
  return (
    <>
      <Row label="Telegram">
        <TotalMessages t={totals.data} />
      </Row>
      <Row label="Storage">
        <StorageValue f={totals.data} rewrite={rewrite} files={totals.data.files} />
      </Row>
    </>
  );
}

const bytes = (n: number) => `${n.toLocaleString()} ${n === 1 ? "byte" : "bytes"}`;
const plural = (n: number, one: string) => `${n.toLocaleString()} ${one}${n === 1 ? "" : "s"}`;

/** What the items and everything under them come to. Keyed under the listing,
 * so it refreshes whenever the listing does. */
function useTreeSize(drive: string, ids: string[], enabled = true) {
  return useQuery({
    queryKey: ["nodes", drive, "sizes", ids.join(",")],
    queryFn: () => api.treeSize(drive, ids),
    enabled: enabled && ids.length > 0,
    staleTime: 30_000,
  });
}

/** A size, with the exact byte count under it once that says more. */
function SizeValue({ size }: { size: number }) {
  return (
    <>
      {formatSize(size)}
      {size >= 1024 && <span className="block text-xs text-muted">{bytes(size)}</span>}
    </>
  );
}

/** A folder's Size and Contains rows, counting every level below it. */
function FolderRows({ drive, entry }: { drive: string; entry: Entry }) {
  const query = useTreeSize(drive, [entry.id]);
  const tree = query.data;
  const counting = <span className="text-muted">{query.isError ? "Couldn't count" : "Counting…"}</span>;
  return (
    <>
      <Row label="Size">{tree ? <SizeValue size={tree.size} /> : counting}</Row>
      <Row label="Contains">
        {/* The folder counts itself; it isn't in its own contents. */}
        {tree ? `${plural(tree.files, "file")}, ${plural(tree.folders - 1, "folder")}` : counting}
      </Row>
    </>
  );
}

/** "2024-05-01 12:30:00", camera-local, shown as is in the viewer's format. */
const takenAt = (taken: string) => formatDateTime(new Date(taken.replace(" ", "T")));

/** The folders an item is in, each a link; the browser highlights the item when it gets there.
 * `onLeave` is called as a link is followed here, not in a new tab. */
function PathLinks({ drive, path, entry, onLeave }: { drive: string; path: Crumb[]; entry: Entry; onLeave?: () => void }) {
  const all: { id: string | null; name: string }[] = [{ id: null, name: drive }, ...path];
  const leave = (e: MouseEvent) => {
    if (!e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) onLeave?.();
  };
  return (
    <>
      {all.map((c, i) => (
        <Fragment key={c.id ?? ""}>
          {i > 0 && <span className="text-muted"> › </span>}
          <Link
            to={driveUrl(drive, c.id)}
            // Further up, what to highlight is the next folder on the way to it.
            state={{ show: all[i + 1]?.id ?? entry.id }}
            onClick={leave}
            title={`Go to ${c.name}`}
            className="underline decoration-ink/25 underline-offset-2 hover:decoration-current"
          >
            {c.name}
          </Link>
        </Fragment>
      ))}
    </>
  );
}

function MusicLink({ to, onClick, children }: { to: string; onClick?: () => void; children: ReactNode }) {
  return (
    <Link to={to} onClick={onClick} className="underline decoration-ink/25 underline-offset-2 hover:decoration-current">
      {children}
    </Link>
  );
}

/** Everything known about one file or folder. Details are read from the server's
 * database; the file itself is never fetched to fill them in. */
export function EntryDetails({ drive, entry, path, onLeave }: {
  drive: string;
  entry: Entry;
  /** The folders it is in, from the top of the drive. */
  path: Crumb[];
  /** Called when a link to one of them is followed. */
  onLeave?: () => void;
}) {
  const info = useFileInfo(drive, entry).data;
  const debug = useDebug();
  const kind = entry.kind === "file" ? previewKind(entry.name, entry.size) : null;
  // In the music library, its tags link to the pages there.
  const song = useSongsAmong(drive, kind === "audio" ? [entry.id] : []).data?.get(entry.id);
  const media = kind === "image" || kind === "video" || kind === "audio";
  const shape = kind === "audio" ? info?.duration : kind === "image" ? info?.width : info?.width && info.duration;
  return (
    <div>
      <Picture drive={drive} entry={entry} />
      <h3 className="mt-4 break-words text-sm font-medium">{entry.name}</h3>
      <dl className="mt-3 divide-y divide-line border-y border-line text-[13px]">
        <Row label="Type">{entry.kind === "dir" ? "Folder" : typeName(entry.name, entry.size)}</Row>
        {entry.kind === "file" ? (
          <Row label="Size">
            <SizeValue size={entry.size} />
          </Row>
        ) : (
          <FolderRows drive={drive} entry={entry} />
        )}
        {info?.title && <Row label="Title">{info.title}</Row>}
        {info?.artist && (
          <Row label="Artist">
            {song?.artists.length
              ? song.artists.map((a, i) => (
                  <Fragment key={a.id}>
                    {i > 0 && ", "}
                    <MusicLink to={artistUrl(drive, a.id)} onClick={onLeave}>{a.name}</MusicLink>
                  </Fragment>
                ))
              : info.artist}
          </Row>
        )}
        {info?.album && <Row label="Album">{song ? <MusicLink to={albumUrl(drive, song.album_id)} onClick={onLeave}>{info.album}</MusicLink> : info.album}</Row>}
        {info?.album_artist && info.album_artist !== info.artist && (
          <Row label="Album artist">{info.album_artist}</Row>
        )}
        {info?.track && <Row label="Track">{info.track.replace("/", " of ")}</Row>}
        {info?.disc && <Row label="Disc">{info.disc.replace("/", " of ")}</Row>}
        {info?.year && <Row label="Year">{info.year}</Row>}
        {info?.genre && (
          <Row label="Genre">
            {song?.genres.length
              ? song.genres.map((g, i) => (
                  <Fragment key={g}>
                    {i > 0 && ", "}
                    <MusicLink to={genreUrl(drive, g)} onClick={onLeave}>{g}</MusicLink>
                  </Fragment>
                ))
              : info.genre}
          </Row>
        )}
        {info?.width && info.height && (
          <Row label="Dimensions">
            {info.width} × {info.height}
          </Row>
        )}
        {info?.duration !== undefined && <Row label="Length">{formatLength(info.duration)}</Row>}
        {info?.taken && <Row label="Taken">{takenAt(info.taken)}</Row>}
        {info?.camera && <Row label="Camera">{info.camera}</Row>}
        {info?.modified !== undefined && <Row label="Modified">{formatDateTime(new Date(info.modified * 1000))}</Row>}
        <Row label="Added">{formatDateTime(new Date(entry.created_at * 1000))}</Row>
        {debug && entry.kind === "file" && <StorageRows drive={drive} entry={entry} />}
        {debug && (kind === "image" || kind === "video") && <VisionRow drive={drive} entry={entry} />}
        <Row label="Location">
          <PathLinks drive={drive} path={path} entry={entry} onLeave={onLeave} />
        </Row>
      </dl>
      {(kind === "image" || kind === "video") && <FilePeople key={entry.id} drive={drive} id={entry.id} video={kind === "video"} size={entry.size} onLeave={onLeave} />}
      {media && info && !shape && (
        <p className="mt-3 text-xs text-muted">
          {kind === "audio" ? "Its length and song details" : kind === "image" ? "Its dimensions" : "Its dimensions and length"} will
          show here after it's opened once.
        </p>
      )}
      {debug && (
        <Link
          to={debugPath(drive, entry.id)}
          className="mt-3 inline-flex items-center gap-1.5 text-xs text-muted hover:text-ink"
        >
          <Wrench size={12} aria-hidden="true" />
          Technical details
        </Link>
      )}
    </div>
  );
}

/** Several items, or the folder itself when nothing is selected. */
function Summary({ drive, title, entries, note }: { drive: string; title: string; entries: Entry[]; note?: string }) {
  const files = entries.filter((e) => e.kind === "file");
  const folders = entries.length - files.length;
  // Files alone add up here; folders need the server to look inside them.
  const query = useTreeSize(
    drive,
    entries.map((e) => e.id),
    folders > 0,
  );
  const tree = query.data;
  const debug = useDebug();
  return (
    <div>
      <div className="flex aspect-video w-full items-center justify-center rounded-xl bg-ink/5">
        <Folder size={44} className="fill-current text-muted" aria-hidden="true" />
      </div>
      <h3 className="mt-4 break-words text-sm font-medium">{title}</h3>
      <dl className="mt-3 divide-y divide-line border-y border-line text-[13px]">
        <Row label="Files">{plural(files.length, "file")}</Row>
        <Row label="Folders">{plural(folders, "folder")}</Row>
        <Row label="Size">
          {folders === 0 ? (
            <SizeValue size={files.reduce((sum, e) => sum + e.size, 0)} />
          ) : tree ? (
            <>
              <SizeValue size={tree.size} />
              <span className="block text-xs text-muted">
                {plural(tree.files, "file")} and {plural(tree.folders, "folder")} in all
              </span>
            </>
          ) : (
            <span className="text-muted">{query.isError ? "Couldn't count" : "Counting…"}</span>
          )}
        </Row>
        {debug && <ItemsStorageRows drive={drive} entries={entries} />}
      </dl>
      {note && <p className="mt-3 text-xs text-muted">{note}</p>}
    </div>
  );
}

/** A column beside the listing, for wide screens. */
export function DetailsPanel({
  drive,
  chosen,
  here,
  entries,
  pathOf,
  onClose,
}: {
  drive: string;
  chosen: Entry[];
  /** The folder, or search, being shown. */
  here: string;
  entries: Entry[];
  pathOf: (entry: Entry) => Crumb[];
  onClose: () => void;
}) {
  return (
    <aside
      aria-label="Details"
      className="hidden w-80 shrink-0 overflow-y-auto border-l border-line px-5 pb-5 xl:block"
    >
      <div className="sticky top-0 z-10 -mx-5 mb-4 flex h-14 items-center justify-between border-b border-line bg-paper pl-5 pr-3">
        <h2 className="text-sm font-medium">Details</h2>
        <button type="button" onClick={onClose} aria-label="Hide details" title="Hide details" className={ICON_BUTTON}>
          <X size={16} />
        </button>
      </div>
      {chosen.length === 1 ? (
        <EntryDetails drive={drive} entry={chosen[0]} path={pathOf(chosen[0])} />
      ) : chosen.length > 1 ? (
        <Summary drive={drive} title={`${chosen.length.toLocaleString()} selected`} entries={chosen} />
      ) : (
        <Summary drive={drive} title={here} entries={entries} note="Select an item to see its details." />
      )}
    </aside>
  );
}

export function DetailsDialog({
  drive,
  entry,
  path,
  onClose,
}: {
  drive: string;
  entry: Entry;
  path: Crumb[];
  onClose: () => void;
}) {
  return (
    <Dialog title="Details" onClose={onClose}>
      <EntryDetails drive={drive} entry={entry} path={path} onLeave={onClose} />
    </Dialog>
  );
}
