"""P8-T2: pupil light reflex (PLR) curve and features (Sprint 11).

Input: the pupil diameter per frame (mm, or None when not found: blink, lost) with its
``SensorTimestamp`` (ns), and the stimulus onset (ns, same clock). **Timestamps must
strictly increase**: otherwise the attempt is invalid (``PlrError``, P8 gate).

Curve (Sprint 11 review): the frames must come at ``MIN_FPS`` or more (median
interval); a running median over ``RAW_MEDIAN`` **raw** samples removes single bad
detections before anything is interpolated; gaps of at most ``MAX_GAP_S`` are filled
linearly (blinks), but inside the response ``(0, RESPONSE_S]`` at most
``MAX_RESPONSE_GAP_S``; a longer gap makes the attempt invalid. ``coverage`` = frames
with a pupil / frames expected in the window (from the measured rate). The curve is
resampled on a uniform ``RATE_HZ`` grid and smoothed. ``onset_offset_ns`` (the
LED-to-frame delay from P2-T5) moves the onset to when the light reaches the image.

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
  ``ca`` (None if not within the window);
- ``jump``: the largest step between two neighbouring frames on the way down, as a share
  of ``ca`` (raw samples after the running median, which keeps a real step). A pupil needs
  many frames to get smaller; two photos need one (ISSUE-087).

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
# With infrared the window ends at ``RESPONSE_S`` (S15-P5, A38): the rules need no more, and
# the light may not stay on longer. ``t63`` is then usually None.
MAX_GAP_S = 0.35  # longer gaps (a long blink) invalidate the attempt
MAX_RESPONSE_GAP_S = 0.12  # inside the response, where LAT and CV are measured
MIN_FPS = 25.0
RAW_MEDIAN = 5  # samples (odd)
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
    jump: float  # largest single step of the constriction / ca, 0..1

    def report_fields(self) -> dict[str, float | None]:
        """For evaluation reports only: **never in events** (an attacker could tune a
        fake against the feature values, A28)."""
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
    ts_ns: Sequence[int],
    diameter_mm: Sequence[float | None],
    onset_ns: int,
    onset_offset_ns: int = 0,
    window_s: float = WINDOW_S,
) -> tuple[np.ndarray, np.ndarray, float]:
    """(t seconds from onset, smoothed diameter, coverage) on a uniform grid over
    ``[-BASELINE_S, window_s]``. Raises PlrError for an invalid attempt."""
    return _curves(ts_ns, diameter_mm, onset_ns, onset_offset_ns, window_s)[:3]


def _curves(
    ts_ns: Sequence[int],
    diameter_mm: Sequence[float | None],
    onset_ns: int,
    onset_offset_ns: int,
    window_s: float,
) -> tuple[np.ndarray, np.ndarray, float, np.ndarray, np.ndarray]:
    """``curve``, and the raw samples (time, diameter after the running median)."""
    if not RESPONSE_S <= window_s <= WINDOW_S:
        raise ValueError(f"window_s must be {RESPONSE_S:g}..{WINDOW_S:g} s")
    if len(ts_ns) != len(diameter_mm):
        raise PlrError("timestamps and diameters differ in length")
    if len(ts_ns) < MIN_SAMPLES:
        raise PlrError("too few frames")
    if not all(isinstance(v, int | np.integer) and not isinstance(v, bool) for v in ts_ns):
        raise PlrError("timestamps must be integers (ns)")
    ts = np.asarray([int(t) for t in ts_ns], dtype=np.int64)
    if np.any(np.diff(ts) <= 0):
        raise PlrError("timestamps do not strictly increase: the attempt is invalid")
    for v in (onset_ns, onset_offset_ns):
        if isinstance(v, bool) or not isinstance(v, int | np.integer):
            raise PlrError("onset and its offset must be integer timestamps (ns)")
    if not 0 <= int(onset_offset_ns) <= 200_000_000:
        raise PlrError("onset_offset_ns must be 0..200 ms")
    period = float(np.median(np.diff(ts))) / 1e9
    if period > 1.0 / MIN_FPS:
        raise PlrError(f"frames come slower than {MIN_FPS:g} fps")
    t = (ts - int(onset_ns) - int(onset_offset_ns)) / 1e9
    d = np.array([np.nan if v is None else float(v) for v in diameter_mm], dtype=float)
    d[~np.isfinite(d)] = np.nan
    d[(d < MIN_BPD_MM / 4) | (d > MAX_BPD_MM * 1.5)] = np.nan  # impossible sizes
    if t[0] > -BASELINE_S + 1 / RATE_HZ or t[-1] < window_s - 1 / RATE_HZ:
        raise PlrError("the frames do not cover the baseline and the response window")
    inside = (t >= -BASELINE_S) & (t <= window_s)
    ok = inside & np.isfinite(d)
    expected = (window_s + BASELINE_S) / period
    coverage = float(min(1.0, ok.sum() / expected))
    if ok.sum() < MIN_SAMPLES:
        raise PlrError("too few frames with a pupil in the window")
    tv = t[ok]
    dv = running_median(d[ok], RAW_MEDIAN)  # on raw samples: a lone glitch goes here
    edges = np.concatenate([[-BASELINE_S], tv, [window_s]])
    gaps = np.diff(edges)
    if np.max(gaps) > MAX_GAP_S:
        raise PlrError("a gap longer than a blink in the window: the attempt is invalid")
    in_response = (edges[1:] > 0) & (edges[:-1] < RESPONSE_S)
    if np.any(gaps[in_response] > MAX_RESPONSE_GAP_S):
        raise PlrError("a gap in the response (latency, velocity): the attempt is invalid")
    grid = np.arange(-BASELINE_S, window_s + 1e-9, 1.0 / RATE_HZ)
    g = np.interp(grid, tv, dv)
    k = max(1, int(SMOOTH_S * RATE_HZ)) | 1
    g = running_median(g, k)
    g = np.convolve(np.pad(g, k // 2, mode="edge"), np.ones(k) / k, mode="valid")
    return grid, g, coverage, tv, dv


def features(
    ts_ns: Sequence[int],
    diameter_mm: Sequence[float | None],
    onset_ns: int,
    onset_offset_ns: int = 0,
    window_s: float = WINDOW_S,
) -> PlrFeatures:
    t, d, coverage, t_raw, d_raw = _curves(ts_ns, diameter_mm, onset_ns, onset_offset_ns, window_s)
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
    jump = _largest_step(t_raw, d_raw, bpd)
    return PlrFeatures(bpd, ca, ca / bpd, lat, cv, t63, coverage, jump)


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


def _largest_step(t: np.ndarray, d: np.ndarray, bpd: float) -> float:
    """The largest fall between neighbouring samples from the onset to the smallest pupil, as
    a share of the whole fall (0 if the pupil did not get smaller)."""
    first = max(0, int(np.searchsorted(t, 0.0)) - 1)  # the last sample before the onset too
    last = int(np.searchsorted(t, RESPONSE_S, side="right"))
    way = d[first:last]
    if len(way) < 2:
        return 1.0
    low = int(np.argmin(way))
    whole = bpd - float(way[low])
    if whole <= 0 or low == 0:
        return 0.0
    return float(min(1.0, max(0.0, float(np.max(-np.diff(way[: low + 1])))) / whole))


def running_median(values: np.ndarray, k: int) -> np.ndarray:
    if k <= 1:
        return values
    half = k // 2
    padded = np.pad(values, half, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, k)
    return np.median(windows, axis=1)


def is_finite(*values: float | None) -> bool:
    return all(v is not None and math.isfinite(v) for v in values)
