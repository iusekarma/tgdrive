import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, EyeOff, Folder, FolderInput, Images, Pencil, Plus, Trash2, type LucideIcon } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";

import { api, type Crumb, type GalleryFolder, type HiddenFolder, type PhotoAlbum } from "../api";
import { albumUrl, driveUrl, photoFolderUrl } from "../format";
import { useSavedFlag } from "../saved";
import { compareNames } from "../sorting";
import { albumsKey, countText, DeleteAlbumDialog, foldersKey, hiddenKey, Picture, useHideFolder } from "./albums";
import { FeedMenuItem } from "./feed";
import { NameDialog } from "./fileDialogs";
import { NoMatch } from "./finds";
import { Bar, Tabs, useFolderWay, useShowHidden } from "./galleryBars";
import { useUndo } from "./maybeFaces";
import { Menu, MenuDivider, MenuHeading, MenuItem } from "./menu";
import { PageHeader } from "./pageBars";
import { useListSearch } from "./search";
import { Dock, Notice, Page } from "./shell";
import { CardsSkeleton, Empty } from "./states";
import { Button, ErrorNote } from "./ui";
import { order, ViewControls } from "./viewControls";

// Gallery's folders and albums: the card both have, what can be done with one, and their pages.

/** Columns at least so wide, but no wider than leaves room for so many in a row (on phones). */
export const columnsOf = ([px, row]: [number, number], gap: string) => ({
  gridTemplateColumns: `repeat(auto-fill, minmax(min(${px}px, calc((100% - ${row - 1} * ${gap}) / ${row})), 1fr))`,
});
/** For folders and albums. */
export const CARDS = columnsOf([180, 2], "1rem");
const GRID = "mt-5 grid gap-x-4 gap-y-6";

/** A folder or an album: its picture (`Icon` without one), name, a line about it, and a menu. */
function PlaceCard({ drive, to, cover, Icon, name, line, title, hidden = false, menu }: {
  drive: string;
  to: string;
  cover: string | null;
  Icon: LucideIcon;
  name: string;
  line: string;
  /** Of the line, where it is cut short. */
  title?: string;
  hidden?: boolean;
  menu: (close: () => void) => ReactNode;
}) {
  return (
    <li className="min-w-0">
      <Link to={to} aria-label={name} className="group block rounded-xl outline-none focus-visible:ring-2 focus-visible:ring-accent">
        {cover ? (
          <Picture drive={drive} id={cover} className={`aspect-square w-full rounded-xl transition group-hover:brightness-95 ${hidden ? "opacity-50" : ""}`} />
        ) : (
          <span className={`flex aspect-square w-full items-center justify-center rounded-xl bg-ink/5 ${hidden ? "opacity-50" : ""}`}>
            <Icon size={32} className="text-muted" aria-hidden="true" />
          </span>
        )}
      </Link>
      <div className="mt-2 flex items-start gap-1">
        <Link to={to} tabIndex={-1} className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5 text-sm font-medium">
            <span className="truncate">{name}</span>
            {hidden && <EyeOff size={13} className="shrink-0 text-muted" aria-label="Hidden from Gallery" />}
          </span>
          <span className="block truncate text-xs text-muted" title={title}>
            {line}
          </span>
        </Link>
        <Menu label={`Actions for ${name}`} title="Actions" buttonClass="-mr-1 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-muted transition-colors hover:bg-ink/6 hover:text-ink">
          {menu}
        </Menu>
      </div>
    </li>
  );
}

// --- the folders ---------------------------------------------------------------

/** One hidden itself may have no photos right in it, so neither a count nor a cover. */
type Place = GalleryFolder | (HiddenFolder & { hidden: true; cover?: undefined; count?: undefined });

export function FolderCard({ drive, folder, to = photoFolderUrl(drive, folder.id), menu }: {
  drive: string;
  folder: Place;
  to?: string;
  menu: (close: () => void) => ReactNode;
}) {
  const where = folder.path.map((c) => c.name).join(" › ");
  return (
    <PlaceCard
      drive={drive}
      to={to}
      cover={folder.cover ?? null}
      Icon={Folder}
      name={folder.name}
      line={[where, folder.count !== undefined && countText(folder.count)].filter(Boolean).join(" · ") || drive}
      title={[drive, ...folder.path.map((c) => c.name)].join(" › ")}
      hidden={folder.hidden}
      menu={menu}
    />
  );
}

/** What can be done with a folder, as the menu of its card, and the dialog this may open (`over`).
 * `said` is told what was done, and how to take it back. */
