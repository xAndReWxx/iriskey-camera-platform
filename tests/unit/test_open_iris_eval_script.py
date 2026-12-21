"""P7-T2 script: without open-iris it records "not run" (installs nothing) and still
measures the baseline. Evidence: synthetic."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("cv2")

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "open_iris_eval.py"
spec = importlib.util.spec_from_file_location("open_iris_eval", SCRIPT)
assert spec is not None and spec.loader is not None
oie = importlib.util.module_from_spec(spec)
sys.modules["open_iris_eval"] = oie
spec.loader.exec_module(oie)


def test_missing_open_iris_is_reported_not_run(monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(oie.importlib.util, "find_spec", lambda name: None)
    assert oie.main(["--people", "2"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["open_iris"]["status"] == "not run"
    assert report["evidence"] == "synthetic"
    base = report["baseline"]
    assert base["segmentation_failed"] == 0
    assert base["genuine_hd"]["max"] < base["impostor_hd"]["min"]


def test_people_argument_is_checked() -> None:
    with pytest.raises(SystemExit):
        oie.main(["--people", "1"])
