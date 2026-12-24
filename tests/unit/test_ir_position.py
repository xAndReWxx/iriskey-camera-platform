"""S15-P1 / S15-P3: the lamp positions with the printed eye.

Evidence: **synthetic**: a simulated camera in front of the drawn page (``fixtures.page_view``) and
a simulated person who does what the program says. No lamp and no camera took part.
"""

from __future__ import annotations

import functools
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

pytest.importorskip("cv2")

from fixtures.page_view import Look, page_view  # noqa: E402
from iriskey.bench import ir_position as ip  # noqa: E402
from iriskey.bench.printed_eye import PUPIL_MM, measure, reflection_mm  # noqa: E402
from iriskey.camera.source import CameraSource, SourceFailedError, SourceInfo  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402

PATH = Path(__file__).resolve().parents[2] / "scripts" / "ir_position.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ir_position_script", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ir_position_script"] = module
    spec.loader.exec_module(module)
    return module


script = _load()


# --- the rules --------------------------------------------------------------------------------


@pytest.mark.parametrize("brightness", [0.05, 0.6, 7.0, 90.0, 1500.0])
def test_every_place_gets_the_same_paper_brightness(brightness: float) -> None:
    """``brightness``: grey level for 1 ms x gain 1. With a grey curve like a camera."""
    light = 4.0
    for _ in range(12):
        level = min(255.0, 255 * (min(1.0, light * brightness / 255)) ** 0.6)
        wanted = ip.next_light_ms(light, level)
        if wanted == light:
            break
        light = wanted
    assert ip.LIGHT_MS[0] <= light <= ip.LIGHT_MS[1]
    at_the_end = light in ip.LIGHT_MS
    assert at_the_end or ip.LEVEL_OK[0] <= level <= ip.LEVEL_OK[1]


def test_a_real_eye_moves_so_the_exposure_never_gets_longer_than_4_ms() -> None:
    assert ip.controls_for(2.0) == {"ExposureTime": 2000, "AnalogueGain": 1.0}
    assert ip.controls_for(12.0) == {"ExposureTime": 4000, "AnalogueGain": 3.0}
    assert ip.controls_for(1e6) == {"ExposureTime": 4000, "AnalogueGain": 16.0}
    assert ip.controls_for(1e-6) == {"ExposureTime": 100, "AnalogueGain": 1.0}


def test_a_frame_counts_only_with_the_exposure_and_gain_that_were_asked_for() -> None:
    """ISSUE-100: the metadata of the real camera, 4 ms x gain 8 asked for."""
    wanted = {"ExposureTime": 4000, "AnalogueGain": 8.0, "LensPosition": 8.0}
    assert ip.taken_with({"ExposureTime": 3981, "AnalogueGain": 8.0}, wanted)
    assert not ip.taken_with({"ExposureTime": 3981, "AnalogueGain": 4.0}, wanted)
    assert not ip.taken_with({"ExposureTime": 2000, "AnalogueGain": 8.0}, wanted)
    assert not ip.taken_with({}, wanted) and ip.taken_with({}, {"LensPosition": 8.0})
    lowest = {"ExposureTime": 125, "AnalogueGain": 1.0}
    assert ip.taken_with({"ExposureTime": 106, "AnalogueGain": 1.1228}, lowest)
    assert not ip.taken_with({"ExposureTime": 239, "AnalogueGain": 1.1228}, lowest)


def test_focus_steps_stay_where_the_lens_can_go() -> None:
    assert ip.focus_steps(8.0, 1.0, 0.5) == [7.0, 7.5, 8.0, 8.5, 9.0]
    assert max(ip.focus_steps(14.8, 2.0, 0.5)) <= 15.0
    assert ip.sharpest({7.0: 2.0, 8.0: 0.9, 9.0: None}) == 8.0
    assert ip.sharpest({7.0: None}) is None


@pytest.mark.parametrize(
    ("look", "words"),
    [
        (Look(), []),
        (Look(dx=-200), ["right"]),  # the eye is too far left in the picture
        (Look(dx=200), ["left"]),
        (Look(dy=-100), ["down"]),
        (Look(dy=100), ["up"]),
        (Look(tilt=20), ["Turn the page"]),
    ],
)
def test_the_words_move_the_page_the_right_way(look: Look, words: list[str]) -> None:
    said = ip.move_words(measure(page_view(look)))
    assert len(said) == len(words) and all(w in s for w, s in zip(words, said, strict=True))
    assert "cannot see" in ip.move_words(None)[0]


ROW = {
    "place": "left",
    "camera_cm": 12.5,
    "lamp_cm": 50,
    "angle_deg": 25,
    "px_per_mm": 14.2,
    "lens": 8.1,
    "edge_mm": 0.07,
    "iris_contrast": 0.10,
    "evenness": 0.9,
    "overexposed": 0.0,
    "paper": 201.0,
    "light_ms": 12.0,
}


