"""Camera controls at run time (P2-T2, A11 ControlCapable). Evidence: synthetic.

``validate_controls`` (allow-list and ranges), ``CaptureManager.set_controls`` (runs on
the capture thread, reports the last frame read before the change and the first frame
the measured delay says is affected) and ``Picamera2Source.set_controls`` (fake camera).
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Mapping

import pytest

from iriskey.camera.capabilities import CapabilityError, ControlCapable
from iriskey.camera.capture import CaptureManager
from iriskey.camera.controls import (
    CONTROL_DELAY_FRAMES,
    MEASURED_BUFFERS,
    ControlRequest,
    control_delay_frames,
    validate_controls,
)
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.bus import FrameBus
from iriskey.core.frame import Frame


@pytest.mark.parametrize(
    "controls",
    [
        {"ExposureTime": 2000},
        {"AnalogueGain": 4.0},
        {"LensPosition": 0.0},
        {"LensPosition": 32.0, "AnalogueGain": 1.0, "ExposureTime": 100},
    ],
)
def test_valid_controls_pass(controls: dict[str, float]) -> None:
    assert validate_controls(controls) == controls


@pytest.mark.parametrize(
    "controls",
    [
        {"AeEnable": True},
        {"AeEnable": False, "ExposureTime": 8000, "AnalogueGain": 4.0},
        {"AeEnable": True, "LensPosition": 7.74},
    ],
)
def test_auto_exposure_switches_pass(controls: dict[str, object]) -> None:
    clean = validate_controls(controls)
    assert clean == controls
    if "AeEnable" in controls:
        assert clean["AeEnable"] is controls["AeEnable"]


def test_exposure_becomes_an_int() -> None:
    assert validate_controls({"ExposureTime": 2000.0}) == {"ExposureTime": 2000}


@pytest.mark.parametrize(
    ("controls", "match"),
    [
        ({}, "at least one"),
        ({"AeEnable": 1}, "True or False"),  # switches must be real bools
        ({"AwbEnable": False}, "not allowed"),  # Y-only pipeline: no white balance
        ({"AeEnable": True, "ExposureTime": 2000}, "ignored with AeEnable"),
        ({"AeEnable": True, "AnalogueGain": 2.0}, "ignored with AeEnable"),
        ({"AfMode": 2}, "not allowed"),  # autofocus stays off
        ({"ScalerCrop": (0, 0, 10, 10)}, "not allowed"),
        ({"ExposureTime": 0}, "ExposureTime"),
        ({"ExposureTime": 2000.5}, "ExposureTime"),
        ({"ExposureTime": 10**7}, "ExposureTime"),
        ({"AnalogueGain": 0.5}, "AnalogueGain"),
        ({"AnalogueGain": 16.5}, "AnalogueGain"),
        ({"AnalogueGain": math.nan}, "AnalogueGain"),
        ({"LensPosition": -0.1}, "LensPosition"),
        ({"LensPosition": math.inf}, "LensPosition"),
        ({"LensPosition": True}, "LensPosition"),
        ({"LensPosition": "8"}, "LensPosition"),
    ],
)
def test_invalid_controls_are_refused(controls: dict[str, object], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        validate_controls(controls)  # type: ignore[arg-type]


def test_every_allowed_control_has_a_measured_delay() -> None:
    assert set(CONTROL_DELAY_FRAMES) == {
        "ExposureTime",
        "AnalogueGain",
        "LensPosition",
        "AeEnable",
    }
    assert all(isinstance(v, int) and v >= 1 for v in CONTROL_DELAY_FRAMES.values())


def test_delays_are_the_p2t2_measurements() -> None:
    """P2-T2, physical camera, eye-60, 50 steps each (docs/reports/p2-t2.md)."""
    measured = {
        k: CONTROL_DELAY_FRAMES[k] for k in ("ExposureTime", "AnalogueGain", "LensPosition")
    }
    assert measured == {"ExposureTime": 11, "AnalogueGain": 12, "LensPosition": 14}
    # The switches are not measured: assumed like ExposureTime (metadata is the truth).
    assert CONTROL_DELAY_FRAMES["AeEnable"] == CONTROL_DELAY_FRAMES["ExposureTime"]


@pytest.mark.parametrize(
    "buffers, expected",
    [
        (6, {"ExposureTime": 11, "AnalogueGain": 12, "LensPosition": 14}),
        (3, {"ExposureTime": 8, "AnalogueGain": 9, "LensPosition": 11}),
    ],
)
def test_delay_follows_the_buffer_count(buffers: int, expected: dict[str, int]) -> None:
    # Each queued buffer is one request in front of the change (ISSUE-035).
    assert {k: control_delay_frames(k, buffers) for k in expected} == expected


@pytest.mark.parametrize("buffers", [1, 99, True])
def test_delay_buffer_count_is_validated(buffers: object) -> None:
    with pytest.raises(ValueError, match="buffer"):
        control_delay_frames("ExposureTime", buffers)  # type: ignore[arg-type]


def test_the_table_matches_the_eye_tracking_profiles() -> None:
    """CONTROL_DELAY_FRAMES (used by ControlRequest) is for MEASURED_BUFFERS; changing a
    live-control profile's buffer_count needs the table (or a re-measure) too."""
    from iriskey.camera.profiles import load_profile

    for name in ("eye-60", "eye-120", "wide-56"):
        assert load_profile(name).buffer_count == MEASURED_BUFFERS, name


