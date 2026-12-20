"""Focus peak and pixel density analysis (P2-T3/P2-T4, iriskey.bench.focus).

Evidence: synthetic (checkerboards with a known square size, blur and sensor noise).
"""

from __future__ import annotations

import numpy as np
import pytest

from iriskey.bench.focus import (
    IRIS_MM,
    focus_peak,
    pattern_period_px,
    pixel_density,
    sweep_positions,
)


def _board(
    square_px: float, shape: tuple[int, int] = (432, 768), noise: float = 2.0, blur: int = 0
):
    rng = np.random.default_rng(7)
    yy, xx = np.mgrid[0 : shape[0], 0 : shape[1]]
    img = np.where(((xx // square_px).astype(int) + (yy // square_px).astype(int)) % 2, 40.0, 160.0)
    for _ in range(blur):  # cheap box blur
        img = (
            img
            + np.roll(img, 1, 0)
            + np.roll(img, -1, 0)
            + np.roll(img, 1, 1)
            + np.roll(img, -1, 1)
        ) / 5
    return np.clip(img + rng.normal(0, noise, shape), 0, 255).astype(np.uint8)


@pytest.mark.parametrize("square_px", [9.0, 18.0, 36.5, 90.0])
def test_period_of_a_checkerboard_is_two_squares(square_px: float) -> None:
    img = _board(square_px, shape=(864, 1536))
    for axis in (0, 1):
        assert pattern_period_px(img, axis) == pytest.approx(2 * square_px, rel=0.02)


def test_period_survives_blur_and_noise() -> None:
    img = _board(20.0, noise=6.0, blur=6)
    assert pattern_period_px(img, 1) == pytest.approx(40.0, rel=0.02)


def test_flat_image_has_no_period() -> None:
    flat = np.full((432, 768), 80, dtype=np.uint8)
    assert pattern_period_px(flat, 1) is None


def test_pixel_density_and_iris_size() -> None:
    img = _board(18.0, shape=(864, 1536))  # 4 mm squares at 4.5 px/mm
    d = pixel_density(img, square_mm=4.0)
    assert d["px_per_mm_x"] == pytest.approx(4.5, rel=0.02)
    assert d["px_per_mm_y"] == pytest.approx(4.5, rel=0.02)
    assert d["iris_px"] == pytest.approx(4.5 * IRIS_MM, rel=0.02)
    assert d["fov_mm"][0] == pytest.approx(1536 / 4.5, rel=0.02)


def test_pixel_density_on_a_flat_image_is_missing() -> None:
    d = pixel_density(np.full((100, 200), 50, dtype=np.uint8), square_mm=4.0)
    assert d["px_per_mm_x"] is None and d["iris_px"] is None


def test_focus_peak_between_samples() -> None:
    pos = np.arange(0.0, 15.5, 0.5)
    sharp = 2.0 + 5.0 * np.exp(-(((pos - 7.3) / 1.5) ** 2))
    peak = focus_peak(pos.tolist(), sharp.tolist())
    assert peak["lens"] == pytest.approx(7.3, abs=0.1)
    assert peak["contrast"] > 2  # peak well above the flat ends


def test_focus_peak_on_a_flat_curve_is_missing() -> None:
    pos = np.arange(0.0, 15.5, 0.5).tolist()
    assert focus_peak(pos, [2.0] * len(pos))["lens"] is None


def test_focus_peak_at_the_end_of_the_range_is_flagged() -> None:
    pos = np.arange(0.0, 15.5, 0.5)
    sharp = 2.0 + 0.4 * pos  # still rising at 15: the target is closer than the lens reaches
    peak = focus_peak(pos.tolist(), sharp.tolist())
    assert peak["at_range_end"] is True


def test_sweep_positions_alternate_direction() -> None:
    up = sweep_positions(0, 15, 0.5, 0)
    down = sweep_positions(0, 15, 0.5, 1)
    assert up[0] == 0 and up[-1] == 15 and len(up) == 31
    assert down == up[::-1]


def test_period_when_the_board_covers_half_the_picture() -> None:
    """At 20 cm the 80 x 56 mm board fills about half of the view (P2-T4)."""
    rng = np.random.default_rng(3)
    img = np.clip(70 + rng.normal(0, 2.0, (864, 1536)), 0, 255).astype(np.uint8)
    board = _board(17.0, shape=(480, 700))
    img[190:670, 420:1120] = board
    assert pattern_period_px(img, 1) == pytest.approx(34.0, rel=0.02)
    assert pattern_period_px(img, 0) == pytest.approx(34.0, rel=0.02)


def test_sweep_never_passes_the_top_of_the_range() -> None:
    """ISSUE-043: step 1.3 used to give 15.6 > 15 (the lens stops at 15, ISSUE-040)."""
    for step in (0.3, 0.5, 0.7, 1.3, 2.0):
        positions = sweep_positions(0, 15, step, 0)
        assert max(positions) <= 15 and positions[0] == 0
