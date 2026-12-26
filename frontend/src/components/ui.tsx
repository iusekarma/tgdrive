import { Grid2x2, Grid3x3, LayoutGrid, List, RectangleHorizontal, Square, X, type LucideIcon } from "lucide-react";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type RefObject,
} from "react";

type Variant = "primary" | "quiet" | "danger";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-ink text-paper hover:bg-ink/85",
  quiet: "border border-line bg-surface text-ink hover:border-ink/25 hover:bg-ink/4",
  danger: "bg-danger text-danger-ink hover:brightness-110",
};

const SIZES = { md: "h-9 gap-2 px-3.5 text-sm", sm: "h-8 gap-1.5 px-2.5 text-[13px]" } as const;

export function Button({
  variant = "quiet",
  size = "md",
  className = "",
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: keyof typeof SIZES }) {
  return (
    <button
      type="button"
      data-variant={variant}
      {...rest}
      className={`inline-flex shrink-0 items-center justify-center whitespace-nowrap rounded-lg font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${SIZES[size]} ${VARIANTS[variant]} ${className}`}
    />
  );
}

/** Something on or off, changed at once. */
export function Switch({ on, label, disabled, onChange }: { on: boolean; label: string; disabled?: boolean; onChange: (on: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!on)}
      className={`inline-flex h-6 w-10 shrink-0 items-center rounded-full border p-0.5 transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${on ? "border-accent bg-accent" : "border-line bg-ink/15"}`}
    >
      <span className={`h-[18px] w-[18px] rounded-full bg-white shadow-sm transition-transform ${on ? "translate-x-4" : ""}`} />
    </button>
  );
}

export const ICON_BUTTON = 
  "inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted transition-colors hover:bg-ink/6 hover:text-ink";

export function Field({
  label,
  hint,
  ...rest
}: InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: string }) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      <input
        id={id}
        {...rest}
        // React focuses on mount, before Dialog opens; Dialog looks for this to focus it again.
        data-autofocus={rest.autoFocus || undefined}
        className="h-10 w-full rounded-lg border border-line bg-paper px-3 text-base text-ink placeholder:text-muted hover:border-ink/25 focus:border-accent sm:text-sm"
      />
      {hint && <p className="text-sm text-muted">{hint}</p>}
    </div>
  );
}

export function ErrorNote({ children }: { children: ReactNode }) {
  if (!children) return null;
  return (
    <p role="alert" className="rounded-lg border border-danger/40 bg-danger/10 px-3 py-2 text-sm text-danger">
      {children}
    </p>
  );
}

const FOCUSABLE = "a[href], button:enabled, input:enabled:not([type=file]), select:enabled, textarea:enabled, summary";

/**
 * Where a dialog's focus starts: what asks for it (`data-autofocus`, or the
 * first control inside that), else the first action that destroys nothing
 * (Cancel, so a stray Enter is harmless), else the first control there is.
 */
function startIn(dialog: HTMLElement): HTMLElement | null {
  const asked = dialog.querySelector<HTMLElement>("[data-autofocus]:not(:disabled)");
  const item = asked?.querySelector<HTMLElement>("li button:enabled");   // a list: its first item
  if (item) return item;
  if (asked) return asked.matches(`${FOCUSABLE}, [tabindex]`) ? asked : asked.querySelector<HTMLElement>(FOCUSABLE);
  const actions = [...dialog.querySelectorAll<HTMLElement>("[data-actions] :is(a[href], button:enabled)")];
  return (
    actions.find((el) => el.dataset.variant !== "danger") ??
    dialog.querySelector<HTMLElement>(`[data-body] :is(${FOCUSABLE})`)
  );
}

/**
 * Arrow keys, Home and End among the controls matching `selector` in the element
 * this handles keys for: left and right in a row, up and down in a list. From a
 * text field above a list, down goes into the list.
 */
