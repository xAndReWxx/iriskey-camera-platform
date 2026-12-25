"""S15-P6: guided infrared recordings of one eye.

Evidence: **synthetic**: a drawn eye in a dark room, visible only while the fake lamp pin is on;
the camera thread, the interlock, the counter of the day and the sealed files are the real
ones, in real time. The approval is made up for the test (``fixtures.approved_ir``).
"""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import stat
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

pytest.importorskip("cv2")

from fixtures.approved_ir import approve  # noqa: E402
from fixtures.live_eye import LiveEyeCamera, Scene, draw_before, only  # noqa: E402
from iriskey import cli  # noqa: E402
from iriskey.app import day_light, record_eye  # noqa: E402
from iriskey.app.config import parse_config  # noqa: E402
from iriskey.app.day_light import FILE_NAME as DAY_FILE  # noqa: E402
from iriskey.app.day_light import DayLight  # noqa: E402
from iriskey.app.exit_codes import (  # noqa: E402
    EXIT_CAMERA_ERROR,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_STORAGE,
    EXIT_USAGE,
)
from iriskey.app.light import FAULT_WORDS  # noqa: E402
from iriskey.app.live import AFTER_FLASH_S  # noqa: E402
from iriskey.app.record_eye import EyeRecorder, RecordRequest, check_day  # noqa: E402
from iriskey.app.runner import UsageError  # noqa: E402
from iriskey.camera.replay_source import FileReplaySource  # noqa: E402
from iriskey.camera.source import SourceFailedError  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.core.recording import ReplayWriter  # noqa: E402
from iriskey.core.sealed import DataKey, is_sealed, reader_for  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402
from iriskey.gpio import port  # noqa: E402
from iriskey.gpio.fake import FakeGpio  # noqa: E402
from iriskey.safety import ir as ir_module  # noqa: E402
from iriskey.safety.ir import ARM_PHRASE  # noqa: E402
from iriskey.stimulus import controller  # noqa: E402

LAMP, LED = 17, 27


@pytest.fixture(autouse=True)
def _new_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ir_module, "_HISTORY", {})
    monkeypatch.setattr(port, "_CLAIMED", type(port._CLAIMED)())
    monkeypatch.setattr(controller, "_HISTORY", {})
    monkeypatch.setattr(record_eye, "READY_S", 0.5)
    monkeypatch.setattr(record_eye, "clock_is_sure", lambda: True)


def _slowly(write):  # type: ignore[no-untyped-def]
    def slow(self, frame) -> None:  # type: ignore[no-untyped-def]
        time.sleep(0.03)
        write(self, frame)

    return slow


