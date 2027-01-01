import { ImageOff, type LucideIcon } from "lucide-react";
import type { CSSProperties, ReactNode } from "react";

// What a page shows in place of its things: that there are none, or that they are on their way.

export function Empty({ title, Icon = ImageOff, children }: { title: string; Icon?: LucideIcon; children?: ReactNode }) {
  return (
    <div className="flex flex-col items-center px-4 py-20 text-center">
      <span className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink/6 text-muted">
        <Icon size={22} aria-hidden="true" />
      </span>
      <p className="mt-4 max-w-full break-words text-sm font-medium">{title}</p>
      {children && <div className="mt-1 max-w-sm text-pretty text-sm text-muted">{children}</div>}
    </div>
  );
}

/** What was found before, while the next is looked for: still there to use, but dimmed. */
export const dimmed = (stale: boolean) => `transition-opacity ${stale ? "opacity-50" : ""}`;

/** Photo tiles to look at while the first page loads, under a month heading, laid out as the real ones are. */
export function TilesSkeleton({ columns, count = 24 }: { columns: CSSProperties; count?: number }) {
  return (
    <div role="status" aria-label="Loading" className="mt-5 animate-pulse">
      <span className="mb-3 block h-3.5 w-32 rounded bg-ink/8" />
      <ul className="grid gap-1" style={columns}>
        {Array.from({ length: count }, (_, i) => (
          <li key={i} className="aspect-square rounded-md bg-ink/6" />
        ))}
      </ul>
    </div>
  );
}

/** Folder, album or person cards to look at while they load: a square (`round` for a face) and a line or two. */
export function CardsSkeleton({ columns, count = 8, round = false, lines = 2 }: {
  columns: CSSProperties;
  count?: number;
  round?: boolean;
  lines?: 1 | 2;
}) {
  return (
    <ul role="status" aria-label="Loading" className="mt-5 grid animate-pulse gap-x-4 gap-y-6" style={columns}>
      {Array.from({ length: count }, (_, i) => (
        <li key={i}>
          <span className={`block aspect-square w-full bg-ink/6 ${round ? "rounded-full" : "rounded-xl"}`} />
          <span className={`mt-2.5 block h-3 rounded bg-ink/8 ${round ? "mx-auto w-2/3" : "w-3/4"}`} />
          {lines === 2 && <span className="mt-1.5 block h-2.5 w-1/3 rounded bg-ink/6" />}
        </li>
      ))}
    </ul>
  );
}

/** Rows to look at while a list loads: files, tasks, songs. */
export function RowsSkeleton({ count = 8 }: { count?: number }) {
  return (
    <ul role="status" aria-label="Loading" className="mt-5 animate-pulse space-y-4">
      {Array.from({ length: count }, (_, i) => (
        <li key={i} className="flex items-center gap-3">
          <span className="h-9 w-9 shrink-0 rounded-lg bg-ink/6" />
          <span className="flex-1">
            <span className="block h-3 w-2/5 rounded bg-ink/8" />
            <span className="mt-1.5 block h-2.5 w-1/4 rounded bg-ink/6" />
          </span>
        </li>
      ))}
    </ul>
  );
}

/** What a dialog says, to look at while it loads: a few lines, and its button. */
export function DialogSkeleton() {
  return (
    <div role="status" aria-label="Loading" className="animate-pulse">
      <div className="space-y-2.5 py-1">
        {["w-full", "w-11/12", "w-3/5"].map((width) => (
          <span key={width} className={`block h-3 rounded bg-ink/8 ${width}`} />
        ))}
      </div>
      <span className="ml-auto mt-7 block h-9 w-24 rounded-lg bg-ink/6" />
    </div>
  );
}

/** Things to pick from in a dialog, while they load: folders, or with a `picture` (and a second line) albums or people. */
export function PicksSkeleton({ picture, count = 4 }: { picture?: "square" | "round"; count?: number }) {
  return (
    <div role="status" aria-label="Loading" className="animate-pulse">
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className={`flex items-center px-2 ${picture ? "gap-3 py-1.5" : "gap-2.5 py-2"}`}>
          <span className={`shrink-0 ${picture ? `h-10 w-10 bg-ink/6 ${picture === "round" ? "rounded-full" : "rounded-md"}` : "h-4 w-4 rounded bg-ink/8"}`} />
          <span className="flex-1">
            <span className={`block h-3 rounded bg-ink/8 ${["w-2/5", "w-3/5", "w-1/3", "w-1/2"][i % 4]}`} />
            {picture && <span className="mt-1.5 block h-2.5 w-1/5 rounded bg-ink/6" />}
          </span>
        </div>
      ))}
    </div>
  );
}
