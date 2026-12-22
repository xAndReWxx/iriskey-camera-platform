"""Sinks: DataDir, RawBurstRecorder, VideoRecorder, StillWriter (P1-T6).

Evidence: synthetic (SyntheticSource and a fake capability source; files in tmp_path).
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from test_capture import CapableSource  # tests/unit is on sys.path (rootdir import mode)

from iriskey.camera.capabilities import CapabilityError
from iriskey.camera.capture import CaptureManager
from iriskey.camera.replay_source import FileReplaySource
from iriskey.camera.source import SourceInfo
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.bus import FrameBus
from iriskey.core.recording import ReplayWriter
from iriskey.sinks import datadir as datadir_module
from iriskey.sinks.burst import BurstBusyError, RawBurstRecorder
from iriskey.sinks.datadir import DataDir, DataDirError, DiskSpaceError
from iriskey.sinks.stills import StillWriter, read_pgm
from iriskey.sinks.video import VideoRecorder

POSIX = os.name == "posix"
W, H = 64, 32


@pytest.fixture
def data(tmp_path: Path) -> DataDir:
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    if POSIX:
        root.chmod(0o700)
    return DataDir(root, reserve_bytes=0, allow_plaintext=True)


# --- DataDir ---------------------------------------------------------------------------


def test_data_root_must_exist_and_be_a_directory(tmp_path: Path) -> None:
    with pytest.raises(DataDirError, match="does not exist"):
        DataDir(tmp_path / "missing", allow_plaintext=True)
    (tmp_path / "file").write_text("x")
    with pytest.raises(DataDirError, match="not a directory"):
        DataDir(tmp_path / "file", allow_plaintext=True)


@pytest.mark.skipif(not POSIX, reason="POSIX permissions")
def test_data_root_must_be_private(tmp_path: Path) -> None:
    root = tmp_path / "open"
    root.mkdir()
    root.chmod(0o755)
    with pytest.raises(DataDirError, match="0700"):
        DataDir(root, allow_plaintext=True)


@pytest.mark.skipif(not POSIX, reason="symlinks")
def test_data_root_must_not_be_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(real)
    with pytest.raises(DataDirError, match="symlink"):
        DataDir(tmp_path / "link", allow_plaintext=True)


@pytest.mark.parametrize("name", ["../x", "a/b", "", ".hidden", "x" * 81, "a\\b", "a b", "é"])
def test_names_are_strict(data: DataDir, name: str) -> None:
    with pytest.raises(DataDirError):
        data.path(name)


def test_generated_names_are_unique_and_inside(data: DataDir) -> None:
    a, b = data.new_name("burst"), data.new_name("burst")
    assert a != b
    assert re.fullmatch(r"burst-\d{8}T\d{6}Z-\d+-[0-9a-f]{6}", a)
    assert data.path(a, ".mp4").parent == data.root


def test_free_space_check_keeps_the_reserve(data: DataDir, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data, "free_bytes", lambda: 1000)
    data.reserve_bytes = 100
    data.require_free(900)
    with pytest.raises(DiskSpaceError):
        data.require_free(901)


def test_default_reserve_is_one_gib() -> None:
    assert datadir_module.DEFAULT_RESERVE == 1024**3


# --- RawBurstRecorder ------------------------------------------------------------------


def _capture(fps: float = 120.0) -> tuple[SyntheticSource, FrameBus, CaptureManager]:
    source = SyntheticSource(W, H, fps, realtime=True)
    source.start()
    bus = FrameBus()
    manager = CaptureManager(source, bus)
    manager.start()
    return source, bus, manager


def test_burst_records_every_frame_and_replays(data: DataDir) -> None:
    source, bus, manager = _capture()
    check = bus.subscribe("check", "fifo", maxsize=1000)
    try:
        recorder = RawBurstRecorder(bus, data, source.info)
        burst = recorder.start(0.5, name="b1")
        assert recorder.active
        with pytest.raises(BurstBusyError):
            recorder.start(0.5)
        result = burst.wait(10)
    finally:
        manager.stop()
        source.stop()
    assert result.complete and result.error is None
    assert result.recorder_drops == 0
    assert 45 <= result.frames_written <= 75
    assert result.path == data.root / "b1"
    seen = {f.index: f for f in check}
    with FileReplaySource(result.path) as replay:
        frames = list(replay)
    assert len(frames) == result.frames_written
    indices = [f.index for f in frames]
    assert indices == list(range(indices[0], indices[0] + len(frames)))  # no gap
    for frame in frames:
        assert np.array_equal(frame.pixels, seen[frame.index].pixels)
    assert not recorder.active


def test_burst_limits(data: DataDir) -> None:
    info = SourceInfo("x", 1536, 864, 120.0)
    recorder = RawBurstRecorder(FrameBus(), data, info)
    frames, ram = recorder.plan(5.0)
    assert frames >= 600 and ram <= 1024**3
    with pytest.raises(ValueError):
        recorder.plan(5.1)
    with pytest.raises(ValueError):
        recorder.plan(0)
    small = RawBurstRecorder(FrameBus(), data, info, max_ram_bytes=100 * 1024**2)
    with pytest.raises(ValueError, match="RAM"):
        small.plan(5.0)


def test_burst_refused_when_the_card_is_too_full(
    data: DataDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(data, "free_bytes", lambda: 10)
    bus = FrameBus()
    recorder = RawBurstRecorder(bus, data, SourceInfo("x", W, H, 120.0))
    with pytest.raises(DiskSpaceError):
        recorder.start(1.0, name="full")
    assert not (data.root / "full.partial").exists()
    assert bus.stats() == []


def test_disk_full_during_a_burst_stops_cleanly_and_keeps_the_partial(
    data: DataDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = ReplayWriter.write

    def write(self: ReplayWriter, frame) -> None:  # type: ignore[no-untyped-def]
        if self.count >= 3:
            raise OSError(28, "No space left on device")
        real_write(self, frame)

    monkeypatch.setattr(ReplayWriter, "write", write)
    source, bus, manager = _capture()
    try:
        recorder = RawBurstRecorder(bus, data, source.info)
        result = recorder.start(1.0, name="df").wait(10)
        assert bus.stats() == []  # the subscription is closed and its frames freed
        assert manager.running  # the camera keeps running
    finally:
        manager.stop()
        source.stop()
    assert not result.complete
    assert result.path == data.root / "df.partial"
    assert result.frames_written == 3
    assert result.error is not None and "No space" in result.error
    with FileReplaySource(result.path, salvage=True) as replay:
        assert len(list(replay)) == 3


def test_recorder_drops_are_counted(data: DataDir, monkeypatch: pytest.MonkeyPatch) -> None:
    real_write = ReplayWriter.write

    def slow_write(self: ReplayWriter, frame) -> None:  # type: ignore[no-untyped-def]
        time.sleep(0.02)  # 50 frames/s: slower than the 120 fps source
        real_write(self, frame)

    monkeypatch.setattr(ReplayWriter, "write", slow_write)
    source, bus, manager = _capture()
    try:
        # Queue planned for 10 fps while the source delivers 120 fps: it overflows.
        recorder = RawBurstRecorder(bus, data, SourceInfo("x", W, H, 10.0))
        result = recorder.start(0.5).wait(10)
    finally:
        manager.stop()
        source.stop()
    assert result.recorder_drops > 0
    assert result.frames_written + result.recorder_drops >= 45


def test_burst_ends_early_when_capture_ends(data: DataDir) -> None:
    source, bus, manager = _capture()
    recorder = RawBurstRecorder(bus, data, source.info)
    burst = recorder.start(5.0)
    time.sleep(0.2)
    manager.stop()
    source.stop()
    result = burst.wait(10)
    assert result.complete and result.ended_early
    assert result.frames_written > 0


@pytest.mark.skipif(not POSIX, reason="POSIX permissions")
def test_burst_recording_is_private(data: DataDir) -> None:
    source, bus, manager = _capture()
    try:
        result = RawBurstRecorder(bus, data, source.info).start(0.1).wait(10)
    finally:
        manager.stop()
        source.stop()
    assert stat.S_IMODE(result.path.stat().st_mode) == 0o700


# --- VideoRecorder ---------------------------------------------------------------------


def _capable() -> tuple[CapableSource, CaptureManager]:
    source = CapableSource()
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    return source, manager


def test_video_starts_inside_the_data_root_and_stops(data: DataDir) -> None:
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, check_interval=0.05)
        path = video.start(name="v1")
        assert path == data.root / "v1.ts" and manager.encoders_running
        with pytest.raises(RuntimeError):
            video.start()
        result = video.stop()
    finally:
        manager.stop()
        source.stop()
    assert result is not None and result.stopped_by == "user" and result.size_bytes == 5
    assert source.encoders_running == 0


def test_video_stops_at_max_seconds(data: DataDir) -> None:
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, max_seconds=0.2, check_interval=0.05)
        video.start()
        deadline = time.monotonic() + 3
        while video.result is None and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        manager.stop()
        source.stop()
    assert video.result is not None and video.result.stopped_by == "max_seconds"
    assert source.encoders_running == 0


def test_video_stops_before_the_card_is_full(
    data: DataDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, check_interval=0.05)
        video.start()
        monkeypatch.setattr(data, "free_bytes", lambda: 0)
        deadline = time.monotonic() + 3
        while video.result is None and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        manager.stop()
        source.stop()
    assert video.result is not None and video.result.stopped_by == "disk_space"
    assert source.encoders_running == 0


def test_video_refuses_a_bad_name(data: DataDir) -> None:
    source, manager = _capable()
    try:
        with pytest.raises(DataDirError):
            VideoRecorder(manager, data).start(name="../escape")
        assert not manager.encoders_running
    finally:
        manager.stop()
        source.stop()


# --- StillWriter -----------------------------------------------------------------------


def test_still_is_written_as_pgm_and_json(data: DataDir) -> None:
    source, manager = _capable()
    try:
        result = StillWriter(manager, data).capture(name="s1")
        with pytest.raises(FileExistsError):
            StillWriter(manager, data).capture(name="s1")
    finally:
        manager.stop()
        source.stop()
    assert result.image == data.root / "s1.pgm"
    pixels = read_pgm(result.image)
    assert pixels.shape == (4, 6)
    meta = json.loads(result.meta.read_text(encoding="utf-8"))
    assert meta["format"] == "iriskey-still" and meta["sensor_ts_ns"] == 1
    assert str(data.root) not in result.meta.read_text(encoding="utf-8")
    if POSIX:
        for path in (result.image, result.meta):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_video_file_is_private_and_closed_off_the_capture_thread(
    data: DataDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-024: the sink owns the file; draining it never runs on the capture thread."""
    from iriskey.core import background_file

    closers: list[str] = []
    real_close = background_file.BackgroundFile.close

    def close(self: background_file.BackgroundFile) -> None:
        closers.append(threading.current_thread().name)
        real_close(self)

    monkeypatch.setattr(background_file.BackgroundFile, "close", close)
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data)
        path = video.start(name="v2")
        result = video.stop()
    finally:
        manager.stop()
        source.stop()
    assert result is not None and result.error is None
    assert path.read_bytes() == b"video"
    assert closers and "iriskey-capture" not in closers
    if POSIX:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_burst_error_text_has_no_path(data: DataDir, monkeypatch: pytest.MonkeyPatch) -> None:
    def write(self: ReplayWriter, frame) -> None:  # type: ignore[no-untyped-def]
        raise OSError(28, "No space left on device", str(self.partial_directory))

    monkeypatch.setattr(ReplayWriter, "write", write)
    source, bus, manager = _capture()
    try:
        result = RawBurstRecorder(bus, data, source.info).start(0.2).wait(10)
    finally:
        manager.stop()
        source.stop()
    assert result.error == "OSError: [Errno 28] No space left on device"
    assert str(data.root) not in result.error


