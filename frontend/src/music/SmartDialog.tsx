import { Plus, X } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { useNavigate } from "react-router-dom";

import { api, type PlaylistDetail, type SmartPreview, type SmartRule, type SmartRules, type SmartSort } from "../api";
import { Button, Dialog, DialogActions, ErrorNote, Field, ICON_BUTTON, useSubmit } from "../components/ui";
import { formatDuration } from "../format";
import { artistNames, playlistUrl } from "./links";
import { useRefreshMarks } from "./marks";
import { plural } from "./pieces";

// Smart playlists: songs picked by rules (see backend/app/music/smart.py),
// worked out on the server whenever the playlist is opened.

type RuleField = SmartRule["field"];
const FIELDS: [RuleField, string][] = [
  ["genre", "Genre"],
  ["artist", "Artist"],
  ["album_artist", "Album artist"],
  ["album", "Album"],
  ["title", "Title"],
  ["year", "Year"],
  ["plays", "Listens"],
  ["not_played", "Not listened to"],
  ["added", "Added"],
  ["rating", "Rating"],
  ["starred", "Favourite"],
];
const FIELD_NAMES = Object.fromEntries(FIELDS) as Record<RuleField, string>;
const OPS: [string, string][] = [["is", "is"], ["is_not", "is not"], ["contains", "contains"], ["not_contains", "doesn't contain"]];
const OP_NAMES = Object.fromEntries(OPS);

/** Sorts as one choice each: the sort and its direction. */
const SORTS: [SmartSort, boolean, string][] = [
  ["random", false, "Random"],
  ["plays", true, "Most listened to"],
  ["plays", false, "Least listened to"],
  ["last_played", true, "Listened to last"],
  ["last_played", false, "Listened to longest ago"],
  ["added", true, "Added last"],
  ["rating", true, "Highest rated"],
  ["year", false, "Oldest first"],
  ["year", true, "Newest first"],
  ["album", false, "Album"],
  ["artist", false, "Artist"],
  ["title", false, "Title"],
];
const sortKey = (sort: SmartSort, desc: boolean) => `${sort}:${desc ? 1 : 0}`;

function fresh(field: RuleField): SmartRule {
  switch (field) {
    case "year": return { field, min: 1990, max: 1999 };
    case "plays": return { field, min: 3, days: 30 };
    case "not_played": return { field, days: 90 };
    case "added": return { field, days: 30 };
    case "rating": return { field, min: 4 };
    case "starred": return { field, value: true };
    default: return { field, op: "is", value: "" };
  }
}

/** Whether the server would take the rule as it is. */
function valid(rule: SmartRule): boolean {
  switch (rule.field) {
    case "year":
    case "plays":
      return (rule.min !== undefined || rule.max !== undefined) && (rule.min === undefined || rule.max === undefined || rule.min <= rule.max);
    case "not_played":
    case "added":
      return rule.days >= 1;
    case "rating":
    case "starred":
      return true;
    default:
      return rule.value.trim() !== "";
  }
}

const days = (n: number) => (n % 365 === 0 ? plural(n / 365, "year") : n % 30 === 0 ? plural(n / 30, "month") : plural(n, "day"));

/** One rule in words: "Genre contains “rock”". */
export function describeRule(rule: SmartRule): string {
  switch (rule.field) {
    case "year":
      return rule.min && rule.max ? (rule.min === rule.max ? `From ${rule.min}` : `From ${rule.min} to ${rule.max}`) : rule.min ? `From ${rule.min} on` : `Up to ${rule.max}`;
    case "plays": {
      const n = rule.min !== undefined && rule.max !== undefined ? `${rule.min} to ${rule.max} times` : rule.min !== undefined ? `at least ${plural(rule.min, "time")}` : `at most ${plural(rule.max ?? 0, "time")}`;
      return `Listened to ${n}${rule.days ? ` in the last ${days(rule.days)}` : ""}`;
    }
    case "not_played": return `Not listened to in ${days(rule.days)}`;
    case "added": return `Added in the last ${days(rule.days)}`;
    case "rating": return rule.min === 5 ? "Rated 5" : `Rated ${rule.min} or more`;
    case "starred": return rule.value ? "A favourite" : "Not a favourite";
    default: return `${FIELD_NAMES[rule.field]} ${OP_NAMES[rule.op]} “${rule.value}”`;
  }
}

/** The rules in words, for under a smart playlist's name. */
export function describeRules(rules: SmartRules): string {
  const parts = rules.rules.map(describeRule);
  const picked = parts.length ? parts.join(rules.match === "all" ? " · " : " or ") : "Every song";
  const sort = SORTS.find(([s, d]) => s === rules.sort && (s === "random" || d === rules.desc))?.[2] ?? rules.sort;
  return `${picked} · ${sort.toLowerCase()}${rules.limit ? `, up to ${plural(rules.limit, "song")}` : ""}`;
}

