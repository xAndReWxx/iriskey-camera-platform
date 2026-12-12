"""Picamera2Source: the CameraSource adapter for the Pi camera (imx708 NoIR).

Picamera2 is imported lazily inside start(), so this module imports on machines
without it (laptop tests use a fake camera through ``camera_factory``).

Threading (contract in camera/source.py; review findings in ISSUE-016):
- ``wait(job, timeout)`` cannot be interrupted, so read() waits in short slices and
  checks the stop flag between them.
- A capture job that timed out is kept and reused by the next read(); abandoning it
  would hold a camera buffer.
- The reader marks itself *busy* while it holds a job or request. stop() waits for the
  busy section to end (bounded: one poll slice plus one copy) before stopping and
  closing the camera, so a request is never released on a closed camera. If stop() is
  called on the reader's own thread (e.g. a signal handler), the reader closes the
  camera itself when it leaves the busy section.
- camera.stop()/close() run outside the lock (no deadlock with Picamera2's own thread).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError
from typing import Any

import numpy as np

from iriskey.camera.profiles import CameraProfile
from iriskey.camera.source import (
    CameraBusyError,
    CameraSource,
    SourceFailedError,
    SourceInfo,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.core.frame import Frame

REQUIRED_METADATA = ("SensorTimestamp", "ExposureTime", "AnalogueGain", "LensPosition")
STOP_WAIT_S = 2.0  # longest stop() waits for a busy reader before closing anyway


def _default_factory() -> Any:
    from picamera2 import Picamera2  # lazy: only on the Pi

    return Picamera2()


def _is_busy(exc: BaseException) -> bool:
    """libcamera reports a camera held by another process as EBUSY in the cause chain."""
    seen = 0
    current: BaseException | None = exc
    while current is not None and seen < 10:
        text = str(current).lower()
        if "resource busy" in text or "failed to acquire camera" in text:
            return True
        current = current.__cause__ or current.__context__
        seen += 1
    return False


def _close_camera(camera: Any) -> None:
    try:
        camera.stop()
    except Exception:  # noqa: BLE001, S110 - best effort; close() still runs
        pass
    try:
        camera.close()
    except Exception:  # noqa: BLE001, S110 - nothing more to release
        pass


class Picamera2Source(CameraSource):
    """Frames from the Pi camera, configured from a CameraProfile.

    Frames carry the Y plane of YUV420 output, ``SensorTimestamp`` as ``sensor_ts_ns``
    and the full per-frame metadata. ``REQUIRED_METADATA`` must be present and the
    timestamps must strictly increase, otherwise read() raises SourceFailedError.
    """

    def __init__(
        self,
        profile: CameraProfile,
        *,
        camera_factory: Callable[[], Any] = _default_factory,
        poll_interval: float = 0.05,
    ) -> None:
        if not 0 < poll_interval <= STOP_WAIT_S / 4:
            raise ValueError(f"poll_interval must be in (0, {STOP_WAIT_S / 4}] s")
        self._profile = profile
        self._factory = camera_factory
        self._poll = poll_interval
        self._info = SourceInfo(
            name=f"picamera2:{profile.name}",
            width=profile.width,
            height=profile.height,
            fps=profile.fps,
        )
        self._cond = threading.Condition()
        self._camera: Any = None
        self._pending: Any = None
        self._running = False
        self._used = False
        self._stopped = threading.Event()
        self._busy_thread: int | None = None
        self._close_on_exit: Any = None
        self._delivered = 0
        self._last_ts: int | None = None

    @property
    def info(self) -> SourceInfo:
        return self._info

    @property
    def is_running(self) -> bool:
        return self._running

    # --- lifecycle ------------------------------------------------------------------

    def start(self) -> None:
        with self._cond:
            if self._running:
                raise SourceNotStartedError("Picamera2Source is already running")
            if self._used:
                raise SourceNotStartedError("Picamera2Source is single-use; create a new one")
            self._used = True
        p = self._profile
        step = "open"
        camera: Any = None
        try:
            camera = self._factory()
            step = "configure"
            config = camera.create_video_configuration(
                main={"size": (p.width, p.height), "format": "YUV420"},
                sensor={"output_size": (p.sensor_width, p.sensor_height), "bit_depth": 10},
                buffer_count=p.buffer_count,
                controls=p.libcamera_controls(),
            )
            camera.configure(config)
            step = "start"
            camera.start()
        except BaseException as exc:
            if camera is not None:
                _close_camera(camera)
            if isinstance(exc, Exception) and _is_busy(exc):
                raise CameraBusyError(
                    "camera is busy: another process holds it (libcamera: resource busy)"
                ) from exc
            if isinstance(exc, ImportError):
                raise SourceFailedError(f"picamera2 is not available: {exc}") from exc
            if isinstance(exc, Exception):
                raise SourceFailedError(f"camera {step} failed: {exc}") from exc
            raise
        with self._cond:
            if not self._stopped.is_set():
                self._camera = camera
                self._running = True
                return
        # stop() ran while the camera was opening: honour it.
        _close_camera(camera)
        raise SourceStoppedError("stop() was called during start()")

    def stop(self) -> None:
        """Stop and release the camera; safe from any thread, idempotent.

        From another thread this returns once the camera is closed (it waits at most
        STOP_WAIT_S for a busy reader). On the reader's own thread (a signal handler),
        the close happens when the interrupted read() unwinds: wait for the reader to
        exit before opening the camera again (P1-T3).
        """
        self._stopped.set()
        with self._cond:
            self._used = True
            self._running = False
            if self._busy_thread == threading.get_ident():
                # Called from the reader's own thread (signal handler): it closes on exit.
                self._close_on_exit, self._camera = self._camera, None
                return
            deadline = time.monotonic() + STOP_WAIT_S
            while self._busy_thread is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break  # reader stuck inside Picamera2: close anyway
                self._cond.wait(remaining)
            camera, self._camera, self._pending = self._camera, None, None
            deferred, self._close_on_exit = self._close_on_exit, None
        for cam in (camera, deferred):
            if cam is not None:
                _close_camera(cam)

    # --- reading --------------------------------------------------------------------

    def _enter_busy(self) -> Any:
        with self._cond:
            if self._stopped.is_set() or self._camera is None:
                raise SourceStoppedError("source stopped")
            self._busy_thread = threading.get_ident()
            return self._camera

    def _leave_busy(self) -> None:
        # Safe when _enter_busy() did not complete. The deferred camera stays referenced
        # until it is closed, so an interrupt here cannot lose it (stop() closes it too).
        with self._cond:
            self._busy_thread = None
            self._cond.notify_all()
            camera = self._close_on_exit
        if camera is not None:
            _close_camera(camera)
            self._close_on_exit = None

    def _wait_for_request(self, camera: Any, timeout: float | None) -> Any:
        """Return a completed request. Runs inside the busy section."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self._stopped.is_set():
                raise SourceStoppedError("source stopped while waiting for a frame")
            slice_s = self._poll
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"no frame within {timeout} s")
                slice_s = min(slice_s, remaining)
            try:
                if self._pending is None:
                    self._pending = camera.capture_request(wait=False)
                request = camera.wait(self._pending, timeout=slice_s)
            except TimeoutError:
                continue
            except CancelledError as exc:
                self._pending = None
                if self._stopped.is_set():
                    raise SourceStoppedError("capture cancelled by stop()") from exc
                raise SourceFailedError("capture cancelled by the camera") from exc
            except Exception as exc:
                self._pending = None
                if self._stopped.is_set():
                    raise SourceStoppedError("camera closed by stop()") from exc
                raise SourceFailedError(f"capture failed: {exc}") from exc
            self._pending = None
            return request

    def _take(self, request: Any) -> tuple[np.ndarray, dict[str, Any]]:
        """Copy the Y plane and metadata out of the request, then release it."""
        error: SourceFailedError | None = None
        try:
            array = request.make_array("main")
            metadata = request.get_metadata()
            h, w = self._profile.height, self._profile.width
            # One owned, contiguous copy (make_array also copies; see ISSUE-016, P2-T1).
            y_plane = np.array(array[:h, :w], dtype=np.uint8, copy=True)
        except Exception as exc:
            error = SourceFailedError(f"reading the frame failed: {exc}")
            error.__cause__ = exc
        try:
            request.release()
        except Exception as exc:
            if error is None:  # never hide the first error
                error = SourceFailedError(f"releasing the frame failed: {exc}")
                error.__cause__ = exc
        if error is not None:
            if self._stopped.is_set():
                raise SourceStoppedError("camera closed by stop()") from error
            raise error
        return y_plane, metadata

    def read(self, timeout: float | None = None) -> Frame:
        if not self._running:
            raise SourceNotStartedError("call start() before read()")
        try:
            camera = self._enter_busy()
            request = self._wait_for_request(camera, timeout)
            y_plane, metadata = self._take(request)
        finally:
            self._leave_busy()
        missing = [key for key in REQUIRED_METADATA if key not in metadata]
        if missing:
            raise SourceFailedError(f"frame metadata missing {missing}")
        ts = int(metadata["SensorTimestamp"])
        if self._last_ts is not None and ts <= self._last_ts:
            raise SourceFailedError(f"sensor timestamp did not increase ({ts} <= {self._last_ts})")
        self._last_ts = ts
        y_plane.setflags(write=False)
        frame = Frame(index=self._delivered, sensor_ts_ns=ts, pixels=y_plane, metadata=metadata)
        if self._delivered == 0 and metadata.get("FrameDuration"):
            applied = 1_000_000 / float(metadata["FrameDuration"])
            self._info = SourceInfo(self._info.name, self._info.width, self._info.height, applied)
        self._delivered += 1
        return frame
