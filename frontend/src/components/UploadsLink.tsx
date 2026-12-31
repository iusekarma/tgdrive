import { Upload } from "lucide-react";
import { Link, useMatch } from "react-router-dom";

import { useUploadSummary } from "./uploads";

/** Around a button: a ring that fills as the uploads are stored. */
export function UploadRing({ percent }: { percent: number }) {
  const around = 2 * Math.PI * 16;
  return (
    <svg viewBox="0 0 36 36" className="pointer-events-none absolute inset-0 h-full w-full -rotate-90" fill="none" strokeWidth={2.5} aria-hidden="true">
      <circle cx={18} cy={18} r={16} className="stroke-ink/12" />
      <circle cx={18} cy={18} r={16} className="stroke-accent transition-[stroke-dashoffset]" strokeLinecap="round" strokeDasharray={around} strokeDashoffset={around * (1 - percent / 100)} />
    </svg>
  );
}

const BADGE = "rounded-full px-1.5 text-center text-[11px] font-medium leading-[18px] tabular-nums";

/** The sidebar's way to the uploads. It says how far they are, how many failed, and how many wait for their
 * file to be chosen again. In the rail it is an icon. `look` styles it as the sidebar does its rows. */
export function UploadsLink({ rail = false, look }: { rail?: boolean; look: (here: boolean) => string }) {
  const here = useMatch("/uploads") !== null;
  const { percent, failed, unfinished } = useUploadSummary();
  const n = failed || unfinished;
  const badge = n > 0 && (
    <span className={`${BADGE} ${failed ? "bg-danger text-white" : "bg-ink/12 text-ink"} ${rail ? "absolute -right-1 -top-0.5 min-w-[18px] !px-1" : ""}`}>
      {n > 99 ? "99+" : n}
      <span className="sr-only">{failed ? " failed" : " unfinished"}</span>
    </span>
  );
  return (
    <Link
      to="/uploads"
      title={percent === null ? "Uploads" : `Uploads: ${percent}% stored`}
      aria-current={here ? "page" : undefined}
      className={`relative ${look(here)}`}
    >
      <Upload size={rail && percent !== null ? 14 : 16} className="shrink-0 opacity-70" aria-hidden="true" />
      <span className={rail ? "sr-only" : "flex-1"}>Uploads </span>
      {percent !== null && (rail ? <UploadRing percent={percent} /> : <span className="text-xs tabular-nums text-accent">{percent}%</span>)}
      {badge}
    </Link>
  );
}
