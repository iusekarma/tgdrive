# /// script
# requires-python = ">=3.11"
# dependencies = ["onnxruntime", "tokenizers", "numpy", "pillow", "pillow-heif", "huggingface_hub", "opencv-python-headless"]
# ///
"""Prototype: search photos by what is in them, with CLIP, find duplicate
photos and videos, and group the faces in photos by person. Not part of the app.

It answers three questions before anything is built into tgdrive: are the
results good on your photos, how fast is it on this machine, and how much
memory does it take. It reads a folder of ordinary photos, and never touches
tgdrive's database, keys or Telegram.

For all but faces, every photo is first made into the thumbnail the app would keep (320px WebP,
as backend/app/thumbs.py), and only that is shown to the model, so the results
are the ones the app would get without downloading originals again.

    uv run prototypes/photo_search.py index ~/Pictures/sample
    uv run prototypes/photo_search.py search ~/Pictures/sample "dog on a beach" --html /tmp/results.html
    uv run prototypes/photo_search.py similar ~/Pictures/sample ~/Pictures/sample/IMG_1.jpg
    uv run prototypes/photo_search.py duplicates ~/Pictures/sample --html /tmp/duplicates.html
    uv run prototypes/photo_search.py faces ~/Pictures/sample --html /tmp/faces.html
    uv run prototypes/photo_search.py facesizes ~/Pictures/sample --html /tmp/facesizes.html

`index` can be stopped and run again: it goes on with what is new or changed.
If the first download of a model crawls, set HF_HUB_DISABLE_XET=1.

`duplicates` finds the same picture at another size, quality or crop. The
index only shortlists pairs; each is then lined up and compared by its pixels,
so two different photos of one scene should not match. Videos need ffmpeg, not
the index: ones of about the same length are compared at five moments, so a
video cut shorter is not found. Nothing is ever deleted.

`faces` needs no index either. It reads the photos themselves, as faces in a
group are too small in a thumbnail, and keeps what it finds, so running it
again only reads new photos. A person needs three photos that are clearly
alike to get a group. Raise --likeness if a group mixes people, lower it if
one person is split into several.

`facesizes` compares the faces found in the photos with those found in their
thumbnails, by size: how much a quick look at only the thumbnails would miss,
and how well a face from one is still recognised. Use original photos, not
small copies. It keeps nothing.

On Colab (Runtime > Change runtime type > GPU), with this file uploaded:

    !pip install -q onnxruntime-gpu tokenizers pillow-heif huggingface_hub opencv-python-headless
    !python photo_search.py index /content/photos

The index holds the photos' paths and vectors, those of faces too (biometric
data, so only use photos you may), UNENCRYPTED, in
~/.cache/tgdrive-photo-search. Delete that folder when done.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import resource
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import cv2
import numpy as np
os.environ["ORT_DISABLE_TELEMETRY"] = "1"   # or it tells Microsoft of its use; before it is loaded
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from tokenizers import Tokenizer

register_heif_opener()

PRECISIONS = {"fp32": "", "int8": "_quantized"}
_HALVES = {"vision": "onnx/vision_model{}.onnx", "text": "onnx/text_model{}.onnx", "tokenizer": "tokenizer.json"}
#: Each one's repository, version and files ({} is the precision's suffix).
#: Pinned, so the vectors of two runs can be compared.
MODELS = {
    "b32": ("Xenova/clip-vit-base-patch32", "6b7c523703ae26e39be4b03774966f8571c7f523", _HALVES),
    "b16": ("Xenova/clip-vit-base-patch16", "342fdf2f67aded64d138ff074745fb4a5d2bba5f", _HALVES),   # slower, finer detail
    # As big as b32 and better at finding things; fp32 only.
    "laion": ("immich-app/ViT-B-32__laion2b-s34b-b79k", "19a057a0fb927cf239541300e74237cd56c7ffe2",
              {"vision": "visual/model.onnx", "text": "textual/model.onnx", "tokenizer": "textual/tokenizer.json"}),
    # About half the size of b32, twice as fast and as good. Both halves are in one file.
    "tiny": ("onnx-community/TinyCLIP-ViT-40M-32-Text-19M-LAION400M-ONNX", "737108a175dc6c043d9e64cf738baa91a272f7cb",
             {"vision": "onnx/model{}.onnx", "text": "onnx/model{}.onnx", "tokenizer": "tokenizer.json"}),
}
EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".heic", ".heif", ".hif"}
THUMB = 320                 # as thumbs.SIZE
MAX_PIXELS = 64_000_000     # as thumbs.MAX_PIXELS
SIDE = 224                  # what CLIP looks at
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)
SAVE_EVERY = 500            # photos
CACHE = Path.home() / ".cache" / "tgdrive-photo-search"


# --- pictures ----------------------------------------------------------------

def thumbnail(path: Path) -> bytes:
    """As thumbs.make in the app."""
    with Image.open(path) as im:
        if im.width * im.height > MAX_PIXELS:
            raise ValueError("image is too large")
        im.draft("RGB", (THUMB * 2, THUMB * 2))
        out = ImageOps.exif_transpose(im)
        out.thumbnail((THUMB, THUMB))
        if out.mode not in ("RGB", "RGBA"):
            out = out.convert("RGBA" if out.has_transparency_data else "RGB")
        buf = BytesIO()
        out.save(buf, "WEBP", quality=75, method=4)
        return buf.getvalue()


def pixels(thumb: bytes) -> np.ndarray:
    """A thumbnail as CLIP takes it: its shorter side at 224, cut square from the middle."""
    im = Image.open(BytesIO(thumb)).convert("RGB")
    scale = SIDE / min(im.size)
    im = im.resize((max(SIDE, round(im.width * scale)), max(SIDE, round(im.height * scale))), Image.Resampling.BICUBIC)
    left, top = (im.width - SIDE) // 2, (im.height - SIDE) // 2
    im = im.crop((left, top, left + SIDE, top + SIDE))
    return ((np.asarray(im, np.float32) / 255 - MEAN) / STD).transpose(2, 0, 1)


def prepare(path: Path) -> np.ndarray | str:
    """The photo's pixels, or why it can't be read."""
    try:
        return pixels(thumbnail(path))
    except Exception as e:   # any broken file: say so and go on with the rest
        return f"{type(e).__name__}: {e}"


# --- the model ---------------------------------------------------------------

class Clip:
    """The image and text halves are mostly separate files; each is loaded when first used."""

    def __init__(self, model: str, precision: str, threads: int):
        self.repo, self.revision, self.files = MODELS[model]
        self.suffix = PRECISIONS[precision]
        self.threads = threads
        self._sessions: dict[str, ort.InferenceSession] = {}
        self._tokenizer = None

    def _file(self, name: str) -> str:
        return hf_hub_download(self.repo, name, revision=self.revision)

    def session(self, half: str) -> ort.InferenceSession:
        file = self.files[half].format(self.suffix)
        if file not in self._sessions:
            options = ort.SessionOptions()
            options.intra_op_num_threads = self.threads
            providers = ["CPUExecutionProvider"]
            if "CUDAExecutionProvider" in ort.get_available_providers():
                if hasattr(ort, "preload_dlls"):
                    ort.preload_dlls()   # finds the CUDA libraries that come with PyTorch, as on Colab
                providers.insert(0, "CUDAExecutionProvider")
            self._sessions[file] = ort.InferenceSession(self._file(file), options, providers=providers)
        return self._sessions[file]

    def images(self, batch: np.ndarray) -> np.ndarray:
        session = self.session("vision")
        if session.get_inputs()[0].shape[0] == 1 < len(batch):   # made to take one at a time
            return np.concatenate([self.images(one[None]) for one in batch])
        return self._run(session, "image", batch, np.array([[0]]))

    def text(self, query: str) -> np.ndarray:
        if self._tokenizer is None:
            tokenizer = Tokenizer.from_file(self._file(self.files["tokenizer"]))
            # From 1.0 on it must be compiled to be used; Colab may have an older one.
            self._tokenizer = tokenizer.compile() if hasattr(tokenizer, "compile") else tokenizer
        ids = self._tokenizer.encode(query).ids
        if len(ids) > 77:   # all CLIP takes; the last one marks the end
            ids = ids[:76] + ids[-1:]
        session = self.session("text")
        if session.get_inputs()[0].shape[-1] == 77:   # made for full length only
            ids += [0] * (77 - len(ids))
        return self._run(session, "text", np.zeros((1, 3, SIDE, SIDE), np.float32), np.array([ids]))[0]

    @staticmethod
    def _run(session: ort.InferenceSession, half: str, batch: np.ndarray, ids: np.ndarray) -> np.ndarray:
        """The vectors of one half. A model with both in one file wants input for the other too."""
        feed = {}
        for i in session.get_inputs():
            if "float" in i.type:
                feed[i.name] = batch
            else:
                feed[i.name] = (np.ones_like(ids) if "mask" in i.name else ids).astype(
                    np.int32 if "int32" in i.type else np.int64)
        names = [o.name for o in session.get_outputs()]
        return _unit(session.run([f"{half}_embeds" if f"{half}_embeds" in names else names[0]], feed)[0])


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


# --- the index ---------------------------------------------------------------

class Index:
    """One file per folder, model and precision: vectors from different ones can't be compared."""

    def __init__(self, folder: Path, model: str, precision: str):
        name = hashlib.sha256(str(folder).encode()).hexdigest()[:16]
        self.path = CACHE / f"{name}-{model}-{precision}.npz"
        self.rows: dict[str, tuple[str, np.ndarray]] = {}   # path in the folder -> (size and mtime, vector)
        if self.path.exists():
            with np.load(self.path) as f:
                self.rows = {n: (s, v) for n, s, v in zip(*json.loads(str(f["files"])), f["vectors"])}

    def save(self) -> None:
        CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
        names = list(self.rows)
        files = json.dumps([names, [self.rows[n][0] for n in names]])
        # float16, as the app might keep them: 1 KB a photo.
        vectors = np.array([self.rows[n][1] for n in names], np.float16).reshape(len(names), -1)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            np.savez(f, files=np.array(files), vectors=vectors)
        os.replace(tmp, self.path)

    def nearest(self, vector: np.ndarray, count: int) -> list[tuple[float, str]]:
        names = list(self.rows)
        scores = np.array([self.rows[n][1] for n in names], np.float32) @ vector.astype(np.float32)
        return [(float(scores[i]), names[i]) for i in np.argsort(-scores)[:count]]