def _private(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


class Place:
    def __init__(self, root: Path, ir: dict[str, object], **more: object) -> None:
        self.data, self.keys = _private(root / "data"), _private(root / "keys")
        self.lock_dir = _private(root / "state")
        for name in ("data.key", "events.key", "eye.key"):
            create_secret_file(self.keys / name)
        raw = {
            "data_dir": self.data.as_posix(),
            "keys_dir": self.keys.as_posix(),
            "reserve_mb": 0,
            "stimulus": {"wiring_confirmed": True},
            "ir": ir,
            **more,
        }
        self.file = root / "iriskey.yaml"
        self.file.write_text(yaml.safe_dump(raw), encoding="utf-8")
        self.config = parse_config(raw)
        self.key = DataKey.load(self.keys / "data.key")
        self.gpio = FakeGpio()
        self.opened = self.asked = 0
        self.words: list[str] = []
        self.out = io.StringIO()
        self.day = DayLight(self.lock_dir / DAY_FILE)
        self.recording_closed = False

    def recorder(
        self,
        script: Callable[[float], Scene] | None = None,
        *,
        phrase: str = ARM_PHRASE,
        camera: type[LiveEyeCamera] = LiveEyeCamera,
        tell: Callable[[str], None] | None = None,
    ) -> EyeRecorder:
        def make(_config: object) -> LiveEyeCamera:
            self.opened += 1
            lit = [ns for pin, on, ns in self.gpio.log if pin == LED and on]
            return camera(
                lambda: lit[-1] if lit else None,
                script,
                lamp=lambda: self.gpio.levels.get(LAMP, False),
            )

        def ask() -> str:
            self.asked += 1
            return phrase

        return EyeRecorder(
            self.config,
            EventWriter(self.out),
            make,
            tell or self.words.append,
            gpio=lambda: self.gpio,
            ask=ask,
            check_processes=False,
        )

    def request(self, eye: str = "right", day: int = 1, **kw: object) -> RecordRequest:
        kw = {"count": 1, "seconds": 1.0, **kw}
        return RecordRequest("s001", eye, day, lock_dir=self.lock_dir, **kw)  # type: ignore[arg-type]

    @property
    def folder(self) -> Path:
        return self.data / "subjects" / "s001"

    @property
    def recordings(self) -> list[Path]:
        return sorted(p for p in self.folder.iterdir() if p.is_dir())

    def note(self, recording: Path) -> dict[str, object]:
        path = recording.with_name(recording.name + ".note")
        with path.open("rb") as raw:
            assert is_sealed(raw)
            return json.loads(reader_for(raw, self.key, path)[0].read())

    @property
    def pulses(self) -> list[float]:
        on: int | None = None
        found = []
        for pin, level, ns in self.gpio.log:
            if pin == LAMP and level:
                on = ns
            elif pin == LAMP and on is not None:
                found.append((ns - on) / 1e9)
                on = None
        assert on is None  # every light went off
        return found

    @property
    def pulses_done(self) -> list[int]:
        return [1 for pin, on, _ in self.gpio.log[1:] if pin == LAMP and not on]

    def nothing_happened(self) -> bool:
        return (self.opened, self.gpio.log) == (0, []) and not (self.data / "subjects").exists()


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    yield Place(tmp_path, approve(monkeypatch, tmp_path / "repo"))
    shutil.rmtree(tmp_path / "data")  # pictures: /tmp of the Pi is in memory (ISSUE-089)


def test_two_guided_recordings_of_the_right_eye(place: Place) -> None:
    old = _private(place.folder) / "burst-20261203T010203Z-0-abcdef"
    _private(old)
    (old / "y.bin").write_bytes(b"old recording")
    before = (old / "y.bin").stat().st_mtime_ns

    assert place.recorder().record(place.request(count=2)) == EXIT_OK

    assert (old / "y.bin").read_bytes() == b"old recording"
    assert (old / "y.bin").stat().st_mtime_ns == before
    new = [p for p in place.recordings if p != old]
    assert len(new) == 2 and all(p.name.startswith("eye-right-day1-") for p in new)
    assert len(place.pulses) == 2 and all(0.9 < s < 1.1 for s in place.pulses)  # one pulse each
    assert place.day.used_s() == pytest.approx(sum(place.pulses), abs=0.05)
    assert place.gpio.claimed == set() and set(place.gpio.levels) == {LAMP}
    for path in new:
        note = place.note(path)
        assert (note["eye"], note["day"], note["problem"]) == ("right", 1, "")
        assert note["frames_missing"] == 0 and note["flash_on_ns"] is None
        with FileReplaySource(path, key=place.key) as source:
            frames = list(source)
        # 1 s of light, 0.2 s of dark on both sides, and up to 0.6 s for a busy SD card (on the
        # Pi 0.2 to 0.3 s, after the light).
        assert len(frames) == note["frames"] and 1.3 <= len(frames) / 30 <= 2.05
        lit = [f.sensor_ts_ns for f in frames if f.pixels.mean() > 20]
        assert min(lit) >= note["light_on_ns"] - 4e7  # type: ignore[operator]
        assert frames[0].pixels.mean() < 20 and frames[-1].pixels.mean() < 20  # dark margins
    if os.name == "posix":
        for path in place.folder.glob("*.note"):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
    text = " ".join(place.words)
    assert "Recording 1 of 2: RIGHT eye." in text and "Recording 2 of 2: RIGHT eye." in text
    assert "2 of 2 recordings are good." in text and "Light today: 0 of 300 s." in text
    assert "Light today: 2 of 300 s." in text
    events = [json.loads(line)["event_type"] for line in place.out.getvalue().splitlines()]
    assert events.count("burst_written") == 2 and events.count("ir_on") == 2
    assert "s001" not in place.out.getvalue()  # events name nobody


def test_one_flash_at_a_time_that_leaves_enough_light(place: Place) -> None:
    draw_before(Scene(), reflex=True)
    assert place.recorder().record(place.request("left", seconds=3.2, flash=True)) == EXIT_OK
    (path,) = place.recordings
    note = place.note(path)
    assert note["problem"] == "" and 3.0 < note["light_s"] <= 3.25  # type: ignore[operator]
    after_on = (note["flash_on_ns"] - note["light_on_ns"]) / 1e9  # type: ignore[operator]
    assert 0.8 <= after_on <= 3.2 - AFTER_FLASH_S + 0.05
    assert [on for pin, on, _ in place.gpio.log if pin == LED].count(True) == 1
    assert place.gpio.levels == {LAMP: False, LED: False}
    assert "eye-left-day1-" in path.name


@pytest.mark.parametrize("draw", [min, max])
def test_there_is_a_flash_whatever_the_random_time_is(
    place: Place, monkeypatch: pytest.MonkeyPatch, draw: Callable[[float, float], float]
) -> None:
    """ISSUE-104: a time close to the end of the range gave no flash and a lost recording."""
    monkeypatch.setattr(record_eye._random, "uniform", draw)
    draw_before(Scene(), reflex=True)
    assert place.recorder().record(place.request("left", seconds=3.2, flash=True)) == EXIT_OK
    note = place.note(place.recordings[0])
    assert note["problem"] == "" and note["flash_on_ns"] is not None


def test_nobody_there_is_said_and_not_counted_as_good(place: Place) -> None:
    assert place.recorder(only(person=None)).record(place.request()) == EXIT_OK
    assert "Not good: I cannot see an eye. Look into the camera." in place.words
    assert "0 of 1 recordings are good." in place.words
    assert place.note(place.recordings[0])["good_share"] == 0.0


# --- refusals: nothing opens, nothing is written ---------------------------------------------


def test_it_refuses_to_start_without_the_safety_approval(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    """Today's state of the repository: the document is a draft. Whatever the config says."""
    place = Place(tmp_path, {"enabled": True, "hardware_ready": True})
    with pytest.raises(UsageError, match="supervisor must approve"):
        place.recorder().record(place.request())
    assert place.nothing_happened() and place.asked == 0
    args = ["record-eye", "--subject", "s001", "--eye", "right", "--day", "1"]
    for config in (["--config", str(place.file)], []):  # also with the normal config
        assert cli.main([*config, *args]) == EXIT_USAGE
        out = capsys.readouterr()
        assert "also for a few seconds" in out.err and out.out == ""
    assert place.nothing_happened()


@pytest.mark.parametrize("phrase", ["", "yes"])
def test_it_needs_the_typed_phrase(place: Place, phrase: str) -> None:
    with pytest.raises(UsageError, match="phrase"):
        place.recorder(phrase=phrase).record(place.request())
    assert place.nothing_happened()


def test_it_refuses_before_the_light_of_the_day_is_used_up(place: Place) -> None:
    place.day.start(270.0)
    with pytest.raises(UsageError, match="light left for today: 30 s"):
        place.recorder().record(place.request(count=8, seconds=4.0))
    assert place.nothing_happened() and place.asked == 0
    assert place.day.used_s() == 270.0


def test_it_refuses_a_card_that_is_too_full(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(record_eye.DataDir, "free_bytes", lambda _self: 2 * 10**9)
    assert place.recorder().record(place.request(count=8, seconds=4.0)) == EXIT_STORAGE
    assert place.nothing_happened() and place.asked == 0


@pytest.mark.parametrize(
    "bad",
    [
        {"seconds": 4.1},
        {"seconds": 0.5},
        {"seconds": float("nan")},
        {"count": 0},
        {"count": 11},
        {"eye": "both"},
        {"day": 3},
        {"subject": "Real Name"},
        {"flash": True, "seconds": 2.0},
    ],
)
def test_impossible_requests_are_refused(bad: dict[str, object]) -> None:
    with pytest.raises(UsageError):
        RecordRequest(**{"subject": "s001", "eye": "left", "day": 1, **bad})  # type: ignore[arg-type]


HOUR = 3600.0
NOW = 1_800_000_000.0


def _name(eye: str, day: int, ago_h: float) -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(NOW - ago_h * HOUR))
    return f"eye-{eye}-day{day}-{stamp}-0-abc123.note"


@pytest.mark.parametrize(
    ("there", "day", "words"),
    [
        ([], 1, ""),
        ([], 2, "no day 1"),
        ([("right", 1, 0.2)], 1, ""),  # a second run on the same day
        ([("right", 1, 0.2)], 2, "Come back tomorrow"),
        ([("right", 1, 20.0)], 2, ""),
        ([("right", 1, 20.0)], 1, "Use --day 2"),
        ([("right", 1, 30.0), ("right", 1, 11.0)], 2, "Come back tomorrow"),
        ([("right", 1, 30.0), ("right", 2, 1.0)], 2, ""),
        ([("right", 1, 30.0), ("right", 2, 1.0)], 1, "Day 1 is finished"),
        ([("right", 1, 90.0), ("right", 2, 20.0)], 2, "is finished"),
        ([("left", 1, 20.0)], 2, "no day 1 of the right eye"),  # each eye has its own days
        ([("left", 2, 1.0)], 1, ""),
        ([("right", 1, -5.0)], 1, "clock"),
    ],
)
def test_the_two_days_are_never_mixed(
    there: list[tuple[str, int, float]], day: int, words: str
) -> None:
    names = ["burst-20261203T010203Z-0-abcdef", "tpl-x.iktpl", *(_name(*t) for t in there)]
    names += [name.removesuffix(".note") for name in names if name.startswith("eye")]
    said = check_day(names, "right", day, NOW)
    assert words in said and bool(words) == bool(said)


def test_a_recording_without_a_note_uses_up_no_day() -> None:
    """ISSUE-095: the lamp did not switch on, or the program was killed while writing."""
    dark = [_name("right", 1, 30.0).removesuffix(".note"), "eye-right-day2-x.partial"]
    assert check_day(dark, "right", 1, NOW) == ""
    assert "no day 1" in check_day(dark, "right", 2, NOW)


def test_a_clock_that_nobody_confirmed_is_refused(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-094: with a wrong clock, day 1 and day 2 could be the same day."""
    monkeypatch.setattr(record_eye, "clock_is_sure", lambda: False)
    with pytest.raises(UsageError, match="clock"):
        place.recorder().record(place.request())
    assert place.nothing_happened() and place.asked == 0


def test_a_wrong_day_is_refused_before_anything_opens(place: Place) -> None:
    with pytest.raises(UsageError, match="no day 1"):
        place.recorder().record(place.request(day=2))
    assert place.nothing_happened() and place.asked == 0


# --- when something goes wrong while the light is on ------------------------------------------


def test_a_camera_that_dies_leaves_no_light_on(place: Place) -> None:
    class Dies(LiveEyeCamera):
        def read(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
            if place.gpio.levels.get(LAMP) and place.gpio.on_time_s(LAMP) > 0.4:
                raise SourceFailedError("gone")
            return super().read(timeout)

    assert place.recorder(camera=Dies).record(place.request()) == EXIT_CAMERA_ERROR
    assert len(place.pulses) == 1 and place.pulses[0] < 1.0
    assert place.note(place.recordings[0])["problem"] == "the light went off too early."


def test_a_stop_by_the_person_switches_off_and_keeps_the_recording(place: Place) -> None:
    def tell(text: str) -> None:
        place.words.append(text)
        if text.startswith("Good."):  # while the light is on
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        place.recorder(tell=tell).record(place.request(count=3, seconds=4.0))
    assert len(place.pulses) == 1 and place.pulses[0] < 2.0
    assert place.gpio.claimed == set() and place.day.used_s() < 2.0
    (path,) = place.recordings  # complete, not ``.partial``
    assert not path.name.endswith(".partial")


def test_a_stop_while_the_card_is_written_waits_for_the_recording(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-096: Ctrl+C after the light. The write takes about 20 s on the SD card."""
    real, stops = record_eye.BusFeed.next, []

    def stop_once(self, *, newest: bool = False):  # type: ignore[no-untyped-def]
        if not stops and len(place.pulses_done) == 1 and place.recording_closed:
            stops.append(1)
            raise KeyboardInterrupt
        return real(self, newest=newest)

    stop = record_eye.Burst.stop

    def closed(self) -> None:  # type: ignore[no-untyped-def]
        place.recording_closed = True
        stop(self)

    monkeypatch.setattr(record_eye.BusFeed, "next", stop_once)
    monkeypatch.setattr(record_eye.Burst, "stop", closed)
    monkeypatch.setattr(ReplayWriter, "write", _slowly(ReplayWriter.write))
    with pytest.raises(KeyboardInterrupt):
        place.recorder().record(place.request(count=3))
    assert stops == [1] and "Wait. The last recording is being saved." in place.words
    (path,) = place.recordings
    assert not path.name.endswith(".partial") and place.note(path)["problem"] == ""
    assert '"burst_written"' in place.out.getvalue()


def test_a_slow_card_before_the_light_loses_no_pictures(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-093: writing the light of the day took so long that the recording ended first."""
    save = day_light.save_state

    def slow(path: Path, data: object) -> None:
        time.sleep(0.4)
        save(path, data)

    monkeypatch.setattr(day_light, "save_state", slow)
    assert place.recorder().record(place.request()) == EXIT_OK
    (path,) = place.recordings
    note = place.note(path)
    with FileReplaySource(path, key=place.key) as source:
        frames = list(source)
    assert note["problem"] == ""
    assert frames[-1].pixels.mean() < 20 and frames[0].pixels.mean() < 20


def test_a_recording_that_ends_before_the_light_is_not_good(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RecordRequest, "burst_s", 0.8)
    assert place.recorder().record(place.request()) == EXIT_OK
    assert "Not good: pictures are missing." in place.words


def test_a_lamp_that_does_not_obey_ends_the_program(place: Place) -> None:
    """ISSUE-091: the words come at once and the exit code is an error."""
    write = place.gpio.write

    def sticks(pin: int, level: bool) -> None:
        if pin == LAMP and not level:
            raise OSError("fake: the pin does not obey")
        write(pin, level)

    place.gpio.write = sticks  # type: ignore[method-assign]
    assert place.recorder().record(place.request(count=3)) == EXIT_INTERNAL
    assert FAULT_WORDS in place.words and "This recording is good." not in place.words
    assert [on for _pin, on, _ in place.gpio.log].count(True) == 1  # no second light
    assert place.day.left_s() == 0.0


def test_a_lamp_that_does_not_obey_is_said_also_when_somebody_stops_the_program(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by the review of ISSUE-105: Ctrl+C, then the lamp does not go off. That is a fault
    (exit code 1), not a normal stop."""
    write, real, stopped = place.gpio.write, record_eye.BusFeed.next, []

    def sticks(pin: int, level: bool) -> None:
        if pin == LAMP and not level:
            raise OSError("fake: the pin does not obey")
        write(pin, level)

    def stop_in_the_light(self, *, newest: bool = False):  # type: ignore[no-untyped-def]
        if not stopped and place.gpio.levels.get(LAMP):
            stopped.append(1)
            signal.raise_signal(signal.SIGINT)
        return real(self, newest=newest)

    place.gpio.write = sticks  # type: ignore[method-assign]
    monkeypatch.setattr(record_eye.BusFeed, "next", stop_in_the_light)
    try:
        code = place.recorder().record(place.request())
    except KeyboardInterrupt:
        pytest.fail("the fault of the lamp became a normal stop")
    assert code == EXIT_INTERNAL
    assert stopped == [1] and FAULT_WORDS in place.words
    assert '"internal_error"' in place.out.getvalue()


def test_a_lamp_that_cannot_be_switched_on_ends_it_too(place: Place) -> None:
    place.gpio.fail_write = True
    assert place.recorder().record(place.request(count=3)) == EXIT_INTERNAL
    assert FAULT_WORDS in place.words
    assert list(place.folder.glob("*.note")) == []  # no light: it uses up no day
