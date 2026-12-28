"""Sprint 16: the separate screen program (``examples/consumer/iriskey_screen.py``).

It must show MATCH only for a signed, fresh, new answer to its own question. The events here
are made by the real ``EventWriter``; the platform is a small stand-in program.
Evidence: synthetic."""

from __future__ import annotations

import ast
import datetime as dt
import importlib.util
import io
import json
import sys
import time
from pathlib import Path

import pytest

from iriskey.app.guide import TEXTS
from iriskey.app.recognise import WHY
from iriskey.core.events import EventWriter, sign

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "examples" / "consumer"
sys.path.insert(0, str(FOLDER))
spec = importlib.util.spec_from_file_location("iriskey_screen", FOLDER / "iriskey_screen.py")
assert spec is not None and spec.loader is not None
screen = importlib.util.module_from_spec(spec)
sys.modules["iriskey_screen"] = screen
spec.loader.exec_module(screen)

KEY = bytes(range(32))
MINE = "a" * 32


def _line(event: str = "verify_result", key: bytes | None = KEY, **changes: object) -> str:
    fields: dict[str, object] = {"attempt_id": MINE, "input": "camera"}
    if event == "verify_result":
        fields |= {"decision": "match", "reason": "", "templates": 1, "demo": False}
    out = io.StringIO()
    EventWriter(out, source="iriskey-run", sign_key=key).emit(event, **{**fields, **changes})
    return out.getvalue()


def _attempt(demo: bool = False):  # type: ignore[no-untyped-def]
    return screen.Attempt(screen.Consumer(KEY, 10.0), MINE, allow_demo=demo)


def test_a_signed_fresh_own_match_is_shown() -> None:
    a = _attempt()
    a.feed(_line())
    assert a.answer == screen.Answer("MATCH")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"key": bytes(32)}, "bad_signature"),
        ({"key": None}, "unsigned"),
        ({"swap": ('"templates"', '"Templates"')}, "bad_signature"),
        ({"attempt_id": "b" * 32}, "foreign"),
        ({"attempt_id": ""}, "foreign"),
    ],
)
def test_forged_and_foreign_answers_are_never_shown(changes: dict, reason: str) -> None:
    # Made here, not in the list above: that is built when pytest starts, and in a long run
    # the answer would be too old before the test begins (ISSUE-088).
    swap = changes.get("swap", ("", ""))
    line = _line(**{k: v for k, v in changes.items() if k != "swap"}).replace(*swap)
    a = _attempt(demo=True)
    a.feed(line)
    assert a.answer is None and dict(a.refused) == {reason: 1}
    assert a.end("stopped").verdict == "NO DECISION"


def test_a_no_match_turned_into_a_match_is_refused() -> None:
    record = json.loads(_line(decision="no_match"))
    record["payload"]["decision"] = "match"
    a = _attempt()
    a.feed(json.dumps(record))
    assert a.answer is None and a.refused["bad_signature"] == 1


def test_an_old_or_repeated_answer_is_refused() -> None:
    line = _line()
    a = _attempt()
    a.feed(line, now=dt.datetime.now(dt.UTC) + dt.timedelta(seconds=60))
    assert a.answer is None and a.refused["stale"] == 1
    assert "clocks" in a.end("x").why
    consumer = screen.Consumer(KEY, 10.0)
    first = screen.Attempt(consumer, MINE, allow_demo=False)
    again = screen.Attempt(consumer, MINE, allow_demo=False)
    first.feed(line)
    again.feed(line)
    assert first.answer.verdict == "MATCH" and again.answer is None
    assert again.refused["duplicate"] == 1


@pytest.mark.parametrize(
    "changes", [{"demo": True}, {"input": "replay"}, {"demo": True, "input": "replay"}]
)
def test_a_demo_match_needs_the_demo_option(changes: dict[str, object]) -> None:
    line = _line(**changes)
    a, b = _attempt(), _attempt(demo=True)
    a.feed(line)
    b.feed(line)
    assert a.answer.verdict == "NO DECISION" and "--demo" in a.answer.why
    assert b.answer.verdict == "MATCH"


