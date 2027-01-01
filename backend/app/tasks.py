"""Every task going on, in one list: the files browsers are uploading, the
server's downloads from links and torrents, rewriting old chunks, reading
music tags, hashing files, making video previews, looking at photos to search
them by content and downloading the model for it, getting a sharper picture of
someone, and what waits to go to Telegram on its
own (small files for their pack, thumbnails, the database snapshot).

Each queue keeps its own rules; this reads them all into one shape and
sends each action back to the queue it belongs to. Each task says which
actions it takes, so the UI needn't know the rules:

    cancel   stop it (a browser upload: ask its tab to)
    pause    stop after what it is doing now, or not start; resume goes on
    resume
    retry    start a failed or cancelled download again, or getting a picture
    dismiss  forget one that stopped
    first    move a waiting task to the front of its line
    now      do what waits for its time (a snapshot) at once

Those started together (files picked together, links pasted together, videos
asked for together, a drive's new videos) say so in their `group`, whose id
takes the same actions, for each of them that takes it now.

`hold(True)` pauses background work, for when Telegram should be left to
what someone is watching or waiting for: rewriting, tag reading, hashing,
video previews and looking at photos stop after what they are doing now, and sends of thumbnails,
preview sheets and rewritten chunks wait. Uploads and downloads someone
asked for go on.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from .storage import NotFound, Storage, StorageError
from .transport import BACKGROUND
from .uploadqueue import ACTIVE, UploadQueue

log = logging.getLogger("tgdrive.tasks")

#: A queue's own states, as one of: running, waiting (to try again), queued,
#: held (by hold), paused, error, done, cancelled.
_LINE_STATES = {"queued": "queued", "uploading": "running", "finishing": "running", "retrying": "waiting",
                "offline": "waiting", "done": "done", "error": "error", "cancelled": "cancelled",
                "interrupted": "error"}
_JOB_STATES = {"queued": "queued", "uploading": "running", "finishing": "running", "retrying": "waiting",
               "done": "done", "error": "error", "cancelled": "cancelled"}
_ACTIVE = frozenset({"running", "waiting", "queued", "held"})


class TaskError(StorageError):
    """An action the task doesn't take, or no longer can."""


def _due_note(seconds: float) -> str:
    return f"In {round(seconds / 60)} min" if seconds >= 120 else f"In {max(1, round(seconds))} s"


