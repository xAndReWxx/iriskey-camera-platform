"""Runner: one camera session for the CLI (P1-T8): own the camera, capture, optional
video / raw burst / stills / preview, events, and an exit code from ``app.exit_codes``.

**Recovery (A8, A12):** a camera failure is never repaired in-process. The CaptureManager
is the watchdog (no frame for ``stall_timeout_s`` = camera stalled; any source failure
ends its loop). The runner then emits ``camera_error`` and returns ``EXIT_CAMERA_ERROR``;
the process exits, and the supervisor (``app.supervisor``, systemd in P10-T1) starts it
again, which opens the camera fresh. Other endings are not restarted (A14). The runner
itself watches the capture thread: a camera library call that never returns stops the
CaptureManager's own watchdog too (ISSUE-077).

**A lost recording is exit 4 (ISSUE-076):** a burst or video that could not be written
completely never ends with exit 0, also when the error is found only in the cleanup.
**A session that finished keeps its exit code** when only the camera close fails
(``close_failed`` is still emitted): a restart would record the same person again (A33).

**Checks before the camera opens:** a request the source or config cannot serve (video
without an encoder, stills without a still profile, a burst over the limit) is a usage
error before anything is opened or written.

**Cleanup:** sinks first (bursts, video, preview), then the CaptureManager, then
``owned_camera`` closes the camera. From the start of cleanup a signal is held until the
camera is closed (``begin_cleanup``), so it cannot cut a file close short. Every session
that started ends with ``camera_stopped`` and its exit code.

**Fault injection:** ``simulate_loss_after`` raises a ``SimulatedCameraLoss`` on the
capture thread after that many frames: the same path as a real loss, no cable pulling.

**Parent watch (POSIX):** under the supervisor (``supervisor_pid``) the session ends
cleanly as soon as its parent is no longer that process, so a stopped supervisor never
leaves an orphan owning the camera. The supervisor never signals its child.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from iriskey.app.config import AppConfig, ConfigError
from iriskey.app.exit_codes import (
    EXIT_CAMERA_ERROR,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_SIGINT,
    EXIT_STORAGE,
    from_system_exit,
)
from iriskey.camera.capabilities import EncoderCapable, StillCapable
from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import (
    CameraBusyError,
    CameraCloseError,
    CameraLock,
    begin_cleanup,
    keep_stop_order,
    owned_camera,
    stop_order_behind,
)
from iriskey.camera.profiles import ProfileError, load_profile
from iriskey.camera.source import CameraSource, SourceError, SourceFailedError
from iriskey.core.bus import FrameBus
from iriskey.core.events import EventBus, EventWriter
from iriskey.core.frame import Frame
from iriskey.core.module import ModuleContext
from iriskey.core.module_runner import ModuleRunner
from iriskey.core.recording import error_text
from iriskey.core.sealed import DataKey
from iriskey.core.secret_file import KeyFileError, load_secret_file
from iriskey.modules import load_module_class
from iriskey.sinks.burst import DEFAULT_MAX_SECONDS as MAX_BURST_SECONDS
from iriskey.sinks.burst import Burst, RawBurstRecorder
from iriskey.sinks.datadir import DataDir, DataDirError, subject_code
from iriskey.sinks.preview_stream import PreviewStream
from iriskey.sinks.stills import StillWriter
from iriskey.sinks.video import VideoRecorder

KEY_HINT = "create it with 'python -m iriskey init-keys'"
STORAGE_STOPS = frozenset({"disk_space", "write_error"})
BURST_WRITE_TIMEOUT = 120.0  # a 5 s burst needs ~8 s on the SD card
HANG_ALLOWANCE_S = 15.0  # over stall_timeout_s: a still or encoder start may take ~11 s


class SimulatedCameraLoss(SourceFailedError):
    """Software fault injection (P1-T8): behaves like a lost camera."""


class UsageError(Exception):
    """The request cannot be served by this source or config (exit 2, no restart)."""


@dataclass(frozen=True)
class RunRequest:
    seconds: float | None = None  # None: until a signal (or the supervisor is gone)
    video: bool = False
    preview: bool = False
    burst_seconds: float | None = None
    stills: int = 0
    simulate_loss_after: int | None = None  # frames
    subject: str | None = None  # S7-T3: record into subjects/<code> (a pseudonym)

    def __post_init__(self) -> None:
        if self.subject is not None:
            try:
                subject_code(self.subject)
            except DataDirError as exc:
                raise UsageError(str(exc)) from None
            if not self.needs_data:
                raise UsageError("--subject needs a recording (--video, a burst or stills)")
        if self.seconds is not None and not (0 < self.seconds <= 7 * 24 * 3600):
            raise UsageError("seconds must be in (0, 1 week]")
        if not 0 <= self.stills <= 100:
            raise UsageError("stills must be in 0..100")
        if self.burst_seconds is not None and not 0 < self.burst_seconds <= MAX_BURST_SECONDS:
            raise UsageError(f"a raw burst is at most {MAX_BURST_SECONDS:g} s (D16)")
        if self.simulate_loss_after is not None and self.simulate_loss_after < 1:
            raise UsageError("simulate_loss_after must be >= 1 frame")

    @property
    def needs_data(self) -> bool:
        return self.video or self.burst_seconds is not None or self.stills > 0


SourceFactory = Callable[[AppConfig], CameraSource]
Task = Callable[[CaptureManager], int]  # returns an exit code


class Runner:
    def __init__(
        self,
        config: AppConfig,
        events: EventWriter,
        source_factory: SourceFactory,
        *,
        lock: CameraLock | None = None,
        check_processes: bool = True,
        supervisor_pid: int | None = None,
        poll_interval: float = 0.2,
    ) -> None:
        self._config = config
        self._events = events
        self._factory = source_factory
        self._lock = lock
        self._check_processes = check_processes
        # Windows does not re-parent orphans (and a venv launcher sits in between).
        self._supervisor_pid = supervisor_pid if os.name == "posix" else None
        self._poll = poll_interval
        self._video: VideoRecorder | None = None
        self._preview: PreviewStream | None = None
        self._burst: Burst | None = None
        self._modules: list[ModuleRunner] = []
        self._token: bytes | None = None
        self._module_events: EventBus | None = None
        self._lost_recording = False
        self._result: int | None = None  # exit code of a session that ran to its end
        self._task: Task | None = None

    # --- checks before the camera opens -------------------------------------------------

    def _check(self, source: CameraSource, data: DataDir | None, request: RunRequest) -> None:
        if (request.video or request.preview) and not isinstance(source, EncoderCapable):
            raise UsageError(f"{source.info.name} has no hardware encoder (video, preview)")
        limit = self._config.video.max_minutes * 60
        if request.video and request.seconds is not None and request.seconds > limit:
            raise UsageError(
                f"a video of {request.seconds:g} s is over video.max_minutes ({limit:g} s)"
            )
        if request.stills:
            if not isinstance(source, StillCapable) or self._config.still_profile is None:
                raise UsageError("stills need a camera with still_profile set in the config")
        if request.burst_seconds is not None and data is not None:
            # RAM check from the configured size and rate, before the camera opens.
            planner = RawBurstRecorder(FrameBus(), data, source.info, profile=self._config.profile)
            try:
                planner.plan(request.burst_seconds)
            except ValueError as exc:
                raise UsageError(str(exc)) from None

    def _key(self) -> DataKey:
        """S7-T1: the data key, from ``keys_dir`` outside the data dir and the repo."""
        self._check_keys_dir()
        try:
            return DataKey.load(self._config.data_key_path)
        except KeyFileError as exc:
            raise UsageError(f"{exc}: {KEY_HINT}") from None

    def _check_keys_dir(self) -> None:
        try:
            self._config.check_keys_dir()
        except ConfigError as exc:
            raise UsageError(str(exc)) from None

    def _preview_token(self) -> bytes:
        """S7-T2: every preview viewer must prove it holds this token."""
        self._check_keys_dir()
        try:
            return load_secret_file(self._config.preview_token_path)
        except KeyFileError as exc:
            raise UsageError(f"preview: {exc}: {KEY_HINT}") from None

    def _supervisor_gone(self) -> bool:
        return self._supervisor_pid is not None and os.getppid() != self._supervisor_pid

    def run(self, request: RunRequest, task: Task | None = None, *, drives_ir: bool = False) -> int:
        """``task`` (Sprint 14: enrol, verify): runs instead of the recording work, on the
        main thread, with the camera owned and capturing. Its errors, signals and exit
        codes are handled like those of a recording session; no modules are started.
        ``drives_ir``: the task switches infrared itself (``app.light``)."""
        self._task = task
        if task is None and self._measures_light():
            raise UsageError(
                f"profile {self._config.profile} measures the light only for enrol and verify; "
                "use another profile here"
            )
        if self._config.ir.enabled and not (drives_ir and task is not None):
            # Sprint 8 review: never accept IR in the config where nothing drives it.
            raise UsageError("ir.enabled: this command does not drive infrared; keep it false")
        if self._supervisor_gone():  # the supervisor died while this process started
            self._events.emit("process_stopped", reason="supervisor_gone", exit_code=EXIT_OK)
            return EXIT_OK
        self._token = self._preview_token() if request.preview else None
        data: DataDir | None = None
        if request.needs_data:
            key = self._key()  # recordings are always sealed (S7-T1)
            try:
                data = DataDir(
                    self._config.data_path,
                    reserve_bytes=self._config.reserve_mb * 1024 * 1024,
                    key=key,
                )
                if request.subject is not None:
                    data = data.for_subject(request.subject)
            except DataDirError as exc:
                self._events.emit("storage_error", error=error_text(exc))
                return EXIT_STORAGE
        source = self._factory(self._config)
        self._check(source, data, request)
        try:
            with owned_camera(source, lock=self._lock, check_processes=self._check_processes):
                return self._session(source, data, request)
        except CameraBusyError as exc:
            self._events.emit("camera_error", reason="busy", error=error_text(exc))
            return EXIT_CAMERA_ERROR
        except CameraCloseError as exc:
            order = exc.__context__
            if not isinstance(order, KeyboardInterrupt | SystemExit):
                order = stop_order_behind(exc)
            if order is not None:
                # The operator's stop wins: no restart. The CLI reports the close failure.
                raise order from exc
            self._events.emit("camera_error", reason="close_failed", error=error_text(exc))
            return EXIT_CAMERA_ERROR if self._result is None else self._result
        except SourceError as exc:  # the camera did not start
            self._events.emit("camera_error", reason="start_failed", error=error_text(exc))
            return EXIT_CAMERA_ERROR

    # --- one session (camera owned) -----------------------------------------------------

    def _fault(self, request: RunRequest) -> Callable[[Frame], None] | None:
        limit = request.simulate_loss_after
        if limit is None:
            return None
        count = 0

        def on_frame(_frame: Frame) -> None:
            nonlocal count
            count += 1
            if count >= limit:
                raise SimulatedCameraLoss(f"simulated camera loss after {limit} frames")

        return on_frame

    def _session(self, source: CameraSource, data: DataDir | None, request: RunRequest) -> int:
        cfg = self._config
        manager = CaptureManager(
            source, FrameBus(), stall_timeout=cfg.stall_timeout_s, on_frame=self._fault(request)
        )
        manager.start()
        code = EXIT_OK
        stopped_by_signal: BaseException | None = None
        try:
            info = manager.info
            self._events.emit(
                "camera_started",
                profile=cfg.profile,
                camera=info.name,
                width=info.width,
                height=info.height,
                fps=info.fps,
            )
            with keep_stop_order():  # not a camera error or a bug (ISSUE-105)
                code = self._work(manager, data, request)
        except (SourceError, TimeoutError) as exc:  # before OSError: TimeoutError is one
            if manager.error is None:
                # e.g. an encoder that failed or a still that never came back.
                self._events.emit("camera_error", reason="unresponsive", error=error_text(exc))
                code = EXIT_CAMERA_ERROR
        except (DataDirError, OSError) as exc:
            code = self._storage(manager, exc)
        except Exception as exc:  # noqa: BLE001 - a bug: report it, do not restart (A14)
            self._events.emit("internal_error", error=error_text(exc))
            code = EXIT_INTERNAL
        except (KeyboardInterrupt, SystemExit) as exc:  # a signal (owned_camera's handler)
            stopped_by_signal = exc
            code = EXIT_SIGINT if isinstance(exc, KeyboardInterrupt) else from_system_exit(exc)
        finally:
            try:
                begin_cleanup()  # a signal now waits until the camera is closed
            except (KeyboardInterrupt, SystemExit) as exc:  # it came in the last moment before
                stopped_by_signal = exc
                code = EXIT_SIGINT if isinstance(exc, KeyboardInterrupt) else from_system_exit(exc)
                begin_cleanup()
            try:
                self._finish(manager)
            except Exception as exc:  # noqa: BLE001 - keep the first cause; always report
                if code == EXIT_OK and manager.error is None:
                    self._events.emit("internal_error", error=error_text(exc))
                    code = EXIT_INTERNAL
        if code == EXIT_OK and self._lost_recording:
            code = EXIT_STORAGE
        error = manager.error
        if error is not None and code in (EXIT_OK, EXIT_STORAGE) and stopped_by_signal is None:
            if isinstance(error, SourceError):
                reason = "simulated" if isinstance(error, SimulatedCameraLoss) else "failed"
                self._events.emit("camera_error", reason=reason, error=error_text(error))
                code = EXIT_CAMERA_ERROR
            else:  # a bug on the capture thread is not a camera failure
                self._events.emit("internal_error", error=error_text(error))
                code = EXIT_INTERNAL
        stats = manager.stats()
        self._events.emit(
            "camera_stopped", exit_code=code, frames=stats.frames, sensor_gaps=stats.sensor_gaps
        )
        if stopped_by_signal is not None:
            raise stopped_by_signal  # owned_camera closes the camera, the CLI reports it
        self._result = code
        return code

    def _storage(self, manager: CaptureManager, exc: BaseException) -> int:
        if manager.error is not None:
            return EXIT_OK  # the camera failure is reported instead
        self._events.emit("storage_error", error=error_text(exc))
        return EXIT_STORAGE

    def _start_modules(self, manager: CaptureManager) -> None:
        """P4-T2: every enabled module on its own thread and bus subscription. Its events
        go through an EventBus on the same stream (never blocking the camera)."""
        enabled = self._config.enabled_modules
        if not enabled:
            return
        self._module_events = EventBus.for_writer(self._events)
        info = manager.info
        context = ModuleContext(
            width=info.width, height=info.height, fps=info.fps, profile=self._config.profile
        )
        for entry in enabled:
            module = load_module_class(entry.name)(entry.settings)
            runner = ModuleRunner(module, manager.bus, self._module_events, context=context)
            runner.start()
            self._modules.append(runner)

    def _stop_modules(self) -> None:
        runners, self._modules = self._modules, []
        try:
            for runner in runners:
                runner.stop()
        finally:
            bus, self._module_events = self._module_events, None
            if bus is not None:
                bus.close()  # module events are written before camera_stopped

    def _measures_light(self) -> bool:
        """A wrong profile name is not reported here: the source factory does it."""
        try:
            return load_profile(self._config.profile).measure_light
        except ProfileError:
            return False

    def _work(self, manager: CaptureManager, data: DataDir | None, request: RunRequest) -> int:
        cfg = self._config
        if self._task is not None:
            return self._task(manager)
        self._start_modules(manager)
        recorder = None
        if request.burst_seconds is not None:
            assert data is not None  # noqa: S101 - needs_data
            recorder = RawBurstRecorder(manager.bus, data, manager.info, profile=cfg.profile)
            recorder.plan(request.burst_seconds)  # RAM check before anything is written
        if request.preview:
            assert self._token is not None  # noqa: S101 - loaded in run()
            preview = PreviewStream(manager, cfg.preview, token=self._token)
            try:
                host, port = preview.start()
            except OSError as exc:
                # e.g. the LAN address is not up yet: the session goes on without the
                # preview (no restart loop for a convenience feature).
                self._events.emit(
                    "preview_stopped", stopped_by="bind_failed", error=error_text(exc)
                )
            else:
                self._preview = preview
                self._events.emit("preview_listening", host=host, port=port, authenticated=True)
        if request.video:
            assert data is not None  # noqa: S101 - needs_data
            limit = cfg.video.max_minutes * 60
            if request.seconds is not None:
                limit = min(limit, request.seconds + 60)
            self._video = VideoRecorder(manager, data, cfg.video.encoder, max_seconds=limit)
            path = self._video.start()
            self._events.emit(
                "recording_started", kind="video", name=path.stem, encrypted=data.encrypted
            )
        if recorder is not None and request.burst_seconds is not None:
            self._burst = recorder.start(request.burst_seconds)
            self._events.emit(
                "recording_started", kind="burst", name=self._burst.name, encrypted=data.encrypted
            )
        if request.stills:
            assert data is not None  # noqa: S101 - needs_data
            writer = StillWriter(manager, data)
            for _ in range(request.stills):
                still = writer.capture(timeout=10.0)
                self._events.emit(
                    "still_taken", name=still.image.stem, width=still.width, height=still.height
                )
        deadline = math.inf if request.seconds is None else time.monotonic() + request.seconds
        if request.stills and request.seconds is None and not (request.video or request.preview):
            deadline = time.monotonic()  # `still`: done after the stills
        code = EXIT_OK
        while time.monotonic() < deadline:
            try:
                manager.wait(timeout=self._poll)
            except TimeoutError:
                if manager.silent_s > cfg.stall_timeout_s + HANG_ALLOWANCE_S:
                    raise SourceFailedError(  # noqa: B904 - the timeout says nothing more
                        "the capture thread is stuck in the camera library"
                    )
            else:
                break  # the capture loop ended (failure or end of stream)
            self._check_preview()
            burst = self._burst
            if burst is not None and burst.done:
                self._burst = None
                self._burst_event(burst.wait(0))
            code = self._check_video()
            if code != EXIT_OK:
                break
            if self._supervisor_gone():
                self._events.emit("process_stopped", reason="supervisor_gone", exit_code=EXIT_OK)
                break
        return code

    def _burst_event(self, result: Any) -> None:
        self._lost_recording |= not result.complete
        self._events.emit(
            "burst_written",
            name=result.name,
            complete=result.complete,
            frames=result.frames_written,
            recorder_drops=result.recorder_drops,
            error=result.error,
        )

    def _check_video(self) -> int:
        """If the video stopped by itself (full card, write error, max time): report it.
        Storage stops end the session (EXIT_STORAGE, no restart)."""
        video = self._video
        if video is None or video.result is None:
            return EXIT_OK
        self._video = None
        self._video_event(video.result)
        return EXIT_STORAGE if video.result.stopped_by in STORAGE_STOPS else EXIT_OK

    def _check_preview(self) -> None:
        """A preview that ended by itself is reported now, not at the end of the session."""
        if self._preview is not None and self._preview.stats().stopped_by is not None:
            self._stop_preview()

    def _stop_preview(self) -> None:
        preview, self._preview = self._preview, None
        if preview is None:
            return
        stats = preview.stop()
        self._events.emit(
            "preview_stopped",
            stopped_by=stats.stopped_by,
            clients_total=stats.clients_total,
            clients_dropped_slow=stats.clients_dropped_slow,
            encoder_errors=stats.encoder_errors,
            clients_auth_failed=stats.clients_auth_failed,
        )

    def _video_event(self, result: Any) -> None:
        self._lost_recording |= result.error is not None or result.stopped_by in STORAGE_STOPS
        self._events.emit(
            "recording_stopped",
            kind="video",
            name=Path(result.path).stem,
            seconds=round(result.seconds, 2),
            size_bytes=result.size_bytes,
            segments=len(result.segments),
            stopped_by=result.stopped_by,
            error=result.error,
        )

    def _finish(self, manager: CaptureManager) -> None:
        """Stop the modules and every sink, then the manager; each step runs even if one
        before failed."""
        try:
            self._stop_modules()
        finally:
            self._finish_sinks(manager)

    def _finish_sinks(self, manager: CaptureManager) -> None:
        try:
            burst, self._burst = self._burst, None
            if burst is not None:
                burst.stop()  # frames already queued are still written
                try:
                    self._burst_event(burst.wait(BURST_WRITE_TIMEOUT))
                except TimeoutError:
                    self._lost_recording = True
                    self._events.emit(
                        "storage_error", error="burst not written within the time limit"
                    )
        finally:
            try:
                video, self._video = self._video, None
                if video is not None:
                    result = video.stop()
                    if result is not None:
                        self._video_event(result)
            finally:
                try:
                    self._stop_preview()
                finally:
                    manager.stop()
