"""A39: enrolling and comparing an eye in the light of the room (red pictures).

Evidence: **synthetic**: drawn eyes. The results on the real eye are in ``docs/reports/p5-t5.md``.
"""

from __future__ import annotations

import importlib.util
import io
import json
import random
import sys
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest
import yaml

pytest.importorskip("cv2")

from fixtures.live_eye import SCALE, LiveEye, LiveEyeCamera, Scene, only  # noqa: E402
from iriskey.app import person  # noqa: E402
from iriskey.app.biometrics import Gallery  # noqa: E402
from iriskey.app.config import load_config, parse_config  # noqa: E402
from iriskey.app.exit_codes import EXIT_OK, EXIT_USAGE  # noqa: E402
from iriskey.app.live import IterFeed, LiveSession  # noqa: E402
from iriskey.app.meter import GOOD, LightMeter, level_of  # noqa: E402
from iriskey.app.recognise import Recogniser, RecogniseRequest  # noqa: E402
from iriskey.app.runner import Runner, RunRequest, UsageError  # noqa: E402
from iriskey.app.verify_flow import VerifyFlow  # noqa: E402
from iriskey.camera.controls import validate_controls  # noqa: E402
from iriskey.camera.profiles import load_profile  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402
from iriskey.modules.eye import make_detector  # noqa: E402
from iriskey.modules.eye.calibration import scale_for  # noqa: E402
from iriskey.sinks.datadir import DataDir  # noqa: E402
from iriskey.sinks.templates import TemplateStore  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RED_CONFIG = ROOT / "config" / "red-light.yaml"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "eye_match_script", ROOT / "scripts" / "eye_match.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["eye_match_script"] = module
    spec.loader.exec_module(module)
    return module


eye_match = _script()


