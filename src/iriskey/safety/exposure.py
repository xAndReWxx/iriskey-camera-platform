"""ICNIRP 2013 exposure limits for a near-infrared lamp near the eye (S8-T6).

Source: ICNIRP, *Guidelines on limits of exposure to incoherent visible and infrared
radiation*, Health Physics 105(1):74-96 (2013), with its errata. Read on 2026-12-22.

* Cornea and lens, 780 nm to 3 um: eq. 20 and 21, page 88. The paper allows infrared
  LEDs to be counted with a factor of 0.3 (eq. 19). It is **not** used here, so the
  result is stricter than the paper asks for.
* Retina, weak visual stimulus (the eye does not close or look away, 7 mm pupil): eq. 8
  and 9, page 86. **Eq. 9 is misprinted in the paper; the errata give 6300 / alpha.**
* Weighting R(lambda) = 10^((700 - lambda) / 500) for 700 to 1050 nm: table 2, page 84.
* Radiance is averaged over 11 mrad, and alpha is at least 11 mrad: page 86.

This file only calculates. It approves nothing and switches nothing: the approval is the
signed document ``docs/safety/ir-exposure.md`` (``iriskey.safety.ir``).
"""

from __future__ import annotations

import math

MARGIN = 10.0  # project rule (P6-T1): stay 10 times below every limit
AVERAGING_ANGLE = 0.011  # rad
ALPHA_MAX = 0.1  # rad, for 0.25 s and longer
WAVELENGTH_NM = 850.0
# Light at the closest place an eye can reach, all lamps together, that keeps both limits
# with the margin even if the light never goes off (W/m2). 10 W/m2 = 1 mW/cm2.
TARGET_IRRADIANCE = 10.0


def _positive(value: float, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{what} must be a number")
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{what} must be a finite number > 0")
    return float(value)


def cornea_limit(seconds: float) -> float:
    """Highest irradiance on the cornea (W/m2), without the margin."""
    t = _positive(seconds, "seconds")
    return 100.0 if t >= 1000.0 else 18_000.0 * t**-0.75


def r_weight(wavelength_nm: float) -> float:
    w = _positive(wavelength_nm, "wavelength")
    if not 700.0 <= w <= 1050.0:
        raise ValueError("the weighting is only defined here for 700 to 1050 nm")
    return 10.0 ** ((700.0 - w) / 500.0)


def _angle(source_angle: float) -> float:
    return min(max(_positive(source_angle, "source angle"), AVERAGING_ANGLE), ALPHA_MAX)


def retina_limit(seconds: float, source_angle: float) -> float:
    """Highest weighted radiance (W/m2/sr), without the margin. Below 0.25 s the 0.25 s
    value is used (stricter)."""
    t = max(_positive(seconds, "seconds"), 0.25)
    alpha = _angle(source_angle)
    return 6300.0 / alpha if t >= 100.0 else 2.0e4 * t**-0.25 / alpha


def retina_irradiance(
    seconds: float,
    source_angle: float = AVERAGING_ANGLE,
    wavelength_nm: float = WAVELENGTH_NM,
) -> float:
    """The retina limit as irradiance at the eye (W/m2), without the margin, for an evenly
    bright round source. A point-like source is the worst case, so it is the default when
    the source size is not known."""
    alpha = _angle(source_angle)
    solid_angle = math.pi / 4.0 * alpha**2
    return retina_limit(seconds, alpha) * solid_angle / r_weight(wavelength_nm)


def allowed_irradiance(seconds: float) -> float:
    """Stricter of both limits, with the margin, for light that is on for ``seconds``."""
    return min(cornea_limit(seconds), retina_irradiance(seconds)) / MARGIN


def longest_time(irradiance: float) -> float:
    """Longest uninterrupted time (s) at this irradiance with the margin; ``inf`` when it
    may stay on, 0 when even 0.25 s is too long."""
    e = _positive(irradiance, "irradiance")
    if e <= allowed_irradiance(1000.0):
        return math.inf
    if e > allowed_irradiance(0.25):
        return 0.0
    low, high = 0.25, 1000.0  # allowed_irradiance falls with time
    for _ in range(80):
        middle = math.sqrt(low * high)
        if allowed_irradiance(middle) >= e:
            low = middle
        else:
            high = middle
    return low


def irradiance_from_meter(milliwatts: float, opening_mm: float) -> float:
    """Power on the meter's round opening, as W/m2."""
    power = _positive(milliwatts, "power") / 1000.0
    radius = _positive(opening_mm, "opening") / 2000.0
    return power / (math.pi * radius**2)
