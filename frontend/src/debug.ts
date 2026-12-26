import { useQuery } from "@tanstack/react-query";

import { api, sentToServer, type DebugVision, type Traffic, type TrafficCounts } from "./api";
import { formatSize } from "./format";

/** Whether the server runs with TGDRIVE_DEBUG, which shows storage internals
 * (chunk counts in Details, and the technical details page). False until known. */
export function useDebug(): boolean {
  const features = useQuery({ queryKey: ["features"], queryFn: api.features, staleTime: Infinity });
  return features.data?.debug ?? false;
}

/** The technical details page of a file or folder. */
export const debugPath = (drive: string, id: string) => `/d/${encodeURIComponent(drive)}/debug/${id}`;

/** The one of a whole drive. */
export const driveDebugPath = (drive: string) => `/d/${encodeURIComponent(drive)}/debug`;

/** Whether a photo or video can be found by content, in words. */
export const VISION_STATES: Record<DebugVision["state"], string> = {
  done: "Indexed",
  missing: "Not indexed",
  outdated: "Indexed with another model",
  partial: "Indexed from its thumbnail only",
  blank: "No readable picture",
};

// --- what a job costs ------------------------------------------------------------

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

/** A time taken, to the tenth of a second under a minute: "8.4 s", "3 min 12 s", "1 h 4 min". */
export function formatElapsed(seconds: number): string {
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const s = Math.round(seconds);
  if (s < 3600) return `${Math.floor(s / 60)} min ${s % 60} s`;
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
}

/** "22.2 MB down in 40 requests, 1.1 MB up in 2 messages" (the up part only when there is one). */
export function trafficText(t: Traffic): string {
  const down = `${formatSize(t.down)} down in ${plural(t.requests, "request")}`;
  return t.sent > 0 ? `${down}, ${formatSize(t.up)} up in ${plural(t.sent, "message")}` : down;
}

/** A rewrite's counts: time, Telegram both ways, and the rate it read at. */
export function rewriteStatsText(stats: Traffic & { seconds: number }): string {
  const rate = stats.seconds > 0 ? ` · ${formatSize(stats.down / stats.seconds)}/s down` : "";
  return `Debug: ${formatElapsed(stats.seconds)} · ${trafficText(stats)}${rate}`;
}

const minus = (a: Traffic, b: Traffic): Traffic => ({
  down: a.down - b.down, requests: a.requests - b.requests, up: a.up - b.up, sent: a.sent - b.sent,
});

/** The server's counts for these files, a batch at a time (a pack in two batches counts twice). */
async function countsOf(drive: string, ids: string[]): Promise<TrafficCounts | null> {
  try {
    let out: TrafficCounts | null = null;
    for (let i = 0; i < ids.length; i += 5000) {
      const c = await api.traffic(drive, ids.slice(i, i + 5000));
      if (!out) out = c;
      else for (const k of ["down", "requests", "up", "sent", "served"] as const) out.files[k] += c.files[k];
    }
    return out;
  } catch {
    return null;   // a file went away meanwhile, or debug is off after all
  }
}

/** Starts measuring a job over these files: call what it returns when the
 * job is over, for a line that says what it took and moved. From Telegram
 * and served counts are of the files' messages, whoever read them meanwhile;
 * "whole server" is everything, other people's reading included. */
export async function startMeasuring(drive: string, ids: string[]): Promise<(files: number) => Promise<string>> {
  const started = performance.now();
  const sent = { ...sentToServer };
  const before = await countsOf(drive, ids);
  return async (files) => {
    const seconds = (performance.now() - started) / 1000;
    const after = before && (await countsOf(drive, ids));
    const parts = [`${plural(files, "file")} in ${formatElapsed(seconds)}`];
    if (before && after) {
      const of = minus(after.files, before.files);
      parts.push(`their pieces from Telegram: ${trafficText(of)}`);
      parts.push(`served to browsers: ${formatSize(after.files.served - before.files.served)}`);
    }
    const uploads = sentToServer.uploads - sent.uploads;
    if (uploads > 0) parts.push(`sent to the server: ${formatSize(sentToServer.bytes - sent.bytes)} in ${plural(uploads, "upload")}`);
    if (before && after) parts.push(`whole server meanwhile: ${trafficText(minus(after.total, before.total))}`);
    return `Debug: ${parts.join(" · ")}.`;
  };
}
