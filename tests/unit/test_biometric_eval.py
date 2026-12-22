"""Sprint 10, P7-T7: DET / EER, subject-level bootstrap CI, permutation test.
Evidence: synthetic genuine/impostor scores with known distributions."""

from __future__ import annotations

import math

import numpy as np
import pytest

from iriskey.bench.biometric_eval import (
    Comparison,
    bootstrap_ci,
    claim_threshold,
    demonstrable,
    det_curve,
    eer,
    fmr_upper_bound,
    normal_eer,
    pair_minima,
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


# --- ISSUE-070: an FMR claim needs an upper bound, counted in pairs of people ------------


def test_the_upper_bound_matches_published_values() -> None:
    # zero errors: 1 - 0.05^(1/n), close to the rule of three
    assert fmr_upper_bound(0, 300) == pytest.approx(0.00994, abs=1e-5)
    assert fmr_upper_bound(0, 3000) == pytest.approx(3 / 3000, rel=0.01)
    # one-sided 95 % Clopper-Pearson: 1 of 10 -> 0.3942, 3 of 3000 -> 0.002583
    assert fmr_upper_bound(1, 10) == pytest.approx(0.3942, abs=1e-4)
    assert fmr_upper_bound(3, 3000) == pytest.approx(0.002583, abs=2e-6)
    assert fmr_upper_bound(10, 10) == 1.0
    with pytest.raises(ValueError):
        fmr_upper_bound(5, 4)


def test_false_matches_make_a_low_claim_impossible_not_free() -> None:
    """3 false matches in 3000 were accepted as "FMR <= 0.001"; the 95 % bound is 0.0026."""
    genuine = np.full(100, 0.1)
    impostor = np.concatenate([[0.2, 0.21, 0.22], np.full(2997, 0.45)])
    claim = claim_threshold(genuine, impostor, 0.001)
    assert claim is not None
    assert claim.threshold < 0.2 and claim.errors == 0 and claim.fmr_upper <= 0.001
    loose = claim_threshold(genuine, impostor, 0.003)
    assert loose is not None and 0.22 <= loose.threshold < 0.45 and loose.errors == 3


@pytest.mark.parametrize(("target", "pairs"), [(0.01, 1000), (0.003, 1000)])
def test_the_claim_is_wrong_in_at_most_one_of_twenty_evaluations(target: float, pairs: int) -> None:
    """The point of a 95 % claim. The old rule broke it in about 40 % of evaluations."""
    rng = np.random.default_rng(1)
    genuine = np.linspace(-6, 6, 50)
    broken = 0
    runs = 800
    for _ in range(runs):
        claim = claim_threshold(genuine, rng.normal(0.0, 1.0, pairs), target)
        assert claim is not None
        true_fmr = 0.5 * math.erfc(-claim.threshold / math.sqrt(2))
        broken += true_fmr > target
    assert broken / runs <= 0.075  # 0.05 + 3 standard errors


def test_errors_are_counted_per_pair_of_people() -> None:
    comps = [Comparison("a", "b", s) for s in (0.30, 0.41, 0.42)]
    comps += [Comparison("b", "a", 0.25), Comparison("a", "c", 0.44), Comparison("b", "b", 0.1)]
    assert sorted(pair_minima(comps)) == [0.25, 0.44]
    # 20 people, 9 comparisons per pair: 1710 comparisons are only 190 pairs.
    assert demonstrable(0.002, 1710) and not demonstrable(0.002, 190)
    assert claim_threshold(np.full(20, 0.1), np.full(190, 0.45), 0.002) is None


def test_the_interval_grows_when_the_scores_of_one_person_belong_together() -> None:
    """A bootstrap over single comparisons would give both sets the same interval."""
    rng = np.random.default_rng(3)
    together, alone = [], []
    for k in range(12):
        own = float(rng.normal(0.0, 1.5))
        for j in range(40):
            score = own + float(rng.normal(0.0, 0.2))
            together.append(Comparison(f"s{k}", f"s{k}", score))
            alone.append(Comparison(f"s{k}-{j}", f"s{k}-{j}", score))
    others = [Comparison(f"x{k}", f"y{k}", float(rng.normal(2.0, 1.0))) for k in range(300)]

    def width(comps: list[Comparison]) -> float:
        ci = bootstrap_ci(comps + others, n_boot=200, seed=1, threshold=0.0)
        fnmr = ci["fnmr_at_threshold"]
        return fnmr.high - fnmr.low

    assert width(together) > 3 * width(alone)


def test_the_interval_grows_when_the_scores_of_one_pair_belong_together() -> None:
    """The same for impostor scores: many comparisons of one pair are one opinion."""
    rng = np.random.default_rng(5)
    people = [f"s{k}" for k in range(8)]
    genuine = [Comparison(s, s, float(rng.normal(-5.0, 0.1))) for s in people for _ in range(4)]
    together, alone = [], []
    for i, a in enumerate(people):
        for b in people[i + 1 :]:
            own = float(rng.normal(0.0, 1.5))
            for j in range(30):
                score = own + float(rng.normal(0.0, 0.2))
                together.append(Comparison(a, b, score))
                alone.append(Comparison(f"{a}-{j}{b}", f"{b}-{j}{a}", score))

    def width(comps: list[Comparison]) -> float:
        t = bootstrap_ci(comps + genuine, target_fmr=0.3, n_boot=150, seed=1)["threshold"]
        return t.high - t.low

    assert width(together) > 2 * width(alone)


def test_the_interval_grows_when_one_person_affects_all_their_pairs() -> None:
    """Some people look like many others. Drawing pairs instead of people hides that."""
    rng = np.random.default_rng(6)
    own = rng.normal(0.0, 1.5, 12)
    genuine = [Comparison(f"s{k}", f"s{k}", -9.0 - 0.01 * k) for k in range(12)]
    shared, separate = [], []
    for a in range(12):
        for b in range(a + 1, 12):
            score = float(own[a] + own[b] + rng.normal(0.0, 0.1))
            shared.append(Comparison(f"s{a}", f"s{b}", score))
            separate.append(Comparison(f"p{a}-{b}", f"q{a}-{b}", score))

    def width(comps: list[Comparison]) -> float:
        t = bootstrap_ci(comps + genuine, target_fmr=0.3, n_boot=300, seed=1)["threshold"]
        return t.high - t.low

    assert width(shared) > 1.4 * width(separate)


def test_the_fnmr_interval_can_be_asked_for_a_fixed_threshold() -> None:
    comps = _comparisons(20, 6, 2.5, seed=4)
    genuine, _ = split(comps)
    ci = bootstrap_ci(comps, n_boot=100, seed=1, threshold=0.7)["fnmr_at_threshold"]
    assert ci.estimate == pytest.approx(float((genuine > 0.7).mean()), abs=1e-6)
    assert ci.low <= ci.estimate <= ci.high
