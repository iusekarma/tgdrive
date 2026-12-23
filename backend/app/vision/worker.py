"""The process a model runs in. Started by client.py, by its path; it uses
nothing of the app.

A process of its own because a model takes hundreds of MB, which only a
process ending gives back, and so that one that crashes or runs out of memory
doesn't take the server with it. It is given no keys, passwords or names:
only pictures or words, over its input, and answers over its output.

A message is the length of a JSON header (4 bytes, big-endian), the header,
and then the bytes of the parts it lists in `sizes`. It ends when its input does.

    {"op": "images", "sizes": [...]}  each part a picture
    {"op": "text", "sizes": [n]}      UTF-8
    -> {"ok": true, "bad": [indexes of pictures that can't be read], "sizes": [n]}
       float32 vectors of length 1, one a picture, a bad one's all zeros
    -> {"ok": false, "error": "..."}
"""
from __future__ import annotations

import json
import os
import struct
import sys
from io import BytesIO

import numpy as np
import onnxruntime as ort
from PIL import Image
from tokenizers import Tokenizer

SIDE = 224      # the square CLIP looks at
TOKENS = 77     # the most it reads
BATCH = 8
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)


def pixels(picture: bytes) -> np.ndarray:
    """A picture as CLIP takes it: its shorter side at 224, cut square from the middle."""
    with Image.open(BytesIO(picture)) as im:
        im = im.convert("RGB")
    scale = SIDE / min(im.size)
    im = im.resize((max(SIDE, round(im.width * scale)), max(SIDE, round(im.height * scale))), Image.Resampling.BICUBIC)
    left, top = (im.width - SIDE) // 2, (im.height - SIDE) // 2
    im = im.crop((left, top, left + SIDE, top + SIDE))
    return ((np.asarray(im, np.float32) / 255 - MEAN) / STD).transpose(2, 0, 1)


class Clip:
    def __init__(self, files: dict[str, str], threads: int):
        self.files = files
        self.threads = threads
        self._sessions: dict[str, ort.InferenceSession] = {}
        self._tokenizer = None

    def _session(self, half: str) -> ort.InferenceSession:
        """Each half is loaded when first used; they may be the same file."""
        path = self.files[half]
        if path not in self._sessions:
            options = ort.SessionOptions()
            options.intra_op_num_threads = self.threads
            options.log_severity_level = 3
            self._sessions[path] = ort.InferenceSession(path, options, providers=["CPUExecutionProvider"])
        return self._sessions[path]

    def images(self, batch: np.ndarray) -> np.ndarray:
        session = self._session("image")
        if session.get_inputs()[0].shape[0] == 1:   # made to take one at a time
            return np.concatenate([self._run(session, "image", one[None], np.array([[0]])) for one in batch])
        return np.concatenate([self._run(session, "image", batch[i:i + BATCH], np.array([[0]]))
                               for i in range(0, len(batch), BATCH)])

    def text(self, words: str) -> np.ndarray:
        if self._tokenizer is None:
            tokenizer = Tokenizer.from_file(self.files["tokenizer"])
            # From tokenizers 1.0 on it must be compiled to be used.
            self._tokenizer = tokenizer.compile() if hasattr(tokenizer, "compile") else tokenizer
        ids = self._tokenizer.encode(words).ids
        if len(ids) > TOKENS:
            ids = ids[:TOKENS - 1] + ids[-1:]   # the last one marks the end
        session = self._session("text")
        if session.get_inputs()[0].shape[-1] == TOKENS:   # made for the full length only
            ids = ids + [0] * (TOKENS - len(ids))
        return self._run(session, "text", np.zeros((1, 3, SIDE, SIDE), np.float32), np.array([ids]))

    @staticmethod
    def _run(session: ort.InferenceSession, half: str, batch: np.ndarray, ids: np.ndarray) -> np.ndarray:
        """One half's vectors. A model with both in one file wants something for the other too."""
        feed = {}
        for i in session.get_inputs():
            if "float" in i.type:
                feed[i.name] = batch
            else:
                feed[i.name] = (np.ones_like(ids) if "mask" in i.name else ids).astype(
                    np.int32 if "int32" in i.type else np.int64)
        names = [o.name for o in session.get_outputs()]
        wanted = f"{half}_embeds"
        v = session.run([wanted if wanted in names else names[0]], feed)[0].astype(np.float32)
        return v / np.linalg.norm(v, axis=-1, keepdims=True)


def answer(clip: Clip, op: str, parts: list[bytes]) -> tuple[dict, bytes]:
    if op == "text":
        return {"ok": True, "bad": []}, clip.text(parts[0].decode("utf-8")).tobytes()
    if op == "images":
        good, bad = {}, []
        for i, picture in enumerate(parts):
            try:
                good[i] = pixels(picture)
            except Exception:   # whatever Pillow raises for it
                bad.append(i)
        if not good:
            return {"ok": True, "bad": bad}, b""
        found = clip.images(np.stack(list(good.values())))
        out = np.zeros((len(parts), found.shape[1]), np.float32)
        out[list(good)] = found
        return {"ok": True, "bad": bad}, out.tobytes()
    return {"ok": False, "error": f"no such request: {op}"}, b""


def main() -> None:
    # Answers go out on a copy of stdout; anything a library prints goes to stderr instead.
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    requests = sys.stdin.buffer
    if hasattr(os, "nice"):
        os.nice(5)   # what someone is watching or uploading goes first
    config = json.loads(sys.argv[1])
    clip = Clip(config["files"], config["threads"])

    def read(n: int) -> bytes:
        data = requests.read(n)
        if len(data) < n:
            sys.exit(0)   # the server is done with us, or gone
        return data

    while True:
        header = json.loads(read(struct.unpack(">I", read(4))[0]))
        parts = [read(n) for n in header["sizes"]]
        try:
            reply, data = answer(clip, header["op"], parts)
        except Exception as e:
            reply, data = {"ok": False, "error": f"{type(e).__name__}: {e}"[:500]}, b""
        head = json.dumps({**reply, "sizes": [len(data)]}).encode()
        out.write(struct.pack(">I", len(head)) + head + data)
        out.flush()


if __name__ == "__main__":
    main()
