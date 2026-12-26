import { useState, type ReactNode } from "react";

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
