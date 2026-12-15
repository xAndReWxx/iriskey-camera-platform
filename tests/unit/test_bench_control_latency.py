"""Control-latency analysis (P2-T2, iriskey.bench.control_latency). Evidence: synthetic."""

from __future__ import annotations

import numpy as np
import pytest

from iriskey.bench.control_latency import (
    ControlCollector,
    StepResult,
    analyse_step,
    frame_levels,
    summarise_delays,
)
from iriskey.core.frame import Frame

PERIOD = 16_666_667  # 60 fps


def _frame(i: int, level: int, exposure: int = 4000, sharp: bool = False) -> Frame:
    pixels = np.full((40, 64), level, dtype=np.uint8)
    if sharp:  # coarse structure (8-pixel columns), like printed text through a lens
        pixels[:, (np.arange(64) // 8) % 2 == 0] = min(255, level + 40)
    meta = {"ExposureTime": exposure, "AnalogueGain": 2.0, "LensPosition": 8.0}
    return Frame(index=i, sensor_ts_ns=1_000_000_000 + i * PERIOD, pixels=pixels, metadata=meta)


def test_frame_levels_brightness_and_sharpness() -> None:
    flat = frame_levels(_frame(0, 100).pixels)
    sharp = frame_levels(_frame(0, 100, sharp=True).pixels)
    assert flat[0] == pytest.approx(100.0)
    assert flat[1] == pytest.approx(0.0)
    assert sharp[1] > 10


def test_sharpness_ignores_sensor_noise_but_sees_edges() -> None:
    """At gain 8 pixel noise (sigma ~2) swamped the old neighbour-difference measure
    (~1.9 whatever the focus, P2-T2 physical camera); real edges must still count."""
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 2.0, (864, 1536))
    flat = np.clip(60 + noise, 0, 255).astype(np.uint8)
    blocks = np.where((np.arange(1536) // 16) % 2 == 0, 40, 90)[None, :]
    edges = np.clip(blocks + noise, 0, 255).astype(np.uint8)
    assert frame_levels(flat)[1] < 1.5  # the old pixel-difference measure gave ~2.3
    assert frame_levels(edges)[1] > 3 * frame_levels(flat)[1] + 2


def _collect(frames: list[Frame], capacity: int = 100) -> ControlCollector:
    c = ControlCollector(capacity)
    for f in frames:
        c(f)
    return c


def test_collector_keeps_numbers_only_and_is_bounded() -> None:
    c = _collect([_frame(i, 50) for i in range(5)], capacity=3)
    rec = c.records()
    assert rec["index"].tolist() == [0, 1, 2]
    assert c.overflow == 2
    assert set(rec) == {
        "index",
        "ts",
        "ExposureTime",
        "AnalogueGain",
        "LensPosition",
        "mean",
        "sharp",
    }
    assert not any(isinstance(v, np.ndarray) and v.ndim > 1 for v in rec.values())


def test_metadata_and_image_delay_of_an_exposure_step() -> None:
    # Change requested after frame 9; metadata shows it at frame 11 (2 frames),
    # brightness at frame 12 (3 frames): the metadata runs one frame ahead.
    frames = []
    for i in range(30):
        exposure = 2000 if i >= 11 else 4000
        level = 50 if i >= 12 else 100
        frames.append(_frame(i, level, exposure))
    rec = _collect(frames).records()
    step = analyse_step(
        rec,
        after_index=9,
        after_ts=frames[9].sensor_ts_ns,
        key="ExposureTime",
        value=2000,
        end_index=29,
        period_ns=PERIOD,
        image="mean",
    )
    assert isinstance(step, StepResult)
    assert step.metadata_frames == 2
    assert step.image_frames == 3


def test_an_image_change_too_small_is_not_measurable() -> None:
    frames = [_frame(i, 100 if i < 12 else 101, 4000 if i < 11 else 2000) for i in range(30)]
    rec = _collect(frames).records()
    step = analyse_step(
        rec,
        after_index=9,
        after_ts=frames[9].sensor_ts_ns,
        key="ExposureTime",
        value=2000,
        end_index=29,
        period_ns=PERIOD,
        image="mean",
    )
    assert step.metadata_frames == 2
    assert step.image_frames is None


def test_a_change_that_never_shows_is_none() -> None:
    frames = [_frame(i, 100) for i in range(20)]
    rec = _collect(frames).records()
    step = analyse_step(
        rec,
        after_index=5,
        after_ts=frames[5].sensor_ts_ns,
        key="ExposureTime",
        value=2000,
        end_index=19,
        period_ns=PERIOD,
        image=None,
    )
    assert step.metadata_frames is None
    assert step.image_frames is None


def test_delay_counts_sensor_frames_across_a_drop() -> None:
    frames = [_frame(i, 100, 4000 if i < 12 else 2000) for i in range(20)]
    del frames[11]  # frame 11 dropped: the change shows on the 3rd sensor frame
    rec = _collect(frames).records()
    step = analyse_step(
        rec,
        after_index=9,
        after_ts=frames[9].sensor_ts_ns,
        key="ExposureTime",
        value=2000,
        end_index=19,
        period_ns=PERIOD,
        image=None,
    )
    assert step.metadata_frames == 3


def test_summarise_delays() -> None:
    s = summarise_delays([2, 2, 3, None, 2])
    assert s == {
        "steps": 5,
        "measured": 4,
        "min": 2,
        "max": 3,
        "p50": 2.0,
        "counts": {"2": 3, "3": 1},
    }
    assert summarise_delays([None])["measured"] == 0
