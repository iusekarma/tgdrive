import { useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from "react";

import { useVisibleRows } from "./rows";

/** How a grid is laid out now: its columns, how tall a tile is (they all are the
 * same), and from the top of one row to the top of the next. */
export function gridShape(grid: HTMLElement): { columns: number; height: number; stride: number } {
  const style = getComputedStyle(grid);
  const height = grid.firstElementChild?.getBoundingClientRect().height ?? 0;
  return {
    columns: style.gridTemplateColumns.split(" ").length,
    height,
    stride: height && height + parseFloat(style.rowGap),
  };
}

/** A grid of `count` tiles, all as tall as each other, of which only the rows in or near view are
 * drawn. `className` and `style` say how it is laid out; `children` draws those from `from` up to `to`. */
export function VisibleGrid({ grid, count, className, style, first, children }: {
  /** For whoever has to find a tile's place in it. */
  grid?: RefObject<HTMLUListElement | null>;
  count: number;
  className: string;
  style?: CSSProperties;
  /** Rows drawn before it is measured. Few, for a page with many grids. */
  first?: number;
  children: (from: number, to: number) => ReactNode;
}) {
  const own = useRef<HTMLUListElement>(null);
  const list = grid ?? own;
  const [{ columns, stride }, setShape] = useState({ columns: 6, stride: 0 });
  const template = style?.gridTemplateColumns;

  useLayoutEffect(() => {
    const el = list.current;
    if (!el) return;
    const measure = () => {
      const next = gridShape(el);
      setShape((old) => (old.columns === next.columns && old.stride === next.stride ? old : next));
    };
    measure();
    // The columns follow the width, and the tiles' height follows theirs.
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [list, className, template]);

  const rows = Math.ceil(count / columns);
  const { from, to } = useVisibleRows(list, rows, stride, 0, first);
  return (
    <ul
      ref={list}
      className={`${className} [overflow-anchor:none]`}
      style={{ ...style, paddingTop: from * stride, paddingBottom: (rows - to) * stride }}
    >
      {children(from * columns, Math.min(to * columns, count))}
    </ul>
  );
}
