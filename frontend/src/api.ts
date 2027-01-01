import { away } from "./activity";

export type VaultStatus = { initialized: boolean; unlocked: boolean; setup_needs_admin: boolean };
export type DriveInfo = { name: string; protected: boolean; unlocked: boolean; webdav: boolean };
/** Whether a drive can be mounted over WebDAV, at `path` on this server. */
export type WebDavStatus = { enabled: boolean; read_only: boolean; created_at: number | null; path: string };
/** A sign-in for music apps (the Subsonic API): an API key, or the drive's password for them. */
export type MusicAccess = {
  id: string;
  kind: "key" | "password";
  name: string | null;
  created_at: number;
  first_used_at: number | null;
  last_used_at: number | null;
  first_address: string | null;
  last_address: string | null;
  /** The app's name, as it gives it. */
  client: string | null;
};
export type MusicAccessList = { keys: MusicAccess[]; password: MusicAccess | null; path: string };
export type Entry = {
  id: string;
  kind: "file" | "dir";
  name: string;
  size: number;
  created_at: number;
  thumb: boolean;
  /** A video with a preview sheet (its level 0, at least). */
  sheet?: boolean;
  /** Starred by the user (not a music star). */
  starred?: boolean;
  /** One couldn't be made of it, because of the file itself: runs over many files leave it out. */
  thumb_failed?: boolean;
  sheet_failed?: boolean;
};
/** A photo or video in the gallery. `at` is when it was taken, last modified
 * or added (`source`); `local` means the camera's own time, given as UTC. */
export type GalleryEntry = Entry & {
  media: "image" | "video";
  at: number;
  source: "taken" | "modified" | "added";
  local: boolean;
  path: Crumb[];
  /** Of a search by content: how good a match it is, and where in a video that is, in seconds. */
  score?: number;
  moment?: number | null;
};
/** One page of the gallery; `months` (in the same order as the entries) only with the first. */
export type GalleryPage = {
  total: number;
  months: { month: string; count: number }[] | null;
  /** How many have no date taken and weren't read for one yet; only with the first page. */
  undated: number | null;
  entries: GalleryEntry[];
};
/** A folder with photos or videos right in it; `id` "root" is the top of the drive. */
export type GalleryFolder = { id: string; name: string; path: Crumb[]; count: number; cover: string; at: number; hidden: boolean };
export type HiddenFolder = { id: string; name: string; path: Crumb[] };
/** One of the feed: a video's length and size where known (0 for a size not known). */
export type FeedEntry = GalleryEntry & { duration: number | null; width: number; height: number };
/** What a feed is of: what is in `folder` at any depth, what `person` is in, what is `starred`; none of them: the settings' choice. */
export type FeedScope = { folder: string | null; person: string | null; starred: boolean };
/** `byFolder`: one folder after another. It and `desc` mean nothing to a shuffle. */
export type FeedOrder = { by: "shuffle" | "date" | "name" | "size"; desc: boolean; byFolder: boolean };
/** What the feed in Gallery shows. `max_length`: seconds, null for any; `include` none: all of the drive.
 * `count`: how many it shows, with these. */
export type FeedSettings = {
  enabled: boolean;
  photos: boolean;
  videos: boolean;
  vertical_only: boolean;
  max_length: number | null;
  include: string[];
  exclude: string[];
  count: number;
  /** Videos of the drive with no length or shape read yet, which `vertical_only` and `max_length` leave out. */
  unread: number;
};
/** `starred`: only what is starred, or in a starred folder. */
export type GalleryQuery = {
  kind?: "image" | "video" | null;
  album?: string | null;
  folder?: string | null;
  starred?: boolean;
  /** Words to find in the names of the files or, outside `folder`, of the folders they are in. */
  q?: string;
  /** Find names close to `q` too. */
  fuzzy?: boolean;
  /** What to find by how it looks, in words; best match first. */
  content?: string;
  /** Finds what looks like this file. */
  like?: string | null;
  /** With either: -1 (weaker matches too) to 1 (only close ones). */
  match?: number;
  /** Only what this person is in. */
  person?: string | null;
  /** Only what is in this folder, at any depth. */
  within?: string | null;
  /** Newest first unless set. */
  oldestFirst?: boolean;
};
/** A model photos can be searched by content with. `download` is null when none is going or failed. */
export type VisionModel = {
  id: string;
  name: string;
  about: string;
  license: string;
  size: number;
  source: string;
  installed: boolean;
  download: { done: number; total: number; running: boolean; error: string | null } | null;
};
/** Searching photos by content on this server. `lacking`: what has to be installed first. */
export type Vision = { available: boolean; lacking: string[]; model: string | null; ready: boolean; models: VisionModel[] };
/** `cover` is the id of the file that shows it, null when it is empty. */
export type PhotoAlbum = { id: string; name: string; count: number; cover: string | null; created_at: number; updated_at: number };
/** A starred item: when it was starred, and the folders it is in. */
export type StarredEntry = Entry & { starred_at: number; path: Crumb[] };
/** An item in the trash: when it was put there, when it goes for good (null: never), and the folders it was in. */
export type TrashEntry = Entry & { trashed_at: number; expires_at: number | null; path: Crumb[] };
/** How a video's preview sheets are laid out; see sheets.ts. */
/** `keyframes`: some frames are the keyframe nearest their moment, not the moment itself. */
export type SheetsInfo = { base: number; levels: number; span: number; w: number; h: number; keyframes?: boolean };
/** The server's work on a video's sheets (with TGDRIVE_FFMPEG): `progress` is
 * 0 to 1, and `info` the file's details as they are now, once it has begun. */
export type SheetsJob = {
  state: "queued" | "working" | "done" | "failed" | "cancelled" | "none";
  progress?: number;
  error?: string;
  info?: FileInfo;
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
  sheets?: SheetsInfo;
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
/** `starred`: whether the folder listed is (never the top of the drive). */
export type Listing = { path: Crumb[]; starred: boolean; entries: Entry[] };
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
/** A file's ChunkFormats, and how it sits in Telegram: `messages` holding its
 * chunks, whether it shares one with other small files (`packed`, with
 * `shared` other files in it) or is still `waiting` on the server to be sent
 * with them. */
export type FileChunks = ChunkFormats & { messages: number; packed: boolean; waiting: boolean; shared: number };
/** Where a thumbnail or a part of a preview sheet is: in a Telegram pack
 * (`telegram`), in the server's local cache, and/or queued to be sent. */
export type DebugSlot = {
  telegram: { chat_id: string; message_id: number; file_id: string; pack_offset: number; pack_length: number } | null;
  cached: boolean;
  cached_bytes: number | null;
  queued: boolean;
};
export type DebugChunk = {
  idx: number;
  format: number;
  size: number;
  sealed_size: number;
  chat_id: string;
  message_id: number;
  file_id: string;
  pack_offset: number | null;
  pack_length: number | null;
  /** Other files with a chunk in the same message. */
  message_shared_with: number;
  in_memory: boolean;
  on_disk: boolean;
  fetching: boolean;
  head_bytes: number;
  reformat_queued: boolean;
};
/** What is stored of a photo or video for searching by content. `state`:
 * "missing" not looked at yet, "outdated" done with another model, "partial" a
 * video done before it had preview frames, "blank" no picture could be read. */
export type DebugVision = {
  enabled: boolean;
  model_in_use: string | null;
  state: "done" | "missing" | "outdated" | "partial" | "blank";
  model: string | null;
  /** Preview frames of a video looked at. */
  frames: number | null;
  vectors: number;
  dimensions: number | null;
  /** Where in a video its frames' vectors are, in seconds. */
  moments: number[];
  sealed_bytes: number | null;
  error: string | null;
};
/** Everything the server stores about a node; only with TGDRIVE_DEBUG. */
export type DebugDetails = {
  drive: { id: string; name: string; protected: boolean };
  node: {
    id: string;
    kind: "file" | "dir";
    name: string;
    parent_id: string | null;
    size: number;
    chunk_size: number | null;
    state: string;
    created_at: number;
    wrapped_key_bytes: number | null;
    name_enc_bytes: number;
    info_enc_bytes: number | null;
  };
  path: Crumb[];
  children?: number;
  info?: FileInfo & Record<string, unknown>;
  info_error?: string;
  chunks?: DebugChunk[];
  formats?: FileChunks | null;
  waiting?: { format: number; size: number; sealed_size: number; path: string; in_current_pack: boolean } | null;
  cached_ranges?: [number, number][];
  upload?: boolean;
  thumbnail?: DebugSlot & { failed: boolean };
  sheets?: (DebugSlot & { level: number; part: number })[];
  reformat: unknown;
  /** null for anything but a photo or video. */
  vision: DebugVision | null;
};
/** What a drive is made of; only with TGDRIVE_DEBUG. See backend/app/drivestats.py. */
export type DriveDebug = {
  drive: { id: string; name: string; protected: boolean };
  created_at: number;
  totals: {
    files: number; folders: number; bytes: number; empty_files: number; empty_folders: number;
    trashed_files: number; trashed_folders: number; trashed_bytes: number; uploading: number;
    deepest: number; largest: number; first_added: number | null; last_added: number | null;
  };
  /** By extension ("" for none), those in the trash left out. `thumbs` to `timed` count files that have it; a .ts too small to be a video is apart. */
  kinds: {
    ext: string; files: number; bytes: number; largest: number; thumbs: number; thumbs_failed: number; previews: number;
    hashed: number; info: number; taken: number; titled: number; timed: number; seconds: number;
  }[];
  sizes: { below: number | null; files: number; bytes: number }[];
  months: { month: string; files: number; bytes: number }[];
  preview_levels: { levels: number; videos: number }[];
  copies: { contents: number; files: number; bytes: number };
  /** Messages: `single` hold a piece of one file, `packs` small files, `pictures` thumbnails, previews and faces. */
  telegram: {
    messages: number; single: number; packs: number; shared_packs: number; pictures: number; chunks: number;
    formats: Record<string, number>; packed_files: number; sealed_bytes: number; thumb_rows: number; sheet_rows: number;
    face_rows: number; picture_bytes: number; chats: { chat_id: string; messages: number }[];
    first_message: number | null; last_message: number | null;
  };
  here: { waiting_files: number; waiting_bytes: number; queued_pictures: number; cached_pictures: number; cached_bytes: number };
  /** `broken`: files whose chunks don't come to their size; the first of them in `files`. */
  trouble: { broken: number; files: { id: string; name: string; size: number; stored: number }[]; info_unreadable: number };
  database: { nodes: number; names: number; info: number; vectors: number; faces: number };
  photos: {
    search_on: boolean; model: string | null; indexed: { model: string; files: number; blank: number }[];
    faces_on: boolean; scanned: number; scanned_full: number; unreadable: number; faces: number; faces_known: number;
    people: number; people_named: number; albums: number; in_albums: number;
  };
  music: { library: boolean; plays: number; playlists: number; starred: number; rated: number };
  starred: number;
  traffic: Traffic & { since: number; served: number };
  reformat: unknown;
};
/** ChunkFormats summed over many files, folders' contents included, with the
 * distinct Telegram `messages` they're in (a pack counts once), how many files
 * are `packed` and how many still `waiting` for their pack. */
/** The given items and everything under them, at any depth. */
export type TreeSize = { files: number; folders: number; size: number };
export type ChunkTotals = ChunkFormats & { files: number; messages: number; packed: number; waiting: number };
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
  /** What it has moved to and from Telegram, and for how long it has run (pauses left out). */
  stats?: Traffic & { seconds: number };
};
/** Counts of what went to and from Telegram: bytes `down` in `requests`, bytes `up` in `sent` messages. */
export type Traffic = { down: number; requests: number; up: number; sent: number };
/** Since the server started: in `total`, and of some files' messages (`served`: bytes of them sent to browsers). TGDRIVE_DEBUG only. */
export type TrafficCounts = { total: Traffic; files: Traffic & { served: number } };
/** One send to or read from Telegram. `what` says what a send is (or, for a
 * read, what its message holds); `chat_id`/`message_id` are known up front for
 * a read and once done for a send. Times are seconds since the epoch. */
