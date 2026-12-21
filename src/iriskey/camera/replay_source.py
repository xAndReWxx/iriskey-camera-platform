"""FileReplaySource: replay recorded frames with their original timestamps (P1-T5).

The recording format and its writer live in ``core.recording`` (moved in P1-T6 so sinks
need not import ``camera/``); ``ReplayWriter`` and the format constants are re-exported
here. The reader treats a recording as untrusted input: size limits, strict types, no
NaN/Infinity, strictly increasing index and timestamps, regular files only.

Metadata is stored as JSON; Frame deep-freezes it, so lists come back as tuples (like
live Picamera2 metadata) and numpy numbers as Python numbers. A value JSON could not hold
was skipped by the writer: its key is listed as ``ReplaySkippedKeys`` in the replayed
metadata. Pixels, ``index`` and ``sensor_ts_ns`` come back identical.

``salvage=True`` reads a recording that did not finish (a ``.partial`` directory after a
crash or disk full): it ends at the last complete frame instead of raising
ReplayFormatError for a torn last record or missing pixel data. Everything else is
checked as strictly as without it.

**Sealed recordings (S7-T1):** files written with a data key are decrypted on the fly
with ``key`` (``core.sealed``); every byte is authenticated before it is used, so a
changed, swapped or cut-off record is a ReplayFormatError. Plain recordings still read
with or without a key.
"""

from __future__ import annotations

import json
import math
import os
import stat
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any

import numpy as np