export function useFolderMenu(drive: string, said: (text: string, undo: () => Promise<void>) => void, onError: (message: string) => void) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const hidden = useQuery({ queryKey: hiddenKey(drive), queryFn: () => api.galleryHidden(drive) });
  const hideFolder = useHideFolder(drive);
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["nodes", drive] });
  const ids = new Set(hidden.data?.folders.map((f) => f.id));

  async function act(what: () => Promise<void>) {
    try {
      await what();
    } catch (e) {
      onError(e instanceof Error ? e.message : "Couldn’t change that.");
    }
  }
  const hide = (f: { id: string; name: string }, on: boolean) =>
    act(async () => {
      await hideFolder(f.id, on);
      said(on ? `${f.name} is hidden from Gallery` : `${f.name} shows in Gallery again`, () => hideFolder(f.id, !on));
    });
  const trash = (f: { id: string; name: string }) =>
    act(async () => {
      await api.trashMany(drive, [f.id]);
      await refresh();
      said(`Moved ${f.name} to the trash`, async () => {
        await api.restore(drive, [f.id]);
        await refresh();
      });
    });

  const menu = (f: { id: string; name: string; path: Crumb[] }) => (close: () => void) => {
    // Hidden with one it is in, it can't be shown on its own.
    const hiddenWith = f.path.findLast((c) => ids.has(c.id));
    const top = f.id === "root";
    return (
      <>
        <MenuItem onSelect={() => (close(), navigate(driveUrl(drive, top ? null : f.id)))}>
          <FolderInput size={16} />
          Open in Files
        </MenuItem>
        {!top && (
          <>
            <FeedMenuItem drive={drive} folder={f.id} close={close} />
            <MenuItem onSelect={() => (close(), setRenaming(f))}>
              <Pencil size={16} />
              Rename…
            </MenuItem>
            {hiddenWith && !ids.has(f.id) ? (
              <MenuHeading>Hidden from Gallery with {hiddenWith.name}</MenuHeading>
            ) : hidden.isSuccess && (
              <MenuItem onSelect={() => (close(), void hide(f, !ids.has(f.id)))}>
                {ids.has(f.id) ? <Eye size={16} /> : <EyeOff size={16} />}
                {ids.has(f.id) ? "Show in Gallery" : "Hide from Gallery"}
              </MenuItem>
            )}
            <MenuDivider />
            <MenuItem danger onSelect={() => (close(), void trash(f))}>
              <Trash2 size={16} />
              Move to trash
            </MenuItem>
          </>
        )}
      </>
    );
  };
  const over = renaming && (
    <NameDialog
      title={`Rename ${renaming.name}`}
      label="New name"
      initial={renaming.name}
      action="Rename"
      busyAction="Renaming…"
      onClose={() => setRenaming(null)}
      onSubmit={async (name) => {
        await api.rename(drive, renaming.id, name);
        await refresh();
        setRenaming(null);
      }}
    />
  );
  return { menu, over };
}

/** Folders by newest file (newest first, as the server sends them) or by name (A to Z), either
 * way round, and the control to choose; both remembered in this browser. */
export function useFolderOrder(folders: GalleryFolder[] | undefined) {
  const [byName, setByName] = useSavedFlag("tgdrive.photoFoldersByName");
  const [reversed, setReversed] = useSavedFlag("tgdrive.photoFoldersReversed");
  const list = useMemo(() => {
    let list = folders ?? [];
    if (byName) {
      const where = (f: GalleryFolder) => f.path.map((c) => c.name).join("/");
      list = [...list].sort((a, b) => compareNames(a.name, b.name) || compareNames(where(a), where(b)));
    }
    return reversed ? [...list].reverse() : list;
  }, [folders, byName, reversed]);
  const control = order({
    value: byName ? "name" : "newest",
    options: [["newest", "Newest photo"], ["name", "Name"]],
    onChange: (v) => setByName(v === "name"),
    // Newest first and A to Z are each sort's usual way round.
    way: {
      desc: byName ? reversed : !reversed,
      labels: byName ? ["A to Z", "Z to A"] : ["Oldest first", "Newest first"],
      onChange: (desc) => setReversed(byName ? desc : !desc),
    },
  });
  return { list, control };
}

