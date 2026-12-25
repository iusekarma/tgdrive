import { useQuery } from "@tanstack/react-query";

import { api, type Song } from "../api";
import { MenuDivider } from "../components/menu";
import { GoItems, QueueItems } from "./SongList";

// Songs met outside the music pages: in Files, and in a file's details.

/** Which of these files are songs in the drive's music library. Kept with what the
 * music pages show, so it is refreshed as tags are read. */
export const songsAmongQuery = (drive: string, ids: string[]) => {
  const sorted = [...ids].sort();
  return {
    queryKey: ["music", drive, "among", sorted],
    queryFn: async () => new Map((await api.songsAmong(drive, sorted)).songs.map((s): [string, Song] => [s.id, s])),
  };
};

export const useSongsAmong = (drive: string, ids: string[]) => useQuery({ ...songsAmongQuery(drive, ids), enabled: ids.length > 0 });

/** In a file's menu, when it is a song in the library: queue it, and go to its album and artists. */
export function SongFileItems({ drive, id, close }: { drive: string; id: string; close: () => void }) {
  const song = useSongsAmong(drive, [id]).data?.get(id);
  if (!song) return null;
  return (
    <>
      <QueueItems drive={drive} song={song} close={close} />
      <GoItems drive={drive} song={song} close={close} />
      <MenuDivider />
    </>
  );
}
