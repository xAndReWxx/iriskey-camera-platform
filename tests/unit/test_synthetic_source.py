"""Unit tests for the CameraSource port and SyntheticSource (P1-T1). Evidence type: synthetic."""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from iriskey.camera.source import (
    CameraSource,
    EndOfStream,
    SourceError,
    SourceFailedError,
    SourceInfo,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.camera.synthetic_source import SyntheticSource


def _read(source: CameraSource, n: int) -> list:
    return [source.read() for _ in range(n)]


def test_is_a_camera_source_with_info() -> None:
    source = SyntheticSource(width=64, height=32, fps=120.0)
    assert isinstance(source, CameraSource)
    assert source.info == SourceInfo(name="synthetic", width=64, height=32, fps=120.0)


def test_frames_have_requested_size_and_type() -> None:
    with SyntheticSource(width=64, height=32) as source:
        frame = source.read()
    assert frame.pixels.shape == (32, 64)
    assert frame.pixels.dtype == np.uint8


def test_index_and_timestamps_strictly_increase() -> None:
    with SyntheticSource(width=16, height=8, fps=120.0) as source:
        frames = _read(source, 50)
    assert [f.index for f in frames] == list(range(50))
    stamps = [f.sensor_ts_ns for f in frames]
    assert all(b > a for a, b in zip(stamps, stamps[1:], strict=False))


def test_timestamps_are_exact_without_drift_at_120_fps() -> None:
    with SyntheticSource(width=8, height=8, fps=120.0, start_ts_ns=5) as source:
        frames = _read(source, 1001)
    # Exact integer maths: frame n at start + floor(n * 1e9 / 120).
    assert frames[1000].sensor_ts_ns == 5 + 1000 * 10**9 // 120
    assert frames[999].sensor_ts_ns == 5 + 999 * 10**9 // 120


def test_fractional_fps_is_exact() -> None:
    with SyntheticSource(width=8, height=8, fps=56.03) as source:
        frames = _read(source, 5604)
    assert frames[5603].sensor_ts_ns == 5603 * 10**9 * 100 // 5603


def test_timestamp_is_in_metadata() -> None:
    with SyntheticSource(width=8, height=8) as source:
        frame = source.read()
    assert frame.metadata["SensorTimestamp"] == frame.sensor_ts_ns
    assert frame.metadata["Synthetic"] is True


def test_same_seed_gives_identical_frames_and_different_seed_does_not() -> None:
    def grab(seed: int) -> list[np.ndarray]:
        with SyntheticSource(width=32, height=16, seed=seed) as source:
            return [f.pixels for f in _read(source, 3)]

    a, b, c = grab(7), grab(7), grab(8)
    assert all(np.array_equal(x, y) for x, y in zip(a, b, strict=True))
    assert not np.array_equal(a[0], c[0])


def test_consecutive_frames_differ() -> None:
    with SyntheticSource(width=32, height=16) as source:
        first, second = _read(source, 2)
    assert not np.array_equal(first.pixels, second.pixels)


def test_dropped_frames_show_as_timestamp_gaps() -> None:
    with SyntheticSource(width=8, height=8, fps=100.0, drop_every=4) as source:
        frames = _read(source, 6)
    period = 10_000_000
    gaps = [b.sensor_ts_ns - a.sensor_ts_ns for a, b in zip(frames, frames[1:], strict=False)]
    # Sensor frames 3, 7, ... are dropped (every 4th), so some gaps are two periods.
    assert gaps == [period, period, 2 * period, period, period]
    assert [f.index for f in frames] == list(range(6))


def test_read_before_start_raises() -> None:
    source = SyntheticSource(width=8, height=8)
    with pytest.raises(SourceNotStartedError):
        source.read()


def test_read_after_stop_raises_and_stop_is_idempotent() -> None:
    source = SyntheticSource(width=8, height=8)
    source.start()
    source.read()
    source.stop()
    source.stop()
    assert not source.is_running
    with pytest.raises(SourceNotStartedError):
        source.read()


def test_start_twice_raises() -> None:
    source = SyntheticSource(width=8, height=8)
    source.start()
    with pytest.raises(RuntimeError, match="already running"):
        source.start()
    source.stop()


def test_context_manager_stops_on_error() -> None:
    source = SyntheticSource(width=8, height=8)
    with pytest.raises(KeyError), source:
        assert source.is_running
        raise KeyError("boom")
    assert not source.is_running


def test_max_frames_ends_stream_and_iteration_stops() -> None:
    with SyntheticSource(width=8, height=8, max_frames=3) as source:
        frames = list(source)
        with pytest.raises(EndOfStream):
            source.read()
    assert [f.index for f in frames] == [0, 1, 2]


def test_realtime_mode_paces_with_injected_clock() -> None:
    now = [1_000]
    sleeps: list[float] = []

    def clock() -> int:
        return now[0]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += round(seconds * 1e9)

    source = SyntheticSource(width=8, height=8, fps=100.0, realtime=True, clock=clock, sleep=sleep)
    with source:
        _read(source, 3)
    # Frame 0 is due immediately; frames 1 and 2 wait one period (10 ms) each.
    assert sleeps == pytest.approx([0.01, 0.01])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"width": 0},
        {"height": -1},
        {"width": 8.0},
        {"fps": 0},
        {"fps": -1.0},
        {"drop_every": 1},
        {"max_frames": -1},
        {"start_ts_ns": -1},
    ],
)
def test_invalid_settings_are_rejected(kwargs: dict) -> None:
    args = {"width": 8, "height": 8}
    args.update(kwargs)
    with pytest.raises(ValueError):
        SyntheticSource(**args)


