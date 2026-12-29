"""Is the flash LED wired right, and when does its light reach a picture? (Pi, P2-T5, for liveness)

**Nobody looks into the LED, and no eye is in front of the camera.** Wiring: ``docs/flash-led.md``.
GPIO 27 is not touched before a person at the keyboard has typed ``WIRING CHECKED``; so it runs only
in a terminal.

    .venv/bin/python scripts/led_check.py look      # no camera: you count the flashes
    .venv/bin/python scripts/led_check.py delay     # the LED in the picture, 20 to 40 cm away

``look`` makes 3 to 6 flashes (you do not know how many) and asks how many you saw. ``delay`` finds
the LED in the picture and makes 40 short flashes at random times. It prints numbers only: the time
from the GPIO write to the first bright picture and to the first dark one. The reaction of the pupil
is counted from that moment (``onset_offset_ns`` in ``liveness.yaml``).

The limits of ``stimulus.controller`` hold here too: less than 3 flashes in a second, at most 50 in
one run. Evidence: physical camera. Exit code 0: all right, 2: wrong call, 3: camera, 4: the LED is
not right.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from iriskey.camera.source import SourceError
from iriskey.core.frame import Frame
from iriskey.stimulus.controller import StimulusController, build_stimulus

PHRASE = "WIRING CHECKED"
WARNING = """The flash LED on GPIO 27 (docs/flash-led.md).
Look at the wiring once more, with the Pi switched off when you change something:
  - the LED never hangs on GPIO 27 without its resistor;
  - the 5 V pin goes only to the LED side, never to GPIO 27;
  - nobody looks into the LED from near, and no eye is in front of the camera."""
LOOK_FLASH_S, LOOK_PAUSE_S = 0.2, 1.0
FIND_S = 0.5  # the first flash, to find the LED in the picture
FLASH_S = 0.1
PAUSE_S = (0.6, 1.0)  # random: a fixed rhythm would always meet the same part of a picture
FLASHES = 40
WARM_UP_S = 1.0
BLOCK_PX = 8
MIN_RISE = 20.0  # grey levels: less may be something that moved
AFTER_S = 0.25  # watched after the end of each flash
EXIT_OK, EXIT_USAGE, EXIT_CAMERA, EXIT_LED = 0, 2, 3, 4

Read = Callable[[], Frame]
Flash = Callable[[float], int]


class LedError(RuntimeError):
    """The LED is not there, or does not do what it should."""


@dataclass(frozen=True)
class Times:
    """One flash, ms after the GPIO write; None: never bright, or never dark again."""

    bright: float | None
    dark: float | None


def look(flash: Flash, ask: Callable[[str], str], sleep: Callable[[float], None]) -> bool:
    """True when the person saw as many flashes as there were."""
    count = 3 + secrets.randbelow(4)
    for _ in range(count):
        flash(LOOK_FLASH_S)
        sleep(LOOK_PAUSE_S)
    return ask("How many flashes did you see? ").strip() == str(count)


def _blocks(frame: Frame) -> np.ndarray:
    h, w = frame.pixels.shape
    size = w // BLOCK_PX, h // BLOCK_PX
    return cv2.resize(frame.pixels, size, interpolation=cv2.INTER_AREA).astype(np.float32)


def _until(read: Read, end_ns: int) -> list[Frame]:
    frames = [read()]
    while frames[-1].sensor_ts_ns < end_ns:
        frames.append(read())
    return frames


def measure(read: Read, flash: Flash, count: int = FLASHES) -> tuple[list[Times], float, float]:
    """(the times of every flash, how much brighter the LED is, ms between two pictures)."""
    rng = secrets.SystemRandom()
    start = read().sensor_ts_ns
    before = _until(read, start + int(WARM_UP_S * 1e9))[-20:]
    dark = np.mean([_blocks(f) for f in before], axis=0)
    period = float(np.median(np.diff([f.sensor_ts_ns for f in before]))) / 1e6
    on = flash(FIND_S)
    inside = on + int(0.15e9), on + int((FIND_S - 0.1) * 1e9)
    lit = [f for f in _until(read, on + int((FIND_S + AFTER_S) * 1e9))]
    lit = [f for f in lit if inside[0] <= f.sensor_ts_ns <= inside[1]]
    if not lit:
        raise LedError("the camera gave no pictures during the flash")
    rise = np.mean([_blocks(f) for f in lit], axis=0) - dark
    best = float(rise.max())
    if best < MIN_RISE:
        raise LedError(f"no light seen in the picture (only {best:.0f} grey levels brighter)")
    place = rise >= best / 2
    middle = float(dark[place].mean() + rise[place].mean() / 2)
    times = []
    for _ in range(count):
        _until(read, read().sensor_ts_ns + int(rng.uniform(*PAUSE_S) * 1e9))
        on = flash(FLASH_S)
        bright: float | None = None
        gone: float | None = None
        for frame in _until(read, on + int((FLASH_S + AFTER_S) * 1e9)):
            after = (frame.sensor_ts_ns - on) / 1e6
            level = float(_blocks(frame)[place].mean())
            if bright is None and after > -period and level >= middle:
                bright = after
            elif bright is not None and gone is None and level < middle:
                gone = after
        times.append(Times(bright, gone))
    return times, float(rise[place].mean()), period


def _spread(values: list[float]) -> dict[str, float]:
    low, middle, high = (float(v) for v in np.percentile(values, (5, 50, 95)))
    return {
        "min": round(min(values), 1),
        "p5": round(low, 1),
        "p50": round(middle, 1),
        "p95": round(high, 1),
        "max": round(max(values), 1),
    }


def report(times: list[Times], rise: float, period_ms: float) -> tuple[dict[str, object], bool]:
    """The numbers, and whether every flash was seen, on time and only as long as it should be."""
    bright = [t.bright for t in times if t.bright is not None]
    dark = [t.dark for t in times if t.dark is not None]
    out: dict[str, object] = {
        "evidence": "physical camera",
        "flashes": len(times),
        "seen": len(bright),
        "ended": len(dark),
        "brighter_levels": round(rise, 1),
        "ms_between_pictures": round(period_ms, 2),
    }
    if not bright or not dark:
        return out, False
    out["bright_after_ms"], out["dark_after_ms"] = _spread(bright), _spread(dark)
    # A flash starts anywhere between two pictures: half a period of the middle is only chance.
    out["picture_delay_ms"] = round(float(np.median(bright)) - period_ms / 2, 1)
    late = max(bright) > 3 * period_ms + 20 or max(dark) > 1000 * FLASH_S + 3 * period_ms + 20
    return out, len(bright) == len(dark) == len(times) and not late


def _delay(stimulus: StimulusController) -> int:
    from iriskey.camera.ownership import owned_camera
    from iriskey.camera.picamera2_source import Picamera2Source
    from iriskey.camera.profiles import load_profile

    source = Picamera2Source(load_profile("eye-60"))
    with owned_camera(source) as camera:
        times, rise, period = measure(camera.read, stimulus.flash)
    numbers, good = report(times, rise, period)
    print(json.dumps(numbers, indent=1))
    return EXIT_OK if good else EXIT_LED


def main(argv: list[str] | None = None, ask: Callable[[str], str] = input) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("what", choices=("look", "delay"))
    args = parser.parse_args(argv)
    if not sys.stdin.isatty():
        print("This needs a person at the keyboard: run it in a terminal.", file=sys.stderr)
        return EXIT_USAGE
    print(WARNING)
    if ask(f"Type {PHRASE} when it is right: ").strip() != PHRASE:
        print("Nothing was switched on.")
        return EXIT_USAGE
    from iriskey.gpio.lgpio_backend import LgpioBackend

    stimulus = build_stimulus(LgpioBackend())
    try:
        if args.what == "delay":
            return _delay(stimulus)
        if look(stimulus.flash, ask, time.sleep):
            print("Right. The LED works.")
            return EXIT_OK
        print("That is not the right number. Switch the Pi off and look at docs/flash-led.md.")
        return EXIT_LED
    except LedError as exc:
        print(f"The LED is not right: {exc}.", file=sys.stderr)
        return EXIT_LED
    except SourceError as exc:
        print(f"Camera: {exc}", file=sys.stderr)
        return EXIT_CAMERA
    finally:
        stimulus.close()  # the LED is off, whatever happened


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    raise SystemExit(main())
