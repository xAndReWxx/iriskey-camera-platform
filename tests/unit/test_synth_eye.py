"""P5-T1: the synthetic eye generator: seeded, parametric, with ground truth.

Evidence: synthetic.
"""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402


def test_same_seed_same_image_other_seed_other_noise() -> None:
    a, _ = make_eye(EyeParams(seed=1))
    b, _ = make_eye(EyeParams(seed=1))
    c, _ = make_eye(EyeParams(seed=2))
    assert np.array_equal(a, b)
    assert not np.array_equal(a, c)


def test_image_is_a_y_plane_of_the_requested_size() -> None:
    img, _ = make_eye(EyeParams(width=640, height=480, pupil_center=(320, 240)))
    assert img.dtype == np.uint8 and img.shape == (480, 640)


def test_ground_truth_matches_the_drawing() -> None:
    p = EyeParams(pupil_center=(700.25, 410.75), pupil_axes=(60.0, 50.0), pupil_angle=30.0)
    img, truth = make_eye(p)
    assert truth.pupil_center == (700.25, 410.75)
    assert truth.pupil_axes == (60.0, 50.0) and truth.pupil_angle == 30.0
    assert truth.iris_center == truth.pupil_center
    assert img[410, 700] < 60  # dark pupil
    assert 60 < img[410, 700 + 65] < 140  # iris ring (iris radius 83)
    assert truth.pupil_visible == pytest.approx(1.0)
    assert not truth.blink


def test_glints_are_bright() -> None:
    p = EyeParams(glints=((10.0, -8.0, 4.0),), noise_sigma=0.0)
    img, truth = make_eye(p)
    x, y = truth.glints[0][:2]
    assert img[round(y), round(x)] > 220


def test_an_upper_lid_hides_part_of_the_pupil() -> None:
    _, open_eye = make_eye(EyeParams())
    _, half = make_eye(EyeParams(upper_lid=0.0))  # lid edge through the pupil centre
    _, closed = make_eye(EyeParams(upper_lid=60.0))  # lid below the pupil
    assert open_eye.pupil_visible == pytest.approx(1.0)
    assert 0.3 < half.pupil_visible < 0.7
    assert closed.pupil_visible == 0.0 and closed.blink


@pytest.mark.parametrize(
    "kwargs",
    [
        {"pupil_axes": (0.0, 10.0)},
        {"pupil_axes": (200.0, 200.0)},  # larger than the iris
        {"width": 10},
        {"noise_sigma": -1.0},
    ],
)
def test_impossible_parameters_are_refused(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        make_eye(EyeParams(**kwargs))