const SELECT = "h-9 rounded-lg border border-line bg-paper px-2 text-sm text-ink hover:border-ink/25";
const NUMBER = "h-9 w-20 rounded-lg border border-line bg-paper px-2 text-sm text-ink hover:border-ink/25";

function NumberInput({ value, onChange, label, min = 0, max, placeholder }: {
  value: number | undefined; onChange: (v: number | undefined) => void; label: string; min?: number; max?: number; placeholder?: string;
}) {
  return (
    <input
      type="number"
      inputMode="numeric"
      aria-label={label}
      min={min}
      max={max}
      placeholder={placeholder}
      value={value ?? ""}
      onChange={(e) => onChange(e.target.value === "" ? undefined : Math.max(min, Math.floor(Number(e.target.value))))}
      className={NUMBER}
    />
  );
}

/** What a rule asks for beside its field: an operator and words, a range, days... */
function RuleInputs({ rule, onChange }: { rule: SmartRule; onChange: (rule: SmartRule) => void }) {
  const text = "text-sm text-muted";
  switch (rule.field) {
    case "year":
      return (
        <>
          <span className={text}>from</span>
          <NumberInput label="From year" value={rule.min} min={1} max={9999} placeholder="any" onChange={(min) => onChange({ ...rule, min })} />
          <span className={text}>to</span>
          <NumberInput label="To year" value={rule.max} min={1} max={9999} placeholder="any" onChange={(max) => onChange({ ...rule, max })} />
        </>
      );
    case "plays":
      return (
        <>
          <NumberInput label="At least" value={rule.min} placeholder="0" onChange={(min) => onChange({ ...rule, min })} />
          <span className={text}>to</span>
          <NumberInput label="At most" value={rule.max} placeholder="any" onChange={(max) => onChange({ ...rule, max })} />
          <span className={text}>times in the last</span>
          <NumberInput label="Days" value={rule.days} min={1} placeholder="ever" onChange={(d) => onChange({ ...rule, days: d })} />
          <span className={text}>days</span>
        </>
      );
    case "not_played":
    case "added":
      return (
        <>
          <span className={text}>{rule.field === "added" ? "in the last" : "for"}</span>
          <NumberInput label="Days" value={rule.days} min={1} onChange={(d) => onChange({ ...rule, days: d ?? 1 })} />
          <span className={text}>days</span>
        </>
      );
    case "rating":
      return (
        <>
          <span className={text}>at least</span>
          <select aria-label="Rating" value={rule.min} onChange={(e) => onChange({ ...rule, min: Number(e.target.value) })} className={SELECT}>
            {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{"★".repeat(n)}</option>)}
          </select>
        </>
      );
    case "starred":
      return (
        <select aria-label="Favourite" value={rule.value ? "yes" : "no"} onChange={(e) => onChange({ ...rule, value: e.target.value === "yes" })} className={SELECT}>
          <option value="yes">is</option>
          <option value="no">isn't</option>
        </select>
      );
    default:
      return (
        <>
          <select aria-label="How" value={rule.op} onChange={(e) => onChange({ ...rule, op: e.target.value as typeof rule.op })} className={SELECT}>
            {OPS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
          </select>
          <input
            aria-label="Words"
            value={rule.value}
            maxLength={200}
            onChange={(e) => onChange({ ...rule, value: e.target.value })}
            className="h-9 min-w-0 flex-1 basis-32 rounded-lg border border-line bg-paper px-3 text-sm text-ink hover:border-ink/25 focus:border-accent"
          />
        </>
      );
  }
}

const EMPTY: SmartRules = { match: "all", rules: [fresh("genre")], sort: "random", desc: false, limit: 50 };

