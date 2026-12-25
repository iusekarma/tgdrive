import { ArrowDownWideNarrow, ArrowUpNarrowWide } from "lucide-react";

import { SORT_LABELS, type Sort, type SortKey } from "../sorting";
import { Menu, MenuChoice, MenuDivider, MenuHeading } from "./menu";

/** What a list is sorted by, as a menu: the one every page has. With `way`, which
 * way round too; its `labels` are [ascending, descending]. */
export function OrderMenu<T extends string>({
  value,
  options,
  onChange,
  way,
}: {
  value: T;
  options: readonly (readonly [T, string])[];
  onChange: (value: T) => void;
  way?: { desc: boolean; labels: readonly [string, string]; onChange: (desc: boolean) => void };
}) {
  const name = options.find(([key]) => key === value)?.[1] ?? "";
  const Icon = way && !way.desc ? ArrowUpNarrowWide : ArrowDownWideNarrow;
  return (
    <Menu
      label={`Sorted by ${name.toLowerCase()}${way ? `, ${way.labels[way.desc ? 1 : 0]}` : ""}`}
      width="w-52"
      buttonClass="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg border border-line px-2 text-[13px] text-muted transition-colors hover:text-ink"
      trigger={
        <>
          <Icon size={15} aria-hidden="true" />
          <span className="hidden @2xl:inline">{name}</span>
        </>
      }
    >
      {(close) => {
        // Stays open where there is a second thing to choose.
        const pick = (what: () => void) => () => {
          if (!way) close();
          what();
        };
        return (
          <>
            <MenuHeading>Sort by</MenuHeading>
            {options.map(([key, label]) => (
              <MenuChoice key={key} on={key === value} onSelect={pick(() => onChange(key))}>
                {label}
              </MenuChoice>
            ))}
            {way && (
              <>
                <MenuDivider />
                {([false, true] as const).map((desc) => (
                  <MenuChoice key={String(desc)} on={way.desc === desc} onSelect={pick(() => way.onChange(desc))}>
                    {way.labels[desc ? 1 : 0]}
                  </MenuChoice>
                ))}
              </>
            )}
          </>
        );
      }}
    </Menu>
  );
}

const WAYS: Record<SortKey, readonly [string, string]> = {
  name: ["A to Z", "Z to A"],
  type: ["A to Z", "Z to A"],
  size: ["Smallest first", "Largest first"],
  created: ["Oldest first", "Newest first"],
};
const KEYS = Object.entries(SORT_LABELS) as [SortKey, string][];

/**
 * The same for files. `sort` null means the server's own order (search results
 * by relevance, starred items newest first), offered only when `relevance` is set.
 */
export function SortMenu({
  sort,
  onChange,
  relevance = false,
  relevanceLabel = "Relevance",
  onRelevance,
}: {
  sort: Sort | null;
  onChange: (sort: Sort) => void;
  relevance?: boolean;
  /** What the server's own order is called. */
  relevanceLabel?: string;
  onRelevance?: () => void;
}) {
  return (
    <OrderMenu<SortKey | "relevance">
      value={sort?.key ?? "relevance"}
      options={relevance || !sort ? [["relevance", relevanceLabel], ...KEYS] : KEYS}
      onChange={(key) => (key === "relevance" ? onRelevance?.() : onChange({ ...(sort ?? { desc: false }), key }))}
      way={sort ? { desc: sort.desc, labels: WAYS[sort.key], onChange: (desc) => onChange({ ...sort, desc }) } : undefined}
    />
  );
}
