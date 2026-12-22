"""Sprint 14, S14-T2: a pupil needs an iris around it, and finds are judged right or wrong.

Evidence: synthetic (drawn eyes and hard scenes with known truth)."""

from __future__ import annotations

import math

import cv2
import numpy as np
import pytest

from fixtures.hard_scene import KINDS, hard_scene
from fixtures.synth_eye import EyeParams, make_eye
from iriskey.modules.eye.detector import PupilDetector
from iriskey.modules.eye.iris_ring import IrisCheck

DET = PupilDetector()
CHECK = IrisCheck()


def _judge(kind: str, seed: int) -> str:
    """right / wrong / missed, with the limits of ``scripts/pupil_benchmark.py``."""
    img, truth = hard_scene(kind, seed)
    found = DET.detect(img)
    if found is None:
        return "missed"
    if truth is None:
        return "wrong"
    off = math.hypot(found.cx - truth.cx, found.cy - truth.cy) / truth.diameter
    return "right" if off <= 0.10 and abs(found.diameter / truth.diameter - 1) <= 0.15 else "wrong"


@pytest.mark.parametrize(("kind", "at_least"), [("infrared", 9), ("visible", 7), ("no_eye", 0)])
def test_brows_lashes_and_shadows_are_not_taken_for_a_pupil(kind: str, at_least: int) -> None:
    """ISSUE-053. The detector before Sprint 14 was wrong in about half of these scenes."""
    results = [_judge(kind, seed) for seed in range(20_000, 20_010)]
    assert results.count("wrong") == 0, results
    assert results.count("right") >= at_least, results


@pytest.mark.parametrize("seed", [3, 5, 26, 53])
def test_lashes_do_not_stretch_the_pupil(seed: int) -> None:
    """In these scenes lashes pulled the ellipse to 1.2 to 2 times the true size."""
    assert _judge("visible", seed) != "wrong"


def test_the_ring_is_the_iris() -> None:
    p = EyeParams()
    img, truth = make_eye(p)
    ring = CHECK.iris_around(img, *truth.pupil_center, p.pupil_axes[0] / 2)
    assert ring is not None and abs(2 * ring.radius / p.iris_diameter - 1) < 0.1


@pytest.mark.parametrize("lids", [{"upper_lid": -14.0}, {"lower_lid": 20.0}])
def test_one_lid_does_not_hide_the_ring(lids: dict[str, float]) -> None:
    img, truth = make_eye(EyeParams(**lids))
    assert CHECK.iris_around(img, *truth.pupil_center, 28.0) is not None


def test_a_dark_disc_without_an_iris_has_no_ring() -> None:
    img = np.full((864, 1536), 150, np.uint8)
    cv2.circle(img, (700, 400), 30, 10, -1, cv2.LINE_AA)
    img = cv2.GaussianBlur(img, (0, 0), 1.5)
    assert CHECK.iris_around(img, 700.0, 400.0, 30.0) is None
    assert DET.diagnose(img).stage == "no_iris"
    assert PupilDetector(check_iris=False).detect(img) is not None


def test_an_edge_on_one_side_only_is_not_an_iris() -> None:
    img = np.full((864, 1536), 80, np.uint8)
    img[:, 780:] = 180  # brighter on the right side only
    cv2.circle(img, (700, 400), 25, 10, -1, cv2.LINE_AA)
    assert CHECK.iris_around(img, 700.0, 400.0, 25.0) is None


@pytest.mark.parametrize(
    ("cx", "cy", "r"), [(0.0, 0.0, 20.0), (1535.0, 863.0, 70.0), (5.0, 400.0, 6.0), (700, 400, 170)]
)
def test_any_place_in_the_picture_is_safe_to_ask(cx: float, cy: float, r: float) -> None:
    rng = np.random.default_rng(0)
    noise = rng.integers(0, 256, (864, 1536), dtype=np.uint8)
    assert CHECK.iris_around(noise, cx, cy, r) is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -5.0, 9999.0])
def test_a_place_outside_the_picture_is_no_iris(bad: float) -> None:
    img = np.zeros((864, 1536), np.uint8)
    assert CHECK.iris_around(img, bad, 400.0, 20.0) is None
    assert CHECK.iris_around(img, 700.0, bad, 20.0) is None
    if bad != 9999.0:
        assert CHECK.iris_around(img, 700.0, 400.0, bad) is None


def test_the_roi_may_be_smaller_than_the_iris() -> None:
    """The roi says where the pupil is. The iris check must still see the whole iris."""
    img, _ = make_eye(EyeParams())
    found = PupilDetector(roi=(708, 372, 828, 492)).detect(img)
    assert found is not None and abs(found.cx - 768) < 1


def test_a_clean_oval_pupil_is_kept() -> None:
    """An eye that looks to the side: flat, but nearly every ray agrees."""
    img, _ = make_eye(EyeParams(pupil_axes=(64.0, 46.0), pupil_angle=20.0))
    found = DET.detect(img)
    assert found is not None and abs(found.minor / found.major - 46 / 64) < 0.03


def test_the_scenes_are_what_they_say() -> None:
    for kind in KINDS:
        a, truth = hard_scene(kind, 1)
        b, _ = hard_scene(kind, 1)
        assert np.array_equal(a, b) and a.shape == (864, 1536) and a.dtype == np.uint8
        assert (truth is None) == (kind == "no_eye")
        if truth is not None:
            assert truth.covered.any() and not truth.covered.all()
