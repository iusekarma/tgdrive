import type { Song } from "../api";
import { driveUrl } from "../format";

/** A song's artists as the library split them, "A, B"; the tag as written when none. */
export const artistNames = (song: Pick<Song, "artist" | "artists">) =>
  song.artists.length ? song.artists.map((a) => a.name).join(", ") : song.artist;

/** The music pages of a drive: /d/<drive>/music[/<view>[/<id>]]. */
export type MusicView = "songs" | "albums" | "artists" | "genres" | "playlists" | "favourites" | "queues" | "history" | "stats";
export const musicUrl = (drive: string, view?: MusicView, q?: string) =>
  `${driveUrl(drive)}/music${view ? `/${view}` : ""}${q ? `?${new URLSearchParams({ q })}` : ""}`;
export const albumUrl = (drive: string, id: string) => `${driveUrl(drive)}/music/albums/${encodeURIComponent(id)}`;
export const artistUrl = (drive: string, id: string) => `${driveUrl(drive)}/music/artists/${encodeURIComponent(id)}`;
export const genreUrl = (drive: string, name: string) => `${driveUrl(drive)}/music/genres/${encodeURIComponent(name)}`;
export const playlistUrl = (drive: string, id: string) => `${driveUrl(drive)}/music/playlists/${encodeURIComponent(id)}`;
export const queueUrl = (drive: string, id: string) => `${driveUrl(drive)}/music/queues/${encodeURIComponent(id)}`;
export const yearUrl = (drive: string, year: number) => `${driveUrl(drive)}/music/year/${year}`;
export const mixUrl = (drive: string, id: string) => `${driveUrl(drive)}/music/mixes/${encodeURIComponent(id)}`;
