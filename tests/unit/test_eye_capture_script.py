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
    assert exp.controls() == {"AeEnable": False, "ExposureTime": 8000, "AnalogueGain": 1.0}


def test_overlay_is_half_size_colour() -> None:
    view = ec.overlay(np.zeros((864, 1536), np.uint8), "exp 16 ms", recording=True)
    assert view.shape == (432, 768, 3)


def test_a_toggles_auto_exposure_and_manual_keys_end_it() -> None:
    exp = ec.Exposure(exposure_us=16000, gain=8.0, max_exposure_us=16166, auto=True)
    assert exp.controls() == {"AeEnable": True}
    # While AE is on the values follow what the camera chose (frame metadata).
    exp.follow({"ExposureTime": 9000, "AnalogueGain": 3.2})
    assert (exp.exposure_us, exp.gain) == (9000, 3.2)
    assert exp.key("E")  # a manual key switches AE off and starts from those values
    assert not exp.auto and exp.exposure_us == 11251
    assert exp.controls() == {"AeEnable": False, "ExposureTime": 11251, "AnalogueGain": 3.2}
    exp.follow({"ExposureTime": 100, "AnalogueGain": 1.0})  # ignored with AE off
    assert exp.exposure_us == 11251
    assert exp.key("A") and exp.auto
    assert exp.key("a") and not exp.auto


def test_follow_clamps_odd_metadata() -> None:
    exp = ec.Exposure(exposure_us=1000, gain=2.0, max_exposure_us=16000, auto=True)
    exp.follow({"ExposureTime": 10**7, "AnalogueGain": 99.0})
    assert (exp.exposure_us, exp.gain) == (16000, 16.0)
    exp.follow({"ExposureTime": True, "AnalogueGain": "x"})  # not numbers: unchanged
    assert (exp.exposure_us, exp.gain) == (16000, 16.0)


def test_controls_from_the_keys_are_valid_camera_controls() -> None:
    from iriskey.camera.controls import validate_controls

    exp = ec.Exposure(exposure_us=8000, gain=2.0, max_exposure_us=16000, auto=True)
    for ch in "AEGAae":
        exp.key(ch)
        assert validate_controls(exp.controls()) == exp.controls()


def test_burst_settings_summary_from_metadata() -> None:
    assert ec.metadata_settings({"ExposureTime": 16000, "AnalogueGain": 4}) == (16000.0, 4.0)
    assert ec.metadata_settings({"ExposureTime": 16000}) is None
    summary = ec.settings_summary([(8000.0, 2.0), (12000.0, 4.0), (10000.0, 3.0)])
    assert summary["samples"] == 3
    assert summary["exposure_us_median"] == 10000.0
    assert (summary["exposure_us_min"], summary["exposure_us_max"]) == (8000.0, 12000.0)
    assert summary["gain_median"] == 3.0
    assert ec.settings_summary([])["samples"] == 0


def test_capture_gaps_count_frames_the_sensor_made_but_the_capture_lost() -> None:
    period = 1e9 / 60
    gaps = ec.CaptureGaps(period)
    # The window sees every 3rd delivered frame; between delivered 6 and 9 the sensor
    # made 5 frames (2 lost by the capture).
    for index, sensor_frame in [(0, 0), (3, 3), (6, 6), (9, 11), (12, 14)]:
        gaps.add(index, int(1_000_000 + sensor_frame * period))
    report = gaps.report()
    assert report["capture_lost"] == 2
    assert report["sensor_frames"] == 14
    assert report["delivered_fps"] == pytest.approx(12 / (14 / 60), rel=1e-3)
    assert report["lost_pct"] == pytest.approx(100 * 2 / 14, abs=0.01)


def test_capture_gaps_with_no_frames() -> None:
    assert ec.CaptureGaps(1e9 / 60).report()["sensor_frames"] == 0


def test_overlay_scale() -> None:
    view = ec.overlay(np.zeros((864, 1536), np.uint8), "x", recording=False, scale=4)
    assert view.shape == (216, 384, 3)


def test_the_measure_scratch_folder_is_removed_when_the_session_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Code review: an error after mkdtemp (here: no camera) left a hidden folder with a
    sealed burst in the data root, outside every subject."""
    from iriskey.core.secret_file import create_secret_file

    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    keys = tmp_path / "keys"
    create_secret_file(keys / "data.key")
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(f"data_dir: {data.as_posix()}\nkeys_dir: {keys.as_posix()}\n", "utf-8")

    def no_camera(*a: object, **k: object) -> None:
        assert any(p.name.startswith(".measure-") for p in data.iterdir())  # created
        raise RuntimeError("no camera")

    import iriskey.camera.picamera2_source as p2s

    monkeypatch.setattr(p2s, "Picamera2Source", no_camera)
    with pytest.raises(RuntimeError, match="no camera"):
        ec.main(["--measure", "10", "--measure-burst", "--config", str(cfg)])
    assert list(data.iterdir()) == []
