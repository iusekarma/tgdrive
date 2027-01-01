import { ChevronLeft, ChevronRight } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";

import { Button } from "./ui";

/** Rows drawn at first, and how many more each time they are asked for. */
const FIRST = 50;
const MORE = 200;

/** The rows of a list that is drawn again every second or so and can hold
 * thousands (each file of a big upload): the first ones, and a button for more.
 * Put it inside the `<ul>`. */
export function Rows<T>({ items, row }: { items: T[]; row: (item: T) => ReactNode }) {
  const [limit, setLimit] = useState(FIRST);
  const left = items.length - limit;
  return (
    <>
      {items.slice(0, limit).map(row)}
      {left > 0 && (
        <li>
          <button
            type="button"
            onClick={() => setLimit(limit + MORE)}
            className="w-full px-4 py-2.5 text-left text-[13px] font-medium text-muted hover:bg-ink/4 hover:text-ink"
          >
            {left > MORE ? `Show ${MORE} more of ${left.toLocaleString()}` : `Show ${left.toLocaleString()} more`}
          </button>
        </li>
      )}
    </>
  );
}

/** A list with a heading, on a page of such lists. `actions`: for all that is in it. */
export function ListSection({ title, actions, children }: { title: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <section>
      <div className="mb-2 flex min-h-8 items-center justify-between gap-3">
        <h2 className="text-[13px] font-semibold text-muted">{title}</h2>
        {actions && <div className="flex items-center gap-2">{actions}</div>}
      </div>
      <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">{children}</ul>
    </section>
  );
}

/** Which page of a long list is shown, from 1. In the address (`?page=`), so Back returns to it,
 * and another page opens at its top. `replace`: as part of another change, not a step to go back from. */
export function usePage(): [number, (page: number, replace?: boolean) => void] {
  const [params, setParams] = useSearchParams();
  const asked = Number(params.get("page"));
  const page = Number.isSafeInteger(asked) && asked > 0 ? asked : 1;
  const go = (to: number, replace = false) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (to > 1) next.set("page", `${to}`);
        else next.delete("page");
        return next;
      },
      { replace },
    );
  return [page, go];
}

/** The way to the other pages of a list of `total`, `size` to a page; nothing if it fits on one.
 * Goes back to the last page when the one shown is gone. */
export function Pages({ page, size, total, onGo }: { page: number; size: number; total: number; onGo: (page: number, replace?: boolean) => void }) {
  const last = Math.max(1, Math.ceil(total / size));
  useEffect(() => {
    if (page > last) onGo(last, true);
  });
  if (last === 1) return null;
  return (
    <nav aria-label="Pages" className="flex flex-wrap items-center justify-center gap-3">
      <Button size="sm" disabled={page <= 1} onClick={() => onGo(page - 1)}>
        <ChevronLeft size={14} aria-hidden="true" />
        Previous
      </Button>
      <span className="text-[13px] text-muted">
        Page {Math.min(page, last).toLocaleString()} of {last.toLocaleString()}
      </span>
      <Button size="sm" disabled={page >= last} onClick={() => onGo(page + 1)}>
        Next
        <ChevronRight size={14} aria-hidden="true" />
      </Button>
    </nav>
  );
}