# --- Contract rules added after the P1-T1 architecture review (ISSUE-014) -----------


def test_exception_hierarchy() -> None:
    for exc in (SourceNotStartedError, SourceStoppedError, SourceFailedError):
        assert issubclass(exc, SourceError)
    assert issubclass(SourceNotStartedError, RuntimeError)
    assert not issubclass(EndOfStream, SourceError)


def test_source_is_single_use() -> None:
    source = SyntheticSource(width=8, height=8)
    source.start()
    source.stop()
    with pytest.raises(SourceError, match="single-use"):
        source.start()


def test_context_manager_returns_the_source_itself() -> None:
    source = SyntheticSource(width=8, height=8)
    with source as entered:
        assert entered is source


def test_stop_from_another_thread_ends_a_blocked_read() -> None:
    source = SyntheticSource(width=8, height=8, fps=0.5, realtime=True)  # 2 s per frame
    source.start()
    source.read()  # frame 0 is due at once
    errors: list[BaseException] = []

    def reader() -> None:
        try:
            source.read()  # would wait ~2 s for frame 1
        except BaseException as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)

    thread = threading.Thread(target=reader)
    started = time.monotonic()
    thread.start()
    time.sleep(0.1)
    source.stop()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert time.monotonic() - started < 1.0
    assert len(errors) == 1 and isinstance(errors[0], SourceStoppedError)


class _FailingStart(SyntheticSource):
    stopped = False

    def start(self) -> None:
        super().start()
        raise SourceFailedError("configure failed")

    def stop(self) -> None:
        type(self).stopped = True
        super().stop()


def test_failed_start_in_context_manager_still_stops() -> None:
    source = _FailingStart(width=8, height=8)
    with pytest.raises(SourceFailedError), source:
        pytest.fail("body must not run")
    assert _FailingStart.stopped
    assert not source.is_running


class _RecordingSource(SyntheticSource):
    def __init__(self) -> None:
        super().__init__(width=8, height=8, fps=120.0, max_frames=2)
        self.timeouts: list[float | None] = []

    def read(self, timeout: float | None = None):  # noqa: ANN201
        self.timeouts.append(timeout)
        return super().read(timeout)


def test_iteration_uses_a_bounded_timeout() -> None:
    source = _RecordingSource()
    with source:
        list(source)
    assert source.timeouts and all(t is not None and t > 0 for t in source.timeouts)


def test_stop_before_start_makes_start_fail() -> None:
    # ISSUE-016: stop() before start() must make the source used.
    source = SyntheticSource(width=8, height=8)
    source.stop()
    with pytest.raises(SourceError, match="single-use"):
        source.start()


def test_realtime_timeout_waits_then_keeps_the_frame() -> None:
    """ISSUE-021: TimeoutError comes after ``timeout``, and the frame is not lost."""
    source = SyntheticSource(width=8, height=8, fps=4.0, realtime=True)  # 250 ms apart
    with source:
        assert source.read().index == 0
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            source.read(timeout=0.05)
        assert time.monotonic() - t0 >= 0.04
        assert source.read(timeout=1).index == 1
