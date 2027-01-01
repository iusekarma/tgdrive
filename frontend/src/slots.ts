// How many thumbnails and face pictures are fetched at once.

/** Thumbnails that are still being made hold a connection, and the browser has
 * six. At most this many for showing and for making them, and in all. */
export const PARALLEL = { show: 3, make: 3 };
const PARALLEL_ALL = 5;

export type Lane = keyof typeof PARALLEL;
const active: Record<Lane, number> = { show: 0, make: 0 };
const waiting: Record<Lane, (() => void)[]> = { show: [], make: [] };

/** Lets in whoever there is room for; showing goes before making. */
function admit() {
  for (const lane of ["show", "make"] as const) {
    while (waiting[lane].length && active[lane] < PARALLEL[lane] && active.show + active.make < PARALLEL_ALL) {
      active[lane] += 1;
      waiting[lane].shift()?.();
    }
  }
}

export async function slot<T>(lane: Lane, work: () => Promise<T>): Promise<T> {
  await new Promise<void>((resolve) => {
    waiting[lane].push(resolve);
    admit();
  });
  try {
    return await work();
  } finally {
    active[lane] -= 1;
    admit();
  }
}
