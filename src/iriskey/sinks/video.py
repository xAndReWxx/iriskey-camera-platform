"""VideoRecorder: continuous hardware H.264 video for viewing (D16 option A, P1-T6).

The encoder runs on the owned camera (``EncoderCapable``) through the CaptureManager;
this sink only chooses safe paths inside the data root, checks free space and watches
it while recording. Files are MPEG-TS (``.ts``, play in VLC; still playable if the
process dies), created 0600 and written by a background thread (ISSUE-023). With a DataDir key the
files are sealed (S7-T1): watch one with ``python -m iriskey cat <file> | vlc -``.

**Segments (D17):** a still pauses the video. The CaptureManager calls this sink's pause
hook (the encoder stops, the segment file is closed), takes the still, then the resume
hook starts a new segment: ``<name>.ts``, ``<name>-s1.ts``, ``<name>-s2.ts`` ... The video
has a gap of about the still time plus encoder stop/start (~2 s on the Pi).

``max_seconds`` and a free-space watch (every ``check_interval`` seconds) stop the video
cleanly before the card fills up (gate: disk-full ends in a clean stop). At 8 Mbit/s the
file grows by at most ~1 MB/s; real files are smaller (static scenes).
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from iriskey.camera.capabilities import EncoderSettings
from iriskey.camera.capture import CaptureManager
from iriskey.core.background_file import BackgroundFile
from iriskey.core.recording import error_text, open_new_private
from iriskey.core.sealed import context_for
from iriskey.sinks.datadir import DataDir, DataDirError, DiskSpaceError

DEFAULT_MAX_SECONDS = 30 * 60.0
VIDEO_SUFFIX = ".ts"
MAX_BASE_NAME = 72  # leaves room for "-s<n>" within DataDir's 80-character names


@dataclass(frozen=True)
class VideoResult:
    path: Path  # the first segment
    seconds: float  # wall-clock time from start to stop (pauses included)
    size_bytes: int  # all segments
    stopped_by: str  # user, max_seconds, disk_space, capture_ended, write_error, resume_failed
    error: str | None = None  # type and reason only, never a path
    segments: tuple[Path, ...] = ()  # every file, in order (more than one after stills)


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
        self._lock = threading.RLock()
        self._active = False
        self._base = ""
        self._segments: list[Path] = []
        self._stream: BackgroundFile | None = None  # current segment; None while paused
        self._handle: int | None = None
        self._error: BaseException | None = None
        self._remove_hooks: Callable[[], None] | None = None
        self._t0 = 0.0
        self._stop = threading.Event()
        self._watch: threading.Thread | None = None
        self._stopped_by = "user"
        self.result: VideoResult | None = None

    @property
    def planned_bytes(self) -> int:
        """Upper bound for ``max_seconds`` of video at the configured bitrate."""
        return int(self._max_seconds * self._settings.bitrate / 8)

    @property
    def segments(self) -> tuple[Path, ...]:
        with self._lock:
            return tuple(self._segments)

    def start(self, name: str | None = None) -> Path:
        # Still guard first, then our lock (the still thread takes them in this order).
        with self._manager.still_guard(), self._lock:
            if self._active:
                raise RuntimeError("video is already recording")
            base = name or self._data.new_name("video")
            if len(base) > MAX_BASE_NAME:
                raise DataDirError(f"a video name has at most {MAX_BASE_NAME} characters")
            self._base, self._segments, self._error = base, [], None
            self.result = None
            path = self._open_segment()
            self._active = True
            self._t0 = time.monotonic()
            self._stop = threading.Event()  # one per run: an old watcher never loops on
            self._stopped_by = "user"
            self._remove_hooks = self._manager.add_still_hooks(self._pause, self._resume)
            self._watch = threading.Thread(
                target=self._watcher, args=(self._stop,), name="iriskey-video-watch", daemon=True
            )
            self._watch.start()
            return path

    # --- segments (caller holds the lock) ---------------------------------------------

    def _open_segment(self) -> Path:
        n = len(self._segments)
        path = self._data.path(self._base if n == 0 else f"{self._base}-s{n}", VIDEO_SUFFIX)
        # Room for one check interval of video, plus the reserve.
        self._data.require_free(int(self._interval * self._settings.bitrate / 8) + 1)
        stream = BackgroundFile(  # this sink owns the file
            open_new_private(path), key=self._data.key, context=context_for(path)
        )
        try:
            handle = self._manager.start_video(self._settings, stream)
        except BaseException:
            with contextlib.suppress(OSError):
                stream.close()
            with contextlib.suppress(OSError):
                path.unlink()  # empty and unused: do not leave an orphan file
            raise
        self._segments.append(path)
        self._stream, self._handle = stream, handle
        return path

    def _close_segment(self, *, final: bool) -> None:
        """Stop the encoder (on the capture thread), then drain and close the file here,
        off the capture thread (ISSUE-024). If the stop fails and this is not the end of
        the video (a pause), the segment is kept as it is and the error raised, so the
        handle is never lost (ISSUE-025). At the end, errors go into the result."""
        stream, handle = self._stream, self._handle
        if stream is None or handle is None:
            return
        try:
            self._manager.stop_video(handle)
        except Exception as exc:
            if not final:
                raise
            self._error = self._error or exc
        self._stream, self._handle = None, None
        try:
            stream.close()
        except OSError as exc:
            self._error = self._error or exc

    # --- still hooks (D17; called by the CaptureManager on the still caller's thread) ---

    def _pause(self) -> None:
        """A failure here aborts the still with the real cause; the video keeps running."""
        with self._lock:
            if self._active:
                self._close_segment(final=False)

    def _resume(self) -> None:
        with self._lock:
            if not self._active or self._stream is not None:
                return
            try:
                self._open_segment()
            except Exception as exc:  # noqa: BLE001 - the video ends; the result says why
                self._error = self._error or exc
                self._stopped_by = "resume_failed"
                self._end()

    # --- watch and stop ---------------------------------------------------------------

    def _watcher(self, stop: threading.Event) -> None:
        while not stop.wait(self._interval):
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
                with self._lock:
                    if self._active and not stop.is_set():
                        self._stopped_by = reason
                        self._end()
                return

    def stop(self) -> VideoResult | None:
        """Stop the video (no-op if not recording); return the result."""
        self._stop.set()
        watch = self._watch
        if watch is not None and watch is not threading.current_thread():
            watch.join(self._interval + 10)
        with self._lock:
            if self._active:
                self._end()
        return self.result

    def _end(self) -> None:
        """Caller holds the lock: close the current segment and build the result."""
        self._active = False
        self._stop.set()
        if self._remove_hooks is not None:
            self._remove_hooks()
            self._remove_hooks = None
        self._close_segment(final=True)
        size = sum(p.stat().st_size for p in self._segments if p.exists())
        self.result = VideoResult(
            path=self._segments[0],
            seconds=time.monotonic() - self._t0,
            size_bytes=size,
            stopped_by=self._stopped_by,
            error=None if self._error is None else error_text(self._error),
            segments=tuple(self._segments),
        )
