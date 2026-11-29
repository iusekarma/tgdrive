import { useCallback, useEffect, useRef, useState, type RefObject } from "react";

/** Controls fade out this long after the pointer last moved, unless it rests on one. */
const IDLE_MS = 2500;
export const fade = (idle: boolean) => `transition-opacity duration-300 ${idle ? "pointer-events-none opacity-0" : ""}`;

const HOLDS =
  "[data-control]:hover, [data-control]:focus-visible, [data-control] :focus-visible, [data-control] [aria-expanded=true]";

/** `sleep` hides the controls at once, until the pointer moves again. */
export function useIdle(root: RefObject<HTMLElement | null>): [boolean, () => void, () => void] {
  const [idle, setIdle] = useState(false);
  const timer = useRef(0);
  const wake = useCallback(() => {
    setIdle(false);
    window.clearTimeout(timer.current);
    const check = () => {
      if (root.current?.querySelector(HOLDS)) {
        timer.current = window.setTimeout(check, IDLE_MS);
      } else {
        setIdle(true);
      }
    };
    timer.current = window.setTimeout(check, IDLE_MS);
  }, [root]);
  const sleep = useCallback(() => {
    window.clearTimeout(timer.current);
    setIdle(true);
  }, []);
  useEffect(() => {
    wake();
    return () => window.clearTimeout(timer.current);
  }, [wake]);
  return [idle, wake, sleep];
}
