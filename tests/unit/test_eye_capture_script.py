"""P5-T5 capture tool: brightness keys stay inside the mode's limits; the view is
display-only. Evidence: synthetic."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "eye_capture.py"
spec = importlib.util.spec_from_file_location("eye_capture", SCRIPT)
assert spec is not None and spec.loader is not None
ec = importlib.util.module_from_spec(spec)
sys.modules["eye_capture"] = ec
spec.loader.exec_module(ec)


def test_exposure_keys_stay_within_the_frame_period() -> None:
    exp = ec.Exposure(exposure_us=16000, gain=8.0, max_exposure_us=16166)
    for _ in range(10):
        exp.key("E")
    assert exp.exposure_us == 16166
    for _ in range(100):
        exp.key("e")
    assert exp.exposure_us == 100
    assert not exp.key("x")


def test_gain_keys_step_through_the_allowed_range() -> None:
    exp = ec.Exposure(exposure_us=8000, gain=8.0, max_exposure_us=16000)
    assert exp.key("G") and exp.gain == 11.0
    for _ in range(10):
        exp.key("G")
    assert exp.gain == 16.0
    for _ in range(20):
        exp.key("g")
    assert exp.gain == 1.0
    assert exp.controls() == {"ExposureTime": 8000, "AnalogueGain": 1.0}


def test_overlay_is_half_size_colour() -> None:
    view = ec.overlay(np.zeros((864, 1536), np.uint8), "exp 16 ms", recording=True)
    assert view.shape == (432, 768, 3)
