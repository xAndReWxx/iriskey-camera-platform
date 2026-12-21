"""P8-T2: pupil light reflex (PLR) curve and features (Sprint 11).

Input: the pupil diameter per frame (mm, or None when not found: blink, lost) with its
``SensorTimestamp`` (ns), and the stimulus onset (ns, same clock). **Timestamps must
strictly increase**: otherwise the attempt is invalid (``PlrError``, P8 gate).

Curve: gaps of at most ``MAX_GAP_S`` are filled linearly (blinks); a longer gap in the
analysis window makes the attempt invalid. The curve is resampled on a uniform
``RATE_HZ`` grid and smoothed with a running median (``SMOOTH_S``), then a short moving
average, so a single bad detection cannot fake a reflex.

Features (all relative to the stimulus onset t = 0):

- ``bpd``: baseline pupil diameter, the median in ``[-BASELINE_S, 0)``;
- ``ca``: constriction amplitude, ``bpd`` minus the minimum in ``(0, RESPONSE_S]``;
- ``ca_bpd``: ``ca / bpd`` (relative constriction);
- ``lat``: latency, the time the curve first falls by 10 % of ``ca`` below ``bpd``
  (interpolated between samples);
- ``cv``: peak constriction velocity (mm/s, positive) between onset and the minimum,
  from a least-squares slope over ``VELOCITY_S`` (a plain difference would let noise
  raise the peak);
- ``t63``: re-dilation time, from the minimum until the curve has recovered 63 % of
  ``ca`` (None if not within the window).

Numbers only: no pixels. Synthetic ground truth: ``tests/fixtures/synth_plr.py``.
Liveness **rules** are in ``vision/liveness.py`` (P8-T3), uncalibrated until real data.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

RATE_HZ = 120.0
BASELINE_S = 0.5
RESPONSE_S = 1.5  # the minimum is searched here
WINDOW_S = 4.0  # analysis window after the onset (re-dilation)
MAX_GAP_S = 0.35  # longer gaps (a long blink) invalidate the attempt
SMOOTH_S = 0.05
VELOCITY_S = 0.1  # least-squares slope window for the velocity (noise would bias a peak)
MIN_SAMPLES = 20
MIN_BPD_MM, MAX_BPD_MM = 1.0, 10.0


class PlrError(ValueError):
    """The attempt is invalid (timestamps, gaps, too little data)."""


@dataclass(frozen=True)
class PlrFeatures:
    bpd: float
    ca: float
    ca_bpd: float
    lat: float | None  # s
    cv: float  # mm/s
    t63: float | None  # s
    coverage: float  # share of frames in the window with a diameter

    def as_fields(self) -> dict[str, float | None]:
        return {
            "bpd_mm": round(self.bpd, 3),
            "ca_mm": round(self.ca, 3),
            "ca_bpd": round(self.ca_bpd, 4),
            "lat_s": None if self.lat is None else round(self.lat, 4),
            "cv_mm_s": round(self.cv, 3),
            "t63_s": None if self.t63 is None else round(self.t63, 4),
            "coverage": round(self.coverage, 3),
        }


def curve(
    ts_ns: Sequence[int], diameter_mm: Sequence[float | None], onset_ns: int
) -> tuple[np.ndarray, np.ndarray, float]:
    """(t seconds from onset, smoothed diameter, coverage) on a uniform grid over
    ``[-BASELINE_S, WINDOW_S]``. Raises PlrError for an invalid attempt."""
    if len(ts_ns) != len(diameter_mm):
        raise PlrError("timestamps and diameters differ in length")
    if len(ts_ns) < MIN_SAMPLES:
        raise PlrError("too few frames")
    ts = np.asarray([int(t) for t in ts_ns], dtype=np.int64)
    if np.any(np.diff(ts) <= 0):
        raise PlrError("timestamps do not strictly increase: the attempt is invalid")
    if isinstance(onset_ns, bool) or not isinstance(onset_ns, int | np.integer):
        raise PlrError("onset must be an integer timestamp (ns)")
    t = (ts - int(onset_ns)) / 1e9
    d = np.array([np.nan if v is None else float(v) for v in diameter_mm], dtype=float)
    d[~np.isfinite(d)] = np.nan
    d[(d < MIN_BPD_MM / 4) | (d > MAX_BPD_MM * 1.5)] = np.nan  # impossible sizes
    if t[0] > -BASELINE_S + 1 / RATE_HZ or t[-1] < WINDOW_S - 1 / RATE_HZ:
        raise PlrError("the frames do not cover the baseline and the response window")
    inside = (t >= -BASELINE_S) & (t <= WINDOW_S)
    ok = inside & np.isfinite(d)
    coverage = float(ok.sum() / max(1, inside.sum()))
    if ok.sum() < MIN_SAMPLES:
        raise PlrError("too few frames with a pupil in the window")
    tv, dv = t[ok], d[ok]
    edges = np.concatenate([[-BASELINE_S], tv, [WINDOW_S]])
    if np.max(np.diff(edges)) > MAX_GAP_S:
        raise PlrError("a gap longer than a blink in the window: the attempt is invalid")
    grid = np.arange(-BASELINE_S, WINDOW_S + 1e-9, 1.0 / RATE_HZ)
    g = np.interp(grid, tv, dv)
    k = max(1, int(SMOOTH_S * RATE_HZ)) | 1
    g = _running_median(g, k)
    g = np.convolve(np.pad(g, k // 2, mode="edge"), np.ones(k) / k, mode="valid")
    return grid, g, coverage


def features(
    ts_ns: Sequence[int], diameter_mm: Sequence[float | None], onset_ns: int
) -> PlrFeatures:
    t, d, coverage = curve(ts_ns, diameter_mm, onset_ns)
    base = d[t < 0]
    bpd = float(np.median(base))
    if not MIN_BPD_MM <= bpd <= MAX_BPD_MM:
        raise PlrError(f"baseline diameter {bpd:.2f} mm is not a pupil")
    resp = (t > 0) & (t <= RESPONSE_S)
    i_min = int(np.flatnonzero(resp)[np.argmin(d[resp])])
    dmin = float(d[i_min])
    ca = max(0.0, bpd - dmin)
    lat = None
    if ca > 0:
        level = bpd - 0.1 * ca
        after = np.flatnonzero((t > 0) & (d <= level))
        if after.size:
            j = int(after[0])
            lat = _cross(t[j - 1], d[j - 1], t[j], d[j], level) if j > 0 else float(t[j])
    vel = _slope(d, int(round(VELOCITY_S * RATE_HZ)) | 1, 1.0 / RATE_HZ)
    seg = slice(int(np.flatnonzero(t > 0)[0]), i_min + 1)
    cv = float(max(0.0, -np.min(vel[seg]))) if i_min > 0 else 0.0
    t63 = None
    if ca > 0:
        target = dmin + 0.63 * ca
        later = np.flatnonzero((np.arange(len(d)) > i_min) & (d >= target))
        if later.size:
            j = int(later[0])
            t63 = _cross(t[j - 1], d[j - 1], t[j], d[j], target) - float(t[i_min])
    return PlrFeatures(bpd, ca, ca / bpd, lat, cv, t63, coverage)


def _cross(t0: float, d0: float, t1: float, d1: float, level: float) -> float:
    if d1 == d0:
        return float(t1)
    w = (level - d0) / (d1 - d0)
    return float(t0 + min(1.0, max(0.0, w)) * (t1 - t0))


def _slope(values: np.ndarray, k: int, dt: float) -> np.ndarray:
    """Least-squares slope over a centred window of k samples (edges repeated)."""
    half = k // 2
    x = (np.arange(k) - half) * dt
    kernel = x / np.sum(x * x)
    padded = np.pad(values, half, mode="edge")
    return np.convolve(padded, kernel[::-1], mode="valid")


def _running_median(values: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return values
    half = k // 2
    padded = np.pad(values, half, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, k)
    return np.median(windows, axis=1)


def is_finite(*values: float | None) -> bool:
    return all(v is not None and math.isfinite(v) for v in values)
