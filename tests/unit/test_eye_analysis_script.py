"""P5-T5 analysis script: replays a sealed recording through the Sprint 6 eye stages
and prints numbers only. Evidence: synthetic (a sealed recording of P5-T1 eyes)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.core.recording import ReplayWriter  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "eye_analysis.py"
PERIOD = 16_666_667


def _load():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("eye_analysis", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["eye_analysis"] = module
    spec.loader.exec_module(module)
    return module


def _recording(path: Path, key: DataKey, n: int = 40, blink: range = range(15, 20)) -> None:
    with ReplayWriter(path, width=1536, height=864, fps=60.0, key=key) as writer:
        for i in range(n):
            lid = 80.0 if i in blink else None  # lid down over the pupil
            y, _truth = make_eye(EyeParams(seed=i, upper_lid=lid, pupil_center=(768 + i, 432)))
            writer.write(Frame(index=i, sensor_ts_ns=1_000 + i * PERIOD, pixels=y))


def test_analysis_of_a_sealed_recording(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    keys = tmp_path / "keys"
    create_secret_file(keys / "data.key")
    key = DataKey.load(keys / "data.key")
    rec = tmp_path / "burst"
    _recording(rec, key)
    code = _load().main(["--recording", str(rec), "--key-file", str(keys / "data.key")])
    assert code == 0
    out = capsys.readouterr().out
    report = json.loads(out)
    assert report["evidence"] == "replay"
    assert report["frames"] == 40
    assert 80 <= report["found_pct"] < 100  # the blink frames are not found
    assert report["blinks"]["count"] == 1
    assert 50 < report["diameter_px"]["median"] < 62  # synthetic pupil: 56 px
    assert report["timing_ms"]["p95"] > 0
    assert report["quality"]["runs"] > 0
    assert str(tmp_path) not in out  # numbers only: no paths


def test_a_sealed_recording_without_the_right_key_fails_cleanly(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    rec = tmp_path / "burst"
    _recording(rec, DataKey.generate(), n=3, blink=range(0))
    create_secret_file(tmp_path / "other.key")
    code = _load().main(["--recording", str(rec), "--key-file", str(tmp_path / "other.key")])
    assert code == 2
    assert "different key" in capsys.readouterr().err
