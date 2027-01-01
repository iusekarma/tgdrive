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

or, when it was started with the models for faces:

    {"op": "faces", "sizes": [...]}   each part a photo
    {"op": "small", "sizes": [...]}   each part a thumbnail or a video's frame
    -> the same, with this for each face found: a row of ROW float32 (which
       part it is in, its left, top, width and height as shares of the
       picture's, its smaller side in pixels as looked at, how sure it is to be
       a face, and its vector, all zeros if it is too small to know anyone by),
       then the face cut out, CUT by CUT pixels of RGB

or, when it was started with no models, to compare pictures by their pixels:

    {"op": "same", "sizes": [...]}    each part a thumbnail
    -> {"ok": true, "bad": [...], "sizes": [n]}, a byte for each part after the
       first: 1 if it is the first one's picture at another size, quality or
       crop, 0 if it isn't, 2 if either can't be read

    -> {"ok": false, "error": "..."}
"""
from __future__ import annotations

import json
import math
import os
import struct
import sys
from io import BytesIO

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps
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


# --- faces ---------------------------------------------------------------------

#: A photo's longest side when looked through for faces.
FACE_SIDE = 1600
#: A thumbnail is looked at this much larger: more of its small faces are
#: found, and known again (measured on LFW, see docs/backend.md).
ENLARGE = 2
#: How sure it must be that something is a face.
SURE = 0.8
#: Boxes that share more than this are of one face.
OVERLAP = 0.3
#: The smallest face, in pixels as looked at, there is any knowing by.
KNOWABLE = 40
#: The most faces of a picture, the largest first: a crowd isn't worth minutes.
FACES_MAX = 100
#: What is opened, and the most pixels it may have, as in thumbs.py.
FORMATS = ("JPEG", "MPO", "PNG", "GIF", "WEBP", "BMP", "AVIF", "HEIF")
MAX_PIXELS = 64_000_000
#: The square SFace looks at, and where in it the eyes, nose and corners of the mouth go.
FACE = 112
POINTS = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]])
VECTOR = 128
ROW = 7 + VECTOR
#: The square a face is cut out to be shown in, and how much around it is cut
#: out with it, as a share of its longer side.
CUT, AROUND = 128, 0.3


def upright(picture: bytes, small: bool) -> Image.Image:
    """A photo the right way up, no larger than is looked at; a thumbnail, enlarged."""
    Image.init()   # until then Pillow knows only the commonest formats, and WebP isn't one
    with Image.open(BytesIO(picture), formats=[f for f in FORMATS if f in Image.OPEN]) as im:
        if im.width * im.height > MAX_PIXELS:
            raise ValueError("the picture is too large")
        if small:
            im = im.convert("RGB")
            return im.resize((im.width * ENLARGE, im.height * ENLARGE), Image.Resampling.BICUBIC)
        im.draft("RGB", (FACE_SIDE, FACE_SIDE))   # a JPEG is decoded at no more than needed
        im = ImageOps.exif_transpose(im)
        im.thumbnail((FACE_SIDE, FACE_SIDE))
        return im.convert("RGB")


def any_size(model: bytes) -> bytes:
    """YuNet with its input's height and width left open. The file says 640 by
    640, but nothing in it needs that. A size and a name (ONNX's dim_value and
    dim_param) take as many bytes here, so nothing else in it moves."""
    def dim(value: bytes) -> bytes:
        return b"\x0a\x03" + value
    fixed = dim(b"\x08\x80\x05") * 2
    if model.count(fixed) != 1:
        raise ValueError("not the face model that was expected")
    return model.replace(fixed, dim(b"\x12\x01h") + dim(b"\x12\x01w"))


def separate(boxes: np.ndarray, scores: np.ndarray) -> list[int]:
    """The surest box of each face, the surest first."""
    x, y, w, h = boxes.T
    areas, order, kept = w * h, np.argsort(-scores), []
    while len(order):
        i, order = order[0], order[1:]
        kept.append(int(i))
        across = np.minimum(x[i] + w[i], (x + w)[order]) - np.maximum(x[i], x[order])
        down = np.minimum(y[i] + h[i], (y + h)[order]) - np.maximum(y[i], y[order])
        shared = np.maximum(across, 0) * np.maximum(down, 0)
        order = order[shared <= OVERLAP * (areas[i] + areas[order] - shared)]
    return kept


def straighten(im: Image.Image, points: np.ndarray) -> np.ndarray:
    """The face cut out, turned and scaled so that its five points are at POINTS, as near as can be."""
    here, there = points.mean(axis=0), POINTS.mean(axis=0)
    a, b = POINTS - there, points - here
    # The turn and scale, as one complex number, that bring the picture's points nearest the
    # square's, and back. Fitted the other way round, faces seen from the side come out at
    # another scale than the model was taught with.
    square, picture = a[:, 0] + 1j * a[:, 1], b[:, 0] + 1j * b[:, 1]
    turn = np.vdot(picture, picture).real / np.vdot(picture, square)
    c, s = turn.real, turn.imag
    # Pillow measures from pixels' corners, the models from their middles.
    x0 = here[0] + 0.5 - c * (there[0] + 0.5) + s * (there[1] + 0.5)
    y0 = here[1] + 0.5 - s * (there[0] + 0.5) - c * (there[1] + 0.5)
    cut = im.transform((FACE, FACE), Image.Transform.AFFINE, (c, -s, x0, s, c, y0), Image.Resampling.BILINEAR)
    return np.asarray(cut, np.float32).transpose(2, 0, 1)


class Faces:
    """Finds faces with YuNet, and makes a vector of each with SFace. What
    OpenCV does around the two models is done here, so it isn't needed."""

    def __init__(self, files: dict[str, str], threads: int):
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.log_severity_level = 3
        with open(files["find"], "rb") as f:
            model = any_size(f.read())
        self.finder = ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])
        self.knower = ort.InferenceSession(files["know"], options, providers=["CPUExecutionProvider"])
        self.outputs = [o.name for o in self.finder.get_outputs()]
        self.input = self.knower.get_inputs()[0].name

    def find(self, im: Image.Image) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The faces' boxes (left, top, width, height), their five points, and how sure each is."""
        # Blue first, from 0 to 255, filled up with black to a multiple of 32.
        room = np.zeros((math.ceil(im.height / 32) * 32, math.ceil(im.width / 32) * 32, 3), np.float32)
        room[:im.height, :im.width] = np.asarray(im)[:, :, ::-1]
        out = dict(zip(self.outputs, self.finder.run(None, {"input": room.transpose(2, 0, 1)[None]})))
        boxes, points, scores = [], [], []
        for step in (8, 16, 32):   # a grid of cells each, for small to large faces
            score = np.sqrt(np.clip(out[f"cls_{step}"][0, :, 0], 0, 1) * np.clip(out[f"obj_{step}"][0, :, 0], 0, 1))
            at = np.flatnonzero(score >= SURE)
            cell = np.stack([at % (room.shape[1] // step), at // (room.shape[1] // step)], axis=1)
            box = out[f"bbox_{step}"][0, at]
            size = np.exp(box[:, 2:]) * step
            boxes.append(np.concatenate([(cell + box[:, :2]) * step - size / 2, size], axis=1))
            points.append((out[f"kps_{step}"][0, at].reshape(-1, 5, 2) + cell[:, None]) * step)
            scores.append(score[at])
        boxes, points, scores = np.concatenate(boxes), np.concatenate(points), np.concatenate(scores)
        kept = separate(boxes, scores)
        return boxes[kept], points[kept], scores[kept]

    def look(self, picture: bytes, small: bool) -> list[tuple[np.ndarray, bytes]]:
        """Each face in the picture, the largest first: its row (see the top)
        without the first number, and it cut out."""
        im = upright(picture, small)
        boxes, points, scores = self.find(im)
        sides = boxes[:, 2:].min(axis=1)
        out = []
        for i in np.argsort(-sides)[:FACES_MAX]:
            row = np.zeros(ROW - 1, np.float32)
            left, top = np.maximum(boxes[i, :2], 0)
            right, bottom = np.minimum(boxes[i, :2] + boxes[i, 2:], im.size)
            row[:6] = (left / im.width, top / im.height, (right - left) / im.width, (bottom - top) / im.height,
                       sides[i], scores[i])
            if sides[i] >= KNOWABLE:
                v = self.knower.run(None, {self.input: straighten(im, points[i])[None]})[0][0]
                row[6:] = v / np.linalg.norm(v)
            side = min(max(right - left, bottom - top) * (1 + 2 * AROUND), *im.size)
            x = min(max((left + right - side) / 2, 0), im.width - side)
            y = min(max((top + bottom - side) / 2, 0), im.height - side)
            cut = im.resize((CUT, CUT), Image.Resampling.BICUBIC, box=(x, y, x + side, y + side))
            out.append((row, cut.tobytes()))
        return out


def answer_faces(faces: Faces, op: str, parts: list[bytes]) -> tuple[dict, bytes]:
    if op not in ("faces", "small"):
        return {"ok": False, "error": f"no such request: {op}"}, b""
    out, bad = [], []
    for i, picture in enumerate(parts):
        try:
            found = faces.look(picture, op == "small")
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):   # what Pillow raises for a bad one
            bad.append(i)
            continue
        for row, cut in found:
            out += [np.float32(i).tobytes(), row.tobytes(), cut]
    return {"ok": True, "bad": bad}, b"".join(out)


# --- the same picture ----------------------------------------------------------

# From prototypes/photo_search.py, where it was measured. OpenCV is imported
# where it is used: only this needs it, and the models do without.

class Picture:
    """A thumbnail in grey, with the points it can be lined up by."""

    def __init__(self, thumb: bytes):
        import cv2
        with Image.open(BytesIO(thumb)) as im:
            self.grey = np.asarray(im.convert("L"))
        self.points, self.features = cv2.SIFT_create(600, contrastThreshold=0.02).detectAndCompute(self.grey, None)
        self.blank = float(self.grey.std()) < 6


def same_picture(a: Picture, b: Picture) -> bool:
    """Whether one is the other resized, recompressed or cropped."""
    import cv2
    if a.features is None or b.features is None or min(len(a.points), len(b.points)) < 8:
        return _same_whole(a, b)
    pairs = [m[0] for m in cv2.BFMatcher().knnMatch(a.features, b.features, k=2)
             if len(m) == 2 and m[0].distance < 0.75 * m[1].distance]
    if len(pairs) < 8:
        return _same_whole(a, b)
    move, fits = cv2.estimateAffinePartial2D(
        np.float32([a.points[m.queryIdx].pt for m in pairs]),
        np.float32([b.points[m.trainIdx].pt for m in pairs]), ransacReprojThreshold=2)
    if move is None or fits.sum() < 8:
        return _same_whole(a, b)
    # Shrink the finer one onto the coarser: enlarging would only add blur.
    if np.hypot(move[0, 0], move[1, 0]) > 1:
        a, b, move = b, a, cv2.invertAffineTransform(move)
    size = b.grey.shape[1], b.grey.shape[0]
    laid = cv2.warpAffine(a.grey, move, size, flags=cv2.INTER_AREA)
    over = cv2.warpAffine(np.full_like(a.grey, 255), move, size) > 250
    area = a.grey.size * abs(np.linalg.det(move[:, :2]))
    # A crop lies wholly inside the other; two shots side by side only overlap.
    if over.sum() < 0.85 * min(area, b.grey.size) or over.sum() < 400:
        return False
    return _alike(laid, b.grey, over)


def _same_whole(a: Picture, b: Picture) -> bool:
    """For pictures with too little in them to line up: the same shape and the same all over."""
    import cv2
    (ha, wa), (hb, wb) = a.grey.shape, b.grey.shape
    if abs(wa / ha - wb / hb) > 0.02 * wb / hb:
        return False
    resized = cv2.resize(a.grey, (wb, hb), interpolation=cv2.INTER_AREA).astype(np.float32)
    return float(np.abs(resized - b.grey).mean()) < 4 and (
        a.blank and b.blank or _alike(resized, b.grey, np.ones_like(b.grey, bool)))


def _alike(a: np.ndarray, b: np.ndarray, where: np.ndarray) -> bool:
    """Whether they match all over and in nearly every part, so someone having moved shows."""
    import cv2
    a, b = (cv2.GaussianBlur(x.astype(np.float32), (0, 0), 1.5) for x in (a, b))
    if _correlation(a[where], b[where]) < 0.93:
        return False
    ys, xs = np.nonzero(where)
    rows, cols = np.linspace(ys.min(), ys.max() + 1, 6, dtype=int), np.linspace(xs.min(), xs.max() + 1, 6, dtype=int)
    parts = []
    for top, bottom in zip(rows, rows[1:]):
        for left, right in zip(cols, cols[1:]):
            inside = where[top:bottom, left:right]
            pa, pb = a[top:bottom, left:right][inside], b[top:bottom, left:right][inside]
            if pa.size >= 16 and min(pa.std(), pb.std()) > 6:   # a flat part has nothing to compare
                parts.append(_correlation(pa, pb))
    return not parts or float(np.percentile(parts, 10)) > 0.8


def _correlation(a: np.ndarray, b: np.ndarray) -> float:
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6))


