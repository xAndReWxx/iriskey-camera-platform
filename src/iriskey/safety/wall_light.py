"""How much infrared can reach an eye? From a lit wall, without a power meter. Numbers only.

A lamp can not give more light than the electrical power it takes: **watts = volts x amperes**.
How that light is spread is seen on a clean white wall: the camera sees which part of all the
light falls on the brightest place. Both together give the **highest possible** irradiance at the
distance of the wall::

    E = watts x (brightest place / sum of all places) / (area of one place) x UNCERTAINTY

On the strict side: no electrical power is counted as heat (a real LED turns about half of it into
heat); light outside the picture or too weak to see is left out of the sum; light that reaches the
border of the picture is taken off the sum but not off the brightest place (somebody's torch, light
that comes back from the room); the lens shading of the camera is only half corrected, so the
border counts less. ``UNCERTAINTY`` covers what the camera can not see: an uneven wall (1.25), the
grey curve (1.04), distances (1.1) and a lamp that is not quite straight (1.05).

It holds for **one** lamp, at the distance of the wall, **not closer**. Two lamps: measure each one
alone and add the two results (their spots lie side by side on a wall, but meet at an eye). It
needs grey levels that are **proportional** to the light (``scripts/ir_wall.py`` loads such a
curve) and checks that with a picture at half the exposure. It approves nothing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from iriskey.safety import exposure as ex

HFOV_DEG = 66.0  # as ``modules.eye.calibration`` (this layer may not import it; a test compares)

UNCERTAINTY = 1.5
PLACE_MM = 5.0  # width of one place; a wide pupil is 7 mm
BLACK = 16.0  # grey level without light: the camera gives 16 to 235
PEAK_LEVEL = 110.0  # the exposure is set to this for the brightest pixels
TOP_LEVEL = 170.0  # brighter: a colour could be clipped, and the result would be too low
MIN_PEAK = 25.0  # above black
SPARE_PIXELS = 3  # so many broken pixels are not looked at
MIN_SHARE, MIN_LEVEL = 0.02, 0.5  # weaker places are not counted
MAX_ROOM = 0.10  # light of the room, as part of the brightest place
CUT_OFF = 0.1  # light at the border of the picture, as part of the brightest place
CENTRE = 0.3  # the brightest place is at most this far from the middle (part of the picture)
STRAIGHT = 0.04  # half the exposure must give half the level, within this
MIN_PLACES = 20  # pixels to compare for that


class WallError(ValueError):
    """The picture can not be used; the text is for the person."""


class NotStraightError(WallError):
    """The grey levels do not follow the light; a darker picture may help."""


@dataclass(frozen=True)
class Spot:
    per_m2: float  # part of all the light that would fall on 1 m2 as bright as the brightest place
    peak: float  # grey level, dark picture taken off
    cut_off: bool  # the beam is wider than the picture; the result is then much too high


def brightest(y: np.ndarray) -> float:
    """The level of the brightest pixels, without a few broken ones."""
    return float(np.partition(y, y.size - 1 - SPARE_PIXELS, axis=None)[-1 - SPARE_PIXELS])


def pixel_mm(width: int, camera_cm: float) -> float:
    return 2 * camera_cm * 10 * math.tan(math.radians(HFOV_DEG / 2)) / width


def _smooth(light: np.ndarray, camera_cm: float) -> np.ndarray:
    size = max(1, round(PLACE_MM / pixel_mm(light.shape[1], camera_cm)))
    return cv2.blur(light.astype(np.float32), (size, size))


def _check_pictures(*pictures: np.ndarray) -> None:
    shape = pictures[0].shape
    if len(shape) != 2 or any(p.shape != shape for p in pictures):
        raise ValueError("pictures of the same size are needed")
    if not all(bool(np.isfinite(p).all()) for p in pictures):
        raise ValueError("a picture has a level that is not a number")


def check_straight(
    lit: np.ndarray, half: np.ndarray, dark: np.ndarray, dark_half: np.ndarray, light_ratio: float
) -> None:
    """``light_ratio``: exposure x gain of ``lit`` / that of ``half``."""
    _check_pictures(lit, half, dark, dark_half)
    if not (math.isfinite(light_ratio) and light_ratio > 1.5):
        raise WallError("The camera did not take the picture at half the exposure.")
    a, b = (
        cv2.blur((p - q).astype(np.float32), (8, 8)) for p, q in ((lit, dark), (half, dark_half))
    )
    peak = float(a.max())
    for low, high in ((0.8, 1.01), (0.25, 0.5)):
        where = (a >= low * peak) & (a <= high * peak)
        if int(where.sum()) < MIN_PLACES:
            raise NotStraightError("I can not check the grey levels in this picture.")
        found = float(a[where].sum() / max(float(b[where].sum()), 1e-6))
        if not abs(found / light_ratio - 1) <= STRAIGHT:
            raise NotStraightError("The grey levels do not follow the light.")


def spot(lit: np.ndarray, dark: np.ndarray, camera_cm: float) -> Spot:
    """``lit``, ``dark``: mean pictures at the same exposure, lamp on and off."""
    _check_pictures(lit, dark)
    if brightest(lit) > TOP_LEVEL:
        raise WallError("The picture is too bright.")
    light = lit - dark
    smooth = _smooth(light, camera_cm)
    peak = float(smooth.max())
    if peak < MIN_PEAK:
        raise WallError("The wall is too dark. Is the lamp on, and does it point at the wall?")
    if float(np.percentile(_smooth(dark, camera_cm), 99)) - BLACK > MAX_ROOM * peak:
        raise WallError("There is too much other light. Make the room darker.")
    row, column = np.unravel_index(int(smooth.argmax()), smooth.shape)
    for place, size in ((row, light.shape[0]), (column, light.shape[1])):
        if abs((place + 0.5) / size - 0.5) > CENTRE:
            raise WallError("The bright spot is not in the middle of the picture. Turn the camera.")
    border = np.concatenate([smooth[0], smooth[-1], smooth[:, 0], smooth[:, -1]])
    edge = float(np.percentile(border, 95))
    cut_off = edge > CUT_OFF * peak
    # A beam that fits into the picture leaves the border dark, so all light there is other light.
    floor = max(0.0, float(np.percentile(border, 5)) if cut_off else edge)
    counted = float((light - floor)[smooth >= max(MIN_SHARE * peak, MIN_LEVEL) + floor].sum())
    area = (pixel_mm(light.shape[1], camera_cm) / 1000) ** 2
    return Spot(peak / (counted * area), peak, cut_off)


def strict_factor(lamp_mm: float, distance_cm: float) -> float:
    """The strictest reading of the retina limit (safety document, section 6, question 2): all light
    comes from one spot of 11 mrad (the small LED behind the lens), but the limit is that of the
    whole lamp. ``lamp_mm``: the full width of the lens or mirror."""
    angle = min(max(lamp_mm / (distance_cm * 10), ex.AVERAGING_ANGLE), ex.ALPHA_MAX)
    return ex.AVERAGING_ANGLE / angle


def allowed(seconds: float, factor: float = 1.0) -> float:
    """W/m2, with the margin of 10; ``factor``: from ``strict_factor``."""
    return min(ex.cornea_limit(seconds), ex.retina_irradiance(seconds) * factor) / ex.MARGIN


def longest_light_s(irradiance: float, factor: float) -> float:
    """All light together, in any 1000 s, with the margin of 10; ``inf``: it may stay on."""
    if not (math.isfinite(irradiance) and irradiance > 0):
        raise ValueError("irradiance must be > 0")
    if irradiance <= allowed(1000.0, factor):
        return math.inf
    if irradiance > allowed(0.25, factor):
        return 0.0
    low, high = 0.25, 1000.0  # ``allowed`` falls with time
    for _ in range(60):
        middle = math.sqrt(low * high)
        low, high = (middle, high) if allowed(middle, factor) >= irradiance else (low, middle)
    return low


def result(spot: Spot, watts: float, lamp_mm: float, lamp_cm: float) -> dict[str, object]:
    """``watts``: electrical power of the one lamp. The strict reading decides."""
    if not (math.isfinite(watts) and watts > 0):
        raise ValueError("watts must be > 0")
    highest = watts * spot.per_m2 * UNCERTAINTY
    factor = strict_factor(lamp_mm, lamp_cm)
    seconds = longest_light_s(highest, factor)
    return {
        "watts": round(watts, 3),
        "highest_w_m2": math.ceil(highest * 100) / 100,
        "allowed_w_m2": {
            name: math.floor(allowed(t, factor) * 100) / 100
            for name, t in (("4_s", 4.0), ("64_s", 64.0), ("always", 1000.0))
        },
        "allowed_even_source_w_m2": {
            name: math.floor(allowed(t) * 100) / 100
            for name, t in (("4_s", 4.0), ("64_s", 64.0), ("always", 1000.0))
        },
        "longest_light_s": "always" if math.isinf(seconds) else math.floor(seconds),
        "beam_cut_off": spot.cut_off,
        "approved": False,  # only a person approves
    }