class ControlSource(SyntheticSource):
    """Synthetic source whose metadata shows a control ``delay`` frames after the call."""

    def __init__(self, delay: int = 2) -> None:
        super().__init__(16, 8, 120.0, realtime=True)
        self.delay = delay
        self.calls: list[tuple[str, dict[str, float]]] = []
        self.applied: dict[str, float] = {"ExposureTime": 4000}
        self._pending: list[tuple[int, dict[str, float]]] = []
        self._reads = 0

    def set_controls(self, controls: Mapping[str, float]) -> None:
        self.calls.append((threading.current_thread().name, dict(controls)))
        self._pending.append((self._reads + self.delay, dict(controls)))

    def read(self, timeout: float | None = None) -> Frame:
        frame = super().read(timeout)
        due = [c for at, c in self._pending if at <= self._reads]
        self._pending = [(at, c) for at, c in self._pending if at > self._reads]
        for c in due:
            self.applied.update(c)
        self._reads += 1
        meta = {**frame.metadata, **self.applied}
        return Frame(frame.index, frame.sensor_ts_ns, frame.pixels, meta)


def test_set_controls_runs_on_the_capture_thread_and_reports_the_frame() -> None:
    source = ControlSource()
    assert isinstance(source, ControlCapable)
    seen: list[Frame] = []
    with source:
        manager = CaptureManager(source, FrameBus(), on_frame=seen.append)
        manager.start()
        try:
            deadline = time.monotonic() + 2
            while len(seen) < 5 and time.monotonic() < deadline:
                time.sleep(0.01)
            request = manager.set_controls({"ExposureTime": 2000})
            time.sleep(0.2)
        finally:
            manager.stop()
    assert isinstance(request, ControlRequest)
    assert source.calls == [("iriskey-capture", {"ExposureTime": 2000})]
    before = next(f for f in seen if f.index == request.after_index)
    assert before.sensor_ts_ns == request.after_ts_ns
    assert before.metadata["ExposureTime"] == 4000
    assert request.effective_index == request.after_index + CONTROL_DELAY_FRAMES["ExposureTime"]
    first_new = next(f for f in seen if f.metadata["ExposureTime"] == 2000)
    assert first_new.index > request.after_index


def test_effective_index_uses_the_slowest_control() -> None:
    request = ControlRequest.after(10, 123, {"ExposureTime": 1, "LensPosition": 2.0})
    slowest = max(CONTROL_DELAY_FRAMES["ExposureTime"], CONTROL_DELAY_FRAMES["LensPosition"])
    assert request.effective_index == 10 + slowest


def test_set_controls_validates_before_touching_the_camera() -> None:
    source = ControlSource()
    with source:
        manager = CaptureManager(source, FrameBus())
        manager.start()
        try:
            with pytest.raises(ValueError, match="not allowed"):
                manager.set_controls({"AfMode": 2})
        finally:
            manager.stop()
    assert source.calls == []


def test_a_source_without_controls_is_a_capability_error() -> None:
    source = SyntheticSource(16, 8, 120.0, realtime=True)
    with source:
        manager = CaptureManager(source, FrameBus())
        manager.start()
        try:
            with pytest.raises(CapabilityError, match="controls"):
                manager.set_controls({"ExposureTime": 2000})
            assert manager.running  # the camera itself is fine
        finally:
            manager.stop()


def test_set_controls_before_the_first_frame_has_no_after_frame() -> None:
    request = ControlRequest.after(None, None, {"AnalogueGain": 2.0})
    assert request.after_index is None
    assert request.effective_index == CONTROL_DELAY_FRAMES["AnalogueGain"] - 1


def test_a_request_with_an_unmeasured_switch_is_marked_estimated() -> None:
    assert ControlRequest.after(1, 2, {"ExposureTime": 100}).estimated is False
    assert ControlRequest.after(1, 2, {"AeEnable": True}).estimated is True