def stamp(path: Path) -> str:
    s = path.stat()
    return f"{s.st_size}-{s.st_mtime_ns}"


# --- duplicates ---------------------------------------------------------------

VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".3gp", ".mkv", ".webm", ".avi"}
SHORTLIST = 0.75            # how alike two photos' vectors must be to be compared by pixels
NEIGHBOURS = 20             # at most this many are compared for each photo
MOMENTS = (0.1, 0.3, 0.5, 0.7, 0.9)   # of a video's length


class Picture:
    """A thumbnail in grey, with the points it can be lined up by."""

    def __init__(self, thumb: bytes):
        self.grey = np.asarray(Image.open(BytesIO(thumb)).convert("L"))
        self.points, self.features = cv2.SIFT_create(600, contrastThreshold=0.02).detectAndCompute(self.grey, None)
        self.blank = float(self.grey.std()) < 6


def same_picture(a: Picture, b: Picture) -> bool:
    """Whether one is the other resized, recompressed or cropped."""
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
    (ha, wa), (hb, wb) = a.grey.shape, b.grey.shape
    if abs(wa / ha - wb / hb) > 0.02 * wb / hb:
        return False
    resized = cv2.resize(a.grey, (wb, hb), interpolation=cv2.INTER_AREA).astype(np.float32)
    return float(np.abs(resized - b.grey).mean()) < 4 and (
        a.blank and b.blank or _alike(resized, b.grey, np.ones_like(b.grey, bool)))