from iriskey.camera.source import (
    CameraSource,
    EndOfStream,
    SourceFailedError,
    SourceInfo,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.core.frame import Frame
from iriskey.core.recording import (
    FORMAT,
    FRAMES_FILE,
    INDEX_FILE,
    MAX_INT,
    MAX_LINE,
    MAX_SIDE,
    PARTIAL_SUFFIX,
    PIXEL_FORMAT,
    SKIPPED_KEY,
    VERSION,
    ReplayWriter,
    clean_name,
)
from iriskey.core.sealed import (
    DataKey,
    SealedFormatError,
    SealedKeyError,
    SealedReader,
    is_sealed,
    sealed_plain_size,
)

__all__ = [
    "FORMAT",
    "FRAMES_FILE",
    "INDEX_FILE",
    "PARTIAL_SUFFIX",
    "FileReplaySource",
    "ReplayFormatError",
    "ReplayWriter",
    "read_header",
]

_NS_PER_S = 10**9
_WAIT_CHUNK_S = 1.0  # realtime waits in slices: stop() stays quick, no overflow


class ReplayFormatError(SourceFailedError):
    """The recording is malformed (bad header, record, sizes or order)."""


# --- JSON helpers ---------------------------------------------------------------------


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not allowed")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"number {text[:20]} is not finite")
    return value


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _loads(line: bytes, what: str) -> dict[str, Any]:
    try:
        obj = json.loads(
            line.decode("utf-8"),
            parse_constant=_no_constant,
            parse_float=_finite_float,
            object_pairs_hook=_unique_keys,
        )
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ReplayFormatError(f"{what}: not valid JSON ({exc})") from None
    if not isinstance(obj, dict):
        raise ReplayFormatError(f"{what}: must be a JSON object")
    return obj


def _int(obj: Mapping[str, Any], key: str, what: str, low: int = 0, high: int | None = None) -> int:
    value = obj.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReplayFormatError(f"{what}: {key!r} must be an int")
    if value < low or (high is not None and value > high):
        raise ReplayFormatError(f"{what}: {key!r} out of range")
    return value


# --- reading --------------------------------------------------------------------------


def _open_regular(path: Path) -> IO[bytes]:
    # O_NONBLOCK: opening a FIFO must not hang before the regular-file check.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ReplayFormatError(f"cannot open {path.name}: {exc.strerror}") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ReplayFormatError(f"{path.name} is not a regular file")
    if os.name == "posix":
        os.set_blocking(fd, True)
    return os.fdopen(fd, "rb")


Readable = IO[bytes] | SealedReader


def _open_data(path: Path, key: DataKey | None, *, salvage: bool) -> tuple[Readable, int]:
    """Open a recording file (plain or sealed); return the stream and its data size."""
    raw = _open_regular(path)
    try:
        if not is_sealed(raw):
            return raw, os.fstat(raw.fileno()).st_size
        if key is None:
            raise ReplayFormatError(f"{path.name} is encrypted: a data key is needed")
        size = sealed_plain_size(raw)
        return SealedReader(raw, key, salvage=salvage), size
    except (SealedFormatError, SealedKeyError) as exc:
        raw.close()
        raise ReplayFormatError(f"{path.name}: {exc}") from None
    except BaseException:
        raw.close()
        raise


def _read_line(stream: Readable, what: str, *, torn_is_end: bool = False) -> bytes | None:
    """Next line, or None at the end. ``torn_is_end``: an unterminated last line (a
    record cut by a crash) also counts as the end (salvage)."""
    line = stream.readline(MAX_LINE + 1)
    if not line:
        return None
    if torn_is_end and len(line) <= MAX_LINE and not line.endswith(b"\n"):
        return None
    if len(line) > MAX_LINE or not line.endswith(b"\n"):
        raise ReplayFormatError(f"{what}: line too long or not terminated")
    return line


def read_header(directory: Path, key: DataKey | None = None) -> dict[str, Any]:
    """Validated header of a recording (raises ReplayFormatError)."""
    index, _size = _open_data(Path(directory) / INDEX_FILE, key, salvage=True)
    try:
        return _parse_header(index)
    finally:
        index.close()


def _parse_header(index: Readable) -> dict[str, Any]:
    try:
        line = _read_line(index, "header")
    except (SealedFormatError, SealedKeyError) as exc:
        raise ReplayFormatError(f"header: {exc}") from None
    if line is None:
        raise ReplayFormatError("header: empty index file")
    header = _loads(line, "header")
    if header.get("format") != FORMAT or header.get("version") != VERSION:
        raise ReplayFormatError(f"header: not an {FORMAT} v{VERSION} recording")
    if header.get("pixel_format") != PIXEL_FORMAT:
        raise ReplayFormatError(f"header: pixel_format must be {PIXEL_FORMAT!r}")
    _int(header, "width", "header", 1, MAX_SIDE)
    _int(header, "height", "header", 1, MAX_SIDE)
    fps = header.get("fps")
    if isinstance(fps, bool) or not isinstance(fps, int | float) or not 0 < fps < math.inf:
        raise ReplayFormatError("header: 'fps' must be a number > 0")
    for key in ("source", "profile"):
        if not isinstance(header.get(key, ""), str):
            raise ReplayFormatError(f"header: {key!r} must be a string")
    return header


class FileReplaySource(CameraSource):
    """Frames from a recording, in order, with their recorded index and timestamps.

    Args:
        directory: the recording directory (see module docstring).
        realtime: if True, read() waits so frames come at the recorded timestamp gaps
            divided by ``speed``; stop() from another thread interrupts the wait.
        speed: playback speed for ``realtime`` (> 0; 2.0 = twice as fast).
        salvage: read a recording that did not finish (``.partial``): end at the last
            complete frame instead of raising for a torn tail (see module docstring).
        key: the data key for a sealed recording (S7-T1).
    """

    def __init__(
        self,
        directory: Path,
        *,
        realtime: bool = False,
        speed: float = 1.0,
        salvage: bool = False,
        key: DataKey | None = None,
    ) -> None:
        if (
            isinstance(speed, bool)
            or not isinstance(speed, int | float)
            or not 1e-6 <= speed <= 1e6
        ):
            raise ValueError(f"speed must be in 1e-6..1e6, got {speed!r}")
        self.directory = Path(directory)
        self._realtime = realtime
        self._salvage = salvage
        self._speed = float(speed)
        self._key = key
        header = read_header(self.directory, key)
        self._width, self._height = header["width"], header["height"]
        self._frame_bytes = self._width * self._height
        self._info = SourceInfo(
            name=f"replay:{clean_name(header.get('source')) or 'recording'}",
            width=self._width,
            height=self._height,
            fps=float(header["fps"]),
        )
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._running = False
        self._used = False
        self._index: Readable | None = None
        self._frames: Readable | None = None
        self._total = 0
        self._delivered = 0
        self._last: tuple[int, int] | None = None
        self._t0: tuple[int, int] | None = None  # (first sensor ts, wall clock ns)
        # A frame already read from disk but not yet returned (realtime wait timed out).
        self._pending: tuple[int, int, dict[str, Any], bytes] | None = None

    @property
    def info(self) -> SourceInfo:
        return self._info

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        with self._lock:
            if self._running:
                raise SourceNotStartedError("FileReplaySource is already running")
            if self._used:
                raise SourceNotStartedError("FileReplaySource is single-use; create a new one")
            self._used = True
            index, _ = _open_data(self.directory / INDEX_FILE, self._key, salvage=self._salvage)
            try:
                frames, size = _open_data(
                    self.directory / FRAMES_FILE, self._key, salvage=self._salvage
                )
            except BaseException:
                index.close()
                raise
            try:
                header = _parse_header(index)
                if (header["width"], header["height"]) != (self._width, self._height):
                    raise ReplayFormatError("header changed after the source was created")
                if size % self._frame_bytes and not self._salvage:
                    raise ReplayFormatError(f"{FRAMES_FILE}: size is not a whole number of frames")
            except BaseException:
                index.close()
                frames.close()
                raise
            self._index, self._frames = index, frames
            self._total = size // self._frame_bytes
            self._running = True

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            self._used = True
            self._running = False
            streams, self._index, self._frames = (self._index, self._frames), None, None
        for stream in streams:
            if stream is not None:
                stream.close()

    def _next_record(self, stream: Readable) -> tuple[int, int, dict[str, Any]] | None:
        what = f"frame record {self._delivered + 1}"
        line = _read_line(stream, what, torn_is_end=self._salvage)
        if line is None:
            return None
        record = _loads(line, what)
        keys = set(record)
        if (
            not {"index", "sensor_ts_ns", "metadata"}
            <= keys
            <= {
                "index",
                "sensor_ts_ns",
                "metadata",
                "skipped",
            }
        ):
            raise ReplayFormatError(f"{what}: needs index, sensor_ts_ns, metadata (+ skipped)")
        index = _int(record, "index", what, high=MAX_INT)
        ts = _int(record, "sensor_ts_ns", what, high=MAX_INT)
        metadata = record["metadata"]
        if not isinstance(metadata, dict):
            raise ReplayFormatError(f"{what}: 'metadata' must be an object")
        if "skipped" in record:
            skipped = record["skipped"]
            if not isinstance(skipped, list) or not all(isinstance(k, str) for k in skipped):
                raise ReplayFormatError(f"{what}: 'skipped' must be a list of strings")
            metadata = {**metadata, SKIPPED_KEY: skipped}
        if self._last is not None and (index <= self._last[0] or ts <= self._last[1]):
            raise ReplayFormatError(f"{what}: index and sensor_ts_ns must strictly increase")
        return index, ts, metadata

    def _pace(self, ts: int, timeout: float | None) -> None:
        """Wait until the frame is due. After ``timeout`` seconds raise TimeoutError
        (the frame stays pending); stop() ends the wait with SourceStoppedError."""
        now = time.monotonic_ns()
        if self._t0 is None:
            self._t0 = (ts, now)
            return
        due = self._t0[1] + (ts - self._t0[0]) * _NS_PER_S // int(self._speed * _NS_PER_S)
        give_up = (
            None
            if timeout is None or math.isnan(timeout) or timeout == math.inf
            else now + int(max(0.0, timeout) * _NS_PER_S)
        )
        while True:
            now = time.monotonic_ns()
            if now >= due:
                return
            if give_up is not None and now >= give_up:
                raise TimeoutError("next replay frame is not due within the timeout")
            end = due if give_up is None else min(due, give_up)
            if self._stop_event.wait(min(_WAIT_CHUNK_S, (end - now) / _NS_PER_S)):
                raise SourceStoppedError("source stopped while waiting for a frame")

    def _load_next(
        self, index_stream: Readable, frames: Readable
    ) -> tuple[int, int, dict[str, Any], bytes]:
        """Read the next record and its pixels. Caller holds the lock."""
        record = self._next_record(index_stream)
        if record is None:
            if self._delivered != self._total and not self._salvage:
                raise ReplayFormatError(
                    f"{INDEX_FILE} has {self._delivered} frames, {FRAMES_FILE} has {self._total}"
                )
            raise EndOfStream
        if self._delivered >= self._total:
            if self._salvage:  # the crash came after the index line was buffered
                raise EndOfStream
            raise ReplayFormatError(f"{FRAMES_FILE} ends before {INDEX_FILE}")
        data = frames.read(self._frame_bytes)
        if len(data) != self._frame_bytes:
            raise ReplayFormatError(f"{FRAMES_FILE} is truncated")
        return (*record, data)

    def read(self, timeout: float | None = None) -> Frame:
        with self._lock:
            if not self._running or self._index is None or self._frames is None:
                raise SourceNotStartedError("call start() before read()")
            if self._pending is None:
                try:
                    self._pending = self._load_next(self._index, self._frames)
                except (SealedFormatError, SealedKeyError) as exc:
                    raise ReplayFormatError(f"sealed recording: {exc}") from None
            index, ts, metadata, data = self._pending
        if self._realtime:
            self._pace(ts, timeout)  # TimeoutError keeps the frame pending
        self._pending = None
        pixels = np.frombuffer(data, dtype=np.uint8).reshape(self._height, self._width).copy()
        pixels.setflags(write=False)
        frame = Frame(index=index, sensor_ts_ns=ts, pixels=pixels, metadata=metadata)
        self._last = (index, ts)
        self._delivered += 1
        return frame