export type DebugTransfer = {
  id: number;
  op: "send" | "read";
  size: number;
  done: number;
  what: {
    kind: "chunk" | "pack" | "rewrite" | "rewrite pack" | "combine" | "thumbnails" | "snapshot" | "snapshot part" | "vectors part";
    node?: string;
    nodes?: string[];
    idx?: number;
    count?: number;
    part?: number;
    parts?: number;
  } | null;
  chat_id: string | null;
  message_id: number | null;
  offset: number | null;
  started: number;
  ended: number | null;
  seconds: number;
  speed: number;
  /** "stopped": the reader went away first, which is no failure. */
  error: string | null;
};
export type DebugWait = { at: number; reason: string; seconds: number; attempt: number; attempts: number; error?: string; what: DebugTransfer["what"] };
export type DebugUpload = {
  id: string; size: number; stored: number; chunk: number; chunks: number; ahead: number; phase: string; idle: number;
  wait: { reason: string; retry_in: number; attempt: number; attempts: number } | null;
};
type DebugBackup = { due_in: number | null; held: boolean; error: { at: number; why: string } | null };
/** Everything going on in the server right now. TGDRIVE_DEBUG only. */
export type DebugActivity = {
  now: number;
  started: number;
  total: Traffic;
  failed: number;
  active: DebugTransfer[];
  recent: DebugTransfer[];
  waits: DebugWait[];
  /** Seconds the event loop ran late; `history` in ms, a sample every quarter second. */
  loop: { now: number; worst_minute: number; worst_ever: number; history: number[] } | null;
  /** The send slots every upload to Telegram shares (Telegram only): waiting ones by priority, and any flood wait left. */
  telegram: { slots: number; sending: number; waiting: Record<string, number>; flood_wait: number; api_wait: number } | null;
  storage: {
    chunk_size: number;
    max_blob: number;
    memory_cache: { chunks: number; bytes: number; limit: number; heads: number; head_bytes: number };
    disk_cache: { chunks: number; bytes: number; limit: number } | null;
    thumb_cache: { bytes: number; limit: number | null; waiting: number };
    fetching: number;
    caching_file: string | null;
    pack: { files: number; bytes: number; limit: number; sending: number };
    background: number;
    reformat_queued: number;
    retired: number;
    unsaved: number;
    conflict: boolean;
    /** `parts`: messages it took (more than one when it is bigger than a message holds). */
    snapshot: { at: number; raw: number; bytes: number; parts: number; pack_seconds: number; send_seconds: number } | null;
    /** The last backup of what photos are searched by, kept apart from the snapshot. */
    vectors: { at: number; bytes: number; parts: number } | null;
    uploads: DebugUpload[];
  };
  backup: DebugBackup;
  vector_backup: DebugBackup;
  jobs: {
    imports: Record<string, number>;
    torrents: Record<string, number>;
    sheets: { states: Record<string, number>; current: { node: string; progress: number } | null } | null;
    line: { states: Record<string, number>; tabs: number };
  };
  /** Files named above, by id: `name` only where this device has their drive unlocked. */
  nodes: Record<string, { name: string | null; drive: string | null; size: number | null }>;
};
/** `legacy`: old-format chunks still in the drive. `job`: the current or last rewrite. */
export type ReformatStatus = { legacy: number; job: ReformatJob | null };

/** Files with the same contents, the first uploaded first. */
export type DuplicateGroup = { size: number; entries: SearchResult[] };
/** `total` groups in all; `copies` files could go with one of each kept, freeing `wasted` bytes. */
export type Duplicates = { total: number; copies: number; wasted: number; groups: DuplicateGroup[] };
/** Where duplicates are looked for: in a folder and those in it, or (null) the whole drive. `elsewhere`: with
 * the copies the folder's files have in the rest of the drive. */
export type DuplicateScope = { folder: string | null; elsewhere: boolean };
/** One of a group of files that are alike. */
export type SimilarEntry = SearchResult & { width: number | null; height: number | null; duration: number | null };
/** The best one first. `checked`: one picture, by their pixels; else they look alike. `pairs`: those found alike. */
export type SimilarGroup = { wasted: number; checked: boolean; pairs: [string, string][]; entries: SimilarEntry[] };
/** `ready`: the drive can be searched by content, which this needs. `checks`: photos are compared by their pixels too.
 * `listing`: what looks alike is being worked out. */
export type Similar = {
  available: boolean; lacking: string[]; checks: boolean; ready: boolean; listing: boolean; error: string | null;
  job: ReformatJob | null; task: string; total: number; wasted: number; groups: SimilarGroup[];
};
const scopeQuery = (offset: number, limit: number, { folder, elsewhere }: DuplicateScope) =>
  new URLSearchParams({ offset: `${offset}`, limit: `${limit}`, ...(folder ? { folder, elsewhere: `${elsewhere}` } : {}) }).toString();
/** One of two folders with files in common; an empty `path` is the top of the drive. `copies` of its
 * files are in the other too. `direct`: its subfolders are left out, as the other is in it. `sample`: a
 * few of those only it has. */
export type PairedFolder = { path: Crumb[]; files: number; size: number; copies: number; direct: boolean; sample: Entry[] };
/** `size`: what both have, and `sample` a few of those files. */
export type FolderPair = { size: number; sample: Entry[]; folders: [PairedFolder, PairedFolder] };
/** `common`: contents left out for being in too many folders. */
export type DuplicateFolders = { total: number; common: number; pairs: FolderPair[] };
/** `place`: where in the folder. `new_name`: if it can't keep its own. `kept`: where the file is that this is a copy of. */
export type PlannedFile = Entry & { place: string; new_name?: string | null; kept?: string };
export type PlannedFiles = { files: number; size: number; entries: PlannedFile[] };
/** What a merge would do; the entries are of the first files only. `empties`: the folder merged goes to the trash. */
export type MergePlan = {
  copies: PlannedFiles;
  moves: PlannedFiles & { renamed: number };
  rest: PlannedFiles;
  unhashed: number;
  empties: boolean;
};
/** What a merge did, to undo it. */
export type MergeDone = {
  trashed: string[];
  moved: { id: string; parent_id: string | null; name: string }[];
  made: string[];
};
/** `unhashed`: files with no content hash. `twins`: those that share their size with another file, so could be copies. */
export type HashStatus = {
  unhashed: { files: number; size: number };
  twins: { files: number; size: number };
  job: ReformatJob | null;
};

// --- music library ---------------------------------------------------------------