def _alike(a: np.ndarray, b: np.ndarray, where: np.ndarray) -> bool:
    """Whether they match all over and in nearly every part, so someone having moved shows."""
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


def shortlist(names: list[str], vectors: np.ndarray) -> set[tuple[str, str]]:
    pairs = set()
    for start in range(0, len(names), 1000):
        scores = vectors[start:start + 1000] @ vectors.T
        for row, i in zip(scores, range(start, len(names))):
            row[i] = -1
            for j in np.argsort(-row)[:NEIGHBOURS]:
                if row[j] >= SHORTLIST:
                    pairs.add((names[min(i, j)], names[max(i, j)]))
    return pairs


def video_length(path: Path) -> float | None:
    got = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    try:
        return float(got.stdout)
    except ValueError:
        return None


def video_frames(path: Path, length: float) -> list[Picture | None]:
    out = []
    for at in MOMENTS:
        got = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{at * length:.3f}", "-i", str(path), "-frames:v", "1", "-vf",
             f"scale={THUMB}:{THUMB}:force_original_aspect_ratio=decrease", "-f", "image2pipe", "-c:v", "png", "-"],
            capture_output=True)
        out.append(Picture(got.stdout) if got.stdout else None)
    return out


def same_video(a: list[Picture | None], b: list[Picture | None]) -> bool:
    """The same at most moments, blank ones (a fade, a black screen) left out."""
    pairs = [(x, y) for x, y in zip(a, b) if x and y and not (x.blank and y.blank)]
    return len(pairs) >= 2 and sum(same_picture(x, y) for x, y in pairs) >= 0.6 * len(pairs)


def groups(pairs: list[tuple[str, str]]) -> list[list[str]]:
    group: dict[str, set[str]] = {}
    for a, b in pairs:
        joined = group.get(a, {a}) | group.get(b, {b})
        for name in joined:
            group[name] = joined
    return [sorted(g) for g in {id(g): g for g in group.values()}.values()]


# --- faces --------------------------------------------------------------------

