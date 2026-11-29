export type VaultStatus = { initialized: boolean; unlocked: boolean; setup_needs_admin: boolean };
export type DriveInfo = { name: string; protected: boolean; unlocked: boolean; webdav: boolean };
/** Whether a drive can be mounted over WebDAV, at `path` on this server. */
export type WebDavStatus = { enabled: boolean; read_only: boolean; created_at: number | null; path: string };
export type Entry = {
  id: string;
  kind: "file" | "dir";
  name: string;
  size: number;
  created_at: number;
  thumb: boolean;
};
/** What is known about a file beyond its name and size; any field may be missing.
 * `modified` is the file's own last-modified time in seconds; `taken` is
 * "YYYY-MM-DD HH:MM:SS" in the camera's local time. */
export type FileInfo = {
  width?: number;
  height?: number;
  duration?: number;
  modified?: number;
  taken?: string;
  camera?: string;
} & SongInfo;
/** A song's own tags. `track` and `disc` are "3" or "3/12". */
export type SongInfo = {
  title?: string;
  artist?: string;
  album?: string;
  album_artist?: string;
  track?: string;
  disc?: string;
  year?: number;
  genre?: string;
};
export type Crumb = { id: string; name: string };
export type Listing = { path: Crumb[]; entries: Entry[] };
/** `path` is the folders above the match, from the top of the drive. */
export type SearchResult = Entry & { path: Crumb[] };
export type SearchResults = { total: number; results: SearchResult[] };
/** The server is waiting to try Telegram again. */
export type UploadWait = {
  reason: "rate_limited" | "unreachable" | "server_error";
  attempt: number;
  attempts: number;
  retry_in: number;
};
/** How a file is stored: `chunks` in all, and `legacy` of them in the old
 * format (sealed whole, so they can't be streamed), which can be rewritten. */
export type ChunkFormats = { chunks: number; legacy: number };
/** ChunkFormats summed over many files, folders' contents included. */
export type ChunkTotals = ChunkFormats & { files: number };
/** Rewriting a drive's old-format chunks, in the background on the server. */
export type ReformatJob = {
  state: "running" | "waiting" | "paused" | "done";
  total: number;
  done: number;
  skipped: number;
  failed: number;
  left: number;
  error: string | null;
  wait: UploadWait | null;
};
/** `legacy`: old-format chunks still in the drive. `job`: the current or last rewrite. */
export type ReformatStatus = { legacy: number; job: ReformatJob | null };
/** `stored` bytes are safe in Telegram; an interrupted upload resumes from there. */
export type UploadStatus =
  | {
      done: false;
      size: number;
      stored: number;
      phase: "idle" | "receiving" | "storing" | "waiting";
      wait: UploadWait | null;
    }
  | { done: true; entry: Entry };
/** An upload left unfinished, e.g. by a closed tab. `path` is the folders it goes in. */
export type UnfinishedUpload = {
  id: string;
  name: string;
  path: Crumb[];
  size: number;
  stored: number;
  modified: number | null;
  active: boolean;
};

/** One upload in the line every device shares, as the tab sending it reports it.
 * `key` is "<tab>:<id>"; `cancel` asks the tab that owns it to stop it. */
export type QueuedUpload = {
  key: string;
  client: string;
  id: number;
  status: "queued" | "uploading" | "finishing" | "retrying" | "offline" | "done" | "error" | "cancelled";
  name: string;
  size: number;
  sent: number;
  stored: number;
  moved: number;
  speed: number | null;
  upload?: string | null;
  note?: string | null;
  until?: number | null;
  wait?: (UploadWait & { until: number }) | null;
  error?: string | null;
  cancel: boolean;
};
/** What changed since `since`; `order` (keys, front of the line first) only if it changed. */
export type UploadLine = {
  epoch: string;
  rev: number;
  resend: boolean;
  items: QueuedUpload[];
  order: string[] | null;
};

/** status 0 = server unreachable, -1 = cancelled by the user.
 * `locked` says what a 401 wants: the master password or a drive's own. */
