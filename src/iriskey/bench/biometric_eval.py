"""P7-T7: verification performance from comparison scores (numbers only, A15).

Scores are **distances** (fractional Hamming distance): lower = more similar. At a
threshold t a comparison is accepted when ``score <= t``.

- ``FMR(t)``: share of impostor comparisons accepted; ``FNMR(t)``: share of genuine
  comparisons rejected. ``det_curve`` gives both over all useful thresholds.
- ``eer``: the error rate where FMR = FNMR (linear interpolation between the two
  thresholds where the curves cross) and that threshold.
- ``threshold_at_fmr``: the smallest-FNMR threshold whose FMR is at most a target.
  ``demonstrable(target, n_impostor)``: an FMR target can be shown only when it is at
  least 3/n (rule of three: with no false match in n trials the 95 % upper bound of
  the FMR is about 3/n); below that no threshold may be reported.
- ``bootstrap_ci``: a **subject-level** bootstrap (resample subjects with replacement,
  keep every comparison between the chosen subjects, with multiplicity), because
  comparisons of one person are not independent. Gives a percentile interval for the
  EER, for the threshold at a target FMR, and for FNMR at that threshold.
- ``permutation_test``: is the genuine distribution lower than the impostor one?
  Labels shuffled at the comparison level; one-sided p-value for the difference of
  means (with the +1 correction). Comparisons of one subject are not independent, so
  this p-value is optimistic; report it as such, next to the subject-level CI.

Each comparison is ``Comparison(subject_a, subject_b, score)`` (genuine when the two
subjects are the same). Nothing here sees templates or images. Deterministic with a
seed. Reports must state n (subjects, genuine, impostor) next to every number.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Comparison:
    subject_a: str
    subject_b: str
    score: float

    @property
    def genuine(self) -> bool:
        return self.subject_a == self.subject_b


def split(comparisons: Sequence[Comparison]) -> tuple[np.ndarray, np.ndarray]:
    """(genuine scores, impostor scores) as float arrays; refuses NaN/inf."""
    g = [c.score for c in comparisons if c.genuine]
    i = [c.score for c in comparisons if not c.genuine]
    out = np.asarray(g, dtype=float), np.asarray(i, dtype=float)
    for a in out:
        if a.size and not np.isfinite(a).all():
            raise ValueError("scores must be finite")
    return out


def _rates(genuine: np.ndarray, impostor: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, ...]:
    g = np.sort(genuine)
    i = np.sort(impostor)
    fmr = np.searchsorted(i, t, side="right") / i.size
    fnmr = 1.0 - np.searchsorted(g, t, side="right") / g.size
    return fmr, fnmr


def det_curve(genuine: np.ndarray, impostor: np.ndarray) -> dict[str, np.ndarray]:
    """FMR and FNMR at every distinct score (plus one below all scores)."""
    _need(genuine, impostor)
    t = np.unique(np.concatenate([genuine, impostor]))
    t = np.concatenate([[t[0] - 1e-9], t])
    fmr, fnmr = _rates(genuine, impostor, t)
    return {"threshold": t, "fmr": fmr, "fnmr": fnmr}


def eer(genuine: np.ndarray, impostor: np.ndarray) -> tuple[float, float]:
    """(EER, threshold). Interpolates between the last threshold with FMR < FNMR and
    the first with FMR >= FNMR."""
    curve = det_curve(genuine, impostor)
    t, fmr, fnmr = curve["threshold"], curve["fmr"], curve["fnmr"]
    diff = fmr - fnmr  # rises from <= 0 to >= 0
    k = int(np.argmax(diff >= 0))
    if k == 0:
        return float((fmr[0] + fnmr[0]) / 2), float(t[0])
    d0, d1 = diff[k - 1], diff[k]
    w = 0.0 if d1 == d0 else -d0 / (d1 - d0)
    rate = (1 - w) * (fmr[k - 1] + fnmr[k - 1]) / 2 + w * (fmr[k] + fnmr[k]) / 2
    thr = (1 - w) * t[k - 1] + w * t[k]
    return float(rate), float(thr)


def demonstrable(target_fmr: float, n_impostor: int) -> bool:
    """True if the data can show an FMR as low as ``target_fmr`` (>= 3/n)."""
    return n_impostor > 0 and target_fmr >= 3.0 / n_impostor


def threshold_at_fmr(
    genuine: np.ndarray, impostor: np.ndarray, target_fmr: float
) -> tuple[float, float, float]:
    """(threshold, FMR, FNMR): the largest threshold with FMR <= target (that gives the
    lowest FNMR). With n impostor comparisons an FMR below 1/n cannot be shown."""
    if not 0 <= target_fmr < 1:
        raise ValueError("target_fmr must be in [0, 1)")
    curve = det_curve(genuine, impostor)
    ok = curve["fmr"] <= target_fmr
    k = int(np.flatnonzero(ok)[-1])  # the first threshold (below every score) always fits
    return float(curve["threshold"][k]), float(curve["fmr"][k]), float(curve["fnmr"][k])


@dataclass(frozen=True)
class Interval:
    estimate: float
    low: float
    high: float


def bootstrap_ci(
    comparisons: Sequence[Comparison],
    *,
    target_fmr: float = 0.001,
    n_boot: int = 1000,
    alpha: float = 0.05,
    seed: int = 0,
) -> dict[str, Interval | int]:
    """Subject-level bootstrap percentile intervals for EER, the threshold at
    ``target_fmr`` and FNMR at that threshold."""
    if not 10 <= n_boot <= 100_000 or not 0 < alpha < 1:
        raise ValueError("n_boot must be 10..100000 and alpha in (0, 1)")
    genuine, impostor = split(comparisons)
    _need(genuine, impostor)
    subjects = sorted({c.subject_a for c in comparisons} | {c.subject_b for c in comparisons})
    if len(subjects) < 3:
        raise ValueError("a subject-level bootstrap needs at least 3 subjects")
    index = {s: k for k, s in enumerate(subjects)}
    by_pair: dict[tuple[str, str], list[float]] = defaultdict(list)
    for c in comparisons:
        by_pair[tuple(sorted((c.subject_a, c.subject_b)))].append(c.score)  # type: ignore[index]
    rng = np.random.default_rng(seed)
    e_eer, e_thr = eer(genuine, impostor)[0], threshold_at_fmr(genuine, impostor, target_fmr)
    eers, thrs, fnmrs = [], [], []
    for _ in range(n_boot):
        picked = rng.choice(len(subjects), size=len(subjects), replace=True)
        counts = np.bincount(picked, minlength=len(subjects))
        g, im = [], []
        for (a, b), scores in by_pair.items():
            ca, cb = counts[index[a]], counts[index[b]]
            if a == b:
                weight = ca
                g.extend(scores * int(weight))
            else:
                weight = ca * cb
                im.extend(scores * int(weight))
        if len(g) < 2 or len(im) < 2:  # a draw without enough pairs: skip it
            continue
        ga, ia = np.asarray(g), np.asarray(im)
        eers.append(eer(ga, ia)[0])
        thr, _, fn = threshold_at_fmr(ga, ia, target_fmr)
        thrs.append(thr)
        fnmrs.append(fn)
    if len(eers) < n_boot // 2:
        raise ValueError("too few usable bootstrap samples (too few subjects with pairs)")
    q = [100 * alpha / 2, 100 * (1 - alpha / 2)]

    def interval(estimate: float, values: list[float]) -> Interval:
        low, high = np.percentile(values, q)
        return Interval(round(estimate, 6), round(float(low), 6), round(float(high), 6))

    return {
        "subjects": len(subjects),
        "genuine": int(genuine.size),
        "impostor": int(impostor.size),
        "samples": len(eers),
        "eer": interval(e_eer, eers),
        "threshold": interval(e_thr[0], thrs),
        "fnmr_at_threshold": interval(e_thr[2], fnmrs),
    }


def permutation_test(
    genuine: np.ndarray, impostor: np.ndarray, *, n_perm: int = 2000, seed: int = 0
) -> float:
    """One-sided p-value that genuine distances are lower than impostor distances."""
    _need(genuine, impostor)
    if not 10 <= n_perm <= 1_000_000:
        raise ValueError("n_perm must be 10..1000000")
    observed = impostor.mean() - genuine.mean()
    pooled = np.concatenate([genuine, impostor])
    n = genuine.size
    rng = np.random.default_rng(seed)
    hits = 0
    for _ in range(n_perm):
        rng.shuffle(pooled)
        if pooled[n:].mean() - pooled[:n].mean() >= observed:
            hits += 1
    return (hits + 1) / (n_perm + 1)


def _need(genuine: np.ndarray, impostor: np.ndarray) -> None:
    if genuine.size < 2 or impostor.size < 2:
        raise ValueError("need at least 2 genuine and 2 impostor scores")
    if not (np.isfinite(genuine).all() and np.isfinite(impostor).all()):
        raise ValueError("scores must be finite")


def normal_eer(gap_in_sigmas: float) -> float:
    """EER of two unit-variance normal distributions ``gap`` apart (for tests)."""
    return 0.5 * math.erfc(gap_in_sigmas / 2 / math.sqrt(2))
