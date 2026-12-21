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

from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.camera.replay_source import FileReplaySource
from iriskey.core.bus import FrameBus
from iriskey.core.sealed import DataKey, copy_plain
from iriskey.sinks.burst import RawBurstRecorder
from iriskey.sinks.datadir import DataDir
from iriskey.sinks.stills import StillWriter, read_pgm
from iriskey.sinks.video import VideoRecorder

DATA_DIR = Path.home() / "iriskey-data"
KEY = DataKey.generate()  # S7-T1: everything on the card is sealed (key in RAM only)


def _video_frames(path: Path) -> int | None:
    """Packets in a sealed video: decrypted into ffprobe's stdin, never onto the card."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    args = "-v error -select_streams v:0 -count_packets -show_entries"
    args += " stream=nb_read_packets -of csv=p=0 -f mpegts -i pipe:0"
    proc = subprocess.Popen(  # noqa: S603 - fixed tool, our own data on stdin
        [ffprobe, *args.split()], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=False
    )
    assert proc.stdin is not None  # noqa: S101
    try:
        copy_plain(path, KEY, proc.stdin)
    except BrokenPipeError:
        pass
    finally:
        proc.stdin.close()
    stdout = proc.communicate(timeout=120)[0].decode()
    first = next((line for line in stdout.splitlines() if line.strip()), "")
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
                yield source, manager, DataDir(work, reserve_bytes=512 * 1024**2, key=KEY)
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
    with FileReplaySource(result.path, key=KEY) as replay:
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
    pixels = read_pgm(result.image, key=KEY)
    assert pixels.shape == (2592, 4608)
    time.sleep(1.0)
    after = manager.stats().frames
    assert after - before > 30, "video frames did not continue after the still"
    print(
        f"\n[physical camera] still 4608x2592 in {took:.2f} s; "
        f"video continued ({after - before} frames)"
    )


@pytest.mark.hw
def test_still_pauses_the_video_and_it_continues(capture) -> None:  # type: ignore[no-untyped-def]
    """D17: video -> still -> video continues in a new segment."""
    _source, manager, data = capture
    video = VideoRecorder(manager, data)
    video.start()
    time.sleep(2.0)
    t0 = time.monotonic()
    still = StillWriter(manager, data).capture(timeout=5)
    paused_s = time.monotonic() - t0
    assert manager.encoders_running
    time.sleep(2.0)
    result = video.stop()
    assert result is not None and result.error is None and result.stopped_by == "user"
    assert len(result.segments) == 2
    assert read_pgm(still.image, key=KEY).shape == (2592, 4608)
    counts = [_video_frames(path) for path in result.segments]
    for count in counts:
        assert count is None or count > 0
    print(
        f"\n[physical camera] still during video: video paused {paused_s:.2f} s; "
        f"segments {[round(p.stat().st_size / 1e6, 1) for p in result.segments]} MB, "
        f"frames {counts}"
    )