export class ApiError extends Error {
  status: number;
  locked: "vault" | "drive" | null;
  constructor(status: number, message: string, locked: "vault" | "drive" | null = null) {
    super(message);
    this.status = status;
    this.locked = locked;
  }
}

function lockedOf(body: unknown): "vault" | "drive" | null {
  if (body && typeof body === "object" && "locked" in body) {
    const locked = (body as { locked: unknown }).locked;
    if (locked === "vault" || locked === "drive") return locked;
  }
  return null;
}

let onVaultLocked = () => {};

/** Called whenever the server says the vault is locked (idle timeout, restart). */
export function setVaultLockedHandler(handler: () => void) {
  onVaultLocked = handler;
}

function sentence(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function detailOf(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return sentence(detail);
    if (Array.isArray(detail) && detail.length > 0) {
      const msg = (detail[0] as { msg?: unknown }).msg;
      if (typeof msg === "string") return sentence(msg);
    }
  }
  return fallback;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Can't reach the server. Check that it is running.");
  }
  if (res.status === 204) return undefined as T;
  const data: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const locked = lockedOf(data);
    if (locked === "vault") onVaultLocked();
    throw new ApiError(res.status, detailOf(data, `Request failed (${res.status}).`), locked);
  }
  return data as T;
}

const drivePath = (name: string) => `/drives/${encodeURIComponent(name)}`;

type RecoveryResult = { recovery_key: string | null };

