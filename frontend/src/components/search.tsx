import { CaseSensitive, LoaderCircle, ScanSearch, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useSearchParams } from "react-router-dom";

import { matcher } from "../fuzzy";
import { useFuzzySearch } from "../saved";
import { ICON_BUTTON } from "./ui";

// The search box of every page, and the pieces it shares with the one for picking a folder.

/** How a search looks: for words as typed, for names close to them, or for what is in the photos. */
export type SearchMode = "exact" | "similar" | "content";

const MODES: Record<SearchMode, { label: string; about: string }> = {
  exact: { label: "Exact names", about: "Every word has to be in the name as typed." },
  similar: { label: "Similar names", about: "Names spelled a little differently match too." },
  content: { label: "Content", about: "Describe what is in the photo, like “dog on a beach”." },
};

const after = (modes: SearchMode[], mode: SearchMode) => modes[(modes.indexOf(mode) + 1) % modes.length];

/** `/` pressed in an empty box, which goes to the next way to search. */
const isNext = (e: React.KeyboardEvent<HTMLInputElement>) => e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey && e.currentTarget.value === "";

function ModeIcon({ mode }: { mode: SearchMode }) {
  if (mode === "content") return <ScanSearch size={15} aria-hidden="true" />;
  if (mode === "exact") return <CaseSensitive size={17} aria-hidden="true" />;
  return (
    <span aria-hidden="true" className="text-base leading-none">
      ≈
    </span>
  );
}

/** At the start of a search box: a magnifier, or a spinner while it looks. */
function Looking({ busy }: { busy: boolean }) {
  const Icon = busy ? LoaderCircle : Search;
  return (
    <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted">
      <Icon size={15} className={busy ? "animate-spin" : ""} aria-hidden="true" />
    </span>
  );
}

/** In a search box: which way it looks. */
function ModeButton({ mode, title, onClick }: { mode: SearchMode; title: string; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-label={`Searching by: ${MODES[mode].label}`}
      title={title}
      // The cursor stays in the box.
      onMouseDown={(e) => e.preventDefault()}
      onClick={onClick}
      className={`absolute right-8 top-1 inline-flex h-7 w-7 items-center justify-center rounded-md transition-colors ${
        mode === "exact" ? "text-muted hover:bg-ink/5 hover:text-ink" : "bg-accent/15 text-accent"
      }`}
    >
      <ModeIcon mode={mode} />
    </button>
  );
}

const INPUT =
  "h-9 w-full rounded-lg border border-line bg-transparent pl-8 pr-16 text-base text-ink placeholder:text-muted hover:border-ink/25 focus:border-accent sm:text-sm";

/**
 * The search box of a page. While it has the focus, the ways to search (`modes`) are
 * in a row under it; `/` in the empty box goes to the next. `busy`: what was
 * typed is still being looked for. On a narrow bar it is a button, until
 * pressed or in use; then it takes the bar over (`expanded`).
 */
export function SearchBox({
  label,
  value,
  onChange,
  onClear,
  mode,
  modes = ["exact", "similar"],
  onMode,
  hint,
  onEnter,
  busy,
  expanded,
  onExpand,
  inputRef,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  onClear: () => void;
  mode: SearchMode;
  modes?: SearchMode[];
  onMode: (mode: SearchMode) => void;
  /** Said of the way to search in place of what it usually does. */
  hint?: string;
  onEnter?: () => void;
  busy: boolean;
  expanded: boolean;
  onExpand: (expanded: boolean) => void;
  inputRef: RefObject<HTMLInputElement | null>;
}) {
  const [choosing, setChoosing] = useState(false);
  return (
    <>
      {!expanded && (
        <button
          type="button"
          aria-label={label}
          title={`${label} (/)`}
          onClick={() => {
            onExpand(true);
            requestAnimationFrame(() => inputRef.current?.focus());
          }}
          className={`${ICON_BUTTON} @2xl:hidden`}
        >
          <Search size={17} aria-hidden="true" />
        </button>
      )}
      <div
        // Moving on to the buttons inside keeps it open.
        onBlur={(e) => {
          if (e.currentTarget.contains(e.relatedTarget)) return;
          setChoosing(false);
          if (value === "") onExpand(false);
        }}
        className={`group relative @2xl:block @2xl:w-52 @2xl:flex-none @4xl:w-72 ${expanded ? "block min-w-0 flex-1" : "hidden"}`}
      >
        <Looking busy={busy} />
        <input
          ref={inputRef}
          type="text"
          role="searchbox"
          aria-label={label}
          aria-busy={busy}
          placeholder={label}
          value={value}
          onFocus={() => setChoosing(true)}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              onClear();
              e.currentTarget.blur();
            } else if (e.key === "Enter" && !e.nativeEvent.isComposing) {
              setChoosing(false);
              onEnter?.();
            } else if (isNext(e)) {
              e.preventDefault();
              setChoosing(true);
              onMode(after(modes, mode));
            }
          }}
          className={INPUT}
        />
        <ModeButton
          mode={mode}
          title={`${MODES[mode].label}: choose how to search`}
          onClick={() => {
            setChoosing(document.activeElement !== inputRef.current || !choosing);
            inputRef.current?.focus();
          }}
        />
        {value ? (
          <button
            type="button"
            aria-label="Clear search"
            title="Clear search (Esc)"
            onClick={() => {
              onClear();
              onExpand(false);
            }}
            className="absolute right-1 top-1 inline-flex h-7 w-7 items-center justify-center rounded-md text-muted hover:text-ink"
          >
            <X size={14} aria-hidden="true" />
          </button>
        ) : (
          <kbd
            title={choosing ? "Press / for the next way to search" : undefined}
            className="pointer-events-none absolute right-2.5 top-1/2 hidden -translate-y-1/2 rounded border border-line px-1.5 font-sans text-[11px] leading-4 text-muted mouse:block"
          >
            /
          </kbd>
        )}
        {choosing && (
          <div className="absolute right-0 top-full z-10 mt-1.5 w-80 max-w-[calc(100vw-1.5rem)] rounded-xl border border-line bg-surface p-1.5 shadow-xl shadow-black/20">
            <div role="group" aria-label="How to search" className="flex gap-1">
              {modes.map((m) => (
                <button
                  key={m}
                  type="button"
                  aria-pressed={m === mode}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => m !== mode && onMode(m)}
                  className={`inline-flex h-8 min-w-0 flex-1 items-center justify-center whitespace-nowrap rounded-lg px-2 text-[13px] transition-colors ${
                    m === mode ? "bg-accent/15 font-medium text-ink" : "text-muted hover:bg-ink/5 hover:text-ink"
                  }`}
                >
                  {MODES[m].label}
                </button>
              ))}
            </div>
            <p className="px-1.5 pb-0.5 pt-1.5 text-xs text-muted" aria-live="polite">
              {hint ?? MODES[mode].about}
              {value === "" && <span className="hidden mouse:inline"> Press / for the next.</span>}
            </p>
          </div>
        )}
      </div>
    </>
  );
}

