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
    assert out["min_fmr_shown"] == pytest.approx(3 / 24, abs=1e-6)
    low, high = out["eer_ci95"]
    assert low <= high
    # Code review: 24 impostor comparisons cannot show FMR 0.001: no threshold reported.
    assert out["threshold"] is None and "3/n" in out["threshold_refused"]


def test_a_demonstrable_target_gives_a_threshold_with_intervals(capsys) -> None:  # type: ignore[no-untyped-def]
    assert ie.main(["--people", "5", "--takes", "2", "--n-boot", "20", "--target-fmr", "0.1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["threshold"] is not None
    for key in ("threshold_ci95", "fnmr_ci95"):
        low, high = out[key]
        assert low <= high
    text = json.dumps(out)
    assert "p000" not in text  # no subject names, only counts and rates


@pytest.mark.parametrize("argv", [["--people", "2"], ["--takes", "1"]])
def test_arguments_are_checked(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        ie.main(argv)
