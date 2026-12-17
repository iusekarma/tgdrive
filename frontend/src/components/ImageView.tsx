import { FlipHorizontal2, FlipVertical2, RotateCcw, RotateCw, Undo2, ZoomIn, ZoomOut } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type PointerEvent, type SyntheticEvent } from "react";

import { fade } from "./idle";

/** How the picture is shown; nothing here touches the file. `zoom` is relative to fitting the box. */
type View = { zoom: number; x: number; y: number; turns: number; flipX: boolean; flipY: boolean };
type Size = { w: number; h: number };

const FIT: View = { zoom: 1, x: 0, y: 0, turns: 0, flipX: false, flipY: false };
const STEP = 1.25;
const DOUBLE_TAP_MS = 300;
const TAP_SLOP = 8;

const BUTTON =
  "inline-flex rounded-md p-1.5 text-white/80 outline-none hover:bg-white/15 hover:text-white focus-visible:ring-2 focus-visible:ring-[var(--accent)] disabled:opacity-35 disabled:hover:bg-transparent";

const typing = (target: EventTarget | null) =>
  target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLMediaElement;

/**
 * An image that can be zoomed (wheel, pinch, double-click, keys), dragged about when zoomed,
 * and turned or mirrored for viewing. Keyed by file by its parent, so each starts fitted.
 */