def _private(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


# --- the light is measured while aiming, then kept -------------------------------------------


class DimRoom:
    """A drawn eye whose brightness follows the exposure that the program asks for."""

    def __init__(self, lamp: float, eye: LiveEye) -> None:
        self.profile = replace(load_profile("eye-60"), measure_light=True, fps=30.0)
        self.lamp, self.eye = lamp, eye
        self.now = (float(self.profile.exposure_time_us), self.profile.analogue_gain)
        self.asked: list[tuple[int, Mapping[str, float]]] = []
        self.levels: list[float] = []
        self.i = 0

    def apply(self, controls: Mapping[str, float]) -> None:
        self.asked.append((self.i, controls))

    def __iter__(self) -> Iterator[Frame]:
        for frame in self.eye:
            self.i = frame.index
            for at, c in self.asked:
                if frame.index >= at + 3:
                    self.now = (c["ExposureTime"], max(1.1228, c["AnalogueGain"]))  # ISSUE-055
            share = (self.lamp * self.now[0] / 1000 * self.now[1]) ** 0.7
            pixels = np.clip(frame.pixels * share, 0, 235).astype(np.uint8)
            self.levels.append(level_of(pixels))
            meta = {"ExposureTime": self.now[0], "AnalogueGain": self.now[1]}
            yield Frame(frame.index, frame.sensor_ts_ns, pixels, meta)


def _session(frames: object, meter: LightMeter | None = None, **kw: object) -> LiveSession:
    base = dict(scale=SCALE, fps=30.0, settings={}, emit=lambda _n, _f: None, tell=lambda _t: None)
    return LiveSession(
        IterFeed(frames),  # type: ignore[arg-type]
        **{**base, **kw},  # type: ignore[arg-type]
        attempt_id="attempt-1",
        source="replay",
        meter=meter,
        rng=random.Random(3),  # noqa: S311 - a test
    )


@pytest.mark.parametrize("lamp", [0.02, 0.8])
def test_too_little_and_too_much_light_are_corrected_before_the_pictures(lamp: float) -> None:
    room = DimRoom(lamp, LiveEye())
    best = _session(room, LightMeter(room.profile, room.apply)).best_code()
    assert not isinstance(best, str), best
    assert room.asked  # the first exposure was wrong
    assert GOOD[0] <= room.levels[-1] <= GOOD[1]
    # Not one change in the last 2.5 s: aiming (0.6 s good) and the pictures (2 s).
    assert room.i - room.asked[-1][0] >= 2.5 * 30


def test_the_exposure_stays_fixed_after_the_aiming_even_if_the_light_changes() -> None:
    dark_from = 2.0  # s: the pictures are being taken (aiming ends after about 0.7 s)

    def scene(t: float) -> Scene:
        return Scene(level=5) if dark_from < t < dark_from + 0.2 else Scene()

    room = DimRoom(0.125, LiveEye(scene))  # good from the start
    best = _session(room, LightMeter(room.profile, room.apply)).best_code()
    assert not isinstance(best, str) and room.asked == []


# --- one eye only ----------------------------------------------------------------------------


SIDE = 300  # px left and right of a drawn eye


def _face(size: float, offset: int, other: int) -> tuple[np.ndarray, float]:
    """The wide picture with both eyes of a face, 4.6 iris widths apart (measured on the real
    face, docs/reports/p5-t5.md). One eye is ``offset`` px beside the middle, the other one
    ``other`` (-1 or 1) x the distance farther. Returns the picture and that distance."""
    eye = next(iter(LiveEye(only(size=size)))).pixels
    part = eye[132:732, 768 - SIDE : 768 + SIDE]
    apart = 4.6 * 166.0 * size
    wide = np.full((1296, 2304), 170, np.uint8)
    for centre in (1152 + offset, round(1152 + offset + other * apart)):
        x = centre - SIDE
        low, high = max(0, x), min(2304, x + 2 * SIDE)
        wide[348:948, low:high] = part[:, low - x : high - x]
    return wide, apart


@pytest.mark.parametrize("size", [0.85, 1.0, 1.15])  # the distances that the guide accepts
@pytest.mark.parametrize(("offset", "other"), [(0, 1), (0, -1), (150, 1), (150, -1), (-250, 1)])
def test_the_eye_in_front_of_the_lens_is_taken_never_the_other_one(
    size: float, offset: int, other: int
) -> None:
    config = load_config(RED_CONFIG)
    settings = next(m.settings for m in config.modules if m.name == "eye")
    face, apart = _face(size, offset, other)
    assert settings["roi_x1"] - settings["roi_x0"] < apart  # type: ignore[operator]
    found = make_detector(settings).detect(face)
    assert found is not None
    assert abs(found.cx - (1152 + offset)) < 5


def test_the_red_config_loads_and_keeps_infrared_off() -> None:
    config = load_config(RED_CONFIG)
    profile = load_profile(config.profile)
    assert profile.red_only and profile.measure_light and not profile.auto_exposure
    assert not config.ir.enabled and not config.stimulus.wiring_confirmed
    # The eye is as large in this picture as in the eye mode: the same rules for the size fit.
    assert scale_for(profile.width, 125.0).px_per_mm == pytest.approx(SCALE.px_per_mm, rel=0.01)


# --- the program and the test tool -------------------------------------------------------------


class Desk:
    """Config, keys and a drawn eye in front of the camera."""

    def __init__(self, tmp: Path, **config: object) -> None:
        self.keys, self.lock = _private(tmp / "keys"), _private(tmp / "lock")
        self.data = _private(tmp / "data")
        create_secret_file(self.keys / "data.key")
        # The drawn camera is 1536 px wide and does not change its exposure.
        raw = {"data_dir": str(self.data), "keys_dir": str(self.keys), "reserve_mb": 0, **config}
        self.raw = {"profile": "eye-60", "still_profile": None, **raw}
        self.config = parse_config(self.raw)
        self.out, self.words, self.opened = io.StringIO(), [], 0

    def tool(self, who: int, cls: type = eye_match.EyeMatch, **scene: object) -> Recogniser:
        def camera(_config: object) -> LiveEyeCamera:
            self.opened += 1
            return LiveEyeCamera(lambda: None, only(person=who, **scene))

        return cls(
            self.config, EventWriter(self.out), camera, self.words.append, check_processes=False
        )

    def request(self) -> RecogniseRequest:
        return RecogniseRequest("s001", lock_dir=self.lock, eye="right")

    def store(self) -> TemplateStore:
        key = DataKey.load(self.keys / "data.key")
        return TemplateStore(DataDir(self.data, reserve_bytes=0, key=key).for_subject("s001"))


def test_the_test_tool_knows_the_saved_eye_and_refuses_another(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    assert desk.tool(7).enrol(desk.request()) == EXIT_OK
    assert len(desk.store().names()) == 1
    answers = {}
    for who in (7, 8):
        lines: list[str] = []
        assert desk.tool(who).match(desk.request(), lines.append) == EXIT_OK  # type: ignore[attr-defined]
        answers[who] = json.loads(lines[-1])
        assert desk.words[-1] == eye_match.NOTE  # it always says that a photo would pass
    assert answers[7]["answer"] == "same_eye" and answers[8]["answer"] == "other_eye"
    assert all(a["liveness"] is False and a["test"] for a in answers.values())
    assert all(a["demo"] is True for a in answers.values())  # the limit is not a tested one
    assert set(answers[7]) == {"test", "answer", "reason", "liveness", "demo"}  # no score, no code
    assert len(desk.store().names()) == 1  # comparing saves nothing
    assert "verify_result" not in desk.out.getvalue()  # nobody can take it for a verification


def test_the_test_tool_does_not_film_a_person_who_is_not_enrolled(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    with pytest.raises(UsageError, match="not enrolled"):
        desk.tool(7).match(desk.request(), print)  # type: ignore[attr-defined]
    assert desk.opened == 0


def test_the_command_line_of_the_test_tool(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    desk = Desk(tmp_path)
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(desk.raw), encoding="utf-8")
    assert eye_match.main(["--config", str(path), "--subject", "s001"]) == EXIT_USAGE
    assert "not enrolled" in capsys.readouterr().err
    for wrong in (["--recording", "x"], ["--source", "replay"], ["--lock-dir", str(tmp_path)]):
        with pytest.raises(SystemExit):  # the last one: the camera has one lock, one place
            eye_match.main(["--config", str(path), "--subject", "s001", *wrong])


class MeteredCamera(LiveEyeCamera):
    """The drawn camera with controls that work, like the real one: a few pictures later, never
    a gain below 1.1228, and the brightness follows."""

    def __init__(self, lamp: float, first: tuple[float, float]) -> None:
        super().__init__(lambda: None)
        self.lamp, self.now = lamp, first
        self.asked: list[tuple[int, dict[str, float]]] = []

    def set_controls(self, controls: Mapping[str, float]) -> None:
        self.asked.append((self._i, validate_controls(controls)))

    def read(self, timeout: float | None = None) -> Frame:
        for at, c in self.asked:
            if self._i >= at + 3:
                self.now = (c["ExposureTime"], max(1.1228, c["AnalogueGain"]))
        self.metadata = {"ExposureTime": self.now[0], "AnalogueGain": self.now[1]}
        frame = super().read(timeout)
        share = (self.lamp * self.now[0] / 1000 * self.now[1]) ** 0.7
        pixels = np.clip(frame.pixels * share, 0, 235).astype(np.uint8)
        return Frame(frame.index, frame.sensor_ts_ns, pixels, frame.metadata)


def test_enrol_measures_the_light_through_the_running_camera(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole way: Recogniser, Runner, CaptureManager, LightMeter and back to the camera."""
    desk = Desk(tmp_path)
    profile = replace(load_profile("eye-60"), measure_light=True)
    monkeypatch.setattr(person, "load_profile", lambda _name: profile)
    camera = MeteredCamera(1.0, (profile.exposure_time_us, profile.analogue_gain))  # too bright
    tool = Recogniser(
        desk.config,
        EventWriter(desk.out),
        lambda _config: camera,
        desk.words.append,
        check_processes=False,
    )
    assert tool.enrol(desk.request()) == EXIT_OK
    assert camera.asked and camera.now[0] < profile.exposure_time_us  # less light was asked for
    assert "SAVED." in desk.words and len(desk.store().names()) == 1
    assert desk.words[0] == person.LAMP_WORDS  # never a halogen lamp: said before the camera opens


def test_recording_refuses_a_profile_that_needs_the_light_measured(tmp_path: Path) -> None:
    desk = Desk(tmp_path, profile="eye-red")
    runner = Runner(
        desk.config, EventWriter(desk.out), lambda _c: pytest.fail("opened"), check_processes=False
    )
    with pytest.raises(UsageError, match="only for enrol and verify"):
        runner.run(RunRequest())


def test_a_replay_looks_only_where_the_config_says() -> None:
    """``verify --source replay`` uses the eye region of the config, as the camera does."""
    region = {"roi_x0": 600, "roi_y0": 200, "roi_x1": 940, "roi_y1": 660}
    beside = {**region, "roi_x0": 1100, "roi_x1": 1500}
    found = {}
    for name, settings in (("none", None), ("eye", region), ("beside", beside)):
        eye = LiveEye(seconds=2.0)
        flow = VerifyFlow(Gallery([]), None, None, SCALE, eye.fps, settings)
        found[name] = flow.run(eye, eye.now + 600_000_000, "s001").pupil_found
    assert found["none"] == found["eye"] > 20 and found["beside"] == 0


def test_infrared_and_measuring_the_light_of_the_room_exclude_each_other(tmp_path: Path) -> None:
    ir = {"enabled": True, "hardware_ready": True, "exposure_doc_sha256": "0" * 64}
    desk = Desk(tmp_path, profile="eye-red", ir=ir)
    with pytest.raises(UsageError, match="light of the room"):
        desk.tool(7, Recogniser).enrol(desk.request())
    assert desk.opened == 0
