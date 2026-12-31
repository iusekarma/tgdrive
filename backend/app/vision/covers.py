"""Getting sharper pictures of the faces people are shown by, after they were chosen.

A face is chosen at once, and shown by the small picture every face has. The
larger one takes the photo, or a frame of the video, from the channel: that is
done here, a few at a time, as a task that can be cancelled or tried again. There is
one for each person: whichever face was chosen last. None is kept over a restart; the small picture stays then.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from ..storage import Drive, NotFound
from .people import CoverError, People, Still

log = logging.getLogger("tgdrive.vision")

#: How many are fetched at once.
TOGETHER = 2


@dataclass
class CoverJob:
    drive: Drive
    person: str
    face: str
    still: Still | None
    state: str = "queued"   # queued, running, error
    error: str | None = None
    task: asyncio.Task | None = None


class Covers:
    def __init__(self, people: People):
        self.people = people
        self._jobs: dict[str, CoverJob] = {}   # by person
        self._room = asyncio.Semaphore(TOGETHER)

    def choose(self, drive: Drive, person: str, face: str, still: Still | None) -> str:
        """Shows them by this face. "sharp" if there is a larger picture of it already, "wanted" if one
        is being got now, "small" if there is none to get (`still` gets a video's frame)."""
        self.people.set_cover(drive, person, face)
        self.drop(person)
        found = self.people.cover_now(drive, person, still is not None)
        if found == "wanted":
            self._start(CoverJob(drive, person, face, still))
        return found

    def _start(self, job: CoverJob) -> None:
        job.state, job.error = "queued", None
        self._jobs[job.person] = job
        job.task = asyncio.create_task(self._run(job))

    async def _run(self, job: CoverJob) -> None:
        try:
            async with self._room:
                job.state = "running"
                await self.people.sharpen_cover(job.drive, job.person, job.still)
        except NotFound:   # they are gone
            pass
        except CoverError as e:
            job.state, job.error = "error", str(e)
            return
        except Exception:
            log.exception("a sharper picture of person %s couldn't be got", job.person)
            job.state, job.error = "error", "Something went wrong while getting it"
            return
        if self._jobs.get(job.person) is job:
            del self._jobs[job.person]

    def getting(self, person: str) -> bool:
        job = self._jobs.get(person)
        return job is not None and job.state != "error"

    def job(self, person: str) -> CoverJob | None:
        return self._jobs.get(person)

    def jobs(self) -> list[CoverJob]:
        """Those going on, waiting or failed. Whoever is gone, or shown by another face since, needs none."""
        for job in list(self._jobs.values()):
            if not self.people.shown_by(job.person, job.face):
                self.drop(job.person)
        return list(self._jobs.values())

    def retry(self, person: str) -> bool:
        job = self._jobs.get(person)
        if job is None or job.state != "error":
            return False
        self._start(job)
        return True

    def drop(self, person: str) -> None:
        """Stops getting it, or forgets that it failed: the small one stays."""
        job = self._jobs.pop(person, None)
        if job is not None and job.task is not None:
            job.task.cancel()

    def cancel(self, drive: Drive) -> None:
        for job in list(self._jobs.values()):
            if job.drive.id == drive.id:
                self.drop(job.person)

    async def stop(self) -> None:
        tasks = [j.task for j in self._jobs.values() if j.task is not None]
        for person in list(self._jobs):
            self.drop(person)
        await asyncio.gather(*tasks, return_exceptions=True)
