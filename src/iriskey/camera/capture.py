"""CaptureManager: the single owner of a started CameraSource (A10, A11, P1-T6).

One capture thread reads frames and publishes them on a FrameBus. Capability calls
(H.264 encoder, stills) are queued and run **on that thread, between two reads**, so
nothing else ever touches the source. Sinks use the manager, never the source.

- Reads use a short timeout (A10), so stop() and queued calls are served quickly. If no
  frame arrives for ``stall_timeout`` seconds the camera is treated as failed.
- A source failure ends the loop: ``error`` holds it (no frame data in it), pending calls
  fail with it, and the bus is closed so subscribers drain and end. Recovery is a process
  restart (A12); the ``camera_error`` event comes in P1-T8.
- The manager does not start or stop the source: ``owned_camera()`` does.

Sensor gaps (frames the sensor delivered late or dropped, ISSUE-015) are counted from
``sensor_ts_ns``; recorder drops are counted by the bus.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from iriskey.camera.capabilities import (
    CapabilityError,
    EncoderCapable,
    EncoderSettings,
    StillCapable,
)
from iriskey.camera.source import (
    CameraSource,
    EndOfStream,
    SourceError,
    SourceFailedError,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.core.bus import BusClosedError, FrameBus
from iriskey.core.frame import Frame

T = TypeVar("T")
GAP_FACTOR = 1.5  # an interval over 1.5 frame periods counts as a sensor gap


class CaptureStoppedError(SourceError):
    """The capture loop is not running (never started, stopped, or failed)."""


@dataclass(frozen=True)
class CaptureStats:
    frames: int  # frames read and published
    sensor_gaps: int  # intervals longer than GAP_FACTOR frame periods
    stills: int
    running: bool


class CaptureManager:
    """Run the capture loop for a started source; serve capability calls on its thread."""

    def __init__(
        self,
        source: CameraSource,
        bus: FrameBus,
        *,
        read_timeout: float = 0.1,
        stall_timeout: float | None = None,
        on_frame: Callable[[Frame], None] | None = None,
    ) -> None:
        if not 0 < read_timeout <= 1:
            raise ValueError("read_timeout must be in (0, 1] s")
        self.source = source
        self.bus = bus
        self._read_timeout = read_timeout
        self._stall_timeout = (
            stall_timeout if stall_timeout is not None else max(2.0, source.default_timeout())
        )
        self._on_frame = on_frame
        self._calls: queue.SimpleQueue[tuple[Callable[[], Any], Future[Any]]] = queue.SimpleQueue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._error: BaseException | None = None
        self._frames = 0
        self._gaps = 0
        self._stills = 0
        self._last_ts: int | None = None

    # --- lifecycle --------------------------------------------------------------------

    def start(self) -> None:
        if not self.source.is_running:
            raise SourceNotStartedError("start the source (owned_camera) before the manager")
        with self._lock:
            if self._thread is not None:
                raise RuntimeError("CaptureManager is single-use and already started")
            self._thread = threading.Thread(target=self._run, name="iriskey-capture", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """End the loop and wait for the thread. If it does not end in ``timeout`` (stuck
        in the camera), stop the source too (A10: stop() before join())."""
        self._stop.set()
        thread = self._thread
        if thread is None or thread is threading.current_thread():
            return
        thread.join(timeout)
        if thread.is_alive():
            self.source.stop()
            thread.join(timeout)

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive() and not self._stop.is_set()

    @property
    def error(self) -> BaseException | None:
        """The failure that ended the loop, or None."""
        return self._error

    def stats(self) -> CaptureStats:
        return CaptureStats(self._frames, self._gaps, self._stills, self.running)

    def __enter__(self) -> CaptureManager:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # --- the loop ---------------------------------------------------------------------

    def _run(self) -> None:
        fps = self.source.info.fps
        last_frame = time.monotonic()
        try:
            while not self._stop.is_set():
                self._serve_calls()
                try:
                    frame = self.source.read(timeout=self._read_timeout)
                except TimeoutError:
                    if time.monotonic() - last_frame > self._stall_timeout:
                        raise SourceFailedError(  # noqa: B904 - the timeout is the cause
                            f"no frame for {self._stall_timeout:.1f} s: camera stalled"
                        )
                    continue
                last_frame = time.monotonic()
                self._count(frame, fps)
                if self._on_frame is not None:
                    self._on_frame(frame)
                self.bus.publish(frame)
        except (SourceStoppedError, EndOfStream, BusClosedError):
            pass
        except BaseException as exc:  # noqa: BLE001 - kept in .error; the owner exits (A12)
            self._error = exc
        finally:
            self._stop.set()
            self._fail_calls(self._error or CaptureStoppedError("capture stopped"))
            self.bus.close()

    def _count(self, frame: Frame, fps: float) -> None:
        if self._last_ts is not None and fps > 0:
            if frame.sensor_ts_ns - self._last_ts > GAP_FACTOR * 1e9 / fps:
                self._gaps += 1
        self._last_ts = frame.sensor_ts_ns
        self._frames += 1

    def _serve_calls(self) -> None:
        while True:
            try:
                fn, future = self._calls.get_nowait()
            except queue.Empty:
                return
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn())
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                future.set_exception(exc)
                if isinstance(exc, SourceFailedError) and not isinstance(exc, CapabilityError):
                    raise  # the camera failed: end the loop (A12)

    def _fail_calls(self, error: BaseException) -> None:
        while True:
            try:
                _fn, future = self._calls.get_nowait()
            except queue.Empty:
                return
            if future.set_running_or_notify_cancel():
                future.set_exception(CaptureStoppedError(f"capture ended: {error}"))

    # --- capability calls (any thread) ------------------------------------------------

    def call(self, fn: Callable[[], T], timeout: float) -> T:
        """Run ``fn`` on the capture thread between two reads; wait at most ``timeout``."""
        if threading.current_thread() is self._thread:
            return fn()
        if not self.running:
            raise CaptureStoppedError(f"capture is not running ({self._error or 'stopped'})")
        future: Future[T] = Future()
        self._calls.put((fn, future))
        if not self.running:  # the loop may have ended after the check above
            self._fail_calls(self._error or CaptureStoppedError("capture stopped"))
        try:
            return future.result(timeout)
        except FutureTimeout:
            future.cancel()
            raise TimeoutError(f"capture thread did not run the call within {timeout} s") from None

    def supports(self, capability: type) -> bool:
        return isinstance(self.source, capability)

    def _encoder(self) -> EncoderCapable:
        if not isinstance(self.source, EncoderCapable):
            raise CapabilityError(f"{self.source.info.name} has no hardware encoder")
        return self.source

    def start_video(self, path: Path, settings: EncoderSettings, timeout: float = 5.0) -> None:
        encoder = self._encoder()
        self.call(lambda: encoder.start_encoder(path, settings), timeout)

    def stop_video(self, timeout: float = 5.0) -> None:
        encoder = self._encoder()
        if not self.running:
            return  # the source's close stopped the encoder and closed the file
        self.call(encoder.stop_encoder, timeout)

    @property
    def video_running(self) -> bool:
        return isinstance(self.source, EncoderCapable) and self.source.encoder_running

    def capture_still(self, timeout: float = 5.0) -> Frame:
        if not isinstance(self.source, StillCapable):
            raise CapabilityError(f"{self.source.info.name} cannot take stills")
        still_source = self.source

        def take() -> Frame:
            still = still_source.capture_still(timeout)
            self._stills += 1
            self._last_ts = None  # the mode switch is not a sensor gap
            return still

        return self.call(take, timeout + 1.0)