DETECTOR = ("opencv/face_detection_yunet", "3cc26e7f1014a5ee5d74a42acee58bafc9d0a310",
            "face_detection_yunet_2023mar.onnx")
RECOGNIZER = ("opencv/face_recognition_sface", "3d7082438a6e4551e840c9b2bb60b71e8da4b524",
              "face_recognition_sface_2021dec.onnx")
FACE_SIDE = 1600            # a photo's longest side when looked through for faces
FACE_MIN = 40               # pixels across at that size; smaller ones are too vague to tell apart
FACE_SURE = 0.8             # how sure the detector must be that it is a face
CLOSE = 3                   # faces alike, itself included, for one to grow a group
LIKENESS = 0.5
SHOWN = 24                  # faces of a person on the page


def upright(path: Path) -> np.ndarray:
    """The photo as OpenCV takes it, at most FACE_SIDE on its longest side."""
    with Image.open(path) as im:
        if im.width * im.height > MAX_PIXELS:
            raise ValueError("image is too large")
        im.draft("RGB", (FACE_SIDE, FACE_SIDE))
        out = ImageOps.exif_transpose(im)
        out.thumbnail((FACE_SIDE, FACE_SIDE))
        return np.asarray(out.convert("RGB"))[:, :, ::-1].copy()


class FaceReader:
    """The two models, loaded once a thread: they can't be shared."""

    def __init__(self):
        self.files = [hf_hub_download(repo, name, revision=revision) for repo, revision, name in (DETECTOR, RECOGNIZER)]
        self.local = threading.local()

    def read(self, path: Path) -> list[tuple[list[int], np.ndarray]] | str:
        """Each face's box and vector, or why the photo can't be read."""
        try:
            return self.look(upright(path))
        except Exception as e:   # any broken file: say so and go on with the rest
            return f"{type(e).__name__}: {e}"

    def look(self, image: np.ndarray, smallest: int = FACE_MIN) -> list[tuple[list[int], np.ndarray]]:
        if not hasattr(self.local, "models"):
            self.local.models = (cv2.FaceDetectorYN.create(self.files[0], "", (320, 320), FACE_SURE),
                                 cv2.FaceRecognizerSF.create(self.files[1], ""))
        detector, recognizer = self.local.models
        detector.setInputSize((image.shape[1], image.shape[0]))
        found = detector.detect(image)[1]
        return [([round(float(v)) for v in face[:4]],
                 _unit(recognizer.feature(recognizer.alignCrop(image, face))[0]))
                for face in (found if found is not None else []) if min(face[2:4]) >= smallest]


class FaceIndex:
    """The faces found in a folder: photo -> (size and mtime, [(box, vector)])."""

    def __init__(self, folder: Path):
        self.path = CACHE / f"{hashlib.sha256(str(folder).encode()).hexdigest()[:16]}-faces.npz"
        self.rows: dict[str, tuple[str, list]] = {}
        if self.path.exists():
            with np.load(self.path) as f:
                vectors = iter(f["vectors"])
                self.rows = {n: (s, [(box, next(vectors)) for box in boxes]) for n, s, boxes in json.loads(str(f["files"]))}

    def save(self) -> None:
        CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
        files = json.dumps([[n, s, [box for box, _ in found]] for n, (s, found) in self.rows.items()])
        vectors = np.array([v for _, found in self.rows.values() for _, v in found], np.float32).reshape(-1, 128)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            np.savez(f, files=np.array(files), vectors=vectors)
        os.replace(tmp, self.path)


def people(vectors: np.ndarray, likeness: float) -> list[list[int]]:
    """Faces grouped by person, the most seen first; one like too few others is in no group.

    This is DBSCAN: only a face with CLOSE alike grows a group. Another joins
    that of the face it is most like, and never links two groups."""
    near = [np.flatnonzero(row >= likeness) for start in range(0, len(vectors), 1000)
            for row in vectors[start:start + 1000] @ vectors.T]
    core = np.array([len(n) >= CLOSE for n in near], bool)
    group = np.full(len(vectors), -1)
    count = 0
    for first in np.flatnonzero(core):
        if group[first] >= 0:
            continue
        group[first], todo = count, [first]
        while todo:
            for i in near[todo.pop()]:
                if core[i] and group[i] < 0:
                    group[i] = count
                    todo.append(i)
        count += 1
    for i in np.flatnonzero(~core):
        beside = near[i][core[near[i]]]
        if len(beside):
            group[i] = group[beside[np.argmax(vectors[beside] @ vectors[i])]]
    return sorted((np.flatnonzero(group == g).tolist() for g in range(count)), key=len, reverse=True)


