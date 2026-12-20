"""Focus sweep and pixel density analysis (P2-T3 focus table, P2-T4 pixel density).

Numbers only (A15): no frames are stored. Sharpness comes from
``iriskey.bench.control_latency.frame_levels`` (4x4 block measure, central half,
ISSUE-041). Pixel density comes from a printed checkerboard of known square size
(``docs/targets/checkerboard-4mm.svg``): the repeat period of the pattern along a row or
column is two squares, found by autocorrelation (works with blur, noise and a board that
covers only part of the picture; no OpenCV needed).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

IRIS_MM = 11.7  # typical human iris diameter (the plan's printed-eye target)
MIN_CORRELATION = 0.15  # weaker repeat = no pattern found
MIN_CONTRAST = 1.1  # peak / lowest sharpness of a sweep; flatter = no focus found
ROW_STEP = 4  # every 4th row (or column): enough rows, cheap


def sweep_positions(low: float, high: float, step: float, n: int) -> list[float]:
    """LensPosition values of sweep ``n``: upwards for even ``n``, downwards for odd
    (alternating directions show lens hysteresis)."""
    count = math.floor((high - low) / step + 1e-9) + 1  # never above high (ISSUE-043)
    up = [round(low + i * step, 3) for i in range(count)]
    return up if n % 2 == 0 else up[::-1]


def focus_peak(positions: Sequence[float], sharpness: Sequence[float]) -> dict[str, object]:
    """Sharpest LensPosition of one sweep (parabola through the best sample and its
    neighbours). ``lens`` is None if the curve is flat (no structure in view);
    ``at_range_end`` is True if the best sample is the first or last position."""
    order = np.argsort(np.asarray(positions, dtype=float))
    pos = np.asarray(positions, dtype=float)[order]
    val = np.asarray(sharpness, dtype=float)[order]
    result: dict[str, object] = {"lens": None, "sharpness": None, "contrast": None}
    result["at_range_end"] = False
    if len(pos) < 3 or float(val.min()) <= 0:
        return result
    contrast = float(val.max() / val.min())
    result["contrast"] = round(contrast, 3)
    if contrast < MIN_CONTRAST:
        return result
    i = int(np.argmax(val))
    best = float(pos[i])
    if 0 < i < len(pos) - 1:
        y0, y1, y2 = val[i - 1], val[i], val[i + 1]
        denom = y0 - 2 * y1 + y2
        if denom < 0:  # a real maximum
            best = float(pos[i] + 0.5 * (y0 - y2) / denom * (pos[i + 1] - pos[i]))
    else:
        result["at_range_end"] = True
    result["lens"] = round(best, 3)
    result["sharpness"] = round(float(val[i]), 3)
    return result


def pattern_period_px(pixels: np.ndarray, axis: int) -> float | None:
    """Repeat period (pixels) of the pattern along ``axis`` (1 = along rows, 0 = along
    columns), or None if no clear repeat. Mean of the per-line autocorrelations, so the
    alternating phase of checkerboard rows does not cancel out."""
    img = np.asarray(pixels, dtype=np.float32)
    lines = (img if axis == 1 else img.T)[::ROW_STEP]
    lines = lines - lines.mean(axis=1, keepdims=True)
    n = lines.shape[1]
    if n < 16:
        return None
    spec = np.fft.rfft(lines, n=2 * n, axis=1)
    acf = np.fft.irfft(spec * np.conj(spec), axis=1)[:, :n].sum(axis=0)
    if acf[0] <= 0:
        return None
    acf = acf / acf[0]
    acf = acf / (1 - np.arange(n) / n)  # undo the shrinking overlap at larger lags
    half = n // 2
    # The first minimum (half a period) comes first; the period is the first local
    # maximum after it that reaches most of the best correlation (multiples of the
    # period correlate almost as well and must not win).
    below = np.nonzero(acf[2:half] < 0)[0]
    if len(below) == 0:
        return None
    start = int(below[0]) + 2
    best = float(acf[start:half].max())
    if best < MIN_CORRELATION:
        return None
    peaks = [
        k
        for k in range(max(start, 1), half - 1)
        if acf[k] >= 0.7 * best and acf[k] >= acf[k - 1] and acf[k] >= acf[k + 1]
    ]
    if not peaks:
        return None
    k = peaks[0]
    y0, y1, y2 = acf[k - 1], acf[k], acf[k + 1]
    denom = y0 - 2 * y1 + y2
    offset = 0.5 * (y0 - y2) / denom if denom < 0 else 0.0
    return float(k + offset)


def pixel_density(pixels: np.ndarray, square_mm: float) -> dict[str, object]:
    """Pixels per mm (x and y) from a checkerboard of ``square_mm`` squares, the field of
    view in mm and the expected iris diameter in pixels (``IRIS_MM``)."""
    h, w = pixels.shape
    px = pattern_period_px(pixels, 1)
    py = pattern_period_px(pixels, 0)
    density_x = px / (2 * square_mm) if px else None
    density_y = py / (2 * square_mm) if py else None
    known = [d for d in (density_x, density_y) if d]
    mean = sum(known) / len(known) if known else None
    return {
        "period_px": [px, py],
        "px_per_mm_x": density_x,
        "px_per_mm_y": density_y,
        "iris_px": mean * IRIS_MM if mean else None,
        "fov_mm": [w / density_x if density_x else None, h / density_y if density_y else None],
    }
