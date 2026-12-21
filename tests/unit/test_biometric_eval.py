"""Sprint 10, P7-T7: DET / EER, subject-level bootstrap CI, permutation test.
Evidence: synthetic genuine/impostor scores with known distributions."""

from __future__ import annotations

import numpy as np
import pytest

from iriskey.bench.biometric_eval import (
    Comparison,
    bootstrap_ci,
    demonstrable,
    det_curve,
    eer,
    normal_eer,
    permutation_test,
    split,
    threshold_at_fmr,
)


def _normal_scores(gap: float, n: int, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    return rng.normal(0.0, 1.0, n), rng.normal(gap, 1.0, n)


def test_eer_matches_the_theory_for_two_normals() -> None:
    genuine, impostor = _normal_scores(2.0, 20_000)
    rate, thr = eer(genuine, impostor)
    assert rate == pytest.approx(normal_eer(2.0), abs=0.006)  # 0.1587
    assert thr == pytest.approx(1.0, abs=0.05)


def test_separated_scores_give_zero_eer() -> None:
    rate, thr = eer(np.array([0.1, 0.12, 0.15]), np.array([0.4, 0.45, 0.5]))
    assert rate == 0.0 and 0.15 <= thr <= 0.4


def test_det_curve_is_monotonic() -> None:
    genuine, impostor = _normal_scores(1.5, 500, seed=2)
    c = det_curve(genuine, impostor)
    assert np.all(np.diff(c["fmr"]) >= 0) and np.all(np.diff(c["fnmr"]) <= 0)
    assert c["fmr"][0] == 0.0 and c["fnmr"][0] == 1.0
    assert c["fmr"][-1] == 1.0 and c["fnmr"][-1] == 0.0


def test_threshold_at_a_target_fmr() -> None:
    genuine, impostor = _normal_scores(3.0, 10_000, seed=3)
    thr, fmr, fnmr = threshold_at_fmr(genuine, impostor, 0.01)
    assert fmr <= 0.01 and fmr > 0.008
    assert thr == pytest.approx(3.0 - 2.326, abs=0.1)  # impostor 1 % quantile
    assert fnmr == pytest.approx(0.25, abs=0.03)  # P(genuine > 0.674) = 1 - 0.75
    thr0, fmr0, fnmr0 = threshold_at_fmr(genuine, impostor, 0.0)
    assert fmr0 == 0.0 and thr0 < impostor.min()


def _comparisons(subjects: int, takes: int, gap: float, seed: int) -> list[Comparison]:
    """Scores with a per-subject offset (comparisons of one person are correlated)."""
    rng = np.random.default_rng(seed)
    offset = {f"s{k}": rng.normal(0, 0.5) for k in range(subjects)}
    out = []
    names = sorted(offset)
    for i, a in enumerate(names):
        for b in names[i:]:
            n = takes if a == b else 2
            for _ in range(n):
                mean = offset[a] if a == b else gap
                out.append(Comparison(a, b, float(rng.normal(mean, 1.0))))
    return out


def test_subject_level_bootstrap_interval_covers_the_estimate() -> None:
    comps = _comparisons(30, 6, 2.5, seed=4)
    ci = bootstrap_ci(comps, target_fmr=0.05, n_boot=300, seed=1)
    assert ci["subjects"] == 30
    assert ci["genuine"] == 30 * 6 and ci["impostor"] == 30 * 29  # 435 pairs x 2
    e = ci["eer"]
    assert e.low <= e.estimate <= e.high
    assert 0.0 < e.high - e.low < 0.2
    t = ci["threshold"]
    assert t.low <= t.estimate <= t.high


def test_bootstrap_is_deterministic_and_checks_its_input() -> None:
    comps = _comparisons(10, 4, 2.0, seed=5)
    a = bootstrap_ci(comps, n_boot=50, seed=9)
    b = bootstrap_ci(comps, n_boot=50, seed=9)
    assert a == b
    with pytest.raises(ValueError):
        bootstrap_ci(comps[:3], n_boot=50)
    with pytest.raises(ValueError):
        bootstrap_ci(comps, n_boot=5)
    with pytest.raises(ValueError):
        bootstrap_ci([Comparison("a", "a", 0.1)] * 3 + [Comparison("a", "b", float("nan"))] * 3)


def test_permutation_test_separates_real_from_no_difference() -> None:
    genuine, impostor = _normal_scores(1.0, 200, seed=6)
    assert permutation_test(genuine, impostor, n_perm=500) < 0.01
    same_g, same_i = _normal_scores(0.0, 200, seed=7)
    assert permutation_test(same_g, same_i, n_perm=500) > 0.05


def test_split_and_input_checks() -> None:
    g, i = split([Comparison("a", "a", 0.1), Comparison("a", "b", 0.4)])
    assert list(g) == [0.1] and list(i) == [0.4]
    with pytest.raises(ValueError):
        eer(np.array([0.1]), np.array([0.4, 0.5]))
    with pytest.raises(ValueError):
        threshold_at_fmr(np.array([0.1, 0.2]), np.array([0.4, 0.5]), 1.0)


def test_an_fmr_target_must_be_shown_by_the_data() -> None:
    assert demonstrable(0.01, 300) and not demonstrable(0.001, 300)
    assert not demonstrable(0.5, 0)


def test_bootstrap_survives_subjects_without_genuine_pairs() -> None:
    """Code review: a draw with fewer than 2 genuine scores crashed the bootstrap."""
    comps = _comparisons(6, 2, 2.0, seed=8)
    lonely = [Comparison(f"x{k}", f"y{k}", 2.5) for k in range(10)]  # no genuine pairs
    ci = bootstrap_ci(comps + lonely, n_boot=50, seed=2)
    assert ci["samples"] >= 25
