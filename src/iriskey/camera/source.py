"""CameraSource: the port every camera adapter implements.

Adapters: SyntheticSource (tests), Picamera2Source (P1-T2), FileReplaySource (P1-T5).
Only one process may own the real camera; a source owns it between start() and stop().
Process-level ownership (lock file, busy check, signal and exit cleanup) lives in
``camera.ownership.owned_camera()``; the real camera starts only inside it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from types import TracebackType
from typing import Self

from iriskey.core.frame import Frame


class SourceError(Exception):
    """Base class for camera source errors (catch this for any source failure)."""


class SourceNotStartedError(SourceError, RuntimeError):
    """read() was called before start(), or start() was called on a used source."""


class SourceStoppedError(SourceError):
    """stop() was called (possibly from another thread) while read() was waiting."""


class SourceFailedError(SourceError):
    """The device failed or was lost (open, configure or capture error)."""


class CameraBusyError(SourceFailedError):
    """Another process owns the camera. The message names the holder when known."""


class CameraCloseError(SourceFailedError):
    """The camera did not close in time; this process may still hold it (exit to free it)."""


class EndOfStream(Exception):  # noqa: N818 - a normal end, not an error
    """The source has no more frames (finite synthetic or replay source)."""


@dataclass(frozen=True)
class SourceInfo:
    """Description of a source's output.

    Before start() it reflects the requested configuration; after start() the
    configuration the device actually applied (e.g. the real frame rate).
    """

    name: str
    width: int
    height: int
    fps: float


class CameraSource(ABC):
    """A source of Frames.

    Contract:
    - **Single-use:** start() once, stop() once or more. start() while running, or
      after stop(), raises SourceNotStartedError. To reconnect, create a new source.
    - **Failed start:** if start() raises, the source is left stopped with the device
      released (adapters must clean up before raising).
    - **read():** returns the next Frame in order; ``index`` and ``sensor_ts_ns``
      strictly increase. Raises SourceNotStartedError if not running, TimeoutError if
      no frame arrives within ``timeout`` seconds, SourceStoppedError if stop() is
      called while waiting, SourceFailedError if the device fails, EndOfStream when a
      finite source ends.
    - **Threads:** one reader thread calls read(). stop() is safe from any thread and
      makes a blocked read() return promptly with SourceStoppedError.
    - **stop():** releases the device; idempotent and safe after errors.
    - Use as a context manager to guarantee stop(), also when start() fails.
    """

    @property
    @abstractmethod
    def info(self) -> SourceInfo:
        """Output size, frame rate and source name (see SourceInfo)."""

    @property
    @abstractmethod
    def is_running(self) -> bool:
        """True between a successful start() and stop()."""

    @abstractmethod
    def start(self) -> None:
        """Begin delivering frames."""

    @abstractmethod
    def stop(self) -> None:
        """Stop delivering frames and release the device. Idempotent, any thread."""

    @abstractmethod
    def read(self, timeout: float | None = None) -> Frame:
        """Return the next frame (blocking up to ``timeout`` seconds; None = no limit)."""

    def default_timeout(self) -> float:
        """Read timeout used by iteration: 5 frame periods, at least 1 second."""
        return max(1.0, 5.0 / self.info.fps)

    def __enter__(self) -> Self:
        try:
            self.start()
        except BaseException:
            self.stop()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()

    def __iter__(self) -> Iterator[Frame]:
        """Yield frames until EndOfStream; a stalled source raises TimeoutError."""
        timeout = self.default_timeout()
        while True:
            try:
                yield self.read(timeout=timeout)
            except EndOfStream:
                return
