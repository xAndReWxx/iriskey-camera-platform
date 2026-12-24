"""Sprint 9 (P7-T1, T3, T4, T5): iris segment → normalise → encode → match.

Evidence: **synthetic** irises (``synth_eye`` with ``iris_pattern``: a seeded polar
texture = one "person"). Results are an upper bound, not real performance.
"""

from __future__ import annotations

import math
import sys

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from iriskey.modules.eye.detector import PupilDetector  # noqa: E402
from iriskey.vision.iris import (  # noqa: E402
    BITS,
    Circle,
    IrisCode,
    IrisSegmenter,
    SegmentationError,
    encode,
    hamming,
    normalize,
)
from iriskey.vision.iris.encode import ROWS  # noqa: E402
from iriskey.vision.iris.normalize import ANGULAR, RADIAL  # noqa: E402

SEG = IrisSegmenter()
DET = PupilDetector()


def _eye(person: int, **kw: object) -> tuple[np.ndarray, object]:
    base = dict(iris_pattern=person, iris_texture=14.0, glints=((12.0, -10.0, 4.0),))
    base.update(kw)
    return make_eye(EyeParams(**base))  # type: ignore[arg-type]


def _pupil(img: np.ndarray) -> Circle:
    r = DET.detect(img)
    assert r is not None
    return Circle(r.cx, r.cy, r.diameter / 2)


def _code(person: int, **kw: object) -> IrisCode:
    img, _ = _eye(person, **kw)
    seg = SEG.segment(img, _pupil(img))
    assert seg is not None
    return encode(normalize(img, seg))


# --- P7-T1 segmentation ------------------------------------------------------------------


@pytest.mark.parametrize(
    "kw",
    [
        {},
        {"pupil_center": (700.0, 400.0)},
        {"pupil_axes": (40.0, 40.0)},
        {"pupil_axes": (80.0, 80.0)},
        {"iris_diameter": 200.0},
        {"pupil_center": (770.0, 430.0), "iris_center": (766.0, 433.0)},  # off-centre pupil
        {"upper_lid": -50.0},  # lid over the top of the iris
        {"pupil_axes": (112.0, 112.0)},  # dilated: pupil 0.67 of the iris (dark NIR rig)
        {"pupil_axes": (30.0, 30.0)},  # constricted: 0.18
    ],
)
def test_iris_circle_matches_the_ground_truth(kw: dict) -> None:
    img, truth = _eye(3, **kw)
    seg = SEG.segment(img, _pupil(img))
    assert seg is not None
    assert math.hypot(seg.iris.cx - truth.iris_center[0], seg.iris.cy - truth.iris_center[1]) < 3
    assert abs(seg.iris.r - truth.iris_diameter / 2) < 3
    assert 0.15 < seg.dilation < 0.75


def test_the_weak_iris_edge_of_a_real_eye_is_found() -> None:
    """ISSUE-101: 1.7 to 2.7 grey levels per px in the red light of the room; the limit was 2.5."""
    img, truth = _eye(3)
    soft = cv2.GaussianBlur(img, (0, 0), 2.5).astype(np.float32)
    middle = float(np.median(soft))
    weak = np.clip(middle + 0.17 * (soft - middle), 0, 255).astype(np.uint8)
    seg = SEG.segment(weak, _pupil(img))
    assert seg is not None and 1.2 <= seg.edge_strength < 2.5
    assert abs(seg.iris.r - truth.iris_diameter / 2) < 4  # type: ignore[attr-defined]


def test_no_iris_boundary_gives_none() -> None:
    flat = np.full((864, 1536), 100, np.uint8)
    assert SEG.segment(flat, Circle(768.0, 432.0, 28.0)) is None


