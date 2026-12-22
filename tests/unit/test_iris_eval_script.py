"""P7-T7 script on a tiny synthetic set: numbers only, n reported with every rate.
Evidence: synthetic."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("cv2")

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "iris_eval.py"
spec = importlib.util.spec_from_file_location("iris_eval", SCRIPT)
assert spec is not None and spec.loader is not None
ie = importlib.util.module_from_spec(spec)
sys.modules["iris_eval"] = ie
spec.loader.exec_module(ie)


def test_a_small_synthetic_run(capsys) -> None:  # type: ignore[no-untyped-def]
    assert ie.main(["--people", "4", "--takes", "2", "--n-boot", "20"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["evidence"] == "synthetic"
    assert out["genuine"] == 4 and out["impostor"] == 24  # C(8,2) - 4
    assert out["failure_to_enrol"] == 0 and out["no_decision"] == 0
    assert out["genuine_hd_max"] < out["impostor_hd_min"]
    # ISSUE-070: 4 people are 6 pairs, not 24 independent trials: 1 - 0.05^(1/6).
    assert out["impostor_pairs"] == 6
    assert out["min_fmr_shown"] == pytest.approx(0.393, abs=1e-3)
    low, high = out["eer_ci95"]
    assert low <= high
    # Code review: this cannot show FMR 0.001: no threshold reported.
    assert out["threshold"] is None and "3/n" in out["threshold_refused"]


def test_a_demonstrable_target_gives_a_threshold_with_intervals(capsys) -> None:  # type: ignore[no-untyped-def]
    # 5 people are 10 pairs. The old test asked for 0.1, from 40 comparisons counted as
    # independent; 10 pairs show 0.26 at best (ISSUE-070).
    args = ["--people", "5", "--takes", "2", "--n-boot", "20", "--target-fmr"]
    assert ie.main([*args, "0.3"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["threshold"] is not None and out["impostor_pairs"] == 10
    assert out["threshold"] < out["impostor_hd_min"] and out["false_match_pairs"] == 0
    assert out["fmr_upper95"] <= 0.3
    low, high = out["fnmr_ci95"]
    assert low <= out["fnmr_at_threshold"] <= high
    text = json.dumps(out)
    assert "p000" not in text  # no subject names, only counts and rates


@pytest.mark.parametrize("argv", [["--people", "2"], ["--takes", "1"]])
def test_arguments_are_checked(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        ie.main(argv)
