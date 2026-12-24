"""S15-P4 without a power meter: the highest light a lamp can give, from its spot on a white wall.

**Nobody in front of the lamp** (docs/safety/ir-exposure.md, 5.5). **One** lamp points straight at a
clean white wall, at the distance where an eye would be later. The camera stands next to it and
looks at the same place. A person works the switch; the light is on for about 15 s.

    .venv/bin/python scripts/ir_wall.py --volts 3 --amps 0.5 --lamp-cm 100 --camera-cm 100

``--volts``, ``--amps``: what the lamp takes **while it is lit, with its light sensor covered**,
read at the supply or with a multimeter. Never less than ``--rated-watts``, the power printed for
the lamp. Distances: from the front of the lamp or lens to the wall, rounded down. Measure at a
second place on the wall too and keep the higher result.
The calculation and its strict choices are in ``iriskey.safety.wall_light``.

Evidence: **physical camera** and a calculation. Saves numbers only (``data/ir-wall.jsonl``), no
pictures. It approves nothing. Exit code: 0 at least 4 s of light are inside the limits with the
margin, 4 too much light, 1 no result, 2 not started, 3 camera.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from statistics import median
from typing import Any

import numpy as np

from iriskey.bench import ir_position as ip
from iriskey.camera.source import CameraSource, SourceError
from iriskey.core.bus import BusClosedError
from iriskey.safety import wall_light as wl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ir_position import Ask, Place, Stop, Tell, nobody_there, opened  # noqa: E402

RESULTS = Path(__file__).resolve().parents[1] / "data" / "ir-wall.jsonl"
PROFILE = "wide-56"
FRAMES = 20
TRIES = 4  # each with half the exposure, until the grey levels follow the light
DARKEST = 2 * ip.LIGHT_MS[0]  # half of it must still be possible
SAME_DARK = 1.0  # grey levels between "dark" before and after, at the most sensitive setting
SHORTEST_S = 4.0  # one recording


class Wall(Place):
    def picture(self, light_ms: float, count: int = FRAMES) -> tuple[np.ndarray, float]:
        """Mean picture, and the exposure x gain the camera really used."""
        first = self._set(ip.controls_for(light_ms))
        total: np.ndarray | None = None
        used = []
        for _ in range(count):
            frame = self._next(first)
            if total is None:
                total = np.zeros(frame.pixels.shape, np.uint32)
            total += frame.pixels
            meta = frame.metadata
            used.append(float(meta["ExposureTime"]) / 1000 * float(meta["AnalogueGain"]))  # type: ignore[arg-type]
        assert total is not None  # noqa: S101
        return (total / count).astype(np.float32), median(used)

    def find_light(self) -> float:
        light = 4.0
        for _ in range(12):
            level = wl.brightest(self.picture(light, 2)[0]) - wl.BLACK
            if 0.75 * wl.PEAK_LEVEL <= level <= 1.15 * wl.PEAK_LEVEL:
                return light
            bright = level > 180  # clipped: nobody knows how much too bright
            factor = 0.25 if bright else min(8.0, max(0.2, wl.PEAK_LEVEL / max(level, 1.0)))
            wanted = min(ip.LIGHT_MS[1], max(DARKEST, light * factor))
            if wanted == light:
                break
            light = wanted
        return light  # at the end of the range; ``wall_light.spot`` decides


def look(wall: Wall, ask: Ask, camera_cm: float) -> tuple[wl.Spot, dict[str, object]]:
    ask(
        "ONE lamp only, its light sensor covered, 90 degrees to a bare white wall. Lamp OFF, room "
        "dark, no torch and no screen near the wall until the end. Nothing but the bare wall may "
        "be in the light and in the picture. Then press Enter. "
    )
    wall._set({"LensPosition": round(100.0 / camera_cm, 2)})
    before = wall.dark()
    wall.wait_on()
    pairs = []
    light = wall.find_light()
    for _ in range(TRIES):
        pairs.append((light, wall.picture(light), wall.picture(light / 2)))
        light /= 2
        if light < DARKEST:
            break
        wall_level = wl.brightest(pairs[-1][1][0]) - wl.BLACK
        if wall_level / 2 < wl.MIN_PEAK:
            break
    seconds, dark_again = wall.wait_off()
    if not dark_again or abs(wall.dark() - before) > SAME_DARK:
        raise Stop("The other light in the room has changed. Make it dark and start again.")
    problem: wl.WallError | None = None
    for light, (lit, used), (half, used_half) in pairs:
        dark, dark_half = wall.picture(light)[0], wall.picture(light / 2)[0]
        try:
            wl.check_straight(lit, half, dark, dark_half, used / used_half)
        except wl.NotStraightError as exc:
            problem = exc
            continue
        seen = wl.spot(lit, dark, camera_cm)
        return seen, {"light_ms": round(used, 3), "light_s": round(seconds, 1)}
    raise problem or wl.WallError("No picture could be used.")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--volts", type=float, required=True, help="while the lamp is lit")
    parser.add_argument("--amps", type=float, required=True, help="of this one lamp, while lit")
    parser.add_argument("--rated-watts", type=float, default=1.0, help="printed for one lamp")
    parser.add_argument("--lamp-cm", type=float, required=True, help="lamp to wall")
    parser.add_argument("--camera-cm", type=float, required=True, help="camera to wall")
    parser.add_argument("--lamp-mm", type=float, default=35.0, help="full width of its lens")
    parser.add_argument("--file", type=Path, default=RESULTS)
    return parser


def _check(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    for name, low, high in (
        ("volts", 1.0, 24.0),
        ("amps", 0.01, 10.0),
        ("lamp_cm", ip.MIN_LAMP_CM, 150.0),
        ("camera_cm", 50.0, 120.0),
        ("lamp_mm", 1.0, 200.0),
        ("rated_watts", 0.1, 100.0),
    ):
        value = getattr(args, name)
        if not (math.isfinite(value) and low <= value <= high):
            parser.error(f"--{name.replace('_', '-')} must be {low:g} to {high:g}")
    if args.camera_cm < 0.8 * args.lamp_cm:
        parser.error("the camera must be about as far from the wall as the lamp, to see all of it")


def run(
    args: argparse.Namespace,
    source: CameraSource,
    own: Callable[[CameraSource], AbstractContextManager[Any]],
    *,
    tell: Tell,
    ask: Ask,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    if not nobody_there(ask):
        tell("Stopped. I start only when nobody is there.")
        return 2
    try:
        with opened(source, own, tell, clock, Wall) as wall:
            seen, numbers = look(wall, ask, args.camera_cm)
    except (Stop, wl.WallError) as exc:
        tell(str(exc))
        return 1
    except (SourceError, BusClosedError, TimeoutError) as exc:
        tell(f"The camera stopped ({type(exc).__name__}).")
        return 3
    given = {k: getattr(args, k) for k in ("volts", "amps", "lamp_cm", "camera_cm", "lamp_mm")}
    watts = max(args.volts * args.amps, args.rated_watts)
    found = wl.result(seen, watts, args.lamp_mm, args.lamp_cm)
    row = {
        **given,
        **numbers,
        "peak_level": round(seen.peak, 1),
        "share_per_m2": round(seen.per_m2, 3),
        **found,
    }
    args.file.parent.mkdir(parents=True, exist_ok=True)
    with args.file.open("a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")
    tell(json.dumps(row, indent=1))
    seconds = found["longest_light_s"]
    tell(f"ONE lamp, {args.lamp_cm:g} cm away, not closer: at most {found['highest_w_m2']} W/m2.")
    if seconds == "always":
        tell("Inside the limits with the margin of 10, also if it stays on.")
        return 0
    if isinstance(seconds, int) and seconds >= SHORTEST_S:
        tell(f"Inside the limits with the margin of 10: {seconds} s of light in 1000 s, all added.")
        return 0
    tell("TOO MUCH LIGHT at this distance. Move the lamp farther away and measure again.")
    return 4


def straight_camera() -> Any:
    """The Pi camera with a straight grey curve (twice the light gives twice the level) and fixed
    colours, so that no colour is clipped before the others."""
    from picamera2 import Picamera2

    class Straight(Picamera2):  # type: ignore[misc]
        def create_video_configuration(self, *args: Any, **kwargs: Any) -> Any:
            fixed = {"AwbEnable": False, "ColourGains": (1.0, 1.0)}
            kwargs["controls"] = {**kwargs.get("controls", {}), **fixed}
            return super().create_video_configuration(*args, **kwargs)

    tuning = Picamera2.load_tuning_file("imx708_noir.json")
    contrast = Picamera2.find_tuning_algo(tuning, "rpi.contrast")
    contrast.clear()
    contrast.update({"ce_enable": 0, "gamma_curve": [0, 0, 65535, 65535]})
    return Straight(tuning=tuning)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    _check(parser, args)
    if not sys.stdin.isatty():
        parser.error("run it in a terminal: it asks questions")

    from iriskey.camera.ownership import foreign_camera_processes, owned_camera
    from iriskey.camera.picamera2_source import Picamera2Source
    from iriskey.camera.profiles import load_profile

    if foreign_camera_processes():
        print("Another program uses the camera. Stop it first.")
        return 3
    source = Picamera2Source(
        load_profile(PROFILE), camera_factory=straight_camera, require_owner=True
    )
    return run(args, source, owned_camera, tell=lambda t: print(t, flush=True), ask=input)


if __name__ == "__main__":
    sys.exit(main())
