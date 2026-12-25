"""P5-T3 (tracker, mm scale, blink/occlusion flags) and P5-T4 (iris quality).

Evidence: synthetic (P5-T1 eyes; a pupil-size curve with a blink, played frame by
frame). The mm scale here is the **calculated** one (no printed target, D19).
"""

from __future__ import annotations

import math

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from iriskey.modules.eye.calibration import Scale, scale_for  # noqa: E402
from iriskey.modules.eye.detector import PupilDetector  # noqa: E402
from iriskey.modules.eye.quality import IrisQuality  # noqa: E402
from iriskey.modules.eye.tracker import PupilTracker  # noqa: E402

# --- calibration --------------------------------------------------------------------


def test_calculated_scale_matches_the_p2t3_report() -> None:
    s = scale_for(width=1536, distance_mm=125.0)
    assert s.source == "calculated"
    assert s.px_per_mm == pytest.approx(14.19, abs=0.05)  # docs/reports/p2-t3.md
    assert scale_for(width=2304, distance_mm=125.0).px_per_mm == pytest.approx(14.19, abs=0.05)
    assert scale_for(width=4608, distance_mm=125.0).px_per_mm == pytest.approx(28.38, abs=0.1)


def test_a_configured_scale_wins_and_says_so() -> None:
    s = scale_for(width=1536, distance_mm=125.0, px_per_mm=15.0)
    assert s == Scale(15.0, "configured")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"width": 1000, "distance_mm": 125.0},  # unknown mode width
        {"width": 1536, "distance_mm": 10.0},
        {"width": 1536, "distance_mm": 125.0, "px_per_mm": -1.0},
    ],
)
def test_bad_scales_are_refused(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        scale_for(**kwargs)


# --- tracker ------------------------------------------------------------------------

FPS = 60.0
SCALE = Scale(14.0, "configured")


def _curve(n: int) -> list[float]:
    """Pupil diameter (px): steady, then a constriction and recovery (PLR-like)."""
    out = []
    for i in range(n):
        dip = 18.0 * math.exp(-(((i - 40) / 12.0) ** 2))
        out.append(60.0 - dip)
    return out


def test_tracker_follows_the_diameter_curve_in_mm_and_flags_a_blink() -> None:
    tracker = PupilTracker(PupilDetector(), SCALE, fps=FPS)
    curve = _curve(90)
    blink = range(60, 66)  # 6 frames = 100 ms with the lid down
    results = []
    for i, d in enumerate(curve):
        lid = 60.0 if i in blink else None
        img, _ = make_eye(EyeParams(pupil_axes=(d, d), upper_lid=lid, seed=i))
        results.append(tracker.update(i, i * 16_666_667, img))
    for i, (r, d) in enumerate(zip(results, curve, strict=True)):
        if i in blink:
            assert not r.found and "blink" in r.flags
            continue
        assert r.found, i
        assert r.diameter_mm == pytest.approx(d / 14.0, abs=0.08), i
    blinks = tracker.take_blinks()
    assert len(blinks) == 1
    assert blinks[0].duration_ms == pytest.approx(100.0, abs=20.0)
    assert tracker.take_blinks() == []


def test_a_long_loss_is_lost_not_a_blink() -> None:
    tracker = PupilTracker(PupilDetector(), SCALE, fps=FPS, max_blink_ms=200.0)
    open_eye, _ = make_eye(EyeParams())
    closed, _ = make_eye(EyeParams(upper_lid=60.0))
    tracker.update(0, 0, open_eye)
    flags = [tracker.update(i, i * 16_666_667, closed).flags for i in range(1, 30)]
    assert "blink" in flags[0]
    assert "lost" in flags[-1]
    tracker.update(30, 30 * 16_666_667, open_eye)
    assert tracker.take_blinks() == []  # 29 frames = 483 ms: too long for a blink


def test_partial_lid_is_flagged_occluded() -> None:
    tracker = PupilTracker(PupilDetector(), SCALE, fps=FPS)
    img, _ = make_eye(EyeParams(upper_lid=-14.0))
    r = tracker.update(0, 0, img)
    assert r.found and "occluded" in r.flags


def test_tracking_window_follows_a_moving_pupil() -> None:
    tracker = PupilTracker(PupilDetector(), SCALE, fps=FPS)
    for i in range(10):
        x = 600.0 + 8.0 * i  # 8 px per frame
        img, truth = make_eye(EyeParams(pupil_center=(x, 430.0), seed=i))
        r = tracker.update(i, i, img)
        assert r.found and abs(r.cx - x) < 0.5
    assert tracker.window_hits >= 8  # most frames found in the window, not a full search


# --- quality ------------------------------------------------------------------------


def _quality(p: EyeParams):
    img, _ = make_eye(p)
    pupil = PupilDetector().detect(img)
    return IrisQuality().assess(img, pupil)


def test_a_good_eye_passes_with_its_numbers() -> None:
    q = _quality(EyeParams())
    assert q.passed, q.reasons
    assert q.iris_px == pytest.approx(166.0, abs=4.0)
    assert q.occlusion < 0.1
    assert 0.2 < q.pupil_iris_ratio < 0.5


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        (EyeParams(iris_diameter=100.0, pupil_axes=(36.0, 36.0)), "iris_small"),
        (EyeParams(blur_sigma=3.5), "blur"),
        (EyeParams(upper_lid=-40.0, lower_lid=35.0), "occluded"),
        (EyeParams(pupil_axes=(130.0, 130.0)), "pupil_ratio"),
        (EyeParams(pupil_level=60.0), "weak_pupil"),  # 30 of 90 levels darker: a shadow (ISSUE-107)
        (EyeParams(glints=((30.0, 20.0, 9.0), (-35.0, 15.0, 9.0), (0.0, 45.0, 9.0))), "glints"),
    ],
)
def test_failures_name_their_reason(params: EyeParams, reason: str) -> None:
    q = _quality(params)
    assert not q.passed
    assert reason in q.reasons


