import { useQuery } from "@tanstack/react-query";
import { Menu as MenuIcon, X } from "lucide-react";
import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { Link, Outlet, useLocation, useNavigationType } from "react-router-dom";

import { api } from "../api";
import { PlayerBar } from "../music/PlayerBar";
import { stopRunsOutside } from "../runs";
import { useSavedFlag } from "../saved";
import { MasterPasswordDialog } from "./driveDialogs";
import Sidebar from "./Sidebar";
import SnapshotBanner from "./SnapshotBanner";
import { Button, ICON_BUTTON } from "./ui";
import { UploadRing } from "./UploadsLink";
import { useUploadList, useUploadSummary } from "./uploads";
import { useTasks } from "./work";

const OpenDrawer = createContext<() => void>(() => undefined);

/** The sidebar on narrow screens, over the page. A modal dialog, so the page behind is out of reach. */
function Drawer({ onClose, onMasterPassword }: { onClose: () => void; onMasterPassword: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (el && !el.open) el.showModal();
    return () => el?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label="Navigation"
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onMouseDown={(e) => {
        if (e.target === ref.current) onClose();
      }}
      className="m-0 h-dvh max-h-none w-72 max-w-[85vw] border-r border-line bg-shell p-0 text-ink shadow-2xl backdrop:bg-black/55"
    >
      <Sidebar onClose={onClose} onMasterPassword={onMasterPassword} />
    </dialog>
  );
}

/** Asks for the tasks now and then, for the sidebar's count and every page's chip. */
function TaskPolling() {
  useTasks("calm");
  return null;
}

/** Stops what this tab is making in a drive once the drive is locked or gone, and all of it once the vault is locked. */
function RunKeeper() {
  const { data, isFetching } = useQuery({ queryKey: ["drives"], queryFn: api.drives });
  useEffect(() => {
    if (data && !isFetching) stopRunsOutside((name) => data.some((d) => d.name === name && d.unlocked));
  }, [data, isFetching]);
  useEffect(() => () => stopRunsOutside(() => false), []);
  return null;
}

/**
 * Around every page: the sidebar, and the panel the page is drawn in. On wide
 * screens the panel scrolls inside the window, so the sidebar stays put;
 * on narrow ones the window scrolls and the sidebar is a drawer.
 */
export default function Shell() {
  const [rail, setRail] = useSavedFlag("tgdrive.rail");
  const [drawer, setDrawer] = useState(false);
  const [masterPassword, setMasterPassword] = useState(false);
  const location = useLocation();
  useEffect(() => setDrawer(false), [location.key]);

  return (
    <OpenDrawer.Provider value={() => setDrawer(true)}>
      <div className="pb-[var(--player-over)] lg:flex lg:h-dvh lg:flex-col lg:overflow-hidden lg:pb-0">
        <SnapshotBanner />
        <TaskPolling />
      <RunKeeper />
        <div className="lg:flex lg:min-h-0 lg:flex-1">
          <aside className={`hidden shrink-0 transition-[width] duration-200 lg:block ${rail ? "w-[60px]" : "w-64"}`}>
            <Sidebar rail={rail} onToggleRail={() => setRail(!rail)} onMasterPassword={() => setMasterPassword(true)} />
          </aside>
          <div className="relative flex min-h-[calc(100dvh-var(--player-over))] min-w-0 flex-1 bg-paper lg:my-2 lg:mr-2 lg:min-h-0 lg:overflow-hidden lg:rounded-2xl lg:border lg:border-line">
            <Outlet />
          </div>
        </div>
        <PlayerBar />
      </div>
      {drawer && (
        <Drawer
          onClose={() => setDrawer(false)}
          onMasterPassword={() => {
            setDrawer(false);
            setMasterPassword(true);
          }}
        />
      )}
      {masterPassword && <MasterPasswordDialog onClose={() => setMasterPassword(false)} />}
    </OpenDrawer.Provider>
  );
}

/**
 * The scrolling part of the panel. Everything in it is laid out by the width
 * it actually has (container queries: `@2xl:` and so on), not the window's:
 * the sidebar and the details panel take their share of that.
 */
