import type { LucideIcon } from "lucide-react";
import { Fragment } from "react";

import { MenuChoice, MenuDivider, MenuFlag, MenuHeading } from "./menu";
import { ShowMenu } from "./pageBars";
import { OrderMenu } from "./SortMenu";
import { Segmented, TileSizeToggle, type TileSize } from "./ui";

// What a page of Gallery shows and how, at the end of its tabs. Said once by the
// page; laid out side by side, or behind one button, at the same width everywhere.

/** `long`: what a choice is called in the menu, where its neighbours don't explain it. */
type Choice<T extends string> = { label: string; value: T; options: { value: T; label: string; long?: string }[]; onChange: (value: T) => void };
type Order<T extends string> = Parameters<typeof OrderMenu<T>>[0];
export type Control =
  | ({ kind: "choice" } & Choice<string>)
  | { kind: "flag"; label: string; long?: string; title: string; Icon: LucideIcon; on: boolean; onChange: (on: boolean) => void }
  | ({ kind: "order" } & Order<string>)
  | { kind: "size"; value: TileSize; onChange: (size: TileSize) => void };

/** One of a few, the first as usual. */
export const choice = <T extends string>(c: Choice<T>) => ({ kind: "choice", ...c }) as unknown as Control;
export const order = <T extends string>(o: Order<T>) => ({ kind: "order", ...o }) as unknown as Control;

/** Side by side they go from what is pressed least to most; the menu has them as given. */
const PLACE: Record<Control["kind"], number> = { flag: 0, order: 1, choice: 2, size: 3 };

function Wide({ c }: { c: Control }) {
  if (c.kind === "choice") return <Segmented label={c.label} value={c.value} options={c.options} onChange={c.onChange} />;
  if (c.kind === "order") return <OrderMenu value={c.value} options={c.options} onChange={c.onChange} way={c.way} />;
  if (c.kind === "size") return <TileSizeToggle size={c.value} onChange={c.onChange} />;
  return (
    <button
      type="button"
      aria-pressed={c.on}
      aria-label={c.label}
      onClick={() => c.onChange(!c.on)}
      title={c.title}
      className={`inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border px-2.5 text-[13px] transition-colors ${
        c.on ? "border-accent bg-accent/12 text-ink" : "border-line text-muted hover:text-ink"
      }`}
    >
      <c.Icon size={14} className={c.on ? "text-accent" : ""} aria-hidden="true" />
      <span className="hidden @5xl:inline">{c.label}</span>
    </button>
  );
}

function InMenu({ c, close }: { c: Control; close: () => void }) {
  if (c.kind === "flag") {
    return (
      <MenuFlag on={c.on} onSelect={() => (close(), c.onChange(!c.on))}>
        {c.long ?? c.label}
      </MenuFlag>
    );
  }
  if (c.kind === "size") {
    return (
      <>
        <MenuHeading>Tile size</MenuHeading>
        <div className="flex px-2 pb-1.5">
          <TileSizeToggle size={c.value} onChange={c.onChange} />
        </div>
      </>
    );
  }
  const { way } = c.kind === "order" ? c : { way: undefined };
  const options = c.kind === "order" ? c.options : c.options.map((o) => [o.value, o.long ?? o.label] as const);
  return (
    <>
      <MenuHeading>{c.kind === "order" ? "Sort by" : c.label}</MenuHeading>
      {options.map(([value, label]) => (
        // Stays open where there is a second thing to choose.
        <MenuChoice key={value} on={value === c.value} onSelect={() => (way || close(), c.onChange(value))}>
          {label}
        </MenuChoice>
      ))}
      {way && (
        <>
          <MenuDivider />
          {[false, true].map((desc) => (
            <MenuChoice key={String(desc)} on={way.desc === desc} onSelect={() => way.onChange(desc)}>
              {way.labels[desc ? 1 : 0]}
            </MenuChoice>
          ))}
        </>
      )}
    </>
  );
}

export function ViewControls({ controls }: { controls: (Control | null | false)[] }) {
  const all = controls.filter((c): c is Control => !!c);
  if (all.length === 0) return null;
  const unusual = all.some((c) => (c.kind === "flag" ? c.on : c.kind === "choice" && c.value !== c.options[0].value));
  return (
    <>
      <span className="hidden shrink-0 items-center gap-2 @4xl:flex">
        {[...all].sort((a, b) => PLACE[a.kind] - PLACE[b.kind]).map((c, i) => (
          <Wide key={i} c={c} />
        ))}
      </span>
      <ShowMenu on={unusual} className="@4xl:hidden">
        {(close) =>
          all.map((c, i) => (
            <Fragment key={i}>
              {i > 0 && !(c.kind === "flag" && all[i - 1].kind === "flag") && <MenuDivider />}
              <InMenu c={c} close={close} />
            </Fragment>
          ))
        }
      </ShowMenu>
    </>
  );
}
