"""Sprint 14, S14-T5: ``enrol`` and ``verify`` end to end on drawn eyes.

Evidence: **synthetic**: ``fixtures.live_eye`` draws an eye whose pupil reacts to the
flash. It shows that the steps work together, not how well a real eye is recognised.
"""

from __future__ import annotations

import io
import json
import os
import random
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

pytest.importorskip("cv2")

from fixtures.live_eye import (  # noqa: E402
    SCALE,
    LiveEye,
    LiveEyeCamera,
    Scene,
    only,
)
from iriskey import cli  # noqa: E402
from iriskey.app import live, recognise  # noqa: E402
from iriskey.app.biometrics import DemoThreshold, Gallery  # noqa: E402
from iriskey.app.config import AppConfig, parse_config  # noqa: E402
from iriskey.app.exit_codes import EXIT_OK, EXIT_STORAGE  # noqa: E402
from iriskey.app.live import IterFeed, LiveSession  # noqa: E402
from iriskey.app.recognise import Recogniser, RecogniseRequest  # noqa: E402
from iriskey.app.runner import UsageError  # noqa: E402
from iriskey.app.tries import TryLimit  # noqa: E402
from iriskey.core.events import EventWriter, check_payload, verify_signature  # noqa: E402
from iriskey.core.recording import ReplayWriter  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402
from iriskey.gpio.fake import FakeGpio  # noqa: E402
from iriskey.sinks.datadir import DataDir  # noqa: E402
from iriskey.sinks.templates import TemplateStore  # noqa: E402
from iriskey.stimulus import controller  # noqa: E402
from iriskey.vision.iris import MATCHER_VERSION  # noqa: E402
from iriskey.vision.iris.encode import CODE_FORMAT  # noqa: E402
from iriskey.vision.liveness import Calibration  # noqa: E402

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


def _private(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


class Bench:
    """A session on a drawn eye, with everything it said."""

    def __init__(self, eye: LiveEye, seed: int = 3) -> None:
        self.eye = eye
        self.events: list[tuple[str, dict[str, object]]] = []
        self.words: list[str] = []
        self.session = LiveSession(
            IterFeed(eye),
            scale=SCALE,
            fps=eye.fps,
            settings={},
            emit=lambda n, f: self.events.append((n, check_payload(n, f))),
            tell=self.words.append,
            attempt_id="attempt-1",
            source="replay",
            rng=random.Random(seed),  # noqa: S311 - a test
        )

    @property
    def hints(self) -> list[object]:
        return [f["hint"] for n, f in self.events if n == "guide"]


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> TemplateStore:
    """Person 7, enrolled through the live path."""
    root = _private(tmp_path_factory.mktemp("data"))
    data = DataDir(root, reserve_bytes=0, key=DataKey.generate())
    store = TemplateStore(data.for_subject("s001"))
    bench = Bench(LiveEye())
    out = bench.session.enrol(store)
    assert (out.decision, out.reason, out.templates) == ("stored", "", 1)
    assert bench.hints == ["ok", "done"]
    assert bench.eye.flashes == 0  # enrolment needs no flash
    return store


def _verify(store: TemplateStore, tmp_path: Path, eye: LiveEye, flash=None, **kw):  # type: ignore[no-untyped-def]
    bench = Bench(eye, **kw)
    tries = TryLimit(tmp_path / "tries.json", 5, 600.0)
    out = bench.session.verify(Gallery([store]), "s001", LIMIT, CAL, flash or eye.flash, tries)
    return (
        out,
        bench,
        json.loads((tmp_path / "tries.json").read_text())["times"]
        if (tmp_path / "tries.json").exists()
        else None,
    )


def test_the_right_living_eye_matches(store: TemplateStore, tmp_path: Path) -> None:
    out, bench, tries = _verify(store, tmp_path, LiveEye())
    assert out.liveness.decision == "live"
    assert out.verify.decision == "match" and out.verify.demo is True
    assert bench.eye.flashes == 1
    assert tries == []  # a match takes back its own try


def test_another_living_eye_does_not_match_and_counts_as_a_try(
    store: TemplateStore, tmp_path: Path
) -> None:
    out, _, tries = _verify(store, tmp_path, LiveEye(only(person=8)))
    assert out.liveness.decision == "live" and out.verify.decision == "no_match"
    assert len(tries) == 1


def test_a_print_of_the_right_eye_is_refused(store: TemplateStore, tmp_path: Path) -> None:
    out, _, tries = _verify(store, tmp_path, LiveEye(only(reflex=False)))
    assert out.liveness.decision == "not_live"
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "liveness")
    assert len(tries) == 1


