"""Full audit (F-08, F-09): iris segmentation and matching when the pupil is not in the
middle of the iris, on eyes drawn by an independent generator (``rubber_eye``).
Evidence: synthetic."""

from __future__ import annotations

import functools

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.rubber_eye import rubber_eye  # noqa: E402
from iriskey.vision.iris import Circle, IrisCode, IrisSegmenter, encode, hamming, normalize  # noqa: E402
from iriskey.vision.iris.match import MIN_BITS  # noqa: E402

ANGLES = (0.0, 60.0, 135.0, 200.0, 315.0)


def _segment(image: np.ndarray, pupil: tuple[float, float, float]):  # type: ignore[no-untyped-def]
    return IrisSegmenter().segment(image, Circle(*pupil))


@functools.lru_cache(maxsize=64)
def _code(person: int, pupil_mm: float, offset_mm: float, angle: float, seed: int) -> IrisCode:
    img, pupil, _ = rubber_eye(
        person, pupil_mm=pupil_mm, offset_mm=offset_mm, angle_deg=angle, seed=seed
    )
    seg = _segment(img, pupil)
    assert seg is not None
    return encode(normalize(img, seg))


@pytest.mark.parametrize("pupil_mm", [2.5, 4.0, 6.0])
@pytest.mark.parametrize("offset_mm", [0.0, 0.3, 0.5, 0.8])
def test_the_iris_circle_is_found_when_the_pupil_is_off_centre(
    pupil_mm: float, offset_mm: float
) -> None:
    """ISSUE-071: at 0.8 mm the centre was up to 10 px and the radius 8 px off."""
    for k, angle in enumerate(ANGLES):
        img, pupil, iris = rubber_eye(
            7, pupil_mm=pupil_mm, offset_mm=offset_mm, angle_deg=angle, seed=k
        )
        seg = _segment(img, pupil)
        assert seg is not None
        assert np.hypot(seg.iris.cx - iris[0], seg.iris.cy - iris[1]) <= 1.6, angle
        assert abs(seg.iris.r - iris[2]) <= 1.6, angle


@pytest.mark.parametrize(
    ("pupil_mm", "offset_mm"), [(2.5, 0.5), (2.5, 0.8), (4.0, 0.8), (6.0, 0.8)]
)
def test_an_off_centre_eye_still_matches_its_own_template(
    pupil_mm: float, offset_mm: float
) -> None:
    enrolled = _code(7, 4.0, 0.0, 0.0, 900)
    for k, angle in enumerate(ANGLES[:4]):
        probe = _code(7, pupil_mm, offset_mm, angle, k)
        genuine = hamming(probe, enrolled)
        impostor = hamming(probe, _code(8 + k, 4.0, 0.0, 0.0, 900))
        assert genuine is not None and impostor is not None
        assert genuine.hd_norm < 0.15, (angle, genuine.hd_norm)
        assert impostor.hd_norm > 0.40, (angle, impostor.hd_norm)


def test_the_normaliser_uses_the_iris_centre() -> None:
    """With the true circles the match is near perfect; with the iris centre put on the
    pupil centre it is not. Before, no test noticed when the iris centre was ignored."""
    img, pupil, iris = rubber_eye(7, pupil_mm=2.5, offset_mm=0.8, angle_deg=30.0, seed=1)
    enrolled = _code(7, 4.0, 0.0, 0.0, 900)
    seg = _segment(img, pupil)
    assert seg is not None
    import dataclasses

    right = dataclasses.replace(seg, pupil=Circle(*pupil), iris=Circle(*iris))
    wrong = dataclasses.replace(right, iris=Circle(pupil[0], pupil[1], iris[2]))
    good = hamming(encode(normalize(img, right)), enrolled)
    bad = hamming(encode(normalize(img, wrong)), enrolled)
    assert good is not None and bad is not None
    assert good.hd_norm < 0.05 and bad.hd_norm > good.hd_norm + 0.15


def test_a_glint_on_the_iris_is_masked_and_not_compared() -> None:
    plain, pupil, iris = rubber_eye(7, pupil_mm=4.0, seed=3)
    img, _, _ = rubber_eye(7, pupil_mm=4.0, seed=3, glint=(55.0, 0.0, 9.0))
    circles = {"pupil": Circle(*pupil), "iris": Circle(*iris)}
    seg = _segment(plain, pupil)
    assert seg is not None
    import dataclasses

    seg = dataclasses.replace(seg, **circles)
    clean, hidden = normalize(plain, seg), normalize(img, seg)
    lost = clean.mask & ~hidden.mask
    bright = hidden.strip >= 200
    assert bright.any() and not hidden.mask[bright].any()  # no glint pixel is used
    assert 0.01 < lost.mean() < 0.15  # the glint, not the whole iris


def test_codes_with_too_few_common_bits_are_not_compared() -> None:
    code = _code(7, 4.0, 0.0, 0.0, 900)
    usable = np.flatnonzero(code.mask)

    def only(first: int) -> IrisCode:
        mask = np.zeros_like(code.mask)
        mask.flat[usable[:first]] = 1
        return IrisCode(bits=code.bits * mask, mask=mask)

    assert hamming(only(MIN_BITS + 200), code) is not None
    assert hamming(only(MIN_BITS - 200), code) is None


def test_a_glint_is_masked_on_a_bright_strongly_textured_iris_too() -> None:
    """There the grey level spread alone would accept a glint: the fixed level must not."""
    plain, pupil, iris = rubber_eye(7, pupil_mm=4.0, seed=3, texture=30.0)
    img = np.clip(plain.astype(np.int16) + 75, 0, 255).astype(np.uint8)
    cy, cx = round(iris[1]), round(iris[0] + 55)
    img[cy - 7 : cy + 8, cx - 7 : cx + 8] = 240  # a glint that is not fully saturated
    seg = _segment(plain, pupil)
    assert seg is not None
    strip = normalize(img, seg)
    spread = 1.4826 * np.median(np.abs(strip.strip - np.median(strip.strip)))
    assert np.median(strip.strip) + 3.5 * spread > 240  # the spread rule accepts it
    glint = strip.strip >= 239
    assert glint.sum() > 20 and not strip.mask[glint].any()
