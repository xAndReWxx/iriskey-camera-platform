"""P5-T2: PupilDetector on synthetic eyes (P5-T1 generator).

Evidence: synthetic. The error limits here are an **upper bound** on what the detector
can do (clean drawn eyes), not real performance (plan P5-T2).
"""

from __future__ import annotations

import math

import cv2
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


def test_a_region_search_gives_the_same_pupil_in_frame_coordinates() -> None:
    img, truth = make_eye(EyeParams(pupil_center=(700.4, 400.6)))
    full = DET.detect(img)
    part = DET.detect(img, region=(600, 300, 820, 520))
    assert full is not None and part is not None
    assert part.cx == pytest.approx(full.cx, abs=0.05)
    assert part.cy == pytest.approx(full.cy, abs=0.05)
    assert DET.detect(img, region=(0, 0, 200, 200)) is None  # no pupil there


@pytest.mark.parametrize(
    ("blur", "low", "high"), [(0.8, 0.4, 1.3), (2.0, 1.6, 2.6), (3.0, 2.5, 3.6)]
)
def test_edge_blur_estimates_the_blur(blur: float, low: float, high: float) -> None:
    img, _ = make_eye(EyeParams(blur_sigma=blur, noise_sigma=1.0, glints=()))
    r = DET.detect(img)
    assert r is not None and low <= r.edge_blur_px <= high


def test_a_hint_from_the_last_frame_gives_the_same_pupil() -> None:
    img, truth = make_eye(EyeParams(pupil_center=(700.4, 400.6)))
    full = DET.detect(img)
    assert full is not None
    hinted = DET.detect(img, hint=(full.cx + 3.0, full.cy - 2.0, full.diameter / 2 + 2.0))
    assert hinted is not None
    assert hinted.cx == pytest.approx(full.cx, abs=0.15)
    assert hinted.cy == pytest.approx(full.cy, abs=0.15)
    assert hinted.diameter == pytest.approx(full.diameter, abs=0.3)


def test_a_wrong_hint_falls_back_to_a_search() -> None:
    img, truth = make_eye(EyeParams(pupil_center=(700.4, 400.6)))
    r = DET.detect(img, hint=(300.0, 200.0, 28.0))  # nothing dark there
    assert r is not None and abs(r.cx - 700.4) < 0.5


def test_a_pupil_cut_by_the_frame_edge_is_flagged_not_mismeasured() -> None:
    """ISSUE-049: rays leaving the frame read the replicated border row."""
    img, truth = make_eye(EyeParams(pupil_center=(768.0, 852.0), iris_center=(768.0, 852.0)))
    r = DET.detect(img)
    if r is not None:  # either no pupil, or a low coverage with a sane size
        assert r.coverage < 0.85
        assert abs(r.diameter - 56.0) < 3.0


def test_a_far_hint_still_finds_the_pupil() -> None:
    img, _ = make_eye(EyeParams(pupil_center=(700.0, 400.0)))
    r = DET.detect(img, hint=(700.0 + 20.0, 400.0 - 15.0, 28.0))  # a fast eye movement
    assert r is not None and abs(r.cx - 700.0) < 0.5 and abs(r.cy - 400.0) < 0.5


@pytest.mark.parametrize("level", [0, 255])
def test_black_and_saturated_frames_give_none(level: int) -> None:
    assert DET.detect(np.full((864, 1536), level, np.uint8)) is None


# --- Sprint 7 follow-up (ISSUE-053): eye-region search, relative contrast ---------------


def _real_like(**kw: object) -> tuple[np.ndarray, object]:
    """Visible-light-like eye (P5-T5): dark iris, pupil ~20 levels below it, dim skin."""
    base = dict(
        iris_level=62.0,
        pupil_level=41.0,
        iris_texture=4.0,
        sclera_level=120.0,
        skin_level=95.0,
        glints=((10.0, -8.0, 3.0),),
        noise_sigma=3.0,
        blur_sigma=1.2,
    )
    base.update(kw)
    return make_eye(EyeParams(**base))  # type: ignore[arg-type]