def test_a_video_with_its_reflex_at_the_wrong_time_is_refused(
    store: TemplateStore, tmp_path: Path
) -> None:
    """A recorded reflex that does not follow the flash: here it comes 1 s before it."""
    eye = LiveEye()

    def late() -> int:
        onset = eye.flash()
        eye.onset = onset - 1_000_000_000  # the video started its own reflex earlier
        return onset

    out, _, _ = _verify(store, tmp_path, eye, late)
    assert out.verify.decision == "no_decision" and out.verify.reason == "liveness"


@pytest.mark.parametrize("shrink", [0.10, 0.20])
def test_a_print_that_moves_away_after_the_flash_is_refused(
    store: TemplateStore, tmp_path: Path, shrink: float
) -> None:
    """ISSUE-084: a print pulled back after the flash looks like a pupil that gets smaller.
    The iris gets smaller too, and that gives it away."""

    def scene(t: float) -> Scene:
        after = 0.0 if eye.onset is None else t - (eye.onset - 7_000_000_000) / 1e9 - 0.25
        return Scene(reflex=False, size=1.0 - shrink * min(1.0, max(0.0, after / 0.5)))

    eye = LiveEye(scene)
    out, _, _ = _verify(store, tmp_path, eye)
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "liveness")
    assert out.liveness.reasons == ("size_changed",)


def test_a_living_eye_that_moves_a_little_still_matches(
    store: TemplateStore, tmp_path: Path
) -> None:
    eye = LiveEye(lambda t: Scene(size=1.0 + 0.015 * min(1.0, t / 5)))  # about 2 mm nearer
    out, _, _ = _verify(store, tmp_path, eye)
    assert out.verify.decision == "match", out


def test_the_flash_comes_at_a_time_nobody_can_know(store: TemplateStore, tmp_path: Path) -> None:
    waits = []

    class Stop(Exception):
        pass

    for seed in range(6):
        eye = LiveEye()

        def flash(eye: LiveEye = eye) -> int:
            waits.append((eye.now - 7_000_000_000) / 1e9)
            raise Stop

        with pytest.raises(Stop):
            _verify(store, _private(tmp_path / str(seed)), eye, flash, seed=seed)
    shortest = live.MIN_WAIT_S + 0.5  # aiming needs a moment too
    assert all(shortest < w < live.MAX_WAIT_S + 1.5 for w in waits)
    assert max(waits) - min(waits) > 0.8 and len(set(waits)) >= 4  # whole frames: 33 ms steps


def test_the_real_flash_time_uses_the_system_random_numbers() -> None:
    import secrets

    session = LiveSession(
        IterFeed([]),
        scale=SCALE,
        fps=30.0,
        settings={},
        emit=lambda *_a: None,
        tell=lambda _t: None,
        attempt_id="attempt-1",
        source="replay",
    )
    assert isinstance(session._rng, secrets.SystemRandom)


def test_the_guide_brings_the_eye_to_the_right_place(store: TemplateStore, tmp_path: Path) -> None:
    steps = [
        (0.8, Scene(person=None)),
        (1.6, Scene(size=0.76)),
        (2.4, Scene(size=1.25)),
        (3.2, Scene(blur=3.5)),
        (4.0, Scene(lid=-20.0)),
    ]

    def script(t: float) -> Scene:
        return next((scene for end, scene in steps if t < end), Scene())

    out, bench, _ = _verify(store, tmp_path, LiveEye(script))
    assert bench.hints == [
        "no_eye",
        "closer",
        "further",
        "hold_still",
        "open_eye",
        "ok",
        "wait",
        "done",
    ]
    assert out.verify.decision == "match"
    text = " ".join(bench.words)
    assert not any(ch.isdigit() for ch in text)  # words only: no size, distance or score


