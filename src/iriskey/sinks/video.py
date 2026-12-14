"""VideoRecorder: continuous hardware H.264 video for viewing (D16 option A, P1-T6).

The encoder runs on the owned camera (``EncoderCapable``) through the CaptureManager;
this sink only chooses a safe path inside the data root, checks free space and watches
it while recording. The file is MPEG-TS (``.ts``, plays in VLC; still playable if the
process dies), created 0600 and written by a background thread (ISSUE-023).

``max_seconds`` and a free-space watch (every ``check_interval`` seconds) stop the video
cleanly before the card fills up (gate: disk-full ends in a clean stop). At 8 Mbit/s the
file grows by at most ~1 MB/s; real files are smaller (static scenes).
"""

from __future__ import annotations

import contextlib
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from iriskey.camera.capabilities import EncoderSettings
from iriskey.camera.capture import CaptureManager
from iriskey.core.background_file import BackgroundFile
from iriskey.core.recording import error_text, open_new_private
from iriskey.sinks.datadir import DataDir, DiskSpaceError

DEFAULT_MAX_SECONDS = 30 * 60.0
VIDEO_SUFFIX = ".ts"


@dataclass(frozen=True)
class VideoResult:
    path: Path
    seconds: float  # wall-clock time the encoder ran
    size_bytes: int
    stopped_by: str  # "user", "max_seconds", "disk_space", "capture_ended", "write_error"
    error: str | None = None  # type and reason only, never a path


class VideoRecorder:
    def __init__(
        self,
        manager: CaptureManager,
        data_dir: DataDir,
        settings: EncoderSettings | None = None,
        *,
        max_seconds: float = DEFAULT_MAX_SECONDS,
        check_interval: float = 1.0,
    ) -> None:
        if not 0 < max_seconds <= 24 * 3600:
            raise ValueError("max_seconds must be in (0, 86400]")
        if not 0 < check_interval <= 60:
            raise ValueError("check_interval must be in (0, 60]")
        self._manager = manager
        self._data = data_dir
        self._settings = settings or EncoderSettings()
        self._max_seconds = float(max_seconds)
        self._interval = float(check_interval)
        self._lock = threading.Lock()
        self._path: Path | None = None
        self._stream: BackgroundFile | None = None
        self._handle: int | None = None
        self._t0 = 0.0
        self._stop = threading.Event()
        self._watch: threading.Thread | None = None
        self._stopped_by = "user"
        self.result: VideoResult | None = None

    @property
    def planned_bytes(self) -> int:
        """Upper bound for ``max_seconds`` of video at the configured bitrate."""
        return int(self._max_seconds * self._settings.bitrate / 8)

    def start(self, name: str | None = None) -> Path:
        with self._lock:
            if self._path is not None:
                raise RuntimeError("video is already recording")
            path = self._data.path(name or self._data.new_name("video"), VIDEO_SUFFIX)
            # Room for one check interval of video, plus the reserve.
            self._data.require_free(int(self._interval * self._settings.bitrate / 8) + 1)
            stream = BackgroundFile(open_new_private(path))  # this sink owns the file
            try:
                handle = self._manager.start_video(self._settings, stream)
            except BaseException:
                with contextlib.suppress(OSError):
                    stream.close()
                raise
            self._path, self._stream, self._handle = path, stream, handle
            self._t0 = time.monotonic()
            self._stop.clear()
            self._stopped_by = "user"
            self._watch = threading.Thread(
                target=self._watcher, name="iriskey-video-watch", daemon=True
            )
            self._watch.start()
            return path

    def _watcher(self) -> None:
        while not self._stop.wait(self._interval):
            reason = None
            stream = self._stream
            if time.monotonic() - self._t0 >= self._max_seconds:
                reason = "max_seconds"
            elif not self._manager.running:
                reason = "capture_ended"
            elif stream is not None and stream.error is not None:
                reason = "write_error"
            else:
                try:
                    self._data.require_free(int(2 * self._interval * self._settings.bitrate / 8))
                except DiskSpaceError:
                    reason = "disk_space"
            if reason is not None:
                self._stopped_by = reason
                self._finish()
                return

    def stop(self) -> VideoResult | None:
        """Stop the video (no-op if not recording); return the result."""
        self._stop.set()
        watch = self._watch
        if watch is not None and watch is not threading.current_thread():
            watch.join(self._interval + 10)
        self._finish()
        return self.result

    def _finish(self) -> None:
        """Stop the encoder (on the capture thread), then drain and close the file here,
        off the capture thread (ISSUE-024). Errors go into the result."""
        with self._lock:
            path, stream, handle = self._path, self._stream, self._handle
            self._path, self._stream, self._handle = None, None, None
            if path is None or stream is None or handle is None:
                return
            seconds = time.monotonic() - self._t0
            error: BaseException | None = None
            try:
                self._manager.stop_video(handle)
            except Exception as exc:  # noqa: BLE001 - reported in the result
                error = exc
            try:
                stream.close()
            except OSError as exc:
                error = error or exc
            size = path.stat().st_size if path.exists() else 0
            self.result = VideoResult(
                path, seconds, size, self._stopped_by, None if error is None else error_text(error)
            )
