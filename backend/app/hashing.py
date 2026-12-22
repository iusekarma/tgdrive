"""Hashing files stored without a content hash, in the background.

New files are hashed as they are uploaded. Those from before that, and
uploads a restart interrupted, are left to this job. A file has to be read
whole for it, so the job only reads: Storage.download hashes any stored file
that is read from start to end, and learns whatever else isn't known of it
from the same read (its date, tags, thumbnail; see Storage.study).

The job is the music tag scanner's (see music/scan.py), with another read. A
file can be gigabytes, so unlike there, one being read when the job is paused,
held or cancelled is dropped, and read again from its start on resume.
"""
from __future__ import annotations

import contextlib
import logging
import time

from . import crypto
from .music.scan import TagScanner
from .storage import Drive, NotFound, Storage, StorageError

#: Seconds a drive's counts are kept while its job runs: counting goes through every file.
COUNTS_KEPT = 15.0

log = logging.getLogger("tgdrive.hashing")


class HashScanner(TagScanner):
    """One job per drive hashing files; see TagScanner."""
    noun = "file"
    parallel = 2

    def __init__(self, store: Storage):
        super().__init__(store)
        self._counts: dict[str, tuple[float, dict]] = {}   # drive id -> (when, counts)

    def counts(self, drive: Drive) -> dict:
        """How many files have no hash (`unhashed`), how many of those could
        be copies (`twins`), and their bytes."""
        job, kept = self.jobs.get(drive.id), self._counts.get(drive.id)
        if job is not None and job.running and kept is not None and time.monotonic() - kept[0] < COUNTS_KEPT:
            return kept[1]
        files = self.store.unhashed(drive)
        twins = [size for _, size, twin in files if twin]
        counts = {"unhashed": {"files": len(files), "size": sum(size for _, size, _ in files)},
                  "twins": {"files": len(twins), "size": sum(twins)}}
        self._counts[drive.id] = (time.monotonic(), counts)
        return counts

    def _stopped(self, drive: Drive) -> bool:
        job = self.jobs.get(drive.id)
        return self.held or job is None or job.paused

    async def read(self, drive: Drive, node_id: str, again: bool = False) -> str:
        store = self.store
        try:
            if store.is_hashed(drive, node_id):
                return "skipped"
            async with contextlib.aclosing(store.download(drive, node_id)) as pieces:
                async for _ in pieces:
                    if self._stopped(drive):
                        return "stopped"
            return "done" if store.is_hashed(drive, node_id) else "failed"
        except NotFound:
            return "skipped"   # deleted, before or meanwhile
        except (crypto.BadKey, StorageError):
            log.error("%s could not be read whole to hash it", node_id, exc_info=True)
            return "failed"
