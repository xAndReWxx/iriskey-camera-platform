"""Drawn eyes and their sensor noise, made quickly for the tests that need many frames.

Drawn eyes are slow to make (~0.4 s each) and the replay and live tests need many of
them. ``drawn_eye`` keeps each drawing in the system's temp folder, so parallel test
processes and later runs reuse it. The file name holds a hash of the drawing code and of
every parameter: a change of either makes a new drawing, never an old one.

The whole set is about 0.5 GB. On the Pi the temp folder is in memory, so the sprint gate
removes it there when it ends (ISSUE-089).

Synthetic pictures only: nothing here ever holds a real eye.
"""

from __future__ import annotations

import functools
import hashlib
import os
import tempfile
from pathlib import Path

import cv2
import numpy as np

from fixtures import synth_eye
from fixtures.synth_eye import EyeParams, make_eye

_CODE = hashlib.sha256(
    Path(synth_eye.__file__).read_bytes() + f"{np.__version__} {cv2.__version__}".encode()
).hexdigest()


@functools.lru_cache(maxsize=64)  # 1.3 MB each; the others come from the file
def drawn_eye(p: EyeParams) -> np.ndarray:
    """``make_eye(p)[0]``, read-only."""
    name = hashlib.sha256(f"{_CODE} {p!r}".encode()).hexdigest()[:32]
    folder = Path(tempfile.gettempdir()) / "iriskey-drawn-eyes"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / f"{name}.bin"
    size = p.width * p.height
    data = path.read_bytes() if path.is_file() else b""
    if len(data) == size + 32 and hashlib.sha256(data[32:]).digest() == data[:32]:
        img = np.frombuffer(data[32:], np.uint8).reshape(p.height, p.width).copy()
    else:
        img, _ = make_eye(p)
        raw = img.tobytes()
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_bytes(hashlib.sha256(raw).digest() + raw)
        try:
            os.replace(tmp, path)
        except PermissionError:  # Windows: another test process reads it right now
            tmp.unlink(missing_ok=True)
    img.setflags(write=False)
    return img


NOISE_SIGMA = 2.0
_FIELDS = 8
_MARGIN = 128


@functools.lru_cache(maxsize=2)
def _noise(shape: tuple[int, int]) -> list[np.ndarray]:
    rng = np.random.default_rng(12345)
    big = (shape[0] + _MARGIN, shape[1] + _MARGIN)
    return [
        np.rint(rng.standard_normal(big, dtype=np.float32) * NOISE_SIGMA).astype(np.int16)
        for _ in range(_FIELDS)
    ]


def with_noise(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """``img`` with sensor noise (sigma 2): a random part of one of a few larger noise
    fields, so two frames practically never share the same noise (8 x 128 x 128 places)."""
    h, w = img.shape
    field = _noise((h, w))[int(rng.integers(_FIELDS))]
    dy, dx = (int(v) for v in rng.integers(0, _MARGIN, 2))
    return cv2.add(img, field[dy : dy + h, dx : dx + w], dtype=cv2.CV_8U)
