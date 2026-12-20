"""P5-T2: PupilDetector on synthetic eyes (P5-T1 generator).

Evidence: synthetic. The error limits here are an **upper bound** on what the detector
can do (clean drawn eyes), not real performance (plan P5-T2).
"""

from __future__ import annotations

import math

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from iriskey.modules.eye.detector import PupilDetector  # noqa: E402

DET = PupilDetector()


def _err(p: EyeParams) -> tuple[float, float, object]:
    img, truth = make_eye(p)
    r = DET.detect(img)
    assert r is not None, p
    centre = math.hypot(r.cx - truth.pupil_center[0], r.cy - truth.pupil_center[1])
    diameter = abs(r.diameter - sum(truth.pupil_axes) / 2)
    return centre, diameter, r


def test_clean_eye_sub_pixel() -> None:
    centre, diameter, r = _err(EyeParams(pupil_center=(768.3, 431.6), glints=()))
    assert centre < 0.3 and diameter < 0.5
    assert r.coverage > 0.95


@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("position", [(400.4, 300.7), (1100.2, 520.9), (768.0, 432.0)])
def test_any_position_with_glint_and_noise(position: tuple[float, float], seed: int) -> None:
    centre, diameter, _ = _err(EyeParams(pupil_center=position, seed=seed, noise_sigma=3.0))
    assert centre < 0.5 and diameter < 0.8


@pytest.mark.parametrize("d", [20.0, 40.0, 80.0, 120.0])
def test_pupil_sizes(d: float) -> None:
    centre, diameter, _ = _err(EyeParams(pupil_axes=(d, d)))
    assert centre < 0.5 and diameter < 1.0


def test_an_oval_pupil_gives_axes_and_angle() -> None:
    p = EyeParams(pupil_axes=(64.0, 48.0), pupil_angle=35.0)
    centre, _, r = _err(p)
    assert centre < 0.5
    assert r.major == pytest.approx(64.0, abs=1.0) and r.minor == pytest.approx(48.0, abs=1.0)
    assert r.angle == pytest.approx(35.0, abs=3.0)


def test_a_glint_on_the_pupil_edge_is_ignored() -> None:
    centre, diameter, r = _err(EyeParams(glints=((26.0, 0.0, 5.0),)))
    assert centre < 0.6 and diameter < 1.0
    assert r.coverage < 1.0  # some rays were rejected


def test_blur_and_strong_noise() -> None:
    centre, diameter, _ = _err(EyeParams(blur_sigma=2.0, noise_sigma=6.0))
    assert centre < 0.8 and diameter < 1.5


def test_an_upper_lid_over_a_quarter_of_the_pupil() -> None:
    p = EyeParams(upper_lid=-14.0)  # pupil radius 28: the top quarter is hidden
    centre, diameter, r = _err(p)
    assert centre < 1.5 and diameter < 2.0
    assert r.coverage < 0.95  # lid rays rejected and reported


def test_low_contrast_dark_iris() -> None:
    centre, diameter, _ = _err(EyeParams(iris_level=45.0, pupil_level=18.0, iris_texture=4.0))
    assert centre < 1.0 and diameter < 1.5


@pytest.mark.parametrize(
    "params",
    [
        EyeParams(upper_lid=60.0),  # closed eye
        EyeParams(pupil_center=(-500.0, -500.0), iris_center=(-500.0, -500.0)),  # no eye
    ],
)
def test_no_pupil_gives_none(params: EyeParams) -> None:
    img, _ = make_eye(params)
    assert DET.detect(img) is None


def test_a_flat_frame_gives_none() -> None:
    assert DET.detect(np.full((864, 1536), 120, np.uint8)) is None


def test_refuses_non_y_frames() -> None:
    with pytest.raises(ValueError):
        DET.detect(np.zeros((10, 10, 3), np.uint8))