/** Every folder with photos or videos, or those in one folder (`within`); the hidden ones apart, if asked for. */
export function FoldersView({ drive, within }: { drive: string; within: string | null }) {
  const way = useFolderWay(drive, within);
  const folders = useQuery({ queryKey: within ? [...foldersKey(drive), null, within] : foldersKey(drive), queryFn: () => api.galleryFolders(drive, null, within) });
  const hidden = useQuery({ queryKey: hiddenKey(drive), queryFn: () => api.galleryHidden(drive) });
  const { list, control } = useFolderOrder(folders.data?.folders);
  const { showHidden, setShowHidden, hiddenControl } = useShowHidden();
  const [notice, setNotice] = useState<string | null>(null);
  const undo = useUndo();
  const actions = useFolderMenu(drive, (text, back) => (setNotice(null), undo.said(text, back)), setNotice);
  const search = useListSearch("Search folders");

  const matches = (f: Place) => !search.q || search.matches(f.name, ...f.path.map((c) => c.name));
  const hiddenIds = new Set(hidden.data?.folders.map((f) => f.id));
  // In a folder that is hidden itself, all are: there they are only marked.
  const allHidden = way.path.some((c) => hiddenIds.has(c.id));
  const shown = list.filter((f) => (allHidden || !f.hidden) && matches(f));
  // Those with no photos right in them aren't among the folders, but are hidden all the same.
  const listed = new Set(list.map((f) => f.id));
  const bare: Place[] = (hidden.data?.folders ?? [])
    .filter((f) => !listed.has(f.id) && (!within || f.path.some((c) => c.id === within)))
    .map((f) => ({ ...f, hidden: true }));
  const everyHidden: Place[] = allHidden ? [] : [...list.filter((f) => f.hidden), ...bare];
  const hiddenOnes = everyHidden.filter(matches);
  const none = shown.length === 0 && !(showHidden && hiddenOnes.length > 0);

  // Come from Settings to see the hidden ones: they are below every folder shown.
  const { hash } = useLocation();
  const toHidden = hash === "#hidden-folders" && showHidden && folders.isSuccess && hidden.isSuccess;
  useEffect(() => {
    if (toHidden) document.getElementById("hidden-folders")?.scrollIntoView({ block: "start" });
  }, [toHidden]);

  const cards = (folders: Place[]) => (
    <ul className={GRID} style={CARDS}>
      {folders.map((f) => (
        <FolderCard key={f.id} drive={drive} folder={f} menu={actions.menu(f)} />
      ))}
    </ul>
  );
  const showThem = hiddenOnes.length > 0 && (
    <Button size="sm" onClick={() => setShowHidden(true)}>
      Show {hiddenOnes.length.toLocaleString()} hidden
    </Button>
  );

  return (
    <>
      <Page>
        <Bar drive={drive} steps={[...way.steps, { name: "Folders" }]} covered={search.covered}>
          {search.box}
        </Bar>
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <PageHeader title={within ? way.name : "Gallery"}>
            <span className="truncate">
              {folders.isPending ? "Loading…" : `${shown.length.toLocaleString()} ${shown.length === 1 ? "folder" : "folders"} ${search.q ? `matching “${search.q}”` : "with photos or videos"}`}
            </span>
          </PageHeader>
          <Tabs drive={drive} folder={within} here="folders">
            <ViewControls controls={[hiddenControl(everyHidden.length), list.length > 1 && control]} />
          </Tabs>
          <ErrorNote>{(folders.error ?? hidden.error)?.message}</ErrorNote>
          {folders.isPending && <CardsSkeleton columns={CARDS} />}
          {folders.isSuccess && none && (
            search.q && (list.length > 0 || everyHidden.length > 0) ? (
              <NoMatch drive={drive} q={search.q} fuzzy={search.fuzzy} where="the folder’s name, or in that of one it is in">
                {showThem}
              </NoMatch>
            ) : (
              <Empty title={hiddenOnes.length > 0 ? "Every folder here is hidden" : within ? "No folders here" : "No photos or videos yet"} Icon={Folder}>
                {hiddenOnes.length > 0
                  ? <span className="mt-4 block">{showThem}</span>
                  : within ? `No folder in ${way.name} has photos or videos.` : "Folders with photos or videos in them show up here."}
              </Empty>
            )
          )}
          {shown.length > 0 && cards(shown)}

          {showHidden && hiddenOnes.length > 0 && (
            <section className="mt-12" aria-labelledby="hidden-folders">
              <h2 id="hidden-folders" className="scroll-mt-32 text-sm font-semibold">
                Hidden from Gallery
              </h2>
              <p className="mt-1 max-w-prose text-pretty text-sm text-muted">
                What is in these folders, and in the folders inside them, stays out of Gallery. It still shows in albums it
                was added to.
              </p>
              {cards(hiddenOnes)}
            </section>
          )}
        </main>
        <Dock>
          {notice && (
            <Notice onDismiss={() => setNotice(null)}>{notice}</Notice>
          )}
          {undo.toast}
        </Dock>
      </Page>
      {actions.over}
    </>
  );
}