/** What a drive's music library covers. See backend/app/music/library.py. */
export type MusicSettings = {
  folders: string[];
  artist_separators: string[];
  artist_keep: string[];
  genre_separators: string[];
  /** Seconds; shorter files (when their length is known) aren't songs. */
  min_duration: number;
  /** Bytes; smaller files aren't songs. */
  min_size: number;
  /** A play counts as a listen after this many seconds, or this percent of the song, whichever is less. */
  listen_seconds: number;
  listen_percent: number;
  /** Mixes: the days Top Recents looks back over, and how many songs Supremacy holds. */
  top_recents_days: number;
  mix_length: number;
};
/** Reading songs' tags on the server, in the background. Same shape as ReformatJob. */
export type ScanJob = ReformatJob;
/** Searching a drive's photos by content: of `total` photos and videos, `missing` are still to be
 * looked at and `blank` have no picture to look at. `auto`: new ones are looked at by themselves,
 * rather than when asked for (lookNow). `task` is the job's id among the tasks. */
export type DriveVision = { enabled: boolean; auto: boolean; job: ScanJob | null; task: string | null; total: number; missing: number; blank: number };
/** Finding faces on this server. */
export type Faces = { available: boolean; lacking: string[]; ready: boolean; model: VisionModel };
/** Faces in a drive's photos: as DriveVision, for the look at thumbnails; `photos` are those a `full`
 * look, at the photos themselves, has still to read, on or not. `grouping`: `people` is about to change. */
export type DriveFaces = DriveVision & {
  full: boolean;
  /** The only folders looked in, at any depth; null: the whole drive. */
  folders: string[] | null;
  with_faces: number;
  /** Videos without preview frames to look at. */
  unframed: number;
  photos: { files: number; size: number };
  people: number;
  grouping: boolean;
  full_job: ScanJob | null;
  full_task: string | null;
};
/** Someone in a drive's photos: in `files` for sure, and `maybe` in some more, with only blurry
 * faces there. `sure` false: made of blurry faces mostly, and no one said who they are. `cover` is a
 * face's id, a blurry one only if they have no other; `chosen`: someone chose it, and `sharp`: there is
 * a larger picture of it, or one is on its way (`getting`). `other_names`: what else someone with a name goes by, to find them by. */
export type Person = { chosen: boolean; sharp: boolean; getting: boolean; id: string; name: string | null; other_names: string[]; hidden: boolean; files: number; maybe: number; sure: boolean; cover: string | null };
/** A face in a file. `known`: large enough to be told from others; `nobody`: someone said it is no one to know.
 * `maybe`: blurry, and so only maybe of its person; `seen`: where it was found, the photo itself or less. */
export type FileFace = {
  id: string;
  person: string | null;
  name: string | null;
  nobody: boolean;
  known: boolean;
  moment: number | null;
  maybe: boolean;
  seen: "photo" | "thumbnail" | "video";
};
/** One in a list of many: `file` is the id of the photo or video it is in. */
export type FoundFace = FileFace & { file: string };
export type FoundFile = Entry & { path: Crumb[]; media: "image" | "video" };
/** Which faces to list: those in a folder, at any depth; `loose`, those of no one yet;
 * `unnamed`, those and the ones of someone without a name; someone's;
 * `maybe`, those only maybe of who they are with; `removed`, those said not to be faces, left out otherwise.
 * `order`: by file, the newest first, unless given. */
export type WhichFaces = { folder: string | null; loose?: boolean; unnamed?: boolean; person?: string | null; maybe?: boolean; removed?: boolean; order?: FaceOrder };
/** "alike": those that look alike next to each other; "files_alike": only within each file. */
export type FaceOrder = "files" | "files_alike" | "alike";
export type MusicCounts = {
  songs: number;
  albums: number;
  artists: number;
  genres: number;
  /** Songs whose tags haven't been read yet. */
  untagged: number;
  /** Seconds, all songs together (those whose length is known). */
  duration: number;
};
/** `settings` and `counts` are null when the drive has no library. */
export type MusicOverview = { settings: MusicSettings | null; counts: MusicCounts | null; scan: ScanJob | null };
/** How much of a file is in the server's cache: byte ranges [start, end). */
export type CacheState = { size: number; cached: [number, number][] };

/** A song in the library. Its id is its file's; `folder` is folder names from the library folder down. */
export type Song = {
  id: string;
  name: string;
  size: number;
  created_at: number;
  thumb: boolean;
  parent_id: string | null;
  folder: string[];
  title: string;
  /** As tagged; `artists` is it split, each linked to the artist. */
  artist: string | null;
  artists: { id: string; name: string }[];
  album: string;
  album_id: string;
  album_artist: string | null;
  track: number | null;
  disc: number | null;
  year: number | null;
  genre: string | null;
  genres: string[];
  duration: number | null;
  bitrate: number | null;
  /** Its tags have been read; untagged songs show their file name. */
  tagged: boolean;
  /** Times listened to, and when first and last (unix seconds). */
  plays: number;
  first_played: number | null;
  last_played: number | null;
} & Marks;
/** When it was starred (unix seconds), and its rating, 1 to 5. */
export type Marks = { starred: number | null; rating: number | null };
export type Album = {
  id: string;
  name: string;
  /** The album artist, the one artist all its songs share, or "Various Artists" (with no id). */
  artist: string;
  artist_id: string | null;
  /** It had no album tag: it is its folder, and named after it. */
  from_folder: boolean;
  songs: number;
  year: number | null;
  genres: string[];
  duration: number;
  created_at: number;
  /** A song whose thumbnail is the album's cover. */
  cover: string | null;
};
export type AlbumDetail = Album & Marks & { tracks: Song[] };
export type Artist = { id: string; name: string; songs: number; albums: number; appears_on: number; cover: string | null };
export type ArtistDetail = Artist & Marks & { album_list: Album[]; appears_on_list: Album[]; tracks: Song[] };
export type Genre = { name: string; songs: number; albums: number; cover: string | null };
export type SongSort = "album" | "title" | "artist" | "year" | "added" | "duration" | "plays" | "last_played" | "first_played";
/** What the player tells the server as a song plays. See backend/app/music/history.py. */
export type PlayReport = {
  id: string;
  song: string;
  started_at: number;
  /** Seconds actually heard, not the position. */
  listened: number;
  duration: number | null;
  source: string | null;
  /** Minutes east of UTC. */
  tz: number;
};
/** A play in the history. `song` is null once the file is deleted; `missing` when it left the library. */
export type Play = {
  id: string;
  started_at: number;
  listened: number | null;
  duration: number | null;
  counted: boolean;
  source: string | null;
  client: string | null;
  /** `id` is null, with `path`, for a play imported from Namida that matched no song. */
  song: Song | { id: string | null; name: string; title: string; artist?: string | null; path?: string; missing: true } | null;
};
export type ListenDay = { day: string; plays: number; seconds: number };
export type MusicStats = {
  plays: number;
  seconds: number;
  songs: { song: Song; plays: number; seconds: number }[];
  albums: { album: Album; plays: number; seconds: number }[];
  artists: { artist: Artist; plays: number; seconds: number }[];
  genres: { genre: Genre; plays: number; seconds: number }[];
  days: ListenDay[];
};
/** Unix seconds; `until` is not included. */
export type TimeRange = { since?: number; until?: number };
/** Starred songs, albums and artists, the newest star first. */
export type Starred = { songs: Song[]; albums: (Album & Marks)[]; artists: (Artist & Marks)[] };
export type StarTargets = { songs?: string[]; albums?: string[]; artists?: string[] };
/** One rule of a smart playlist. See backend/app/music/smart.py. */
export type SmartRule =
  | { field: "title" | "artist" | "album" | "album_artist" | "genre"; op: "is" | "is_not" | "contains" | "not_contains"; value: string }
  | { field: "year"; min?: number; max?: number }
  /** Listens in the last `days` (all time when left out). */
  | { field: "plays"; min?: number; max?: number; days?: number }
  /** No listen in the last `days`, never-played songs included. */
  | { field: "not_played"; days: number }
  /** In the library for at most `days`. */
  | { field: "added"; days: number }
  | { field: "rating"; min: number }
  | { field: "starred"; value: boolean };
export type SmartSort = "random" | "title" | "artist" | "album" | "year" | "added" | "plays" | "last_played" | "rating";
export type SmartRules = { match: "all" | "any"; rules: SmartRule[]; sort: SmartSort; desc: boolean; limit: number | null };
/** What a smart playlist's rules would pick: how many, and the first 100. */
export type SmartPreview = { songs: number; duration: number; covers: string[]; tracks: Song[] };
/** A playlist. `songs` counts those in the library now, `missing` those that aren't; `covers` are up to four songs with covers. */
export type Playlist = {
  id: string;
  name: string;
  comment: string | null;
  /** A smart playlist's songs are the ones its `rules` pick now. */
  kind: "manual" | "smart";
  rules: SmartRules | null;
  created_at: number;
  updated_at: number;
  songs: number;
  missing: number;
  duration: number;
  covers: string[];
};
/** `added_at` is null in a smart playlist. */
export type PlaylistDetail = Playlist & { tracks: (Song & { added_at: number | null })[] };
export type PlaylistImport = { playlist: Playlist; entries: number; missing: string[]; ambiguous: string[] };
/**
 * A play queue kept on the server. `index` is the song playing and
 * `position` the seconds into it; `revision` changes with every change.
 * `current`: the one used last, which another device carries on with.
 */