def face_picture(path: Path, box: list[int]) -> bytes:
    image, (x, y, w, h) = upright(path), box
    edge = round(max(w, h) * 0.3)
    cut = image[max(0, y - edge):y + h + edge, max(0, x - edge):x + w + edge, ::-1]
    im = Image.fromarray(cut)
    im.thumbnail((200, 200))
    buf = BytesIO()
    im.save(buf, "WEBP", quality=75)
    return buf.getvalue()


ENLARGE = 2                 # a thumbnail is looked at this much larger: smaller faces are found, and known better
FACE_STEPS = (0, 12, 16, 20, 24, 32, 48, 64)   # widths in a thumbnail, in pixels, reported on apart


def same_face(a: list[int], b: list[int]) -> bool:
    """Whether two boxes on one picture are mostly the same place."""
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    both = max(0, w) * max(0, h)
    return both >= 0.4 * (a[2] * a[3] + b[2] * b[3] - both)


# --- commands ----------------------------------------------------------------

def index(args) -> None:
    clip, idx = Clip(args.model, args.precision, args.threads), Index(args.folder, args.model, args.precision)
    found = {str(p.relative_to(args.folder)): p for p in sorted(args.folder.rglob("*"))
             if p.suffix.lower() in EXTENSIONS and p.is_file()}
    if not found:
        sys.exit(f"no photos in {args.folder}")
    gone = idx.rows.keys() - found.keys()
    for name in gone:
        del idx.rows[name]
    stamps = {name: stamp(p) for name, p in found.items()}
    todo = [n for n in found if n not in idx.rows or idx.rows[n][0] != stamps[n]]
    if args.limit is not None:
        todo = todo[:args.limit]
    print(f"{len(found)} photos, {len(todo)} to index")
    if not todo:
        if gone:
            idx.save()
        return
    started = time.perf_counter()
    provider = clip.session("vision").get_providers()[0]
    print(f"model ready in {time.perf_counter() - started:.1f}s (including any download), on {provider}")

    started, reading, thinking, done, bad = time.perf_counter(), 0.0, 0.0, 0, []
    try:
        with ThreadPoolExecutor(args.threads) as pool:
            for start in range(0, len(todo), args.batch):
                names = todo[start:start + args.batch]
                t = time.perf_counter()
                ready = []
                for name, got in zip(names, pool.map(prepare, [found[n] for n in names])):
                    if isinstance(got, str):
                        bad.append(f"{name}: {got}")
                    else:
                        ready.append((name, got))
                reading += time.perf_counter() - t
                if ready:
                    t = time.perf_counter()
                    vectors = clip.images(np.stack([p for _, p in ready]))
                    thinking += time.perf_counter() - t
                    for (name, _), v in zip(ready, vectors):
                        idx.rows[name] = (stamps[name], v)
                before, done = done, done + len(names)
                if done // SAVE_EVERY > before // SAVE_EVERY:
                    idx.save()
                rate = done / (time.perf_counter() - started)
                print(f"\r{done}/{len(todo)}  {rate:.1f} photos/s  {(len(todo) - done) / rate:.0f}s left   ",
                      end="", flush=True)
    except KeyboardInterrupt:
        print("\nstopped; run it again to go on")
    finally:
        idx.save()
    if not done:
        return
    took = time.perf_counter() - started
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 ** 2 if sys.platform == "darwin" else 1024)
    print(f"\n{done} photos in {took:.1f}s: {done / took:.1f} a second")
    print(f"  making thumbnails  {1000 * reading / done:6.1f} ms a photo")
    print(f"  the model          {1000 * thinking / done:6.1f} ms a photo")
    print(f"  most memory used   {peak:6.0f} MB")
    print(f"  index              {idx.path.stat().st_size / 1024:6.0f} KB for {len(idx.rows)} photos (unencrypted: {idx.path})")
    print(f"  10,000 photos would take about {10_000 * took / done / 60:.0f} minutes, thumbnails included")
    for line in bad:
        print(f"  could not read {line}", file=sys.stderr)


def show(args, title: str, results: list[tuple[float, str]]) -> None:
    for score, name in results:
        print(f"{score:.3f}  {args.folder / name}")
    if args.html:
        write_page(args, title, [("", [(name, f"{score:.3f} {name}") for score, name in results])])


