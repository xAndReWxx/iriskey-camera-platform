"""FileReplaySource: replay recorded frames with their original timestamps (P1-T5).

Recording format, version 1 (a directory; **no pickle**, nothing executable):

- ``frames.y``: the Y planes, ``width * height`` bytes each, back to back, in order.
  Frame k starts at byte ``k * width * height``: no offsets are stored, so a recording
  cannot point outside its data.
- ``frames.jsonl``: UTF-8 JSON lines. Line 1 is the header
  ``{"format": "iriskey-replay", "version": 1, "width", "height", "fps", "source"}``;
  then one line per frame ``{"index", "sensor_ts_ns", "metadata"}``.

Metadata is stored as JSON: tuples come back as lists and numpy numbers as Python
numbers; pixels, ``index`` and ``sensor_ts_ns`` come back identical.

Recordings hold biometric images: write them only under ``data/`` (laptop) or
``~/iriskey-data`` (Pi). The writer creates the directory 0700 and the files 0600 and
never overwrites. The reader treats a recording as untrusted input: size limits, strict
types, no NaN/Infinity, strictly increasing index and timestamps, regular files only.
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
from types import TracebackType
from typing import IO, Any, Self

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

FORMAT = "iriskey-replay"
VERSION = 1
FRAMES_FILE = "frames.y"
INDEX_FILE = "frames.jsonl"
MAX_SIDE = 16384  # pixels; larger than any IMX708 mode
MAX_LINE = 64 * 1024  # bytes per JSON line
_NS_PER_S = 10**9


class ReplayFormatError(SourceFailedError):
    """The recording is malformed (bad header, record, sizes or order)."""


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
    raise TypeError(f"metadata value of type {type(value).__name__} is not JSON-safe")


def _dumps(obj: Any) -> str:
    return json.dumps(obj, default=_jsonable, allow_nan=False, separators=(",", ":"))


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not allowed")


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
            line.decode("utf-8"), parse_constant=_no_constant, object_pairs_hook=_unique_keys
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


# --- writing --------------------------------------------------------------------------


def _open_new(path: Path) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    return os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)


class ReplayWriter:
    """Write frames to a new recording directory (used by tests now, the recorder later).

    The directory must not exist; its parent must. Use as a context manager.
    """

    def __init__(
        self, directory: Path, *, width: int, height: int, fps: float, source: str = ""
    ) -> None:
        for name, side in (("width", width), ("height", height)):
            if isinstance(side, bool) or not isinstance(side, int) or not 0 < side <= MAX_SIDE:
                raise ValueError(f"{name} must be an int in 1..{MAX_SIDE}, got {side!r}")
        if isinstance(fps, bool) or not isinstance(fps, int | float) or not 0 < fps < math.inf:
            raise ValueError(f"fps must be > 0, got {fps!r}")
        self.directory = Path(directory)
        self.width, self.height, self.fps = width, height, float(fps)
        self._header = {
            "format": FORMAT,
            "version": VERSION,
            "width": width,
            "height": height,
            "fps": self.fps,
            "source": str(source),
        }
        self._frames: IO[bytes] | None = None
        self._index: IO[bytes] | None = None
        self._last: tuple[int, int] | None = None
        self.count = 0

    def open(self) -> None:
        if self._frames is not None:
            raise RuntimeError("ReplayWriter is already open")
        self.directory.mkdir(mode=0o700)  # FileExistsError: never overwrite a recording
        if os.name == "posix":
            self.directory.chmod(0o700)
        self._frames = os.fdopen(_open_new(self.directory / FRAMES_FILE), "wb")
        self._index = os.fdopen(_open_new(self.directory / INDEX_FILE), "wb")
        self._index.write((_dumps(self._header) + "\n").encode("utf-8"))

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
        record = _dumps(
            {
                "index": frame.index,
                "sensor_ts_ns": frame.sensor_ts_ns,
                "metadata": dict(frame.metadata),
            }
        )
        line = (record + "\n").encode("utf-8")
        if len(line) > MAX_LINE:
            raise ValueError(f"frame metadata too large ({len(line)} bytes)")
        self._frames.write(np.ascontiguousarray(frame.pixels).tobytes())
        self._index.write(line)
        self._last = (frame.index, frame.sensor_ts_ns)
        self.count += 1

    def close(self) -> None:
        for stream in (self._frames, self._index):
            if stream is not None:
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
        self._frames = self._index = None

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


# --- reading --------------------------------------------------------------------------


def _open_regular(path: Path) -> IO[bytes]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ReplayFormatError(f"cannot open {path.name}: {exc.strerror}") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ReplayFormatError(f"{path.name} is not a regular file")
    return os.fdopen(fd, "rb")


def _read_line(stream: IO[bytes], what: str) -> bytes | None:
    line = stream.readline(MAX_LINE + 1)
    if not line:
        return None
    if len(line) > MAX_LINE or not line.endswith(b"\n"):
        raise ReplayFormatError(f"{what}: line too long or not terminated")
    return line


def read_header(directory: Path) -> dict[str, Any]:
    """Validated header of a recording (raises ReplayFormatError)."""
    with _open_regular(Path(directory) / INDEX_FILE) as index:
        return _parse_header(index)


def _parse_header(index: IO[bytes]) -> dict[str, Any]:
    line = _read_line(index, "header")
    if line is None:
        raise ReplayFormatError("header: empty index file")
    header = _loads(line, "header")
    if header.get("format") != FORMAT or header.get("version") != VERSION:
        raise ReplayFormatError(f"header: not an {FORMAT} v{VERSION} recording")
    _int(header, "width", "header", 1, MAX_SIDE)
    _int(header, "height", "header", 1, MAX_SIDE)
    fps = header.get("fps")
    if isinstance(fps, bool) or not isinstance(fps, int | float) or not 0 < fps < math.inf:
        raise ReplayFormatError("header: 'fps' must be a number > 0")
    if not isinstance(header.get("source", ""), str):
        raise ReplayFormatError("header: 'source' must be a string")
    return header


class FileReplaySource(CameraSource):
    """Frames from a recording, in order, with their recorded index and timestamps.

    Args:
        directory: the recording directory (see module docstring).
        realtime: if True, read() waits so frames come at the recorded timestamp gaps
            divided by ``speed``; stop() from another thread interrupts the wait.
        speed: playback speed for ``realtime`` (> 0; 2.0 = twice as fast).
    """

    def __init__(self, directory: Path, *, realtime: bool = False, speed: float = 1.0) -> None:
        if isinstance(speed, bool) or not isinstance(speed, int | float) or not speed > 0:
            raise ValueError(f"speed must be > 0, got {speed!r}")
        self.directory = Path(directory)
        self._realtime = realtime
        self._speed = float(speed)
        header = read_header(self.directory)
        self._width, self._height = header["width"], header["height"]
        self._frame_bytes = self._width * self._height
        self._info = SourceInfo(
            name=f"replay:{header.get('source') or self.directory.name}",
            width=self._width,
            height=self._height,
            fps=float(header["fps"]),
        )
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._running = False
        self._used = False
        self._index: IO[bytes] | None = None
        self._frames: IO[bytes] | None = None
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
            index = _open_regular(self.directory / INDEX_FILE)
            try:
                frames = _open_regular(self.directory / FRAMES_FILE)
            except BaseException:
                index.close()
                raise
            try:
                header = _parse_header(index)
                if (header["width"], header["height"]) != (self._width, self._height):
                    raise ReplayFormatError("header changed after the source was created")
                size = os.fstat(frames.fileno()).st_size
                if size % self._frame_bytes:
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

    def _next_record(self, stream: IO[bytes]) -> tuple[int, int, dict[str, Any]] | None:
        what = f"frame record {self._delivered + 1}"
        line = _read_line(stream, what)
        if line is None:
            return None
        record = _loads(line, what)
        if set(record) != {"index", "sensor_ts_ns", "metadata"}:
            raise ReplayFormatError(f"{what}: needs exactly index, sensor_ts_ns, metadata")
        index = _int(record, "index", what)
        ts = _int(record, "sensor_ts_ns", what)
        metadata = record["metadata"]
        if not isinstance(metadata, dict):
            raise ReplayFormatError(f"{what}: 'metadata' must be an object")
        if self._last is not None and (index <= self._last[0] or ts <= self._last[1]):
            raise ReplayFormatError(f"{what}: index and sensor_ts_ns must strictly increase")
        return index, ts, metadata

    def _pace(self, ts: int, timeout: float | None) -> None:
        now = time.monotonic_ns()
        if self._t0 is None:
            self._t0 = (ts, now)
            return
        due = self._t0[1] + int((ts - self._t0[0]) / self._speed)
        wait_ns = due - now
        if wait_ns <= 0:
            return
        if timeout is not None and wait_ns > timeout * _NS_PER_S:
            raise TimeoutError("next replay frame is not due within the timeout")
        if self._stop_event.wait(wait_ns / _NS_PER_S):
            raise SourceStoppedError("source stopped while waiting for a frame")

    def _load_next(
        self, index_stream: IO[bytes], frames: IO[bytes]
    ) -> tuple[int, int, dict[str, Any], bytes]:
        """Read the next record and its pixels. Caller holds the lock."""
        record = self._next_record(index_stream)
        if record is None:
            if self._delivered != self._total:
                raise ReplayFormatError(
                    f"{INDEX_FILE} has {self._delivered} frames, {FRAMES_FILE} has {self._total}"
                )
            raise EndOfStream
        if self._delivered >= self._total:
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
                self._pending = self._load_next(self._index, self._frames)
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
