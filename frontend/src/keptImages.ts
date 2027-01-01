import { Kept, LIMITS } from "./kept";

/** Larger images aren't kept: a few would push out all the others. */
const IMAGE_MAX = 16 * 1024 * 1024;

/** Full images looked at lately, in the viewer or the feed, by URL. A file's contents never change, so neither do these. */
export const images = new Kept<Blob>(LIMITS.images);

/** Call as a fetch starts; what it returns keeps the image once it is in. */
export function imageKeeper(url: string): (blob: Blob) => void {
  const keep = images.keeper(url);
  return (blob) => {
    if (blob.size <= IMAGE_MAX) keep(blob, blob.size);
  };
}