def test_video_stops_on_a_write_error(data: DataDir) -> None:
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, check_interval=0.05)
        video.start()
        assert video._stream is not None
        video._stream.error = OSError(28, "No space left on device")
        deadline = time.monotonic() + 3
        while video.result is None and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        manager.stop()
        source.stop()
    assert video.result is not None and video.result.stopped_by == "write_error"
    assert video.result.error == "OSError: [Errno 28] No space left on device"
    assert source.encoders_running == 0


def test_video_stop_after_the_capture_ended(data: DataDir) -> None:
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, check_interval=0.05)
        video.start()
        manager.stop()  # e.g. camera failure: the loop ends first
        deadline = time.monotonic() + 3
        while video.result is None and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        source.stop()
    assert video.result is not None and video.result.stopped_by == "capture_ended"
    assert video.result.error is None
    assert source.encoders_running == 0


def test_still_pauses_the_video_and_it_continues_in_a_new_segment(data: DataDir) -> None:
    """D17: video -> still -> video again, in a second file."""
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, check_interval=0.05)
        first = video.start(name="vid")
        still = StillWriter(manager, data).capture(name="st")
        assert manager.encoders_running  # resumed
        assert video.segments == (first, data.root / "vid-s1.ts")
        StillWriter(manager, data).capture(name="st2")
        result = video.stop()
    finally:
        manager.stop()
        source.stop()
    assert still.image.exists()
    assert result is not None and result.error is None and result.stopped_by == "user"
    assert [p.name for p in result.segments] == ["vid.ts", "vid-s1.ts", "vid-s2.ts"]
    assert all(p.read_bytes() == b"video" for p in result.segments)
    assert result.size_bytes == 15
    assert source.encoders_running == 0


