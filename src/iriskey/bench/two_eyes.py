"""Two eyes of one person as two entries (Sprint 15, S15-T3 and S15-T4). Numbers only.

A **take** is one try: the most typical iris code of a few pictures, like one run of ``iriskey
enrol``. The caller gives the takes and the distance between every two of them (normalised HD,
``nan`` = too few common bits); no code, picture or name comes here.

``which_eye`` is the rule of ``docs/which-eye-proposal.md``, section 2: the closer entry answers,
but only when it is inside the limit, the other one is **outside** it, and the two are not nearly
the same. Otherwise ``unclear`` ("try again"), never a guess.

``evaluate`` draws many enrolments (``stored`` takes for each eye, each from another recording) and
asks about every take from a recording that was **not** used in that draw: pictures of one
recording are nearly the same picture, so comparing them would only flatter the result.

The takes of one recording are not independent either. So a rate of mistakes comes with two upper
bounds (95 %, exact): one that counts every take as an independent trial (too optimistic) and one
that counts every recording as one trial (careful). A take counts as wrong when it was wrong in
**any** draw.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from iriskey.bench.biometric_eval import fmr_upper_bound

LEFT, RIGHT = (
    "picture_left",
    "picture_right",
)  # the place in the picture, not left/right of a person
EYES = (LEFT, RIGHT)
NOT_NOTED = "eye_not_noted"
NONE, UNCLEAR = "none", "unclear"
ANSWERS = (LEFT, RIGHT, NONE, UNCLEAR)
BOOTSTRAP = 2000


@dataclass(frozen=True)
class Take:
    recording: int
    eye: str | None = None  # None: only one eye was in the picture, nobody noted which

    def __post_init__(self) -> None:
        if self.eye is not None and self.eye not in EYES:
            raise ValueError(f"eye must be one of {EYES} or None")


def which_eye(left: float, right: float, limit: float, margin: float) -> str:
    """The answer for the distances to the two entries (``inf`` or ``nan``: not comparable)."""
    if not (math.isfinite(left) and math.isfinite(right)):
        return UNCLEAR  # the other entry could be just as close: nobody knows
    if min(left, right) > limit:
        return NONE
    if max(left, right) <= limit or abs(left - right) < margin:
        return UNCLEAR
    return LEFT if left < right else RIGHT


def evaluate(
    takes: Sequence[Take],
    distances: np.ndarray,
    *,
    limit: float,
    margin: float,
    stored: int = 1,
    draws: int = 400,
    seed: int = 0,
) -> dict[str, object] | None:
    """How often each eye gets which answer; None: too few recordings of an eye."""
    d = _checked(takes, distances)
    if stored < 1 or draws < 1:
        raise ValueError("stored and draws must be at least 1")
    pools = {eye: _by_recording(takes, eye) for eye in EYES}
    if any(len(pool) < stored for pool in pools.values()):
        return None
    rng = np.random.default_rng(seed)
    counts = np.zeros((len(takes), len(ANSWERS)), dtype=int)
    for _ in range(draws):
        chosen = {eye: _draw(pools[eye], stored, rng) for eye in EYES}
        used = {takes[i].recording for picks in chosen.values() for i in picks}
        for n, take in enumerate(takes):
            if take.recording in used:
                continue
            near = [_closest(d[n, chosen[eye]]) for eye in EYES]
            counts[n, ANSWERS.index(which_eye(near[0], near[1], limit, margin))] += 1
    out: dict[str, object] = {"stored_per_eye": stored, "draws": draws}
    for eye in (*EYES, None):
        rows = [n for n, t in enumerate(takes) if t.eye == eye and counts[n].sum()]
        if rows:
            out[eye or NOT_NOTED] = _summary(
                eye, counts[rows], [takes[n].recording for n in rows], rng
            )
    return out


def spread(takes: Sequence[Take], distances: np.ndarray) -> dict[str, object]:
    """The distances themselves: same eye (other recording) and left against right."""
    d = _checked(takes, distances)
    groups: dict[str, list[float]] = {LEFT: [], RIGHT: [], "left_against_right": []}
    for i, a in enumerate(takes):
        for j in range(i):
            b = takes[j]
            if a.eye is None or b.eye is None or not math.isfinite(d[i, j]):
                continue
            if a.eye != b.eye:
                groups["left_against_right"].append(float(d[i, j]))
            elif a.recording != b.recording:
                groups[a.eye].append(float(d[i, j]))
    return {name: _stats(values) for name, values in groups.items()}


def _summary(
    eye: str | None, counts: np.ndarray, recordings: list[int], rng: np.random.Generator
) -> dict[str, object]:
    shares = counts / counts.sum(axis=1, keepdims=True)  # every take has the same weight
    rec = np.asarray(recordings)
    names = np.unique(rec)
    out: dict[str, object] = {
        "takes": len(rec),
        "recordings": len(names),
        "answers": _shares(shares.mean(axis=0)),
        "by_recording": {
            int(r): {"takes": int((rec == r).sum()), **_shares(shares[rec == r].mean(axis=0))}
            for r in names
        },
    }
    if eye is None:
        return out
    wrong = counts[:, ANSWERS.index(RIGHT if eye == LEFT else LEFT)] > 0
    bad = len({int(r) for r in rec[wrong]})
    right = shares[:, ANSWERS.index(eye)]
    out["accepted"] = round(float(right.mean()), 4)
    out["accepted_ci95_by_recording"] = _bootstrap(right, rec, names, rng)
    out["wrong_eye"] = {
        "takes": int(wrong.sum()),
        "upper95_if_takes_were_independent": round(fmr_upper_bound(int(wrong.sum()), len(rec)), 4),
        "recordings": bad,
        "upper95_by_recording": round(fmr_upper_bound(bad, len(names)), 4),
    }
    return out


def _bootstrap(
    values: np.ndarray, rec: np.ndarray, names: np.ndarray, rng: np.random.Generator
) -> list[float] | None:
    """Percentile interval, whole recordings drawn again; None below 3 recordings."""
    if len(names) < 3:
        return None
    groups = [values[rec == r] for r in names]
    means = [
        float(np.concatenate([groups[k] for k in rng.integers(0, len(groups), len(groups))]).mean())
        for _ in range(BOOTSTRAP)
    ]
    return [round(float(np.percentile(means, q)), 4) for q in (2.5, 97.5)]


def _checked(takes: Sequence[Take], distances: np.ndarray) -> np.ndarray:
    d = np.asarray(distances, dtype=float)
    if d.shape != (len(takes), len(takes)):
        raise ValueError("one distance for every two takes is needed")
    if not np.array_equal(d, d.T, equal_nan=True):
        raise ValueError("the distance of a to b must be the distance of b to a")
    return d


def _by_recording(takes: Sequence[Take], eye: str) -> list[list[int]]:
    groups: dict[int, list[int]] = {}
    for n, take in enumerate(takes):
        if take.eye == eye:
            groups.setdefault(take.recording, []).append(n)
    return list(groups.values())


def _draw(pool: list[list[int]], stored: int, rng: np.random.Generator) -> list[int]:
    picks = rng.choice(len(pool), size=stored, replace=False)
    return [int(rng.choice(pool[int(k)])) for k in picks]


def _closest(row: np.ndarray) -> float:
    finite = row[np.isfinite(row)]
    return float(finite.min()) if finite.size else math.inf


def _shares(row: np.ndarray) -> dict[str, float]:
    return {name: round(float(v), 4) for name, v in zip(ANSWERS, row, strict=True)}


def _stats(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"pairs": 0}
    v = np.asarray(values)
    points = {"min": v.min(), "p5": np.percentile(v, 5), "median": np.median(v)}
    points |= {"p95": np.percentile(v, 95), "max": v.max()}
    return {"pairs": len(v), **{name: round(float(x), 3) for name, x in points.items()}}
