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

Closing and failed opens (ISSUE-019, physical camera):
- Picamera2.stop() waits, with no time limit, for its event loop, and only wakes the loop
  when the stop is its only job. A capture job left by a timed-out read() then blocks
  stop() until a frame arrives, which may be never. So the close cancels pending jobs
  first (``cancel_all_and_flush``) and runs in a helper thread with a time limit
  (CLOSE_WAIT_S); stop() raises SourceFailedError if the camera did not close.
- A failed Picamera2() (e.g. libcamera busy) never registers with Picamera2's
  CameraManager, so the libcamera manager created while the sensor was busy stays cached
  and later opens in this process get no frames. After a failed open the cached manager
  is dropped (when no camera is open in this process), and the open error is not chained
  to the Picamera2 exception, so no reference keeps the broken manager alive.
- Each camera object is closed exactly once: whoever takes it from the source (under
  the lock) closes it; a stop() that finds a close already running waits for it
  (ISSUE-020). A close that does not finish is reported as CameraCloseError.

Picamera2 internals and its English error texts are relied on for version
``PICAMERA2_TESTED`` only (A9); the Pi hw tests check that version is installed.

Ownership: the real camera (default factory) starts only while an ``owned_camera()``
lock is held (AGENTS rule 7); test factories are not checked.