class Tasks:
    def __init__(self, store: Storage, uploads: UploadQueue, imports, torrents, reformat, scanner,
                 sheets=None, backup=None, dates=None, hashes=None, vision=None, faces=None, similar=None, vector_backup=None,
                 lengths=None):
        self.store = store
        self.uploads = uploads
        self.imports = imports
        self.torrents = torrents
        self.reformat = reformat
        self.scanner = scanner
        self.sheets = sheets
        self.backup = backup
        self.vector_backup = vector_backup
        #: Reading photos' and videos' dates (photodates.DateScanner).
        self.dates = dates
        #: Hashing files from before uploads were (hashing.HashScanner).
        self.hashes = hashes
        #: Reading videos' lengths (lengths.LengthScanner).
        self.lengths = lengths
        #: Searching photos by what is in them (vision.search.VisionSearch).
        self.vision = vision
        #: What finds faces (vision.finding.FaceFinder).
        self.faces = faces
        #: What finds copies of photos that aren't identical (vision.similar.SimilarPhotos).
        self.similar = similar
        self.held = False

    # --- the list

    def list(self, visible: Callable[[str], bool]) -> dict:
        """Every task, those running first. A task in a drive that isn't
        `visible` (by id: locked) is left out, and only counted in `hidden`."""
        names = self.store.drive_names()
        tasks: list[dict] = []
        hidden = 0

        def add(drive_id: str | None, task: dict) -> None:
            nonlocal hidden
            if drive_id is not None and not visible(drive_id):
                hidden += 1
                return
            tasks.append({"drive": names.get(drive_id) if drive_id else None, "progress": None, "speed": None,
                          "group": None, "note": None, "error": None, **task})

        for u in self.uploads.entries():
            state = _LINE_STATES.get(u["status"], "running")
            actions = ["cancel"] if state in _ACTIVE and not u["cancel"] else []
            if state == "queued":
                actions = ["resume", *actions] if u["paused"] else ["pause", *actions, "first"]
                state = "paused" if u["paused"] else state
            together = u.get("group")
            add(None, {"id": f"upload:{u['key']}", "kind": "upload", "name": u["name"], "state": state,
                       "progress": _bytes(u.get("stored", 0), u.get("size")), "speed": u.get("speed"),
                       "note": "Stopping" if u["cancel"] and u["status"] in ACTIVE else u.get("note"),
                       "group": together and _group("upload", f"{u['client']}:{together['id']}",
                                                    together["name"] or "Files uploaded together"),
                       "error": u.get("error"), "actions": actions})
        for kind, queue in (("import", self.imports), ("torrent", self.torrents)):
            for job in list(queue._jobs.values()):
                d = queue.describe(job)
                state = _JOB_STATES.get(d["status"], "running")
                actions = (["cancel"] if state in _ACTIVE else
                           (["retry"] if state in ("error", "cancelled") else []) + ["dismiss"])
                if kind == "import" and state == "queued":
                    actions = ["resume" if job.paused else "pause", *actions]
                    state = "paused" if job.paused else state
                add(job.drive.id, {"id": f"{kind}:{job.id}", "kind": kind, "name": d["name"], "state": state,
                                   "progress": _bytes(d["stored"], d["size"]), "speed": d["speed"],
                                   "note": d["note"], "error": d["error"], "actions": actions,
                                   "group": job.batch and _group("download", job.batch, "Downloads started together")})
        runners = [("reformat", self.reformat, "pieces"), ("tags", self.scanner, "songs")]
        if self.dates is not None:
            runners.append(("dates", self.dates, "files"))
        if self.hashes is not None:
            runners.append(("hashes", self.hashes, "files"))
        if self.lengths is not None:
            runners.append(("lengths", self.lengths, "videos"))
        if self.vision is not None:
            runners.append(("vision", self.vision.scanner, "files"))
        if self.faces is not None:
            runners += [("faces", self.faces.rough, "files"), ("fullfaces", self.faces.full, "files")]
        if self.similar is not None:
            runners.append(("alike", self.similar.scanner, "photos"))
        for kind, runner, unit in runners:
            for drive_id, job in list(runner.jobs.items()):
                st = job.status()
                if st["state"] == "done":
                    continue
                state = st["state"]
                if state == "paused" and not job.paused and runner.held:
                    state = "held"
                actions = (["pause"] if state in ("running", "waiting") else
                           ["resume"] if state == "paused" else []) + ["cancel"]
                wait = st.get("wait")
                add(drive_id, {"id": f"{kind}:{drive_id}", "kind": kind,
                               "name": {"reformat": "Rewriting old chunks", "tags": "Reading music tags",
                                        "dates": "Reading photo dates", "hashes": "Hashing files",
                                        "lengths": "Reading video lengths",
                                        "vision": "Looking at photos and videos",
                                        "alike": "Looking for similar photos",
                                        "faces": "Looking for faces",
                                        "fullfaces": "Looking for faces in high resolution"}[kind],
                               "state": state, "actions": actions, "error": st["error"],
                               "note": wait and wait["reason"],
                               "progress": {"done": st["done"] + st["skipped"] + st["failed"], "total": st["total"],
                                            "unit": unit}})
        for models in self._models():
            for model in models.list():
                d = model["download"]
                if d is not None and (d["running"] or d["error"]):
                    add(None, {"id": f"model:{model['id']}", "kind": "model", "name": f"Downloading {model['name']}",
                               "state": "running" if d["running"] else "error", "error": d["error"],
                               "progress": _bytes(d["done"], d["total"]),
                               "actions": ["cancel"] if d["running"] else ["retry", "dismiss"]})
        for job in self.faces.covers.jobs() if self.faces is not None else ():
            name = self.faces.people.name_of(job.drive, job.person)
            add(job.drive.id, {"id": f"cover:{job.person}", "kind": "cover",
                               "name": f"Getting a sharper picture of {name or 'someone without a name'}",
                               "state": job.state, "error": job.error,
                               "actions": ["retry", "dismiss"] if job.state == "error" else ["cancel"]})
        if self.sheets is not None:
            for job in self.sheets.jobs():
                if job.state not in ("queued", "working"):
                    continue
                try:
                    name = self.store.stat(job.drive, job.node_id).name
                except (NotFound, StorageError):
                    continue
                state = ("running" if job.state == "working" else "paused" if job.paused else
                         "held" if self.sheets.held else "queued")
                group = job.batch and _group("preview", job.batch, "Video previews" if job.asked else
                                             "Previews of new videos")
                add(job.drive.id, {"id": f"preview:{job.node_id}", "kind": "preview", "name": name, "state": state,
                                   "progress": {"done": round(job.progress * 100), "total": 100, "unit": "%"},
                                   "note": None if job.asked or state != "queued" else "After its upload",
                                   "group": group,
                                   "actions": ["pause", "cancel", "first"] if state == "queued" else
                                              ["pause", "cancel"] if state == "held" else
                                              ["resume", "cancel"] if state == "paused" else ["cancel"]})
        waiting = self.store.waiting_to_send()
        if waiting["files"]:
            add(None, {"id": "packs", "kind": "pack", "name": "Small files waiting for their pack",
                       "state": "running" if waiting["sending"] else "queued", "actions": [],
                       "progress": {"done": 0, "total": waiting["files"], "unit": "files"},
                       "note": f"{waiting['files']} files, {_size(waiting['bytes'])} on the server's disk"})
        if waiting["thumbs"]:
            add(None, {"id": "thumbs", "kind": "thumbs", "name": "Thumbnails waiting to be sent",
                       "state": "held" if self.held else "queued", "actions": [],
                       "progress": {"done": 0, "total": waiting["thumbs"], "unit": "thumbnails"}})
        for task_id, name, backup in (
                ("backup", "Saving the database to the channel", self.backup),
                ("backup:vectors", "Saving what photos are searched by to the channel", self.vector_backup)):
            if backup is None or not (backup.running or backup.dirty or backup.last_error):
                continue
            due = backup.due_in
            error = backup.last_error[1] if backup.last_error else None
            # The vectors are sent as background work: held, they would only wait.
            can = backup.dirty and not backup.running and not (self.held and backup is self.vector_backup)
            add(None, {"id": task_id, "kind": "backup", "name": name,
                       "state": "running" if backup.running else "waiting" if error else "queued",
                       "note": (None if backup.running or due is None else
                                "Waiting for the uploads to finish" if backup.held else _due_note(due)),
                       "error": error, "actions": ["now"] if can else []})
        order = {"running": 0, "waiting": 1, "queued": 2, "held": 3, "paused": 4, "error": 5, "cancelled": 6,
                 "done": 7}
        tasks.sort(key=lambda t: order.get(t["state"], 8))   # stable: each line keeps its order
        return {"held": self.held, "hidden": hidden, "tasks": tasks}

    # --- acting on one

    async def act(self, task_id: str, action: str, visible: Callable[[str], bool]) -> None:
        kind, _, ref = task_id.partition(":")
        if kind == "group":
            return await self._act_together(task_id, action, visible)
        if kind == "upload":
            ok = (self.uploads.cancel(ref) if action == "cancel" else
                  self.uploads.pause(ref, action == "pause") if action in ("pause", "resume") else
                  self.uploads.first(ref) if action == "first" else None)
            if ok is None:
                raise TaskError(f"an upload can't {action}")
            if not ok:
                raise TaskError("that upload isn't waiting or going any more")
            return
        if kind in ("import", "torrent"):
            queue = self.imports if kind == "import" else self.torrents
            job = queue._jobs.get(ref)
            if job is None or not visible(job.drive.id):
                raise NotFound("no such task")
            if action == "cancel":
                await queue.cancel(ref)
            elif action == "retry":
                queue.retry(ref)
            elif kind == "import" and action == "pause":
                queue.pause(ref)
            elif kind == "import" and action == "resume":
                queue.resume(ref)
            elif action == "dismiss":
                await queue.dismiss(ref)
            else:
                raise TaskError(f"a download can't {action}")
            return
        if kind == "backup":
            backup = {"": self.backup, "vectors": self.vector_backup}.get(ref)
            if backup is None:
                raise NotFound("no such task")
            if action != "now":
                raise TaskError(f"a snapshot can't {action}")
            if not backup.now() and not backup.running:
                raise TaskError("there is nothing left to save")
            return
        if kind == "model":
            models = next((m for m in self._models() if ref in m.downloads), None)
            if models is None:
                raise NotFound("no such task")
            if action == "retry":
                models.download(ref)
            elif action in ("cancel", "dismiss"):
                await models.cancel(ref)
            else:
                raise TaskError(f"a model's download can't {action}")
            return
        if kind == "cover" and self.faces is not None:
            job = self.faces.covers.job(ref)
            if job is None or not visible(job.drive.id):
                raise NotFound("no such task")
            if action == "retry":
                if not self.faces.covers.retry(ref):
                    raise TaskError("that is being got already")
            elif action in ("cancel", "dismiss"):
                self.faces.covers.drop(ref)
            else:
                raise TaskError(f"a picture can't {action}")
            return
        runner = {"reformat": self.reformat, "tags": self.scanner, "dates": self.dates,
                  "hashes": self.hashes, "lengths": self.lengths, "vision": self.vision and self.vision.scanner,
                  "alike": self.similar and self.similar.scanner,
                  "faces": self.faces and self.faces.rough, "fullfaces": self.faces and self.faces.full}.get(kind)
        if runner is not None:
            if ref not in runner.jobs or not visible(ref):
                raise NotFound("no such task")
            if action not in ("pause", "resume", "cancel"):
                raise TaskError(f"that can't {action}")
            getattr(runner, action)(ref)
            return
        if kind == "preview" and self.sheets is not None:
            job = self.sheets.job(ref)
            if job is None or not visible(job.drive.id):
                raise NotFound("no such task")
            if action == "cancel":
                self.sheets.cancel(job.drive, ref)
            elif action == "first":
                self.sheets.first(ref)
            elif action == "pause":
                self.sheets.pause(ref)
            elif action == "resume":
                self.sheets.resume(ref)
            else:
                raise TaskError(f"a preview can't {action}")
            return
        raise NotFound("no such task")

    async def _act_together(self, group_id: str, action: str, visible: Callable[[str], bool]) -> None:
        """The action, on each task in the group that takes it now."""
        ids = [t["id"] for t in self.list(visible)["tasks"]
               if t["group"] and t["group"]["id"] == group_id and action in t["actions"]]
        if not ids:
            raise NotFound("no task in that group takes that now")
        if action in ("cancel", "first"):
            # Cancelled from the back, none starts as the one before it ends;
            # moved to the front from the back, they keep their order.
            ids.reverse()
        failed: Exception | None = None
        done = 0
        for task_id in ids:
            try:
                await self.act(task_id, action, visible)
                done += 1
            except (NotFound, StorageError) as e:   # it ended, or started, meanwhile
                failed = e
        if failed is not None and not done:
            raise failed

    def _models(self) -> list:
        """What downloads models."""
        return ([self.vision.models] if self.vision is not None else []) + (
            [self.faces.reader.models] if self.faces is not None else [])

    def hold(self, held: bool) -> None:
        """Pauses background work, or lets it go on; see the module's docstring."""
        self.held = held
        self.reformat.hold(held)
        self.scanner.hold(held)
        if self.dates is not None:
            self.dates.hold(held)
        if self.hashes is not None:
            self.hashes.hold(held)
        if self.lengths is not None:
            self.lengths.hold(held)
        if self.vision is not None:
            self.vision.scanner.hold(held)
        if self.similar is not None:
            self.similar.scanner.hold(held)
        if self.faces is not None:
            self.faces.rough.hold(held)
            self.faces.full.hold(held)
        if self.sheets is not None:
            self.sheets.hold(held)
        gate = getattr(self.store.transport, "sends", None)
        if gate is not None:
            gate.hold(BACKGROUND if held else None)


def _group(kind: str, ref: str, name: str) -> dict:
    return {"id": f"group:{kind}:{ref}", "name": name}


def _bytes(done: int, total: int | None) -> dict:
    return {"done": done or 0, "total": total, "unit": "bytes"}


def _size(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"
