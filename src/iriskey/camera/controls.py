"""Camera controls that may change while capturing (P2-T2, A11 ``ControlCapable``).

Allowed at run time: ``ExposureTime``, ``AnalogueGain``, ``LensPosition`` (numbers) and
the switch ``AeEnable`` (bool, Sprint 7 follow-up: auto exposure for the eye tools, A20;
``AwbEnable`` is not allowed: the pipeline is Y-only). Autofocus stays off and nothing
else is passed to libcamera.
``validate_controls`` checks names, types and ranges before anything reaches the camera;
a manual ``ExposureTime``/``AnalogueGain`` together with ``AeEnable: True`` is refused
(libcamera would ignore the manual values, so the request would lie).

``CONTROL_DELAY_FRAMES``: how many **sensor frames** after the change the first affected
frame comes (1 = the next frame). libcamera has no sensor-delay data for imx708_noir
(ISSUE-006), so these are measured on the physical camera by P2-T2
(``scripts/control_latency.py``, ``docs/reports/p2-t2.md``) and used by
``CaptureManager.set_controls`` to say from which frame a change is in effect. With
dropped frames, delivered indices run behind sensor frames: compare sensor timestamps,
or use a profile without drops (``eye-60``, D18).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from iriskey.camera.profiles import BUFFER_RANGE

# name -> (low, high); ExposureTime in microseconds (int), the others float.
CONTROL_RANGES: dict[str, tuple[float, float]] = {
    "ExposureTime": (1, 1_000_000),
    "AnalogueGain": (1.0, 16.0),
    "LensPosition": (0.0, 32.0),
}

# Measured by P2-T2 (physical camera, eye-60, 50 steps per control, 0 drops): the delay
# is buffer_count + a fixed offset, because every queued buffer is one request in front
# of the change (ISSUE-035). 6 buffers: 11 / 12 / 14 frames; 3 buffers: 8 / 9 / 11, every
# step the same. Exposure and gain show in the image on the same frame as in the
# metadata; the lens image starts to change 1-2 frames before the metadata reports the
# new LensPosition, so the metadata frame (lens in place) is used.
CONTROL_DELAY_OFFSET: dict[str, int] = {
    "ExposureTime": 5,
    "AnalogueGain": 6,
    "LensPosition": 8,
}
# Not measured (no P2-T2 run for the switches): assumed like ExposureTime. With AE on the
# frame metadata shows what the camera chose, so code reads the metadata, never this delay.
CONTROL_DELAY_OFFSET["AeEnable"] = CONTROL_DELAY_OFFSET["ExposureTime"]
BOOL_CONTROLS = frozenset({"AeEnable"})
MEASURED_CONTROLS = frozenset(CONTROL_RANGES)  # P2-T2; the others are estimated
MANUAL_EXPOSURE = frozenset({"ExposureTime", "AnalogueGain"})
MEASURED_BUFFERS = 6  # buffer_count of the live-control profiles (eye-60, eye-120, wide-56)


def control_delay_frames(name: str, buffer_count: int) -> int:
    """Sensor frames until ``name`` takes effect with ``buffer_count`` buffers."""
    low, high = BUFFER_RANGE
    if isinstance(buffer_count, bool) or not isinstance(buffer_count, int):
        raise ValueError(f"buffer_count must be an int, got {buffer_count!r}")
    if not low <= buffer_count <= high:
        raise ValueError(f"buffer_count must be in {low}..{high}, got {buffer_count}")
    return buffer_count + CONTROL_DELAY_OFFSET[name]


# Used by ControlRequest (the live-control profiles all have MEASURED_BUFFERS buffers;
# full-14 has 3, so for it this is 3 frames late, i.e. on the safe side).
CONTROL_DELAY_FRAMES: dict[str, int] = {
    name: control_delay_frames(name, MEASURED_BUFFERS) for name in CONTROL_DELAY_OFFSET
}


def validate_controls(controls: Mapping[str, object]) -> dict[str, float]:
    """Return a clean copy (ExposureTime as int, switches as bool) or raise ValueError."""
    if not isinstance(controls, Mapping) or not controls:
        raise ValueError("give at least one control")
    clean: dict[str, float] = {}
    for name, value in controls.items():
        if name in BOOL_CONTROLS:
            if not isinstance(value, bool):
                raise ValueError(f"{name} must be True or False, got {value!r}")
            clean[name] = value
            continue
        if name not in CONTROL_RANGES:
            allowed = sorted(set(CONTROL_RANGES) | BOOL_CONTROLS)
            raise ValueError(f"control {name!r} is not allowed (allowed: {allowed})")
        low, high = CONTROL_RANGES[name]
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        ok = ok and math.isfinite(value) and low <= value <= high  # type: ignore[arg-type]
        if name == "ExposureTime":
            ok = ok and float(value).is_integer()  # type: ignore[arg-type]
        if not ok:
            raise ValueError(f"{name} must be a number in [{low}, {high}], got {value!r}")
        clean[name] = int(value) if name == "ExposureTime" else float(value)  # type: ignore[arg-type]
    if clean.get("AeEnable") is True and ({"ExposureTime", "AnalogueGain"} & set(clean)):
        raise ValueError("ExposureTime/AnalogueGain are ignored with AeEnable=True: send one")
    return clean


@dataclass(frozen=True)
class ControlRequest:
    """Where a control change sits in the frame sequence.

    ``after_index`` / ``after_ts_ns``: the last frame read before the change (None if no
    frame was read yet). ``effective_index``: the first delivered frame the measured
    delay says shows every requested control (exact when no frame is dropped).
    """

    after_index: int | None
    after_ts_ns: int | None
    controls: Mapping[str, float]
    effective_index: int
    estimated: bool = False  # True if a control's delay was not measured (AeEnable)

    @classmethod
    def after(
        cls, index: int | None, ts_ns: int | None, controls: Mapping[str, float]
    ) -> ControlRequest:
        delay = max(CONTROL_DELAY_FRAMES[name] for name in controls)
        base = -1 if index is None else index
        estimated = any(name not in MEASURED_CONTROLS for name in controls)
        return cls(index, ts_ns, dict(controls), base + delay, estimated)
