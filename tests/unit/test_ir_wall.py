"""S15-P4 without a power meter: the highest light of a lamp from its spot on a white wall.

Evidence: **synthetic**: a simulated lamp whose light at every place is known, a wall, a camera with
noise, and a simulated person at the switch. No lamp and no camera took part. The rule that matters:
the result is **never below the true light**.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from iriskey.camera.source import CameraSource, SourceFailedError, SourceInfo  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.modules.eye import calibration  # noqa: E402
from iriskey.safety import exposure as ex  # noqa: E402
from iriskey.safety import wall_light as wl  # noqa: E402

PATH = Path(__file__).resolve().parents[2] / "scripts" / "ir_wall.py"
W, H = 1152, 648  # the shape of wide-56, half as many pixels


def test_the_field_of_view_is_the_one_of_the_eye_module() -> None:
    """Two layers that may not import each other hold the same number."""
    assert wl.HFOV_DEG == calibration.HFOV_DEG


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ir_wall_script", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ir_wall_script"] = module
    spec.loader.exec_module(module)
    return module


script = _load()


def beam(
    optical_w: float, half_deg: float, camera_cm: float = 100.0, at: tuple[float, float] = (0, 0)
) -> np.ndarray:
    """W/m2 on a wall at ``camera_cm`` (lamp at the same distance), one value per pixel; a round
    Gaussian beam with half its strength at ``half_deg`` from the middle."""
    d = camera_cm / 100
    pixel = wl.pixel_mm(W, camera_cm) / 1000
    x = (np.arange(W) - W / 2 + 0.5) * pixel - at[0]
    y = (np.arange(H) - H / 2 + 0.5) * pixel - at[1]
    r2 = x[None, :] ** 2 + y[:, None] ** 2
    sigma2 = (d * math.tan(math.radians(half_deg))) ** 2 / (2 * math.log(2))
    return (optical_w / (2 * math.pi * sigma2) * np.exp(-r2 / (2 * sigma2))).astype(np.float32)


def pictures(light: np.ndarray, room: float = 1.0, torch: float = 0.0) -> tuple:  # type: ignore[type-arg]
    """Mean pictures, lamp on and off. ``torch``: other light only while the lamp is on."""
    noise = np.random.default_rng(3).normal(0, 0.5, (2, H, W)).astype(np.float32)
    dark = wl.BLACK + room
    return light * (110.0 / float(light.max())) + dark + torch + noise[0], dark + noise[1]


def highest(lit: np.ndarray, dark: np.ndarray, watts: float = 1.0) -> float:
    found = wl.result(wl.spot(lit, dark, 100.0), watts, 35.0, 100.0)["highest_w_m2"]
    assert isinstance(found, float)
    return found


# --- the calculation: never below the true light ----------------------------------------------


@pytest.mark.parametrize("half_deg", [4.0, 5.0, 10.0, 20.0, 30.0, 45.0, 60.0])
def test_the_result_is_never_below_the_true_light(half_deg: float) -> None:
    light = beam(1.0, half_deg)  # all the electrical power is light: there is no worse lamp
    found = highest(*pictures(light))
    assert found >= 1.3 * float(light.max())
    if half_deg <= 10:  # nothing is cut off: only the stated uncertainty is added
        assert found <= 1.5 * wl.UNCERTAINTY * float(light.max())


@pytest.mark.parametrize("half_deg", [5.0, 10.0])
@pytest.mark.parametrize("torch", [2.0, 6.0, 12.0])
def test_other_light_while_the_lamp_is_on_does_not_hide_the_lamp(
    half_deg: float, torch: float
) -> None:
    light = beam(1.0, half_deg)
    assert highest(*pictures(light, torch=torch)) >= 1.2 * float(light.max())


def test_uneven_other_light_does_not_hide_the_lamp() -> None:
    """A torch from the side: twice as bright at one end of the wall."""
    for half_deg in (5.0, 10.0):
        light = beam(1.0, half_deg)
        lit, dark = pictures(light)
        ramp = np.linspace(4.0, 8.0, W, dtype=np.float32)[None, :]
        assert highest(lit + ramp, dark) >= float(light.max())


def test_ordinary_errors_together_stay_above_the_true_light() -> None:
    """A darker place on the wall, exactly in the middle, a slightly bent curve, and the camera 3 cm
    closer than typed."""
    light = beam(1.0, 5.0, camera_cm=97.0)
    wall = 1.0 - 0.12 * beam(1.0, 4.0) / beam(1.0, 4.0).max()
    lit, dark = pictures(light * wall)
    bent = wl.BLACK + 110 * (np.maximum(lit - wl.BLACK, 0) / 110) ** 0.96
    assert highest(bent, dark) >= float(light.max())


def test_a_small_very_bright_spot_is_seen() -> None:
    """The LED behind the lens can make a spot of some mm: averaged over 5 mm, not lost, and never
    clipped without a word."""
    light = beam(0.98, 10.0) + beam(0.02, 0.15)
    found = highest(*pictures(light))
    five_mm = cv2.blur(light, (4, 4)).max()
    assert found >= 1.2 * float(five_mm)
    clipped = np.minimum(pictures(light)[0] * 3, 235.0)
    with pytest.raises(wl.WallError, match="too bright"):
        wl.spot(clipped, pictures(light)[1], 100.0)


def test_a_beam_wider_than_the_picture_is_marked() -> None:
    wide = wl.result(wl.spot(*pictures(beam(1.0, 45.0)), 100.0), 1.0, 35.0, 100.0)
    narrow = wl.result(wl.spot(*pictures(beam(1.0, 8.0)), 100.0), 1.0, 35.0, 100.0)
    assert wide["beam_cut_off"] is True and narrow["beam_cut_off"] is False


def test_the_distance_of_the_camera_counts_squared() -> None:
    lit, dark = pictures(beam(1.0, 10.0))
    near, far = wl.spot(lit, dark, 50.0).per_m2, wl.spot(lit, dark, 100.0).per_m2
    assert near == pytest.approx(4 * far, rel=0.02)


def test_pictures_that_would_give_a_wrong_number_are_refused() -> None:
    lit, dark = pictures(beam(1.0, 10.0))
    with pytest.raises(wl.WallError, match="too bright"):
        wl.spot(lit * 1.5, dark, 100.0)
    with pytest.raises(wl.WallError, match="too dark"):
        wl.spot(dark + (lit - dark) * 0.1, dark, 100.0)
    with pytest.raises(wl.WallError, match="other light"):
        wl.spot(lit + 20, dark + 20, 100.0)
    with pytest.raises(wl.WallError, match="middle"):
        wl.spot(*pictures(beam(1.0, 10.0, at=(0.5, 0.0))), 100.0)
    with pytest.raises(ValueError, match="same size"):
        wl.spot(lit, dark[:-1], 100.0)
    broken = lit.copy()
    broken[3, 3] = math.nan
    with pytest.raises(ValueError, match="not a number"):
        wl.spot(broken, dark, 100.0)


@pytest.mark.parametrize("gamma", [0.6, 0.86, 0.93, 1.1])
def test_a_bent_grey_curve_is_refused(gamma: float) -> None:
    """The normal curve of the camera makes the bright middle too weak: an unsafe number."""
    light = beam(1.0, 10.0)
    full, dark = light * (110 / float(light.max())), np.zeros_like(light)
    wl.check_straight(full, full / 2, dark, dark, 2.0)

    def bent(y: np.ndarray) -> np.ndarray:
        return 255 * (y / 255) ** gamma

    with pytest.raises(wl.NotStraightError):
        wl.check_straight(bent(full), bent(full / 2), dark, dark, 2.0)
    for ratio in (math.nan, 1.0, math.inf):
        with pytest.raises(wl.WallError):
            wl.check_straight(full, full / 2, dark, dark, ratio)
    flat = np.full_like(light, 100.0)
    with pytest.raises(wl.NotStraightError, match="can not check"):
        wl.check_straight(flat, flat / 2, dark, dark, 2.0)


# --- the limits -------------------------------------------------------------------------------


def test_the_limits_are_those_of_the_safety_document() -> None:
    assert wl.allowed(1000.0) == pytest.approx(10.0)
    assert (
        wl.allowed(4.0) == pytest.approx(ex.allowed_irradiance(4.0)) == pytest.approx(24.4, abs=0.2)
    )
    # section 6, question 2: a lamp of 0.1 rad or more gives 1.2 W/m2
    assert wl.allowed(1000.0, wl.strict_factor(1000.0, 100.0)) == pytest.approx(1.2, abs=0.01)
    assert wl.strict_factor(5.0, 100.0) == 1.0


@pytest.mark.parametrize("light", [3.5, 5.0, 7.5, 12.0])
def test_the_longest_time_is_the_time_the_limit_allows(light: float) -> None:
    factor = wl.strict_factor(35.0, 100.0)
    seconds = wl.longest_light_s(light, factor)
    assert wl.allowed(seconds, factor) == pytest.approx(light, rel=1e-3)
    assert wl.allowed(seconds * 1.1, factor) < light


def test_the_strict_reading_decides_and_nothing_is_rounded_the_wrong_way() -> None:
    def at(e: float, lamp_mm: float = 35.0) -> dict[str, object]:
        return wl.result(wl.Spot(e / wl.UNCERTAINTY, 100.0, False), 1.0, lamp_mm, 100.0)

    assert at(3.4)["longest_light_s"] == "always"
    assert at(3.42)["longest_light_s"] != "always"  # an even source would allow 10
    assert at(9.9, lamp_mm=10.0)["longest_light_s"] == "always"
    assert 4 <= at(7.6)["longest_light_s"] < 5 and at(7.8)["longest_light_s"] < 4  # type: ignore[operator]
    assert at(100.0)["longest_light_s"] == 0
    assert at(0.004)["highest_w_m2"] == 0.01 and at(3.411)["highest_w_m2"] == 3.42
    for watts in (0.0, -1.0, math.nan):
        with pytest.raises(ValueError, match="watts"):
            wl.result(wl.Spot(1.0, 100.0, False), watts, 35.0, 100.0)
    with pytest.raises(ValueError, match="irradiance"):
        wl.longest_light_s(math.nan, 1.0)


# --- the whole program with a simulated wall, lamp and person ---------------------------------

# Frames until a setting works. In wide-56 the gain comes later than P2-T2 measured (ISSUE-100).
DELAY = {"ExposureTime": 11, "AnalogueGain": 19, "LensPosition": 14}


class WallCamera(CameraSource):
    FPS = 56.0

    def __init__(self, light: np.ndarray, *, bent: bool = False) -> None:
        self.light, self.bent = light, bent
        self.lamp_on, self.room, self.dies_with_light = False, 0.02, False
        self.controls = {"ExposureTime": 4000.0, "AnalogueGain": 2.0, "LensPosition": 8.0}
        self._later: list[tuple[int, str, float]] = []
        self._running, self._i, self._lock = False, 0, threading.Lock()

    @property
    def info(self) -> SourceInfo:
        return SourceInfo("wall", W, H, self.FPS)

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running, self._start = True, time.monotonic_ns()

    def stop(self) -> None:
        self._running = False

    def set_controls(self, controls: Mapping[str, float]) -> None:
        with self._lock:
            self._later += [(self._i - 1 + DELAY[n], n, v) for n, v in controls.items()]

    def read(self, timeout: float | None = None) -> Frame:
        if self.dies_with_light and self.lamp_on:
            raise SourceFailedError("gone")
        with self._lock:
            for item in [x for x in self._later if x[0] <= self._i]:
                self._later.remove(item)
                self.controls[item[1]] = item[2]
            c = dict(self.controls)
        due = self._start + round(self._i * 1e9 / self.FPS)
        time.sleep(max(0.0, (due - time.monotonic_ns()) / 1e9))
        light = c["ExposureTime"] / 1000 * c["AnalogueGain"]
        y = light * (self.room + (10.0 * self.light if self.lamp_on else 0.0 * self.light))
        if self.bent:
            y = 219 * np.clip(y / 219, 0, 1) ** 0.6
        self._i += 1
        return Frame(self._i - 1, due, np.clip(y + 16.5, 16, 235).astype(np.uint8), c)


@contextmanager
def _own(source: CameraSource):  # type: ignore[no-untyped-def]
    source.start()
    try:
        yield source
    finally:
        source.stop()


class Person:
    def __init__(self, camera: WallCamera, answer: str = "nobody") -> None:
        self.camera, self.answer, self.heard = camera, answer, []  # type: ignore[var-annotated]

    def tell(self, text: str) -> None:
        self.heard.append(text)
        if "lamp ON now" in text:
            self.camera.lamp_on = True
        if "lamp OFF now" in text:
            self.camera.lamp_on = False

    def ask(self, text: str) -> str:
        self.heard.append(text)
        return self.answer if "NOBODY" in text else ""


GIVEN = ("--volts", "3", "--amps", "0.5", "--lamp-cm", "100", "--camera-cm", "100")


def _run(tmp_path: Path, camera: WallCamera, person: Person, *more: str) -> int:
    parser = script._parser()
    args = parser.parse_args([*GIVEN, *more, "--file", str(tmp_path / "rows.jsonl")])
    script._check(parser, args)
    return script.run(args, camera, _own, tell=person.tell, ask=person.ask)


def _rows(tmp_path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in (tmp_path / "rows.jsonl").read_text().splitlines()]


def test_a_wide_lamp_is_inside_the_limits(tmp_path: Path) -> None:
    light = beam(1.5 * 0.5, 30.0)  # half of the electrical 1.5 W is light
    camera = WallCamera(light)
    person = Person(camera)
    assert _run(tmp_path, camera, person) == 0, person.heard
    (row,) = _rows(tmp_path)
    assert row["highest_w_m2"] >= 2 * float(light.max())  # type: ignore[operator]
    assert row["light_s"] < 25 and row["approved"] is False and row["watts"] == 1.5  # type: ignore[operator]
    assert camera.lamp_on is False and "Inside the limits" in person.heard[-1]
    heard = " ".join(person.heard)
    order = [heard.index(w) for w in ("NOBODY", "ONE lamp only", "ON now", "OFF now", "not closer")]
    assert order == sorted(order)


def test_a_narrow_lamp_is_too_much_light(tmp_path: Path) -> None:
    camera = WallCamera(beam(1.5 * 0.5, 6.0))
    person = Person(camera)
    assert _run(tmp_path, camera, person) == 4
    assert "TOO MUCH LIGHT" in person.heard[-1] and camera.lamp_on is False


def test_a_current_below_the_printed_power_is_not_believed(tmp_path: Path) -> None:
    """The light sensor of the board can hold the lamp off or dim while somebody reads the meter."""
    camera = WallCamera(beam(0.5, 30.0))
    assert _run(tmp_path, camera, Person(camera), "--amps", "0.02") in (0, 4)
    assert _rows(tmp_path)[0]["watts"] == 1.0


def test_it_does_not_start_while_somebody_may_be_there(tmp_path: Path) -> None:
    camera = WallCamera(beam(0.5, 15.0))
    assert _run(tmp_path, camera, Person(camera, "no")) == 2
    assert camera._i == 0 and not (tmp_path / "rows.jsonl").exists()


def test_the_normal_camera_curve_gives_no_number(tmp_path: Path) -> None:
    camera = WallCamera(beam(0.5, 15.0), bent=True)
    person = Person(camera)
    assert _run(tmp_path, camera, person) == 1
    assert not (tmp_path / "rows.jsonl").exists() and camera.lamp_on is False
    assert "grey levels" in person.heard[-1] or "too dark" in person.heard[-1]


def test_a_torch_that_stays_on_gives_no_number(tmp_path: Path) -> None:
    camera = WallCamera(beam(0.5, 15.0))

    class WithTorch(Person):
        def tell(self, text: str) -> None:
            super().tell(text)
            if "lamp ON now" in text:
                self.camera.room = 0.08

    person = WithTorch(camera)
    assert _run(tmp_path, camera, person) == 1
    assert "other light" in person.heard[-1] and not (tmp_path / "rows.jsonl").exists()


def test_a_camera_that_dies_says_switch_off(tmp_path: Path) -> None:
    camera = WallCamera(beam(0.5, 15.0))
    camera.dies_with_light = True
    person = Person(camera)
    assert _run(tmp_path, camera, person) == 3
    assert "STOP. Switch the lamp OFF now." in person.heard and camera.lamp_on is False


@pytest.mark.parametrize(
    "bad",
    [
        ("--volts", "0"),
        ("--amps", "nan"),
        ("--lamp-cm", "20"),
        ("--camera-cm", "5"),
        ("--camera-cm", "70"),  # a second bright place could lie outside the picture
        ("--rated-watts", "0"),
    ],
)
def test_wrong_input_is_refused(bad: tuple[str, str]) -> None:
    parser = script._parser()
    with pytest.raises(SystemExit):
        script._check(parser, parser.parse_args([*GIVEN, *bad]))
