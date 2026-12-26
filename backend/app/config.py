from __future__ import annotations

import math
import os
from dataclasses import dataclass

from dotenv import load_dotenv


def _idle_seconds(minutes: str) -> float:
    """0 means never."""
    m = float(minutes)
    return 60 * m if m > 0 else math.inf


@dataclass
class Config:
    db_path: str
    transport: str            # "telegram" | "local"
    bot_token: str | None
    chat_id: str | None
    local_dir: str
    backup_passphrase: str | None
    chunk_size: int = 16 * 1024 * 1024
    backup_debounce: float = 300.0
    music_backup_debounce: float = 900.0   # listening history waits longer: a snapshot per song is too many
    vector_backup_debounce: float = 1800.0   # what photos are searched by: big, and can be made again
    session_idle: float = 1800.0        # seconds; infinite: never locks on its own
    cookie_secure: bool = False
    admin_password: str | None = None
    thumb_dir: str | None = None
    thumb_cache_mb: int = 512           # 0 means no limit
    chunk_cache_mb: int = 128           # recently read chunks, kept encrypted in memory; 0 turns it off
    music_cache_dir: str | None = None  # songs played, kept encrypted on disk
    music_cache_mb: int = 2048          # a hard limit; 0 turns the disk cache off
    static_dir: str | None = None       # the built web UI, served at / when set
    pack_small_files: bool = True       # small files share Telegram messages; see Storage
    pack_max_file_mb: float = 4.0       # what counts as small (at most the chunk size)
    pack_wait: float = 5.0              # seconds a pack that isn't full waits for more
    thumb_pack_wait: float = 60.0       # the same for thumbnails, which are in no hurry
    reformat_on_read: bool = True       # rewrite old-format chunks in the new format as they are read
    debug: bool = False                 # show storage internals in the UI, for testing
    ffmpeg: str = "off"                 # video previews made on the server: "auto" (if installed), "on" or "off"
    ffmpeg_after_upload: bool = True    # and for new videos no browser made them of
    torrents: str = "off"               # torrents downloaded with aria2c: "auto" (if installed), "on" or "off"
    torrent_dir: str = "./cache/torrents"   # where torrents download before they are stored
    torrent_upload_limit: str = "0"     # what aria2c may send to peers while downloading ("0": no cap, "50K")
    download_dir: str | None = None     # big downloads from links land here first; None: always straight to Telegram
    parallel_sends: int = 3             # uploads to Telegram at once, whoever asks (see transport/schedule.py)
    upload_parallel: int = 2            # chunks of one file being sent at once
    trash_days: float = 30.0            # items in the trash longer than this are deleted for good; 0: kept until emptied

    vision: str = "off"                 # searching photos by content: "auto" (if its packages are installed), "on" or "off"
    model_dir: str = "./cache/models"   # models downloaded for it
    vision_threads: int = 0             # CPU threads a model may use; 0: half of them

    @property
    def snapshot_mark(self) -> str:
        """The id of the last snapshot this database stored or came from, to
        notice another server writing to the same channel. Next to the
        database, as it belongs to it."""
        return os.path.abspath(self.db_path) + ".snapshot-id"

    @property
    def pack_dir(self) -> str:
        """Small files waiting for their pack. Next to the database, as it
        must survive a restart."""
        return os.path.join(os.path.dirname(os.path.abspath(self.db_path)), "pending")

    @property
    def pack_max_file(self) -> int:
        return int(self.pack_max_file_mb * 1024 * 1024) if self.pack_small_files else 0

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()
        return cls(
            db_path=os.environ.get("TGDRIVE_DB", "./data/tgdrive.db"),
            transport=os.environ.get("TGDRIVE_TRANSPORT", "telegram"),
            bot_token=os.environ.get("TG_BOT_TOKEN"),
            chat_id=os.environ.get("TG_CHAT_ID"),
            local_dir=os.environ.get("TGDRIVE_LOCAL_DIR", "./data/blobs"),
            backup_passphrase=os.environ.get("TGDRIVE_BACKUP_PASSPHRASE") or None,
            chunk_size=int(os.environ.get("TGDRIVE_CHUNK_SIZE", 16 * 1024 * 1024)),
            backup_debounce=float(os.environ.get("TGDRIVE_BACKUP_DEBOUNCE_SECONDS", "300")),
            music_backup_debounce=float(os.environ.get("TGDRIVE_MUSIC_BACKUP_DEBOUNCE_SECONDS", "900")),
            vector_backup_debounce=float(os.environ.get("TGDRIVE_VECTOR_BACKUP_DEBOUNCE_SECONDS", "1800")),
            session_idle=_idle_seconds(os.environ.get("TGDRIVE_SESSION_IDLE_MINUTES") or "30"),
            cookie_secure=os.environ.get("TGDRIVE_COOKIE_SECURE", "false").lower() in ("1", "true", "yes"),
            admin_password=os.environ.get("TGDRIVE_ADMIN_PASSWORD") or None,
            thumb_dir=os.path.join(os.environ.get("TGDRIVE_CACHE_DIR", "./cache"), "thumbs"),
            thumb_cache_mb=int(os.environ.get("TGDRIVE_THUMB_CACHE_MB", "512")),
            chunk_cache_mb=int(os.environ.get("TGDRIVE_CHUNK_CACHE_MB", "128")),
            music_cache_dir=os.path.join(os.environ.get("TGDRIVE_CACHE_DIR", "./cache"), "music"),
            music_cache_mb=int(os.environ.get("TGDRIVE_MUSIC_CACHE_MB", "2048")),
            static_dir=os.environ.get("TGDRIVE_STATIC_DIR") or None,
            pack_small_files=os.environ.get("TGDRIVE_PACK_SMALL_FILES", "true").lower() in ("1", "true", "yes"),
            pack_max_file_mb=float(os.environ.get("TGDRIVE_PACK_MAX_FILE_MB", "4")),
            pack_wait=float(os.environ.get("TGDRIVE_PACK_WAIT_SECONDS", "5")),
            thumb_pack_wait=float(os.environ.get("TGDRIVE_THUMB_PACK_WAIT_SECONDS", "60")),
            reformat_on_read=os.environ.get("TGDRIVE_REFORMAT_ON_READ", "true").lower() in ("1", "true", "yes"),
            debug=os.environ.get("TGDRIVE_DEBUG", "false").lower() in ("1", "true", "yes"),
            ffmpeg=_switch(os.environ.get("TGDRIVE_FFMPEG", "auto")),
            ffmpeg_after_upload=os.environ.get("TGDRIVE_FFMPEG_AFTER_UPLOAD", "true").lower() in ("1", "true", "yes"),
            torrents=_switch(os.environ.get("TGDRIVE_TORRENTS", "auto")),
            torrent_dir=os.environ.get("TGDRIVE_TORRENT_DIR")
            or os.path.join(os.environ.get("TGDRIVE_CACHE_DIR", "./cache"), "torrents"),
            torrent_upload_limit=os.environ.get("TGDRIVE_TORRENT_UPLOAD_LIMIT", "0").strip() or "0",
            trash_days=float(os.environ.get("TGDRIVE_TRASH_DAYS", "30")),
            parallel_sends=max(1, int(os.environ.get("TG_PARALLEL_SENDS", "3"))),
            upload_parallel=max(1, int(os.environ.get("TGDRIVE_UPLOAD_PARALLEL", "2"))),
            download_dir=os.environ.get("TGDRIVE_DOWNLOAD_DIR")
            or os.path.join(os.environ.get("TGDRIVE_CACHE_DIR", "./cache"), "downloads"),
            vision=_switch(os.environ.get("TGDRIVE_VISION", "auto")),
            model_dir=os.environ.get("TGDRIVE_MODEL_DIR")
            or os.path.join(os.environ.get("TGDRIVE_CACHE_DIR", "./cache"), "models"),
            vision_threads=max(0, int(os.environ.get("TGDRIVE_VISION_THREADS", "0"))),
        )

    def make_transport(self):
        if self.transport == "local":
            from .transport.local import LocalTransport
            return LocalTransport(self.local_dir)
        if not self.bot_token or not self.chat_id:
            raise SystemExit("TG_BOT_TOKEN and TG_CHAT_ID must be set")
        from .transport.telegram import TelegramTransport
        return TelegramTransport(self.bot_token, self.chat_id, parallel_sends=self.parallel_sends)


def _switch(value: str) -> str:
    """"on", "off" or "auto", from the ways people write them."""
    return {"1": "on", "true": "on", "yes": "on", "on": "on", "0": "off", "false": "off", "no": "off",
            "off": "off"}.get(value.lower(), "auto")