/** The box of a list to pick from, without the row: its button, and `/` in the empty box, change the way at once. */
export function PlainSearchBox({ label, value, onChange, onClear, fuzzy, onFuzzy, busy, onKeyDown }: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  onClear: () => void;
  fuzzy: boolean;
  onFuzzy: (fuzzy: boolean) => void;
  busy: boolean;
  onKeyDown: (e: React.KeyboardEvent<HTMLInputElement>) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const mode = fuzzy ? "similar" : "exact";
  return (
    <div className="relative">
      <Looking busy={busy} />
      <input
        ref={input}
        type="text"
        role="searchbox"
        aria-label={label}
        aria-busy={busy}
        placeholder={label}
        maxLength={200}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (isNext(e)) {
            e.preventDefault();
            onFuzzy(!fuzzy);
          } else onKeyDown(e);
        }}
        className={INPUT}
      />
      <ModeButton mode={mode} title={`${MODES[mode].label}: ${MODES[mode].about} Click to change.`} onClick={() => onFuzzy(!fuzzy)} />
      {value !== "" && (
        <button
          type="button"
          aria-label="Clear search"
          title="Clear search (Esc)"
          onClick={() => {
            onClear();
            input.current?.focus();
          }}
          className="absolute right-1 top-1 inline-flex h-7 w-7 items-center justify-center rounded-md text-muted hover:bg-ink/5 hover:text-ink"
        >
          <X size={15} aria-hidden="true" />
        </button>
      )}
    </div>
  );
}

/** `/` anywhere on the page goes to its search box, for pages without keys of their own. */
export function useSearchKey(inputRef: RefObject<HTMLInputElement | null>, onExpand: (expanded: boolean) => void) {
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || document.querySelector("dialog[open]")) return;
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return;
      e.preventDefault();
      onExpand(true);
      requestAnimationFrame(() => inputRef.current?.focus());
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [inputRef, onExpand]);
}

/**
 * Searching a page's own cards by name, as they are typed: the `box` for the top bar, and whether
 * something that goes by some names `matches`. The search is in the URL (?q=), so Back returns to it.
 * `drop`: what a search takes out of the URL, as it isn't of that.
 */
export function useListSearch(label: string, drop?: string) {
  const [params, setParams] = useSearchParams();
  const q = (params.get("q") ?? "").trim();
  const [typed, setTyped] = useState(q);
  const [open, setOpen] = useState(false);
  const [fuzzy, setFuzzy] = useFuzzySearch();
  const input = useRef<HTMLInputElement>(null);
  useSearchKey(input, setOpen);
  // Follow the URL (Back) without undoing a space typed between words.
  useEffect(() => setTyped((t) => (t.trim() === q ? t : q)), [q]);
  useEffect(() => {
    const words = typed.trim();
    if (words === q) return;
    const timer = setTimeout(
      () =>
        setParams((p) => {
          const next = new URLSearchParams(p);
          if (words) next.set("q", words);
          else next.delete("q");
          if (words && drop) next.delete(drop);
          return next;
        }, { replace: true }),
      250,
    );
    return () => clearTimeout(timer);
  }, [typed, q, drop, setParams]);
  const matches = useMemo(() => matcher(typed, fuzzy), [typed, fuzzy]);
  const covered = open || typed !== "";
  return {
    q: typed.trim(),
    fuzzy,
    matches,
    covered,
    box: (
      <SearchBox
        label={label}
        value={typed}
        onChange={setTyped}
        onClear={() => setTyped("")}
        mode={fuzzy ? "similar" : "exact"}
        onMode={(mode) => setFuzzy(mode === "similar")}
        busy={false}
        expanded={covered}
        onExpand={setOpen}
        inputRef={input}
      />
    ),
  };
}
