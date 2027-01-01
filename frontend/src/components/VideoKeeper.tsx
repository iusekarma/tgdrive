import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { createPortal } from "react-dom";

import { api } from "../api";
import { bringBack, closeReturned, pauseAway, stopVideo, usePlayingVideo, useReturnedVideo } from "../videoHost";
import { VideoPreview, Viewer } from "./viewer";

/** Draws the drive's video being played, wherever its element is (see videoHost.ts),
 * and the viewer it comes back to from picture in picture. */
export default function VideoKeeper() {
  return (
    <>
      <Playing />
      <Returned />
    </>
  );
}

function Playing() {
  const playing = usePlayingVideo();
  const { data, isFetching } = useQuery({ queryKey: ["drives"], queryFn: api.drives });
  const drive = playing?.drive;
  // A locked drive's video stops, as its pages do.
  useEffect(() => {
    if (drive && data && !isFetching && !data.some((d) => d.name === drive && d.unlocked)) stopVideo();
  }, [drive, data, isFetching]);
  useEffect(() => {
    const onPlay = (e: Event) => pauseAway(e.target);
    document.addEventListener("play", onPlay, true);
    return () => {
      document.removeEventListener("play", onPlay, true);
      // The vault was locked.
      stopVideo();
    };
  }, []);
  if (!playing) return null;
  return createPortal(
    <VideoPreview
      key={playing.id}
      drive={playing.drive}
      entry={playing.entry}
      url={playing.url}
      from={playing.from}
      subtitles={playing.subtitles}
      onRestart={bringBack}
    />,
    playing.host,
    String(playing.id),
  );
}

function Returned() {
  const returned = useReturnedVideo();
  if (!returned) return null;
  // Without Star and Trash: those are the page's it was opened from, which may be gone.
  return (
    <Viewer
      key={returned.entry.id}
      drive={returned.drive}
      entries={returned.entries}
      nearby={returned.nearby}
      start={returned.entry}
      pathOf={returned.pathOf}
      onClose={closeReturned}
    />
  );
}
