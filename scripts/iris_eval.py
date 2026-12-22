"""P7-T7: DET / EER of the iris pipeline, with a subject-level bootstrap CI and a
permutation test (numbers only).

Today: **synthetic** people only (``synth_eye`` with ``iris_pattern``; each "take" has
new noise, dilation, position and a small rotation), so the numbers are an upper bound
and **no operating threshold for real use comes from them**. The same script will take
real NIR recordings after the IR gate (``--recordings``, not built yet: there is no
real data). Every comparison is stored as (subject_a, subject_b, normalised HD); a
failure-to-compare (no decision) is counted, not scored.

    python scripts/iris_eval.py --people 20 --takes 3 --target-fmr 0.02

20 people are 190 pairs: they can show an FMR of 1.6 % at best. 0.1 % needs 78 people.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from iriskey.bench.biometric_eval import (  # noqa: E402
    Comparison,
    bootstrap_ci,
    claim_threshold,
    eer,
    fmr_upper_bound,
    pair_minima,
    permutation_test,
    split,
)


def synthetic_codes(people: int, takes: int) -> tuple[dict[tuple[str, int], object], int]:
    from fixtures.synth_eye import EyeParams, make_eye
    from iriskey.modules.eye.detector import PupilDetector
    from iriskey.vision.iris import Circle, IrisSegmenter, encode, normalize

    det, seg = PupilDetector(), IrisSegmenter()
    codes, failed = {}, 0
    for person in range(people):
        for take in range(takes):
            d = 48.0 + 8.0 * take  # dilation changes between takes
            img, _ = make_eye(
                EyeParams(
                    iris_pattern=person,
                    iris_texture=14.0,
                    seed=1000 * person + take,
                    pupil_axes=(d, d),
                    pupil_center=(740.0 + 15 * take, 420.0 + 10 * take),
                    iris_rotation=1.5 * take,
                )
            )
            pupil = det.detect(img)
            s = None
            if pupil is not None:
                s = seg.segment(img, Circle(pupil.cx, pupil.cy, pupil.diameter / 2))
            if s is None:
                failed += 1
                continue
            codes[(f"p{person:03d}", take)] = encode(normalize(img, s))
    return codes, failed


def compare_all(codes: dict) -> tuple[list[Comparison], int]:  # type: ignore[type-arg]
    from iriskey.vision.iris import hamming

    out, no_decision = [], 0
    for (a, ta), (b, tb) in itertools.combinations(sorted(codes), 2):
        r = hamming(codes[(a, ta)], codes[(b, tb)])
        if r is None:
            no_decision += 1
            continue
        out.append(Comparison(a, b, r.hd_norm))
    return out, no_decision


def report(comparisons: list[Comparison], target_fmr: float, n_boot: int) -> dict[str, object]:
    genuine, impostor = split(comparisons)
    pairs = pair_minima(comparisons)  # an FMR is claimed per pair of people (ISSUE-070)
    rate, thr = eer(genuine, impostor)
    claim = claim_threshold(genuine, pairs, target_fmr)
    ci = bootstrap_ci(
        comparisons, n_boot=n_boot, seed=0, threshold=claim.threshold if claim else None
    )
    subjects = len({c.subject_a for c in comparisons} | {c.subject_b for c in comparisons})
    out: dict[str, object] = {
        "subjects_compared": subjects,
        "genuine": int(genuine.size),
        "impostor": int(impostor.size),
        "impostor_pairs": int(pairs.size),
        "genuine_hd_max": round(float(genuine.max()), 4),
        "impostor_hd_min": round(float(impostor.min()), 4),
        "eer": round(rate, 6),
        "eer_threshold": round(thr, 4),
        "eer_ci95": [ci["eer"].low, ci["eer"].high],  # type: ignore[union-attr]
        "target_fmr": target_fmr,
        "min_fmr_shown": round(fmr_upper_bound(0, int(pairs.size)), 6),
        "permutation_p_comparison_level_optimistic": permutation_test(
            genuine, impostor, n_perm=2000, seed=0
        ),
        "bootstrap_samples": ci["samples"],
    }
    if claim is None:
        out["threshold"] = None
        out["threshold_refused"] = "too few pairs of people to show this FMR (about 3/n)"
        return out
    fnmr = ci["fnmr_at_threshold"]
    out.update(
        {
            "threshold": math.floor(claim.threshold * 1e4) / 1e4,  # never rounded up
            "false_match_pairs": claim.errors,
            "fmr_upper95": round(claim.fmr_upper, 6),
            "fnmr_at_threshold": round(claim.fnmr, 6),
            "fnmr_ci95": [fnmr.low, fnmr.high],  # type: ignore[union-attr]
        }
    )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--people", type=int, default=20)
    parser.add_argument("--takes", type=int, default=3)
    parser.add_argument("--target-fmr", type=float, default=0.001)
    parser.add_argument("--n-boot", type=int, default=500)
    args = parser.parse_args(argv)
    if not 3 <= args.people <= 200 or not 2 <= args.takes <= 10:
        parser.error("--people 3..200, --takes 2..10")
    codes, failed = synthetic_codes(args.people, args.takes)
    comparisons, no_decision = compare_all(codes)
    out = {
        "task": "P7-T7",
        "evidence": "synthetic",
        "subjects_requested": args.people,
        "takes": args.takes,
        "failure_to_enrol": failed,
        "no_decision": no_decision,
        **report(comparisons, args.target_fmr, args.n_boot),
    }
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
