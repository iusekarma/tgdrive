import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Heart, ListPlus, Plus, Star } from "lucide-react";
import { useEffect, useState, useSyncExternalStore } from "react";

import { api, type StarTargets } from "../api";
import { PicksSkeleton } from "../components/states";
import { arrowKeys, Button, Dialog, DialogActions, ErrorNote, Field, ICON_BUTTON, useSubmit } from "../components/ui";
import { Cover } from "./Cover";
import { plural } from "./pieces";

// Favourites, ratings and adding to playlists: the marks you put on songs,
// albums and artists.

export type Target = { kind: "song" | "album" | "artist"; id: string };

const targets = ({ kind, id }: Target): StarTargets => ({ [`${kind}s`]: [id] });

/** Everything about the drive's music that shows stars, ratings or playlists, fetched again. */
export function useRefreshMarks(drive: string) {
  const queryClient = useQueryClient();
  return () => void queryClient.invalidateQueries({ queryKey: ["music", drive], predicate: (q) => q.queryKey[2] !== "overview" });
}

// Stars changed in this tab, by drive, kind and id. Songs in the queue are
// copies taken when they were queued, so without this the player bar, the
// queue and a song list would each show their own idea of a favourite.
const changedStars = new Map<string, boolean>();
const starListeners = new Set<() => void>();
const starKey = (drive: string, { kind, id }: Target) => `${drive}\n${kind}\n${id}`;

function setChangedStar(k: string, on: boolean) {
  changedStars.set(k, on);
  for (const l of starListeners) l();
}

/** Whether it's a favourite: `starred` as the server last said, unless changed in this tab since. */
export function useStarred(drive: string, target: Target, starred: boolean): boolean {
  const k = starKey(drive, target);
  const changed = useSyncExternalStore(
    (l) => {
      starListeners.add(l);
      return () => starListeners.delete(l);
    },
    () => changedStars.get(k),
  );
  return changed ?? starred;
}

/** A small filled heart beside a favourite song; nothing otherwise. */
export function FavouriteMark({ drive, id, starred }: { drive: string; id: string; starred: boolean }) {
  return useStarred(drive, { kind: "song", id }, starred) ? (
    <Heart size={13} className="shrink-0 fill-current text-accent" aria-label="Favourite" />
  ) : null;
}

/** Stars or unstars at once, and puts it right if the server says no. */
export function useStar(drive: string, target: Target, starred: boolean) {
  const k = starKey(drive, target);
  const on = useStarred(drive, target, starred);
  const refresh = useRefreshMarks(drive);
  const toggle = () => {
    const next = !on;
    setChangedStar(k, next);
    void (next ? api.star(drive, targets(target)) : api.unstar(drive, targets(target))).then(refresh, () => setChangedStar(k, !next));
  };
  return [on, toggle] as const;
}

/** A heart: whether it's a favourite, and the button to change that. */
export function StarButton({ drive, target, starred, label, className = ICON_BUTTON, size = 17 }: {
  drive: string;
  target: Target;
  starred: boolean;
  label: string;
  className?: string;
  size?: number;
}) {
  const [on, toggle] = useStar(drive, target, starred);
  const text = on ? `Remove ${label} from favourites` : `Add ${label} to favourites`;
  return (
    <button type="button" onClick={toggle} aria-pressed={on} aria-label={text} title={text} className={`${className} ${on ? "!text-accent" : ""}`}>
      <Heart size={size} className={on ? "fill-current" : ""} aria-hidden="true" />
    </button>
  );
}