def write_page(args, title: str, sections: list[tuple[str, list[tuple]]], picture=None) -> None:
    """Sections of a heading and (file, caption)s; `picture` makes a file's picture, its thumbnail unless given."""
    picture = picture or (lambda name: thumbnail(args.folder / name))
    out = []
    for heading, files in sections:
        out.append(f"<h2>{html.escape(heading)}</h2><main>")
        for name, caption in files:
            try:
                src = "data:image/webp;base64," + base64.b64encode(picture(name)).decode()
            except Exception:   # a video, or gone or changed since it was indexed
                src = ""
            out.append(f'<figure><img src="{src}" alt=""><figcaption>{html.escape(caption)}</figcaption></figure>')
        out.append("</main>")
    args.html.write_text(
        '<!DOCTYPE html><meta charset="utf-8"><title>Photo search</title><style>'
        "body{font:14px system-ui;margin:24px}main{display:grid;gap:16px;"
        "grid-template-columns:repeat(auto-fill,minmax(200px,1fr))}figure{margin:0}"
        "img{width:100%;height:200px;object-fit:contain;background:#eee}figcaption{overflow-wrap:anywhere}"
        f"</style><h1>{html.escape(title)}</h1>{''.join(out)}", encoding="utf-8")
    print(f"wrote {args.html}")


def load(args) -> Index:
    idx = Index(args.folder, args.model, args.precision)
    if not idx.rows:
        sys.exit("nothing indexed for this folder and model yet; run `index` first")
    return idx


def search(args) -> None:
    idx, clip = load(args), Clip(args.model, args.precision, args.threads)
    clip.session("text")
    t = time.perf_counter()
    results = idx.nearest(clip.text(args.query), args.count)
    print(f"searched {len(idx.rows)} photos in {1000 * (time.perf_counter() - t):.0f} ms, once the model was loaded")
    show(args, args.query, results)


def similar(args) -> None:
    idx, clip = load(args), Clip(args.model, args.precision, args.threads)
    got = prepare(args.photo)
    if isinstance(got, str):
        sys.exit(f"could not read {args.photo}: {got}")
    vector = clip.images(got[None])[0]
    results = [(s, n) for s, n in idx.nearest(vector, args.count + 1) if args.folder / n != args.photo]
    show(args, f"Similar to {args.photo.name}", results[:args.count])


def duplicates(args) -> None:
    idx, started = Index(args.folder, args.model, args.precision), time.perf_counter()
    same: list[tuple[str, str]] = []
    with ThreadPoolExecutor(args.threads) as pool:
        names = [n for n in idx.rows if (args.folder / n).is_file()]
        if names:
            pairs = sorted(shortlist(names, np.array([idx.rows[n][1] for n in names], np.float32)))
            wanted = sorted({n for pair in pairs for n in pair})
            pictures = dict(zip(wanted, pool.map(lambda n: Picture(thumbnail(args.folder / n)), wanted)))
            checked = pool.map(lambda p: same_picture(pictures[p[0]], pictures[p[1]]), pairs)
            same += [p for p, yes in zip(pairs, checked) if yes]
            print(f"photos: {len(names)} indexed, {len(pairs)} pairs compared, {len(same)} the same")
        else:
            print("photos: none indexed for this folder and model; run `index` first")

        videos = [str(p.relative_to(args.folder)) for p in sorted(args.folder.rglob("*"))
                  if p.suffix.lower() in VIDEO_EXTENSIONS and p.is_file()]
        if videos and not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            print(f"videos: {len(videos)} skipped, as ffmpeg is not installed")
        elif videos:
            lengths = {n: s for n, s in zip(videos, pool.map(lambda n: video_length(args.folder / n), videos)) if s}
            order = sorted(lengths, key=lengths.get)
            pairs = []
            for i, a in enumerate(order):
                for b in order[i + 1:]:
                    if lengths[b] - lengths[a] > max(0.5, 0.02 * lengths[b]):
                        break
                    pairs.append((a, b))
            wanted = sorted({n for pair in pairs for n in pair})
            frames = dict(zip(wanted, pool.map(lambda n: video_frames(args.folder / n, lengths[n]), wanted)))
            found = [p for p, yes in zip(pairs, pool.map(lambda p: same_video(frames[p[0]], frames[p[1]]), pairs)) if yes]
            print(f"videos: {len(lengths)} read, {len(pairs)} pairs compared, {len(found)} the same")
            same += found
    print(f"took {time.perf_counter() - started:.1f}s")
    sections = []
    for number, group in enumerate(groups(same), 1):
        files = sorted(((args.folder / n).stat().st_size, n) for n in group)[::-1]
        print(f"\ngroup {number}")
        for size, name in files:
            print(f"  {size / 1024:8.0f} KB  {args.folder / name}")
        sections.append((f"Group {number}", [(n, f"{size / 1024:.0f} KB {n}") for size, n in files]))
    if args.html:
        write_page(args, "Duplicates", sections)


