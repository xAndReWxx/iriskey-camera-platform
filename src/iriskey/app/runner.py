"""Runner: one camera session for the CLI (P1-T8): own the camera, capture, optional
video / raw burst / stills / preview, events, and a clear exit code.

**Recovery (A8, A12):** a camera failure is never repaired in-process. The CaptureManager
is the watchdog (no frame for ``stall_timeout_s`` = camera stalled; any source failure
ends its loop). The runner then emits ``camera_error`` and returns ``EXIT_CAMERA_ERROR``;
the process exits, and the supervisor (``app.supervisor``, systemd in P10-T1) starts it
again, which opens the camera fresh.

Other endings are not restarted: a full card or broken data dir (``EXIT_STORAGE``, gate:
disk-full ends in a clean stop, not a crash loop), a usage error (``EXIT_USAGE``), a
signal (128 + n, raised by ``owned_camera``'s handlers after the camera is closed).

**Fault injection:** ``simulate_loss_after`` raises a ``SimulatedCameraLoss`` on the
capture thread after that many frames: the same path as a real loss, no cable pulling.

**Parent watch:** under the supervisor (``watch_parent``), the session ends cleanly when
its parent process changes (Linux re-parents an orphan), so a stopped supervisor never
leaves an orphan owning the camera (the supervisor never signals its child: ownership
code stops no process, Sprint 1 gate). Not effective on Windows (no re-parenting).
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from iriskey.app.config import AppConfig
from iriskey.camera.capabilities import CapabilityError
from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import CameraBusyError, CameraCloseError, CameraLock, owned_camera
from iriskey.camera.source import CameraSource, SourceError, SourceFailedError
from iriskey.core.bus import FrameBus
from iriskey.core.events import EventWriter
from iriskey.core.frame import Frame
from iriskey.core.recording import error_text
from iriskey.sinks.burst import RawBurstRecorder
from iriskey.sinks.datadir import DataDir, DataDirError
from iriskey.sinks.preview_stream import PreviewStream
from iriskey.sinks.stills import StillWriter
from iriskey.sinks.video import VideoRecorder

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_CAMERA_ERROR = 3
EXIT_STORAGE = 4
RESTART_CODES = frozenset({EXIT_CAMERA_ERROR})  # only these are restarted (A12)
STORAGE_STOPS = frozenset({"disk_space", "write_error"})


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

    def __post_init__(self) -> None:
        if self.seconds is not None and not (0 < self.seconds <= 7 * 24 * 3600):
            raise ValueError("seconds must be in (0, 1 week]")
        if not 0 <= self.stills <= 100:
            raise ValueError("stills must be in 0..100")
        if self.simulate_loss_after is not None and self.simulate_loss_after < 1:
            raise ValueError("simulate_loss_after must be >= 1 frame")

    @property
    def needs_data(self) -> bool:
        return self.video or self.burst_seconds is not None or self.stills > 0


SourceFactory = Callable[[AppConfig], CameraSource]


class Runner:
    def __init__(
        self,
        config: AppConfig,
        events: EventWriter,
        source_factory: SourceFactory,
        *,
        lock: CameraLock | None = None,
        check_processes: bool = True,
        watch_parent: bool = False,
        poll_interval: float = 0.2,
    ) -> None:
        self._config = config
        self._events = events
        self._factory = source_factory
        self._lock = lock
        self._check_processes = check_processes
        self._parent_pid = os.getppid() if watch_parent else None
        self._poll = poll_interval
        self._video: VideoRecorder | None = None
        self._preview: PreviewStream | None = None

    def run(self, request: RunRequest) -> int:
        data: DataDir | None = None
        if request.needs_data:
            try:
                data = DataDir(
                    self._config.data_path, reserve_bytes=self._config.reserve_mb * 1024 * 1024
                )
            except DataDirError as exc:
                self._events.emit("storage_error", error=error_text(exc))
                return EXIT_STORAGE
        try:
            source = self._factory(self._config)
        except ImportError as exc:
            raise UsageError(
                f"camera library not available ({exc.name}); on a laptop use --source synthetic"
            ) from None
        try:
            with owned_camera(source, lock=self._lock, check_processes=self._check_processes):
                return self._session(source, data, request)
        except CameraBusyError as exc:
            self._events.emit("camera_error", reason="busy", error=error_text(exc))
            return EXIT_CAMERA_ERROR
        except CameraCloseError as exc:
            self._events.emit("camera_error", reason="close_failed", error=error_text(exc))
            return EXIT_CAMERA_ERROR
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
        info = manager.info
        self._events.emit(
            "camera_started",
            profile=cfg.profile,
            camera=info.name,
            width=info.width,
            height=info.height,
            fps=info.fps,
        )
        code = EXIT_OK
        try:
            code = self._work(manager, data, request, cfg)
        except UsageError:
            raise
        except CapabilityError as exc:
            if manager.error is None:
                raise UsageError(error_text(exc)) from None
        except (SourceError, TimeoutError) as exc:  # before OSError: TimeoutError is one
            if manager.error is None:
                # e.g. a still that never came back: treat the camera as unresponsive.
                self._events.emit("camera_error", reason="unresponsive", error=error_text(exc))
                code = EXIT_CAMERA_ERROR
        except (DataDirError, OSError) as exc:
            if manager.error is None:
                self._events.emit("storage_error", error=error_text(exc))
                code = EXIT_STORAGE
        finally:
            self._finish(manager)
        error = manager.error
        if error is not None:
            self._events.emit(
                "camera_error",
                reason="simulated" if isinstance(error, SimulatedCameraLoss) else "failed",
                error=error_text(error),
            )
            return EXIT_CAMERA_ERROR
        return code

    def _work(
        self, manager: CaptureManager, data: DataDir | None, request: RunRequest, cfg: AppConfig
    ) -> int:
        if request.preview:
            preview = PreviewStream(manager, cfg.preview)
            try:
                host, port = preview.start()
            except OSError as exc:
                # e.g. the LAN address is not up yet: the recording goes on without the
                # preview (no restart loop for a convenience feature).
                self._events.emit(
                    "preview_stopped", stopped_by="bind_failed", error=error_text(exc)
                )
            else:
                self._preview = preview
                self._events.emit("preview_listening", host=host, port=port, authenticated=False)
        if request.video:
            assert data is not None  # noqa: S101 - needs_data
            limit = cfg.video.max_minutes * 60
            if request.seconds is not None:
                limit = min(limit, request.seconds + 60)
            self._video = VideoRecorder(manager, data, cfg.video.encoder, max_seconds=limit)
            path = self._video.start()
            self._events.emit("recording_started", kind="video", name=path.stem)
        burst = None
        if request.burst_seconds is not None:
            assert data is not None  # noqa: S101 - needs_data
            recorder = RawBurstRecorder(manager.bus, data, manager.info, profile=cfg.profile)
            burst = recorder.start(request.burst_seconds)
            self._events.emit("recording_started", kind="burst", name=burst.name)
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
                pass
            else:
                break  # the capture loop ended (failure or end of stream)
            if burst is not None and burst.done:
                self._burst_event(burst.wait(0))
                burst = None
            code = self._check_video()
            if code != EXIT_OK:
                break
            if self._parent_pid is not None and os.getppid() != self._parent_pid:
                self._events.emit("process_stopped", reason="supervisor_gone")
                break
        if burst is not None:
            burst.stop()
            self._burst_event(burst.wait(120))
        return code

    def _burst_event(self, result) -> None:  # type: ignore[no-untyped-def]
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

    def _video_event(self, result) -> None:  # type: ignore[no-untyped-def]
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
        video, self._video = self._video, None
        if video is not None:
            result = video.stop()
            if result is not None:
                self._video_event(result)
        preview, self._preview = self._preview, None
        if preview is not None:
            stats = preview.stop()
            self._events.emit(
                "preview_stopped",
                stopped_by=stats.stopped_by,
                clients_total=stats.clients_total,
                clients_dropped_slow=stats.clients_dropped_slow,
                encoder_errors=stats.encoder_errors,
            )
        manager.stop()
