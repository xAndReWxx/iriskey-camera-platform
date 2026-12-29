"""The silent alarm in front of the camera (``scripts/alarm_live.py``), from the drawn eye to the
siren. Evidence: synthetic (drawn eyes, a drawn camera, a siren that plays nothing)."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from fixtures.live_eye import LiveEyeCamera, Scene  # noqa: E402
from iriskey.app import attempt  # noqa: E402
from iriskey.app.config import parse_config  # noqa: E402
from iriskey.app.exit_codes import EXIT_OK  # noqa: E402
from iriskey.app.live import ANSWER_S  # noqa: E402
from iriskey.app.runner import UsageError  # noqa: E402
from iriskey.camera.ownership import CameraLock  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402
from iriskey.sinks.datadir import DataDir  # noqa: E402
from iriskey.sinks.templates import TemplateStore  # noqa: E402
from iriskey.vision.gaze import WATCH_S  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "examples" / "consumer")]

import alarm_live as tool  # noqa: E402
import alarm_receiver as rec  # noqa: E402
import alarm_sound as sound  # noqa: E402
import iriskey_alarm as alarm  # noqa: E402
import who_screen as screen  # noqa: E402

ME = "s001"
RIGHT_EYE, LEFT_EYE, STRANGER = 7, 9, 8  # drawn irises
Script = Callable[[float], Scene]


class Door:
    """Camera, saved eyes, alarm program, receiver and siren, all of them the real code."""

    def __init__(self, tmp: Path) -> None:
        for name in ("keys", "data", "lock"):
            (tmp / name).mkdir(mode=0o700)
        self.keys = tmp / "keys"
        for name in ("data.key", "eye.key"):
            create_secret_file(self.keys / name)
        alarm.make_key(self.keys / "alarm.key")
        raw = {"data_dir": str(tmp / "data"), "keys_dir": str(self.keys), "reserve_mb": 0}
        self.config = parse_config({"profile": "eye-60", "still_profile": None, **raw})
        self.tmp, self.events = tmp, (tmp / "events.txt").open("w+", encoding="utf-8")

    def store(self) -> TemplateStore:
        key = DataKey.load(self.keys / "data.key")
        return TemplateStore(DataDir(self.tmp / "data", reserve_bytes=0, key=key).for_subject(ME))

    def tool(self, kind: type, script: Script):  # type: ignore[no-untyped-def]
        return kind(
            self.config,
            EventWriter(self.events),
            lambda _c: LiveEyeCamera(lambda: None, script),
            lambda _t: None,
            check_processes=False,
        )

    def lock(self) -> CameraLock:
        return CameraLock(self.tmp / "lock" / "camera.lock")

    def settings(self, port: int) -> Path:
        settings = {
            "eye_key_file": "eye.key",
            "alarm_key_file": "alarm.key",
            "receiver": f"127.0.0.1:{port}",
            "alarm_eye": "left",
            "alarm_look": "right, up",
            "queue_file": "alarm.queue",
            "log_file": "alarm.log",
        }
        path = self.keys / "alarm.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(settings), encoding="utf-8")
        return path

    def visit(self, script: Script, attempts: int = 1, **kw):  # type: ignore[no-untyped-def]
        """What the screen was told, what the receiver got, and whether the siren sounded."""
        lines: list[tuple[float, dict[str, object]]] = []
        got: list[str] = []
        names = {name: sound.Sound(Path(name), 0.02) for name in sound.TONES}
        siren = sound.Siren(names, lambda s, stop: stop.wait(s.seconds) or True)
        desk = rec.Desk(siren, lambda _text: None)
        key = alarm.load_key(self.keys / "alarm.key")
        receiver = rec.Receiver(
            ("127.0.0.1", 0), key, lambda kind, when: got.append(kind) or desk(kind, when)
        )
        threading.Thread(target=receiver.serve_forever, args=(0.01,), daemon=True).start()
        settings = alarm.load_settings(self.settings(receiver.server_address[1]))
        sender = alarm.AlarmSender(settings, delay_s=0.05, retry_s=0.1)
        try:
            code = self.tool(tool.AlarmLive, script).watch_for_alarms(
                ME,
                sender.report,
                lambda line: lines.append((time.monotonic(), line)),
                attempts=attempts,
                seconds=60,
                lock=self.lock(),
                **kw,
            )
            assert code == EXIT_OK
        finally:
            sender.close()
            receiver.shutdown()
            receiver.server_close()
            rang = siren.ringing
            siren.close()
        self.alive = [t for t, line in lines if line == {"state": "alive"}]
        return [(t, line) for t, line in lines if line != {"state": "alive"}], got, rang


@pytest.fixture(scope="module")
def door(tmp_path_factory: pytest.TempPathFactory) -> Door:
    door = Door(tmp_path_factory.mktemp("door"))
    for eye, person in (("right", RIGHT_EYE), ("left", LEFT_EYE)):
        script = lambda t, p=person: Scene(person=None if 4.5 < t < 6.0 else p)  # noqa: E731
        door.tool(tool.WhoIsIt, script).run(
            (), lambda _line: None, save=(ME, eye), seconds=12, lock=door.lock()
        )
    assert len(door.store().names()) == 4
    return door


def _after_wait(person: int, told: list[float], look: float, up: float = 0.0) -> Script:
    """The eye turns 0.3 s after "Nearly done", like a person who waited for these words."""

    def script(_t: float) -> Scene:
        turned = bool(told) and time.monotonic() - told[0] > 0.3
        return Scene(person=person, look=look, up=up) if turned else Scene(person=person)

    return script


def _spy(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """When "Nearly done" was said, and what the live picture was told."""
    told: list[float] = []
    picture: dict[str, object] = {"covered": [], "match": 0, "now": 0}
    say, following = tool._Desk.say, tool._Desk._next

    def note(self, line: dict[str, object]) -> None:  # type: ignore[no-untyped-def]
        if line == {"state": "wait"}:
            told.append(time.monotonic())
        elif line == {"state": "match"}:
            picture["match"] = picture["now"]
        say(self, line)

    def next_frame(self):  # type: ignore[no-untyped-def]
        frame = following(self)
        if frame is not None:
            picture["now"] = frame.sensor_ts_ns / 1e6
        return frame

    class View:
        def __init__(self, *_args: object) -> None:
            pass

        def show(self, _eye: object) -> None:
            assert picture["covered"][-1] is False  # type: ignore[index]

        def cover(self, on: bool) -> None:
            picture["covered"].append(on)  # type: ignore[attr-defined]

        def close(self) -> None:
            pass

    monkeypatch.setattr(tool._Desk, "say", note)
    monkeypatch.setattr(tool._Desk, "_next", next_frame)
    monkeypatch.setattr(tool, "LiveView", View)
    return told, picture


@pytest.mark.parametrize(
    ("person", "turn", "look", "message"),
    [
        (RIGHT_EYE, (0.0, 0.0), "none", "nothing"),
        (LEFT_EYE, (0.0, 0.0), "none", "alarm"),
        (RIGHT_EYE, (30.0, 0.0), "right", "alarm"),
        (RIGHT_EYE, (0.0, 30.0), "up", "alarm"),
        (RIGHT_EYE, (-30.0, 0.0), "left", "nothing"),  # the other side
    ],
)
def test_what_makes_the_siren_sound(
    door: Door,
    person: int,
    turn: tuple[float, float],
    look: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told, picture = _spy(monkeypatch)
    searches: list[tuple[str, bool]] = []  # which part of the program, for turned eyes?
    for module in (tool, attempt):
        make = module.make_detector

        def spy(settings, turned=False, make=make, name=module.__name__):  # type: ignore[no-untyped-def]
            searches.append((name, turned))
            return make(settings, turned=turned)

        monkeypatch.setattr(module, "make_detector", spy)
    numbers: list[dict[str, object]] = []
    lines, got, rang = door.visit(
        _after_wait(person, told, *turn), numbers=numbers.append, token="t" * 16
    )
    assert got == [message] and rang == (message == "alarm")
    # the screen: no other word after "Nearly done", and the answer at the same moment
    words = [line for _, line in lines]
    assert words[0] == {"state": "started"}
    assert words[words.index({"state": "wait"}) :] == [{"state": "wait"}, {"state": "match"}]
    # nothing leaves in between: the moment would show how long the search for the eye took
    wait, match = (next(t for t, line in lines if line["state"] == s) for s in ("wait", "match"))
    assert door.alive and not [t for t in door.alive if wait < t < match]
    # only while it watches (ISSUE-115), and once
    assert [name for name, turned in searches if turned] == [attempt.__name__]
    watched = [row[1] for row in numbers[0]["rows"] if row[0] == "watch"]  # ms, frames' clock
    answer = 1000 * (WATCH_S + ANSWER_S)
    assert answer - 1 <= picture["match"] - watched[0] < answer + 100  # rows: whole milliseconds
    # and the live picture is grey from "Nearly done" on
    covered = picture["covered"]
    assert covered[0] is False and covered[-1] is True and covered.count(True) == 1
    door.events.seek(0)
    text = door.events.read()
    assert "verify_result" not in text and "alarm" not in text and ME not in text
    # and what was seen can be judged again from the numbers
    assert numbers[0]["eye"] == ("left" if person == LEFT_EYE else "right")
    assert numbers[0]["look"] == look
    again = tool.GazeWatch(numbers[0]["px_per_mm"], 2.0)
    for part, ms, *place in numbers[0]["rows"]:
        where = tool.PupilPlace(*place) if place else None
        (again.before if part == "before" else again.add)(ms * 1_000_000, where)
    assert again.result() == numbers[0]["look"]


def test_one_visit_is_one_message(door: Door, monkeypatch: pytest.MonkeyPatch) -> None:
    """The left eye stays in front of the camera: no second alarm. Then somebody unknown comes."""
    monkeypatch.setattr(tool, "GIVE_UP_S", 1.0)

    def script(t: float) -> Scene:
        return Scene(person=LEFT_EYE if t < 14 else None if t < 16.5 else STRANGER)

    lines, got, rang = door.visit(script, attempts=2)
    assert got == ["alarm", "nothing"] and rang
    states = [line["state"] for _, line in lines if line["state"] != "looking"]
    assert states == ["started", "wait", "match", "no_match"]
    words = [line for _, line in lines]
    answer = words.index({"state": "match"})
    assert words[answer + 1] == {"state": "looking", "hint": "again"}  # the answer stays a while
    assert lines[answer + 1][0] - lines[answer][0] > tool.HOLD_S - 0.5
    assert words[answer + 2] == {"state": "looking", "hint": "no_eye"}  # not "Good. Hold still."


def test_not_clear_is_no_match(door: Door, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool, "GIVE_UP_S", 0.3)
    monkeypatch.setattr(tool, "decide", lambda _near, _limit: tool.Answer("unclear"))
    lines, got, rang = door.visit(lambda _t: Scene(person=LEFT_EYE))
    states = [line["state"] for _, line in lines if line["state"] != "looking"]
    assert states == ["started", "no_decision"] and got == ["nothing"] and not rang


@pytest.mark.parametrize("last", ["wait", "match"])
def test_a_closed_screen_does_not_swallow_the_alarm(door: Door, last: str) -> None:
    """The person who forces somebody closes the window after the eye was recognised."""
    sent: list[tuple[object, bool]] = []

    def say(line: dict[str, object]) -> None:
        if line == {"state": last}:
            raise tool.NobodyReads

    settings = alarm.Settings(
        bytes.fromhex((door.keys / "eye.key").read_text("ascii").strip()),
        *(bytes(32), ("127.0.0.1", 9), "left", "right", Path("q"), Path("l")),
    )
    code = door.tool(tool.AlarmLive, lambda _t: Scene(person=LEFT_EYE)).watch_for_alarms(
        ME, lambda record, matched: sent.append((record, matched)), say, lock=door.lock()
    )
    assert code == EXIT_OK and len(sent) == 1  # and then it ended by itself
    assert alarm.judge(settings, *sent[0]) == "alarm"


def test_a_look_can_always_be_judged(door: Door, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review: after a long blink the watching started without knowing how the eye looks when it is
    straight, and the look was missed without a word."""
    told, _picture = _spy(monkeypatch)
    look = _after_wait(RIGHT_EYE, told, 30.0)
    codes: list[float] = []
    add = tool.Memory.add

    def count(self, now: float, code):  # type: ignore[no-untyped-def]
        codes.append(time.monotonic())
        return add(self, now, code)

    monkeypatch.setattr(tool.Memory, "add", count)

    def script(t: float) -> Scene:
        hidden = len(codes) >= 2 and time.monotonic() - codes[1] < 0.7
        return Scene(person=None) if hidden else look(t)

    _lines, got, _rang = door.visit(script)
    assert got == ["alarm"]