def test_a_moving_eye_is_asked_to_hold_still(store: TemplateStore, tmp_path: Path) -> None:
    def script(t: float) -> Scene:
        return Scene(dx=500 * ((t % 1.0) - 0.5)) if t < 2.0 else Scene()  # ~35 mm/s

    out, bench, _ = _verify(store, tmp_path, LiveEye(script))
    assert bench.hints[0] == "hold_still"
    assert out.verify.decision == "match"


def test_looking_away_before_the_flash_starts_the_aiming_again(
    store: TemplateStore, tmp_path: Path
) -> None:
    eye = LiveEye(lambda t: Scene(person=None if 1.0 < t < 2.0 else 7))
    out, bench, _ = _verify(store, tmp_path, eye)
    assert bench.hints == ["ok", "no_eye", "ok", "wait", "done"]
    assert eye.onset is not None and eye.onset > 7_000_000_000 + int((2.0 + 1.5) * 1e9)
    assert out.verify.decision == "match"


@pytest.mark.parametrize(
    ("scene", "hint"),
    [
        (Scene(person=None), "no_eye"),
        (Scene(level=3), "too_dark"),
        (Scene(level=250), "too_bright"),
    ],
)
def test_nobody_there_ends_without_a_flash_or_a_counted_try(
    store: TemplateStore, tmp_path: Path, scene: Scene, hint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "AIM_TIMEOUT_S", 3.0)
    out, bench, tries = _verify(store, tmp_path, LiveEye(lambda _t: scene))
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "aim_timeout")
    assert bench.hints == [hint] and bench.eye.flashes == 0 and tries is None


@pytest.mark.parametrize("seconds", [1.0, 4.0])
def test_pictures_that_stop_early_give_no_decision(
    store: TemplateStore, tmp_path: Path, seconds: float
) -> None:
    out, _, _ = _verify(store, tmp_path, LiveEye(seconds=seconds))
    assert out.verify.decision == "no_decision"


def test_a_lost_frame_after_the_flash_gives_no_decision(
    store: TemplateStore, tmp_path: Path
) -> None:
    eye = LiveEye()
    eye._lost = lambda i: eye.onset is not None and eye.now - eye.onset < 4e7
    out, _, _ = _verify(store, tmp_path, eye)
    assert out.liveness.decision == "invalid" and out.verify.decision == "no_decision"


# --- enrol ------------------------------------------------------------------------------------


def _new_store(tmp_path: Path) -> TemplateStore:
    root = _private(tmp_path / "data")
    return TemplateStore(DataDir(root, reserve_bytes=0, key=DataKey.generate()).for_subject("s9"))


def test_enrol_refuses_pictures_of_different_eyes(tmp_path: Path) -> None:
    """Two eyes (or a wrong dark spot) during one enrolment must never become one code."""
    store = _new_store(tmp_path)
    people = {0: 7, 1: 8, 2: 9, 3: 10, 4: 11}
    eye = LiveEye(lambda t: Scene(person=people.get(int((t - 0.6) / 0.4), 12)))
    out = Bench(eye).session.enrol(store)
    assert (out.decision, out.reason) == ("refused", "pictures_disagree")
    assert store.names() == []


def test_enrol_without_an_eye_saves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "ENROL_TIMEOUT_S", 2.0)
    store = _new_store(tmp_path)
    out = Bench(LiveEye(only(person=None))).session.enrol(store)
    assert (out.decision, out.reason, out.templates) == ("refused", "aim_timeout", 0)


# --- the whole program: camera, GPIO, files, events ------------------------------------------