def answer_same(_: None, op: str, parts: list[bytes]) -> tuple[dict, bytes]:
    if op != "same":
        return {"ok": False, "error": f"no such request: {op}"}, b""
    pictures, bad = [], []
    for i, part in enumerate(parts):
        try:
            pictures.append(Picture(part))
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):   # what Pillow raises for a bad one
            pictures.append(None)
            bad.append(i)
    first, *others = pictures
    return {"ok": True, "bad": bad}, bytes(
        2 if first is None or other is None else same_picture(first, other) for other in others)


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
    if not config["files"]:
        import cv2
        cv2.setNumThreads(1)   # comparing mustn't take every core while someone watches a video
        model, reply_to = None, answer_same
    elif "find" in config["files"]:
        try:   # iPhones' photos, if the server can read them
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        model, reply_to = Faces(config["files"], config["threads"]), answer_faces
    else:
        model, reply_to = Clip(config["files"], config["threads"]), answer

    def read(n: int) -> bytes:
        data = requests.read(n)
        if len(data) < n:
            sys.exit(0)   # the server is done with us, or gone
        return data

    while True:
        header = json.loads(read(struct.unpack(">I", read(4))[0]))
        parts = [read(n) for n in header["sizes"]]
        try:
            reply, data = reply_to(model, header["op"], parts)
        except Exception as e:
            reply, data = {"ok": False, "error": f"{type(e).__name__}: {e}"[:500]}, b""
        head = json.dumps({**reply, "sizes": [len(data)]}).encode()
        out.write(struct.pack(">I", len(head)) + head + data)
        out.flush()


if __name__ == "__main__":
    main()