@pytest.mark.parametrize("demo", [None, 0, "", "false", "missing"])
def test_only_an_exact_false_means_not_a_demo(demo: object) -> None:
    record = json.loads(_line())
    record["payload"]["demo"] = demo
    if demo == "missing":
        del record["payload"]["demo"]
    record["sig"] = sign(record, KEY)
    a = _attempt()
    a.feed(json.dumps(record))
    assert a.answer.verdict == "NO DECISION"


@pytest.mark.parametrize(
    ("decision", "verdict"),
    [("no_match", "NO MATCH"), ("no_decision", "NO DECISION"), ("MATCH", "NO DECISION")],
)
def test_other_decisions(decision: str, verdict: str) -> None:
    record = json.loads(_line())
    record["payload"] |= {"decision": decision, "reason": "liveness"}
    record["sig"] = sign(record, KEY)
    a = _attempt(demo=True)
    a.feed(json.dumps(record))
    assert a.answer.verdict == verdict


def test_the_first_answer_stays() -> None:
    a = _attempt()
    a.feed(_line(decision="no_match"))
    a.feed(_line())
    assert a.answer.verdict == "NO MATCH" and a.end("late").verdict == "NO MATCH"


def test_guide_words_are_shown_and_unknown_ones_are_not() -> None:
    a = _attempt()
    a.feed(_line("guide", hint="closer"))
    assert a.hint == "Come closer."
    a.feed(_line("guide", hint="further", attempt_id="b" * 32))
    assert a.hint == "Come closer."  # words for somebody else
    record = json.loads(_line("guide", hint="closer"))
    record["payload"]["hint"] = "Pay 100 at the door"
    record["sig"] = sign(record, KEY)
    a.feed(json.dumps(record))
    assert a.hint == "" and a.answer is None


def test_junk_never_crashes_it() -> None:
    a = _attempt()
    for junk in ("", "\n", "{", "[]", "x" * 70_000, '{"schema": "iriskey.event/v1"}', "\x00"):
        a.feed(junk)
    for payload in (None, [], "match", 3):
        record = json.loads(_line())
        record["payload"] = payload
        record["sig"] = sign(record, KEY)
        a.feed(json.dumps(record))
    assert a.answer is None


def test_the_words_cover_what_the_platform_says() -> None:
    assert set(screen.HINTS) == set(TEXTS)
    only_enrol = {"few_good_pictures", "pictures_disagree"}
    only_enrol |= {"saved_as_other_eye", "not_the_saved_eye"}
    assert set(WHY) - only_enrol <= set(screen.WHY)


# --- with a program that plays the platform ---------------------------------------------------

STAND_IN = """
import sys, time
sys.path.insert(0, {src!r})
from iriskey.core.events import EventWriter
w = EventWriter(sys.stdout, source="iriskey-run", sign_key=bytes(range(32)))
me, how = sys.argv[1], sys.argv[2]
tag = dict(attempt_id=me, input="camera")
if how == "flood":
    for _ in range(20000): print("x" * 50)
if how == "silent":
    time.sleep(30)
if how != "stops":
    w.emit("guide", hint="closer", **tag)
    w.emit("verify_result", decision="match", reason="", templates=1, demo=False, **tag)
"""


def _session(tmp_path: Path, how: str, timeout_s: float = 20.0):  # type: ignore[no-untyped-def]
    program = tmp_path / "platform.py"
    program.write_text(STAND_IN.format(src=str(ROOT / "src")), encoding="utf-8")
    command = [sys.executable, str(program), "{attempt_id}", how]
    return screen.Session(
        command, screen.Consumer(KEY, 10.0), allow_demo=False, timeout_s=timeout_s
    )