class Place:
    """A private data folder, keys, files and config for one program run."""

    def __init__(self, tmp_path: Path, *, wired: bool = True, demo: bool = True) -> None:
        self.data = _private(tmp_path / "data")
        self.keys = _private(tmp_path / "keys")
        self.files = tmp_path / "files"
        self.files.mkdir()
        self.lock_dir = _private(tmp_path / "state")
        for name in ("data.key", "events.key", "eye.key"):
            create_secret_file(self.keys / name)
        (self.files / "liveness.yaml").write_text(yaml.safe_dump(LIVENESS), encoding="utf-8")
        repo = AppConfig().verify.files_path / "threshold-demo.yaml"
        if demo:
            (self.files / "threshold-demo.yaml").write_bytes(repo.read_bytes())
        raw = {
            "data_dir": self.data.as_posix(),
            "keys_dir": self.keys.as_posix(),
            "reserve_mb": 0,
            "verify": {"files_dir": self.files.as_posix(), "max_tries": 2},
            "stimulus": {"wiring_confirmed": wired},
        }
        self.config_file = tmp_path / "iriskey.yaml"
        self.config_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
        self.config = parse_config(raw)
        self.key = DataKey.load(self.keys / "data.key")
        self.gpio = FakeGpio()
        self.opened = 0
        self.words: list[str] = []
        self.out = io.StringIO()

    def lit(self) -> int | None:
        on = [ns for _pin, level, ns in list(self.gpio.log) if level]
        return on[-1] if on else None

    def camera(self, script: Callable[[float], Scene] | None = None, **metadata: object):  # type: ignore[no-untyped-def]
        def make(_config: object) -> LiveEyeCamera:
            self.opened += 1
            source = LiveEyeCamera(self.lit, script)
            source.metadata.update(metadata)
            return source

        return Recogniser(
            self.config,
            EventWriter(self.out, sign_key=bytes.fromhex((self.keys / "events.key").read_text())),
            make,
            self.words.append,
            gpio=lambda: self.gpio,
            check_processes=False,
        )

    def request(self, **kw: object) -> RecogniseRequest:
        return RecogniseRequest("s001", "attempt-1", lock_dir=self.lock_dir, **kw)  # type: ignore[arg-type]

    def events(self, name: str) -> list[dict[str, object]]:
        records = [json.loads(line) for line in self.out.getvalue().splitlines()]
        return [r["payload"] for r in records if r["event_type"] == name]


@pytest.fixture(autouse=True)
def _fresh_led_history(monkeypatch: pytest.MonkeyPatch) -> None:
    """The flash limits count per process; each test is a new process here."""
    monkeypatch.setattr(controller, "_HISTORY", {})


def test_enrol_then_verify_on_a_running_camera(tmp_path: Path) -> None:
    """The real thing except for the hardware: camera thread, bus, one owner, the LED
    controller on a fake pin, sealed templates, signed events, real time."""
    place = Place(tmp_path)
    assert place.camera().enrol(place.request(eye="right")) == EXIT_OK
    assert place.events("enrol_result")[0]["decision"] == "stored"
    assert place.gpio.log == []  # enrolment never touches the LED
    assert place.camera().verify(place.request(demo=True)) == EXIT_OK
    (result,) = place.events("verify_result")
    assert result["decision"] == "match" and result["demo"] is True
    assert (result["attempt_id"], result["input"]) == ("attempt-1", "camera")
    assert [level for _p, level, _t in place.gpio.log].count(True) == 1
    assert place.gpio.levels[27] is False and place.gpio.claimed == set()  # off, released
    assert {p for p, _l, _t in place.gpio.log} == {27}
    assert [e["exit_code"] for e in place.events("camera_stopped")] == [0, 0]
    records = [json.loads(line) for line in place.out.getvalue().splitlines()]
    key = bytes.fromhex((place.keys / "events.key").read_text())
    assert all(verify_signature(r, key) for r in records)
    text = place.out.getvalue() + " ".join(place.words)
    assert "s001" not in text and "hd" not in text.lower().split()
    assert any("infrared" in w for w in place.words)  # the reminder


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("nobody", "no_templates"),
        ("no_limit", "no_threshold"),
        ("no_liveness", "not_calibrated"),
        ("not_wired", "no_stimulus"),
        ("damaged", "gallery_error"),
    ],
)
def test_what_is_missing_is_said_before_the_camera_opens(
    tmp_path: Path, setup: str, reason: str, store: TemplateStore
) -> None:
    place = Place(tmp_path, wired=setup != "not_wired", demo=setup != "no_limit")
    if setup != "nobody":
        own = TemplateStore(DataDir(place.data, reserve_bytes=0, key=place.key).for_subject("s001"))
        name = own.save(store.load(store.names()[0]))
        if setup == "damaged":
            path = place.data / "subjects" / "s001" / f"{name}.iktpl"
            path.write_bytes(path.read_bytes()[:-3])
    if setup == "no_liveness":
        (place.files / "liveness.yaml").unlink()
    assert place.camera().verify(place.request(demo=True)) == EXIT_OK
    (result,) = place.events("verify_result")
    assert (result["decision"], result["reason"], result["demo"]) == ("no_decision", reason, True)
    assert place.opened == 0 and place.gpio.log == []
    assert not (place.lock_dir / recognise.FILE_NAME).exists()  # not a try
    assert place.words[-1].startswith("NO DECISION.")