def _hair(img: np.ndarray, rows: int = 70, level: int = 12, seed: int = 1) -> np.ndarray:
    """Dark hair/shadow along the top edge with strands hanging down (the P5-T5 failure:
    the darkest spot of the frame was there, not the pupil)."""
    out = img.copy()
    rng = np.random.default_rng(seed)
    out[:rows] = np.clip(level + rng.normal(0, 3, (rows, out.shape[1])), 0, 255)
    for x in rng.integers(0, out.shape[1] - 6, 40):
        length = int(rng.integers(20, 160))
        out[rows : rows + length, x : x + 3] = level
    return out


def test_dark_hair_at_the_frame_edge_does_not_hide_the_pupil() -> None:
    img, truth = _real_like(pupil_center=(760.0, 470.0))
    img = _hair(img)
    old_style = np.unravel_index(np.argmin(cv2.blur(img[2::4, 2::4], (3, 3))), (216, 384))
    assert old_style[0] * 4 < 70  # the frame's darkest spot is in the hair
    r = DET.detect(img)
    assert r is not None
    assert math.hypot(r.cx - 760.0, r.cy - 470.0) < 1.5
    assert abs(r.diameter - 56.0) < 2.0


@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_shadowed_corners_and_hair_with_a_low_contrast_eye(seed: int) -> None:
    img, truth = _real_like(pupil_center=(700.0 + 40 * seed, 430.0), seed=seed)
    img = _hair(img, seed=seed)
    h, w = img.shape
    yy, xx = np.mgrid[0:h, 0:w]
    vignette = 1.0 - 0.6 * (((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2) / 2
    img = np.clip(img * vignette, 0, 255).astype(np.uint8)  # dark corners
    r = DET.detect(img)
    assert r is not None, seed
    assert math.hypot(r.cx - truth.pupil_center[0], r.cy - truth.pupil_center[1]) < 1.5


def test_a_dark_band_alone_gives_no_pupil() -> None:
    img = _hair(np.full((864, 1536), 150, np.uint8))
    assert DET.detect(img) is None
    assert DET.diagnose(img).stage in ("low_contrast", "first_ellipse_failed", "ray_fit_failed")


def test_a_configured_roi_ignores_a_dark_spot_outside_it() -> None:
    img, _ = make_eye(EyeParams(pupil_center=(1100.0, 430.0)))
    # A pupil-like dark disc (a mole, a lens hole) on the skin far from the eye.
    cv2.circle(img, (250, 430), 30, 5, -1)
    det = PupilDetector(roi=(800, 200, 1400, 700))
    r = det.detect(img)
    assert r is not None and abs(r.cx - 1100.0) < 1.0
    # Without the iris check (the detector before Sprint 14) the disc was "a pupil".
    before = PupilDetector(roi=(0, 0, 600, 864), check_iris=False).detect(img)
    assert before is not None and before.cx < 600
    d = PupilDetector(roi=(0, 0, 600, 864)).diagnose(img)
    assert d.result is None and d.stage == "no_iris"


def test_the_contrast_rule_is_relative_to_the_surround() -> None:
    det = PupilDetector(min_contrast=10.0, min_relative_contrast=0.15)
    assert det.needed_contrast(40.0) == 10.0
    assert det.needed_contrast(200.0) == pytest.approx(30.0)
    img, _ = make_eye(EyeParams(iris_level=200.0, pupil_level=180.0, iris_texture=2.0))
    assert det.detect(img) is None  # 20 levels below a bright iris: not enough
    img, _ = make_eye(EyeParams(iris_level=60.0, pupil_level=40.0, iris_texture=2.0))
    assert det.detect(img) is not None  # 20 levels below a dark iris: enough
    assert PupilDetector(min_contrast=30.0).detect(img) is None  # constructor parameter


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_contrast": 0.5},
        {"min_contrast": math.nan},
        {"min_relative_contrast": 1.0},
        {"min_relative_contrast": -0.1},
        {"roi": (0, 0, 10, 10)},
        {"roi": (0, 0, 100)},
        {"roi": (-1, 0, 300, 300)},
        {"roi": (0.0, 0, 300, 300)},
    ],
)
def test_detector_parameters_are_validated(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        PupilDetector(**kwargs)  # type: ignore[arg-type]


def test_diagnose_reports_every_stage() -> None:
    img, truth = make_eye(EyeParams())
    d = DET.diagnose(img)
    assert d.stage == "found" and d.result is not None and d.first is not None
    assert d.candidate is not None and d.candidate.contrast > 50
    assert math.hypot(d.candidate.x - 768, d.candidate.y - 432) < 28  # inside the pupil
    assert d.result == DET.detect(img)
    assert DET.diagnose(np.full((864, 1536), 120, np.uint8)).stage == "low_contrast"
    assert DET.diagnose(np.zeros((20, 20), np.uint8)).stage == "no_candidate"
    with pytest.raises(ValueError):
        DET.diagnose(np.zeros((8, 8, 3), np.uint8))


def test_diagnose_uses_the_roi_in_frame_coordinates() -> None:
    img, _ = make_eye(EyeParams(pupil_center=(1100.0, 430.0)))
    d = PupilDetector(roi=(800, 200, 1400, 700)).diagnose(img)
    assert d.stage == "found" and d.candidate is not None
    assert abs(d.candidate.x - 1100) < 28 and abs(d.result.cx - 1100) < 1.0  # type: ignore[union-attr]


def test_a_first_ellipse_outside_the_image_gives_none() -> None:
    """ISSUE-055 (replay of a real eye, Pi): a first ellipse centred outside the image
    (window search) crashed the ray stage with an empty region."""
    img, _ = make_eye(EyeParams())
    from iriskey.modules.eye.detector import FirstEllipse

    for cx, cy in [(-40.0, 100.0), (2000.0, 100.0), (100.0, -5.0), (math.nan, 10.0)]:
        assert DET.fit_rays(img, FirstEllipse(cx, cy, 30.0, 20.0, 30.0)) is None


@pytest.mark.parametrize("roi", [None, (500, 150, 1100, 750), (560, 200, 800, 650)])
def test_diagnose_and_detect_agree(roi: tuple[int, int, int, int] | None) -> None:
    """Reviews: diagnose() ran stages 2-4 on the full frame, detect() on the crop."""
    det = PupilDetector(roi=roi)
    for seed, centre in enumerate([(768.0, 432.0), (790.0, 440.0), (600.0, 300.0)]):
        img, _ = _real_like(pupil_center=centre, seed=seed)
        found = det.detect(img)
        # Found when the whole pupil (radius 28) is in the roi; the iris may reach outside.
        assert (found is not None) == (roi is None or centre[0] + 28 < roi[2]), (roi, centre)
        assert det.diagnose(img).result == found, (roi, centre)


def test_the_roi_limits_the_tracker_window_and_the_hint() -> None:
    img, _ = make_eye(EyeParams(pupil_center=(1100.0, 430.0)))
    det = PupilDetector(roi=(0, 0, 900, 864))  # the eye is outside the ROI
    assert det.detect(img, hint=(1100.0, 430.0, 28.0)) is None
    assert det.detect(img, region=(900, 200, 1400, 700)) is None
    assert PupilDetector().detect(img, hint=(1100.0, 430.0, 28.0)) is not None


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_max_candidates_is_validated(bad: object) -> None:
    img, _ = make_eye(EyeParams())
    with pytest.raises(ValueError):
        DET.detect(img, max_candidates=bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DET.candidates(img, bad)  # type: ignore[arg-type]
