import { useState } from "react";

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

/** Whether searches are fuzzy (find names close to what was typed): one choice for every search box. */
export const useFuzzySearch = () => useSavedFlag("tgdrive.fuzzySearch");
