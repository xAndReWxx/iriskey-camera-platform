"""Recorder, video and stills on the physical camera (P1-T6). Evidence: physical camera.

Non-human target. Everything is written to a temporary folder under ``~/iriskey-data``
(D15) and deleted at the end. Only numbers are printed (run with ``-s`` to see them).
The 5-minute acceptance run is ``scripts/recorder_acceptance.py``.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from iriskey.camera.capabilities import CapabilityError
from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.camera.replay_source import FileReplaySource
from iriskey.core.bus import FrameBus
from iriskey.sinks.burst import RawBurstRecorder
from iriskey.sinks.datadir import DataDir
from iriskey.sinks.stills import StillWriter, read_pgm
from iriskey.sinks.video import VideoRecorder

DATA_DIR = Path.home() / "iriskey-data"


def _video_frames(path: Path) -> int | None:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    out = subprocess.run(  # noqa: S603 - fixed tool, our own file
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_packets",
            "-show_entries",
            "stream=nb_read_packets",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    first = next((line for line in out.stdout.splitlines() if line.strip()), "")
    return int(first) if first.strip().isdigit() else None  # MPEG-TS: printed per program


@pytest.fixture
def capture() -> Iterator[tuple[Picamera2Source, CaptureManager, DataDir]]:
    if not DATA_DIR.is_dir():
        pytest.skip("~/iriskey-data missing (D15)")
    work = Path(tempfile.mkdtemp(prefix="recorder-test-", dir=DATA_DIR))
    try:
        source = Picamera2Source(load_profile("eye-120"), still_profile=load_profile("full-14"))
        with owned_camera(source):
            manager = CaptureManager(source, FrameBus())
            manager.start()
            try:
                yield source, manager, DataDir(work, reserve_bytes=512 * 1024**2)
            finally:
                manager.stop()
            assert manager.error is None, f"capture failed: {manager.error}"
    finally:
        shutil.rmtree(work)


@pytest.mark.hw
def test_video_and_raw_burst_together(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager, data = capture
    time.sleep(1.0)  # settle; info.fps is the applied rate after the first frame
    video = VideoRecorder(manager, data)
    path = video.start()
    time.sleep(2.0)
    recorder = RawBurstRecorder(manager.bus, data, source.info, profile="eye-120")
    t0 = time.monotonic()
    result = recorder.start(3.0).wait(120)
    flush_s = time.monotonic() - t0
    time.sleep(1.0)
    video_result = video.stop()
    assert video_result is not None and video_result.stopped_by == "user"
    assert result.complete, result.error
    assert result.recorder_drops == 0
    with FileReplaySource(result.path) as replay:
        assert sum(1 for _ in replay) == result.frames_written
    encoded = _video_frames(path)
    fps = (result.frames_written - 1) / result.sensor_seconds if result.sensor_seconds else 0
    print(
        f"\n[physical camera] burst 3 s: {result.frames_written} frames ({fps:.1f} fps), "
        f"recorder drops {result.recorder_drops}, sensor gaps {result.sensor_gaps}, "
        f"written in {flush_s:.1f} s; video {video_result.seconds:.1f} s, "
        f"{video_result.size_bytes / 1e6:.1f} MB, {encoded} frames encoded"
    )
    assert path.stat().st_size > 0
    if encoded is not None:
        assert encoded > 0


@pytest.mark.hw
def test_still_then_video_continues(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager, data = capture
    time.sleep(0.5)
    before = manager.stats().frames
    t0 = time.monotonic()
    result = StillWriter(manager, data).capture(timeout=5)
    took = time.monotonic() - t0
    pixels = read_pgm(result.image)
    assert pixels.shape == (2592, 4608)
    time.sleep(1.0)
    after = manager.stats().frames
    assert after - before > 30, "video frames did not continue after the still"
    print(
        f"\n[physical camera] still 4608x2592 in {took:.2f} s; "
        f"video continued ({after - before} frames)"
    )


@pytest.mark.hw
def test_still_is_refused_while_video_runs(capture) -> None:  # type: ignore[no-untyped-def]
    _source, manager, data = capture
    video = VideoRecorder(manager, data)
    video.start()
    try:
        with pytest.raises(CapabilityError):
            StillWriter(manager, data).capture(timeout=5)
        assert manager.running
    finally:
        video.stop()
