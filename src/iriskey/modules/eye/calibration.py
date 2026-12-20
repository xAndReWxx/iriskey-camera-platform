"""P5-T3: pixel → millimetre scale for pupil and iris sizes.

Two sources, and every result says which one it used:

- ``configured``: a px/mm value measured on the rig (a printed target, P5-T3 / P2-T4)
  and set in the module settings;
- ``calculated``: from the distance and the camera's field of view (66° across the
  full sensor; the 1536-wide eye modes use the central 2/3 of the sensor width), as in
  ``docs/reports/p2-t3.md``. Until a target is measured (cut by D19) this is the scale
  in use: mm values are then **estimates** (distance error → same relative error).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

HFOV_DEG = 66.0  # Camera Module 3, full sensor width
SENSOR_SHARE = {1536: 2 / 3, 2304: 1.0, 4608: 1.0}  # share of the sensor width per mode
MIN_DISTANCE_MM, MAX_DISTANCE_MM = 50.0, 400.0


@dataclass(frozen=True)
class Scale:
    px_per_mm: float
    source: str  # "configured" or "calculated"


def scale_for(width: int, distance_mm: float, px_per_mm: float = 0.0) -> Scale:
    """The scale for a frame ``width`` px wide at ``distance_mm``; a configured
    ``px_per_mm`` (> 0) wins."""
    if not math.isfinite(px_per_mm) or px_per_mm < 0:
        raise ValueError("px_per_mm must be >= 0 (0 = calculate)")
    if px_per_mm > 0:
        return Scale(float(px_per_mm), "configured")
    if width not in SENSOR_SHARE:
        raise ValueError(f"no field of view known for a {width} px wide mode")
    if not MIN_DISTANCE_MM <= distance_mm <= MAX_DISTANCE_MM:
        raise ValueError(f"distance_mm must be {MIN_DISTANCE_MM:g}..{MAX_DISTANCE_MM:g}")
    field_mm = 2 * distance_mm * math.tan(math.radians(HFOV_DEG / 2)) * SENSOR_SHARE[width]
    return Scale(round(width / field_mm, 3), "calculated")