export function arrowKeys(e: ReactKeyboardEvent<HTMLElement>, along: "row" | "list", selector = "a[href], button:enabled") {
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
  const all = [...e.currentTarget.querySelectorAll<HTMLElement>(selector)];
  const at = all.indexOf(e.target as HTMLElement);
  const [back, on] = along === "row" ? ["ArrowLeft", "ArrowRight"] : ["ArrowUp", "ArrowDown"];
  let to: number;
  if (e.key === on) to = at + 1;
  else if (at < 0) return;
  else if (e.key === back) to = at - 1;
  else if (e.key === "Home") to = 0;
  else if (e.key === "End") to = all.length - 1;
  else return;
  e.preventDefault();
  all[Math.min(Math.max(to, 0), all.length - 1)]?.focus();
}

/** In a list of folders to step through: once the next folder's list is `ready`, its first
 * item (or, with none, the list) takes the focus the last one's had, unless that has gone elsewhere. */
export function useListFocus(list: RefObject<HTMLElement | null>, at: string | null, ready: boolean) {
  useEffect(() => {
    const now = document.activeElement;
    if (ready && (now === document.body || now === list.current)) {
      (list.current?.querySelector<HTMLElement>("li button") ?? list.current)?.focus();
    }
  }, [list, at, ready]);
}

export function Dialog({
  title,
  onClose,
  wide = false,
  children,
}: {
  title: string;
  onClose: () => void;
  wide?: boolean;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  /** What last had the focus in here, and whether it was disabled since (while its action ran). */
  const last = useRef<HTMLElement | null>(null);
  const wasDisabled = useRef(false);
  /** Set once a key or the mouse is used: until then, what loads late may still take the focus. */
  const used = useRef(false);

  useEffect(() => {
    const el = ref.current;
    const opener = document.activeElement;
    // showModal() focuses the first focusable element, the close button; the effect below does better.
    if (el && !el.open) el.showModal();
    return () => {
      el?.close();
      if (document.activeElement === document.body && opener instanceof HTMLElement && opener.isConnected) {
        opener.focus({ preventScroll: true });
      }
    };
  }, []);

  // After every render, as what a dialog shows can load, or change under the focus.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const now = document.activeElement;
    const had = last.current;
    if (had?.matches(":disabled")) wasDisabled.current = true;
    const lost = !el.contains(now) || now === el;
    if (lost && had?.isConnected && wasDisabled.current && !had.matches(":disabled")) had.focus();
    else if ((lost && !had?.isConnected) || (now === closeButton.current && !used.current)) startIn(el)?.focus();
  });
  return (
    <dialog
      ref={ref}
      onFocus={(e) => {
        last.current = e.target;
        wasDisabled.current = false;
      }}
      onKeyDownCapture={() => {
        used.current = true;
      }}
      onMouseDownCapture={() => {
        used.current = true;
      }}
      onCancel={(e) => {
        e.preventDefault();
        e.stopPropagation();   // React would tell a dialog this one was opened from too
        onClose();
      }}
      onMouseDown={(e) => {
        if (e.target === ref.current) onClose();
      }}
      className={`m-auto w-[calc(100%-2rem)] rounded-2xl border border-line bg-surface p-0 text-ink shadow-2xl shadow-black/30 backdrop:bg-black/55 ${wide ? "max-w-5xl" : "max-w-md"}`}
    >
      <div className="sticky top-0 z-10 flex items-start justify-between gap-4 bg-surface px-5 pb-3 pt-4">
        <h2 className="min-w-0 break-words text-base font-semibold leading-8">{title}</h2>
        <button ref={closeButton} type="button" onClick={onClose} aria-label="Close" title="Close (Esc)" className={`${ICON_BUTTON} -mr-1.5`}>
          <X size={18} />
        </button>
      </div>
      <div data-body className="px-5 pb-5">
        {children}
      </div>
    </dialog>
  );
}

/** A dialog's buttons, at its foot. The left and right arrows move between them. */
export function DialogActions({ children }: { children: ReactNode }) {
  return (
    <div data-actions onKeyDown={(e) => arrowKeys(e, "row")} className="mt-6 flex flex-wrap justify-end gap-2">
      {children}
    </div>
  );
}

export type View = "list" | "grid";