/** Makes a smart playlist, or changes one's name and rules. */
export function SmartPlaylistDialog({ drive, playlist, onClose }: { drive: string; playlist?: PlaylistDetail; onClose: () => void }) {
  const [name, setName] = useState(playlist?.name ?? "");
  const [rules, setRules] = useState<SmartRules>(playlist?.rules ?? EMPTY);
  const [preview, setPreview] = useState<SmartPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const { busy, error, run } = useSubmit();
  const navigate = useNavigate();
  const refresh = useRefreshMarks(drive);
  const limitId = useId();
  const ok = rules.rules.every(valid) && (rules.limit === null || rules.limit >= 1);

  // What the rules pick, a moment after they stop changing.
  const sent = JSON.stringify(rules);
  useEffect(() => {
    if (!ok) return;
    const timer = setTimeout(() => {
      api.previewSmart(drive, rules).then(
        (p) => {
          setPreview(p);
          setPreviewError(null);
        },
        (e: unknown) => setPreviewError(e instanceof Error ? e.message : "Couldn't try the rules."),
      );
    }, 350);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drive, sent, ok]);

  const setRule = (i: number, rule: SmartRule) => setRules((r) => ({ ...r, rules: r.rules.map((x, j) => (j === i ? rule : x)) }));
  const save = () =>
    void run(async () => {
      if (playlist) {
        await api.editPlaylist(drive, playlist.id, { name: name.trim(), rules });
        refresh();
        onClose();
      } else {
        const p = await api.createSmartPlaylist(drive, name.trim(), rules);
        refresh();
        navigate(playlistUrl(drive, p.id));
      }
    });

  return (
    <Dialog title={playlist ? "Edit smart playlist" : "New smart playlist"} onClose={onClose} wide>
      <form
        className="space-y-5"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim() && ok) save();
        }}
      >
        <Field label="Name" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} autoFocus />
        <fieldset className="space-y-2.5">
          <legend className="mb-2 flex flex-wrap items-center gap-2 text-sm font-medium">
            Songs that match
            <select aria-label="Match" value={rules.match} onChange={(e) => setRules({ ...rules, match: e.target.value as "all" | "any" })} className={SELECT}>
              <option value="all">all</option>
              <option value="any">any</option>
            </select>
            of these
          </legend>
          {rules.rules.map((rule, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <select aria-label="What" value={rule.field} onChange={(e) => setRule(i, fresh(e.target.value as RuleField))} className={SELECT}>
                {FIELDS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
              </select>
              <RuleInputs rule={rule} onChange={(r) => setRule(i, r)} />
              <button
                type="button"
                onClick={() => setRules({ ...rules, rules: rules.rules.filter((_, j) => j !== i) })}
                aria-label={`Remove “${describeRule(rule)}”`}
                title="Remove this rule"
                className={`${ICON_BUTTON} ml-auto`}
              >
                <X size={15} aria-hidden="true" />
              </button>
            </div>
          ))}
          {rules.rules.length === 0 && <p className="text-sm text-muted">No rules: every song in the library.</p>}
          <Button size="sm" disabled={rules.rules.length >= 30} onClick={() => setRules({ ...rules, rules: [...rules.rules, fresh("genre")] })}>
            <Plus size={14} aria-hidden="true" />
            Add a rule
          </Button>
        </fieldset>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-3 text-sm">
          <label className="flex items-center gap-2">
            Order
            <select
              value={sortKey(rules.sort, rules.desc)}
              onChange={(e) => {
                const [sort, desc] = e.target.value.split(":");
                setRules({ ...rules, sort: sort as SmartSort, desc: desc === "1" });
              }}
              className={SELECT}
            >
              {SORTS.map(([s, d, label]) => <option key={sortKey(s, d)} value={sortKey(s, d)}>{label}</option>)}
            </select>
          </label>
          <span className="flex items-center gap-2">
            <input
              id={limitId}
              type="checkbox"
              checked={rules.limit !== null}
              onChange={(e) => setRules({ ...rules, limit: e.target.checked ? 50 : null })}
              className="h-4 w-4 accent-[var(--accent)]"
            />
            <label htmlFor={limitId}>Up to</label>
            <NumberInput label="Most songs" value={rules.limit ?? undefined} min={1} max={5000} onChange={(n) => setRules({ ...rules, limit: rules.limit === null ? null : (n ?? 1) })} />
            songs
          </span>
        </div>
        <div className="rounded-xl border border-line px-4 py-3 text-sm" aria-live="polite">
          {!ok ? (
            <p className="text-muted">Finish the rules to see which songs they pick.</p>
          ) : previewError ? (
            <p className="text-danger">{previewError}</p>
          ) : !preview ? (
            <p className="text-muted">Finding songs…</p>
          ) : preview.songs === 0 ? (
            <p className="text-muted">No songs match these rules yet.</p>
          ) : (
            <>
              <p className="font-medium">
                {plural(preview.songs, "song")}
                {preview.duration ? <span className="font-normal text-muted"> · {formatDuration(preview.duration)}</span> : null}
              </p>
              <p className="mt-1 line-clamp-2 text-muted">
                {preview.tracks.slice(0, 8).map((t) => `${t.title}${artistNames(t) ? ` (${artistNames(t)})` : ""}`).join(" · ")}
                {preview.songs > 8 ? " …" : ""}
              </p>
            </>
          )}
        </div>
        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={busy || !name.trim() || !ok}>{playlist ? "Save" : "Make playlist"}</Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}