/** Five stars; choosing the one already set takes the rating away. */
export function Rating({ drive, id, rating, label }: { drive: string; id: string; rating: number | null; label: string }) {
  const [value, setValue] = useState(rating ?? 0);
  const [hover, setHover] = useState(0);
  useEffect(() => setValue(rating ?? 0), [rating]);
  const refresh = useRefreshMarks(drive);
  const set = (n: number) => {
    const next = n === value ? 0 : n;
    const before = value;
    setValue(next);
    void api.rate(drive, id, next).then(refresh, () => setValue(before));
  };
  const shown = hover || value;
  return (
    <div role="radiogroup" aria-label={`Rating of ${label}`} className="flex items-center" onMouseLeave={() => setHover(0)}>
      {[1, 2, 3, 4, 5].map((n) => (
        <button
          key={n}
          type="button"
          role="radio"
          aria-checked={value === n}
          aria-label={plural(n, "star")}
          title={value === n ? "Remove the rating" : plural(n, "star")}
          onClick={() => set(n)}
          onMouseEnter={() => setHover(n)}
          className="p-0.5 text-muted hover:text-ink"
        >
          <Star size={15} className={n <= shown ? "fill-accent text-accent" : ""} aria-hidden="true" />
        </button>
      ))}
    </div>
  );
}

/** Picks a playlist to add `songs` to, or makes a new one with them. */
export function AddToPlaylistDialog({ drive, songs, onClose }: { drive: string; songs: string[]; onClose: () => void }) {
  const lists = useQuery({ queryKey: ["music", drive, "playlists"], queryFn: () => api.playlists(drive) });
  const [name, setName] = useState("");
  const [done, setDone] = useState<string | null>(null);
  const { busy, error, run } = useSubmit();
  const refresh = useRefreshMarks(drive);
  const what = songs.length === 1 ? "the song" : plural(songs.length, "song");
  // A smart playlist's songs come from its rules.
  const manual = lists.data?.playlists.filter((p) => p.kind !== "smart") ?? [];

  const add = (id: string, title: string) =>
    void run(async () => {
      await api.addToPlaylist(drive, id, songs);
      refresh();
      setDone(`Added ${what} to ${title}.`);
      window.setTimeout(onClose, 700);
    });
  const create = () =>
    void run(async () => {
      const p = await api.createPlaylist(drive, name.trim(), songs);
      refresh();
      setDone(`Made ${p.name} with ${what}.`);
      window.setTimeout(onClose, 700);
    });

  return (
    <Dialog title={songs.length === 1 ? "Add to playlist" : `Add ${plural(songs.length, "song")} to a playlist`} onClose={onClose}>
      {done ? (
        <p role="status" className="py-2 text-sm">{done}</p>
      ) : (
        <>
          <div onKeyDown={(e) => arrowKeys(e, "list", "li button:enabled")}>
            <form
              className="flex items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (name.trim()) create();
              }}
            >
              <div className="min-w-0 flex-1">
                <Field label="New playlist" placeholder="Name" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoFocus />
              </div>
              <Button type="submit" variant="primary" disabled={busy || !name.trim()}>
                <Plus size={15} aria-hidden="true" />
                Make
              </Button>
            </form>
            {lists.isPending && (
              <div className="-mx-2 mt-5">
                <PicksSkeleton picture="square" />
              </div>
            )}
            {manual.length > 0 && (
              <ul className="-mx-2 mt-5 max-h-80 overflow-y-auto">
                {manual.map((p) => (
                  <li key={p.id}>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => add(p.id, p.name)}
                      className="flex w-full items-center gap-3 rounded-lg px-2 py-1.5 text-left hover:bg-ink/5 disabled:opacity-50"
                    >
                      <Cover drive={drive} id={p.covers[0] ?? null} kind="album" className="h-10 w-10" rounded="rounded-md" />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm">{p.name}</span>
                        <span className="block text-xs text-muted">{plural(p.songs, "song")}</span>
                      </span>
                      <ListPlus size={16} className="shrink-0 text-muted" aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="mt-3">
            <ErrorNote>{error ?? lists.error?.message}</ErrorNote>
          </div>
          <DialogActions>
            <Button onClick={onClose}>Cancel</Button>
          </DialogActions>
        </>
      )}
    </Dialog>
  );
}
