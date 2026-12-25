// Whether someone is there, for the server's idle lock. Pages ask the server
// again and again on their own; those requests say so (AUTOMATIC in api.ts), so
// that a tab left open doesn't keep everything unlocked.

/** With no sign of anyone for this long, what is asked for is asked by the page itself. */
const AWAY_MS = 60_000;

let last = Date.now();

/** Someone is there, or something they started is still going: a song, an upload. */
export function noteActivity() {
  last = Date.now();
}

export const away = () => Date.now() - last > AWAY_MS;

for (const event of ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"]) {
  window.addEventListener(event, noteActivity, { capture: true, passive: true });
}