def test_the_other_eye_is_no_reference() -> None:
    """Review: two eyes in the picture. The search was at the other one for a moment, and then the
    recognised eye seemed to have moved 60 mm to the side."""

    def place(x: float) -> tool.PupilPlace:
        return tool.PupilPlace(x, 600.0, 60.0, 58.0, 0.0)

    found = tool.Found(tool.Answer("known", ME, "right"), 700.0, 600.0, 14.2)
    ms = 1_000_000
    places = [(n * 33 * ms, place(1590.0)) for n in range(20)]
    places += [(n * 33 * ms, None) for n in range(20, 22)]
    places += [(n * 33 * ms, place(700.0 + n)) for n in range(22, 26)]
    straight = tool._reference(found, places)
    assert [round(p.cx) for _, p in straight] == [722, 723, 724, 725]
    assert tool._reference(found, places[:20]) == []
    assert tool._reference(found, [*places, (2000 * ms, place(700.0))]) == [
        (2000 * ms, place(700.0))
    ]  # older than half a second does not count


def test_nothing_starts_without_an_eye_or_a_key(tmp_path: Path) -> None:
    door = Door(tmp_path)
    run = lambda: door.tool(tool.AlarmLive, lambda _t: Scene()).watch_for_alarms(  # noqa: E731
        ME, lambda _r, _m: None, lambda _l: None, lock=door.lock()
    )
    with pytest.raises(UsageError, match="no saved eye"):
        run()


