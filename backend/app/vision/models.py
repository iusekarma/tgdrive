"""The models photos can be searched with, those that find faces, and downloading them.

Models aren't part of the app: one is downloaded when it is chosen, into
TGDRIVE_MODEL_DIR. Each file is pinned to a version and checked against its
SHA-256 before it is used, so what runs is what was tested. A download that
was cut off goes on from where it was.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

log = logging.getLogger("tgdrive.vision")

HOST = "https://huggingface.co"
PIECE = 1024 * 1024
#: Tries for one file, each going on from what the last one had.
ATTEMPTS = 5
RETRY_WAIT = 3.0


@dataclass(frozen=True)
class ModelFile:
    path: str     # in the repository
    size: int
    sha256: str
    #: Where it is, if not in the model's repository.
    repo: str = ""
    revision: str = ""


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    about: str
    license: str
    repo: str
    revision: str
    #: By what each is for. To search with: "image", "text" (the same file, if
    #: it does both) and "tokenizer". For faces: "find" and "know".
    files: dict[str, ModelFile]
    #: Of a search by words: what scores less isn't a match (measured on
    #: Flickr8k: things in none of the photos score below it, mostly).
    text_floor: float = 0.2
    #: The same for photos like another.
    like_floor: float = 0.6
    #: How alike two photos must be to be compared by their pixels (see similar.py).
    alike_floor: float = 0.75
    #: How alike two files must be to be listed as similar by that alone. Of 239 photos, 0.88 found all
    #: of their half-size copies, 86% heavily compressed and 95% cropped to 85%, and no two different ones.
    twin_floor: float = 0.88
    #: Numbers in a face's vector.
    vector: int = 0

    @property
    def size(self) -> int:
        return sum(f.size for f in set(self.files.values()))


_TOKENIZER = "6d9109cc838977f3ca94a379eec36aecc7c807e1785cd729660ca2fc0171fb35"
_TINY = ModelFile("onnx/model.onnx", 337222823, "893cc6ae59654fb23d22747d3af35442bab5ed995a493834f65a58fc4af4cf84")

CATALOG = {m.id: m for m in (
    Model("laion", "LAION B/32", "Finds the right photo most often. Uses about 1 GB of memory while it runs.", "MIT",
          "immich-app/ViT-B-32__laion2b-s34b-b79k", "19a057a0fb927cf239541300e74237cd56c7ffe2",
          {"image": ModelFile("visual/model.onnx", 351613724,
                              "b9ce24b91a8c62ef8d40ea786051709c93140104cbf2b6b4a2cc270df3838f9c"),
           "text": ModelFile("textual/model.onnx", 254193396,
                             "48c25be37b352398f2533c9426dab6f9340535e14e46f884cc894236a5060722"),
           "tokenizer": ModelFile("textual/tokenizer.json", 3642073, _TOKENIZER)}),
    Model("tiny", "TinyCLIP 40M", "About twice as fast and half the memory, and a little less accurate. "
          "For small servers.", "MIT",
          "onnx-community/TinyCLIP-ViT-40M-32-Text-19M-LAION400M-ONNX", "737108a175dc6c043d9e64cf738baa91a272f7cb",
          {"image": _TINY, "text": _TINY, "tokenizer": ModelFile("tokenizer.json", 3642073, _TOKENIZER)}),
)}

#: What faces are found and known again with: one model to the user, of two parts.
FACES = {m.id: m for m in (
    Model("faces", "YuNet and SFace", "Finds faces, and tells which are of the same person.", "MIT and Apache 2.0",
          "opencv/face_recognition_sface", "3d7082438a6e4551e840c9b2bb60b71e8da4b524",
          {"find": ModelFile("face_detection_yunet_2023mar.onnx", 232589,
                             "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
                             "opencv/face_detection_yunet", "3cc26e7f1014a5ee5d74a42acee58bafc9d0a310"),
           "know": ModelFile("face_recognition_sface_2021dec.onnx", 38696353,
                             "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79")},
          vector=128),
)}


class ModelError(Exception):
    """A model couldn't be downloaded."""


@dataclass
class Download:
    total: int
    done: int = 0
    error: str | None = None
    task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