def test_the_best_place_is_usable_first_and_then_shows_most_of_the_iris() -> None:
    rows = [
        ROW,
        {**ROW, "place": "clearer", "iris_contrast": 0.13, "light_ms": 30.0},
        {**ROW, "place": "as clear, brighter", "iris_contrast": 0.127, "light_ms": 15.0},
        {**ROW, "place": "burnt", "iris_contrast": 0.3, "overexposed": 0.02},
        {**ROW, "place": "uneven", "iris_contrast": 0.3, "evenness": 0.5},
        {**ROW, "place": "wide", "iris_contrast": 0.3, "angle_deg": 45},
        {**ROW, "place": "dark", "iris_contrast": 0.3, "paper": 90.0},
        {**ROW, "place": "not measured", "iris_contrast": None},
    ]
    best = ip.recommend(rows)
    assert best is not None and best["place"] == "as clear, brighter"
    text = ip.table(rows)
    assert text.count("**best**") == 1 and len(text.splitlines()) == len(rows) + 2
    for words in ("burnt out", "uneven light", "reflection on the iris", "too dark", "no iris"):
        assert words in text
    assert ip.recommend(rows[3:]) is None and "**best**" not in ip.table(rows[3:])
    assert ip.recommend([]) is None


def test_the_reflection_limit_is_about_30_degrees() -> None:
    assert ip.problems({**ROW, "angle_deg": 30}) == []
    assert ip.problems({**ROW, "angle_deg": 31}) == ["reflection on the iris"]
    assert reflection_mm(ip.MAX_ANGLE_DEG) == pytest.approx(PUPIL_MM / 2, abs=0.05)
    assert ip.problems({}) != []  # missing numbers are never good


# --- the whole program with a simulated camera, lamp and person -------------------------------


@functools.lru_cache(maxsize=24)
def _seen(blur: float, dx: float) -> np.ndarray:
    return page_view(Look(level=255.0, blur=blur, dx=dx, noise=0.0)).astype(np.float32) / 255


class PageCamera(CameraSource):
    """The page in front of a lens that is sharp at ``focus``, lit by the room and a lamp."""

    FPS = 60.0

    def __init__(self, focus: float = 8.2, lamp: float = 5.0, room: float = 3.0) -> None:
        """``lamp``, ``room``: grey level of white for 1 ms x gain 1."""
        self.focus, self.lamp, self.room = focus, lamp, room
        self.lamp_on = False
        self.dx = 0.0
        self.dies_with_light = False
        self.controls = {"ExposureTime": 4000.0, "AnalogueGain": 2.0, "LensPosition": 8.0}
        self._running = False
        self._i = 0
        self._lock = threading.Lock()

    @property
    def info(self) -> SourceInfo:
        return SourceInfo("page", 1536, 864, self.FPS)

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running, self._start = True, time.monotonic_ns()

    def stop(self) -> None:
        self._running = False

    def set_controls(self, controls: Mapping[str, float]) -> None:
        with self._lock:
            self.controls.update(controls)

    def read(self, timeout: float | None = None) -> Frame:
        if self.dies_with_light and self.lamp_on:
            raise SourceFailedError("gone")
        with self._lock:
            c = dict(self.controls)
        due = self._start + round(self._i * 1e9 / self.FPS)
        time.sleep(max(0.0, (due - time.monotonic_ns()) / 1e9))
        blur = round(0.7 + 1.6 * abs(c["LensPosition"] - self.focus), 1)
        light = c["ExposureTime"] / 1000 * c["AnalogueGain"]
        level = light * (self.room + (self.lamp if self.lamp_on else 0.0))
        y = np.clip(_seen(blur, self.dx) * level + 2, 0, 255).astype(np.uint8)
        self._i += 1
        return Frame(self._i - 1, due, y, c)


@contextmanager
def _own(source: CameraSource):  # type: ignore[no-untyped-def]
    source.start()
    try:
        yield source
    finally:
        source.stop()


class Person:
    """Does what the program says."""

    def __init__(self, camera: PageCamera, *, switches_on: bool = True) -> None:
        self.camera = camera
        self.switches_on = switches_on
        self.heard: list[str] = []
        self.answers: list[str] = []
        self.makes_dark = True
        self.room_light_at_the_end = False

    def tell(self, text: str) -> None:
        self.heard.append(text)
        if "lamp ON now" in text and self.switches_on:
            self.camera.lamp_on = True
        if "lamp OFF now" in text:
            self.camera.lamp_on = False
            if self.room_light_at_the_end:
                self.camera.room = 5.0
        if text.startswith("Move the page"):
            self.camera.dx = 0.0

    def ask(self, text: str) -> str:
        self.heard.append(text)
        if "NOBODY" in text:
            return self.answers.pop(0) if self.answers else "nobody"
        if self.makes_dark:
            self.camera.room = 0.05
        return ""


def _run(tmp_path: Path, camera: PageCamera, person: Person, *command: str) -> int:
    parser = script._parser()
    args = parser.parse_args([*command, "--file", str(tmp_path / "rows.jsonl")])
    script._check(parser, args)
    return script.run(args, camera, _own, tell=person.tell, ask=person.ask)


PLACE = ("place", "--place", "left", "--camera-cm", "12.5", "--lamp-cm", "50", "--angle", "25")


