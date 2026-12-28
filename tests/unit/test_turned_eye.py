"""A look far to the side, with lids and lashes over the pupil (S18-T6, ISSUE-115). Evidence:
synthetic (``fixtures/turned_eye.py``)."""

from __future__ import annotations

import math
from collections.abc import Callable
from functools import lru_cache

import numpy as np
import pytest

from fixtures.hard_scene import hard_scene
from fixtures.turned_eye import PX_PER_MM, Face
from iriskey.app.attempt import place_of
from iriskey.core.eyes import LEFT, NONE, RIGHT
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import scale_for
from iriskey.vision.gaze import WATCH_S, GazeWatch

HZ = 10
FACES = [(kind, seed) for kind in ("visible", "infrared") for seed in (0, 1, 2, 5)]
_picture = lru_cache(maxsize=64)(lambda kind, seed, degrees: Face(seed, kind).picture(degrees))


def _visit(
    kind: str,
    seed: int,
    degrees: Callable[[float], int],
    head_mm: Callable[[float], float] = lambda t: 0.0,
    turned: bool = True,
) -> str:
    """The answer for a person who looks into the camera for 1 s and is then watched."""
    scale, watch = scale_for(1536, 125.0), GazeWatch(PX_PER_MM)
    before = make_tracker(make_detector({}), scale, HZ, 500.0)
    tracker = make_tracker(make_detector({}, turned=turned), scale, HZ, 500.0)
    noise = np.random.default_rng(seed)
    for i in range(-HZ, round(WATCH_S * HZ) + 1):
        t, ts = i / HZ, (i + 50) * 10**9 // HZ
        img = np.roll(
            _picture(kind, seed, degrees(t))[0], round(head_mm(t) * PX_PER_MM), axis=1
        ).astype(np.float32)
        img += noise.normal(0, 1.5, img.shape).astype(np.float32)
        frame = np.clip(np.rint(img), 0, 255).astype(np.uint8)
        eye = before if t < 0 else tracker
        eye.update(i, ts, frame)
        (watch.before if t < 0 else watch.add)(ts, place_of(eye.last_pupil))
    assert watch.done
    return watch.result()


def _looks(degrees: int, turned: bool = True) -> list[str]:
    return [_visit(k, s, lambda t: degrees if t > 1.3 else 0, turned=turned) for k, s in FACES]


def test_a_look_far_to_the_side_is_seen_after_the_time_to_react() -> None:
    """One may be missed: a lash can lie right along the edge of a narrow pupil."""
    for degrees, side in ((50, RIGHT), (-45, LEFT)):
        looks = _looks(degrees)
        assert set(looks) <= {side, NONE} and looks.count(side) >= len(FACES) - 1


@pytest.mark.parametrize(("kind", "seed"), FACES)
def test_a_head_that_moves_is_no_look(kind: str, seed: int) -> None:
    assert _visit(kind, seed, lambda t: 0) == NONE
    assert _visit(kind, seed, lambda t: 0, lambda t: -8 * min(1.0, max(0.0, t - 0.3))) == NONE
    assert _visit(kind, seed, lambda t: 0, lambda t: -4.0 if t > 0.3 else 0.0) == NONE


def test_without_the_mode_for_turned_eyes_looks_were_missed() -> None:
    """The fault itself, so that nobody takes the mode away again without noticing."""
    assert _looks(50, turned=False).count(RIGHT) <= len(FACES) - 3


def test_a_lash_on_a_straight_eye_makes_no_narrow_pupil() -> None:
    """``hard_scene`` 0 to 39: here a free ellipse is pulled long by the lashes now and then."""
    detector = make_detector({}, turned=True)
    places = [place_of(detector.detect(hard_scene("visible", seed)[0])) for seed in range(40)]
    shapes = [p.width_to_height for p in places if p is not None]
    assert len(shapes) >= 32 and min(shapes) > 0.88


def test_the_mode_finds_a_flat_pupil_and_changes_nothing_for_a_round_one() -> None:
    usual, sideways = make_detector({}), make_detector({}, turned=True)
    found = {"usual": 0, "sideways": 0}
    for seed in range(8):
        img, truth = _picture("infrared", seed, 50)
        for name, detector in (("usual", usual), ("sideways", sideways)):
            p = detector.detect(img)
            if p is not None and math.hypot(p.cx - truth.cx, p.cy - truth.cy) < 0.2 * truth.major:
                found[name] += abs(p.major / truth.major - 1) < 0.2 and p.minor < 0.85 * p.major
        straight = _picture("infrared", seed, 0)[0]
        a, b = usual.detect(straight), sideways.detect(straight)
        assert a is not None and a == b
    assert found["sideways"] >= 7 and found["usual"] < found["sideways"]