export type QueueSummary = {
  id: string;
  source: string | null;
  label: string | null;
  starred: boolean;
  current: boolean;
  created_at: number;
  updated_at: number;
  used_at: number;
  revision: number;
  count: number;
  index: number;
  position: number;
  duration: number;
  covers: string[];
};
/** With its songs, and while shuffled the song ids in the order it was made in. */
export type QueueDetail = QueueSummary & { songs: Song[]; original: string[] | null };
export type QueueStart = { songs: string[]; original: string[] | null; index: number; position: number; source: string | null; label: string | null };
export type QueueEdit = { songs?: string[]; original?: string[] | null; index?: number; position?: number; starred?: boolean };
/** A mix made from the history (see backend/app/music/mixes.py). `built_at`: when it was made (unix seconds). */
export type Mix = { id: string; name: string; description: string; songs: number; duration: number; covers: string[]; built_at: number };
export type MixDetail = Mix & { tracks: Song[] };
/** The Home page. `listened`: there is any history; `unmatched`: imported plays that matched no song yet. */
export type MusicHome = {
  mixes: Mix[];
  recent: Song[];
  queues: QueueSummary[];
  top_albums: { album: Album; plays: number }[];
  top_artists: { artist: Artist; plays: number }[];
  new_albums: Album[];
  listened: boolean;
  unmatched: number;
};
/** What importing a Namida backup would do, or did (`imported`). See backend/app/music/namida.py. */
export type NamidaReport = {
  plays: { total: number; matched: number; missing: number; ambiguous: number; new: number; first: number | null; last: number | null };
  songs: { total: number; matched: number; missing: number; ambiguous: number; by: { path: number; name: number; details: number } };
  /** Paths that matched no song, or several equally well, most played first. */
  missing: { path: string; plays: number }[];
  ambiguous: { path: string; plays: number }[];
  queues: { total: number; kept: number; new: number; latest: boolean };
  favourites: { total: number; matched: number; new: number };
  playlists: { name: string; songs: number; matched: number; exists: boolean }[];
  /** Namida's daily listening time: days, their seconds, and its lifetime total (which may cover more days). */
  listen_time: { days: number; seconds: number; total: number | null };
  settings: Partial<MusicSettings>;
  settings_changes: Partial<MusicSettings>;
  imported?: { plays: number; queues: number; favourites: number; playlists: number; days: number };
};
/**
 * A song's lyrics, as OpenSubsonic's structured lyrics: synced ones have a
 * `start` (ms) on every line, and `offset` (ms) shows each line that much sooner.
 */
export type Lyrics = {
  lang: string;
  synced: boolean;
  offset?: number;
  displayArtist?: string;
  displayTitle?: string;
  line: { start?: number; value: string }[];
};
/** A year of listening, in the listener's calendar. See backend/app/music/year.py. */
export type YourYear = {
  year: number;
  /** Years with any listens. */
  years: number[];
  plays: number;
  seconds: number;
  /** Days with any music. */
  days: number;
  songs: number;
  albums: number;
  artists: number;
  /** Songs and artists first heard this year. */
  new_songs: number;
  new_artists: number;
  /** Twelve, January first, each with the song listened to most. */
  months: { month: number; plays: number; seconds: number; song: Song | null; song_plays: number }[];
  /** Listens per hour of the day (24) and per weekday (7, Monday first). */
  hours: number[];
  weekdays: number[];
  busiest_day: ListenDay | null;
  /** The longest run of days in a row with listens ("YYYY-MM-DD"). */
  streak: { days: number; from: string; to: string } | null;
  first: { song: Song; at: number } | null;
  top_songs: { song: Song; plays: number }[];
  discoveries: { song: Song; plays: number }[];
  top_albums: { album: Album; plays: number }[];
  top_artists: { artist: Artist; plays: number }[];
  top_genres: { genre: Genre; plays: number }[];
};
export type AlbumSort = "name" | "artist" | "year" | "added";
export type ArtistSort = "name" | "songs" | "albums";
export type MusicSearch = {
  totals: { songs: number; albums: number; artists: number };
  songs: Song[];
  albums: Album[];
  artists: Artist[];
};
/** What a search of a whole drive finds besides files and folders. `photos`: whether the drive has any to search. */
export type LibraryFinds = MusicSearch & {
  totals: MusicSearch["totals"] & { people: number; photo_albums: number };
  photos: boolean;
  people: Person[];
  photo_albums: PhotoAlbum[];
};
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
  /** Passed over in the line until resumed. */
  paused: boolean;
};
/** A file the server is fetching from a link. `sent` is what it has downloaded and
 * `stored` what is safe in Telegram; `size` is null while the site hasn't said. Times are ms since the epoch. */
export type LinkImport = {
  id: string;
  /** A torrent: `url` is its magnet link, and `note` says how the swarm is doing. */
  kind?: "torrent";
  drive: string;
  parent_id: string | null;
  name: string;
  url: string;
  status: "queued" | "uploading" | "finishing" | "retrying" | "done" | "error" | "cancelled";
  size: number | null;
  sent: number;
  stored: number;
  speed: number | null;
  note: string | null;
  until: number | null;
  wait: (Omit<UploadWait, "retry_in"> & { until: number }) | null;
  error: string | null;
  /** Links only: waiting its turn, and not started until resumed. */
  paused?: boolean;
  /** The file's id once stored. */
  entry: string | null;
  /** Links only: how it gets to Telegram, as asked (`mode`), and as the server is doing it (`using`) and why. */
  mode?: ImportMode;
  using?: "disk" | "stream" | null;
  reason?: string | null;
  /** Bytes of it on the server's disk, and whether that is all of it. */
  on_disk?: number;
  complete_on_disk?: boolean;
  /** The link stopped working while what came is still being stored: a new link continues it. */
  link_error?: string | null;
};

export type TaskActionName = "cancel" | "pause" | "resume" | "retry" | "dismiss" | "first" | "now";

/** One task, whatever runs it. `actions` are those it takes now; "first" moves it to the front of its line, "now" does what waits for its time. */
export type Task = {
  id: string;
  kind: "upload" | "import" | "torrent" | "reformat" | "tags" | "dates" | "hashes" | "lengths" | "vision" | "alike" | "faces" | "fullfaces" | "model" | "cover" | "preview" | "pack" | "thumbs" | "backup"
    /** What this tab itself is making (runs.ts); the server doesn't know of these. */
    | "makethumbs" | "makepreviews" | "readsongs";
  /** The drive it is in; null for uploads from browsers and the server's own work. */
  drive: string | null;
  name: string;
  /** "held": background work is paused; "waiting": to try again. */
  state: "running" | "waiting" | "queued" | "held" | "paused" | "error" | "done" | "cancelled";
  progress: { done: number; total: number | null; unit: string } | null;
  /** Bytes a second. */
  speed: number | null;
  note: string | null;
  error: string | null;
  actions: TaskActionName[];
  /** Those started together. Its id takes the same actions, for each of them that takes it now. */
  group: { id: string; name: string } | null;
};

/** `hidden` counts the tasks in locked drives; `held`, whether background work is paused. */
export type TaskList = { held: boolean; hidden: number; tasks: Task[] };

/** "disk": downloaded to the server's disk at full speed while it's stored; "stream": sent on as it arrives. */
export type ImportMode = "auto" | "disk" | "stream";

/** What changed since `since`; `order` (keys, front of the line first) only if it changed.
 * `imports` is every download the server is doing from links, whole each time. */
export type UploadLine = {
  epoch: string;
  rev: number;
  resend: boolean;
  items: QueuedUpload[];
  order: string[] | null;
  imports: LinkImport[];
  /** Whether the server can download torrents (it has aria2c). */
  torrents: boolean;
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

let onDriveLocked = () => {};

/** Called whenever the server says a drive is locked (locked elsewhere, or timed out). */
export function setDriveLockedHandler(handler: () => void) {
  onDriveLocked = handler;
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

/** Asked for by the page itself with nobody there: it doesn't put off the server's idle lock. */
const AUTOMATIC = "X-Tgdrive-Automatic";

/** `keepalive` lets the request finish after the page closes. */
async function request<T>(method: string, path: string, body?: unknown, keepalive = false): Promise<T> {
  let res: Response;
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = body instanceof Blob ? "application/octet-stream" : "application/json";
  if (away()) headers[AUTOMATIC] = "1";
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : body instanceof Blob ? body : JSON.stringify(body),
      keepalive,
    });
  } catch {
    throw new ApiError(0, "Can't reach the server. Check that it is running.");
  }
  if (res.status === 204) return undefined as T;
  const data: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const locked = lockedOf(data);
    if (locked === "vault") onVaultLocked();
    if (locked === "drive") onDriveLocked();
    throw new ApiError(res.status, detailOf(data, `Request failed (${res.status}).`), locked);
  }
  return data as T;
}

/** Thumbnails and preview sheets this tab has sent to the server, counted for TGDRIVE_DEBUG. */
export const sentToServer = { bytes: 0, uploads: 0 };

const drivePath = (name: string) => `/drives/${encodeURIComponent(name)}`;

