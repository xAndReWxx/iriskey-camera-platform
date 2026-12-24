"""A39: measure the light while the person aims, then keep it. Evidence: **synthetic**."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

import numpy as np
import pytest

pytest.importorskip("cv2")

from iriskey.app import meter as mt  # noqa: E402
from iriskey.app.meter import LightMeter, next_light, split_light  # noqa: E402
from iriskey.camera.controls import validate_controls  # noqa: E402
from iriskey.camera.profiles import load_profile  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402

RED = load_profile("eye-red")
PERIOD = RED.frame_duration_us


class Room:
    """A camera in a room: how bright the picture is depends on the lamp and the exposure. New
    values work three pictures later, the gain two pictures after the exposure (ISSUE-100). Like
    the real camera it never gives a gain below 1.1228 (ISSUE-055)."""

    def __init__(self, lamp: float, profile=RED) -> None:  # type: ignore[no-untyped-def]
        self.lamp = lamp
        self.exposure, self.gain = profile.exposure_time_us, profile.analogue_gain
        self.asked: list[Mapping[str, float]] = []
        self._later: list[tuple[int, str, float]] = []
        self.i = 0

    def apply(self, controls: Mapping[str, float]) -> None:
        clean = validate_controls(controls)  # what the real camera would accept
        assert clean["ExposureTime"] <= PERIOD
        self.asked.append(clean)
        self._later += [
            (self.i + 3, "exposure", clean["ExposureTime"]),
            (self.i + 5, "gain", clean["AnalogueGain"]),
        ]

    def frame(self) -> Frame:
        for at, name, value in [x for x in self._later if x[0] <= self.i]:
            setattr(self, name, max(value, 1.1228) if name == "gain" else value)
            self._later.remove((at, name, value))
        light = self.lamp * self.exposure / 1000 * self.gain
        level = min(235.0, 16 + 170 * (light / 30) ** 0.6)
        pixels = np.full((1296, 2304), round(level), np.uint8)
        self.i += 1
        meta = {"ExposureTime": self.exposure - 5, "AnalogueGain": self.gain * 1.003}
        return Frame(self.i, self.i * PERIOD * 1000, pixels, meta)


def _aim(room: Room, seconds: float = 6.0) -> tuple[LightMeter, float]:
    meter, level = LightMeter(RED, room.apply), 0.0
    for _ in range(round(seconds * RED.fps)):
        frame = room.frame()
        if meter.settled(frame):
            level = mt.level_of(frame.pixels)
            meter.adjust(frame)
    return meter, level


@pytest.mark.parametrize("lamp", [0.12, 0.3, 1.0, 2.6, 3.0, 10.0])
def test_a_good_picture_in_weak_and_in_strong_light(lamp: float) -> None:
    room = Room(lamp)
    _, level = _aim(room)
    assert mt.GOOD[0] <= level <= mt.GOOD[1]
    assert len(room.asked) <= 8
    assert room.exposure % mt.PERIOD_US == 0 or room.gain == mt.LOWEST_GAIN  # no dark bands


@pytest.mark.parametrize("lamp", [0.0001, 1000.0])
def test_at_the_end_of_the_range_it_stops_asking(lamp: float) -> None:
    room = Room(lamp)
    _aim(room, 8.0)
    assert len(room.asked) < 15
    last = room.asked[-1]
    assert (last["ExposureTime"], last["AnalogueGain"]) in ((30_000, 16.0), (1000, mt.LOWEST_GAIN))


def test_a_good_picture_is_left_alone() -> None:
    room = Room(2.0)  # 30 ms x gain already
    meter = LightMeter(RED, room.apply)
    assert not any(meter.adjust(room.frame()) for _ in range(60)) and room.asked == []


def test_pictures_with_the_old_values_do_not_count() -> None:
    room = Room(0.3)
    meter = LightMeter(RED, room.apply)
    first = room.frame()
    assert meter.settled(first) and meter.adjust(first)
    settled = [meter.settled(room.frame()) for _ in range(8)]
    assert settled == [False] * 5 + [True] * 3  # the gain is new five pictures later


def test_not_more_often_than_every_0_4_seconds() -> None:
    room = Room(0.0001)
    meter = LightMeter(RED, room.apply)
    times = []
    for _ in range(60):
        frame = room.frame()
        if meter.settled(frame) and meter.adjust(frame):
            times.append(frame.sensor_ts_ns)
    assert len(times) > 1
    assert min(np.diff(times)) >= mt.EVERY_NS


def test_splitting_the_light() -> None:
    low = mt.LOWEST_GAIN
    assert split_light(0.4, PERIOD) == (1000, low)
    assert split_light(6.0, PERIOD) == (round(6000 / low), low)  # stronger than any lamp: shorter
    assert split_light(11.0, PERIOD) == (round(11_000 / low), low)  # gain 1.1 does not exist
    assert split_light(15.0, PERIOD) == (10_000, 1.5)
    assert split_light(40.0, PERIOD) == (10_000, 4.0)
    assert split_light(60.0, PERIOD) == (20_000, 3.0)
    assert split_light(300.0, PERIOD) == (30_000, 10.0)
    assert split_light(9000.0, PERIOD) == (30_000, 16.0)
    assert split_light(60.0, 8333) == (8333, 7.2)  # 120 fps: never longer than a picture
    for light in np.arange(0.1, 200.0, 0.1):
        for period in (8333, 16_666, PERIOD):
            exposure, gain = split_light(float(light), period)
            assert 1000 <= exposure <= period and low <= gain <= 16.0


def test_the_lowest_gain_of_the_real_camera_counts_as_settled() -> None:
    """Asked for less than 1.13 the camera gives 1.1228: waiting for less would never end."""
    asked = replace(RED, exposure_time_us=5000, analogue_gain=1.0)
    pixels = np.zeros((1296, 2304), np.uint8)
    settled = mt.manual_exposure(asked)
    assert settled(Frame(0, 1, pixels, {"ExposureTime": 4990, "AnalogueGain": 1.1228}))
    assert not settled(Frame(0, 1, pixels, {"ExposureTime": 4990, "AnalogueGain": 1.3}))


def test_steps_are_limited() -> None:
    assert next_light(235.0, 30.0) == 15.0  # clipped: half
    assert next_light(1.0, 30.0) == 75.0
    assert next_light(224.0, 30.0) < 30.0 < next_light(149.0, 30.0)


def test_metadata_without_numbers_is_not_settled() -> None:
    meter = LightMeter(RED, lambda _c: None)
    assert not meter.settled(Frame(0, 1, np.zeros((1296, 2304), np.uint8), {"ExposureTime": "x"}))
