"""P5-T5 diagnosis tool (ISSUE-054: it had no test): counts where the detector stops,
numbers only. Evidence: synthetic (P5-T1 eyes, some with hair at the frame edge)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.modules.eye.detector import PupilDetector  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "eye_diagnose.py"
spec = importlib.util.spec_from_file_location("eye_diagnose", SCRIPT)
assert spec is not None and spec.loader is not None
ed = importlib.util.module_from_spec(spec)
sys.modules["eye_diagnose"] = ed
spec.loader.exec_module(ed)

PERIOD = 16_666_667


def _frames(n: int = 20) -> list[Frame]:
    out = []
    for i in range(n):
        if i % 4 == 3:  # every 4th frame: no eye at all
            y = np.full((864, 1536), 110, np.uint8)
        else:
            y, _ = make_eye(EyeParams(seed=i, pupil_center=(700.0 + i, 430.0)))
            y[:60] = 10  # dark hair along the top edge (the P5-T5 failure)
        out.append(Frame(index=i, sensor_ts_ns=1_000 + i * PERIOD, pixels=y))
    return out


def test_diagnose_counts_the_stages() -> None:
    report = ed.diagnose(_frames(), every=1)
    assert report["evidence"] == "replay"
    assert report["frames"] == report["sampled"] == 20
    assert report["stages"]["found"] == 15
    assert sum(report["stages"].values()) == 20
    assert report["found_pct"] == 75.0
    assert report["fps_measured"] == pytest.approx(60.0, abs=0.01)
    assert report["frame_gaps_over_1_5_periods"] == 0
    assert 680 <= report["candidate_x"]["p50"] <= 745  # in the pupil, not the hair
    assert report["coverage_when_found"]["p50"] > 0.9


def test_diagnose_samples_every_nth_frame_and_uses_the_given_detector() -> None:
    det = PupilDetector(min_contrast=100.0)  # nothing is that dark against its surround
    report = ed.diagnose(_frames(10), every=5, detector=det)
    assert report["sampled"] == 2 and report["stages"].get("found", 0) == 0
    assert report["detector"]["min_contrast"] == 100.0


def test_the_report_is_numbers_only() -> None:
    text = json.dumps(ed.diagnose(_frames(4), every=1))
    assert "pixels" not in text and "[[" not in text


@pytest.mark.parametrize("bad", ["1,2,3", "a,b,c,d", "-1,0,10,10"])
def test_roi_argument_is_validated(bad: str) -> None:
    with pytest.raises(SystemExit):
        ed.main(["x", "--roi", bad])
