import { useQuery } from "@tanstack/react-query";
import { Images, Search, ScanSearch } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { api, type LibraryFinds } from "../api";
import { albumUrl as photoAlbumUrl, driveUrl, personUrl, photosUrl } from "../format";
import { Cover } from "../music/Cover";
import { albumUrl, artistUrl, musicUrl } from "../music/links";
import { plural } from "../music/pieces";
import { SongList } from "../music/SongList";
import { countText, Picture } from "./albums";
import { useContentSearch } from "./ContentSearch";
import { foundBy, personCount, PersonPicture } from "./people";
import { Empty } from "./states";
import { ICON_BUTTON } from "./ui";

/** How many of each kind show at first, and once all are asked for. */
const FEW = 4;
const ALL = 200;

/** What a search of the whole drive finds besides files and folders. Under
 * "nodes", so that whatever refreshes the results refreshes these. */
const useLibrarySearch = (drive: string, q: string, fuzzy: boolean, limit: number, enabled = true) =>
  useQuery({
    queryKey: ["nodes", drive, "search-library", q, fuzzy, limit],
    queryFn: () => api.searchLibrary(drive, q, fuzzy, limit),
    enabled,
    placeholderData: (before, query) => (query?.queryKey[1] === drive ? before : undefined),
  });

export function useFinds(drive: string, q: string, fuzzy: boolean, enabled: boolean) {
  const { data, error, isPending, isPlaceholderData } = useLibrarySearch(drive, q, fuzzy, FEW, enabled);
  const t = data?.totals;
  return {
    finds: enabled ? data : undefined,
    error: enabled ? error : null,
    stale: enabled && (isPending || isPlaceholderData),
    any: enabled && !!t && t.people + t.photo_albums + t.artists + t.albums + t.songs > 0,
  };
}

