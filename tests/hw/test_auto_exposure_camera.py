"""Auto exposure on the physical camera (Sprint 7 follow-up). Evidence: physical camera.

Checks that Picamera2 0.3.39 / libcamera accept the value types ``validate_controls``
lets through (``AeEnable`` as a bool) and that the frame metadata reports the exposure
and gain the camera chose. **No person in front of the camera** (any scene works: the
test asserts ranges, not values). No frame is written to disk; only numbers are printed.
"""

from __future__ import annotations

import statistics

import pytest

from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile

SETTLE = 40  # > the largest control delay (14 frames with 6 buffers) plus AE settling


def _read(source: Picamera2Source, count: int) -> list[dict[str, float]]:
    out = []
    for _ in range(count):
        m = source.read(timeout=2.0).metadata
        out.append(
            {
                "exp": float(m["ExposureTime"]),
                "gain": float(m["AnalogueGain"]),
                "lens": float(m["LensPosition"]),
            }
        )
    return out


@pytest.mark.hw
def test_auto_exposure_runs_and_can_be_switched_off_and_on() -> None:
    profile = load_profile("eye-60-auto")
    period_us = 1e6 / profile.fps
    with owned_camera(Picamera2Source(profile)) as source:
        auto = _read(source, SETTLE)[-10:]
        source.set_controls({"AeEnable": False, "ExposureTime": 2000, "AnalogueGain": 2.0})
        manual = _read(source, SETTLE)[-10:]
        source.set_controls({"AeEnable": True})
        again = _read(source, SETTLE)[-10:]

    for row in auto + again:
        assert 0 < row["exp"] <= period_us + 100, row  # AE stays inside the frame period
        assert 1.0 <= row["gain"] <= 16.0, row
    assert all(abs(r["lens"] - 7.74) < 0.5 for r in auto), auto
    # Manual values took effect (exposure quantised to sensor lines). Gain 2, not 1:
    # the imx708 reports at least ~1.12 (its lowest analogue gain), see ISSUE-055.
    assert all(abs(r["exp"] - 2000) <= 100 for r in manual), manual
    assert all(abs(r["gain"] - 2.0) <= 0.1 for r in manual), manual
    print(
        "auto exposure (physical camera, no person): "
        f"auto exp {statistics.median(r['exp'] for r in auto):.0f} us "
        f"gain {statistics.median(r['gain'] for r in auto):.2f}; "
        f"after re-enable exp {statistics.median(r['exp'] for r in again):.0f} us "
        f"gain {statistics.median(r['gain'] for r in again):.2f}"
    )
