import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderPlus, GalleryVerticalEnd } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";

import { api, type FeedSettings } from "../api";
import { feedUrl } from "../format";
import { plural } from "../music/pieces";
import { FolderList, FolderPicker, ROOT } from "./FolderPicker";
import { MenuItem } from "./menu";
import { Button, Dialog, DialogActions, ErrorNote, Switch, useSubmit } from "./ui";

/** Under "nodes", so how many it shows is counted again when the drive changes. */
export const feedSettingsKey = (drive: string) => ["nodes", drive, "feed-settings"];

export function useFeedSettings(drive: string) {
  return useQuery({ queryKey: feedSettingsKey(drive), queryFn: () => api.feedSettings(drive) });
}

/** "Open in feed" for a folder: what is in it, at any depth. Only with the feed on. */
export function FeedMenuItem({ drive, folder, close }: { drive: string; folder: string; close: () => void }) {
  const navigate = useNavigate();
  const settings = useFeedSettings(drive);
  if (!settings.data?.enabled) return null;
  return (
    <MenuItem onSelect={() => (close(), navigate(feedUrl(drive, folder)))}>
      <GalleryVerticalEnd size={16} />
      Open in feed
    </MenuItem>
  );
}

/** Longest video choices, in seconds; null: any length. */
const LENGTHS: [number | null, string][] = [
  [null, "Any length"],
  [15, "15 seconds"],
  [30, "30 seconds"],
  [60, "1 minute"],
  [120, "2 minutes"],
  [180, "3 minutes"],
  [300, "5 minutes"],
  [600, "10 minutes"],
  [1800, "30 minutes"],
];

function Row({ title, note, children }: { title: string; note?: ReactNode; children: ReactNode }) {
  return (
    <div className="flex items-center gap-3">
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium">{title}</p>
        {note && <p className="text-xs text-muted">{note}</p>}
      </div>
      {children}
    </div>
  );
}

function Folders({ drive, title, note, folders, add, onChange }: {
  drive: string;
  title: string;
  note: string;
  folders: string[];
  add: string;
  onChange: (folders: string[]) => void;
}) {
  const [picking, setPicking] = useState(false);
  return (
    <div className="space-y-2">
      <div>
        <p className="text-sm font-medium">{title}</p>
        <p className="text-xs text-muted">{note}</p>
      </div>
      <FolderList drive={drive} folders={folders} onChange={onChange} />
      {picking ? (
        <FolderPicker
          drive={drive}
          chosen={[ROOT, ...folders]}
          label={(name, chosen) => (name === null ? "Open a folder to choose it" : chosen ? "Chosen already" : `${add} ${name}`)}
          onPick={(id) => {
            if (id !== ROOT) onChange([...folders, id]);
            setPicking(false);
          }}
          onCancel={() => setPicking(false)}
        />
      ) : (
        <Button size="sm" onClick={() => setPicking(true)}>
          <FolderPlus size={15} aria-hidden="true" />
          {add} a folder
        </Button>
      )}
    </div>
  );
}

/** What the feed in Photos shows, and whether Photos offers it. `onSaved` gets the settings saved. */
export function FeedSettingsDialog({ drive, settings, onClose, onSaved }: {
  drive: string;
  settings: FeedSettings;
  onClose: () => void;
  onSaved?: (settings: FeedSettings) => void;
}) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState(settings);
  const { busy, error, run } = useSubmit();
  const set = (patch: Partial<FeedSettings>) => setForm((f) => ({ ...f, ...patch }));
  const filtered = form.videos && (form.vertical_only || form.max_length !== null);

  return (
    <Dialog title="Feed" onClose={onClose}>
      <form
        className="space-y-5"
        onSubmit={(e) => {
          e.preventDefault();
          void run(async () => {
            const { count: _count, unread: _unread, ...changed } = form;
            const saved = await api.setFeedSettings(drive, changed);
            queryClient.setQueryData(feedSettingsKey(drive), saved);
            onSaved?.(saved);
            onClose();
          });
        }}
      >
        <p className="text-sm text-muted">
          Photos and videos one at a time, full screen, in a random order: scroll or swipe for the next.
        </p>
        <Row title="Show the feed in Photos" note="A Feed button on the timeline opens it.">
          <Switch label="Show the feed in Photos" on={form.enabled} onChange={(enabled) => set({ enabled })} />
        </Row>

        <div className="space-y-3 rounded-xl border border-line p-3">
          <Row title="Photos">
            <Switch label="Photos" on={form.photos} disabled={!form.videos} onChange={(photos) => set({ photos })} />
          </Row>
          <Row title="Videos">
            <Switch label="Videos" on={form.videos} disabled={!form.photos} onChange={(videos) => set({ videos })} />
          </Row>
          <Row title="Only upright videos" note="Taller than they are wide, as phones film them.">
            <Switch
              label="Only upright videos"
              on={form.vertical_only}
              disabled={!form.videos}
              onChange={(vertical_only) => set({ vertical_only })}
            />
          </Row>
          <Row title="Longest video">
            <select
              aria-label="Longest video"
              value={form.max_length ?? ""}
              disabled={!form.videos}
              onChange={(e) => set({ max_length: e.target.value ? Number(e.target.value) : null })}
              className="h-9 rounded-lg border border-line bg-paper px-2 text-sm focus:border-accent disabled:opacity-45"
            >
              {/* One set some other way keeps its own row. */}
              {form.max_length !== null && !LENGTHS.some(([s]) => s === form.max_length) && (
                <option value={form.max_length}>{plural(form.max_length, "second")}</option>
              )}
              {LENGTHS.map(([seconds, label]) => (
                <option key={label} value={seconds ?? ""}>
                  {label}
                </option>
              ))}
            </select>
          </Row>
          {filtered && settings.unread > 0 && (
            <p className="text-xs text-muted">
              {plural(settings.unread, "video")} of this drive have no length or shape read yet, so they are left out
              until they have. Saving starts reading them, on the server.
            </p>
          )}
        </div>

        <Folders
          drive={drive}
          title="Only from these folders"
          note="And the folders inside them. None chosen: all of the drive. Folders hidden from Photos stay out unless chosen here."
          folders={form.include}
          add="Add"
          onChange={(include) => set({ include, exclude: form.exclude.filter((f) => !include.includes(f)) })}
        />
        <Folders
          drive={drive}
          title="Never from these folders"
          note="Nor the folders inside them, even in a folder chosen above."
          folders={form.exclude}
          add="Leave out"
          onChange={(exclude) => set({ exclude, include: form.include.filter((f) => !exclude.includes(f)) })}
        />

        <ErrorNote>{error}</ErrorNote>
        <DialogActions>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={busy}>
            {busy ? "Saving…" : "Save"}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  );
}