def test_without_demo_there_is_no_match_until_a_real_limit_exists(
    tmp_path: Path, store: TemplateStore
) -> None:
    place = Place(tmp_path)
    own = TemplateStore(DataDir(place.data, reserve_bytes=0, key=place.key).for_subject("s001"))
    own.save(store.load(store.names()[0]))
    assert place.camera().verify(place.request()) == EXIT_OK
    (result,) = place.events("verify_result")
    assert (result["reason"], result["demo"]) == ("no_threshold", False)
    assert place.opened == 0


def test_a_camera_that_ignores_the_exposure_never_gets_a_flash(
    tmp_path: Path, store: TemplateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "AIM_TIMEOUT_S", 1.5)
    place = Place(tmp_path)
    own = TemplateStore(DataDir(place.data, reserve_bytes=0, key=place.key).for_subject("s001"))
    own.save(store.load(store.names()[0]))
    place.camera(ExposureTime=16000).verify(place.request(demo=True))
    assert place.events("verify_result")[0]["reason"] == "aim_timeout"
    assert all(not level for _p, level, _t in place.gpio.log)


def test_an_unsafe_data_folder_is_a_storage_error(tmp_path: Path) -> None:
    place = Place(tmp_path)
    place.data.rmdir()
    assert place.camera().enrol(place.request(eye="right")) == EXIT_STORAGE
    assert place.camera().verify(place.request(demo=True)) == EXIT_STORAGE
    assert place.opened == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"subject": "Real Name"},
        {"subject": "../x"},
        {"attempt_id": "short"},
        {"attempt_id": "x" * 65},
        {"attempt_id": "bad id!!"},
        {"recording": Path("x")},
        {"onset_ns": 5},
    ],
)
def test_bad_requests_are_refused(bad: dict[str, object]) -> None:
    with pytest.raises(UsageError):
        RecogniseRequest(**{"subject": "s001", **bad})  # type: ignore[arg-type]


# --- the command line on a recording ----------------------------------------------------------