def test_one_place_is_measured_and_written_down(tmp_path: Path) -> None:
    camera = PageCamera()
    camera.dx = -200.0
    person = Person(camera)
    assert _run(tmp_path, camera, person, *PLACE) == 0, person.heard
    (row,) = script.read_rows(tmp_path / "rows.jsonl")
    assert row["lens"] == pytest.approx(8.2, abs=0.11)  # finds the focus
    assert row["px_per_mm"] == pytest.approx(14.19, rel=0.01)
    assert ip.LEVEL_OK[0] <= row["paper"] <= ip.LEVEL_OK[1] and ip.problems(row) == []
    assert row["light_s"] < 45 and row["room_level"] < 20
    assert (row["place"], row["lamp_cm"], row["angle_deg"]) == ("left", 50.0, 25.0)
    assert all(isinstance(v, str | int | float) for v in row.values())  # numbers, no pictures
    heard = " ".join(person.heard)
    order = [
        "NOBODY",
        "Lamp OFF",
        "to the right",
        "stands right",
        "ON now",
        "OFF now",
        "Dark again",
    ]
    places = [heard.index(words) for words in order]
    assert places == sorted(places)
    assert camera.lamp_on is False and "**best**" in heard


def test_the_switch_check_sees_dark_and_light(tmp_path: Path) -> None:
    camera = PageCamera(room=0.1)
    person = Person(camera)
    args = script._parser().parse_args(["switch"])
    assert script.run(args, camera, _own, tell=person.tell, ask=person.ask) == 0
    result = json.loads(person.heard[-2])
    assert result["lamp_on"] > 2 * result["dark"] and result["dark_again"] is True
    assert "lamp OFF" in person.heard[1]  # before it looks for dark


def test_a_lamp_that_was_on_already_is_never_left_on(tmp_path: Path) -> None:
    """ISSUE-097: too bright from the start; the person must still hear "switch it OFF"."""
    camera = PageCamera(room=30.0)
    person = Person(camera)
    person.makes_dark = False
    args = script._parser().parse_args(["switch"])
    assert script.run(args, camera, _own, tell=person.tell, ask=person.ask) == 1
    assert "STOP. Switch the lamp OFF now." in person.heard
    assert "too bright" in person.heard[-1]


def test_a_room_light_after_the_measurement_does_not_lose_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "OFF_S", 0.5)
    camera = PageCamera()
    person = Person(camera)
    person.room_light_at_the_end = True
    assert _run(tmp_path, camera, person, *PLACE) == 0
    (row,) = script.read_rows(tmp_path / "rows.jsonl")
    assert row["dark_again"] is False
    assert any("pull its plug" in words for words in person.heard)


@pytest.mark.parametrize("answer", ["", "yes", "somebody"])
def test_it_does_not_start_while_somebody_may_be_there(tmp_path: Path, answer: str) -> None:
    camera = PageCamera()
    person = Person(camera)
    person.answers = [answer]
    assert _run(tmp_path, camera, person, *PLACE) == 2
    assert camera._i == 0 and not (tmp_path / "rows.jsonl").exists()


def test_a_lamp_that_stays_dark_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(script, "WAIT_S", 0.5)
    camera = PageCamera(room=0.1)
    person = Person(camera, switches_on=False)
    args = script._parser().parse_args(["switch"])
    assert script.run(args, camera, _own, tell=person.tell, ask=person.ask) == 1
    assert any("STOP. Switch the lamp OFF now." in w for w in person.heard)
    assert "I did not see the lamp" in person.heard[-1]


def test_after_the_longest_time_the_person_must_switch_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script, "MAX_LIGHT_S", 1.0)
    camera = PageCamera()
    person = Person(camera)
    assert _run(tmp_path, camera, person, *PLACE) == 1
    assert "STOP. Switch the lamp OFF now." in person.heard and camera.lamp_on is False
    assert not (tmp_path / "rows.jsonl").exists()


def test_a_camera_that_dies_says_switch_off(tmp_path: Path) -> None:
    camera = PageCamera()
    camera.dies_with_light = True
    person = Person(camera)
    assert _run(tmp_path, camera, person, *PLACE) == 3
    assert "STOP. Switch the lamp OFF now." in person.heard


@pytest.mark.parametrize(
    "bad",
    [
        ("--lamp-cm", "49"),
        ("--lamp-cm", "nan"),
        ("--camera-cm", "3"),
        ("--angle", "95"),
        ("--place", ""),
    ],
)
def test_places_that_break_the_rules_are_refused(bad: tuple[str, str]) -> None:
    parser = script._parser()
    with pytest.raises(SystemExit):
        script._check(parser, parser.parse_args([*PLACE, *bad]))


def test_it_needs_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("nobody\n"))
    with pytest.raises(SystemExit):
        script.main(["switch"])


def test_the_table_of_an_empty_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert script.main(["table", "--file", str(tmp_path / "none.jsonl")]) == 1
    assert "No place" in capsys.readouterr().out
    assert math.isnan(ip._number({}, "x"))