def faces(args) -> None:
    idx, started = FaceIndex(args.folder), time.perf_counter()
    found = {str(p.relative_to(args.folder)): p for p in sorted(args.folder.rglob("*"))
             if p.suffix.lower() in EXTENSIONS and p.is_file()}
    stamps = {name: stamp(p) for name, p in found.items()}
    idx.rows = {n: row for n, row in idx.rows.items() if stamps.get(n) == row[0]}
    todo, bad = [n for n in found if n not in idx.rows], []
    if todo:
        reader = FaceReader()
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)   # it warns at every model loaded
        cv2.setNumThreads(1)   # each photo has a thread of its own already
        started = time.perf_counter()
        try:
            with ThreadPoolExecutor(args.threads) as pool:
                for start in range(0, len(todo), 100):
                    names = todo[start:start + 100]
                    for name, got in zip(names, pool.map(lambda n: reader.read(found[n]), names)):
                        if isinstance(got, str):
                            bad.append(f"{name}: {got}")
                        else:
                            idx.rows[name] = (stamps[name], got)
                    print(f"\r{start + len(names)}/{len(todo)} photos read", end="", flush=True)
                    if start % SAVE_EVERY == 0:
                        idx.save()
        finally:
            idx.save()
        print(f", {len(todo) / (time.perf_counter() - started):.1f} a second", flush=True)
    for line in bad:
        print(f"  could not read {line}", file=sys.stderr)

    every = [(name, box) for name, (_, boxes) in idx.rows.items() for box, _ in boxes]
    if not every:
        sys.exit(f"no faces in the {len(idx.rows)} photos in {args.folder}")
    grouped = people(np.array([v for _, boxes in idx.rows.values() for _, v in boxes], np.float32), args.likeness)
    rest = sorted(set(range(len(every))) - {i for g in grouped for i in g})
    print(f"{len(every)} faces in {len(idx.rows)} photos: {len(grouped)} people, {len(rest)} faces not grouped")
    sections = []
    for title, group in [*((f"Person {n}", g) for n, g in enumerate(grouped, 1)), ("Not grouped", rest)]:
        if not group:
            continue
        print(f"\n{title}: {len(group)} faces")
        for i in group[:5]:
            print(f"  {args.folder / every[i][0]}")
        if len(group) > 5:
            print(f"  and {len(group) - 5} more")
        sections.append((f"{title}: {len(group)} faces" + (f", {SHOWN} shown" if len(group) > SHOWN else ""),
                         [(every[i], every[i][0]) for i in group[:SHOWN]]))
    if args.html:
        write_page(args, "People", sections, lambda face: face_picture(args.folder / face[0], face[1]))


