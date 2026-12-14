"""StillWriter: full-resolution stills as PGM + JSON metadata (P1-T6).

A still is taken through the CaptureManager (``StillCapable``: switch to the still mode,
capture, switch back; video frames pause ~0.7-1 s). It is stored as:

- ``<name>.pgm``: binary PGM (``P5``), 8-bit Y plane: lossless, readable by any image
  tool, and no image library is needed to write it.
- ``<name>.json``: ``{"format": "iriskey-still", "version": 1, "width", "height",
  "sensor_ts_ns", "metadata", "skipped"}`` (no path, host or user name).

Both files are created 0600, never overwritten, synced, and only inside the data root.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from iriskey.camera.capture import CaptureManager
from iriskey.core.frame import Frame
from iriskey.core.recording import dumps, open_new_private, safe_metadata
from iriskey.sinks.datadir import DataDir

STILL_FORMAT = "iriskey-still"
STILL_VERSION = 1
META_BYTES = 64 * 1024  # space planned for the JSON file


@dataclass(frozen=True)
class StillResult:
    image: Path
    meta: Path
    width: int
    height: int
    sensor_ts_ns: int


def _write_new(path: Path, data: bytes) -> None:
    fd = open_new_private(path)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def write_still(image: Path, meta: Path, still: Frame) -> None:
    """Write ``still`` as PGM + JSON (new files, 0600). Used by StillWriter and tests."""
    header = f"P5\n{still.width} {still.height}\n255\n".encode("ascii")
    _write_new(image, header + np.ascontiguousarray(still.pixels).tobytes())
    kept, skipped = safe_metadata(still.metadata)
    record = {
        "format": STILL_FORMAT,
        "version": STILL_VERSION,
        "width": still.width,
        "height": still.height,
        "sensor_ts_ns": still.sensor_ts_ns,
        "metadata": kept,
        "skipped": skipped,
    }
    _write_new(meta, (dumps(record) + "\n").encode("utf-8"))


def read_pgm(path: Path) -> np.ndarray:
    """Read a PGM written by write_still (for tests and tools; strict, 8-bit P5 only)."""
    data = Path(path).read_bytes()
    parts = data.split(b"\n", 3)
    if len(parts) != 4 or parts[0] != b"P5" or parts[2] != b"255":
        raise ValueError("not an 8-bit binary PGM written by IrisKey")
    width, height = (int(v) for v in parts[1].split())
    pixels = np.frombuffer(parts[3], dtype=np.uint8)
    if pixels.size != width * height:
        raise ValueError("PGM pixel data has the wrong size")
    return pixels.reshape(height, width)


class StillWriter:
    def __init__(self, manager: CaptureManager, data_dir: DataDir) -> None:
        self._manager = manager
        self._data = data_dir

    def capture(self, name: str | None = None, timeout: float = 5.0) -> StillResult:
        name = name or self._data.new_name("still")
        image = self._data.path(name, ".pgm")
        meta = self._data.path(name, ".json")
        if image.exists() or meta.exists():
            raise FileExistsError(f"still {name} already exists")
        info = self._manager.source.info
        # The still mode is larger than the video mode: plan for the largest IMX708 mode.
        self._data.require_free(max(info.width * info.height, 4608 * 2592) + META_BYTES)
        still = self._manager.capture_still(timeout)
        write_still(image, meta, still)
        return StillResult(image, meta, still.width, still.height, still.sensor_ts_ns)