def test_without_eye_key_it_says_what_to_do(door: Door) -> None:
    key = door.keys / "eye.key"
    away = key.rename(door.keys / "eye.away")
    try:
        with pytest.raises(UsageError, match="init-keys"):
            door.tool(tool.AlarmLive, lambda _t: Scene()).watch_for_alarms(
                ME, lambda _r, _m: None, lambda _l: None, lock=door.lock()
            )
    finally:
        away.rename(key)


def test_it_ends_when_nobody_reads_any_more(door: Door) -> None:
    def gone(_line: dict[str, object]) -> None:
        raise tool.NobodyReads

    code = door.tool(tool.AlarmLive, lambda _t: Scene()).watch_for_alarms(
        ME, lambda _r, _m: None, gone, lock=door.lock()
    )
    assert code == EXIT_OK


def test_the_numbers_are_kept_in_a_private_file(tmp_path: Path) -> None:
    path = tmp_path / "numbers.jsonl"
    write = tool._to_file(path)
    write({"a": 1})
    write({"b": 2})
    assert [json.loads(line) for line in path.read_text("ascii").splitlines()] == [
        {"a": 1},
        {"b": 2},
    ]
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("extra", "word"),
    [
        (["--live-token", "short"], "--live-token"),
        (["--attempts", "-1"], "--attempts must"),
        (["--subject", "Real Name"], "subject"),
        ([], "missing.json"),
    ],
)
def test_wrong_arguments(tmp_path: Path, extra: list[str], word: str, capfd) -> None:  # type: ignore[no-untyped-def]
    base = ["--subject", ME, "--alarm", str(tmp_path / "missing.json"), *extra]
    try:
        assert tool.main(base) == 2
    except SystemExit as stop:
        assert stop.code == 2
    err = capfd.readouterr().err
    assert word in err and (word == "missing.json" or "missing.json" not in err)


