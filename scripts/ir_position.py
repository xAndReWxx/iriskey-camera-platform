"""S15-P1 and S15-P3: look at the printed eye (``docs/targets/eye-page.pdf``) with the infrared
lamps on their own supply. Runs on the Pi, in a terminal, and says step by step what to do.

**Nobody in front of the camera or the lamps** (docs/safety/ir-exposure.md, 5.5). The program
switches nothing: a person works the switch in the cable of the lamp. The camera sees whether the
lamp is on and the program counts the seconds: it needs about 25, and says "switch OFF" at the
latest 50 s after it saw the light, or 40 s after "switch ON" if it saw none.

    .venv/bin/python scripts/ir_position.py switch        # S15-P1: dark when off, light when on
    .venv/bin/python scripts/ir_position.py place --place left --camera-cm 12.5 --lamp-cm 50 \
        --angle 30                                        # S15-P3: one line of the table
    .venv/bin/python scripts/ir_position.py table         # all places, the best one marked

``--angle``: between two lines, page to camera and page to lamp (0 = the lamp is beside the lens).

Evidence: **physical camera**, printed target. It opens the camera only through
``owned_camera()``, saves **numbers only** (``data/ir-positions.jsonl``) and no pictures.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from statistics import median
from typing import Any, TypeVar

import numpy as np

from iriskey.bench import ir_position as ip
from iriskey.bench.printed_eye import PageView, measure
from iriskey.camera.capture import CaptureManager
from iriskey.camera.source import CameraSource, SourceError
from iriskey.core.bus import BusClosedError, FrameBus
from iriskey.core.frame import Frame

RESULTS = Path(__file__).resolve().parents[1] / "data" / "ir-positions.jsonl"
PROFILE = "eye-60"
SEARCH = ip.LIGHT_MS[1]  # the camera at its most sensitive: is there any light?
MAX_LIGHT_S = 50.0  # rule: at most 1 minute, then the lamp must cool
WAIT_S = 40.0  # for the person at the switch
OFF_S = 60.0  # then the room is probably brighter than before
AIM_S = 120.0
RISE, RISE_LEVEL = 1.5, 8.0  # the lamp is on: this much brighter than dark
EXTRA_FRAMES = 2
MAX_LATE_FRAMES = 60
COARSE, FINE = (2.0, 0.5), (0.4, 0.1)  # focus: reach and step (dioptres)
FINAL_FRAMES = 15

Tell = Callable[[str], None]
Ask = Callable[[str], str]


class Stop(Exception):
    """The measurement cannot go on; the text is for the person."""


class Place:
    """One look at the page, with the camera open."""

    def __init__(self, manager: CaptureManager, tell: Tell, clock: Callable[[], float]) -> None:
        self._manager = manager
        self._tell = tell
        self._clock = clock
        self._frames = manager.bus.subscribe("ir-position", "latest")
        self._dark = 0.0
        self._wanted: dict[str, float] = {}
        self._lit_at: float | None = None
        self.may_be_on = True  # until the camera saw it go dark: nobody knows how we found it

    # --- pictures -----------------------------------------------------------------------

    def _set(self, controls: Mapping[str, float]) -> int:
        """Returns the first frame that can be taken with the new values."""
        self._wanted.update(controls)
        return self._manager.set_controls(dict(controls)).effective_index + EXTRA_FRAMES

    def _next(self, first: int = 0) -> Frame:
        """The next frame from ``first`` on that was really taken with the wanted exposure and gain:
        in wide-56 a new gain comes some frames later than in eye-60 (ISSUE-100)."""
        late = 0
        while True:
            frame = self._frames.get(timeout=3.0)
            if frame.index >= first and not ip.taken_with(frame.metadata, self._wanted):
                late += 1
                if late > MAX_LATE_FRAMES:
                    raise Stop("The camera does not take the new setting. Start again.")
            elif frame.index >= first:
                if self._lit_at is not None and self._clock() - self._lit_at > MAX_LIGHT_S:
                    raise Stop("The lamp was on for too long.")
                return frame

    def _views(self, first: int, count: int) -> list[PageView]:
        views = [measure(self._next(first).pixels) for _ in range(count)]
        return [v for v in views if v is not None]

    def _level(self, first: int = 0) -> float:
        return float(np.mean(self._next(first).pixels[::4, ::4]))

    # --- steps --------------------------------------------------------------------------

    def aim(self) -> None:
        """In the light of the room, lamp off: the page into the middle."""
        self._tell("Lamp OFF, light of the room ON. Put the page in front of the camera.")
        light, said, good, end = 16.0, "", 0, self._clock() + AIM_S
        first = self._set(ip.controls_for(light))
        while self._clock() < end:
            frame = self._next(first)
            view = measure(frame.pixels)
            level = view.paper if view else float(np.percentile(frame.pixels[::4, ::4], 90))
            wanted = ip.next_light_ms(light, level)
            if wanted != light:
                light = wanted
                first = self._set(ip.controls_for(light))
            words = " ".join(ip.move_words(view))
            good = 0 if words else good + 1
            if good >= 5:
                self._tell("The page stands right. Do not touch it any more.")
                return
            if words and words != said:
                said = words
                self._tell(words)
        raise Stop("The page is not in the right place yet. Start again.")

    def dark(self) -> float:
        first = self._set(ip.controls_for(SEARCH))
        self._dark = median(self._level(first) for _ in range(10))
        return self._dark

    def _is_lit(self, level: float) -> bool:
        return level > self._dark + RISE_LEVEL and level > RISE * self._dark

    def wait_on(self) -> float:
        """Returns the brightness with the lamp on."""
        if self._dark > 150:
            raise Stop("The room is too bright to see the lamp. Make it darker.")
        self._tell("Switch the lamp ON now. Do not look into it. Stay behind it.")
        end = self._clock() + WAIT_S
        while self._clock() < end:
            level = self._level()
            if self._is_lit(level):
                self._lit_at = self._clock()
                self._tell("I see the lamp. Wait, do not touch anything.")
                return level
        raise Stop("I did not see the lamp. Is it switched on, and is the light sensor covered?")

    def wait_off(self) -> tuple[float, bool]:
        """Until it is dark again; returns the seconds with light, and whether it got dark."""
        assert self._lit_at is not None  # noqa: S101
        lit_at, self._lit_at = self._lit_at, None  # from here on only wait for dark
        self._tell("Switch the lamp OFF now.")
        first = self._set(ip.controls_for(SEARCH))
        asked = reminded = self._clock()
        while self._is_lit(self._level(first)):
            if self._clock() - asked > OFF_S:
                self._tell(
                    "It does not get dark. Is the light of the room on? Make sure yourself that "
                    "the lamp is OFF: pull its plug."
                )
                return self._clock() - lit_at, False
            if self._clock() - reminded > 5:
                reminded = self._clock()
                self._tell("I still see light. Switch the lamp OFF. Leave the light of the room.")
        self.may_be_on = False
        seconds = self._clock() - lit_at
        self._tell(f"Dark again. The lamp was on for {seconds:.0f} s. Let it cool for 2 minutes.")
        return seconds, True

    def exposure(self, light: float = 4.0) -> float:
        """The exposure x gain (ms) that makes the paper ``PAPER_LEVEL`` bright; ``light``: the
        first value to try."""
        for _ in range(12):
            first = self._set(ip.controls_for(light))
            views = self._views(first, 2)
            if views:
                level = median(v.paper for v in views)
            else:
                level = float(np.percentile(self._next(first).pixels[::4, ::4], 90))
            wanted = ip.next_light_ms(light, level)
            if wanted == light:
                break
            light = wanted
        return light

    def focus(self, expected: float) -> float:
        best = expected
        for reach, step in (COARSE, FINE):
            edges: dict[float, float | None] = {}
            for lens in ip.focus_steps(best, reach, step):
                views = self._views(self._set({"LensPosition": lens}), 2)
                seen = [v.edge_px for v in views if v.edge_px is not None]
                edges[lens] = median(seen) if seen else None
            found = ip.sharpest(edges)
            if found is None:
                raise Stop("I cannot see the page in this light.")
            best = found
        return best

    def numbers(self, lens: float) -> dict[str, float | None]:
        views = self._views(self._set({"LensPosition": lens}), FINAL_FRAMES)
        if len(views) < FINAL_FRAMES // 2:
            raise Stop("I cannot see the page in this light.")
        return ip.middle_of(views)


P = TypeVar("P", bound=Place)


@contextmanager
def opened(
    source: CameraSource,
    own: Callable[[CameraSource], AbstractContextManager[Any]],
    tell: Tell,
    clock: Callable[[], float],
    kind: type[P] = Place,  # type: ignore[assignment]
) -> Iterator[P]:
    with own(source):
        manager = CaptureManager(source, FrameBus())
        manager.start()
        place = kind(manager, tell, clock)
        try:
            yield place
        except BaseException:  # whatever happened: the lamp must go off
            if place.may_be_on:
                tell("STOP. Switch the lamp OFF now.")
            raise
        finally:
            manager.stop()


def nobody_there(ask: Ask) -> bool:
    answer = ask(
        "Nobody may be in front of the camera or the lamps, also not for a second. "
        "Look around, then type NOBODY: "
    )
    return answer.strip().upper() == "NOBODY"


def check_switch(place: Place, ask: Ask) -> dict[str, object]:
    """S15-P1: the camera sees dark with the switch off and light with the switch on."""
    ask("Switch the lamp OFF and make the room dark. Then press Enter. ")
    before = place.dark()
    on = place.wait_on()
    seconds, dark_again = place.wait_off()
    return {
        "dark": round(before, 1),
        "lamp_on": round(on, 1),
        "light_s": round(seconds, 1),
        "dark_again": dark_again,
    }


def measure_place(place: Place, ask: Ask, camera_cm: float) -> dict[str, object]:
    place.aim()
    ask("Make the room as dark as it will be later. Then press Enter. ")
    dark = place.dark()
    place.wait_on()
    light_ms = place.exposure()
    lens = place.focus(100.0 / camera_cm)
    light_ms = place.exposure(light_ms)  # now with a sharp picture
    numbers = place.numbers(lens)
    seconds, dark_again = place.wait_off()
    return {
        "lens": lens,
        "light_ms": round(light_ms, 2),
        **numbers,
        "room_level": round(dark, 1),
        "light_s": round(seconds, 1),
        "dark_again": dark_again,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("switch", help="dark when off, light when on (S15-P1)")
    place = sub.add_parser("place", help="measure one place of the lamp (S15-P3)")
    place.add_argument("--place", required=True, help="a short name, e.g. left or below")
    place.add_argument("--camera-cm", type=float, required=True, help="lens to page")
    place.add_argument("--lamp-cm", type=float, required=True, help="lamp to page, 50 or more")
    place.add_argument("--angle", type=float, required=True, help="degrees, see above")
    show = sub.add_parser("table", help="all measured places, the best one marked")
    for p in (place, show):
        p.add_argument("--file", type=Path, default=RESULTS)
    return parser


def _check(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not (math.isfinite(args.lamp_cm) and ip.MIN_LAMP_CM <= args.lamp_cm <= 300):
        parser.error(f"--lamp-cm must be {ip.MIN_LAMP_CM:.0f} or more (safety document)")
    if not (math.isfinite(args.camera_cm) and 8 <= args.camera_cm <= 25):
        parser.error("--camera-cm must be 8 to 25")
    if not (math.isfinite(args.angle) and 0 <= args.angle <= 80):
        parser.error("--angle must be 0 to 80")
    if not 0 < len(args.place) <= 40 or not args.place.isprintable():
        parser.error("--place must be a short name")


def read_rows(path: Path) -> list[dict[str, object]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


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
        with opened(source, own, tell, clock) as place:
            if args.command == "switch":
                result = check_switch(place, ask)
            else:
                result = measure_place(place, ask, args.camera_cm)
    except Stop as exc:
        tell(str(exc))
        return 1
    except (SourceError, BusClosedError, TimeoutError) as exc:
        tell(f"The camera stopped ({type(exc).__name__}).")
        return 3
    if args.command == "switch":
        works = bool(result["dark_again"])
        tell(json.dumps(result))
        tell("The switch works." if works else "NOT sure that the switch works. Check it again.")
        return 0 if works else 1
    row = {
        "place": args.place,
        "camera_cm": args.camera_cm,
        "lamp_cm": args.lamp_cm,
        "angle_deg": args.angle,
        **result,
    }
    args.file.parent.mkdir(parents=True, exist_ok=True)
    with args.file.open("a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")
    tell(ip.table([row]))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "table":
        rows = read_rows(args.file)
        print(ip.table(rows) if rows else "No place is measured yet.")
        return 0 if rows else 1
    if args.command == "place":
        _check(parser, args)
    if not sys.stdin.isatty():
        parser.error("run it in a terminal: it asks questions")

    from iriskey.camera.ownership import foreign_camera_processes, owned_camera
    from iriskey.camera.picamera2_source import Picamera2Source
    from iriskey.camera.profiles import load_profile

    if foreign_camera_processes():
        print("Another program uses the camera. Stop it first.")
        return 3
    source = Picamera2Source(load_profile(PROFILE))
    return run(args, source, owned_camera, tell=lambda t: print(t, flush=True), ask=input)


if __name__ == "__main__":
    sys.exit(main())
