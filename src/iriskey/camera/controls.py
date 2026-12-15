"""Camera controls that may change while capturing (P2-T2, A11 ``ControlCapable``).

Only three controls are allowed at run time; auto exposure and autofocus stay off (the
profiles fix them), and nothing else is passed to libcamera. ``validate_controls``
checks names, types and ranges before anything reaches the camera.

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

# name -> (low, high); ExposureTime in microseconds (int), the others float.
CONTROL_RANGES: dict[str, tuple[float, float]] = {
    "ExposureTime": (1, 1_000_000),
    "AnalogueGain": (1.0, 16.0),
    "LensPosition": (0.0, 32.0),
}

# Provisional (libcamera's assumed defaults) until the P2-T2 numbers replace them.
CONTROL_DELAY_FRAMES: dict[str, int] = {
    "ExposureTime": 2,
    "AnalogueGain": 2,
    "LensPosition": 2,
}


def validate_controls(controls: Mapping[str, object]) -> dict[str, float]:
    """Return a clean copy (ExposureTime as int) or raise ValueError."""
    if not isinstance(controls, Mapping) or not controls:
        raise ValueError("give at least one control")
    clean: dict[str, float] = {}
    for name, value in controls.items():
        if name not in CONTROL_RANGES:
            raise ValueError(f"control {name!r} is not allowed (allowed: {sorted(CONTROL_RANGES)})")
        low, high = CONTROL_RANGES[name]
        ok = isinstance(value, int | float) and not isinstance(value, bool)
        ok = ok and math.isfinite(value) and low <= value <= high  # type: ignore[arg-type]
        if name == "ExposureTime":
            ok = ok and float(value).is_integer()  # type: ignore[arg-type]
        if not ok:
            raise ValueError(f"{name} must be a number in [{low}, {high}], got {value!r}")
        clean[name] = int(value) if name == "ExposureTime" else float(value)  # type: ignore[arg-type]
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

    @classmethod
    def after(
        cls, index: int | None, ts_ns: int | None, controls: Mapping[str, float]
    ) -> ControlRequest:
        delay = max(CONTROL_DELAY_FRAMES[name] for name in controls)
        base = -1 if index is None else index
        return cls(index, ts_ns, dict(controls), base + delay)