def _ask(session) -> object:  # type: ignore[no-untyped-def]
    session.start()
    end = time.monotonic() + 30
    while session.poll().answer is None and time.monotonic() < end:
        time.sleep(0.01)
    return session.attempt.answer


def test_two_attempts_have_two_ids_and_both_get_their_answer(tmp_path: Path) -> None:
    session = _session(tmp_path, "answers")
    ids = []
    for _ in range(2):
        assert _ask(session) == screen.Answer("MATCH")
        ids.append(session.attempt._id)
        session._process.wait(10)
    assert ids[0] != ids[1] and all(len(i) == 32 for i in ids)


@pytest.mark.parametrize(
    ("how", "timeout_s", "why"),
    [("stops", 20.0, "stopped"), ("silent", 0.5, "in time"), ("flood", 20.0, "stopped")],
)
def test_no_valid_answer_is_no_decision(
    tmp_path: Path, how: str, timeout_s: float, why: str
) -> None:
    session = _session(tmp_path, how, timeout_s)
    answer = _ask(session)
    assert answer.verdict == "NO DECISION" and why in answer.why  # type: ignore[attr-defined]
    session._process.wait(10)  # also after a flood: the platform is never blocked


def test_a_command_that_does_not_exist_is_no_decision() -> None:
    consumer = screen.Consumer(KEY, 10.0)
    session = screen.Session(
        ["no-such-program-iriskey", "{attempt_id}"], consumer, allow_demo=False, timeout_s=5
    )
    answer = _ask(session)
    assert answer.verdict == "NO DECISION" and "did not start" in answer.why  # type: ignore[attr-defined]


def test_the_terminal_version(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    key = tmp_path / "events.key"
    key.write_text(KEY.hex(), encoding="ascii")
    command = _session(tmp_path, "answers")._command
    assert screen.main(["--key-file", str(key), "--text", "--demo", "--", *command]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "*** DEMO ***" and lines[-1] == "MATCH (DEMO)"
    assert screen.main(["--key-file", str(key), "--text", "--", *command]) == 0
    assert "DEMO" not in capsys.readouterr().out


@pytest.mark.parametrize("bad", [["verify"], ["--timeout", "0", "--", "{attempt_id}"]])
def test_wrong_arguments(tmp_path: Path, bad: list[str]) -> None:
    key = tmp_path / "events.key"
    key.write_text(KEY.hex(), encoding="ascii")
    with pytest.raises(SystemExit) as stop:
        screen.main(["--key-file", str(key), *bad])
    assert stop.value.code == 2


def test_the_window(tmp_path: Path) -> None:
    tk = pytest.importorskip("tkinter")
    session = _session(tmp_path, "answers")
    try:
        window = screen.Window(session, demo=True, hold_s=0.2, fullscreen=False)
    except tk.TclError:
        pytest.skip("no display here")
    try:
        assert window.text[0] == "READY"
        window.start()
        seen = set()
        end = time.monotonic() + 20
        window.tick()
        while time.monotonic() < end and not ({"MATCH"} <= seen and window.text[0] == "READY"):
            window.root.update()
            seen.add(window.text[0])
            time.sleep(0.01)
        assert "MATCH" in seen and window.text[0] == "READY"  # the answer goes away again
        labels = [w.cget("text") for w in window.root.winfo_children()]
        assert "DEMO" in labels
    finally:
        window.close()


@pytest.mark.parametrize(
    "name", ["iriskey_screen", "iriskey_alarm", "alarm_receiver", "alarm_sound"]
)
def test_it_imports_nothing_from_iriskey_and_uses_no_shell(name: str) -> None:
    text = (FOLDER / f"{name}.py").read_text(encoding="utf-8")
    names = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    assert names <= set(sys.stdlib_module_names) | {
        "__future__",
        "iriskey_consumer",
        "iriskey_alarm",
        "alarm_sound",
    }
    assert "shell=" not in text and "os.system" not in text