Capabilities (A11, P1-T6): ``EncoderCapable`` (hardware H.264 into a caller-owned stream) and
``StillCapable`` (full-resolution still, needs ``still_profile``). The CaptureManager calls
them on the reader thread between reads; they run inside the busy section, so stop() from
another thread waits for them like for a read. A still is refused while encoding (the
encoder is sized for the video stream). The close stops running encoders first. The
caller owns the output stream (opens it inside the data root, closes it off the capture
thread; ISSUE-023, ISSUE-024).
"""

from __future__ import annotations

import gc
import sys
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import CancelledError
from importlib import metadata
from typing import Any, BinaryIO

import numpy as np

from iriskey.camera.capabilities import CapabilityError, EncoderSettings
from iriskey.camera.controls import MANUAL_EXPOSURE, validate_controls
from iriskey.camera.profiles import CameraProfile
from iriskey.camera.source import (
    CameraBusyError,
    CameraCloseError,
    CameraSource,
    SourceFailedError,
    SourceInfo,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.core.frame import Frame

REQUIRED_METADATA = ("SensorTimestamp", "ExposureTime", "AnalogueGain", "LensPosition")
STOP_WAIT_S = 2.0  # longest stop() waits for a busy reader before closing anyway
CLOSE_WAIT_S = 5.0  # longest a camera stop+close may take before stop() reports failure
TUNING_FILE = "imx708_noir.json"  # comes with libcamera
PICAMERA2_TESTED = "0.3.39"  # the internals used by _forget_camera_manager (A9)


def _default_factory() -> Any:
    from picamera2 import Picamera2  # lazy: only on the Pi

    return Picamera2()


RED_ROWS = [1.0, 0.0, 0.0] * 3  # colour matrix: red, green and blue out = red in


def _red_factory() -> Any:
    """The Pi camera with a grey picture (Y) made of the red light only (A39): a brown iris is
    brighter in red light, the pupil is not. The colour matrix of the camera's own tuning file is
    replaced, so the image processor does the work and a frame costs nothing more."""
    from picamera2 import Picamera2  # lazy: only on the Pi

    tuning = Picamera2.load_tuning_file(TUNING_FILE)
    for entry in Picamera2.find_tuning_algo(tuning, "rpi.ccm")["ccms"]:
        entry["ccm"] = list(RED_ROWS)
    return Picamera2(tuning=tuning)


EncoderFactory = Callable[[EncoderSettings, BinaryIO], tuple[Any, Any]]


def _default_encoder(settings: EncoderSettings, stream: BinaryIO) -> tuple[Any, Any]:
    """Picamera2 hardware H.264 encoder and an MPEG-TS output into ``stream``."""
    from picamera2.encoders import H264Encoder  # lazy: only on the Pi
    from picamera2.outputs import PyavOutput

    encoder = H264Encoder(bitrate=settings.bitrate, iperiod=settings.iperiod)
    encoder.frame_skip_count = settings.frame_skip
    return encoder, PyavOutput(stream, format="mpegts")


def _causes(exc: BaseException) -> list[BaseException]:
    """The exception and its cause chain (at most 10 deep)."""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and len(chain) < 10:
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _is_busy(exc: BaseException) -> bool:
    """libcamera reports a camera held by another process as EBUSY in the cause chain."""
    for current in _causes(exc):
        text = str(current).lower()
        if "resource busy" in text or "failed to acquire camera" in text:
            return True
    return False


def _is_missing(exc: BaseException) -> bool:
    """Picamera2 0.3.39 with no CSI camera found at boot (ISSUE-003)."""
    for current in _causes(exc):
        text = str(current).lower()
        if "no camera number" in text or "camera(s) not found" in text:
            return True
    return False


def _describe(exc: BaseException) -> str:
    """The cause chain as text (the exception objects themselves are not kept)."""
    return " <- ".join(str(e) or type(e).__name__ for e in _causes(exc))


def _picamera2_version() -> str | None:
    try:
        return metadata.version("picamera2")
    except metadata.PackageNotFoundError:
        return None


def _forget_camera_manager() -> None:
    """Drop Picamera2's cached libcamera manager after a failed open (ISSUE-019).

    Only when picamera2 is already imported, is version PICAMERA2_TESTED, and no camera
    is open in this process. Uses Picamera2 internals (``Picamera2._cm._cms``); any
    other version or shape: no-op (the Pi hw tests pin the version).
    """
    module = sys.modules.get("picamera2")
    if module is None or _picamera2_version() != PICAMERA2_TESTED:
        return
    manager = getattr(getattr(module, "Picamera2", None), "_cm", None)
    lock = getattr(manager, "_lock", None)
    if manager is None or lock is None or not hasattr(manager, "_cms"):
        return
    with lock:
        if getattr(manager, "cameras", None):
            return
        manager._cms = None
    gc.collect()  # the failed Picamera2 object is in a reference cycle; free it now


def _close_steps(camera: Any) -> bool:
    """False if ``camera.close()`` failed: then the camera is not free (A8, ISSUE-077)."""
    try:
        stop_encoder = getattr(camera, "stop_encoder", None)
        if stop_encoder is not None and getattr(camera, "encoders", None):
            stop_encoder()  # finish the video before the camera stops (P1-T6)
    except Exception:  # noqa: BLE001, S110 - best effort; the camera still closes
        pass
    try:
        cancel = getattr(camera, "cancel_all_and_flush", None)
        if cancel is not None:
            cancel()  # a pending capture job would block Picamera2.stop() (ISSUE-019)
    except Exception:  # noqa: BLE001, S110 - best effort; stop() still runs
        pass
    try:
        camera.stop()
    except Exception:  # noqa: BLE001, S110 - best effort; close() still runs
        pass
    try:
        camera.close()
    except Exception:  # noqa: BLE001 - e.g. "Failed to release camera"
        return False
    return True


def _close_camera(camera: Any) -> bool:
    """Stop and close the camera in a helper thread; False if it took over CLOSE_WAIT_S
    or the close failed."""
    done = threading.Event()
    closed = False

    def run() -> None:
        nonlocal closed
        try:
            closed = _close_steps(camera)
        finally:
            done.set()

    threading.Thread(target=run, name="iriskey-camera-close", daemon=True).start()
    return done.wait(CLOSE_WAIT_S) and closed


def _open_error(exc: Exception, step: str) -> SourceFailedError:
    if _is_busy(exc):
        return CameraBusyError(
            "camera is busy: another process holds it (libcamera: resource busy)"
        )
    if isinstance(exc, ImportError):
        return SourceFailedError(f"picamera2 is not available: {exc}")
    if _is_missing(exc):
        return SourceFailedError(
            "no camera detected: power off, reseat the camera ribbon, then boot "
            f"(CSI cameras are found only at boot, ISSUE-003). libcamera: {_describe(exc)}"
        )
    return SourceFailedError(f"camera {step} failed: {_describe(exc)}")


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
        require_owner: bool | None = None,
        still_profile: CameraProfile | None = None,
        encoder_factory: EncoderFactory = _default_encoder,
        max_encoders: int = 1,
    ) -> None:
        """``require_owner``: start only inside ``owned_camera()``. Default: True for the
        real camera (default factory), False for test factories. ``still_profile``: the
        mode for capture_still() (e.g. ``full-14``); None means no stills. ``max_encoders``:
        hardware H.264 encoders at once (1 until P1-T7 measures two)."""
        if isinstance(max_encoders, bool) or not isinstance(max_encoders, int) or max_encoders < 1:
            raise ValueError("max_encoders must be an int >= 1")
        if not 0 < poll_interval <= STOP_WAIT_S / 4:
            raise ValueError(f"poll_interval must be in (0, {STOP_WAIT_S / 4}] s")
        self._profile = profile
        self._ae_on = profile.auto_exposure  # A20: tracked across set_controls() calls
        self._still_profile = still_profile
        self._still_config: Any = None
        self._stills = 0
        self._encoder_factory = encoder_factory
        self._encoders: dict[int, Any] = {}  # handle -> Picamera2 encoder
        self._next_handle = 0
        self._max_encoders = max_encoders
        real = camera_factory is _default_factory
        self._factory = _red_factory if real and profile.red_only else camera_factory
        self._poll = poll_interval
        self._require_owner = real if require_owner is None else require_owner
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
        # One (thread id, event) per close started; the event is set when it ends.
        self._closes: list[tuple[int, threading.Event]] = []
        self._close_failed = False  # permanent: every later stop() raises CameraCloseError
        self._owner_lock: Any = None
        self._delivered = 0
        self._last_ts: int | None = None

    @property
    def info(self) -> SourceInfo:
        return self._info

    @property
    def is_running(self) -> bool:
        return self._running

    def _bind_owner_lock(self, lock: Any) -> None:
        """Called by ``owned_camera()``: the real camera starts only while it is held."""
        self._owner_lock = lock

    def _close_taken(self, cameras: list[Any], done: threading.Event) -> None:
        """Close camera objects this thread took from the source (under the lock, with
        ``done`` registered in ``_closes``); record a failure; then set ``done``."""
        confirmed = False
        try:
            for camera in cameras:
                if not _close_camera(camera):
                    with self._cond:
                        self._close_failed = True
            confirmed = True
        finally:
            if not confirmed:  # interrupted (e.g. Ctrl+C): the close is not confirmed
                with self._cond:
                    self._close_failed = True
            done.set()

    def _take_for_close(self, *cameras: Any) -> tuple[list[Any], threading.Event | None]:
        """Caller holds the lock. Register a close for the given (non-None) objects."""
        taken = [cam for cam in cameras if cam is not None]
        if not taken:
            return taken, None
        done = threading.Event()
        self._closes.append((threading.get_ident(), done))
        return taken, done

    # --- lifecycle ------------------------------------------------------------------

    def start(self) -> None:
        with self._cond:
            if self._running:
                raise SourceNotStartedError("Picamera2Source is already running")
            if self._used:
                raise SourceNotStartedError("Picamera2Source is single-use; create a new one")
            owner = self._owner_lock
            if self._require_owner and not (owner is not None and owner.held):
                raise SourceNotStartedError(
                    "open the Pi camera with owned_camera(): one owner process (AGENTS rule 7)"
                )
            self._used = True
        p = self._profile
        step = "open"
        camera: Any = None
        error: SourceFailedError | None = None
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
            if self._still_profile is not None:
                s = self._still_profile
                self._still_config = camera.create_still_configuration(
                    main={"size": (s.width, s.height), "format": "YUV420"},
                    sensor={"output_size": (s.sensor_width, s.sensor_height), "bit_depth": 10},
                    buffer_count=2,
                    controls=s.libcamera_controls(),
                )
            step = "start"
            camera.start()
        except Exception as exc:
            error = _open_error(exc, step)
            if camera is not None:
                self._close_failed = True  # until it is confirmed: a signal may end this wait
                if _close_camera(camera):
                    self._close_failed = False
                else:
                    error = CameraCloseError(f"{error}; and the camera did not close")
                camera = None
        except BaseException:
            if camera is not None and not _close_camera(camera):
                with self._cond:
                    self._close_failed = True
                raise CameraCloseError("start() was interrupted; the camera did not close")  # noqa: B904 - keep the interrupt as context
            raise
        if error is not None:
            # Outside the except block: the error does not chain to (and keep alive) the
            # failed Picamera2 object, so its libcamera manager can be dropped (ISSUE-019).
            _forget_camera_manager()
            raise error
        with self._cond:
            if not self._stopped.is_set():
                self._camera = camera
                self._running = True
                return
        # stop() ran while the camera was opening: honour it.
        if not _close_camera(camera):
            with self._cond:
                self._close_failed = True
            raise CameraCloseError("stop() was called during start(); the camera did not close")
        raise SourceStoppedError("stop() was called during start()")

    def stop(self) -> None:
        """Stop and release the camera; safe from any thread, idempotent.

        From another thread this returns once the camera is closed, also when another
        thread is closing it (it waits at most STOP_WAIT_S for a busy reader, then at most
        CLOSE_WAIT_S for every running close). If the camera did not close in time, this
        and every later stop() raise CameraCloseError (ISSUE-021). On the reader's own
        thread (a signal handler), the close happens when the interrupted read() unwinds:
        wait for the reader to exit before opening the camera again (P1-T3).
        """
        self._stopped.set()
        with self._cond:
            self._used = True
            self._running = False
            if self._busy_thread == threading.get_ident():
                # Called from the reader's own thread (signal handler): it closes on exit.
                if self._camera is not None:  # a second stop() must not drop it
                    self._close_on_exit, self._camera = self._camera, None
                return
            deadline = time.monotonic() + STOP_WAIT_S
            while self._busy_thread is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break  # reader stuck inside Picamera2: close anyway
                self._cond.wait(remaining)
            me = threading.get_ident()
            # Closes other threads started. Never wait for this thread's own close: a
            # signal handler may run stop() in the middle of it (ISSUE-022).
            others = [event for owner, event in self._closes if owner != me]
            taken, done = self._take_for_close(self._camera, self._close_on_exit)
            self._camera, self._close_on_exit, self._pending = None, None, None
        if done is not None:
            self._close_taken(taken, done)
        self._forget_encoders()
        deadline = time.monotonic() + CLOSE_WAIT_S
        for event in others:
            if not event.wait(max(0.0, deadline - time.monotonic())):
                with self._cond:
                    self._close_failed = True  # another thread's close is stuck
        with self._cond:
            failed = self._close_failed
        if failed:
            raise CameraCloseError(f"camera did not close within {CLOSE_WAIT_S} s or failed to")

    # --- reading --------------------------------------------------------------------

    def _enter_busy(self) -> Any:
        with self._cond:
            if self._stopped.is_set() or self._camera is None:
                raise SourceStoppedError("source stopped")
            self._busy_thread = threading.get_ident()
            return self._camera

    def _leave_busy(self) -> None:
        # Safe when _enter_busy() did not complete. The deferred camera is taken under
        # the lock, so only this thread closes it; a concurrent stop() waits for this
        # close instead of closing it again (ISSUE-020, ISSUE-021).
        with self._cond:
            self._busy_thread = None
            taken, done = self._take_for_close(self._close_on_exit)
            self._close_on_exit = None
            self._cond.notify_all()
        if done is not None:
            self._close_taken(taken, done)
            self._forget_encoders()

    def _reader_left(self) -> None:
        """Called by ``owned_camera()`` when its block has ended: this thread is not inside read()
        any more. A signal at the first line of ``_leave_busy`` leaves the mark behind; stop() would
        then wait for a reader that is gone, and the lock would be free while the camera is still
        open (ISSUE-105)."""
        with self._cond:
            if self._busy_thread == threading.get_ident():
                self._busy_thread = None
                self._cond.notify_all()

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

    def _take(
        self, request: Any, size: CameraProfile, what: str
    ) -> tuple[np.ndarray, dict[str, Any]]:
        """Copy the Y plane (``size``) and metadata out of the request, then release it."""
        error: SourceFailedError | None = None
        try:
            array = request.make_array("main")
            metadata = request.get_metadata()
            # One owned, contiguous copy (make_array also copies; see ISSUE-016, P2-T1).
            y_plane = np.array(array[: size.height, : size.width], dtype=np.uint8, copy=True)
        except Exception as exc:
            error = SourceFailedError(f"reading the {what} failed: {exc}")
            error.__cause__ = exc
        try:
            request.release()
        except Exception as exc:
            if error is None:  # never hide the first error
                error = SourceFailedError(f"releasing the {what} failed: {exc}")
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
            y_plane, metadata = self._take(request, self._profile, "frame")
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

    # --- capabilities (A11; called by the CaptureManager on the reader thread) ---------

    @property
    def encoders_running(self) -> int:
        return len(self._encoders)

    def _forget_encoders(self) -> None:
        """After the camera closed (its close stopped every encoder)."""
        with self._cond:
            self._encoders.clear()

    def start_encoder(self, settings: EncoderSettings, output: BinaryIO) -> int:
        if not self._running:
            raise SourceNotStartedError("call start() before start_encoder()")
        try:
            camera = self._enter_busy()
            if len(self._encoders) >= self._max_encoders:
                raise CapabilityError(
                    f"at most {self._max_encoders} hardware encoder(s) may run at once"
                )
            try:
                encoder, out = self._encoder_factory(settings, output)
                camera.start_encoder(encoder, out)
            except Exception as exc:
                # The camera itself is fine (ISSUE-024): the capture loop keeps running.
                raise CapabilityError(f"starting the H.264 encoder failed: {exc}") from exc
            with self._cond:
                self._next_handle += 1
                handle = self._next_handle
                self._encoders[handle] = encoder
            return handle
        finally:
            self._leave_busy()

    def stop_encoder(self, handle: int) -> None:
        try:
            camera = self._enter_busy()
            with self._cond:
                encoder = self._encoders.get(handle)
            if encoder is None:
                return
            try:
                camera.stop_encoder(encoder)
            except Exception as exc:
                # Keep the handle: the encoder may still run, so the count stays honest.
                raise CapabilityError(f"stopping the H.264 encoder failed: {exc}") from exc
            with self._cond:
                self._encoders.pop(handle, None)
        except SourceStoppedError:
            return  # the camera close already stopped every encoder
        finally:
            self._leave_busy()

    def set_controls(self, controls: Mapping[str, float]) -> None:
        """Run-time controls (P2-T2): validated, and ExposureTime must fit in the frame."""
        if not self._running:
            raise SourceNotStartedError("call start() before set_controls()")
        clean = validate_controls(controls)
        # Across requests (A20): with AE on, libcamera ignores a manual exposure/gain,
        # so it must come with AeEnable=False in the same request.
        if self._ae_on and MANUAL_EXPOSURE & set(clean) and clean.get("AeEnable") is not False:
            raise ValueError("auto exposure is on: send AeEnable=False with manual values")
        period_us = self._profile.frame_duration_us
        if clean.get("ExposureTime", 0) > period_us:
            raise ValueError(f"ExposureTime must not exceed the frame period ({period_us} us)")
        try:
            camera = self._enter_busy()
            try:
                camera.set_controls(clean)
            except Exception as exc:
                raise CapabilityError(f"setting controls failed: {exc}") from exc
            if "AeEnable" in clean:
                self._ae_on = bool(clean["AeEnable"])
        finally:
            self._leave_busy()

    def capture_still(self, timeout: float) -> Frame:
        if not self._running:
            raise SourceNotStartedError("call start() before capture_still()")
        if self._still_config is None or self._still_profile is None:
            raise CapabilityError("no still_profile was given: stills are not configured")
        if self._encoders:
            raise CapabilityError("stop the video before taking a still")
        try:
            camera = self._enter_busy()
            if self._pending is not None:
                # A capture job left by a timed-out read() would run first; drop it.
                try:
                    camera.cancel_all_and_flush()
                except Exception as exc:
                    raise SourceFailedError(f"cancelling a pending capture failed: {exc}") from exc
                self._pending = None
            try:
                job = camera.switch_mode_and_capture_request(self._still_config, wait=False)
            except Exception as exc:
                raise SourceFailedError(f"still capture failed: {exc}") from exc
            request = self._wait_for_job(camera, job, timeout)
            pixels, meta = self._take(request, self._still_profile, "still")
        finally:
            self._leave_busy()
        if "SensorTimestamp" not in meta:
            raise SourceFailedError("still metadata has no SensorTimestamp")
        pixels.setflags(write=False)
        still = Frame(
            index=self._stills,
            sensor_ts_ns=int(meta["SensorTimestamp"]),
            pixels=pixels,
            metadata=meta,
        )
        self._stills += 1
        return still

    def _wait_for_job(self, camera: Any, job: Any, timeout: float) -> Any:
        """Wait for a mode-switch job in slices. A job that does not finish leaves the
        camera in an unknown mode: that is a camera failure (restart, A12)."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self._stopped.is_set():
                raise SourceStoppedError("source stopped during a still capture")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SourceFailedError(f"still capture did not finish within {timeout} s")
            try:
                return camera.wait(job, timeout=min(self._poll, remaining))
            except TimeoutError:
                continue
            except Exception as exc:
                if self._stopped.is_set():
                    raise SourceStoppedError("camera closed by stop()") from exc
                raise SourceFailedError(f"still capture failed: {exc}") from exc