def facesizes(args) -> None:
    paths = [p for p in sorted(args.folder.rglob("*")) if p.suffix.lower() in EXTENSIONS and p.is_file()]
    if args.limit and len(paths) > args.limit:
        paths = [paths[i * len(paths) // args.limit] for i in range(args.limit)]   # from all over the folder
    reader = FaceReader()
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
    cv2.setNumThreads(1)

    def both(path: Path):
        try:
            t0 = time.perf_counter()
            image = upright(path)
            full = reader.look(image)
            t1 = time.perf_counter()
            with Image.open(BytesIO(thumbnail(path))) as im:
                im = im.convert("RGB").resize((im.width * ENLARGE, im.height * ENLARGE), Image.Resampling.BICUBIC)
                small = np.asarray(im)[:, :, ::-1].copy()
            t2 = time.perf_counter()
            rough = reader.look(small, 1)
            scale = image.shape[1] / small.shape[1]
            return path, scale, full, [([round(v * scale) for v in box], vector) for box, vector in rough], \
                (t1 - t0, time.perf_counter() - t2), max(image.shape)
        except Exception as e:   # any broken file
            return f"{path}: {type(e).__name__}: {e}"

    seen, bad = [], []
    with ThreadPoolExecutor(args.threads) as pool:
        for i, got in enumerate(pool.map(both, paths), 1):
            (bad if isinstance(got, str) else seen).append(got)
            if i % 20 == 0 or i == len(paths):
                print(f"\r{i}/{len(paths)} photos", end="", flush=True)
    print()
    for line in bad:
        print(f"  could not read {line}", file=sys.stderr)
    small = sum(side < FACE_SIDE for *_, side in seen)
    if small:
        print(f"{small} of {len(seen)} photos are under {FACE_SIDE}px: with those there is less to compare")

    # Each precise face, with the rough one in its place, if there is one.
    faces, extra = [], 0
    for path, scale, full, rough, _, _ in seen:
        left = list(rough)
        for box, vector in full:
            at = next((i for i, (b, _) in enumerate(left) if same_face(box, b)), None)
            faces.append((path, box, min(box[2:]) / scale / ENLARGE, vector, None if at is None else left.pop(at)[1]))
        extra += len(left)
    if not faces:
        sys.exit(f"no faces in {args.folder}")
    group = np.full(len(faces), -1)
    for g, members in enumerate(people(np.stack([f[3] for f in faces]), args.likeness)):
        group[members] = g
    vectors = np.stack([f[3] for f in faces])

    def person(i: int) -> int:
        """Whom a rough face would be taken for: the person of the precise face it is most
        like, in another photo; -1 if none is like enough."""
        scores = vectors @ faces[i][4]
        scores[[f[0] == faces[i][0] for f in faces]] = -1
        scores[group < 0] = -1
        best = int(np.argmax(scores))
        return group[best] if scores[best] >= args.likeness else -1

    print(f"{len(faces)} faces in {len(seen)} photos, {group.max() + 1} people; "
          f"{extra} faces only in thumbnails (too small in the photo, or not faces)")
    print("People are as grouped from the full photos, so their mistakes count as right here.\n")
    print("width in thumbnail   faces   found   of those in a group: right person  wrong  no one")
    sections = []
    for low, high in zip(FACE_STEPS, (*FACE_STEPS[1:], 10_000)):
        here = [i for i, f in enumerate(faces) if low <= f[2] < high]
        if not here:
            continue
        got = [i for i in here if faces[i][4] is not None]
        known = [(i, person(i)) for i in got if group[i] >= 0]
        n = len(known) or 1
        right, wrong = sum(p == group[i] for i, p in known), [i for i, p in known if p not in (-1, group[i])]
        name = f"{low}-{high - 1} px" if high < 10_000 else f"{low} px and up"
        print(f"{name:<18} {len(here):>7} {len(got) / len(here):>7.0%} {len(known):>10} {right / n:>17.0%} "
              f"{len(wrong) / n:>6.0%} {1 - (right + len(wrong)) / n:>7.0%}")
        for title, which in (("not found", [i for i in here if faces[i][4] is None]), ("taken for someone else", wrong)):
            if which:
                sections.append((f"{name} in the thumbnail, {title}: {len(which)}",
                                 [(faces[i][:2], faces[i][0].name) for i in which[:SHOWN]]))
    without = sum(not f and not r for _, _, f, r, _, _ in seen)
    print(f"\n{without} of {len(seen)} photos show no face either way; "
          f"{sum(bool(f) and not r for _, _, f, r, _, _ in seen)} have faces, but none in the thumbnail")
    print(f"time a photo, on one thread: {np.mean([t[0] for *_, t, _ in seen]) * 1000:.0f} ms in full, "
          f"{np.mean([t[1] for *_, t, _ in seen]) * 1000:.0f} ms for the thumbnail")
    if args.html:
        write_page(args, "Faces in thumbnails", sections, lambda face: face_picture(*face))


def main() -> None:
    def folder(text: str) -> Path:
        path = Path(text).expanduser().resolve()
        if not path.is_dir():
            raise argparse.ArgumentTypeError(f"{text} is not a folder")
        return path

    def positive(text: str) -> int:
        if int(text) < 1:
            raise argparse.ArgumentTypeError("must be at least 1")
        return int(text)

    parser = argparse.ArgumentParser(description="Search photos by what is in them (prototype).")
    commands = parser.add_subparsers(required=True)
    for name, run in (("index", index), ("search", search), ("similar", similar), ("duplicates", duplicates),
                      ("faces", faces), ("facesizes", facesizes)):
        p = commands.add_parser(name)
        p.set_defaults(run=run)
        p.add_argument("folder", type=folder)
        if run not in (faces, facesizes):
            p.add_argument("--model", choices=MODELS, default="b32")
            p.add_argument("--precision", choices=PRECISIONS, default="fp32")
        p.add_argument("--threads", type=positive, default=max(1, (os.cpu_count() or 2) // 2))
        if run is index:
            p.add_argument("--batch", type=positive, default=16)
            p.add_argument("--limit", type=positive, help="index at most this many photos now")
            continue
        if run is search:
            p.add_argument("query")
        elif run is similar:
            p.add_argument("photo", type=lambda t: Path(t).expanduser().resolve())
        elif run in (faces, facesizes):
            p.add_argument("--likeness", type=float, default=LIKENESS, help=f"how alike two faces of a person are, 0 to 1 (default {LIKENESS})")
        if run is facesizes:
            p.add_argument("--limit", type=positive, help="look at this many of the photos only")
        if run in (search, similar):
            p.add_argument("--count", type=positive, default=12)
        p.add_argument("--html", type=Path, help="also write the results as a page with pictures")
    args = parser.parse_args()
    if getattr(args, "model", None) == "laion" and args.precision != "fp32":
        parser.error("the laion model comes in fp32 only")
    args.run(args)


if __name__ == "__main__":
    main()
