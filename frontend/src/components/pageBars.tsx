import { ChevronDown, ChevronLeft, ChevronRight, SlidersHorizontal } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";

import { Menu, MenuItem } from "./menu";
import { ICON_BUTTON } from "./ui";

// The way to a page and its tabs, the same in files, photos and music.

/** One step on the way to a page. Without `to` it is only named. */
export type Step = { name: string; to?: string };

/** The way to this page, on one line: those in the middle fold into a menu when
 * there are more than `most`. A narrow bar has only the last, and a way up. */
export function Trail({ steps, most = 3, label = "Location" }: { steps: Step[]; most?: number; label?: string }) {
  const navigate = useNavigate();
  const hidden = steps.length > most ? steps.slice(1, 1 - most) : [];
  const shown = hidden.length ? [steps[0], ...steps.slice(1 - most)] : steps;
  const up = steps.slice(0, -1).findLast((s) => s.to !== undefined);
  return (
    <nav aria-label={label} className="flex min-w-0 items-center text-sm">
      {up?.to && (
        <Link to={up.to} aria-label={`Up to ${up.name}`} title={`Up to ${up.name}`} className={`${ICON_BUTTON} !hidden @max-md:!inline-flex`}>
          <ChevronLeft size={18} aria-hidden="true" />
        </Link>
      )}
      {shown.map((s, i) => {
        const last = i === shown.length - 1;
        const text = "truncate rounded-md px-1.5 py-1";
        return (
          <span
            key={i}
            // On a narrower bar only where you are, and what it's in.
            className={`flex items-center ${last ? "min-w-12" : i < shown.length - 2 ? "max-w-40 shrink-0 @max-xl:hidden" : `@max-md:hidden ${i === 0 ? "max-w-40 shrink-0" : "min-w-16 shrink-2"}`}`}
          >
            {i > 0 && (
              <ChevronRight size={15} className={`shrink-0 text-muted/70 ${last ? "@max-md:hidden" : "@max-xl:hidden"}`} aria-hidden="true" />
            )}
            {s.to === undefined ? (
              <span title={s.name} aria-current={last ? "page" : undefined} className={`${text} ${last ? "" : "text-muted"}`}>
                {s.name}
              </span>
            ) : (
              <Link
                to={s.to}
                aria-current={last ? "page" : undefined}
                title={s.name}
                className={`${text} transition-colors hover:bg-ink/6 ${last ? "" : "text-muted hover:text-ink"}`}
              >
                {s.name}
              </Link>
            )}
            {i === 0 && hidden.length > 0 && (
              <span className="flex items-center @max-xl:hidden">
                <ChevronRight size={15} className="shrink-0 text-muted/70" aria-hidden="true" />
                <Menu
                  label="Steps in between"
                  align="start"
                  trigger="…"
                  buttonClass="rounded-md px-1.5 py-1 text-muted hover:bg-ink/6 hover:text-ink"
                >
                  {(close) =>
                    hidden.map(({ name, to }, n) => (
                      <MenuItem key={n} onSelect={() => (close(), to !== undefined && navigate(to))}>
                        <span className="truncate">{name}</span>
                      </MenuItem>
                    ))
                  }
                </Menu>
              </span>
            )}
          </span>
        );
      })}
    </nav>
  );
}

/** What a page is of: its title, a line about it (`children`, of a fixed height, so what comes and goes in it
 * moves nothing), and what can be done with it. The same on every page, so the tabs under it stay put. */
export function PageHeader({ title, picture, also, actions, children }: {
  title: string;
  /** Before the title: someone's face. */
  picture?: ReactNode;
  /** Right under the title: their other names. */
  also?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end gap-x-2 gap-y-3">
      <div className="flex min-w-0 flex-1 basis-40 items-end gap-4">
        {picture}
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-2xl font-semibold tracking-tight" title={title}>
            {title}
          </h1>
          {also}
          <div className="mt-1 flex h-7 items-center gap-3 text-sm text-muted" aria-live="polite">
            {children}
          </div>
        </div>
      </div>
      {actions}
    </div>
  );
}

export type Tab = { key: string; label: string; to: string };

const pill = (on: boolean) =>
  `inline-flex h-8 shrink-0 items-center gap-1 rounded-lg px-2.5 text-[13px] transition-colors -outline-offset-2 ${on ? "bg-ink/9 text-ink" : "text-muted hover:text-ink"}`;

/** The pages of one part of a drive, under the title, staying in view as the
 * page scrolls. `more` go behind a menu; `children`, at the end, are for what the
 * page shows. The tabs scroll sideways rather than wrap. */
export function TabRow({ label, tabs, more = [], here, children }: { label: string; tabs: Tab[]; more?: Tab[]; here: string | null; children?: ReactNode }) {
  const navigate = useNavigate();
  const row = useRef<HTMLElement>(null);
  const inMore = more.find((t) => t.key === here);
  // The one that is on shows, however narrow the row. Only the row scrolls, never the page.
  useEffect(() => {
    const el = row.current;
    const on = el?.querySelector<HTMLElement>("[data-on]");
    if (!el || !on) return;
    const [box, tab] = [el.getBoundingClientRect(), on.getBoundingClientRect()];
    if (tab.left < box.left || tab.right > box.right) el.scrollLeft += tab.left - box.left - 8;
  }, [here]);
  return (
    <div className="sticky top-14 z-20 -mx-4 mt-3 flex h-12 items-center gap-2 bg-paper px-4 @3xl:-mx-8 @3xl:px-8">
      <nav ref={row} aria-label={label} className="no-scrollbar flex min-w-0 flex-1 gap-0.5 overflow-x-auto">
        {tabs.map((t) => (
          <Link key={t.key} to={t.to} aria-current={here === t.key ? "page" : undefined} data-on={here === t.key || undefined} className={pill(here === t.key)}>
            {t.label}
          </Link>
        ))}
        {more.length > 0 && (
          <span data-on={inMore ? true : undefined} className="shrink-0">
            <Menu
              label={inMore ? `${inMore.label}, and more` : "More"}
              width="w-44"
              buttonClass={pill(!!inMore)}
              trigger={
                <>
                  {inMore?.label ?? "More"}
                  <ChevronDown size={14} aria-hidden="true" />
                </>
              }
            >
              {(close) =>
                more.map((t) => (
                  <MenuItem key={t.key} onSelect={() => (close(), navigate(t.to))}>
                    {t.label}
                  </MenuItem>
                ))
              }
            </Menu>
          </span>
        )}
      </nav>
      {children}
    </div>
  );
}

/** What a page shows, behind one button where there is no room for its controls.
 * `on`: something is left out, or not as usual. */
export function ShowMenu({ on = false, className = "", children }: { on?: boolean; className?: string; children: (close: () => void) => ReactNode }) {
  return (
    <Menu
      label="What to show"
      width="w-60"
      trigger={<SlidersHorizontal size={15} aria-hidden="true" />}
      buttonClass={`inline-flex h-8 w-9 shrink-0 items-center justify-center rounded-lg border transition-colors ${on ? "border-accent bg-accent/12 text-ink" : "border-line text-muted hover:text-ink"} ${className}`}
    >
      {children}
    </Menu>
  );
}