def test_failed_resume_ends_the_video_cleanly(
    data: DataDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, check_interval=60)  # watcher stays quiet
        video.start(name="vid")
        monkeypatch.setattr(data, "free_bytes", lambda: 0)  # no room for a new segment
        manager.capture_still()
        assert not manager.encoders_running
        assert video.result is not None and video.result.stopped_by == "resume_failed"
        assert video.result.error is not None and "DiskSpaceError" in video.result.error
        assert video.stop() is video.result
        assert manager._still_hooks == []  # removed after resume_failed
    finally:
        manager.stop()
        source.stop()


def test_stopped_video_no_longer_pauses_for_stills(data: DataDir) -> None:
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data)
        video.start(name="vid")
        video.stop()
        manager.capture_still()
        assert video.segments == (data.root / "vid.ts",)
    finally:
        manager.stop()
        source.stop()


def test_video_name_leaves_room_for_segments(data: DataDir) -> None:
    source, manager = _capable()
    try:
        with pytest.raises(DataDirError):
            VideoRecorder(manager, data).start(name="v" * 73)
    finally:
        manager.stop()
        source.stop()


def test_failed_pause_aborts_the_still_and_keeps_the_video(data: DataDir) -> None:
    """ISSUE-025: a failing encoder stop must not lose the handle."""
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, check_interval=60)
        video.start(name="vid")
        real_stop = source.stop_encoder

        def failing_stop(handle: int) -> None:
            raise CapabilityError("v4l2 says no")

        source.stop_encoder = failing_stop  # type: ignore[method-assign]
        with pytest.raises(CapabilityError, match="v4l2"):
            manager.capture_still()
        assert manager.encoders_running and video.segments == (data.root / "vid.ts",)
        source.stop_encoder = real_stop  # type: ignore[method-assign]
        result = video.stop()
    finally:
        manager.stop()
        source.stop()
    assert result is not None and result.error is None
    assert source.encoders_running == 0