@pytest.mark.parametrize(
    "bad",
    [
        np.zeros((864, 1536, 3), np.uint8),
        np.zeros((864, 1536), np.float32),
        np.zeros((10, 10), np.uint8),
        np.zeros((5000, 64), np.uint8),
        "not an image",
        None,
    ],
)
def test_malformed_images_are_refused_cleanly(bad: object) -> None:
    with pytest.raises(SegmentationError):
        SEG.segment(bad, Circle(30.0, 30.0, 10.0))


@pytest.mark.parametrize(
    "pupil",
    [
        Circle(math.nan, 432.0, 28.0),
        Circle(-5.0, 432.0, 28.0),
        Circle(768.0, 432.0, 1.0),
        Circle(768.0, 432.0, 1e6),
        (768.0, 432.0, 28.0),
    ],
)
def test_bad_pupil_circles_are_refused(pupil: object) -> None:
    img, _ = _eye(1)
    with pytest.raises(SegmentationError):
        SEG.segment(img, pupil)  # type: ignore[arg-type]


@pytest.mark.parametrize("level", [0, 255])
def test_black_and_white_frames_do_not_crash(level: int) -> None:
    assert SEG.segment(np.full((864, 1536), level, np.uint8), Circle(768.0, 432.0, 28.0)) is None


def test_adversarial_noise_never_crashes() -> None:
    rng = np.random.default_rng(5)
    for _ in range(5):
        img = rng.integers(0, 256, (864, 1536), dtype=np.uint8)
        seg = SEG.segment(img, Circle(768.0, 432.0, 28.0))
        if seg is not None:  # noise can show an "edge"; it must still encode cleanly
            code = encode(normalize(img, seg))
            assert code.bits.shape == (ROWS, ANGULAR, 2)


def test_a_pupil_near_the_frame_edge_still_segments_or_returns_none() -> None:
    img, truth = _eye(2, pupil_center=(120.0, 432.0))
    seg = SEG.segment(img, _pupil(img))
    if seg is not None:
        assert abs(seg.iris.r - truth.iris_diameter / 2) < 4


# --- P7-T3 normalisation -------------------------------------------------------------------


def test_strip_shape_mask_and_read_only() -> None:
    img, _ = _eye(1)
    seg = SEG.segment(img, _pupil(img))
    assert seg is not None
    norm = normalize(img, seg)
    assert norm.strip.shape == (RADIAL, ANGULAR) and norm.strip.dtype == np.float32
    assert norm.mask.shape == (RADIAL, ANGULAR) and norm.mask.dtype == bool
    assert norm.usable > 0.9  # open eye, one glint
    with pytest.raises(ValueError):
        norm.strip[0, 0] = 1.0


def test_glints_and_a_lid_are_masked() -> None:
    img, _ = _eye(1, upper_lid=-40.0, glints=((0.0, 60.0, 6.0),))  # glint on the iris
    seg = SEG.segment(img, _pupil(img))
    assert seg is not None
    norm = normalize(img, seg)
    assert 0.5 < norm.usable < 0.95
    deg = np.arange(ANGULAR) * 360.0 / ANGULAR
    top = (deg > 250) & (deg < 290)  # straight up in image coordinates
    assert norm.mask[:, top].mean() < 0.2  # lid masked
    assert norm.mask[:, (deg > 80) & (deg < 100)].mean() < 0.98  # the glint below


def test_normalised_strip_is_invariant_to_pupil_size_and_position() -> None:
    """Rubber sheet: the same iris with a dilated pupil, elsewhere in the frame, gives
    nearly the same strip (correlation)."""
    a_img, _ = _eye(4)
    b_img, _ = _eye(4, pupil_axes=(76.0, 76.0), pupil_center=(650.0, 380.0))
    sa = SEG.segment(a_img, _pupil(a_img))
    sb = SEG.segment(b_img, _pupil(b_img))
    assert sa is not None and sb is not None
    na, nb = normalize(a_img, sa), normalize(b_img, sb)
    rows = slice(4, RADIAL - 4)
    corr = np.corrcoef(na.strip[rows].ravel(), nb.strip[rows].ravel())[0, 1]
    assert corr > 0.8