export const api = {
  vault: () => request<VaultStatus>("GET", "/vault"),
  setupVault: (password: string, adminPassword: string) =>
    request<{ recovery_key: string }>("POST", "/vault/setup", { password, admin_password: adminPassword || null }),
  unlockVault: (password: string) => request<unknown>("POST", "/vault/unlock", { password }),
  recoverVault: (recoveryKey: string, newPassword: string) =>
    request<unknown>("POST", "/vault/recover", { recovery_key: recoveryKey, new_password: newPassword }),
  changeVaultPassword: (currentPassword: string, newPassword: string) =>
    request<void>("POST", "/vault/password", { current_password: currentPassword, new_password: newPassword }),

  drives: () => request<DriveInfo[]>("GET", "/drives"),
  /** Without a password the drive opens with the master password. */
  createDrive: (name: string, password: string | null) =>
    request<{ name: string; protected: boolean } & RecoveryResult>("POST", "/drives", { name, password }),
  unlock: (drive: string, password: string) => request<unknown>("POST", `${drivePath(drive)}/unlock`, { password }),
  lock: (drive: string) => request<void>("POST", `${drivePath(drive)}/lock`),
  recover: (drive: string, recoveryKey: string, newPassword: string) =>
    request<unknown>("POST", `${drivePath(drive)}/recover`, { recovery_key: recoveryKey, new_password: newPassword }),
  /** Add (no current), change, or remove (no new) a drive's own password. */
  setDrivePassword: (drive: string, currentPassword: string | null, newPassword: string | null) =>
    request<{ protected: boolean } & RecoveryResult>("POST", `${drivePath(drive)}/password`, {
      current_password: currentPassword,
      new_password: newPassword,
    }),
  renameDrive: (drive: string, name: string) =>
    request<{ name: string }>("POST", `${drivePath(drive)}/rename`, { name }),
  webdav: (drive: string) => request<WebDavStatus>("GET", `${drivePath(drive)}/webdav`),
  /** Turns WebDAV on, or replaces its password. `password` confirms: the drive's own, or the master password. */
  enableWebdav: (drive: string, password: string, readOnly: boolean) =>
    request<WebDavStatus & { password: string }>("POST", `${drivePath(drive)}/webdav`, {
      password,
      read_only: readOnly,
    }),
  disableWebdav: (drive: string) => request<void>("DELETE", `${drivePath(drive)}/webdav`),
  deleteDrive: (drive: string, password: string) => request<void>("POST", `${drivePath(drive)}/delete`, { password }),
  logout: () => request<void>("POST", "/logout"),

  list: (drive: string, parent: string | null) =>
    request<Listing>("GET", `${drivePath(drive)}/nodes${parent ? `?parent=${encodeURIComponent(parent)}` : ""}`),
  /** Every file under the folder `parent` (or the whole drive), subfolders included; no folders. */
  tree: (drive: string, parent: string | null) =>
    request<{ entries: Entry[] }>("GET", `${drivePath(drive)}/tree${parent ? `?parent=${encodeURIComponent(parent)}` : ""}`),
  /** Everything under the folder `parent`, or the whole drive. */
  search: (drive: string, q: string, parent: string | null) =>
    request<SearchResults>(
      "GET",
      `${drivePath(drive)}/search?${new URLSearchParams(parent ? { q, parent } : { q }).toString()}`,
    ),
  /** With `existOk`, a folder already of that name is returned instead of an error. */
  createFolder: (drive: string, parent: string | null, name: string, existOk = false) =>
    request<Entry>("POST", `${drivePath(drive)}/folders`, { name, parent_id: parent, exist_ok: existOk }),
  rename: (drive: string, id: string, name: string) =>
    request<Entry>("PATCH", `${drivePath(drive)}/nodes/${id}`, { name }),
  move: (drive: string, id: string, parent: string | null) =>
    request<Entry>("PATCH", `${drivePath(drive)}/nodes/${id}`, { parent_id: parent }),
  moveMany: (drive: string, ids: string[], parent: string | null) =>
    request<void>("POST", `${drivePath(drive)}/nodes/move`, { ids, parent_id: parent }),
  /** With `modified`, an unfinished upload of the same file is picked up again; `stored` says from where. */
  startUpload: (drive: string, parent: string | null, filename: string, size: number, modified: number) =>
    request<{ id: string; chunk_size: number; stored: number }>("POST", `${drivePath(drive)}/uploads`, {
      filename,
      parent_id: parent,
      size,
      modified,
    }),
  unfinishedUploads: (drive: string) => request<UnfinishedUpload[]>("GET", `${drivePath(drive)}/uploads`),
  uploadStatus: (drive: string, id: string) => request<UploadStatus>("GET", `${drivePath(drive)}/uploads/${id}`),
  cancelUpload: (drive: string, id: string) => request<void>("DELETE", `${drivePath(drive)}/uploads/${id}`),
  /** Reports this tab's changed uploads and gets everyone's; see backend/app/uploadqueue.py. */
  syncUploads: (body: {
    client: string;
    items: object[];
    removed: number[];
    cancel: string[];
    epoch: string | null;
    since: number;
  }) => request<UploadLine>("POST", "/uploads/sync", body),
  /** For a closing tab, so other devices needn't wait for it to time out. */
  leaveUploads: (client: string) =>
    navigator.sendBeacon("/api/uploads/leave", new Blob([JSON.stringify({ client })], { type: "application/json" })),
  /** All or nothing; items may swap names with each other. */
  renameMany: (drive: string, items: { id: string; name: string }[]) =>
    request<void>("POST", `${drivePath(drive)}/nodes/rename`, { items }),
  removeMany: (drive: string, ids: string[]) => request<void>("POST", `${drivePath(drive)}/nodes/delete`, { ids }),

  /** Folders and several items download as one zip: this returns the link to fetch it from. */
  createZip: (drive: string, ids: string[], name: string) =>
    request<{ id: string; url: string }>("POST", `${drivePath(drive)}/zips`, { ids, name }),
  fileUrl: (drive: string, id: string, inline = false) =>
    `/api${drivePath(drive)}/files/${id}${inline ? "?inline=true" : ""}`,
  /** The same file, and the server starts on the chunk holding byte `ahead`, which will be read next. */
  fileUrlAhead: (drive: string, id: string, ahead: number) => `/api${drivePath(drive)}/files/${id}?ahead=${ahead}`,
  /** `length` bytes from `offset`, served as a file called `name` (a file stored uncompressed in a zip). */
  fileSliceUrl: (drive: string, id: string, offset: number, length: number, name: string) =>
    `/api${drivePath(drive)}/files/${id}?${new URLSearchParams({
      inline: "true", offset: String(offset), length: String(length), filename: name,
    })}`,
  /** Read from the database only: never makes the server fetch the file. */
  /** A HEIC image converted to JPEG for viewing (see `isConvertedImage`). */
  previewUrl: (drive: string, id: string) => `/api${drivePath(drive)}/files/${id}/preview`,
  fileInfo: (drive: string, id: string) => request<FileInfo>("GET", `${drivePath(drive)}/files/${id}/info`),
  /** The details of many files at once; folders and ids not found are left out. */
  filesInfo: (drive: string, ids: string[]) =>
    request<Record<string, FileInfo>>("POST", `${drivePath(drive)}/files/info`, { ids }),
  /** Merges what is sent into what is known and returns it all. */
  putFileInfo: (drive: string, id: string, info: FileInfo) =>
    request<FileInfo>("PUT", `${drivePath(drive)}/files/${id}/info`, info),
  thumbnailUrl: (drive: string, id: string) => `/api${drivePath(drive)}/files/${id}/thumbnail`,
  putThumbnail: async (drive: string, id: string, image: Blob) => {
    const res = await fetch(`/api${drivePath(drive)}/files/${id}/thumbnail`, { method: "PUT", body: image });
    if (!res.ok) throw new ApiError(res.status, `Thumbnail upload failed (${res.status}).`);
  },
  /** Forgets the thumbnail, to make a new one. */
  deleteThumbnail: (drive: string, id: string) => request<void>("DELETE", `${drivePath(drive)}/files/${id}/thumbnail`),

  chunkFormats: (drive: string, id: string) =>
    request<ChunkFormats>("GET", `${drivePath(drive)}/files/${id}/chunks`),
  reformat: (drive: string) => request<ReformatStatus>("GET", `${drivePath(drive)}/reformat`),
  /** Rewrites the old-format chunks of these files and folders, or the whole drive (`null`). */
  /** `added`: how many chunks this queued; none when everything there is new already. */
  startReformat: (drive: string, ids: string[] | null) =>
    request<ReformatStatus & { added: number }>("POST", `${drivePath(drive)}/reformat`, { ids }),
  /** Counts for these files and everything under these folders; reads only the database. */
  chunkTotals: (drive: string, ids: string[]) => request<ChunkTotals>("POST", `${drivePath(drive)}/chunks`, { ids }),
  pauseReformat: (drive: string) => request<ReformatStatus>("POST", `${drivePath(drive)}/reformat/pause`),
  resumeReformat: (drive: string) => request<ReformatStatus>("POST", `${drivePath(drive)}/reformat/resume`),
  cancelReformat: (drive: string) => request<void>("DELETE", `${drivePath(drive)}/reformat`),
};

/** Sends `body`, the file from `offset` on, to an upload made with api.startUpload.
 * fetch() cannot report upload progress, so this uses XMLHttpRequest. */
export function sendUpload(
  drive: string,
  id: string,
  offset: number,
  body: Blob,
  onProgress: (loaded: number) => void,
): { promise: Promise<UploadStatus>; abort: () => void } {
  const xhr = new XMLHttpRequest();
  xhr.open("PUT", `/api${drivePath(drive)}/uploads/${id}?offset=${offset}`);
  xhr.setRequestHeader("Content-Type", "application/octet-stream");
  xhr.upload.onprogress = (e) => onProgress(e.loaded);
  const promise = new Promise<UploadStatus>((resolve, reject) => {
    xhr.onload = () => {
      let data: unknown = null;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* non-JSON error body */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as UploadStatus);
      else reject(new ApiError(xhr.status, detailOf(data, `Upload failed (${xhr.status}).`), lockedOf(data)));
    };
    xhr.onerror = () => reject(new ApiError(0, "The connection was lost."));
    xhr.onabort = () => reject(new ApiError(-1, "Upload cancelled."));
  });
  xhr.send(body);
  return { promise, abort: () => xhr.abort() };
}