def test_the_program_sends_the_last_message_before_it_ends(
    door: Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    got: list[str] = []
    key = alarm.load_key(door.keys / "alarm.key")
    receiver = rec.Receiver(("127.0.0.1", 0), key, lambda kind, _when: got.append(kind))
    threading.Thread(target=receiver.serve_forever, args=(0.01,), daemon=True).start()
    settings = door.settings(receiver.server_address[1])
    eye_key = bytes.fromhex((door.keys / "eye.key").read_text("ascii").strip())

    class Tool:
        def __init__(self, *_args: object) -> None:
            pass

        def watch_for_alarms(self, subject: str, report, _say, **kw: object) -> int:  # type: ignore[no-untyped-def]
            assert subject == ME and kw["attempts"] == 1
            report(tool._record(eye_key, "left", "none"), True)
            return 0

    monkeypatch.setattr(tool, "AlarmLive", Tool)
    assert tool.main(["--subject", ME, "--alarm", str(settings), "--attempts", "1"]) == 0
    receiver.shutdown()
    receiver.server_close()
    assert got == ["alarm"]


@pytest.mark.parametrize(
    ("state", "big", "spoken"),
    [
        ("wait", "...", "Nearly done."),
        ("match", "MATCH", "MATCH, Test. Not a check of a living eye."),
        ("no_match", "NO MATCH", "NO MATCH, I do not know this eye."),
        ("no_decision", "NO DECISION", "NO DECISION, Not clear. Try again."),
    ],
)
def test_the_screen_says_only_the_answer(state: str, big: str, spoken: str) -> None:
    shown = screen.words(json.dumps({"state": state, "who": ME, "eye": "left"}), {ME: "A Name"})
    assert shown is not None and shown["big"] == big and screen.spoken(shown) == spoken
    assert "left" not in str(shown) and "A Name" not in str(shown)
    assert "again" in screen.HINTS
