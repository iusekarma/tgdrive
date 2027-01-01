import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Images, Plus } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

import { api, type PhotoAlbum } from "../api";
import { photoFolderUrl } from "../format";
import { cachedThumbnail, loadThumbnail, useThumbnailVersion } from "../thumbs";
import { MenuItem } from "./menu";
import { PicksSkeleton } from "./states";
import { arrowKeys, Button, Dialog, DialogActions, ErrorNote, useSubmit } from "./ui";

// Albums: a picture that loads once it nears the screen, and the dialogs for
// putting photos in an album and deleting one. Shared by the gallery and the
// file browser.

export const albumsKey = (drive: string) => ["nodes", drive, "albums"];
export const foldersKey = (drive: string) => ["nodes", drive, "gallery-folders"];
export const hiddenKey = (drive: string) => ["nodes", drive, "gallery-hidden"];

/** Hides a folder from the gallery (`hide`), or shows it there again. */
export function useHideFolder(drive: string) {
  const queryClient = useQueryClient();
  return async (id: string, hide: boolean) => {
    const { folders } = await queryClient.fetchQuery({ queryKey: hiddenKey(drive), queryFn: () => api.galleryHidden(drive) });
    const ids = folders.map((f) => f.id).filter((f) => f !== id);
    await api.setGalleryHidden(drive, hide ? [...ids, id] : ids);
    await queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
  };
}

/** A file's thumbnail, fetched only once it comes near the screen: a
 * gallery can hold thousands. `fallback` shows while there is none. */
export function Picture({ drive, id, className = "", fallback }: { drive: string; id: string; className?: string; fallback?: React.ReactNode }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [near, setNear] = useState(false);
  const [url, setUrl] = useState<string | null | undefined>(() => cachedThumbnail(drive, id));
  const version = useThumbnailVersion(drive, id);

  useEffect(() => {
    const el = ref.current;
    if (!el || near) return;
    const observer = new IntersectionObserver(([e]) => e.isIntersecting && setNear(true), { rootMargin: "800px" });
    observer.observe(el);
    return () => observer.disconnect();
  }, [near]);

  useEffect(() => {
    if (!near) return;
    const cached = cachedThumbnail(drive, id);
    if (cached !== undefined) return setUrl(cached);
    let live = true;
    void loadThumbnail(drive, id).then((u) => live && setUrl(u));
    return () => {
      live = false;
    };
  }, [near, drive, id, version]);

  return (
    // Undefined while it loads: a pulse; null once known to have none: the icon.
    <span ref={ref} className={`flex items-center justify-center overflow-hidden bg-ink/5 ${url === undefined ? "animate-pulse" : ""} ${className}`}>
      {url ? (
        <img src={url} alt="" className="h-full w-full object-cover" draggable={false} />
      ) : url === null ? (
        (fallback ?? <Images size={22} className="text-muted" aria-hidden="true" />)
      ) : null}
    </span>
  );
}

/** Puts photos and videos in an album, a new one or one there is. */
export function AddToAlbumDialog({
  drive,
  ids,
  onClose,
  onDone,
}: {
  drive: string;
  ids: string[];
  onClose: () => void;
  /** Says what happened, for a toast. */
  onDone: (message: string) => void;
}) {
  const queryClient = useQueryClient();
  const albums = useQuery({ queryKey: albumsKey(drive), queryFn: () => api.photoAlbums(drive) });
  const [name, setName] = useState("");
  const { busy, error, setError, run } = useSubmit();

  const said = (album: PhotoAlbum & { added: number }) => {
    const { added } = album;
    const skipped = ids.length - added;
    return (
      `${added === 0 ? "Nothing new was added" : `Added ${added.toLocaleString()}`} to ${album.name}` +
      (skipped > 0 ? ` (${skipped.toLocaleString()} already there, or not a photo or video)` : "")
    );
  };

  async function finish(album: PhotoAlbum & { added: number }) {
    await queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
    onDone(said(album));
  }

  function create(e: FormEvent) {
    e.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return setError("Enter a name for the new album.");
    void run(async () => finish(await api.createAlbum(drive, trimmed, ids)));
  }

  return (
    <Dialog title={`Add ${ids.length === 1 ? "1 item" : `${ids.length.toLocaleString()} items`} to an album`} onClose={onClose}>
      <div onKeyDown={(e) => arrowKeys(e, "list", "li button:enabled")}>
        <form onSubmit={create} className="flex gap-2">
          <input
            data-autofocus
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="New album name"
            aria-label="New album name"
            maxLength={200}
            className="h-9 min-w-0 flex-1 rounded-lg border border-line bg-paper px-3 text-sm outline-none focus:border-accent"
          />
          <Button type="submit" variant="primary" disabled={busy}>
            <Plus size={15} aria-hidden="true" />
            Create
          </Button>
        </form>
        {albums.isPending && (
          <div className="-mx-2 mt-5">
            <PicksSkeleton picture="square" />
          </div>
        )}
        {albums.data && albums.data.albums.length > 0 && (
          <>
            <p className="mb-2 mt-5 text-xs font-medium uppercase tracking-wide text-muted">Or add to</p>
            <ul className="-mx-2 max-h-80 overflow-y-auto">
              {albums.data.albums.map((album) => (
                <li key={album.id}>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void run(async () => finish(await api.addToAlbum(drive, album.id, ids)))}
                    className="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left hover:bg-ink/6 disabled:opacity-50"
                  >
                    {album.cover ? (
                      <Picture drive={drive} id={album.cover} className="h-10 w-10 shrink-0 rounded-md" />
                    ) : (
                      <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-md bg-ink/5">
                        <Images size={18} className="text-muted" aria-hidden="true" />
                      </span>
                    )}
                    <span className="min-w-0">
                      <span className="block truncate text-sm">{album.name}</span>
                      <span className="block text-xs text-muted">{countText(album.count)}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
      <div className="mt-4">
        <ErrorNote>{error ?? (albums.error ? albums.error.message : null)}</ErrorNote>
      </div>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
      </DialogActions>
    </Dialog>
  );
}

export function DeleteAlbumDialog({ album, onClose, onConfirm }: { album: PhotoAlbum; onClose: () => void; onConfirm: () => Promise<void> }) {
  const { busy, error, run } = useSubmit();
  return (
    <Dialog title={`Delete ${album.name}?`} onClose={onClose}>
      <p className="text-sm text-muted">
        The album goes. Its {countText(album.count)} stay in the drive, where they are now.
      </p>
      <div className="mt-4">
        <ErrorNote>{error}</ErrorNote>
      </div>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="danger" disabled={busy} onClick={() => void run(onConfirm)}>
          {busy ? "Deleting…" : "Delete album"}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

/** "1 photo or video", "12 photos and videos". */
export const countText = (n: number) => (n === 1 ? "1 photo or video" : `${n.toLocaleString()} photos and videos`);

/** "View in Gallery", once the server says the folder has photos or videos in it, at any depth. Asks as the menu opens. */
export function PhotosMenuItem({ drive, folder, close }: { drive: string; folder: string; close: () => void }) {
  const navigate = useNavigate();
  const found = useQuery({ queryKey: foldersKey(drive), queryFn: () => api.galleryFolders(drive) });
  if (!found.data?.folders.some((f) => f.id === folder || f.path.some((c) => c.id === folder))) return null;
  return (
    <MenuItem onSelect={() => (close(), navigate(photoFolderUrl(drive, folder)))}>
      <Images size={16} />
      View in Gallery
    </MenuItem>
  );
}
