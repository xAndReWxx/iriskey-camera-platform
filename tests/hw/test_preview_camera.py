"""Preview stream on the physical camera (P1-T7). Evidence: physical camera.

Non-human target. The viewer is on the loopback interface; the stream is decoded in
memory with PyAV (installed with Picamera2) and never saved. The recorder's video goes to
a temporary folder under ``~/iriskey-data`` (D15) and is deleted at the end. Only numbers
are printed (run with ``-s``). The 10-minute LAN acceptance is
``scripts/preview_acceptance.py`` with ``scripts/preview_check.py`` on the laptop.
"""

from __future__ import annotations

import importlib.util
import io
import shutil
import socket
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.core.bus import FrameBus
from iriskey.core.sealed import DataKey
from iriskey.sinks.datadir import DataDir
from iriskey.sinks.preview_auth import client_handshake
from iriskey.sinks.preview_stream import PreviewSettings, PreviewStream
from iriskey.sinks.video import VideoRecorder

DATA_DIR = Path.home() / "iriskey-data"
CHECK = Path(__file__).resolve().parents[2] / "scripts" / "preview_check.py"


def _checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location("preview_check", CHECK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["preview_check"] = module
    spec.loader.exec_module(module)
    return module


TOKEN = DataKey.generate().secret  # S7-T2: a random token for this run


def _read(address: tuple[str, int], seconds: float) -> bytes:
    data = bytearray()
    with socket.create_connection(address, timeout=5) as sock:
        client_handshake(sock, TOKEN)
        sock.settimeout(5)
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            part = sock.recv(65536)
            assert part, "the preview closed the connection"
            data += part
    return bytes(data)


def _decode(data: bytes) -> tuple[int, tuple[int, int] | None]:
    av = pytest.importorskip("av")
    frames, size = 0, None
    with av.open(io.BytesIO(data), format="mpegts") as container:
        for frame in container.decode(video=0):
            frames += 1
            size = (frame.width, frame.height)
    return frames, size


@pytest.fixture
def capture() -> Iterator[tuple[Picamera2Source, CaptureManager, DataDir]]:
    if not DATA_DIR.is_dir():
        pytest.skip("~/iriskey-data missing (D15)")
    work = Path(tempfile.mkdtemp(prefix="preview-test-", dir=DATA_DIR))
    try:
        source = Picamera2Source(
            load_profile("eye-120"), still_profile=load_profile("full-14"), max_encoders=2
        )
        with owned_camera(source):
            manager = CaptureManager(source, FrameBus())
            manager.start()
            try:
                yield (
                    source,
                    manager,
                    DataDir(work, reserve_bytes=512 * 1024**2, key=DataKey.generate()),
                )
            finally:
                manager.stop()
            assert manager.error is None, f"capture failed: {manager.error}"
    finally:
        shutil.rmtree(work)


def _fps(manager: CaptureManager, seconds: float) -> float:
    f0, t0 = manager.stats().frames, time.monotonic()
    time.sleep(seconds)
    return (manager.stats().frames - f0) / (time.monotonic() - t0)


@pytest.mark.hw
def test_preview_while_recording(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager, data = capture
    time.sleep(1.0)
    fps_alone = _fps(manager, 3.0)
    video = VideoRecorder(manager, data)
    video.start()
    fps_video = _fps(manager, 3.0)
    preview = PreviewStream(
        manager, PreviewSettings(enabled=True, host="127.0.0.1", port=0), token=TOKEN
    )
    address = preview.start()
    try:
        gaps0 = manager.stats().sensor_gaps
        f0, t0 = manager.stats().frames, time.monotonic()
        stream = _read(address, 8.0)
        fps_both = (manager.stats().frames - f0) / (time.monotonic() - t0)
        gaps = manager.stats().sensor_gaps - gaps0
        assert source.encoders_running == 2
    finally:
        stats = preview.stop()
        result = video.stop()
    ts = _checker().TsStats()
    ts.feed(stream)
    frames, size = _decode(stream)
    print(
        f"\nfps capture: alone {fps_alone:.1f}, +video {fps_video:.1f}, +video+preview "
        f"{fps_both:.1f}; sensor gaps {gaps}; preview {len(stream) * 8 / 8e6:.2f} Mbit/s, "
        f"ts frames {ts.frames} keyframes {ts.keyframes} fps {ts.fps()} cc_errors "
        f"{ts.cc_errors}; decoded {frames} frames {size}; video {result}"
    )
    assert result is not None and result.error is None and result.stopped_by == "user"
    assert stats.clients_total == 1 and stats.encoder_errors == 0
    assert ts.sync_errors == 0 and ts.cc_errors == 0
    assert size == (source.info.width, source.info.height)
    assert frames >= 0.8 * 8.0 * fps_both / preview_frame_skip()
    # Each encoded frame costs capture rate on the Pi (ISSUE-026); the rate itself is
    # noisy (ISSUE-015). This catches a gross regression only; P2-T1 measures properly.
    assert fps_both >= 0.8 * fps_video, "the preview encoder costs too much capture rate"


def preview_frame_skip() -> int:
    return PreviewSettings().encoder.frame_skip


@pytest.mark.hw
def test_a_still_during_the_preview(capture) -> None:  # type: ignore[no-untyped-def]
    source, manager, _data = capture
    preview = PreviewStream(
        manager, PreviewSettings(enabled=True, host="127.0.0.1", port=0), token=TOKEN
    )
    address = preview.start()
    try:
        with socket.create_connection(address, timeout=5) as sock:
            client_handshake(sock, TOKEN)
            sock.settimeout(5)
            sock.recv(65536)
            still = manager.capture_still(timeout=10.0)
            t0 = time.monotonic()
            received = 0
            while time.monotonic() - t0 < 3.0:
                received += len(sock.recv(65536))
        assert still.pixels.shape == (2592, 4608)
        assert received > 0, "the preview did not continue after the still"
    finally:
        stats = preview.stop()
    print(f"\nstill during preview: encoder starts {stats.encoder_starts}")
    assert stats.encoder_starts == 2 and stats.encoder_errors == 0