export function Page({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useScrollMemory(ref);
  return (
    <div ref={ref} data-scroller className="@container flex min-w-0 flex-1 flex-col lg:overflow-y-auto">
      {children}
    </div>
  );
}

/**
 * Where each history entry was scrolled to, by its location key. Kept for the
 * tab's life, so Back finds its place again even after a reload.
 */
const SCROLL_STORE = "scroll-positions";
const scrollPositions: Record<string, number> = (() => {
  try {
    return JSON.parse(sessionStorage.getItem(SCROLL_STORE) ?? "{}");
  } catch {
    return {};
  }
})();
function storeScrollPositions() {
  try {
    sessionStorage.setItem(SCROLL_STORE, JSON.stringify(scrollPositions));
  } catch {
    // Storage full or blocked: positions still last until a reload.
  }
}
// The page restores its own position: the browser's would land before the content has.
if ("scrollRestoration" in history) history.scrollRestoration = "manual";

/**
 * A new page (or folder) opens at the top; Back and Forward return to where it
 * was; a replaced entry (a search typed, a filter turned on) stays put.
 * Wide screens scroll the panel, narrow ones the window: both are handled.
 */
function useScrollMemory(ref: RefObject<HTMLDivElement | null>) {
  const location = useLocation();
  const type = useNavigationType();
  const key = location.key;
  const seen = useRef(false);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const inPanel = () => getComputedStyle(el).overflowY !== "visible";
    const top = () => (inPanel() ? el.scrollTop : window.scrollY);
    const to = (y: number) => (inPanel() ? el.scrollTo(0, y) : window.scrollTo(0, y));

    let restoring = false;
    let frame = 0;
    const stop = () => {
      restoring = false;
      cancelAnimationFrame(frame);
    };
    const wanted = scrollPositions[key];
    if (type === "POP" && wanted !== undefined) {
      // The content may still be arriving: keep trying until the page is long enough.
      restoring = true;
      const until = performance.now() + 5000;
      const step = () => {
        to(wanted);
        if (Math.abs(top() - wanted) < 2 || performance.now() > until) restoring = false;
        else frame = requestAnimationFrame(step);
      };
      step();
    } else if (type !== "REPLACE" || !seen.current) {
      to(0);
    }
    seen.current = true;

    const save = () => {
      if (!restoring) scrollPositions[key] = top();
    };
    if (!restoring) save();
    // Scrolling by hand while the old place is coming back wins.
    const opts = { capture: true, passive: true } as const;
    window.addEventListener("wheel", stop, opts);
    window.addEventListener("touchstart", stop, opts);
    window.addEventListener("keydown", stop, opts);
    el.addEventListener("scroll", save, { passive: true });
    window.addEventListener("scroll", save, { passive: true });
    window.addEventListener("pagehide", storeScrollPositions);
    return () => {
      stop();
      window.removeEventListener("wheel", stop, opts);
      window.removeEventListener("touchstart", stop, opts);
      window.removeEventListener("keydown", stop, opts);
      el.removeEventListener("scroll", save);
      window.removeEventListener("scroll", save);
      window.removeEventListener("pagehide", storeScrollPositions);
      storeScrollPositions();
    };
  }, [ref, key, type]);
}

/** Where the sidebar is a drawer, its button says how the uploads are doing: a ring fills as they are stored, and a dot says some failed. */
function OpenNavigation({ onClick }: { onClick: () => void }) {
  const { percent, failed } = useUploadSummary();
  return (
    <button type="button" onClick={onClick} aria-label="Open navigation" className={`${ICON_BUTTON} relative lg:hidden`}>
      <MenuIcon size={percent === null ? 19 : 15} aria-hidden="true" />
      {percent !== null && <UploadRing percent={percent} />}
      {percent !== null && <span className="sr-only">Uploading, {percent}%</span>}
      {failed > 0 && <span className="absolute right-0.5 top-0.5 h-2 w-2 rounded-full bg-danger" title="Some uploads failed" />}
    </button>
  );
}

/** What a page shows, under its top bar. `narrow`, for lists and settings: no wider than reads well. The others are for browsing, and take all there is. */
export function Main({ narrow = false, className = "", children }: { narrow?: boolean; className?: string; children: ReactNode }) {
  return <main className={`w-full shrink-0 px-4 pb-32 pt-6 @3xl:px-8 ${narrow ? "mx-auto max-w-4xl" : ""} ${className}`}>{children}</main>;
}

/** Sticks to the top of the page. One row, whatever is in it: 56px tall. */
export function Topbar({ children }: { children: ReactNode }) {
  const openDrawer = useContext(OpenDrawer);
  return (
    <header className="sticky top-0 z-30 flex h-14 shrink-0 items-center gap-1.5 border-b border-line bg-paper px-3 @3xl:px-6">
      <OpenNavigation onClick={openDrawer} />
      {children}
    </header>
  );
}

/**
 * Floats over the foot of the page: what's selected, what's running, what just
 * happened. It takes no room, so nothing moves when it comes and goes. Any page
 * with one also says there that an upload started.
 */
export function Dock({ children }: { children: ReactNode }) {
  return (
    <div className="pointer-events-none sticky bottom-0 z-20 mt-auto h-0 shrink-0">
      <div className="absolute inset-x-3 bottom-[calc(0.75rem+var(--player-over))] flex flex-col items-center gap-2 transition-[bottom] duration-200 *:pointer-events-auto *:animate-rise @3xl:bottom-[calc(1.25rem+var(--player-over))]">
        <UploadStarted />
        {children}
      </div>
    </div>
  );
}

function UploadStarted() {
  const { started, dismissStarted } = useUploadList();
  if (started === null) return null;
  return (
    <Notice
      onDismiss={dismissStarted}
      action={
        <Link to="/uploads" className="inline-flex h-8 items-center rounded-lg px-2.5 text-[13px] font-medium text-accent hover:bg-accent/10">
          View
        </Link>
      }
    >
      {started}
    </Notice>
  );
}

/** One message in the dock. */
export function Toast({ children }: { children: ReactNode }) {
  return (
    <div
      role="status"
      className="flex max-w-full items-center gap-3 rounded-xl border border-line bg-surface py-1.5 pl-4 pr-1.5 text-sm shadow-xl shadow-black/20"
    >
      {children}
    </div>
  );
}

/** Something that happened, said in the dock until it is dismissed. With `onUndo`, a way to take it back. */
export function Notice({ children, onDismiss, onUndo, action, busy = false }: {
  children: ReactNode;
  onDismiss: () => void;
  onUndo?: () => void;
  /** Anything else to do about it. */
  action?: ReactNode;
  busy?: boolean;
}) {
  return (
    <Toast>
      <span className="min-w-0 break-words">{children}</span>
      <span className="flex shrink-0 items-center gap-1">
        {action}
        {onUndo && (
          <Button size="sm" disabled={busy} onClick={onUndo}>
            Undo
          </Button>
        )}
        <button type="button" onClick={onDismiss} aria-label="Dismiss" title="Dismiss" className={ICON_BUTTON}>
          <X size={16} aria-hidden="true" />
        </button>
      </span>
    </Toast>
  );
}
