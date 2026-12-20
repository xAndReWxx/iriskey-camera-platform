"""G1 workloads W2 (preprocess) and W3 (pupil + ellipse fit), and the timing tap.

Evidence: synthetic (a drawn eye with a known pupil centre and diameter).
"""

from __future__ import annotations

import numpy as np
import pytest

from iriskey.bench.collector import TimingCollector
from iriskey.core.frame import Frame

cv2 = pytest.importorskip("cv2")

from iriskey.bench import workloads as wl  # noqa: E402 - after the cv2 check

H, W = 864, 1536  # eye-60 / eye-120


def _eye(cx: float = 790.0, cy: float = 420.0, pupil_r: float = 28.0, seed: int = 1) -> np.ndarray:
    """Skin 150, iris disc 90 (r 83 px, ~166 px iris), dark pupil 25, sensor noise."""
    img = np.full((H, W), 150, np.uint8)
    cv2.circle(img, (round(cx), round(cy)), 83, 90, -1, lineType=cv2.LINE_AA)
    # sub-pixel pupil: draw with 4 fractional bits
    cv2.circle(img, (round(cx * 16), round(cy * 16)), round(pupil_r * 16), 25, -1, cv2.LINE_AA, 4)
    cv2.circle(img, (round(cx) + 12, round(cy) - 10), 4, 250, -1)  # a glint
    rng = np.random.default_rng(seed)
    return np.clip(img + rng.normal(0, 3, img.shape), 0, 255).astype(np.uint8)


def test_preprocess_crops_the_centre_and_keeps_uint8() -> None:
    pre = wl.Preprocess()
    out = pre(_eye())
    assert out.dtype == np.uint8
    assert out.shape == (wl.ROI_SIZE[1], wl.ROI_SIZE[0])
    assert pre.offset == ((W - wl.ROI_SIZE[0]) // 2, (H - wl.ROI_SIZE[1]) // 2)


def test_preprocess_refuses_a_frame_smaller_than_the_roi() -> None:
    with pytest.raises(ValueError):
        wl.Preprocess()(np.zeros((100, 100), np.uint8))


@pytest.mark.parametrize(("cx", "cy", "r"), [(790.0, 420.0, 28.0), (700.3, 470.6, 18.5)])
def test_pupil_centre_and_diameter_are_found(cx: float, cy: float, r: float) -> None:
    w3 = wl.make_workload("w3")
    pupil = w3(_eye(cx, cy, r))
    assert pupil is not None
    assert pupil.cx == pytest.approx(cx, abs=1.0)
    assert pupil.cy == pytest.approx(cy, abs=1.0)
    assert pupil.diameter == pytest.approx(2 * r, abs=2.0)


def test_no_pupil_in_a_flat_frame() -> None:
    w3 = wl.make_workload("w3")
    flat = np.full((H, W), 120, np.uint8)
    assert w3(flat) is None


def test_workload_names() -> None:
    assert wl.make_workload("w1")(_eye()) is None  # capture only: nothing to do
    assert isinstance(wl.make_workload("w2")(_eye()), np.ndarray)
    with pytest.raises(ValueError):
        wl.make_workload("w4")


def _frame(i: int, ts: int) -> Frame:
    return Frame(i, ts, _eye(seed=i), {})


def test_tap_times_the_workload_after_the_collector() -> None:
    clock_ns = [0]

    def clock() -> int:
        clock_ns[0] += 2_000_000  # every call 2 ms later
        return clock_ns[0]

    collector = TimingCollector(10, clock=clock)
    tap = wl.WorkloadTap(collector, wl.make_workload("w3"), capacity=10, clock=clock)
    tap(_frame(0, 0))  # not armed: ignored
    collector.arm()
    for i in range(1, 4):
        tap(_frame(i, i * 1_000_000))  # sensor time behind the fake clock
    assert collector.count == 3
    s = tap.summary()
    assert s["frames"] == 3
    assert s["pupil_found_pct"] == 100.0
    assert s["processing_ms"]["p50"] == pytest.approx(2.0)  # one clock step around the work
    assert s["end_latency_ms"]["max"] > 0
    assert tap.overflow == 0


def test_tap_is_bounded() -> None:
    collector = TimingCollector(100)
    collector.arm()
    tap = wl.WorkloadTap(collector, wl.make_workload("w1"), capacity=2)
    for i in range(5):
        tap(_frame(i, i * 1_000_000))
    assert tap.summary()["frames"] == 2
    assert tap.overflow == 3


def test_a_workload_error_is_counted_not_raised() -> None:
    def boom(_: np.ndarray) -> None:
        raise RuntimeError("x")

    collector = TimingCollector(10)
    collector.arm()
    tap = wl.WorkloadTap(collector, boom, capacity=10)
    tap(_frame(0, 1))
    assert tap.errors == 1
