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

import contextlib
import queue
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any, BinaryIO, TypeVar

from iriskey.camera.capabilities import (
    CapabilityError,
    ControlCapable,
    EncoderCapable,
    EncoderSettings,
    StillCapable,
)
from iriskey.camera.controls import ControlRequest, validate_controls
from iriskey.camera.source import (
    CameraSource,
    EndOfStream,
    SourceError,
    SourceFailedError,
    SourceInfo,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.core.bus import BusClosedError, FrameBus
from iriskey.core.frame import Frame

T = TypeVar("T")
GAP_FACTOR = 1.5  # an interval over 1.5 frame periods counts as a sensor gap


def _undo(done: Future[Any], undo: Callable[[Any], None]) -> None:
    """Done-callback of a call whose caller timed out: undo a late success."""
    if done.cancelled() or done.exception() is not None:
        return
    with contextlib.suppress(Exception):
        undo(done.result())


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
        self._source = source  # private: sinks never touch the source (A11, ISSUE-024)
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
        self._beat = time.monotonic()  # last step of the loop, see silent_s
        self._last_ts: int | None = None
        self._last_frame: tuple[int, int] | None = None  # (index, sensor ts) last read
        self._still_lock = threading.Lock()
        self._still_hooks: list[tuple[Callable[[], None], Callable[[], None]]] = []

    # --- lifecycle --------------------------------------------------------------------

    def start(self) -> None:
        if not self._source.is_running:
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
            self._source.stop()
            thread.join(timeout)

    def wait(self, timeout: float | None = None) -> BaseException | None:
        """Wait until the loop ends (stop, end of stream or failure); return the error
        or None. For the owner (P1-T8): on an error emit ``camera_error`` and exit (A12).
        Raises TimeoutError if the loop is still running after ``timeout``."""
        thread = self._thread
        if thread is None:
            raise RuntimeError("the manager was never started")
        thread.join(timeout)
        if thread.is_alive():
            raise TimeoutError("capture loop is still running")
        return self._error

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive() and not self._stop.is_set()

    @property
    def info(self) -> SourceInfo:
        """The source's output (size, applied frame rate, name)."""
        return self._source.info

    @property
    def error(self) -> BaseException | None:
        """The failure that ended the loop, or None."""
        return self._error

    @property
    def silent_s(self) -> float:
        """Seconds since the loop last made a step. Reads have a short timeout, so a large
        value means the thread is inside a long call, or stuck in the camera library where
        its own stall check can not run (ISSUE-077). For the owner to watch."""
        return time.monotonic() - self._beat

    def stats(self) -> CaptureStats:
        return CaptureStats(self._frames, self._gaps, self._stills, self.running)

    def __enter__(self) -> CaptureManager:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # --- the loop ---------------------------------------------------------------------

    def _run(self) -> None:
        last_frame = time.monotonic()
        try:
            while not self._stop.is_set():
                t_calls = self._beat = time.monotonic()
                if self._serve_calls():
                    # A still or encoder start may take seconds: that time is not a stall
                    # (ISSUE-024). Only the time spent in calls is excused, so many short
                    # calls never hide a real stall (ISSUE-027).
                    last_frame += time.monotonic() - t_calls
                try:
                    frame = self._source.read(timeout=self._read_timeout)
                except TimeoutError:
                    if time.monotonic() - last_frame > self._stall_timeout:
                        raise SourceFailedError(  # noqa: B904 - the timeout is the cause
                            f"no frame for {self._stall_timeout:.1f} s: camera stalled"
                        )
                    continue
                last_frame = time.monotonic()
                self._count(frame)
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

    def _count(self, frame: Frame) -> None:
        fps = self._source.info.fps  # the applied rate is known after the first frame
        if self._last_ts is not None and fps > 0:
            if frame.sensor_ts_ns - self._last_ts > GAP_FACTOR * 1e9 / fps:
                self._gaps += 1
        self._last_ts = frame.sensor_ts_ns
        self._last_frame = (frame.index, frame.sensor_ts_ns)
        self._frames += 1

    def _serve_calls(self) -> bool:
        """Run queued calls; True if at least one ran."""
        ran = False
        while True:
            try:
                fn, future = self._calls.get_nowait()
            except queue.Empty:
                return ran
            if not future.set_running_or_notify_cancel():
                continue
            ran = True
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

    def call(
        self,
        fn: Callable[[], T],
        timeout: float,
        *,
        undo_late: Callable[[T], None] | None = None,
    ) -> T:
        """Run ``fn`` on the capture thread between two reads; wait at most ``timeout``.

        If the wait times out while ``fn`` is already running, ``fn`` may still succeed
        after the caller has given up: ``undo_late`` is then called with its result (on
        the capture thread), e.g. to stop an encoder nobody holds a handle for (ISSUE-027).
        """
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
            if not future.cancel() and undo_late is not None:
                future.add_done_callback(lambda done: _undo(done, undo_late))
            raise TimeoutError(f"capture thread did not run the call within {timeout} s") from None

    def supports(self, capability: type) -> bool:
        return isinstance(self._source, capability)

    def _encoder(self) -> EncoderCapable:
        if not isinstance(self._source, EncoderCapable):
            raise CapabilityError(f"{self._source.info.name} has no hardware encoder")
        return self._source

    def start_video(self, settings: EncoderSettings, output: BinaryIO, timeout: float = 5.0) -> int:
        """Start a hardware encoder into ``output`` (owned by the caller); return its handle."""
        encoder = self._encoder()
        return self.call(
            lambda: encoder.start_encoder(settings, output),
            timeout,
            undo_late=encoder.stop_encoder,  # a start that finished too late is undone
        )

    def stop_video(self, handle: int, timeout: float = 5.0) -> None:
        """Stop that encoder. The caller then closes its output (not on this thread)."""
        encoder = self._encoder()
        thread = self._thread
        if thread is not None and not self.running:
            thread.join(timeout)  # the loop is ending: let the reader leave first
            if thread.is_alive():
                raise CaptureStoppedError("capture thread did not end; encoder not stopped")
        if thread is None or not thread.is_alive():
            # No reader left, so nothing races the source: stop it directly (ISSUE-024).
            encoder.stop_encoder(handle)
            return
        try:
            self.call(lambda: encoder.stop_encoder(handle), timeout)
        except CaptureStoppedError:
            # The loop ended while the call waited: stop directly once the reader is gone.
            thread.join(timeout)
            if thread.is_alive():
                raise
            encoder.stop_encoder(handle)

    def set_controls(self, controls: Mapping[str, float], timeout: float = 2.0) -> ControlRequest:
        """Change controls on the capture thread, between two reads (P2-T2). Returns
        where the change sits: the last frame read before it and, from the measured delay,
        the first frame that shows it. Validated before the camera is touched."""
        clean = validate_controls(controls)
        if not isinstance(self._source, ControlCapable):
            raise CapabilityError(f"{self._source.info.name} has no run-time controls")
        source = self._source

        def apply() -> ControlRequest:
            last = self._last_frame  # capture thread: no frame is read during this call
            source.set_controls(clean)
            index, ts = last if last is not None else (None, None)
            return ControlRequest.after(index, ts, clean)

        return self.call(apply, timeout)

    @property
    def encoders_running(self) -> int:
        """Hardware encoders running now (recorder video, preview, ...)."""
        return self._source.encoders_running if isinstance(self._source, EncoderCapable) else 0

    def still_guard(self) -> threading.Lock:
        """Hold this while a sink starts and registers its hooks, so a still that is in
        progress finishes first (the new video is then paused by the next still). Lock
        order: still guard, then the sink's own lock."""
        return self._still_lock

    def add_still_hooks(
        self, pause: Callable[[], None], resume: Callable[[], None]
    ) -> Callable[[], None]:
        """Register a sink that must pause for a still (D17: a running video). Returns a
        function that removes the hooks. Hooks run on the thread that asked for the
        still, never on the capture thread; ``pause`` must stop the sink's encoder."""
        entry = (pause, resume)
        with self._lock:
            self._still_hooks.append(entry)

        def remove() -> None:
            with self._lock:
                if entry in self._still_hooks:
                    self._still_hooks.remove(entry)

        return remove

    def capture_still(self, timeout: float = 5.0) -> Frame:
        """A full-resolution still (D17): pause every registered sink (the video stops
        its encoder and closes its segment), switch mode, capture, switch back, then let
        the sinks resume (a video continues in a new segment). One still at a time."""
        if not isinstance(self._source, StillCapable):
            raise CapabilityError(f"{self._source.info.name} cannot take stills")
        still_source = self._source

        def take() -> Frame:
            still = still_source.capture_still(timeout)
            self._stills += 1
            self._last_ts = None  # the mode switch is not a sensor gap
            return still

        with self._still_lock:
            with self._lock:
                hooks = list(self._still_hooks)
            resumes: list[Callable[[], None]] = []
            try:
                for pause, resume in hooks:
                    pause()
                    resumes.append(resume)
                return self.call(take, timeout + 1.0)
            finally:
                for resume in resumes:
                    # A sink reports its own resume failure (e.g. its video ends).
                    with contextlib.suppress(Exception):
                        resume()
