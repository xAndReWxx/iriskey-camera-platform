"""Looks far to the side and up, with lids and lashes over the pupil (S18-T6, ISSUE-115, 116).
Evidence: synthetic (``fixtures/turned_eye.py``)."""

from __future__ import annotations

import math
from collections.abc import Callable
from functools import lru_cache

import cv2
import numpy as np
import pytest

from fixtures.hard_scene import hard_scene
from fixtures.turned_eye import PX_PER_MM, Face, H, W
from iriskey.app.attempt import place_of
from iriskey.core.eyes import BLIND, LEFT, NONE, RIGHT, UP
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import scale_for
from iriskey.vision import gaze
from iriskey.vision.gaze import WATCH_S, GazeWatch

HZ = 10
FACES = [(kind, seed) for kind in ("visible", "infrared") for seed in (0, 1, 2, 5)]
STRAIGHT = (0.0, 0.0, None)  # degrees right, degrees up, share of the pupil under the lid

Eye = tuple[float, float, float | None]


@lru_cache(maxsize=128)
def _picture(kind: str, seed: int, eye: Eye) -> np.ndarray:
    right, up, lid = eye
    return Face(seed, kind).picture(right, up, lid=lid)[0]


def _visit(
    kind: str,
    seed: int,
    eye: Callable[[float], Eye],
    head_mm: Callable[[float], tuple[float, float]] = lambda t: (0.0, 0.0),
    turned: bool = True,
) -> str:
    """The answer for a person who looks into the camera for 1 s and is then watched.
    ``head_mm``: to the right of the person, and up."""
    scale, watch = scale_for(1536, 125.0), GazeWatch(PX_PER_MM)
    before = make_tracker(make_detector({}), scale, HZ, 500.0)
    tracker = make_tracker(make_detector({}, turned=turned), scale, HZ, 500.0)
    rng = np.random.default_rng(seed)
    noise = rng.normal(0, 1.5, (H, W)).astype(np.float32)  # moved around: new for every picture
    for i in range(-HZ, round(WATCH_S * HZ) + 1):
        t, ts = i / HZ, (i + 50) * 10**9 // HZ
        shift = tuple(-round(mm * PX_PER_MM) for mm in head_mm(t))
        img = np.roll(_picture(kind, seed, eye(t)), (shift[1], shift[0]), (0, 1))
        img = img + np.roll(noise, rng.integers(0, H, 2), (0, 1))
        frame = np.clip(np.rint(img), 0, 255).astype(np.uint8)
        search = before if t < 0 else tracker
        search.update(i, ts, frame)
        (watch.before if t < 0 else watch.add)(ts, place_of(search.last_pupil))
    assert watch.done
    return watch.result()


def _looks(right: float, up: float = 0.0, turned: bool = True) -> list[str]:
    def eye(t: float) -> Eye:
        return (right, up, None) if t > 1.3 else STRAIGHT

    return [_visit(kind, seed, eye, turned=turned) for kind, seed in FACES]


@pytest.mark.parametrize(
    ("right", "up", "look", "seen"),
    [(50.0, 0.0, RIGHT, 7), (-45.0, 0.0, LEFT, 7), (0.0, 32.0, UP, 6)],
)
def test_a_real_look_is_seen_after_the_time_to_react(
    right: float, up: float, look: str, seen: int
) -> None:
    """Of 8 faces. Some are missed: a lash can lie right along the edge of a narrow pupil."""
    looks = _looks(right, up)
    assert set(looks) <= {look, NONE, BLIND} and looks.count(look) >= seen


def _with_a_lid(right: float, up: float, lids: tuple[float | None, ...]) -> list[str]:
    """The eye looks into the camera; the head moves (mm, in 1 s), and the lid comes down at once,
    so that the place of the straight eye cannot follow."""

    def head(t: float) -> tuple[float, float]:
        grown = min(1.0, max(0.0, t))
        return right * grown, up * grown

    return [
        _visit(kind, seed, lambda t, lid=lid: (0.0, 0.0, lid if t > 0 else None), head)
        for lid in lids
        for kind, seed in FACES
    ]


