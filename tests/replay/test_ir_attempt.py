"""S15-P5: ``enrol`` and ``verify`` with infrared pulses.

Evidence: **synthetic**: a drawn eye in a dark room. It is visible only while the fake pin of
the lamp is high, and that pin is driven by the real interlock with its real limits
(``safety.ir``). The approval is made up for the test: the real document is a draft, no lamp
and no eye took part.
"""

from __future__ import annotations

import io
import random
from pathlib import Path

import pytest
import yaml

pytest.importorskip("cv2")

from fixtures.approved_ir import approve, drawn_light  # noqa: E402
from fixtures.live_eye import SCALE, LiveEye, LiveEyeCamera, Scene, only  # noqa: E402
from iriskey import cli  # noqa: E402
from iriskey.app import light, live  # noqa: E402
from iriskey.app.biometrics import DemoThreshold, Gallery  # noqa: E402
from iriskey.app.config import AppConfig, parse_config  # noqa: E402
from iriskey.app.day_light import FILE_NAME as DAY_FILE  # noqa: E402
from iriskey.app.day_light import DayLight  # noqa: E402
from iriskey.app.exit_codes import EXIT_OK, EXIT_USAGE  # noqa: E402
from iriskey.app.live import IterFeed, LiveSession  # noqa: E402
from iriskey.app.recognise import Recogniser, RecogniseRequest  # noqa: E402
from iriskey.app.runner import UsageError  # noqa: E402
from iriskey.app.tries import TryLimit  # noqa: E402
from iriskey.core.events import EventWriter, check_payload  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402
from iriskey.gpio import port  # noqa: E402
from iriskey.gpio.fake import FakeGpio  # noqa: E402
from iriskey.safety import ir as ir_module  # noqa: E402
from iriskey.safety.ir import ARM_PHRASE, HARD_LIMITS  # noqa: E402
from iriskey.sinks.datadir import DataDir  # noqa: E402
from iriskey.sinks.templates import TemplateStore  # noqa: E402
from iriskey.stimulus import controller  # noqa: E402
from iriskey.vision.iris import MATCHER_VERSION  # noqa: E402
from iriskey.vision.iris.encode import CODE_FORMAT  # noqa: E402
from iriskey.vision.liveness import Calibration  # noqa: E402

LAMP, LED = 17, 27
LIMIT = DemoThreshold(0.32, CODE_FORMAT, MATCHER_VERSION, "a test")
CAL = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/test.md")
LIVENESS = {
    "schema": "iriskey.liveness/v1",
    "ca_bpd_min": 0.08,
    "lat_min_s": 0.1,
    "lat_max_s": 0.6,
    "cv_min_mm_s": 0.5,
    "subjects": 1,
    "attempts": 5,
    "source": "docs/reports/test.md",
    "onset_offset_ns": 0,
    "scale_source": "calculated",
}
START = 7_000_000_000
SLOW_S = 0.25  # the watchdog runs in real time, the drawn eye does not