/** A list-or-grid choice, remembered in this browser under `key`. */
export function useSavedView(key: string, initial: View = "list"): [View, (view: View) => void] {
  const [view, setView] = useState<View>(() => {
    try {
      const saved = localStorage.getItem(key);
      return saved === "grid" || saved === "list" ? saved : initial;
    } catch {
      return initial;
    }
  });
  function change(next: View) {
    setView(next);
    try {
      localStorage.setItem(key, next);
    } catch {
      /* private mode: the choice just isn't remembered */
    }
  }
  return [view, change];
}

export function ViewToggle({
  view,
  onChange,
}: {
  view: View;
  onChange: (view: View) => void;
}) {
  return (
    <Segmented
      label="View"
      value={view}
      onChange={onChange}
      options={[
        { value: "list", label: "List view", Icon: List },
        { value: "grid", label: "Grid view", Icon: LayoutGrid },
      ]}
    />
  );
}

export type TileSize = "small" | "medium" | "large" | "xlarge";
const TILE_SIZES: TileSize[] = ["small", "medium", "large", "xlarge"];

/** How big the grid's tiles are, remembered in this browser under `key`. */
export function useSavedTileSize(key: string): [TileSize, (size: TileSize) => void] {
  const [size, setSize] = useState<TileSize>(() => {
    try {
      const saved = localStorage.getItem(key) as TileSize | null;
      return saved && TILE_SIZES.includes(saved) ? saved : "large";
    } catch {
      return "large";
    }
  });
  function change(next: TileSize) {
    setSize(next);
    try {
      localStorage.setItem(key, next);
    } catch {
      /* private mode: the choice just isn't remembered */
    }
  }
  return [size, change];
}

export function TileSizeToggle({ size, onChange }: { size: TileSize; onChange: (size: TileSize) => void }) {
  return (
    <Segmented
      label="Tile size"
      value={size}
      onChange={onChange}
      options={[
        { value: "small", label: "Small tiles", Icon: Grid3x3 },
        { value: "medium", label: "Medium tiles", Icon: Grid2x2 },
        { value: "large", label: "Large tiles", Icon: Square },
        { value: "xlarge", label: "Extra large tiles", Icon: RectangleHorizontal },
      ]}
    />
  );
}

/** A few choices side by side, one of them on. With an icon, the label is its tooltip. */
export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  className = "",
}: {
  label: string;
  value: T;
  options: { value: T; label: string; Icon?: LucideIcon }[];
  onChange: (value: T) => void;
  className?: string;
}) {
  return (
    <div role="group" aria-label={label} className={`flex shrink-0 rounded-lg border border-line p-[3px] ${className}`}>
      {options.map(({ value: v, label: text, Icon }) => (
        <button
          key={v}
          type="button"
          aria-pressed={value === v}
          aria-label={Icon ? text : undefined}
          title={Icon ? text : undefined}
          onClick={() => onChange(v)}
          className={`inline-flex h-6 flex-1 items-center justify-center whitespace-nowrap rounded-[5px] text-[13px] transition-colors ${Icon ? "min-w-7 px-1" : "px-2.5"} ${value === v ? "bg-ink/10 text-ink" : "text-muted hover:text-ink"}`}
        >
          {Icon ? <Icon size={15} aria-hidden="true" /> : text}
        </button>
      ))}
    </div>
  );
}

/** Tracks one in-flight action: disables the form and surfaces its error. */
export function useSubmit() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, setError, run };
}

/** Whether Shift is held down, for actions that change while it is (delete
 * for good instead of to the trash). Forgotten when the window loses focus,
 * which would miss the key going up. */
export function useShiftHeld() {
  const [held, setHeld] = useState(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => setHeld(e.shiftKey);
    const onMouse = (e: MouseEvent) => setHeld(e.shiftKey);
    const off = () => setHeld(false);
    window.addEventListener("keydown", onKey);
    window.addEventListener("keyup", onKey);
    window.addEventListener("mousemove", onMouse);
    window.addEventListener("blur", off);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("keyup", onKey);
      window.removeEventListener("mousemove", onMouse);
      window.removeEventListener("blur", off);
    };
  }, []);
  return held;
}
