"""Bounded timing collector (P2-T1, iriskey.bench.collector). Evidence: synthetic."""

from __future__ import annotations

import numpy as np
import pytest

from iriskey.bench.collector import TimingCollector
from iriskey.core.frame import Frame

PIXELS = np.zeros((2, 2), dtype=np.uint8)


def _frame(i: int, ts: int, **meta: float) -> Frame:
    return Frame(index=i, sensor_ts_ns=ts, pixels=PIXELS, metadata=meta)


def test_frames_before_arm_and_after_disarm_are_ignored() -> None:
    c = TimingCollector(10, clock=lambda: 0)
    c(_frame(0, 100))
    c.arm()
    c(_frame(1, 200))
    c.disarm()
    c(_frame(2, 300))
    assert c.stamps().tolist() == [200]


def test_warmup_counts_from_the_first_armed_frame() -> None:
    c = TimingCollector(10, warmup_ns=100, clock=lambda: 0)
    c(_frame(0, 0))  # not armed: does not start the warm-up
    c.arm()
    for i, ts in enumerate([1000, 1050, 1099, 1100, 1200]):
        c(_frame(i, ts))
    assert c.stamps().tolist() == [1100, 1200]


def test_delays_durations_and_controls() -> None:
    c = TimingCollector(10, clock=lambda: 5_000)
    c.arm()
    c(_frame(0, 1_000, FrameDuration=8324, ExposureTime=3996, AnalogueGain=2.0))
    c(_frame(1, 2_000, LensPosition=8.0))
    assert c.delays().tolist() == [4_000, 3_000]
    assert c.durations_us().tolist() == [8324.0]
    # Controls come from the first collected frame only.
    assert c.controls == {"ExposureTime": 3996.0, "AnalogueGain": 2.0}


def test_capacity_is_fixed_and_overflow_is_counted() -> None:
    c = TimingCollector(3, clock=lambda: 0)
    c.arm()
    for i in range(5):
        c(_frame(i, 10 * (i + 1)))
    assert c.count == 3
    assert c.overflow == 2
    assert c.stamps().tolist() == [10, 20, 30]


def test_results_are_copies() -> None:
    c = TimingCollector(3, clock=lambda: 0)
    c.arm()
    c(_frame(0, 10))
    out = c.stamps()
    out[0] = 99
    assert c.stamps().tolist() == [10]


@pytest.mark.parametrize("capacity", [0, 1, True, 2.5])
def test_capacity_is_validated(capacity: object) -> None:
    with pytest.raises(ValueError, match="capacity"):
        TimingCollector(capacity)  # type: ignore[arg-type]


def test_negative_warmup_is_refused() -> None:
    with pytest.raises(ValueError, match="warmup"):
        TimingCollector(10, warmup_ns=-1)