@pytest.fixture(autouse=True)
def _new_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limits count per process; each test is a new process here."""
    monkeypatch.setattr(ir_module, "_HISTORY", {})
    monkeypatch.setattr(port, "_CLAIMED", type(port._CLAIMED)())
    monkeypatch.setattr(controller, "_HISTORY", {})


def _private(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


class Dark:
    """A session with a drawn eye in a dark room and a lamp on the fake pin."""

    def __init__(self, root: Path, eye: LiveEye, *, seed: int = 3, used_s: float = 0.0) -> None:
        self.eye = eye
        self.gpio = FakeGpio()
        eye.lamp = lambda: self.gpio.levels.get(LAMP, False)
        self.day = DayLight(root / "day.json", clock=self.clock, boot=lambda: "test")
        if used_s:
            self.day.start(used_s)
        self.light = drawn_light(root, self.gpio, self.clock, self.day)
        self.root = root
        self.hints: list[object] = []
        self.session = LiveSession(
            IterFeed(eye),
            scale=SCALE,
            fps=eye.fps,
            settings={},
            emit=lambda n, f: self.hints.append(check_payload(n, f)["hint"]),
            tell=lambda _text: None,
            attempt_id="attempt-1",
            source="replay",
            light=self.light,
            rng=random.Random(seed),  # noqa: S311 - a test
        )

    def clock(self) -> float:
        return self.eye.now / 1e9

    def verify(self, store: TemplateStore, flash=None):  # type: ignore[no-untyped-def]
        tries = TryLimit(self.root / "tries.json", 5, 600.0)
        gallery = Gallery([store])
        try:
            return self.session.verify(gallery, "s001", LIMIT, CAL, flash or self.eye.flash, tries)
        finally:
            assert self.gpio.levels.get(LAMP, False) is False  # dark, before anything closes it
            self.light.close()

    @property
    def pulses(self) -> list[tuple[float, float]]:
        """(from, to) in seconds of every pulse that the camera saw."""
        found: list[list[float]] = []
        before = False
        for ts, on in self.eye.lit:
            t = (ts - START) / 1e9
            if on and not before:
                found.append([t, t])
            if on:
                found[-1][1] = t
            before = on
        return [(a, b) for a, b in found]


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> TemplateStore:
    """Person 7, enrolled in the dark with infrared pulses."""
    root = _private(tmp_path_factory.mktemp("data"))
    data = DataDir(root, reserve_bytes=0, key=DataKey.generate())
    store = TemplateStore(data.for_subject("s001"))
    dark = Dark(tmp_path_factory.mktemp("state"), LiveEye())
    out = dark.session.enrol(store)
    assert dark.gpio.levels[LAMP] is False
    dark.light.close()
    ir_module._HISTORY.clear()
    assert (out.decision, out.reason, out.templates) == ("stored", "", 1)
    assert dark.hints == ["ok", "done"] and dark.eye.flashes == 0
    aim, measure = dark.pulses
    assert aim[1] - aim[0] <= live.AIM_PULSE_S and measure[0] - aim[1] >= 1.0
    assert measure[1] - measure[0] <= live.ENROL_PULSE_S + SLOW_S
    return store


def test_the_pulses_fit_the_limits_that_stay_as_they_are() -> None:
    """ISSUE-082. The limits themselves are written down here again on purpose."""
    hard = HARD_LIMITS
    assert (hard.max_on_s, hard.min_off_s, hard.window_s) == (5.0, 1.0, 60.0)
    assert (hard.max_duty, hard.watchdog_s, hard.max_session_s) == (0.25, 0.5, 120.0)
    longest = max(live.AIM_PULSE_S, live.MEASURE_PULSE_S, live.ENROL_PULSE_S)
    assert longest <= hard.max_on_s
    allowed = hard.max_duty * hard.window_s
    assert 2 * live.AIM_PULSE_S + live.MEASURE_PULSE_S <= allowed  # aim twice, measure once
    assert live.PULSE_MAX_WAIT_S + live.AFTER_FLASH_S <= live.MEASURE_PULSE_S
    assert live.PULSE_MIN_WAIT_S >= live.SETTLE_S + 0.5  # half a second before the flash
    assert live.PULSE_MAX_WAIT_S - live.PULSE_MIN_WAIT_S > 1.5  # still hard to guess


def test_the_right_living_eye_matches_within_two_pulses(
    store: TemplateStore, tmp_path: Path
) -> None:
    dark = Dark(tmp_path, LiveEye())
    out = dark.verify(store)
    assert out.liveness.decision == "live" and out.verify.decision == "match", out
    assert dark.hints == ["ok", "done"]  # the dark rest says nothing to the person
    aim, measure = dark.pulses
    assert aim[1] - aim[0] < 1.5  # an eye that is right at once needs little light
    assert measure[0] - aim[1] >= 1.0 and measure[1] - measure[0] <= live.MEASURE_PULSE_S
    light = sum(b - a for a, b in dark.pulses)
    assert dark.day.used_s() == pytest.approx(light, abs=SLOW_S) and light < 6.5


def test_another_eye_and_a_print_do_not_match(store: TemplateStore, tmp_path: Path) -> None:
    other = Dark(_private(tmp_path / "a"), LiveEye(only(person=8))).verify(store)
    assert other.liveness.decision == "live" and other.verify.decision == "no_match"
    ir_module._HISTORY.clear()
    paper = Dark(_private(tmp_path / "b"), LiveEye(only(reflex=False))).verify(store)
    assert (paper.verify.decision, paper.verify.reason) == ("no_decision", "liveness")


def test_the_flash_comes_at_a_random_time_and_the_light_lasts_long_enough(
    store: TemplateStore, tmp_path: Path
) -> None:
    class Stop(Exception):
        pass

    waits = []
    for seed in range(6):
        ir_module._HISTORY.clear()
        dark = Dark(_private(tmp_path / str(seed)), LiveEye(), seed=seed)

        def flash(dark: Dark = dark) -> int:
            assert dark.light.lasting_s() >= live.AFTER_FLASH_S
            waits.append(live.MEASURE_PULSE_S - dark.light.lasting_s())
            raise Stop  # ... and an error leaves no light on (checked in ``verify``)

        with pytest.raises(Stop):
            dark.verify(store, flash)
    assert all(0.8 <= w <= 2.8 for w in waits)
    assert max(waits) - min(waits) > 0.6 and len(set(waits)) >= 4


def test_an_eye_that_goes_away_gets_dark_at_once_and_a_second_chance(
    store: TemplateStore, tmp_path: Path
) -> None:
    """Lost in the second pulse, before the flash: off, aim again, measure again."""
    dark = Dark(tmp_path, LiveEye(seconds=30.0))

    def script(t: float) -> Scene:
        gone = len(dark.pulses) == 2 and t - dark.pulses[1][0] > 0.2
        return Scene(person=None if gone else 7)

    dark.eye._script = script
    out = dark.verify(store)
    assert out.verify.decision == "match", out
    first, lost, *rest = dark.pulses
    assert lost[1] - lost[0] < 0.2 + live.LOST_S + SLOW_S
    assert len(rest) == 2 and dark.eye.flashes == 1
    assert all(b[0] - a[1] >= 1.0 for a, b in zip(dark.pulses, dark.pulses[1:], strict=False))
    assert sum(b - a for a, b in dark.pulses) <= 15.0


def test_nobody_there_ends_in_the_dark_without_a_flash(
    store: TemplateStore, tmp_path: Path
) -> None:
    dark = Dark(tmp_path, LiveEye(only(person=None), seconds=40.0))
    out = dark.verify(store)
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "aim_timeout")
    assert len(dark.pulses) == 2 and dark.eye.flashes == 0  # light for a measurement is kept
    assert all(b - a <= live.AIM_PULSE_S + SLOW_S for a, b in dark.pulses)
    assert not (tmp_path / "tries.json").exists()


@pytest.mark.parametrize("used_s", [300.0, 291.0])
def test_no_light_left_for_a_whole_attempt_means_no_light_at_all(
    store: TemplateStore, tmp_path: Path, used_s: float
) -> None:
    dark = Dark(tmp_path, LiveEye(), used_s=used_s)
    out = dark.verify(store)
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "light_limit")
    assert dark.pulses == [] and dark.eye.flashes == 0 and dark.day.used_s() == used_s


def test_attempts_one_after_the_other_stay_inside_every_limit(
    store: TemplateStore, tmp_path: Path
) -> None:
    """The same process, one attempt after the other: never more than 15 s in a minute."""
    dark = Dark(tmp_path, LiveEye(seconds=70.0))
    gallery, reasons = Gallery([store]), []
    for _ in range(4):
        tries = TryLimit(tmp_path / "tries.json", 5, 600.0)
        dark.session._deadline = None
        out = dark.session.verify(gallery, "s001", LIMIT, CAL, dark.eye.flash, tries)
        reasons.append(out.verify.reason or out.verify.decision)
        dark.eye.onset = None
    dark.light.close()
    assert reasons[0] == "match" and reasons[-1] in ("light_limit", "aim_timeout")
    times = [t for t, on in dark.eye.lit if on]
    frame_s = 1 / dark.eye.fps
    for end in times:
        assert sum(end - 60e9 < t <= end for t in times) * frame_s <= 15.0 + SLOW_S


@pytest.mark.parametrize("seconds", [0.5, 1.2, 2.6])
def test_pictures_that_stop_leave_no_light_on(
    store: TemplateStore, tmp_path: Path, seconds: float
) -> None:
    out = Dark(tmp_path, LiveEye(seconds=seconds)).verify(store)
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "frames_ended")


def test_a_pin_that_fails_gives_no_decision(store: TemplateStore, tmp_path: Path) -> None:
    dark = Dark(tmp_path, LiveEye())
    dark.gpio.fail_write = True
    out = dark.verify(store)
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "no_light")
    assert dark.day.used_s() == live.AIM_PULSE_S  # it may have been on: counted in full


# --- the whole program ----------------------------------------------------------------------


class Place:
    def __init__(self, root: Path, ir: dict[str, object]) -> None:
        self.keys, self.lock_dir = _private(root / "keys"), _private(root / "state")
        for name in ("data.key", "events.key"):
            create_secret_file(self.keys / name)
        files = _private(root / "files")
        (files / "liveness.yaml").write_text(yaml.safe_dump(LIVENESS), encoding="utf-8")
        demo = AppConfig().verify.files_path / "threshold-demo.yaml"
        (files / demo.name).write_bytes(demo.read_bytes())
        raw = {
            "verify": {"files_dir": files.as_posix()},
            "data_dir": _private(root / "data").as_posix(),
            "keys_dir": self.keys.as_posix(),
            "reserve_mb": 0,
            "stimulus": {"wiring_confirmed": True},
            "ir": ir,
        }
        self.file = root / "iriskey.yaml"
        self.file.write_text(yaml.safe_dump(raw), encoding="utf-8")
        self.config = parse_config(raw)
        self.gpio = FakeGpio()
        self.opened = 0
        self.asked = 0
        self.out = io.StringIO()

    def app(self, phrase: str = ARM_PHRASE) -> Recogniser:
        def camera(_config: object) -> LiveEyeCamera:
            self.opened += 1
            return LiveEyeCamera(lambda: None, lamp=lambda: self.gpio.levels.get(LAMP, False))

        def ask() -> str:
            self.asked += 1
            return phrase

        return Recogniser(
            self.config,
            EventWriter(self.out),
            camera,
            lambda _text: None,
            gpio=lambda: self.gpio,
            ask=ask,
            check_processes=False,
        )

    def request(self) -> RecogniseRequest:
        return RecogniseRequest("s001", "attempt-1", lock_dir=self.lock_dir, demo=True)


def test_enrol_on_a_running_camera_with_infrared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real time, the camera thread, one owner, the interlock and the counter of the day."""
    place = Place(tmp_path, approve(monkeypatch, tmp_path / "repo"))
    assert place.app().enrol(place.request()) == EXIT_OK
    text = place.out.getvalue()
    assert '"decision":"stored"' in text.replace(" ", "")
    assert text.count('"ir_on"') == 2 and text.count('"ir_off"') == 2
    assert place.gpio.levels == {LAMP: False} and place.gpio.claimed == set()
    used = DayLight(place.lock_dir / DAY_FILE).used_s()
    assert used == pytest.approx(place.gpio.on_time_s(LAMP), abs=0.1) and 2.5 < used < 6.0
    assert place.asked == 1