function Group({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section>
      <div className="mb-1 flex h-7 items-center justify-between gap-3">
        <h2 className="text-[13px] font-semibold text-muted">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

const ACTION = "shrink-0 text-[13px] text-accent underline underline-offset-2";

/** `wide`: one to a line on a phone, for those that say more. */
const Row = ({ wide = false, children }: { wide?: boolean; children: ReactNode }) => (
  <ul className={`-mx-2 grid gap-x-2 @4xl:grid-cols-4 ${wide ? "@md:grid-cols-2" : "grid-cols-2"}`}>{children}</ul>
);

function Hit({ to, picture, name, about }: { to: string; picture: ReactNode; name: string; about: string }) {
  return (
    <li className="min-w-0">
      <Link to={to} title={name} className="flex h-14 items-center gap-3 rounded-lg px-2 hover:bg-ink/4">
        {picture}
        <span className="min-w-0">
          <span className="block truncate text-sm font-medium">{name}</span>
          <span className="block truncate text-xs text-muted">{about}</span>
        </span>
      </Link>
    </li>
  );
}

const Sign = ({ children }: { children: ReactNode }) => (
  <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-md bg-ink/6 text-muted">{children}</span>
);

/** People, photo albums, artists, albums and songs that a search of the whole
 * drive found, each kind on its own, and the way to the same search in Gallery. */
export function Finds({ drive, q, fuzzy, finds }: { drive: string; q: string; fuzzy: boolean; finds: LibraryFinds }) {
  const vision = useContentSearch(drive);
  /** People and photo albums have no search of their own to go to, so all of them show here. */
  const [whole, setWhole] = useState<{ people?: boolean; photo_albums?: boolean }>({});
  useEffect(() => setWhole({}), [q, fuzzy]);
  const all = useLibrarySearch(drive, q, fuzzy, ALL, !!(whole.people || whole.photo_albums)).data;
  const { totals } = finds;
  const people = (whole.people && all?.people) || finds.people;
  const photoAlbums = (whole.photo_albums && all?.photo_albums) || finds.photo_albums;

  const more = (kind: "people" | "photo_albums") =>
    totals[kind] > FEW && (
      <button type="button" aria-expanded={!!whole[kind]} onClick={() => setWhole((w) => ({ ...w, [kind]: !w[kind] }))} className={ACTION}>
        {whole[kind] ? "Show fewer" : `Show all ${totals[kind].toLocaleString()}`}
      </button>
    );
  const inMusic = (total: number, shown: number) =>
    total > shown && (
      <Link to={musicUrl(drive, undefined, q)} className={ACTION}>
        Show all {total.toLocaleString()} in Music
      </Link>
    );

  return (
    <div className="mt-5 space-y-5">
      {people.length > 0 && (
        <Group title="People" action={more("people")}>
          <Row>
            {people.map((p) => (
              <Hit key={p.id} to={personUrl(drive, p.id)} name={p.name ?? ""} about={[...foundBy(p, q), personCount(p)].join(" · ")} picture={<PersonPicture drive={drive} person={p} className="h-10 w-10" />} />
            ))}
          </Row>
        </Group>
      )}
      {(finds.photos || vision.ready) && (
        <Group title="Gallery">
          <Row wide>
            {finds.photos && (
              <Hit
                to={`${photosUrl(drive)}?${new URLSearchParams({ q })}`}
                name="Search in Gallery"
                about="By name, folder or person"
                picture={<Sign><Images size={18} aria-hidden="true" /></Sign>}
              />
            )}
            {vision.ready && (
              <Hit
                to={`${photosUrl(drive)}?${new URLSearchParams({ q, by: "content" })}`}
                name={`Looks like “${q}”`}
                about="Search by what is in them"
                picture={<Sign><ScanSearch size={18} aria-hidden="true" /></Sign>}
              />
            )}
          </Row>
        </Group>
      )}
      {photoAlbums.length > 0 && (
        <Group title="Photo albums" action={more("photo_albums")}>
          <Row>
            {photoAlbums.map((a) => (
              <Hit
                key={a.id}
                to={photoAlbumUrl(drive, a.id)}
                name={a.name}
                about={countText(a.count)}
                picture={a.cover ? <Picture drive={drive} id={a.cover} className="h-10 w-10 shrink-0 rounded-md" /> : <Sign><Images size={18} aria-hidden="true" /></Sign>}
              />
            ))}
          </Row>
        </Group>
      )}
      {finds.artists.length > 0 && (
        <Group title="Artists" action={inMusic(totals.artists, finds.artists.length)}>
          <Row>
            {finds.artists.map((a) => (
              <Hit key={a.id} to={artistUrl(drive, a.id)} name={a.name} about={plural(a.songs, "song")} picture={<Cover drive={drive} id={a.cover} kind="artist" className="h-10 w-10" rounded="rounded-full" />} />
            ))}
          </Row>
        </Group>
      )}
      {finds.albums.length > 0 && (
        <Group title="Albums" action={inMusic(totals.albums, finds.albums.length)}>
          <Row>
            {finds.albums.map((a) => (
              <Hit key={a.id} to={albumUrl(drive, a.id)} name={a.name} about={a.artist || plural(a.songs, "song")} picture={<Cover drive={drive} id={a.cover} className="h-10 w-10" rounded="rounded-md" />} />
            ))}
          </Row>
        </Group>
      )}
      {finds.songs.length > 0 && (
        <Group title="Songs" action={inMusic(totals.songs, finds.songs.length)}>
          <SongList drive={drive} songs={finds.songs} source={`search “${q}”`} />
        </Group>
      )}
    </div>
  );
}

/** The same search in all of the drive, from a page that searches only its own things. */
export function SearchAll({ drive, q }: { drive: string; q: string }) {
  return (
    <Link
      to={`${driveUrl(drive)}?${new URLSearchParams({ q })}`}
      className="inline-flex h-7 max-w-52 shrink-0 items-center gap-1.5 rounded-lg bg-ink/6 px-2.5 text-[13px] text-ink transition-colors hover:bg-ink/10"
    >
      <Search size={14} className="shrink-0" aria-hidden="true" />
      <span className="truncate">Search whole drive</span>
    </Link>
  );
}

/** For the top bar of a page of a drive without a search box: to that of the whole drive. */
export function SearchDrive({ drive }: { drive: string }) {
  return (
    <Link to={driveUrl(drive)} state={{ search: true }} aria-label={`Search ${drive}`} title={`Search ${drive}`} className={ICON_BUTTON}>
      <Search size={17} aria-hidden="true" />
    </Link>
  );
}

/** None of a page's cards go by what was typed. `children`: what else there is to say. */
export function NoMatch({ drive, q, fuzzy, where, children }: { drive: string; q: string; fuzzy: boolean; where: string; children?: ReactNode }) {
  return (
    <Empty title={`Nothing matches “${q}”`} Icon={Search}>
      Every word has to {fuzzy ? "be close to one" : "be"} in {where}.
      {!fuzzy && " “Similar names” in the search box also finds those spelled a little differently."}
      <span className="mt-4 flex flex-wrap justify-center gap-2">
        {children}
        <SearchAll drive={drive} q={q} />
      </span>
    </Empty>
  );
}
