"""The server's own downloads (links and torrents), kept in the jobs table so
a restart carries on with them.

Each is sealed with its drive's key: a link can carry cookies, and names
are private. So a job is only read back, and resumed, once its drive is
open again: Storage tells `on_drive_opened` watchers when one is."""
from __future__ import annotations

import json
import logging
import sqlite3
import time

from . import crypto
from .storage import Drive

log = logging.getLogger("tgdrive.jobs")


class JobStore:
    def __init__(self, conn: sqlite3.Connection, kind: str):
        self.conn = conn
        self.kind = kind

    def ids(self) -> set[str]:
        """Every job of this kind kept, whatever drive it is in."""
        return {r[0] for r in self.conn.execute("SELECT id FROM jobs WHERE kind = ?", (self.kind,))}

    def drives(self) -> set[str]:
        """The drives with a job of this kind kept."""
        return {r[0] for r in self.conn.execute("SELECT DISTINCT drive_id FROM jobs WHERE kind = ?", (self.kind,))}

    def add(self, drive: Drive, job_id: str, setup: dict, state: dict) -> None:
        keys = drive.keys
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO jobs (id, kind, drive_id, setup_enc, state_enc, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, self.kind, drive.id, keys.seal_job(job_id, "setup", _pack(setup)),
                 keys.seal_job(job_id, "state", _pack(state)), int(time.time())))

    def set_setup(self, drive: Drive, job_id: str, setup: dict) -> None:
        with self.conn:
            self.conn.execute("UPDATE jobs SET setup_enc = ? WHERE id = ?",
                              (drive.keys.seal_job(job_id, "setup", _pack(setup)), job_id))

    def set_state(self, drive: Drive, job_id: str, state: dict) -> None:
        with self.conn:
            self.conn.execute("UPDATE jobs SET state_enc = ? WHERE id = ?",
                              (drive.keys.seal_job(job_id, "state", _pack(state)), job_id))

    def remove(self, job_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    def load(self, drive: Drive, skip: set[str] = frozenset()) -> list[tuple[str, dict, dict]]:
        """The drive's jobs of this kind, oldest first, as (id, setup, state).
        One that can't be read is logged and dropped."""
        found = []
        for r in self.conn.execute(
                "SELECT id, setup_enc, state_enc FROM jobs WHERE kind = ? AND drive_id = ? ORDER BY created_at, rowid",
                (self.kind, drive.id)).fetchall():
            if r["id"] in skip:
                continue
            try:
                setup = json.loads(drive.keys.open_job(r["id"], "setup", r["setup_enc"]))
                state = json.loads(drive.keys.open_job(r["id"], "state", r["state_enc"]))
            except (crypto.BadKey, ValueError):
                log.warning("dropping a kept %s job that can't be read", self.kind, exc_info=True)
                self.remove(r["id"])
                continue
            found.append((r["id"], setup, state))
        return found


def _pack(data: dict) -> bytes:
    return json.dumps(data, separators=(",", ":")).encode()
