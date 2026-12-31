import { useState, useSyncExternalStore } from "react";

/** An on/off choice, remembered in this browser under `key`. */
export function useSavedFlag(key: string): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => {
    try {
      return localStorage.getItem(key) === "1";
    } catch {
      return false;
    }
  });
  function change(next: boolean) {
    setOn(next);
    try {
      localStorage.setItem(key, next ? "1" : "0");
    } catch {
      /* private mode: the choice just isn't remembered */
    }
  }
  return [on, change];
}

/** One of several choices, by its key in `options`, remembered in this browser under `key`. */
export function useSavedChoice<T extends string>(key: string, options: Record<T, unknown>, usual: NoInfer<T>): [T, (choice: T) => void] {
  const [choice, setChoice] = useState<T>(() => {
    try {
      const saved = localStorage.getItem(key);
      return saved !== null && Object.hasOwn(options, saved) ? (saved as T) : usual;
    } catch {
      return usual;
    }
  });
  function change(next: T) {
    setChoice(next);
    try {
      localStorage.setItem(key, next);
    } catch {
      /* private mode: just not remembered */
    }
  }
  return [choice, change];
}

const MATCH = "tgdrive.minimumMatch";
const matchChanged = new Set<() => void>();
let matchKept: number | null = null;
function readMatch(): number {
  if (matchKept === null) {
    try {
      const saved = Number(localStorage.getItem(MATCH));
      matchKept = saved >= -1 && saved <= 1 ? saved : 0;
    } catch {
      matchKept = 0;
    }
  }
  return matchKept;
}

/** How close a match has to be when searching by content, from -1 (weaker ones too) to 1 (only close ones), 0 as
 * usual: remembered in this browser, for every drive. Changed in a dialog, it changes on the page under it too. */
export function useMinimumMatch(): [number, (match: number) => void] {
  const match = useSyncExternalStore((changed) => (matchChanged.add(changed), () => void matchChanged.delete(changed)), readMatch);
  function change(next: number) {
    matchKept = next;
    try {
      localStorage.setItem(MATCH, String(next));
    } catch {
      /* private mode: just not remembered */
    }
    matchChanged.forEach((changed) => changed());
  }
  return [match, change];
}

/** Whether searches are fuzzy (find names close to what was typed): one choice for every search box. */
export const useFuzzySearch = () => useSavedFlag("tgdrive.fuzzySearch");
