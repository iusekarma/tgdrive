import { useLayoutEffect, useRef, type CSSProperties } from "react";

import type { Frame } from "../sheets";

/** One frame of a video's preview sheet. A canvas the frame's own size, so it
 * scales like an image (object-fit and all). */
export function SheetFrame({ frame, className, style }: { frame: Frame; className?: string; style?: CSSProperties }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const { img, x, y, w, h } = frame;
  useLayoutEffect(() => {
    const el = canvas.current;
    if (!el) return;
    if (el.width !== w) el.width = w;
    if (el.height !== h) el.height = h;
    el.getContext("2d")?.drawImage(img, x, y, w, h, 0, 0, w, h);
  }, [img, x, y, w, h]);
  return <canvas ref={canvas} aria-hidden="true" className={className} style={style} />;
}
