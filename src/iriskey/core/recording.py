"""Recording format v1 and its writer (moved out of ``camera/`` in P1-T6).

A recording is a directory; **no pickle**, nothing executable:

- ``frames.y``: the Y planes, ``width * height`` bytes each, back to back, in order.
  Frame k starts at byte ``k * width * height``: no offsets are stored, so a recording
  cannot point outside its data.
- ``frames.jsonl``: UTF-8 JSON lines. Line 1 is the header
  ``{"format": "iriskey-replay", "version": 1, "pixel_format": "Y8", "width", "height",
  "fps", "source", "profile"}``; then one line per frame
  ``{"index", "sensor_ts_ns", "metadata"}`` plus ``"skipped": [keys]`` when metadata
  values could not be stored. Never put paths, host or user names in a header (D10).

Metadata is stored as JSON; numpy numbers become Python numbers. A value JSON cannot
hold is skipped, not fatal (its key is listed in ``skipped``).

**Crash safety (P1-T6):** the writer writes into ``<name>.partial`` and renames it to
``<name>`` only after both files are flushed, synced and closed. A ``.partial`` directory
is therefore a recording that did not finish (crash, power loss or disk full); its frames
up to the last complete record can be read with ``FileReplaySource(..., salvage=True)``,
which stops at a torn index line or at the first record whose pixels are missing (the
two files are buffered separately, so either may be ahead after a crash).

**Encryption at rest (S7-T1):** with ``key`` both files are sealed (``core.sealed``):
nothing but ciphertext reaches the disk, the ``.partial`` directory included. The JSON
format above is then the plaintext inside the sealed files.

Recordings hold biometric images: write them only under ``data/`` (laptop) or
``~/iriskey-data`` (Pi). With ``data_root`` the writer refuses any directory that is not
inside that root (symlinks resolved). It creates the directory 0700 and the files 0600
and never overwrites. The reader (``camera.replay_source``) treats a recording as
untrusted input.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Self

import numpy as np

from iriskey.core.frame import Frame
from iriskey.core.sealed import DataKey, SealedWriter

FORMAT = "iriskey-replay"
VERSION = 1
FRAMES_FILE = "frames.y"
INDEX_FILE = "frames.jsonl"
PIXEL_FORMAT = "Y8"
PARTIAL_SUFFIX = ".partial"
MAX_SIDE = 16384  # pixels; larger than any IMX708 mode
MAX_LINE = 64 * 1024  # bytes per JSON line
MAX_INT = 2**63 - 1  # index and sensor_ts_ns fit an int64 like the camera's
MAX_NAME = 64  # characters kept from the header's source/profile names
SKIPPED_KEY = "ReplaySkippedKeys"


class DataRootError(ValueError):
    """A path for biometric data is not inside the configured data root."""


def inside_data_root(path: Path, data_root: Path) -> Path:
    """Return ``path`` resolved; raise DataRootError unless it is strictly inside
    ``data_root`` (both resolved, so ``..`` and symlinks cannot leave the root)."""
    root = Path(data_root).resolve(strict=True)
    resolved = Path(path).resolve(strict=False)
    if resolved == root or root not in resolved.parents:
        raise DataRootError(f"{Path(path).name!r} is not inside the data root")  # no full path
    return resolved


# --- JSON helpers ---------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    """``json.dumps`` default: numpy values to Python; anything else is refused."""
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        return float(value)
    if isinstance(value, np.ndarray) and value.size <= 64:
        return value.tolist()
    if isinstance(value, Mapping):  # Frame metadata is deep-frozen (read-only mappings)
        return dict(value)
    raise TypeError(f"metadata value of type {type(value).__name__} is not JSON-safe")


def dumps(obj: Any) -> str:
    """Compact JSON; numpy values converted; NaN/Infinity refused."""
    return json.dumps(obj, default=_jsonable, allow_nan=False, separators=(",", ":"))


def safe_metadata(metadata: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Split metadata into JSON-safe values and the keys that had to be skipped."""
    kept: dict[str, Any] = {}
    skipped: list[str] = []
    for key, value in metadata.items():
        if not isinstance(key, str):
            continue
        try:
            json.dumps(value, default=_jsonable, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            skipped.append(key)
            continue
        kept[key] = value
    return kept, skipped


def error_text(exc: BaseException) -> str:
    """Type and reason of an error for results and events: never a path or user name
    (an ``OSError`` message names its files; only errno and strerror are kept)."""
    if isinstance(exc, OSError) and exc.strerror:
        return f"{type(exc).__name__}: [Errno {exc.errno}] {exc.strerror}"
    if isinstance(exc, OSError):
        return type(exc).__name__
    text = "".join(ch for ch in str(exc) if ch.isprintable())[:200]
    return f"{type(exc).__name__}: {text}"


def clean_name(value: object) -> str:
    """Names from headers or config are untrusted: printable characters, at most MAX_NAME."""
    text = value if isinstance(value, str) else ""
    return "".join(ch for ch in text if ch.isprintable())[:MAX_NAME]


def open_new_private(path: Path) -> int:
    """Create a new file 0600 (never follows a symlink, never overwrites); return the fd."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    return os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)


def _datasync(fd: int) -> None:
    sync = getattr(os, "fdatasync", os.fsync)  # Windows has no fdatasync
    sync(fd)


def _sync_dir(directory: Path) -> None:
    """Make a rename durable (POSIX only; Windows cannot open a directory)."""
    if os.name != "posix":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# --- writing --------------------------------------------------------------------------


class ReplayWriter:
    """Write frames to a new recording directory. Use as a context manager.

    ``directory`` must not exist (nor ``<directory>.partial``); its parent must. Frames go
    to ``<directory>.partial`` and the directory gets its final name in close(). If
    close() fails (e.g. disk full) the ``.partial`` directory is kept and the error raised.
    With ``data_root`` the directory must be inside that root. With ``key`` the files
    are sealed (encrypted and authenticated, S7-T1).
    """

    def __init__(
        self,
        directory: Path,
        *,
        width: int,
        height: int,
        fps: float,
        source: str = "",
        profile: str = "",
        data_root: Path | None = None,
        sync_every_bytes: int | None = None,
        key: DataKey | None = None,
    ) -> None:
        for name, side in (("width", width), ("height", height)):
            if isinstance(side, bool) or not isinstance(side, int) or not 0 < side <= MAX_SIDE:
                raise ValueError(f"{name} must be an int in 1..{MAX_SIDE}, got {side!r}")
        if isinstance(fps, bool) or not isinstance(fps, int | float) or not 0 < fps < math.inf:
            raise ValueError(f"fps must be > 0, got {fps!r}")
        self.directory = Path(directory)
        if data_root is not None:
            inside_data_root(self.directory, data_root)
        if self.directory.name.endswith(PARTIAL_SUFFIX):
            raise ValueError(f"a recording name must not end with {PARTIAL_SUFFIX!r}")
        self.partial_directory = self.directory.with_name(self.directory.name + PARTIAL_SUFFIX)
        self.width, self.height, self.fps = width, height, float(fps)
        self._header = {
            "format": FORMAT,
            "version": VERSION,
            "pixel_format": PIXEL_FORMAT,
            "width": width,
            "height": height,
            "fps": self.fps,
            "source": clean_name(source),
            "profile": clean_name(profile),
        }
        self._key = key
        self._frames: IO[bytes] | SealedWriter | None = None
        self._index: IO[bytes] | SealedWriter | None = None
        self._last: tuple[int, int] | None = None
        if sync_every_bytes is not None and (
            isinstance(sync_every_bytes, bool)
            or not isinstance(sync_every_bytes, int)
            or sync_every_bytes < 1
        ):
            raise ValueError("sync_every_bytes must be None or an int >= 1")
        self._sync_every = sync_every_bytes
        self._unsynced = 0
        self._finished = False
        self.count = 0
        self.skipped = 0  # metadata values that could not be stored
        self.bytes_written = 0

    @property
    def frame_bytes(self) -> int:
        return self.width * self.height

    def open(self) -> None:
        if self._frames is not None or self._finished:
            raise RuntimeError("ReplayWriter is single-use and already opened")
        if os.path.lexists(self.directory):
            raise FileExistsError(f"recording {self.directory.name} already exists")
        self.partial_directory.mkdir(mode=0o700)  # FileExistsError: never overwrite
        if os.name == "posix":
            self.partial_directory.chmod(0o700)
        self._frames = self._new_file(FRAMES_FILE)
        self._index = self._new_file(INDEX_FILE)
        self._index.write((dumps(self._header) + "\n").encode("utf-8"))

    def _new_file(self, name: str) -> IO[bytes] | SealedWriter:
        raw = os.fdopen(open_new_private(self.partial_directory / name), "wb")
        if self._key is None:
            return raw
        try:
            return SealedWriter(raw, self._key)
        except BaseException:
            raw.close()
            raise

    @property
    def encrypted(self) -> bool:
        return self._key is not None

    def write(self, frame: Frame) -> None:
        if self._frames is None or self._index is None:
            raise RuntimeError("open() the ReplayWriter first")
        if frame.pixels.shape != (self.height, self.width):
            raise ValueError(
                f"frame is {frame.width}x{frame.height}, recording is {self.width}x{self.height}"
            )
        if self._last is not None and (
            frame.index <= self._last[0] or frame.sensor_ts_ns <= self._last[1]
        ):
            raise ValueError("index and sensor_ts_ns must strictly increase")
        if frame.index > MAX_INT or frame.sensor_ts_ns > MAX_INT:
            raise ValueError("index and sensor_ts_ns must fit in 63 bits")
        metadata, skipped = safe_metadata(frame.metadata)
        entry: dict[str, Any] = {
            "index": frame.index,
            "sensor_ts_ns": frame.sensor_ts_ns,
            "metadata": metadata,
        }
        if skipped:
            entry["skipped"] = skipped
        line = (dumps(entry) + "\n").encode("utf-8")
        if len(line) > MAX_LINE:
            raise ValueError(f"frame metadata too large ({len(line)} bytes)")
        self._frames.write(np.ascontiguousarray(frame.pixels).tobytes())
        self._index.write(line)
        self._last = (frame.index, frame.sensor_ts_ns)
        self.count += 1
        self.skipped += len(skipped)
        self.bytes_written += frame.pixels.nbytes + len(line)
        self._unsynced += frame.pixels.nbytes + len(line)
        if self._sync_every is not None and self._unsynced >= self._sync_every:
            self.sync()

    def sync(self) -> None:
        """Push both files to the disk now. With ``sync_every_bytes`` this keeps the kernel's
        dirty cache small, so other writers on a slow SD card never wait seconds for a
        huge flush (ISSUE-023)."""
        if self._frames is None or self._index is None:
            raise RuntimeError("open() the ReplayWriter first")
        for stream in (self._frames, self._index):
            if isinstance(stream, SealedWriter):
                stream.commit()  # pending bytes sealed: a crash keeps them (salvage)
            stream.flush()
            _datasync(stream.fileno())
        self._unsynced = 0

    def close(self) -> None:
        """Flush, sync and close both files; each is closed even if the other fails
        (e.g. disk full); the first error is raised afterwards and the recording stays
        ``.partial``. On success the directory is renamed to its final name."""
        if self._frames is None and self._index is None:
            return
        error = self._close_files()
        if error is not None:
            raise error
        if os.path.lexists(self.directory):
            raise FileExistsError(
                f"recording {self.directory.name} appeared while writing; "
                f"the data stays in {self.partial_directory.name}"
            )
        os.rename(self.partial_directory, self.directory)
        _sync_dir(self.directory.parent)

    def abort(self) -> BaseException | None:
        """Close both files but keep the ``.partial`` name (after a write error the files
        may end in a torn record; read them with ``salvage=True``). Returns the first
        close error instead of raising it."""
        if self._frames is None and self._index is None:
            return None
        return self._close_files()

    def _close_files(self) -> BaseException | None:
        streams, self._frames, self._index = (self._frames, self._index), None, None
        error: BaseException | None = None
        for stream in streams:
            if stream is None:
                continue
            try:
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException as exc:  # noqa: BLE001 - close the other file first
                error = error or exc
            try:
                stream.close()  # may flush again and fail again (disk full)
            except BaseException as exc:  # noqa: BLE001 - still close the other file
                error = error or exc
        self._finished = True
        return error

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            self.abort()  # the body failed: the recording may be torn, keep it .partial
        else:
            self.close()