def test_a_dark_picture_of_a_real_pupil_is_not_a_weak_pupil() -> None:
    """The limit is a share of the iris level, so the exposure does not matter (A40)."""
    dark = _quality(
        EyeParams(pupil_level=18.0, iris_level=40.0, sclera_level=90.0, skin_level=70.0)
    )
    assert "weak_pupil" not in dark.reasons  # only 22 grey levels, but 0.55 of the iris level
    same_step = _quality(EyeParams(pupil_level=68.0))
    assert "weak_pupil" in same_step.reasons  # 22 grey levels too, but 0.24


def test_no_pupil_fails_with_no_pupil() -> None:
    q = IrisQuality().assess(np.full((864, 1536), 120, np.uint8), None)
    assert not q.passed and q.reasons == ("no_pupil",)


def test_after_a_loss_the_old_window_is_forgotten() -> None:
    """ISSUE-049: a stale window cost three searches per frame while the eye was away."""
    tracker = PupilTracker(PupilDetector(), SCALE, fps=FPS, max_blink_ms=100.0)
    open_eye, _ = make_eye(EyeParams())
    empty = np.full((864, 1536), 150, np.uint8)
    tracker.update(0, 0, open_eye)
    for i in range(1, 20):
        tracker.update(i, i * 16_666_667, empty)
    searches = tracker.full_searches
    tracker.update(20, 20 * 16_666_667, empty)
    assert tracker.full_searches == searches + 1  # one search, no window/hint first
    assert tracker._last is None


def test_a_blink_searches_the_whole_frame_only_every_nth_missed_frame() -> None:
    """Sprint 7 follow-up: on the real eye every missed frame searched everything and
    took ~35-60 ms on the Pi. During a short miss run the full search is rationed."""
    tracker = PupilTracker(PupilDetector(), SCALE, fps=FPS, max_blink_ms=500.0, full_search_every=4)
    open_eye, _ = make_eye(EyeParams())
    closed, _ = make_eye(EyeParams(upper_lid=60.0))
    tracker.update(0, 0, open_eye)
    before = tracker.full_searches
    for i in range(1, 9):  # 8 missed frames (133 ms: a blink)
        r = tracker.update(i, i * 16_666_667, closed)
        assert "blink" in r.flags
    assert tracker.full_searches - before == 2  # misses 1 and 5 (every 4th)
    r = tracker.update(9, 9 * 16_666_667, open_eye)
    assert r.found and len(tracker.take_blinks()) == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"full_search_every": 0},
        {"window_candidates": 0},
        {"window_candidates": -2},
        {"window_candidates": True},
    ],
)
def test_tracker_search_parameters_are_validated(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        PupilTracker(PupilDetector(), SCALE, fps=FPS, **kwargs)
