"""Finding the faces in pictures, and what each is known again by.

Two small models do it: YuNet finds faces, SFace makes a vector of each, and
those of one person are close. They run in a process of their own (Faces in
worker.py), apart from the one for searching by content, so that either works
without the other. They are downloaded when asked for, as those are.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..storage import Conflict
from .client import Worker, WorkerError, missing_packages
from .models import FACES, Models

if TYPE_CHECKING:
    import numpy as np

MODEL = "faces"
#: Numbers in a row of the worker's answer, before the vector (see worker.py).
_BEFORE = 7
#: The side of a face cut out, as in worker.py.
CUT = 128


@dataclass(frozen=True, eq=False)
class Face:
    #: Where it is: left, top, width and height, as shares of the picture's.
    box: tuple[float, float, float, float]
    #: Its smaller side in pixels, as it was looked at.
    side: float
    #: How sure the model is that it is a face, up to 1.
    sure: float
    #: Of length 1; None if the face is too small to know anyone by.
    vector: "np.ndarray | None"
    #: It cut out with some around it, CUT by CUT pixels of RGB.
    cut: bytes | None = None


class FaceReader:
    def __init__(self, models: Models, worker: Worker, on: bool = True):
        assert models.catalogue is FACES
        self.models = models
        self.worker = worker
        self.lacking = missing_packages() if on else []
        self.available = on and not self.lacking

    @property
    def ready(self) -> bool:
        return self.available and self.models.installed(MODEL)

    def status(self) -> dict:
        return {"available": self.available, "lacking": self.lacking, "ready": self.ready,
                "model": self.models.list()[0]}

    def download(self) -> None:
        if not self.available:
            raise Conflict("finding faces isn't set up on this server")
        self.models.download(MODEL)

    async def remove(self) -> None:
        await self.worker.close()
        await self.models.remove(MODEL)

    async def read(self, pictures: list[bytes], small: bool = False) -> list[list[Face] | None]:
        """The faces in each picture, the largest first; None for one that can't
        be read. `small`: they are thumbnails or a video's frames, not photos,
        and are looked at enlarged. Raises WorkerError."""
        import numpy as np
        if not self.ready:
            raise WorkerError("the model isn't downloaded")
        model = FACES[MODEL]
        files = {part: self.models.path(model, part) for part in model.files}
        bad, data = await self.worker.ask(files, "small" if small else "faces", pictures)
        out: list[list[Face] | None] = [None if i in bad else [] for i in range(len(pictures))]
        numbers = _BEFORE + model.vector
        for at in range(0, len(data), numbers * 4 + CUT * CUT * 3):
            row = np.frombuffer(data, np.float32, numbers, at)
            vector, cut = row[_BEFORE:], at + numbers * 4
            out[int(row[0])].append(Face(tuple(row[1:5].tolist()), float(row[5]), float(row[6]),
                                         vector.copy() if vector.any() else None, data[cut:cut + CUT * CUT * 3]))
        return out

    async def stop(self) -> None:
        await self.models.stop()
        await self.worker.stop()