# --- P7-T4 encoding --------------------------------------------------------------------------


def test_code_size_and_determinism() -> None:
    assert BITS == ROWS * ANGULAR * 2 == 14336
    a = _code(5)
    b = _code(5)
    assert np.array_equal(a.bits, b.bits) and np.array_equal(a.mask, b.mask)
    assert a.bits.shape == (ROWS, ANGULAR, 2) and a.bits.dtype == np.uint8
    assert set(np.unique(a.bits)) <= {0, 1}
    assert a.usable_bits > 0.8 * BITS
    assert not (a.bits & (1 - a.mask)).any()  # masked bits are zero
    assert 0.4 < a.bits[a.mask == 1].mean() < 0.6  # balanced bits


def test_a_flat_iris_gives_fragile_bits_masked() -> None:
    from iriskey.vision.iris.normalize import NormalizedIris

    flat = np.full((RADIAL, ANGULAR), 90.0, np.float32)
    code = encode(NormalizedIris(flat, np.ones((RADIAL, ANGULAR), bool)))
    assert code.usable_bits < 0.05 * BITS


def test_encode_refuses_malformed_strips() -> None:
    from iriskey.vision.iris.normalize import NormalizedIris

    with pytest.raises(ValueError):
        encode(NormalizedIris(np.zeros((8, 8), np.float32), np.ones((8, 8), bool)))
    bad = np.full((RADIAL, ANGULAR), np.nan, np.float32)
    with pytest.raises(ValueError):
        encode(NormalizedIris(bad, np.ones((RADIAL, ANGULAR), bool)))


def test_iris_code_shape_is_checked() -> None:
    with pytest.raises(ValueError):
        IrisCode(np.zeros((2, 2, 2), np.uint8), np.zeros((2, 2, 2), np.uint8))


# --- P7-T5 matching ----------------------------------------------------------------------------


def test_hd_of_a_code_with_itself_is_zero() -> None:
    a = _code(6)
    r = hamming(a, a)
    assert r is not None and r.hd == 0.0 and r.shift == 0 and r.common_bits == a.usable_bits
    assert r.hd_norm < 0.0  # normalised: more bits than N_REF make it lower still


def test_hd_is_symmetric_with_the_opposite_shift() -> None:
    a = _code(7)
    b = _code(7, iris_rotation=5.0, seed=3)
    ab, ba = hamming(a, b), hamming(b, a)
    assert ab is not None and ba is not None
    assert ab.hd == pytest.approx(ba.hd, abs=1e-6) and ab.shift == -ba.shift


@pytest.mark.parametrize("degrees", [-9.0, -4.2, 3.0, 8.0])
def test_rotation_is_found_by_the_shift_search(degrees: float) -> None:
    a = _code(8)
    b = _code(8, iris_rotation=degrees, seed=11)
    r = hamming(a, b)
    assert r is not None and r.hd < 0.2
    expected = degrees * ANGULAR / 360.0
    assert abs(r.shift + expected) <= 1.5  # the shift corrects B's rotation (sign too)


def test_genuine_pairs_are_far_below_impostor_pairs() -> None:
    """Same person (new noise, dilation, position, rotation) vs other people."""
    genuine, impostor = [], []
    codes = {p: _code(p) for p in range(20, 26)}
    for p, code in codes.items():
        again = _code(
            p, seed=p + 100, pupil_axes=(64.0, 64.0), iris_rotation=2.5, pupil_center=(740.0, 450.0)
        )
        genuine.append(hamming(code, again).hd_norm)  # type: ignore[union-attr]
    for p in codes:
        for q in codes:
            if p < q:
                impostor.append(hamming(codes[p], codes[q]).hd_norm)  # type: ignore[union-attr]
    assert max(genuine) < 0.25
    assert 0.35 < min(impostor) and np.mean(impostor) > 0.42  # normalised HD
    assert max(genuine) < min(impostor)