class Models:
    """The models of a catalogue on this server's disk."""

    def __init__(self, folder: str, on_ready: Callable[[str], None] = lambda model_id: None,
                 host: str = HOST, transport: httpx.AsyncBaseTransport | None = None,
                 catalogue: dict[str, Model] = CATALOG):
        self.catalogue = catalogue
        self.folder = os.path.abspath(folder)
        self.on_ready = on_ready
        self.host = host
        self._transport = transport
        self.downloads: dict[str, Download] = {}

    def path(self, model: Model, part: str) -> str:
        # The version is in the path, so a newer one never meets an older one's files.
        file = model.files[part]
        return os.path.join(self.folder, model.id, (file.revision or model.revision)[:12], *file.path.split("/"))

    def installed(self, model_id: str) -> bool:
        """Whether every file is here. A file only gets its name once checked."""
        model = self.catalogue[model_id]
        try:
            return all(os.path.getsize(self.path(model, part)) == f.size for part, f in model.files.items())
        except OSError:
            return False

    def list(self) -> list[dict]:
        out = []
        for m in self.catalogue.values():
            d = self.downloads.get(m.id)
            out.append({"id": m.id, "name": m.name, "about": m.about, "license": m.license, "size": m.size,
                        "source": f"{HOST}/{m.repo}", "installed": self.installed(m.id),
                        "download": d and {"done": d.done, "total": d.total, "running": d.running, "error": d.error}})
        return out

    def download(self, model_id: str) -> None:
        """Starts the download, unless it is going or the model is here."""
        current = self.downloads.get(model_id)
        if (current is not None and current.running) or self.installed(model_id):
            return
        d = self.downloads[model_id] = Download(self.catalogue[model_id].size)
        d.task = asyncio.create_task(self._download(self.catalogue[model_id], d))

    async def cancel(self, model_id: str) -> None:
        """Stops the download. What came stays, for it to go on from."""
        d = self.downloads.pop(model_id, None)
        if d is not None and d.running:
            d.task.cancel()
            await asyncio.gather(d.task, return_exceptions=True)

    async def remove(self, model_id: str) -> None:
        """Deletes the model from the disk, a part-way download too."""
        await self.cancel(model_id)
        await asyncio.to_thread(shutil.rmtree, os.path.join(self.folder, self.catalogue[model_id].id), True)

    async def stop(self) -> None:
        for model_id in list(self.downloads):
            await self.cancel(model_id)

    async def _download(self, model: Model, d: Download) -> None:
        try:
            parts = {f.path: part for part, f in model.files.items()}
            os.makedirs(self.folder, exist_ok=True)
            missing = [(self.path(model, part), model.files[part]) for part in parts.values()]
            here = sum(f.size for p, f in missing if os.path.exists(p))
            left = sum(f.size for p, f in missing if not os.path.exists(p)) - sum(
                os.path.getsize(p + ".part") for p, f in missing if os.path.exists(p + ".part"))
            if shutil.disk_usage(self.folder).free < left + 100 * 1024 * 1024:
                raise ModelError("there isn't enough free disk space for it")
            d.done = here
            async with httpx.AsyncClient(timeout=30, follow_redirects=True, transport=self._transport) as client:
                for path, file in missing:
                    if not os.path.exists(path):
                        await self._fetch(client, model, path, file, d)
        except asyncio.CancelledError:
            raise
        except (ModelError, OSError) as e:
            d.error = str(e)
            log.warning("model %s could not be downloaded: %s", model.id, e)
        except Exception:
            d.error = "something went wrong; see the server's log"
            log.warning("model %s could not be downloaded", model.id, exc_info=True)
        else:
            log.info("model %s is downloaded", model.id)
            self.downloads.pop(model.id, None)
            self.on_ready(model.id)

    async def _fetch(self, client: httpx.AsyncClient, model: Model, path: str, file: ModelFile, d: Download) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        part, before = path + ".part", d.done
        url = f"{self.host}/{file.repo or model.repo}/resolve/{file.revision or model.revision}/{file.path}"
        for attempt in range(1, ATTEMPTS + 1):
            try:
                await self._get(client, url, part, file.size, before, d)
                break
            except httpx.HTTPStatusError as e:
                if e.response.status_code < 500 and e.response.status_code != 429:
                    raise ModelError(f"the download was refused ({e.response.status_code})") from None
                problem = f"the download site answered {e.response.status_code}"
            except httpx.HTTPError as e:
                problem = f"the connection failed ({type(e).__name__})"
            if attempt == ATTEMPTS:
                raise ModelError(problem)
            await asyncio.sleep(RETRY_WAIT * attempt)
        if await asyncio.to_thread(_sha256, part) != file.sha256:
            os.remove(part)
            raise ModelError("a file arrived damaged; try again")
        os.replace(part, path)

    @staticmethod
    async def _get(client: httpx.AsyncClient, url: str, part: str, size: int, before: int, d: Download) -> None:
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have > size:
            os.remove(part)
            have = 0
        d.done = before + have
        if have == size:
            return
        async with client.stream("GET", url, headers={"Range": f"bytes={have}-"} if have else {}) as res:
            res.raise_for_status()
            if have and res.status_code != 206:   # it sends the whole file again
                have = 0
                d.done = before
            with open(part, "ab" if have else "wb") as out:
                async for data in res.aiter_bytes(PIECE):
                    have += len(data)
                    if have > size:
                        raise ModelError("the file is bigger than it should be")
                    await asyncio.to_thread(out.write, data)
                    d.done = before + have
        if have < size:
            raise httpx.ReadError("the download ended early")


def _sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()
