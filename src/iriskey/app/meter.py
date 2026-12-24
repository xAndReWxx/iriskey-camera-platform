"""Measure the light once, while the person aims, then keep it (A39).

In the light of the room nobody knows the right exposure before the face is there: a lamp in
front of the face gives ten times the light of a lamp on the ceiling. The camera's own auto
exposure cannot be used: it would go on changing the picture, also after the flash. So while
the person aims, ``LightMeter.adjust`` looks at the middle of the picture and asks the camera for
another exposure when it is too dark or too bright. ``LiveSession`` calls it **only while aiming**:
from the last aiming picture on, exposure and gain stay fixed, and ``settled`` refuses every
picture that was taken with other values.

The exposure is a multiple of 10 ms (the light of a lamp on 50 Hz mains goes up and down 100
times a second; other times give dark bands), as short as the light allows: a short picture is
sharp when the eye moves.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace

import numpy as np

from iriskey.camera.profiles import GAIN_RANGE, CameraProfile
from iriskey.core.frame import Frame

EXPOSURE_TOLERANCE = 0.05  # the sensor rounds the exposure time a little
GAIN_TOLERANCE = 0.10

LOWEST_GAIN = 1.13  # the camera gives 1.1228 when it is asked for less (ISSUE-055)

PERIOD_US = 10_000  # 100 Hz
SHORTEST_US = 1_000  # only in very strong light (daylight has no bands)
EASY_GAIN = 4.0  # up to here a higher gain is better than a longer exposure
PERCENTILE = 85.0  # the skin around the eye: the iris and the pupil are much darker
GOOD, WANTED = (150.0, 212.0), 185.0  # grey levels; white is about 235
CLIPPED = 225.0  # nobody knows how much too bright
EVERY_NS = 400_000_000  # not more often: a blink or a hand must not change everything
SMALLEST_STEP = 0.07  # a smaller change of the light is not worth another exposure

Apply = Callable[[Mapping[str, float]], object]


def level_of(pixels: np.ndarray) -> float:
    """The brightness of the middle of the picture (a high percentile)."""
    h, w = pixels.shape
    return float(
        np.percentile(pixels[h // 6 : h - h // 6 : 8, w // 5 : w - w // 5 : 8], PERCENTILE)
    )


def next_light(level: float, light_ms: float) -> float:
    """The exposure x gain (ms) to try after ``light_ms`` gave ``level``."""
    if level >= CLIPPED:
        return light_ms * 0.5
    share = (WANTED / max(level, 20.0)) ** 1.2  # the grey curve of the camera is bent
    return light_ms * min(2.5, max(0.4, share))


def split_light(light_ms: float, period_us: int) -> tuple[int, float]:
    """(exposure us, gain) for this much light, inside the limits of the camera."""
    light_us = light_ms * 1000
    if light_us < min(PERIOD_US, period_us) * LOWEST_GAIN:
        return max(SHORTEST_US, round(light_us / LOWEST_GAIN)), LOWEST_GAIN
    periods = max(1, period_us // PERIOD_US)
    for n in range(1, periods + 1):
        gain = light_us / (n * PERIOD_US)
        if gain <= EASY_GAIN:
            break
    exposure = min(n * PERIOD_US, period_us)
    return exposure, round(min(GAIN_RANGE[1], max(LOWEST_GAIN, light_us / exposure)), 2)


class LightMeter:
    def __init__(self, profile: CameraProfile, apply: Apply) -> None:
        """``apply``: gives new controls to the running camera."""
        self._profile = profile
        self._apply = apply
        self._settled = manual_exposure(profile)
        self._last_ns: int | None = None

    def settled(self, frame: Frame) -> bool:
        return self._settled(frame)

    def adjust(self, frame: Frame) -> bool:
        """Ask for another exposure if this (settled) picture is too dark or too bright.
        True: the next pictures will be different."""
        now, last = frame.sensor_ts_ns, self._last_ns
        if last is not None and now - last < EVERY_NS:
            return False
        level = level_of(frame.pixels)
        if GOOD[0] <= level <= GOOD[1]:
            return False
        old = self._profile
        light = old.exposure_time_us / 1000 * old.analogue_gain
        exposure, gain = split_light(next_light(level, light), old.frame_duration_us)
        if abs(exposure / 1000 * gain / light - 1) < SMALLEST_STEP:
            return False  # at the end of the range
        self._last_ns = now
        self._profile = replace(old, exposure_time_us=exposure, analogue_gain=gain)
        self._settled = manual_exposure(self._profile)
        self._apply({"ExposureTime": exposure, "AnalogueGain": gain})
        return True


def manual_exposure(profile: CameraProfile) -> Callable[[Frame], bool]:
    """True for a frame whose metadata shows the exposure and gain of the profile: the
    first frames after a start, or a camera that changes them, do not count."""

    def settled(frame: Frame) -> bool:
        exposure = frame.metadata.get("ExposureTime")
        gain = frame.metadata.get("AnalogueGain")
        if not isinstance(exposure, int | float) or not isinstance(gain, int | float):
            return False
        want_us, want_gain = profile.exposure_time_us, max(profile.analogue_gain, LOWEST_GAIN)
        gain = max(gain, LOWEST_GAIN)
        return (
            abs(exposure - want_us) <= EXPOSURE_TOLERANCE * want_us
            and abs(gain - want_gain) <= GAIN_TOLERANCE * want_gain
        )

    return settled
