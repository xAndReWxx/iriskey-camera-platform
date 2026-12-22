"""StillWriter: full-resolution stills as PGM + JSON metadata (P1-T6).

A still is taken through the CaptureManager (``StillCapable``: switch to the still mode,
capture, switch back; video frames pause ~0.7-1 s). It is stored as:

- ``<name>.pgm``: binary PGM (``P5``), 8-bit Y plane: lossless, readable by any image
  tool, and no image library is needed to write it.
- ``<name>.json``: ``{"format": "iriskey-still", "version": 1, "width", "height",
  "sensor_ts_ns", "metadata", "skipped"}`` (no path, host or user name).

Both files are created 0600, never overwritten, synced, and only inside the data root.
With a DataDir key both are sealed (S7-T1, ``core.sealed``); ``read_pgm`` and
``read_still_meta`` take the key.
"""

from __future__ import annotations

import io
import json
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from iriskey.camera.capture import CaptureManager
from iriskey.core.frame import Frame
from iriskey.core.recording import dumps, open_new_private, safe_metadata
from iriskey.core.sealed import DataKey, SealedKeyError, reader_for, writer_for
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


MAX_STILL_BYTES = 64 * 1024 * 1024


def _write_new(path: Path, data: bytes, key: DataKey | None) -> None:
    fd = open_new_private(path)  # an existing file is refused here, and never removed
    try:
        stream = writer_for(os.fdopen(fd, "wb"), key, path)
        try:
            stream.write(data)
            stream.flush()
            if key is None:
                os.fsync(stream.fileno())
        finally:
            stream.close()  # sealed: final record, flush, fsync, close
    except BaseException:
        path.unlink(missing_ok=True)  # ours, and torn
        raise


def _read(path: Path, key: DataKey | None) -> bytes:
    try:
        stream, _size = reader_for(io.BytesIO(Path(path).read_bytes()), key, Path(path))
        return stream.read()
    except SealedKeyError as exc:
        raise ValueError(f"{Path(path).name}: {exc}") from None


def write_still(image: Path, meta: Path, still: Frame, key: DataKey | None = None) -> None:
    """Write ``still`` as PGM + JSON (new files, 0600; sealed with ``key``). If one of
    them fails (full card), neither is left behind."""
    header = f"P5\n{still.width} {still.height}\n255\n".encode("ascii")
    _write_new(image, header + np.ascontiguousarray(still.pixels).tobytes(), key)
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
    try:
        _write_new(meta, (dumps(record) + "\n").encode("utf-8"), key)
    except BaseException:
        image.unlink(missing_ok=True)
        raise


def read_still_meta(path: Path, key: DataKey | None = None) -> dict:
    """The JSON metadata of a still (sealed or not)."""
    record = json.loads(_read(path, key).decode("utf-8"))
    if not isinstance(record, dict) or record.get("format") != STILL_FORMAT:
        raise ValueError("not an IrisKey still metadata file")
    return record


def read_pgm(path: Path, key: DataKey | None = None) -> np.ndarray:
    """Read a PGM written by write_still (for tests and tools; strict, 8-bit P5 only)."""
    if Path(path).stat().st_size > MAX_STILL_BYTES:
        raise ValueError("still file is too large")
    data = _read(path, key)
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
        info = self._manager.info
        # The still mode is larger than the video mode: plan for the largest IMX708 mode.
        self._data.require_free(max(info.width * info.height, 4608 * 2592) + META_BYTES)
        still = self._manager.capture_still(timeout)
        write_still(image, meta, still, self._data.key)
        return StillResult(image, meta, still.width, still.height, still.sensor_ts_ns)
