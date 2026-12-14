"""CaptureManager: capture loop, single owner of capability calls (P1-T6, A10, A11).

Evidence: synthetic.
"""

from __future__ import annotations

import contextlib
import io
import threading
import time
from pathlib import Path
from typing import BinaryIO

import numpy as np
import pytest

from iriskey.camera.capabilities import CapabilityError, EncoderCapable, EncoderSettings
from iriskey.camera.capture import CaptureManager, CaptureStoppedError
from iriskey.camera.source import SourceFailedError
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.bus import BusClosedError, FrameBus
from iriskey.core.frame import Frame

W, H = 32, 16


class CapableSource(SyntheticSource):
    """Synthetic source with fake encoder and still capabilities; records the threads."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(W, H, 120.0, realtime=True, **kwargs)  # type: ignore[arg-type]
        self.threads: list[str] = []
        self._outputs: dict[int, BinaryIO] = {}
        self.still_error: BaseException | None = None
        self.still_delay = 0.0

    @property
    def encoders_running(self) -> int:
        return len(self._outputs)

    def start_encoder(self, settings: EncoderSettings, output: BinaryIO) -> int:
        self.threads.append(threading.current_thread().name)
        if self._outputs:
            raise CapabilityError("already encoding")
        output.write(b"video")
        self._outputs[1] = output
        return 1

    def stop_encoder(self, handle: int) -> None:
        self.threads.append(threading.current_thread().name)
        self._outputs.pop(handle, None)

    def capture_still(self, timeout: float) -> Frame:
        self.threads.append(threading.current_thread().name)
        if self._outputs:  # like Picamera2Source: no still while encoding
            raise CapabilityError("stop the video before taking a still")
        time.sleep(self.still_delay)
        if self.still_error is not None:
            raise self.still_error
        return Frame(index=0, sensor_ts_ns=1, pixels=np.zeros((4, 6), np.uint8))


def _wait_until(predicate, timeout: float = 3.0) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def test_frames_are_published_in_order() -> None:
    bus = FrameBus()
    sub = bus.subscribe("t", "fifo", maxsize=100)
    with SyntheticSource(W, H, 120.0, max_frames=20) as source:
        manager = CaptureManager(source, bus)
        manager.start()
        frames = list(sub)  # ends when the source ends and the bus closes
    assert [f.index for f in frames] == list(range(20))
    assert manager.stats().frames == 20 and manager.error is None
    assert not manager.running


def test_capability_calls_run_on_the_capture_thread(tmp_path: Path) -> None:
    source = CapableSource()
    with source, CaptureManager(source, FrameBus()) as manager:
        assert manager.supports(EncoderCapable)
        handle = manager.start_video(EncoderSettings(), io.BytesIO())
        assert manager.encoders_running
        manager.stop_video(handle)
        manager.capture_still()
    assert source.threads == ["iriskey-capture"] * 3
    assert manager.stats().stills == 1


def test_plain_source_has_no_capabilities(tmp_path: Path) -> None:
    with SyntheticSource(W, H, 120.0, realtime=True) as source:
        with CaptureManager(source, FrameBus()) as manager:
            with pytest.raises(CapabilityError):
                manager.capture_still()
            with pytest.raises(CapabilityError):
                manager.start_video(EncoderSettings(), io.BytesIO())


def test_capability_error_keeps_the_loop_running() -> None:
    source = CapableSource()
    source.still_error = CapabilityError("not now")
    with source, CaptureManager(source, FrameBus()) as manager:
        with pytest.raises(CapabilityError):
            manager.capture_still()
        assert manager.running


def test_camera_failure_in_a_call_ends_the_loop_and_closes_the_bus() -> None:
    source = CapableSource()
    source.still_error = SourceFailedError("mode switch broke")
    bus = FrameBus()
    sub = bus.subscribe("t", "latest")
    with source, CaptureManager(source, bus) as manager:
        with pytest.raises(SourceFailedError):
            manager.capture_still()
        _wait_until(lambda: not manager.running)
        assert isinstance(manager.error, SourceFailedError)
        with pytest.raises(CaptureStoppedError):
            manager.capture_still()
    with pytest.raises(BusClosedError):
        while True:
            sub.get(timeout=1)


def test_a_stalled_camera_is_a_failure() -> None:
    class Stalled(SyntheticSource):
        def read(self, timeout: float | None = None) -> Frame:
            time.sleep(timeout or 0)
            raise TimeoutError

    with Stalled(W, H, 120.0) as source:
        manager = CaptureManager(source, FrameBus(), read_timeout=0.05, stall_timeout=0.3)
        manager.start()
        _wait_until(lambda: not manager.running)
    assert isinstance(manager.error, SourceFailedError)
    assert "stalled" in str(manager.error)


def test_stop_ends_the_loop_quickly() -> None:
    with SyntheticSource(W, H, 120.0, realtime=True) as source:
        manager = CaptureManager(source, FrameBus())
        manager.start()
        _wait_until(lambda: manager.stats().frames > 3)
        t0 = time.monotonic()
        manager.stop()
        assert time.monotonic() - t0 < 1.0
    assert not manager.running and manager.error is None


def test_sensor_gaps_are_counted() -> None:
    with SyntheticSource(W, H, 120.0, max_frames=30, drop_every=5) as source:
        manager = CaptureManager(source, FrameBus())
        manager.start()
        _wait_until(lambda: not manager.running)
    stats = manager.stats()
    assert stats.frames == 30
    assert stats.sensor_gaps >= 5


def test_manager_needs_a_started_source_and_is_single_use() -> None:
    source = SyntheticSource(W, H, 120.0)
    with pytest.raises(Exception, match="start the source"):
        CaptureManager(source, FrameBus()).start()
    with source:
        manager = CaptureManager(source, FrameBus())
        manager.start()
        with pytest.raises(RuntimeError):
            manager.start()
        manager.stop()


def test_call_timeout_does_not_run_the_call_later() -> None:
    source = CapableSource()
    with source, CaptureManager(source, FrameBus()) as manager:
        gate = threading.Event()
        ran: list[int] = []
        # Block the capture thread with a slow first call, then time out a second one.
        blocker = threading.Thread(target=lambda: manager.call(lambda: gate.wait(2), 3))
        blocker.start()
        time.sleep(0.05)
        with pytest.raises(TimeoutError):
            manager.call(lambda: ran.append(1), 0.1)
        gate.set()
        blocker.join()
        time.sleep(0.1)
    assert ran == []


def test_a_slow_still_is_not_a_stall() -> None:
    """ISSUE-024: a still longer than stall_timeout, then late frames: still running."""

    class LateAfterStill(CapableSource):
        late_once = False

        def read(self, timeout: float | None = None) -> Frame:
            if self.late_once:
                self.late_once = False
                time.sleep(timeout or 0)
                raise TimeoutError
            return super().read(timeout)

    source = LateAfterStill()
    source.still_delay = 0.5
    with source:
        manager = CaptureManager(source, FrameBus(), read_timeout=0.05, stall_timeout=0.3)
        manager.start()
        try:
            source.late_once = True
            manager.capture_still(timeout=2)
            time.sleep(0.2)
            assert manager.running and manager.error is None
        finally:
            manager.stop()


def test_stop_video_works_after_the_loop_ended() -> None:
    source = CapableSource()
    with source:
        manager = CaptureManager(source, FrameBus())
        manager.start()
        handle = manager.start_video(EncoderSettings(), io.BytesIO())
        manager.stop()
        manager.stop_video(handle)  # no reader left: stopped directly
        assert source.encoders_running == 0


def test_wait_returns_the_error_that_ended_the_loop() -> None:
    source = CapableSource()
    source.still_error = SourceFailedError("broken")
    with source, CaptureManager(source, FrameBus()) as manager:
        with pytest.raises(SourceFailedError):
            manager.capture_still()
        assert isinstance(manager.wait(2), SourceFailedError)
    fresh = CaptureManager(SyntheticSource(W, H, 120.0), FrameBus())
    with pytest.raises(RuntimeError):
        fresh.wait(0)


def test_the_source_is_private() -> None:
    """A11: sinks reach capabilities only through the manager (ISSUE-024)."""
    with SyntheticSource(W, H, 120.0) as source:
        manager = CaptureManager(source, FrameBus())
        assert not hasattr(manager, "source")
        assert manager.info == source.info


def test_still_runs_pause_and_resume_hooks_around_the_still() -> None:
    """D17: registered sinks pause before the still and resume after it."""
    source = CapableSource()
    events: list[str] = []
    with source, CaptureManager(source, FrameBus()) as manager:
        remove = manager.add_still_hooks(
            lambda: events.append(f"pause:{threading.current_thread().name}"),
            lambda: events.append("resume"),
        )
        manager.capture_still()
        remove()
        manager.capture_still()
    assert events == [f"pause:{threading.current_thread().name}", "resume"]


def test_resume_runs_even_when_the_still_fails() -> None:
    source = CapableSource()
    source.still_error = CapabilityError("not now")
    events: list[str] = []
    with source, CaptureManager(source, FrameBus()) as manager:
        manager.add_still_hooks(lambda: events.append("pause"), lambda: events.append("resume"))
        with pytest.raises(CapabilityError):
            manager.capture_still()
    assert events == ["pause", "resume"]


class SlowStartSource(CapableSource):
    """start_encoder takes longer than the caller waits."""

    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay

    def start_encoder(self, settings: EncoderSettings, output: BinaryIO) -> int:
        time.sleep(self.delay)
        return super().start_encoder(settings, output)


def test_an_encoder_start_that_finishes_too_late_is_undone() -> None:
    # ISSUE-027: the caller timed out, so nobody holds the handle; the late start is stopped.
    source = SlowStartSource(delay=0.5)
    with source, CaptureManager(source, FrameBus()) as manager:
        with pytest.raises(TimeoutError):
            manager.start_video(EncoderSettings(), io.BytesIO(), timeout=0.1)
        _wait_until(lambda: source.threads.count("iriskey-capture") >= 2)
        assert source.encoders_running == 0


class StallAfterSource(CapableSource):
    """Delivers frames, then none (a stalled camera)."""

    def __init__(self, frames: int) -> None:
        super().__init__()
        self.left = frames

    def read(self, timeout: float | None = None) -> Frame:
        if self.left <= 0:
            time.sleep(timeout or 0.1)
            raise TimeoutError("no frame")
        self.left -= 1
        return super().read(timeout)


def test_many_short_calls_never_hide_a_stall() -> None:
    # ISSUE-027: every served call used to restart the stall timer.
    source = StallAfterSource(frames=5)
    with source:
        manager = CaptureManager(source, FrameBus(), stall_timeout=0.5)
        manager.start()
        deadline = time.monotonic() + 5
        while manager.running and time.monotonic() < deadline:
            with contextlib.suppress(Exception):
                manager.call(lambda: None, timeout=1.0)
            time.sleep(0.05)
        assert not manager.running, "the stall was hidden by the calls"
        assert "stalled" in str(manager.error)
        manager.stop()