// --- the albums ----------------------------------------------------------------

/** The drive's albums, or those with something from one folder (`within`). */
export function AlbumsView({ drive, within }: { drive: string; within: string | null }) {
  const way = useFolderWay(drive, within);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const albums = useQuery({ queryKey: within ? [...albumsKey(drive), "within", within] : albumsKey(drive), queryFn: () => api.photoAlbums(drive, within) });
  const search = useListSearch("Search albums");
  /** One to rename or delete; "new" for one to make. */
  const [open, setOpen] = useState<"new" | { what: "rename" | "delete"; album: PhotoAlbum } | null>(null);
  const all: PhotoAlbum[] = albums.data?.albums ?? [];
  const list = search.q ? all.filter((a) => search.matches(a.name)) : all;
  const refresh = () => queryClient.invalidateQueries({ queryKey: albumsKey(drive) });

  return (
    <>
      <Page>
        <Bar drive={drive} steps={[...way.steps, { name: "Albums" }]} covered={search.covered}>
          {search.box}
        </Bar>
        <main className="px-4 pb-32 pt-6 @3xl:px-8">
          <PageHeader
            title={within ? way.name : "Gallery"}
            actions={
              !within && (
                <Button size="sm" onClick={() => setOpen("new")}>
                  <Plus size={14} aria-hidden="true" />
                  New album
                </Button>
              )
            }
          >
            <span className="truncate">
              {albums.isPending ? "Loading…" : `${list.length.toLocaleString()} ${list.length === 1 ? "album" : "albums"}${search.q ? ` matching “${search.q}”` : within ? " with some of its photos or videos" : ""}`}
            </span>
          </PageHeader>
          <Tabs drive={drive} folder={within} here="albums" />
          <ErrorNote>{albums.error ? albums.error.message : null}</ErrorNote>
          {albums.isPending && <CardsSkeleton columns={CARDS} count={4} />}
          {albums.isSuccess && list.length === 0 && (
            search.q && all.length > 0 ? (
              <NoMatch drive={drive} q={search.q} fuzzy={search.fuzzy} where="the album’s name" />
            ) : within ? (
              <Empty title="No albums here" Icon={Images}>
                Albums with photos or videos from {way.name} show up here. Select some in Gallery, then choose Add to album.
              </Empty>
            ) : (
              <Empty title="No albums yet" Icon={Images}>
                Make one here, or select photos and videos in Gallery or in a folder and choose Add to album.
              </Empty>
            )
          )}
          <ul className={GRID} style={CARDS}>
            {list.map((album) => (
              <PlaceCard
                key={album.id}
                drive={drive}
                to={albumUrl(drive, album.id, within)}
                cover={album.cover}
                Icon={Images}
                name={album.name}
                line={countText(album.count)}
                menu={(close) => (
                  <>
                    <MenuItem onSelect={() => (close(), setOpen({ what: "rename", album }))}>
                      <Pencil size={16} />
                      Rename…
                    </MenuItem>
                    <MenuDivider />
                    <MenuItem danger onSelect={() => (close(), setOpen({ what: "delete", album }))}>
                      <Trash2 size={16} />
                      Delete…
                    </MenuItem>
                  </>
                )}
              />
            ))}
          </ul>
        </main>
      </Page>
      {open === "new" && (
        <NameDialog
          title="New album"
          label="Album name"
          action="Create album"
          busyAction="Creating…"
          onClose={() => setOpen(null)}
          onSubmit={async (name) => {
            const album = await api.createAlbum(drive, name);
            await refresh();
            navigate(albumUrl(drive, album.id));
          }}
        />
      )}
      {open !== null && open !== "new" && open.what === "rename" && (
        <NameDialog
          title={`Rename ${open.album.name}`}
          label="Album name"
          initial={open.album.name}
          action="Rename"
          busyAction="Renaming…"
          onClose={() => setOpen(null)}
          onSubmit={async (name) => {
            await api.updateAlbum(drive, open.album.id, { name });
            await refresh();
            setOpen(null);
          }}
        />
      )}
      {open !== null && open !== "new" && open.what === "delete" && (
        <DeleteAlbumDialog
          album={open.album}
          onClose={() => setOpen(null)}
          onConfirm={async () => {
            await api.deleteAlbum(drive, open.album.id);
            await refresh();
            setOpen(null);
          }}
        />
      )}
    </>
  );
}