def test_infrared_is_refused_today(store: TemplateStore, tmp_path: Path) -> None:
    """The real document is not approved, whatever the config says. Nothing opens."""
    place = Place(tmp_path, {"enabled": True, "hardware_ready": True})
    data = DataDir(tmp_path / "data", reserve_bytes=0, key=DataKey.load(place.keys / "data.key"))
    TemplateStore(data.for_subject("s001")).save(store.load(store.names()[0]))
    for work in (place.app().enrol, place.app().verify):
        with pytest.raises(UsageError, match="supervisor must approve"):
            work(place.request())
    assert (place.opened, place.asked, place.gpio.log) == (0, 0, [])
    assert ir_module.APPROVED_EXPOSURE_SHA256 == frozenset()


@pytest.mark.parametrize("phrase", ["", "yes", ARM_PHRASE.lower(), ARM_PHRASE + " "])
def test_without_the_typed_phrase_nothing_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phrase: str
) -> None:
    place = Place(tmp_path, approve(monkeypatch, tmp_path / "repo"))
    with pytest.raises(UsageError, match="phrase"):
        place.app(phrase).enrol(place.request())
    assert (place.opened, place.gpio.log) == (0, [])


def test_a_program_without_a_keyboard_gets_no_infrared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command line, started by another program: the phrase in a pipe is not accepted."""
    place = Place(tmp_path, approve(monkeypatch, tmp_path / "repo"))
    monkeypatch.setattr("sys.stdin", io.StringIO(ARM_PHRASE + "\n"))
    monkeypatch.setattr(cli, "camera_source", lambda _c: pytest.fail("the camera was opened"))
    assert cli.main(["--config", str(place.file), "enrol", "--subject", "s001"]) == EXIT_USAGE
    assert "phrase" in capsys.readouterr().err


def test_a_person_at_the_keyboard_can_type_the_phrase(monkeypatch: pytest.MonkeyPatch) -> None:
    class Keyboard(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdin", Keyboard(ARM_PHRASE + "\n"))
    assert light.ask_phrase() == ARM_PHRASE
    monkeypatch.setattr("sys.stdin", None)
    assert light.ask_phrase() == ""


@pytest.mark.parametrize("command", ["run", "record", "still"])
def test_commands_that_do_not_drive_the_light_refuse_infrared(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    place = Place(tmp_path, approve(monkeypatch, tmp_path / "repo"))
    args = ["--config", str(place.file), command, "--seconds", "1", "--source", "synthetic"]
    assert cli.main([*args, "--lock-dir", str(place.lock_dir)]) == EXIT_USAGE
    assert "ir.enabled" in capsys.readouterr().err
