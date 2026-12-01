import { Disc3, Music, User } from "lucide-react";
import { useEffect, useState } from "react";

import { cachedThumbnail, loadThumbnail, useThumbnailVersion } from "../thumbs";

/** A tile scrolled straight past doesn't ask for its cover. */
const DELAY = 100;

/**
 * A song's, album's or artist's cover: the thumbnail of the song `id`, fetched
 * once it has been in view for a moment. An icon when there is none.
 */
export function Cover({
  drive,
  id,
  kind = "album",
  className = "",
  rounded = "rounded-lg",
}: {
  drive: string;
  /** A song with a thumbnail, or null for none. */
  id: string | null;
  kind?: "album" | "song" | "artist";
  className?: string;
  rounded?: string;
}) {
  const [url, setUrl] = useState<string | null | undefined>(() => (id ? cachedThumbnail(drive, id) : null));
  const version = useThumbnailVersion(drive, id ?? "");
  useEffect(() => {
    if (!id) return setUrl(null);
    const cached = cachedThumbnail(drive, id);
    if (cached !== undefined) return setUrl(cached);
    setUrl(undefined);
    let live = true;
    const timer = setTimeout(() => void loadThumbnail(drive, id).then((u) => live && setUrl(u)), DELAY);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [drive, id, version]);
  const Icon = kind === "artist" ? User : kind === "song" ? Music : Disc3;
  return (
    <span className={`relative flex shrink-0 items-center justify-center overflow-hidden bg-ink/6 ${rounded} ${className}`}>
      {url ? (
        <img src={url} alt="" className="h-full w-full object-cover" draggable={false} />
      ) : (
        <Icon className="h-2/5 w-2/5 text-muted/70" strokeWidth={1.5} aria-hidden="true" />
      )}
    </span>
  );
}