export function ImageView({
  src,
  alt,
  idle = false,
  onLoad,
  onError,
}: {
  src: string;
  alt: string;
  /** Fades the toolbar with the viewer's other controls. */
  idle?: boolean;
  onLoad?: (e: SyntheticEvent<HTMLImageElement>) => void;
  onError?: () => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [boxSize, setBoxSize] = useState<Size | null>(null);
  const [natural, setNatural] = useState<Size | null>(null);
  const [view, setView] = useState<View>(FIT);
  // Buttons and keys glide; a hand on the picture moves it directly.
  const [glide, setGlide] = useState(false);
  const viewRef = useRef(view);
  viewRef.current = view;

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const measure = () => setBoxSize({ w: el.clientWidth, h: el.clientHeight });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const sideways = view.turns % 2 !== 0;
  // As object-contain would: the whole picture in the box, small ones scaled up.
  const fit =
    natural && boxSize && natural.w > 0 && natural.h > 0
      ? Math.min(boxSize.w / (sideways ? natural.h : natural.w), boxSize.h / (sideways ? natural.w : natural.h))
      : 1;
  /** The zoom at which one image pixel is one screen pixel. */
  const actual = 1 / fit;
  const minZoom = Math.min(1, actual);
  const maxZoom = Math.max(8, actual * 4);
  const geometry = useRef({ fit, minZoom, maxZoom, natural, boxSize, sideways });
  geometry.current = { fit, minZoom, maxZoom, natural, boxSize, sideways };

  /** Keeps the picture from being dragged off: it may move only as far as it overflows the box. */
  function clamp(v: View): View {
    const g = geometry.current;
    if (!g.natural || !g.boxSize) return v;
    const w = (g.sideways ? g.natural.h : g.natural.w) * g.fit * v.zoom;
    const h = (g.sideways ? g.natural.w : g.natural.h) * g.fit * v.zoom;
    const mx = Math.max(0, (w - g.boxSize.w) / 2);
    const my = Math.max(0, (h - g.boxSize.h) / 2);
    return { ...v, x: Math.min(mx, Math.max(-mx, v.x)), y: Math.min(my, Math.max(-my, v.y)) };
  }

  /** Zooms to `zoom`, keeping the point (px, py), from the box's centre, where it is on screen. */
  function zoomTo(zoom: number, px = 0, py = 0, smooth = true) {
    const g = geometry.current;
    setGlide(smooth);
    setView((v) => {
      const z = Math.min(g.maxZoom, Math.max(g.minZoom, zoom));
      const k = z / v.zoom;
      return clamp({ ...v, zoom: z, x: px - (px - v.x) * k, y: py - (py - v.y) * k });
    });
  }
  const zoomBy = (factor: number, px?: number, py?: number, smooth = true) =>
    zoomTo(viewRef.current.zoom * factor, px, py, smooth);

  function turn(dir: 1 | -1) {
    setGlide(true);
    // Fitted afresh: a turned picture has a fit of its own.
    setView((v) => ({ ...v, turns: v.turns + dir, zoom: 1, x: 0, y: 0 }));
  }
  function flip(axis: "x" | "y") {
    setGlide(true);
    setView((v) => (axis === "x" ? { ...v, flipX: !v.flipX } : { ...v, flipY: !v.flipY }));
  }
  function reset() {
    setGlide(true);
    setView((v) => ({ ...FIT, turns: Math.round(v.turns / 4) * 4 }));
  }

  /** Where an event is, from the box's centre. */
  function fromCentre(clientX: number, clientY: number) {
    const r = box.current!.getBoundingClientRect();
    return [clientX - r.left - r.width / 2, clientY - r.top - r.height / 2] as const;
  }

  /** Fitted: to one-to-one (or twice the fit, for a picture smaller than the box). Zoomed: back to fit. */
  function toggleZoom(clientX: number, clientY: number) {
    const v = viewRef.current;
    if (v.zoom > 1.01) return zoomTo(1);
    const target = actual > 1.2 ? actual : 2.5;
    const [px, py] = fromCentre(clientX, clientY);
    zoomTo(target, px, py);
  }

  // The wheel zooms (a trackpad pinch arrives as a wheel with ctrl held). Passive listeners can't
  // stop the page, hence by hand.
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const scale = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1;
      const delta = Math.max(-200, Math.min(200, e.deltaY * scale));
      const [px, py] = fromCentre(e.clientX, e.clientY);
      zoomBy(Math.exp(-delta * (e.ctrlKey ? 0.01 : 0.002)), px, py, false);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  // --- dragging and pinching -------------------------------------------------------

  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const gesture = useRef<{
    moved: boolean;
    pinch: { dist: number; zoom: number; mid: { x: number; y: number } } | null;
    started: { x: number; y: number };
  }>(
    { moved: false, pinch: null, started: { x: 0, y: 0 } },
  );
  const lastTap = useRef<{ t: number; x: number; y: number } | null>(null);
  const [dragging, setDragging] = useState(false);

  const zoomed = view.zoom > minZoom + 0.001 && view.zoom > 1.001;

  function onPointerDown(e: PointerEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    e.currentTarget.setPointerCapture(e.pointerId);
    if (pointers.current.size === 1) {
      gesture.current = { moved: false, pinch: null, started: { x: e.clientX, y: e.clientY } };
    } else if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()];
      gesture.current.pinch = {
        dist: Math.hypot(a.x - b.x, a.y - b.y) || 1,
        zoom: viewRef.current.zoom,
        mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
      };
      gesture.current.moved = true;
    }
    // Zoomed in, a drag moves the picture rather than stepping to the next file.
    if (zoomed || pointers.current.size > 1) e.stopPropagation();
    setDragging(zoomed || pointers.current.size > 1);
  }

  function onPointerMove(e: PointerEvent<HTMLDivElement>) {
    const last = pointers.current.get(e.pointerId);
    if (!last) return;
    const now = { x: e.clientX, y: e.clientY };
    pointers.current.set(e.pointerId, now);
    const g = gesture.current;
    if (Math.hypot(now.x - g.started.x, now.y - g.started.y) > TAP_SLOP) g.moved = true;

    if (g.pinch && pointers.current.size >= 2) {
      const pinch = g.pinch;
      const [a, b] = [...pointers.current.values()];
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      const [px, py] = fromCentre(mid.x, mid.y);
      const dx = mid.x - pinch.mid.x;
      const dy = mid.y - pinch.mid.y;
      pinch.mid = mid;
      const { minZoom: lo, maxZoom: hi } = geometry.current;
      const z = Math.min(hi, Math.max(lo, (pinch.zoom * Math.hypot(a.x - b.x, a.y - b.y)) / pinch.dist));
      // Moves with the fingers' midpoint, and zooms about it.
      setGlide(false);
      setView((v) => {
        const k = z / v.zoom;
        const x = v.x + dx;
        const y = v.y + dy;
        return clamp({ ...v, zoom: z, x: px - (px - x) * k, y: py - (py - y) * k });
      });
      return;
    }
    if (pointers.current.size === 1 && zoomed) {
      setGlide(false);
      setView((v) => clamp({ ...v, x: v.x + now.x - last.x, y: v.y + now.y - last.y }));
    }
  }

  function onPointerUp(e: PointerEvent<HTMLDivElement>) {
    if (!pointers.current.has(e.pointerId)) return;
    pointers.current.delete(e.pointerId);
    const g = gesture.current;
    // A pinch or a pan isn't a swipe to the next file.
    if (g.pinch || zoomed) e.stopPropagation();
    if (pointers.current.size < 2) g.pinch = null;
    if (pointers.current.size > 0) return;
    setDragging(false);
    if (g.moved || e.type === "pointercancel") return;
    // Two taps close together: zoom in there, or back out.
    const t = performance.now();
    const prev = lastTap.current;
    if (prev && t - prev.t < DOUBLE_TAP_MS && Math.hypot(e.clientX - prev.x, e.clientY - prev.y) < 30) {
      lastTap.current = null;
      toggleZoom(e.clientX, e.clientY);
    } else {
      lastTap.current = { t, x: e.clientX, y: e.clientY };
    }
  }

  // --- keys ----------------------------------------------------------------------

  const keys = useRef<(e: KeyboardEvent) => void>(() => {});
  keys.current = (e: KeyboardEvent) => {
    if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target)) return;
    if (e.key === "+" || e.key === "=") zoomBy(STEP);
    else if (e.key === "-" || e.key === "_") zoomBy(1 / STEP);
    else if (e.key === "0") reset();
    else if (e.key === "1") zoomTo(actual);
    else if (e.key === "r") turn(1);
    else if (e.key === "R") turn(-1);
    else if (e.key === "h") flip("x");
    else if (e.key === "v") flip("y");
    else return;
    e.preventDefault();
  };
  useEffect(() => {
    const listener = (e: KeyboardEvent) => keys.current(e);
    document.addEventListener("keydown", listener);
    return () => document.removeEventListener("keydown", listener);
  }, []);

  // --- drawing ---------------------------------------------------------------------

  const changed = view.zoom !== 1 || view.turns % 4 !== 0 || view.flipX || view.flipY;
  const percent = Math.round(fit * view.zoom * 100);
  const w = natural ? natural.w * fit : undefined;
  const h = natural ? natural.h * fit : undefined;
  // Mirrored before turning, so a flip is always across the screen as seen.
  const transform =
    `translate(-50%, -50%) translate(${view.x}px, ${view.y}px) ` +
    `scale(${view.flipX ? -view.zoom : view.zoom}, ${view.flipY ? -view.zoom : view.zoom}) rotate(${view.turns * 90}deg)`;

  return (
    <div className="relative h-full w-full">
      <div
        ref={box}
        className={`absolute inset-0 touch-none select-none overflow-hidden ${
          zoomed ? (dragging ? "cursor-grabbing" : "cursor-grab") : "cursor-zoom-in"
        }`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
      >
        <img
          src={src}
          alt={alt}
          draggable={false}
          onLoad={(e) => {
            const img = e.currentTarget;
            setNatural({ w: img.naturalWidth, h: img.naturalHeight });
            onLoad?.(e);
          }}
          onError={onError}
          style={{ width: w, height: h, transform, visibility: natural ? undefined : "hidden" }}
          className={`absolute left-1/2 top-1/2 max-w-none origin-center ${glide ? "transition-transform duration-200 ease-out" : ""}`}
        />
      </div>

      <div
        data-control
        role="toolbar"
        aria-label="Image view"
        onPointerDown={(e) => e.stopPropagation()}
        onPointerUp={(e) => e.stopPropagation()}
        className={`absolute bottom-4 left-1/2 z-10 flex -translate-x-1/2 items-center gap-0.5 rounded-xl border border-white/10 bg-black/65 p-1 text-white shadow-lg backdrop-blur ${fade(idle)}`}
      >
        <button type="button" onClick={() => zoomBy(1 / STEP)} disabled={view.zoom <= minZoom + 0.001} aria-label="Zoom out" title="Zoom out (−)" className={BUTTON}>
          <ZoomOut size={18} />
        </button>
        <button
          type="button"
          onClick={() => (Math.abs(view.zoom - actual) < 0.01 ? zoomTo(1) : zoomTo(actual))}
          aria-label={`Zoom ${percent}%`}
          title={Math.abs(view.zoom - actual) < 0.01 ? "Fit to window" : "Actual size (1)"}
          className={`${BUTTON} w-14 justify-center text-xs tabular-nums`}
        >
          {percent}%
        </button>
        <button type="button" onClick={() => zoomBy(STEP)} disabled={view.zoom >= maxZoom - 0.001} aria-label="Zoom in" title="Zoom in (+)" className={BUTTON}>
          <ZoomIn size={18} />
        </button>
        <span className="mx-1 h-5 w-px bg-white/15" aria-hidden />
        <button type="button" onClick={() => turn(-1)} aria-label="Rotate left" title="Rotate left (Shift+R)" className={BUTTON}>
          <RotateCcw size={18} />
        </button>
        <button type="button" onClick={() => turn(1)} aria-label="Rotate right" title="Rotate right (r)" className={BUTTON}>
          <RotateCw size={18} />
        </button>
        <button type="button" onClick={() => flip("x")} aria-pressed={view.flipX} aria-label="Flip horizontally" title="Flip horizontally (h)" className={`${BUTTON} ${view.flipX ? "bg-white/15 text-white" : ""}`}>
          <FlipHorizontal2 size={18} />
        </button>
        <button type="button" onClick={() => flip("y")} aria-pressed={view.flipY} aria-label="Flip vertically" title="Flip vertically (v)" className={`${BUTTON} ${view.flipY ? "bg-white/15 text-white" : ""}`}>
          <FlipVertical2 size={18} />
        </button>
        <span className="mx-1 h-5 w-px bg-white/15" aria-hidden />
        <button type="button" onClick={reset} disabled={!changed} aria-label="Reset view" title="Reset view (0)" className={BUTTON}>
          <Undo2 size={18} />
        </button>
      </div>
    </div>
  );
}