def test_a_head_that_moves_is_no_look() -> None:
    assert not {RIGHT, LEFT, UP} & {*_with_a_lid(8, 0, (None,)), *_with_a_lid(0, 5, (None,))}


def test_a_lid_over_the_pupil_is_no_look_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """ISSUE-116: the lid makes the pupil of a straight eye flat, as a look up does. A few may still
    be taken for a look: where skin and iris are equally bright, the lid looks like the edge of the
    pupil (with 20 faces and 4 lids: 2 of 80 visits, and 19 without the check)."""
    lids = (0.15, 0.25)
    assert _with_a_lid(0, 5, lids).count(UP) <= 1
    monkeypatch.setattr(gaze, "FREE_TOP", 0.0)  # the same without the check of the upper edge
    assert _with_a_lid(0, 5, lids).count(UP) >= 3


def test_without_the_mode_for_turned_eyes_looks_were_missed() -> None:
    """The fault itself, so that nobody takes the mode away again without noticing."""
    assert _looks(50, turned=False).count(RIGHT) <= len(FACES) - 3


def test_a_lash_on_a_straight_eye_makes_no_narrow_pupil() -> None:
    """``hard_scene`` 0 to 39: here a free ellipse is pulled long by the lashes now and then."""
    detector = make_detector({}, turned=True)
    places = [place_of(detector.detect(hard_scene("visible", seed)[0])) for seed in range(40)]
    shapes = [p.width / p.height for p in places if p is not None]
    assert len(shapes) >= 32 and min(shapes) > 0.88


def test_the_mode_finds_a_flat_pupil_and_changes_nothing_for_a_round_one() -> None:
    usual, sideways = make_detector({}), make_detector({}, turned=True)
    found = {"usual": 0, "sideways": 0}
    for seed in range(8):
        img, truth = Face(seed, "infrared").picture(50)
        for name, detector in (("usual", usual), ("sideways", sideways)):
            p = detector.detect(img)
            if p is not None and math.hypot(p.cx - truth.cx, p.cy - truth.cy) < 0.2 * truth.height:
                found[name] += abs(p.major / truth.height - 1) < 0.2 and p.minor < 0.85 * p.major
        straight = _picture("infrared", seed, STRAIGHT)
        a, b = usual.detect(straight), sideways.detect(straight)
        assert a is not None and a == b
    assert found["sideways"] >= 7 and found["usual"] < found["sideways"]


def test_a_very_far_look_is_found_also_from_a_greater_distance() -> None:
    """60 degrees, at 11 px per mm: there the iris of a turned eye is smaller than any iris that
    looks into the camera, and the pupil was not accepted (try 19)."""
    detector, found = make_detector({}, turned=True), 0
    for seed in range(8):
        img, truth = Face(seed, "infrared").picture(60)
        p = detector.detect(cv2.resize(img, None, fx=0.8, fy=0.8, interpolation=cv2.INTER_AREA))
        found += p is not None and abs(p.cx - 0.8 * truth.cx) < 0.15 * truth.height
    assert found >= 6


@pytest.mark.parametrize(
    ("seed", "eye"),
    [
        (16, (50.0, 0.0, None)),  # three points of a lash in one line made a circle of 1469 px
        (1, (50.0, 0.0, None)),
        (8, (50.0, 0.0, None)),
        (9, (42.0, 0.0, 0.35)),  # only the lower part of the edge is left: every shape fits it
    ],
)
def test_a_narrow_pupil_wins_the_vote(seed: int, eye: Eye) -> None:
    img, truth = Face(seed, "visible").picture(*eye[:2], lid=eye[2])
    found = make_detector({}, turned=True).detect(img)
    assert found is not None and abs(found.cx - truth.cx) < 3  # under a lid the height is a guess
    assert found.minor / found.major == pytest.approx(truth.width / truth.height, abs=0.1)


def test_the_lid_is_seen_at_the_upper_edge_of_the_pupil() -> None:
    detector = make_detector({}, turned=True)
    free, covered = (
        [
            p.top_coverage
            for seed in range(8)
            if (p := detector.detect(_picture("infrared", seed, eye))) is not None
        ]
        for eye in ((0.0, 32.0, None), (0.0, 0.0, 0.2))
    )
    assert np.median(free) > 0.85 and np.median(covered) < 0.2