/** "?a=1&b=2", leaving out what is null or undefined. */
function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const entries = Object.entries(params).filter(([, v]) => v !== null && v !== undefined && v !== "");
  return entries.length ? `?${new URLSearchParams(entries.map(([k, v]) => [k, String(v)]))}` : "";
}

type RecoveryResult = { recovery_key: string | null };

export const api = {
  vault: () => request<VaultStatus>("GET", "/vault"),
  /** Switches from the server's settings: `debug` is TGDRIVE_DEBUG, and
   * `ffmpeg` says the server makes video previews (TGDRIVE_FFMPEG). */
  /** `small_file`: files up to this size are packed together on the server, so several can go at once. */
  features: () => request<{ debug: boolean; ffmpeg: boolean; small_file: number }>("GET", "/features"),
  /** Whether another server sharing the channel has stored a snapshot since
   * this one did (`conflict`), and whether this one has changes not in any
   * snapshot (`unsaved`). */
  snapshot: () =>
    request<{ conflict: boolean; unsaved: boolean; mine: string | null; pinned: string | null }>("GET", "/snapshot"),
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
  /** Which of these files are songs in the music library. */
  songsAmong: (drive: string, ids: string[]) => request<{ songs: Song[] }>("POST", `${drivePath(drive)}/music/songs/among`, { ids }),
  musicAccess: (drive: string) => request<MusicAccessList>("GET", `${drivePath(drive)}/music/access`),
  /** A new API key for music apps. `password` confirms: the drive's own, or the master password. */
  createMusicKey: (drive: string, name: string, password: string) =>
    request<{ key: MusicAccess; secret: string }>("POST", `${drivePath(drive)}/music/access/keys`, { name, password }),
  showMusicKey: (drive: string, id: string, password: string) =>
    request<{ secret: string }>("POST", `${drivePath(drive)}/music/access/keys/${id}/show`, { password }),
  renameMusicKey: (drive: string, id: string, name: string) =>
    request<MusicAccess>("PATCH", `${drivePath(drive)}/music/access/keys/${id}`, { name }),
  revokeMusicKey: (drive: string, id: string) =>
    request<void>("DELETE", `${drivePath(drive)}/music/access/keys/${id}`),
  setMusicPassword: (drive: string, password: string, newPassword: string) =>
    request<MusicAccess>("PUT", `${drivePath(drive)}/music/access/password`, { password, new_password: newPassword }),
  removeMusicPassword: (drive: string) => request<void>("DELETE", `${drivePath(drive)}/music/access/password`),
  deleteDrive: (drive: string, password: string) => request<void>("POST", `${drivePath(drive)}/delete`, { password }),
  logout: () => request<void>("POST", "/logout"),

  list: (drive: string, parent: string | null) =>
    request<Listing>("GET", `${drivePath(drive)}/nodes${parent ? `?parent=${encodeURIComponent(parent)}` : ""}`),
  /** Every file under the folder `parent` (or the whole drive), subfolders included; no folders. */
  tree: (drive: string, parent: string | null) =>
    request<{ entries: Entry[] }>("GET", `${drivePath(drive)}/tree${parent ? `?parent=${encodeURIComponent(parent)}` : ""}`),
  /** Everything under the folder `parent`, or the whole drive; with `fuzzy`, names close to `q` too. */
  searchLibrary: (drive: string, q: string, fuzzy: boolean, limit: number) =>
    request<LibraryFinds>("GET", `${drivePath(drive)}/search/library${query({ q, fuzzy: fuzzy || null, limit })}`),
  search: (drive: string, q: string, parent: string | null, fuzzy: boolean) =>
    request<SearchResults>("GET", `${drivePath(drive)}/search${query({ q, parent, fuzzy: fuzzy || null })}`),
  /** Folders alone, anywhere in the drive. */
  searchFolders: (drive: string, q: string, fuzzy: boolean) =>
    request<SearchResults>("GET", `${drivePath(drive)}/search${query({ q, fuzzy: fuzzy || null, folders: true })}`),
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
  /** Links or curl commands, any number; the server downloads each into the folder. `skipped` says why any line was left out. */
  importLinks: (drive: string, parent: string | null, text: string) =>
    request<{ imports: LinkImport[]; skipped: string[] }>("POST", `${drivePath(drive)}/imports`, { text, parent_id: parent }),
  /** The server downloads what a .torrent file describes, without seeding it afterwards. */
  addTorrent: (drive: string, parent: string | null, file: File) =>
    request<{ imports: LinkImport[]; skipped: string[] }>(
      "PUT",
      `${drivePath(drive)}/torrents${query({ filename: file.name, parent })}`,
      file,
    ),
  /** Changes how a download from a link gets to Telegram; a running one starts over from what's stored. */
  setImportMode: (id: string, mode: ImportMode) => request<void>("POST", `/imports/${id}/mode`, { mode }),
  /** A new link or curl command for the same file, going on from what's already on the server. */
  relinkImport: (id: string, text: string) => request<void>("POST", `/imports/${id}/link`, { text }),
  cancelImport: (id: string) => request<void>("POST", `/imports/${id}/cancel`),
  retryImport: (id: string) => request<void>("POST", `/imports/${id}/retry`),
  dismissImport: (id: string) => request<void>("DELETE", `/imports/${id}`),
  /** Forgets every download from a link that has stopped. */
  /** For a closing tab, so other devices needn't wait for it to time out. */
  leaveUploads: (client: string) =>
    navigator.sendBeacon("/api/uploads/leave", new Blob([JSON.stringify({ client })], { type: "application/json" })),
  /** All or nothing; items may swap names with each other. */
  renameMany: (drive: string, items: { id: string; name: string }[]) =>
    request<void>("POST", `${drivePath(drive)}/nodes/rename`, { items }),
  /** Deletes for good, skipping the trash (and from the trash too). */
  removeMany: (drive: string, ids: string[]) => request<void>("POST", `${drivePath(drive)}/nodes/delete`, { ids }),
  trashMany: (drive: string, ids: string[]) => request<void>("POST", `${drivePath(drive)}/nodes/trash`, { ids }),
  trash: (drive: string, offset: number, limit: number) =>
    request<{ days: number; total: number; entries: TrashEntry[] }>("GET", `${drivePath(drive)}/trash${query({ offset, limit })}`),
  /** Back where they were, or to the top of the drive if that folder is in the trash too. */
  restore: (drive: string, ids: string[]) => request<void>("POST", `${drivePath(drive)}/trash/restore`, { ids }),
  emptyTrash: (drive: string) => request<void>("POST", `${drivePath(drive)}/trash/empty`),
  /** Stars the items, or with `starred` false takes their stars off. */
  starMany: (drive: string, ids: string[], starred = true) =>
    request<void>("POST", `${drivePath(drive)}/nodes/star`, { ids, starred }),
  gallery: (drive: string, q: GalleryQuery, offset: number, limit: number) =>
    request<GalleryPage>(
      "GET",
      `${drivePath(drive)}/gallery${query({ kind: q.kind, album: q.album, folder: q.folder, person: q.person, within: q.within, starred: q.starred || null, q: q.q || null, fuzzy: (q.q && q.fuzzy) || null, content: q.content || null, like: q.like, match: q.match || null, order: q.oldestFirst ? "oldest" : null, offset, limit })}`,
    ),
  vision: () => request<Vision>("GET", "/vision"),
  /** Chooses the model for the server, and downloads it if it isn't there. */
  useVisionModel: (model: string) => request<Vision>("PUT", "/vision", { model }),
  removeVisionModel: (model: string) => request<Vision>("DELETE", `/vision/models/${model}`),
  driveVision: (drive: string) => request<DriveVision>("GET", `${drivePath(drive)}/vision`),
  /** Turning it off deletes what was made of the drive's files. */
  setDriveVision: (drive: string, enabled: boolean) => request<DriveVision>("PUT", `${drivePath(drive)}/vision`, { enabled }),
  makeVisionPreviews: (drive: string) => request<{ queued: number }>("POST", `${drivePath(drive)}/vision/previews`),
  setVisionAuto: (drive: string, auto: boolean) => request<DriveVision>("PATCH", `${drivePath(drive)}/vision`, { auto }),
  /** Looks at all that is still to be, whether or not new files are looked at by themselves. */
  lookAtPhotos: (drive: string) => request<DriveVision>("POST", `${drivePath(drive)}/vision/look`),
  setFacesAuto: (drive: string, auto: boolean) => request<DriveFaces>("PATCH", `${drivePath(drive)}/faces`, { auto }),
  lookForFaces: (drive: string) => request<DriveFaces>("POST", `${drivePath(drive)}/faces/look`),
  faces: () => request<Faces>("GET", "/faces"),
  downloadFacesModel: () => request<Faces>("PUT", "/faces"),
  driveFaces: (drive: string) => request<DriveFaces>("GET", `${drivePath(drive)}/faces`),
  /** Turning it off deletes every face and person found. */
  setDriveFaces: (drive: string, enabled: boolean, full = false, folders: string[] | null = null) =>
    request<DriveFaces>("PUT", `${drivePath(drive)}/faces`, { enabled, full, folders }),
  /** What a `full` look in the folders (null: the whole drive) would have to read. */
  photosForFaces: (drive: string, folders: string[] | null) =>
    request<DriveFaces["photos"]>("GET", `${drivePath(drive)}/faces/photos?${new URLSearchParams((folders ?? []).map((id) => ["folder", id]))}`),
  makeFacePreviews: (drive: string) => request<{ queued: number }>("POST", `${drivePath(drive)}/faces/previews`),
  /** Those in the most files first; `alike`: each followed by whoever left looks most like them.
   * `folder`: only who is in it, at any depth. */
  people: (drive: string, alike = false, folder: string | null = null) =>
    request<{ people: Person[] }>("GET", `${drivePath(drive)}/people${query({ order: alike ? "alike" : null, folder })}`),
  /** How much each person looks like a face or a person, `of`, by their ids. */
  peopleLikeness: (drive: string, of: string) =>
    request<{ likeness: Record<string, number> }>("GET", `${drivePath(drive)}/people/likeness${query({ of })}`),
  updatePerson: (drive: string, id: string, change: { name?: string | null; other_names?: string[]; hidden?: boolean; cover?: string | null }) =>
    request<void>("PATCH", `${drivePath(drive)}/people/${id}`, change),
  /** Shows them by this face, which is theirs then. If there is no `sharp` picture yet, the server is `getting` it
   * from the photo it is in; from a video only with `frame`, from the frame it is in. */
  chooseCover: (drive: string, id: string, face: string, frame = false) => request<{ sharp: boolean; getting: boolean }>("PUT", `${drivePath(drive)}/people/${id}/cover`, { face, frame }),
  /** Forgets who they are and what was said of their faces, which are grouped afresh. */
  forgetPerson: (drive: string, id: string) => request<void>("DELETE", `${drivePath(drive)}/people/${id}`),
  /** `ids` are the same person as `id`, whose name stays. */
  mergePeople: (drive: string, id: string, ids: string[]) =>
    request<void>("POST", `${drivePath(drive)}/people/${id}/merge`, { ids }),
  /** They aren't in these files. */
  removeFromPerson: (drive: string, id: string, ids: string[]) =>
    request<{ removed: number }>("POST", `${drivePath(drive)}/people/${id}/remove`, { ids }),
  fileFaces: (drive: string, id: string) => request<{ faces: FileFace[] }>("GET", `${drivePath(drive)}/files/${id}/faces`),
  /** Every face found, or some of them, in pages. */
  foundFaces: (drive: string, which: WhichFaces, offset: number, limit: number) =>
    request<{ total: number; faces: FoundFace[]; files: FoundFile[] }>(
      "GET",
      `${drivePath(drive)}/faces/found${query({ folder: which.folder, loose: which.loose || null, unnamed: which.unnamed || null, person: which.person, maybe: which.maybe || null, removed: which.removed || null, order: which.order, offset, limit })}`,
    ),
  /** Whose the faces are: a person, someone new by name, or no one to know. */
  assignFaces: (drive: string, faces: string[], whose: { person: string } | { name: string } | null) =>
    request<{ person: string | null }>("POST", `${drivePath(drive)}/faces/assign`, { faces, ...whose }),
  /** Takes back what was said of these faces: they are only maybe this person's again. */
  unsayFaces: (drive: string, faces: string[], person: string) => request<void>("POST", `${drivePath(drive)}/faces/maybe`, { faces, person }),
  /** Reads these photos in full, to see the faces in them better: `queued` of them, those not read yet. */
  checkFaces: (drive: string, files: string[]) => request<{ queued: number }>("POST", `${drivePath(drive)}/faces/check`, { files }),
  /** Looks for faces in these photos and videos afresh: `full`, at the photos themselves and larger frames of the videos.
   * `small`: how many of those `queued` only by thumbnail or preview though; `paused`: they wait, as that job is paused. */
  lookAgain: (drive: string, files: string[], full: boolean) =>
    request<{ queued: number; small: number; paused: boolean }>("POST", `${drivePath(drive)}/faces/again`, { files, full }),
  /** These aren't faces at all: they show nowhere any more, whatever is looked at again. */
  removeFaces: (drive: string, faces: string[]) => request<void>("POST", `${drivePath(drive)}/faces/remove`, { faces }),
  /** Takes that back: they are faces of no one yet. */
  restoreFaces: (drive: string, faces: string[]) => request<void>("POST", `${drivePath(drive)}/faces/restore`, { faces }),
  rejectFaces: (drive: string, faces: string[]) => request<void>("POST", `${drivePath(drive)}/faces/reject`, { faces }),
  /** What every URL of something in the drive starts with. */
  driveBase: (drive: string) => `/api${drivePath(drive)}/`,
  facePictureUrl: (drive: string, face: string, sharp = false) => `/api${drivePath(drive)}/faces/${face}/picture${sharp ? "?sharp=true" : ""}`,
  /** With `person`, only those they are in, with how many of their photos; with `within`, only those in that folder, at any depth. */
  galleryFolders: (drive: string, person: string | null = null, within: string | null = null) =>
    request<{ folders: GalleryFolder[] }>("GET", `${drivePath(drive)}/gallery/folders${query({ person, within })}`),
  galleryHidden: (drive: string) => request<{ folders: HiddenFolder[] }>("GET", `${drivePath(drive)}/gallery/hidden`),
  /** Replaces the folders hidden from the gallery. */
  setGalleryHidden: (drive: string, ids: string[]) =>
    request<{ folders: HiddenFolder[] }>("PUT", `${drivePath(drive)}/gallery/hidden`, { ids }),
  /** The feed, in order or shuffled by `seed`: the same seed, the same order, so pages follow on. */
  galleryFeed: (drive: string, { folder, person, starred }: FeedScope, order: FeedOrder, seed: number, offset: number, limit: number) =>
    request<{ total: number; entries: FeedEntry[] }>("GET", `${drivePath(drive)}/gallery/feed${query({ seed, folder, person, starred, order: order.by, desc: order.desc, by_folder: order.byFolder, offset, limit })}`),
  feedSettings: (drive: string) => request<FeedSettings>("GET", `${drivePath(drive)}/gallery/feed/settings`),
  /** Changes those given; the rest stay. */
  setFeedSettings: (drive: string, changed: Partial<Omit<FeedSettings, "count" | "unread">>) =>
    request<FeedSettings>("PUT", `${drivePath(drive)}/gallery/feed/settings`, changed),
  /** The job reading dates, and how many files in the drive (hidden ones too) still have none read. */
  datesJob: (drive: string) => request<{ job: ScanJob | null; undated: number }>("GET", `${drivePath(drive)}/gallery/dates`),
  /** Reads when every undated photo and video was taken, on the server. */
  readDates: (drive: string) => request<{ job: ScanJob; added: number }>("POST", `${drivePath(drive)}/gallery/dates`, {}),
  cancelDates: (drive: string) => request<void>("DELETE", `${drivePath(drive)}/gallery/dates`),
  /** With `within`, only those with something from that folder, at any depth, by that alone. */
  photoAlbums: (drive: string, within: string | null = null) => request<{ albums: PhotoAlbum[] }>("GET", `${drivePath(drive)}/albums${query({ within })}`),
  photoAlbum: (drive: string, id: string) => request<PhotoAlbum>("GET", `${drivePath(drive)}/albums/${id}`),
  /** With the photos and videos among `ids` in it; `added` says how many. */
  createAlbum: (drive: string, name: string, ids: string[] = []) =>
    request<PhotoAlbum & { added: number }>("POST", `${drivePath(drive)}/albums`, { name, ids }),
  /** `cover_id` null goes back to the newest file. */
  updateAlbum: (drive: string, id: string, changes: { name?: string; cover_id?: string | null }) =>
    request<PhotoAlbum>("PATCH", `${drivePath(drive)}/albums/${id}`, changes),
  deleteAlbum: (drive: string, id: string) => request<void>("DELETE", `${drivePath(drive)}/albums/${id}`),
  /** Only photos and videos go in; `added` counts those new to it. */
  addToAlbum: (drive: string, id: string, ids: string[]) =>
    request<PhotoAlbum & { added: number }>("POST", `${drivePath(drive)}/albums/${id}/add`, { ids }),
  removeFromAlbum: (drive: string, id: string, ids: string[]) =>
    request<PhotoAlbum>("POST", `${drivePath(drive)}/albums/${id}/remove`, { ids }),
  /** Newest star first; items in the trash are left out. */
  starredNodes: (drive: string) => request<{ entries: StarredEntry[] }>("GET", `${drivePath(drive)}/starred`),

  /** Folders and several items download as one zip: this returns the link to fetch it from. */
  createZip: (drive: string, ids: string[], name: string) =>
    request<{ id: string; url: string }>("POST", `${drivePath(drive)}/zips`, { ids, name }),
  fileUrl: (drive: string, id: string, inline = false) =>
    `/api${drivePath(drive)}/files/${id}${inline ? "?inline=true" : ""}`,
  /** The same file, and the server starts on the chunk holding byte `ahead`, which will be read next. */
  /** Starts the server bringing the whole file into its cache (a song once it plays); says how much is there. */
  cacheFile: (drive: string, id: string) => request<CacheState>("POST", `${drivePath(drive)}/files/${id}/cache`),
  cacheState: (drive: string, id: string) => request<CacheState>("GET", `${drivePath(drive)}/files/${id}/cache`),
  /** Starts the server fetching about `length` bytes of the file's start from Telegram, for a read soon. */
  fetchAhead: (drive: string, id: string, length?: number) =>
    request<void>("POST", `${drivePath(drive)}/files/${id}/ahead${query({ length })}`),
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
    sentToServer.bytes += image.size;
    sentToServer.uploads += 1;
  },
  /** Forgets the thumbnail, to make a new one. */
  deleteThumbnail: (drive: string, id: string) => request<void>("DELETE", `${drivePath(drive)}/files/${id}/thumbnail`),
  /** None can be made of the file here, though it can be read. */
  thumbnailFailed: (drive: string, id: string) => request<void>("POST", `${drivePath(drive)}/files/${id}/thumbnail/failed`),
  sheetUrl: (drive: string, id: string, level: number, part: number) =>
    `/api${drivePath(drive)}/files/${id}/sheets/${level}/${part}`,
  putSheet: async (drive: string, id: string, level: number, part: number, image: Blob) => {
    const res = await fetch(`/api${drivePath(drive)}/files/${id}/sheets/${level}/${part}`, { method: "PUT", body: image });
    if (!res.ok) throw new ApiError(res.status, `Preview upload failed (${res.status}).`);
    sentToServer.bytes += image.size;
    sentToServer.uploads += 1;
  },
  /** Which frames of a video to send larger, while its preview is made: those of
   * the first `levels` levels (0: none), at most `side` pixels, and with `thumbnail`
   * the one its thumbnail is of; see sharpframes.ts. */
  beginFrames: (drive: string, id: string) =>
    request<{ levels: number; side: number; thumbnail: boolean }>("POST", `${drivePath(drive)}/files/${id}/frames`),
  /** `place`: its level and which it is there, or that it is the thumbnail's. */
  putFrame: async (drive: string, id: string, place: [level: number, m: number] | "thumbnail", at: number, image: Blob, signal?: AbortSignal) => {
    const res = await fetch(`/api${drivePath(drive)}/files/${id}/frames/${place === "thumbnail" ? place : place.join("/")}?at=${at}`, { method: "PUT", body: image, signal });
    if (!res.ok) throw new ApiError(res.status, `Frame upload failed (${res.status}).`);
    sentToServer.bytes += image.size;
    sentToServer.uploads += 1;
  },
  endFrames: (drive: string, id: string) => request<void>("POST", `${drivePath(drive)}/files/${id}/frames/done`),
  /** Forgets a video's preview sheets, and what its details say of them. */
  deleteSheets: (drive: string, id: string) => request<void>("DELETE", `${drivePath(drive)}/files/${id}/sheets`),
  /** Has the server make a video's sheets, up to `levels` (all when left out). */
  askSheets: (drive: string, id: string, levels?: number, exact = false) =>
    request<SheetsJob>("POST", `${drivePath(drive)}/files/${id}/sheets/make`, { levels: levels ?? null, exact }),
  /** The same for many, as one group of tasks; `legacy` are those left out, stored in the old format. */
  askManySheets: (drive: string, ids: string[], levels: number, exact: boolean, again: boolean) =>
    request<{ group: string; queued: number; legacy: string[]; failed: string[] }>("POST", `${drivePath(drive)}/sheets/make`, { ids, levels, exact, again }),
  sheetsJob: (drive: string, id: string) => request<SheetsJob>("GET", `${drivePath(drive)}/files/${id}/sheets/make`),
  /** This tab is still to make these new videos' sheets: the server leaves them to it for now. */
  claimSheets: (drive: string, ids: string[]) => request<void>("POST", `${drivePath(drive)}/sheets/claim`, { ids }),
  cancelSheetsJob: (drive: string, id: string) =>
    request<void>("DELETE", `${drivePath(drive)}/files/${id}/sheets/make`),

  /** Every task going on, in one list; see backend/app/tasks.py. */
  tasks: () => request<TaskList>("GET", "/tasks"),
  taskAction: (id: string, action: TaskActionName) => request<void>("POST", "/tasks/action", { id, action }),
  /** Pauses background work (rewriting, tag reading, video previews), or lets it go on. */
  holdTasks: (held: boolean) => request<{ held: boolean }>("POST", "/tasks/hold", { held }),

  /** Only when the server runs with TGDRIVE_DEBUG; 404 otherwise. */
  traffic: (drive: string, ids: string[]) => request<TrafficCounts>("POST", `${drivePath(drive)}/traffic`, { ids }),
  /** Only when the server runs with TGDRIVE_DEBUG; 404 otherwise. */
  debugActivity: () => request<DebugActivity>("GET", "/debug/activity"),
  /** Only when the server runs with TGDRIVE_DEBUG; 404 otherwise. */
  debugDetails: (drive: string, id: string) =>
    request<DebugDetails>("GET", `${drivePath(drive)}/nodes/${id}/debug`),
  /** Only when the server runs with TGDRIVE_DEBUG; 404 otherwise. */
  debugDrive: (drive: string) => request<DriveDebug>("GET", `${drivePath(drive)}/debug`),
  /** Has the server read what is missing of every file in the drive; `added` says how many. Only with TGDRIVE_DEBUG. */
  readMissing: (drive: string, what: "dates" | "songs" | "lengths") =>
    request<{ added: number }>("POST", `${drivePath(drive)}/debug/read`, { what }),
  chunkFormats: (drive: string, id: string) =>
    request<FileChunks>("GET", `${drivePath(drive)}/files/${id}/chunks`),
  reformat: (drive: string) => request<ReformatStatus>("GET", `${drivePath(drive)}/reformat`),
  /** Rewrites the old-format chunks of these files and folders, or the whole drive (`null`). */
  /** `added`: how many chunks this queued; none when everything there is new already. */
  startReformat: (drive: string, ids: string[] | null) =>
    request<ReformatStatus & { added: number }>("POST", `${drivePath(drive)}/reformat`, { ids }),
  /** Counts for these files and everything under these folders; reads only the database. */
  /** Counts and bytes for these items and everything under these folders; reads only the database. */
  treeSize: (drive: string, ids: string[]) => request<TreeSize>("POST", `${drivePath(drive)}/sizes`, { ids }),
  chunkTotals: (drive: string, ids: string[]) => request<ChunkTotals>("POST", `${drivePath(drive)}/chunks`, { ids }),
  pauseReformat: (drive: string) => request<ReformatStatus>("POST", `${drivePath(drive)}/reformat/pause`),
  resumeReformat: (drive: string) => request<ReformatStatus>("POST", `${drivePath(drive)}/reformat/resume`),
  cancelReformat: (drive: string) => request<void>("DELETE", `${drivePath(drive)}/reformat`),

  /** The `limit` groups that waste the most. */
  duplicates: (drive: string, offset: number, limit: number, scope: DuplicateScope) =>
    request<Duplicates>("GET", `${drivePath(drive)}/duplicates?${scopeQuery(offset, limit, scope)}`),
  /** Refused, with nothing moved, if no copy of one of them would be left. */
  trashDuplicates: (drive: string, ids: string[]) =>
    request<void>("POST", `${drivePath(drive)}/duplicates/trash`, { ids }),
  /** `closeness`: from -1, looser, to 1. */
  similarFiles: (drive: string, offset: number, limit: number, closeness: number, scope: DuplicateScope) =>
    request<Similar>("GET", `${drivePath(drive)}/similar?${scopeQuery(offset, limit, scope)}&closeness=${closeness}`),
  findSimilar: (drive: string) => request<unknown>("POST", `${drivePath(drive)}/similar/look`),
  /** Refused, with nothing moved, if that would leave none of a group. */
  trashSimilar: (drive: string, ids: string[], closeness: number) =>
    request<void>("POST", `${drivePath(drive)}/similar/trash?closeness=${closeness}`, { ids }),
  /** `ids` aren't like `others`, or (not `apart`) may be after all. */
  setApart: (drive: string, ids: string[], others: string[], apart: boolean) =>
    request<void>("POST", `${drivePath(drive)}/similar/apart`, { ids, others, apart }),
  /** The `limit` pairs of folders that share the most. */
  duplicateFolders: (drive: string, offset: number, limit: number, scope: DuplicateScope) =>
    request<DuplicateFolders>("GET", `${drivePath(drive)}/duplicates/folders?${scopeQuery(offset, limit, scope)}`),
  planMerge: (drive: string, source: string | null, target: string | null, move: boolean) =>
    request<MergePlan>("POST", `${drivePath(drive)}/duplicates/folders/plan`, { source, target, move }),
  /** Files `target` has too go to the trash; the others move there, or without `move` stay. */
  mergeFolders: (drive: string, source: string | null, target: string | null, move: boolean) =>
    request<MergeDone>("POST", `${drivePath(drive)}/duplicates/folders/merge`, { source, target, move }),
  undoMerge: (drive: string, done: MergeDone) =>
    request<void>("POST", `${drivePath(drive)}/duplicates/folders/undo`, done),
  hashes: (drive: string) => request<HashStatus>("GET", `${drivePath(drive)}/hashes`),
  /** Hashes the files that could be copies, or with `all` every file that has no hash. */
  startHashes: (drive: string, all: boolean) => request<HashStatus>("POST", `${drivePath(drive)}/hashes`, { all }),
  pauseHashes: (drive: string) => request<HashStatus>("POST", `${drivePath(drive)}/hashes/pause`),
  resumeHashes: (drive: string) => request<HashStatus>("POST", `${drivePath(drive)}/hashes/resume`),
  cancelHashes: (drive: string) => request<void>("DELETE", `${drivePath(drive)}/hashes`),

  music: (drive: string) => request<MusicOverview>("GET", `${drivePath(drive)}/music`),
  /** Creates the library, or replaces its settings. */
  saveMusic: (drive: string, settings: MusicSettings) =>
    request<MusicOverview>("PUT", `${drivePath(drive)}/music`, settings),
  /** Turns the library off; the songs stay where they are. */
  removeMusic: (drive: string) => request<void>("DELETE", `${drivePath(drive)}/music`),
  songs: (drive: string, params: { q?: string; fuzzy?: boolean; artist?: string; album?: string; genre?: string; sort?: SongSort; desc?: boolean; offset?: number; limit?: number }) =>
    request<{ total: number; songs: Song[] }>("GET", `${drivePath(drive)}/music/songs${query(params)}`),
  albums: (drive: string, params: { q?: string; artist?: string; genre?: string; sort?: AlbumSort; desc?: boolean; offset?: number; limit?: number }) =>
    request<{ total: number; albums: Album[] }>("GET", `${drivePath(drive)}/music/albums${query(params)}`),
  album: (drive: string, id: string) => request<AlbumDetail>("GET", `${drivePath(drive)}/music/albums/${encodeURIComponent(id)}`),
  artists: (drive: string, params: { q?: string; sort?: ArtistSort; desc?: boolean; offset?: number; limit?: number }) =>
    request<{ total: number; artists: Artist[] }>("GET", `${drivePath(drive)}/music/artists${query(params)}`),
  artist: (drive: string, id: string) => request<ArtistDetail>("GET", `${drivePath(drive)}/music/artists/${encodeURIComponent(id)}`),
  genres: (drive: string) => request<{ genres: Genre[] }>("GET", `${drivePath(drive)}/music/genres`),
  searchMusic: (drive: string, q: string, fuzzy: boolean, limit = 20) =>
    request<MusicSearch>("GET", `${drivePath(drive)}/music/search${query({ q, fuzzy: fuzzy || null, limit })}`),
  reportPlay: (drive: string, report: PlayReport) =>
    request<{ id: string; counted: boolean; listened_ms: number | null }>("POST", `${drivePath(drive)}/music/plays`, report),
  /** The same, for a page that is closing: the browser sends it even as the page goes. */
  reportPlayOnExit: (drive: string, report: PlayReport) =>
    navigator.sendBeacon(`/api${drivePath(drive)}/music/plays`, new Blob([JSON.stringify(report)], { type: "application/json" })),
  removePlay: (drive: string, id: string, tz: number) =>
    request<void>("DELETE", `${drivePath(drive)}/music/plays/${encodeURIComponent(id)}${query({ tz })}`),
  history: (drive: string, params: TimeRange & { after?: string; order?: "newest" | "oldest"; limit?: number }) =>
    request<{ plays: Play[]; next: string | null }>("GET", `${drivePath(drive)}/music/history${query(params)}`),
  listenDays: (drive: string, params: TimeRange & { tz: number }) =>
    request<{ days: ListenDay[] }>("GET", `${drivePath(drive)}/music/days${query(params)}`),
  musicStats: (drive: string, params: TimeRange & { tz: number; limit?: number }) =>
    request<MusicStats>("GET", `${drivePath(drive)}/music/stats${query(params)}`),
  /** Reads tags on the server: these songs, or every song that has none (`null`). `again` re-reads. */
  startScan: (drive: string, ids: string[] | null, again = false) =>
    request<{ job: ScanJob; added: number }>("POST", `${drivePath(drive)}/music/scan`, { ids, again }),
  pauseScan: (drive: string) => request<{ job: ScanJob | null }>("POST", `${drivePath(drive)}/music/scan/pause`),
  resumeScan: (drive: string) => request<{ job: ScanJob | null }>("POST", `${drivePath(drive)}/music/scan/resume`),
  cancelScan: (drive: string) => request<void>("DELETE", `${drivePath(drive)}/music/scan`),

  starred: (drive: string) => request<Starred>("GET", `${drivePath(drive)}/music/starred`),
  star: (drive: string, targets: StarTargets) => request<void>("POST", `${drivePath(drive)}/music/star`, targets),
  unstar: (drive: string, targets: StarTargets) => request<void>("POST", `${drivePath(drive)}/music/unstar`, targets),
  /** 1 to 5 for a song, album or artist; 0 takes the rating away. */
  rate: (drive: string, id: string, rating: number) =>
    request<void>("PUT", `${drivePath(drive)}/music/ratings/${encodeURIComponent(id)}`, { rating }),

  playlists: (drive: string) => request<{ playlists: Playlist[] }>("GET", `${drivePath(drive)}/music/playlists`),
  playlist: (drive: string, id: string) => request<PlaylistDetail>("GET", `${drivePath(drive)}/music/playlists/${id}`),
  createPlaylist: (drive: string, name: string, songs: string[] = [], comment: string | null = null) =>
    request<PlaylistDetail>("POST", `${drivePath(drive)}/music/playlists`, { name, songs, comment }),
  /** An empty comment removes it. */
  createSmartPlaylist: (drive: string, name: string, rules: SmartRules, comment: string | null = null) =>
    request<PlaylistDetail>("POST", `${drivePath(drive)}/music/playlists`, { name, rules, comment }),
  /** What these rules would pick, without making a playlist. */
  previewSmart: (drive: string, rules: SmartRules) =>
    request<SmartPreview>("POST", `${drivePath(drive)}/music/playlists/preview`, rules),
  editPlaylist: (drive: string, id: string, edit: { name?: string; comment?: string | null; rules?: SmartRules }) =>
    request<PlaylistDetail>("PATCH", `${drivePath(drive)}/music/playlists/${id}`, edit),
  /** Replaces its songs: to move or remove them. */
  setPlaylistSongs: (drive: string, id: string, songs: string[]) =>
    request<PlaylistDetail>("PUT", `${drivePath(drive)}/music/playlists/${id}/songs`, { songs }),
  addToPlaylist: (drive: string, id: string, songs: string[], position?: number) =>
    request<Playlist>("POST", `${drivePath(drive)}/music/playlists/${id}/songs`, { songs, position }),
  deletePlaylist: (drive: string, id: string) => request<void>("DELETE", `${drivePath(drive)}/music/playlists/${id}`),
  playlistM3uUrl: (drive: string, id: string) => `/api${drivePath(drive)}/music/playlists/${id}/m3u`,
  importPlaylist: (drive: string, name: string, text: string) =>
    request<PlaylistImport>("POST", `${drivePath(drive)}/music/playlists/import`, { name, text }),

  currentQueue: (drive: string) => request<{ queue: QueueDetail | null }>("GET", `${drivePath(drive)}/music/queue`),
  queues: (drive: string, params: { offset?: number; limit?: number } = {}) =>
    request<{ total: number; queues: QueueSummary[] }>("GET", `${drivePath(drive)}/music/queues${query(params)}`),
  queue: (drive: string, id: string) => request<QueueDetail>("GET", `${drivePath(drive)}/music/queues/${id}`),
  /** Playback started from a source; the same source as the current queue replaces its songs. */
  startQueue: (drive: string, start: QueueStart) =>
    request<QueueSummary>("POST", `${drivePath(drive)}/music/queues`, start),
  editQueue: (drive: string, id: string, edit: QueueEdit, keepalive = false) =>
    request<QueueSummary>("PATCH", `${drivePath(drive)}/music/queues/${id}`, edit, keepalive),
  resumeQueue: (drive: string, id: string) =>
    request<QueueDetail>("POST", `${drivePath(drive)}/music/queues/${id}/resume`),
  deleteQueue: (drive: string, id: string) => request<void>("DELETE", `${drivePath(drive)}/music/queues/${id}`),

  /** `playing`: the song this player plays, for Supremacy. `refresh` makes the mixes again. */
  lyrics: (drive: string, song: string) =>
    request<{ lyrics: Lyrics[] }>("GET", `${drivePath(drive)}/music/lyrics/${encodeURIComponent(song)}`),
  yourYear: (drive: string, year: number, tz: number) =>
    request<YourYear>("GET", `${drivePath(drive)}/music/year/${year}${query({ tz })}`),
  musicHome: (drive: string, params: { tz: number; playing?: string | null; refresh?: boolean }) =>
    request<MusicHome>("GET", `${drivePath(drive)}/music/home${query(params)}`),
  mix: (drive: string, id: string, params: { tz: number; playing?: string | null }) =>
    request<MixDetail>("GET", `${drivePath(drive)}/music/mixes/${encodeURIComponent(id)}${query(params)}`),
  similar: (drive: string, id: string, count = 50) =>
    request<{ song: Song; songs: Song[] }>("GET", `${drivePath(drive)}/music/similar/${encodeURIComponent(id)}${query({ count })}`),
  /** Without `commit`, only reports what importing would do. `prefix`: folders the drive has above Namida's paths. */
  importNamida: (drive: string, backup: File, params: { commit: boolean; prefix: string; settings: boolean }) =>
    request<NamidaReport>("POST", `${drivePath(drive)}/music/import/namida${query(params)}`, backup),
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