def test_too_few_common_bits_gives_no_decision() -> None:
    a = _code(9)
    hidden = IrisCode(np.zeros_like(a.bits), np.zeros_like(a.mask))
    assert hamming(a, hidden) is None


@pytest.mark.parametrize("bad", [-1, 65, True, 2.0])
def test_match_arguments_are_checked(bad: object) -> None:
    a = _code(9)
    with pytest.raises(ValueError):
        hamming(a, a, max_shift=bad)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        hamming(a, "code")  # type: ignore[arg-type]


# --- Sprint 9 review fixes ------------------------------------------------------------------


def test_templates_never_show_values_in_repr_and_compare_safely() -> None:
    """Reviews (high): the default repr printed template bits and iris pixels."""
    img, _ = _eye(14)
    seg = SEG.segment(img, _pupil(img))
    assert seg is not None
    norm = normalize(img, seg)
    code = encode(norm)
    for obj in (code, norm):
        text = repr(obj) + str(obj)
        assert "[" not in text and "array" not in text
    assert "usable_bits" in repr(code)
    assert code.same_as(_code(14)) and not code.same_as(_code(15))
    assert (code == code) is True and (code == _code(14)) is False  # identity, no crash


def test_iris_code_validates_values_and_freezes_its_arrays() -> None:
    a = _code(16)
    bits = np.array(a.bits)
    bits[0, 0, 0] = 2
    with pytest.raises(ValueError, match="0 and 1"):
        IrisCode(bits, np.array(a.mask))
    leak = np.array(a.bits)
    mask = np.array(a.mask)
    mask[0, 0, 0], leak[0, 0, 0] = 0, 1
    with pytest.raises(ValueError, match="masked bits"):
        IrisCode(leak, mask)
    src = np.array(a.bits)
    code = IrisCode(src, np.array(a.mask))
    src[...] = 0  # the caller's array changes; the code does not
    assert code.same_as(a)
    with pytest.raises(ValueError):
        code.bits[0, 0, 0] = 1
    with pytest.raises(ValueError, match="format"):
        IrisCode(np.array(a.bits), np.array(a.mask), format="iris-old")


def test_codes_of_different_formats_are_never_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    enc = sys.modules["iriskey.vision.iris.encode"]  # the package exports encode()
    a = _code(17)
    monkeypatch.setattr(enc, "CODE_FORMAT", "iris-test-v9")
    b = IrisCode(np.array(a.bits), np.array(a.mask), format="iris-test-v9")
    with pytest.raises(ValueError, match="formats differ"):
        hamming(a, b)


def test_fewer_compared_bits_do_not_make_an_impostor_look_closer() -> None:
    """Code review: the minimum over shifts of a raw HD with few bits falls lower."""
    a, b = _code(18), _code(19)
    full = hamming(a, b)
    keep = np.zeros_like(b.mask)
    keep[:, :64] = 1  # a quarter of the iris visible
    partial = IrisCode(np.array(b.bits) & keep, np.array(b.mask) & keep)
    part = hamming(a, partial)
    assert full is not None and part is not None and part.common_bits < full.common_bits
    assert part.hd_norm > 0.45 and full.hd_norm > 0.4  # normalised towards 0.5


def test_numpy_numbers_are_accepted_for_the_pupil() -> None:
    img, _ = _eye(3)
    c = _pupil(img)
    seg = SEG.segment(img, Circle(np.float32(c.cx), np.float64(c.cy), np.float32(c.r)))
    assert seg is not None


def test_normalize_refuses_impossible_circles() -> None:
    from iriskey.vision.iris import IrisSegmentation

    img, _ = _eye(3)
    bad = IrisSegmentation(Circle(768.0, 432.0, 90.0), Circle(768.0, 432.0, 80.0), 10.0)
    with pytest.raises(SegmentationError):
        normalize(img, bad)