@pytest.fixture(scope="module")
def recordings(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    """One data place with sealed recordings of the right eye, another eye and a print."""
    place = Place(tmp_path_factory.mktemp("cli"))
    onset = 9_000_000_000
    for name, scene in (
        ("right", Scene()),
        ("other", Scene(person=8)),
        ("print", Scene(reflex=False)),
    ):
        eye = LiveEye(lambda _t, scene=scene: scene, seconds=6.5)
        eye.onset = onset
        folder = place.lock_dir.parent / name
        with ReplayWriter(folder, width=1536, height=864, fps=30.0, key=place.key) as writer:
            for frame in eye:
                writer.write(frame)
    yield place, onset
    for name in ("right", "other", "print"):  # 780 MB, and /tmp of the Pi is in memory
        shutil.rmtree(place.lock_dir.parent / name)


def _cli(place: Place, command: str, name: str, capsys, *extra: str):  # type: ignore[no-untyped-def]
    code = cli.main(
        [
            "--config",
            str(place.config_file),
            command,
            "--subject",
            "s001",
            "--source",
            "replay",
            "--recording",
            str(place.lock_dir.parent / name),
            "--lock-dir",
            str(place.lock_dir),
            *extra,
        ]
    )
    out = capsys.readouterr()
    records = [json.loads(line) for line in out.out.splitlines()]
    return code, {r["event_type"]: r["payload"] for r in records}, out.err


def test_the_commands_on_recordings(recordings, capsys) -> None:  # type: ignore[no-untyped-def]
    place, onset = recordings
    verify = ("--onset-ns", str(onset), "--demo", "--attempt-id", "ask-00000001")
    code, events, _ = _cli(place, "verify", "right", capsys, *verify)
    assert code == 0 and events["verify_result"]["reason"] == "no_templates"
    assert not (place.data / "subjects").exists()  # verify creates nothing
    code, events, err = _cli(place, "enrol", "right", capsys, "--eye", "right")
    assert code == 0 and events["enrol_result"]["decision"] == "stored", err
    code, events, err = _cli(place, "verify", "right", capsys, *verify)
    hidden = events["verify_result"].pop("eye")  # which eye: only for the door program (A41)
    assert re.fullmatch(r"[0-9a-f]{64}", hidden)
    assert events["verify_result"] == {
        "decision": "match",
        "reason": "",
        "templates": 1,
        "demo": True,
        "attempt_id": "ask-00000001",
        "input": "replay",
    }
    assert "MATCH." in err
    code, events, _ = _cli(place, "verify", "other", capsys, *verify)
    assert code == 0 and events["verify_result"]["decision"] == "no_match"
    code, events, _ = _cli(place, "verify", "print", capsys, *verify)
    assert events["verify_result"]["reason"] == "liveness"
    # Two tries without a match (max_tries: 2): the next one is refused, also after a
    # restart of the program (each call here is a new one).
    code, events, _ = _cli(place, "verify", "right", capsys, *verify)
    assert code == 0 and events["verify_result"]["reason"] == "too_many_tries"


@pytest.mark.parametrize(
    "args",
    [
        ["verify", "--subject", "s001", "--recording", "x"],
        ["verify", "--subject", "s001", "--source", "replay"],
        ["verify", "--subject", "s001", "--lock-dir", "x"],
        ["enrol", "--subject", "s001", "--eye", "left", "--source", "replay", "--recording", "x"],
        ["enrol", "--subject", "Real Name", "--eye", "left"],
        ["verify", "--subject", "s001", "--attempt-id", "a b"],
    ],
)
def test_wrong_arguments_are_usage_errors(tmp_path: Path, args: list[str], capsys) -> None:  # type: ignore[no-untyped-def]
    place = Place(tmp_path)
    assert cli.main(["--config", str(place.config_file), *args]) == 2


@pytest.mark.skipif(os.name != "posix", reason="a full pipe needs POSIX")
def test_words_nobody_reads_never_block(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import time

    read, write = os.pipe()
    with os.fdopen(write, "w") as full:
        monkeypatch.setattr(sys, "stderr", full)
        words = cli.Words()
        start = time.monotonic()
        for _ in range(5000):
            words("x" * 200)
        words.close()
        assert time.monotonic() - start < 5
        os.close(read)  # lets the thread end


def test_a_closed_stderr_is_no_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)
    words = cli.Words()
    words("Hold still.")
    words.close()


def test_verify_never_runs_unsigned(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    place = Place(tmp_path)
    (place.keys / "events.key").unlink()
    assert cli.main(["--config", str(place.config_file), "verify", "--subject", "s001"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "init-keys" in out.err


def test_a_missing_or_foreign_recording_is_a_usage_error(
    recordings, tmp_path: Path, capsys
) -> None:  # type: ignore[no-untyped-def]
    place, _ = recordings
    code, _, err = _cli(place, "enrol", "nothing-here", capsys, "--eye", "right")
    assert code == 2 and "recording" in err
    other = Place(tmp_path)  # another key
    os.replace(other.config_file, other.config_file.with_name("c.yaml"))
    code = cli.main(
        ["--config", str(other.config_file.with_name("c.yaml")), "enrol", "--subject", "s001"]
        + ["--eye", "right"]
        + ["--source", "replay", "--recording", str(place.lock_dir.parent / "right")]
        + ["--lock-dir", str(other.lock_dir)]
    )
    assert code == 2