def test_stop_while_a_still_is_in_progress(data: DataDir) -> None:
    source, manager = _capable()
    source.still_delay = 0.3
    try:
        video = VideoRecorder(manager, data, check_interval=60)
        video.start(name="vid")
        still = threading.Thread(target=manager.capture_still)
        still.start()
        time.sleep(0.1)  # paused, still running
        result = video.stop()
        still.join(5)
        assert result is not None and result.segments == (data.root / "vid.ts",)
        assert not manager.encoders_running  # the resume did not start a new segment
    finally:
        manager.stop()
        source.stop()


def test_an_existing_segment_file_is_never_overwritten(data: DataDir) -> None:
    (data.root / "vid-s1.ts").write_bytes(b"keep")
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, data, check_interval=60)
        video.start(name="vid")
        manager.capture_still()
        assert video.result is not None and video.result.stopped_by == "resume_failed"
        assert "FileExistsError" in (video.result.error or "")
    finally:
        manager.stop()
        source.stop()
    assert (data.root / "vid-s1.ts").read_bytes() == b"keep"


def test_failed_start_leaves_no_orphan_file(data: DataDir) -> None:
    source, manager = _capable()
    try:
        VideoRecorder(manager, data).start(name="a")
        with pytest.raises(CapabilityError):
            VideoRecorder(manager, data).start(name="b")  # only one encoder
    finally:
        manager.stop()
        source.stop()
    assert not (data.root / "b.ts").exists()


@pytest.mark.parametrize("fail_at", [1, 2])
def test_a_still_that_fails_leaves_no_torn_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_at: int
) -> None:
    """ISSUE-078: a full card left half an image (or an image without its metadata)."""
    from iriskey.camera.synthetic_source import SyntheticSource
    from iriskey.sinks import stills

    with SyntheticSource(64, 32, 30.0) as source:
        frame = source.read(timeout=1)
    real, calls = stills.os.fsync, {"n": 0}

    def fsync(fd: int) -> None:
        calls["n"] += 1
        if calls["n"] == fail_at:
            raise OSError(28, "No space left on device")
        real(fd)

    monkeypatch.setattr(stills.os, "fsync", fsync)
    image, meta = tmp_path / "a.pgm", tmp_path / "a.json"
    with pytest.raises(OSError, match="No space"):
        stills.write_still(image, meta, frame)
    assert list(tmp_path.iterdir()) == []


def test_a_still_never_removes_a_file_that_was_there_before(tmp_path: Path) -> None:
    from iriskey.camera.synthetic_source import SyntheticSource
    from iriskey.sinks import stills

    with SyntheticSource(64, 32, 30.0) as source:
        frame = source.read(timeout=1)
    image, meta = tmp_path / "a.pgm", tmp_path / "a.json"
    meta.write_text("older", encoding="utf-8")
    with pytest.raises(FileExistsError):
        stills.write_still(image, meta, frame)
    assert meta.read_text(encoding="utf-8") == "older"
