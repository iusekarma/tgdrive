import { useEffect, useState, type RefObject } from "react";

import { api } from "./api";
import { Kept, LIMITS } from "./kept";
import { slot } from "./slots";

/** Object URLs of face pictures, by the URL they came from. A larger picture has a URL of its own. */
export const faces = new Kept<string>(LIMITS.faces, (src) => URL.revokeObjectURL(src));
const pending = new Map<string, Promise<string | null>>();

/** Resolves to an object URL, or null if there is no picture (or none could be had: asked again next time). */
function loadFace(url: string): Promise<string | null> {
  const here = faces.get(url);
  if (here) return Promise.resolve(here);
  let job = pending.get(url);
  if (!job) {
    const keep = faces.keeper(url);
    job = slot("show", async () => {
      const res = await fetch(url);
      if (!res.ok) return null;
      const blob = await res.blob();
      const src = URL.createObjectURL(blob);
      if (keep(src, blob.size)) return src;
      URL.revokeObjectURL(src);
      return null;
    })
      .catch(() => null)
      .finally(() => pending.delete(url));
    pending.set(url, job);
  }
  return job;
}

/** A face's picture, fetched once `ref` comes near the screen: undefined until it is here, null if there is none. */
export function useFacePicture(ref: RefObject<HTMLElement | null>, drive: string, id: string | null, sharp: boolean): string | null | undefined {
  const url = id && api.facePictureUrl(drive, id, sharp);
  const [near, setNear] = useState(false);
  const [shown, setShown] = useState<{ id: string; src: string | null } | null>(() => {
    const src = url ? faces.get(url) : undefined;
    return id && src ? { id, src } : null;
  });

  useEffect(() => {
    const el = ref.current;
    if (!el || near) return;
    const observer = new IntersectionObserver((seen) => seen.some((s) => s.isIntersecting) && setNear(true), { rootMargin: "800px" });
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref, near]);

  useEffect(() => (url ? faces.hold(url) : undefined), [url]);
  useEffect(() => {
    if (!id || !url || (!near && !faces.has(url))) return;
    let live = true;
    void loadFace(url).then((src) => live && setShown({ id, src }));
    return () => {
      live = false;
    };
  }, [near, id, url]);

  if (!id) return null;
  // The small picture stays while the sharper one of the same face is on its way.
  return shown?.id === id ? shown.src : undefined;
}
