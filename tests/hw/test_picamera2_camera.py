"""Physical camera test for Picamera2Source (P1-T2). Evidence type: physical camera.

Runs each shipped profile for IRISKEY_HW_SECONDS (default 30) on the Pi camera.
Non-human target only. No frame is written to disk; only numbers are reported.
Run on the Pi with ``-s`` to see the per-mode summary line.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time

import pytest

from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import REQUIRED_METADATA, Picamera2Source
from iriskey.camera.profiles import load_profile

SECONDS = float(os.environ.get("IRISKEY_HW_SECONDS", "30"))
SETTLE_FRAMES = 10  # controls need a few frames to apply (ISSUE-006: delays unverified)

# Readback tolerances: exposure is quantised to whole sensor lines; gain and lens
# position are reported as applied by the sensor/driver.
EXPOSURE_TOL = (0.02, 100)  # 2 % or 100 us, whichever is larger
GAIN_TOL = 0.05  # 5 %
LENS_TOL = 0.5  # dioptres


def _camera_processes() -> list[str]:
    pgrep = shutil.which("pgrep")
    if pgrep is None:
        return []
    # Fixed executable and pattern (camera ownership rule, AGENTS.md rule 7).
    out = subprocess.run(  # noqa: S603
        [pgrep, "-af", "rpicam-|libcamera-"], capture_output=True, text=True, check=False
    )
    return [line for line in out.stdout.splitlines() if "pgrep" not in line]


@pytest.fixture
def free_camera() -> None:
    leftovers = _camera_processes()
    assert not leftovers, f"camera busy: stop these first: {leftovers}"
    yield
    assert not _camera_processes(), "test left a camera process running"


@pytest.mark.hw
@pytest.mark.parametrize("name", ["eye-60", "eye-120", "eye-red", "wide-56", "full-14"])
def test_profile_runs_with_complete_metadata_and_applied_controls(
    name: str, free_camera: None
) -> None:
    profile = load_profile(name)
    period_ns = 1e9 / profile.fps
    stamps: list[int] = []
    readback: list[tuple[int, float, float]] = []
    with owned_camera(Picamera2Source(profile)) as source:
        started = time.monotonic()
        while time.monotonic() - started < SECONDS:
            frame = source.read(timeout=2.0)
            assert frame.pixels.shape == (profile.height, profile.width)
            # read() raises SourceFailedError if any REQUIRED_METADATA key is missing.
            assert all(key in frame.metadata for key in REQUIRED_METADATA)
            stamps.append(frame.sensor_ts_ns)
            if frame.index >= SETTLE_FRAMES:
                m = frame.metadata
                if profile.red_only:  # A39: every colour out is red in; no white balance
                    assert m["ColourCorrectionMatrix"] == pytest.approx([1, 0, 0] * 3, abs=0.01)
                    assert m["ColourGains"] == pytest.approx((1.6, 1.0), abs=0.01)
                readback.append((m["ExposureTime"], m["AnalogueGain"], m["LensPosition"]))
        applied_fps = source.info.fps

    gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    assert all(g > 0 for g in gaps), "sensor timestamps must strictly increase"
    span_s = (stamps[-1] - stamps[0]) / 1e9
    measured_fps = (len(stamps) - 1) / span_s
    expected = round(span_s * 1e9 / period_ns) + 1
    drop_pct = 100.0 * max(0, expected - len(stamps)) / expected
    late = sum(1 for g in gaps if g > 1.5 * period_ns)

    exp_tol = max(EXPOSURE_TOL[0] * profile.exposure_time_us, EXPOSURE_TOL[1])
    bad_exp = [e for e, _, _ in readback if abs(e - profile.exposure_time_us) > exp_tol]
    gain_tol = GAIN_TOL * profile.analogue_gain
    bad_gain = [g for _, g, _ in readback if abs(g - profile.analogue_gain) > gain_tol]
    bad_lens = [p for _, _, p in readback if abs(p - profile.lens_position) > LENS_TOL]
    exp_seen = sorted({e for e, _, _ in readback})[:3]
    gain_seen = sorted({round(g, 3) for _, g, _ in readback})[:3]
    lens_seen = sorted({round(p, 2) for _, _, p in readback})[:3]
    print(
        f"\n[physical camera] {name}: {len(stamps)} frames in {span_s:.1f} s, "
        f"measured {measured_fps:.2f} fps (applied {applied_fps:.2f}), "
        f"drops {drop_pct:.2f} % ({late} gaps > 1.5 periods); "
        f"ExposureTime {exp_seen} (want {profile.exposure_time_us}), "
        f"AnalogueGain {gain_seen} (want {profile.analogue_gain}), "
        f"LensPosition {lens_seen} (want {profile.lens_position})"
    )
    if name == "eye-60":  # D18: the operating rate must be reliable (P2-T1: 0 drops)
        assert drop_pct < 1.0, f"eye-60 dropped {drop_pct:.2f} % of frames"
    assert not bad_exp, f"ExposureTime off: {sorted(set(bad_exp))[:5]}"
    assert not bad_gain, f"AnalogueGain off: {sorted(set(bad_gain))[:5]}"
    assert not bad_lens, f"LensPosition off: {sorted(set(bad_lens))[:5]}"
