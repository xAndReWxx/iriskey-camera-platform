"""Synthetic pupil light reflex (P8-T2) with exact ground truth for the features
defined in ``iriskey.vision.plr``. Evidence: **synthetic**.

Model (t = 0 at the stimulus onset): baseline ``bpd`` until the onset latency ``l0``;
a smooth S-shaped constriction of ``ca`` over ``tc`` seconds
(``bpd - ca (1 - cos(π s / tc)) / 2``); then exponential re-dilation with time
constant ``tr`` from the minimum. Ground truth:

- LAT (10 % of CA): ``l0 + tc · acos(0.8) / π``
- CV (peak velocity): ``ca · π / (2 tc)``
- t63: ``tr`` (63.2 % recovery after an exponential's time constant; the feature uses
  63 %, so ``-tr · ln(0.37)`` exactly)
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class PlrParams:
    bpd: float = 5.0  # mm
    ca: float = 1.2  # mm
    l0: float = 0.22  # s, onset of the constriction
    tc: float = 0.6  # s, constriction duration
    tr: float = 1.0  # s, re-dilation time constant
    fps: float = 60.0
    start: float = -1.0  # s
    end: float = 4.5  # s
    noise_mm: float = 0.02
    blinks: tuple[tuple[float, float], ...] = ()  # (start s, length s): no diameter
    seed: int = 0
    onset_ns: int = 10_000_000_000


def model(t: np.ndarray, p: PlrParams) -> np.ndarray:
    d = np.full_like(t, p.bpd, dtype=float)
    s = t - p.l0
    con = (s >= 0) & (s < p.tc)
    d[con] = p.bpd - p.ca * (1 - np.cos(math.pi * s[con] / p.tc)) / 2
    rec = s >= p.tc
    d[rec] = p.bpd - p.ca * np.exp(-(s[rec] - p.tc) / p.tr)
    return d


def make_plr(p: PlrParams) -> tuple[list[int], list[float | None], dict[str, float]]:
    rng = np.random.default_rng(p.seed)
    t = np.arange(p.start, p.end, 1.0 / p.fps)
    d = model(t, p) + rng.normal(0, p.noise_mm, t.size)
    out: list[float | None] = [float(v) for v in d]
    for b0, blen in p.blinks:
        for i in np.flatnonzero((t >= b0) & (t < b0 + blen)):
            out[int(i)] = None
    ts = [p.onset_ns + int(round(v * 1e9)) for v in t]
    truth = {
        "bpd": p.bpd,
        "ca": p.ca,
        "ca_bpd": p.ca / p.bpd,
        "lat": p.l0 + p.tc * math.acos(0.8) / math.pi,
        "cv": p.ca * math.pi / (2 * p.tc),
        "t63": -p.tr * math.log(0.37),
    }
    return ts, out, truth
