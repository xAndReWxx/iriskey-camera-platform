"""Sprint 18: the silent alarm of the door program (``examples/consumer/iriskey_alarm.py``).

Two questions: is an alarm ever lost, and can anybody at the door or on the network see one? The
events come from the real ``EventWriter``; the receiver is the real one, without its sound.
Evidence: synthetic."""

from __future__ import annotations

import io
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from iriskey.core.events import EventWriter
from iriskey.core.eyes import BLIND, LEFT, LOOKS, NONE, RIGHT, UP, WORDS, Hidden

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "examples" / "consumer"
sys.path.insert(0, str(FOLDER))

import alarm_receiver  # noqa: E402
import iriskey_alarm as alarm  # noqa: E402
import iriskey_screen as screen  # noqa: E402

EYE_KEY, ALARM_KEY, EVENTS_KEY = bytes(range(32)), bytes(range(1, 33)), bytes(range(2, 34))
MINE = "a" * 32
FAST = {"delay_s": 0.05, "retry_s": 0.1}


def _record(eye: str = RIGHT, look: str = NONE, key: bytes = EYE_KEY) -> dict[str, object]:
    out = io.StringIO()
    fields = {"decision": "match", "reason": "", "templates": 2, "demo": False, "input": "camera"}
    EventWriter(out).emit(
        "verify_result", **fields, attempt_id=MINE, eye=Hidden(key, MINE, eye, look)
    )
    return json.loads(out.getvalue())


def _private(path: Path, text: str) -> Path:
    path.write_text(text, encoding="ascii")
    path.chmod(0o600)
    return path


def _settings_file(folder: Path, port: int = 9, **changes: object) -> Path:
    _private(folder / "eye.key", EYE_KEY.hex())
    _private(folder / "alarm.key", ALARM_KEY.hex())
    data = {
        "eye_key_file": "eye.key",
        "alarm_key_file": "alarm.key",
        "receiver": f"127.0.0.1:{port}",
        "alarm_eye": "left",
        "alarm_look": "right",
        "queue_file": "alarm.queue",
        "log_file": "alarm.log",
    }
    return _private(folder / "alarm.json", json.dumps({**data, **changes}))


class Post:
    """The receiver on a free port, without sound. It can go away and come back on the same one."""

    def __init__(self, key: bytes = ALARM_KEY) -> None:
        self.key = key
        self.got: list[str] = []
        self.port = 0
        self.open()

    def open(self) -> None:
        self.server = alarm_receiver.Receiver(
            ("127.0.0.1", self.port), self.key, lambda kind, _when: self.got.append(kind)
        )
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def wait(self, count: int, seconds: float = 10.0) -> list[str]:
        end = time.monotonic() + seconds
        while len(self.got) < count and time.monotonic() < end:
            time.sleep(0.01)
        return list(self.got)


@pytest.fixture
def post():  # type: ignore[no-untyped-def]
    post = Post()
    yield post
    post.close()


# --- what raises it ---------------------------------------------------------------------------


@pytest.mark.parametrize("eye", WORDS)
@pytest.mark.parametrize("look", LOOKS)
def test_the_door_program_reads_what_the_platform_hid(eye: str, look: str) -> None:
    record = _record(eye, look)
    assert alarm.read_eye(EYE_KEY, record) == (eye, look)
    assert alarm.read_eye(bytes(32), record) is None
    record["event_id"] = "0" * 32  # copied from another event
    assert alarm.read_eye(EYE_KEY, record) is None


@pytest.mark.parametrize(
    ("eye", "look", "matched", "kind"),
    [
        (RIGHT, NONE, True, "nothing"),
        (LEFT, NONE, True, "alarm"),
        (RIGHT, RIGHT, True, "alarm"),
        (RIGHT, LEFT, True, "nothing"),
        (LEFT, RIGHT, True, "alarm"),
        (LEFT, RIGHT, False, "nothing"),  # only after a match
        (NONE, NONE, True, "trouble"),  # saved without an eye: that alarm would never come
        (NONE, RIGHT, True, "alarm"),  # ... but the look was seen (review)
        (NONE, LEFT, True, "trouble"),
    ],
)
def test_what_raises_the_alarm(
    tmp_path: Path, eye: str, look: str, matched: bool, kind: str
) -> None:
    settings = alarm.load_settings(_settings_file(tmp_path))
    assert alarm.judge(settings, _record(eye, look), matched) == kind


def test_a_setting_of_none_never_raises_it(tmp_path: Path) -> None:
    only_eye = alarm.load_settings(_settings_file(tmp_path, alarm_look="none"))
    assert alarm.judge(only_eye, _record(RIGHT, NONE), True) == "nothing"
    assert alarm.judge(only_eye, _record(RIGHT, RIGHT), True) == "nothing"
    only_look = alarm.load_settings(_settings_file(tmp_path, alarm_eye="none"))
    assert alarm.judge(only_look, _record(LEFT, NONE), True) == "nothing"
    assert alarm.judge(only_look, _record(LEFT, RIGHT), True) == "alarm"
    assert alarm.judge(only_look, _record(NONE, RIGHT), True) == "alarm"
    assert alarm.judge(only_look, _record(NONE, NONE), True) == "nothing"  # no eye is needed


def test_more_than_one_look_can_raise_it(tmp_path: Path) -> None:
    both = alarm.load_settings(_settings_file(tmp_path, alarm_look="right, up"))
    sent = {look: alarm.judge(both, _record(RIGHT, look), True) for look in LOOKS}
    assert sent == {NONE: "nothing", RIGHT: "alarm", LEFT: "nothing", UP: "alarm", BLIND: "trouble"}
    assert alarm.judge(both, _record(RIGHT, UP), False) == "nothing"  # only after a match
    only_up = alarm.load_settings(_settings_file(tmp_path, alarm_look="up"))
    assert alarm.judge(only_up, _record(RIGHT, RIGHT), True) == "nothing"
    assert alarm.judge(only_up, _record(RIGHT, UP), True) == "alarm"


def test_an_eye_that_was_gone_after_the_match_is_trouble(tmp_path: Path) -> None:
    """Somebody pulls the person away or covers the camera: no look can be seen, and the receiver
    must not hear "nothing"."""
    settings = alarm.load_settings(_settings_file(tmp_path))
    assert alarm.judge(settings, _record(RIGHT, BLIND), True) == "trouble"
    assert alarm.judge(settings, _record(LEFT, BLIND), True) == "alarm"  # the eye is enough
    assert alarm.judge(settings, _record(RIGHT, BLIND), False) == "nothing"
    only_eye = alarm.load_settings(_settings_file(tmp_path, alarm_look="none"))
    assert alarm.judge(only_eye, _record(RIGHT, BLIND), True) == "nothing"  # looks mean nothing


def test_a_platform_of_another_version_is_trouble_at_the_first_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old platform does not know "up". It must not say "looked nowhere" for it."""
    monkeypatch.setattr("iriskey.core.eyes.LABEL", b"iriskey.eye/v1")
    settings = alarm.load_settings(_settings_file(tmp_path))
    assert alarm.judge(settings, _record(RIGHT, NONE), True) == "trouble"


def test_a_wrong_key_is_trouble_and_not_silence(tmp_path: Path) -> None:
    settings = alarm.load_settings(_settings_file(tmp_path))
    assert alarm.judge(settings, _record(RIGHT, key=bytes(32)), True) == "trouble"
    for strange in (None, {}, {"payload": 3}, {"payload": {"eye": "é" * 64}, "event_id": 5}):
        assert alarm.judge(settings, strange, True) == "trouble"
        assert alarm.judge(settings, strange, False) == "nothing"


# --- one message ------------------------------------------------------------------------------


def test_all_kinds_look_the_same_and_only_the_key_tells_them_apart() -> None:
    messages = {kind: alarm.seal(ALARM_KEY, kind, 1_800_000_000.7) for kind in alarm.KINDS}
    assert {len(m) for m in messages.values()} == {alarm.MESSAGE_BYTES}
    assert len({m[:4] + m[20:28] for m in messages.values()}) == 1  # same time, same start
    assert len({m[4:20] for m in messages.values()}) == 4 and len({*messages.values()}) == 4
    for kind, message in messages.items():
        assert alarm.open_message(ALARM_KEY, message) == (kind, 1_800_000_000)
        assert alarm.open_message(EYE_KEY, message) is None
        for at in (0, 5, 22, 40):  # any changed byte
            changed = bytearray(message)
            changed[at] ^= 1
            assert alarm.open_message(ALARM_KEY, bytes(changed)) is None
    assert alarm.open_message(ALARM_KEY, b"") is None


# --- never lost -------------------------------------------------------------------------------


def _sender(tmp_path: Path, port: int):  # type: ignore[no-untyped-def]
    return alarm.AlarmSender(alarm.load_settings(_settings_file(tmp_path, port)), **FAST)


def test_one_message_after_every_attempt(tmp_path: Path, post: Post) -> None:
    sender = _sender(tmp_path, post.port)
    for n, (record, matched) in enumerate(
        [(_record(RIGHT), True), (_record(LEFT), True), (None, False), (_record(NONE), True)], 1
    ):
        sender.report(record, matched)
        post.wait(n)
    assert post.got == ["nothing", "alarm", "nothing", "trouble"]
    sender.close()
    assert sender.waiting == 0 and (tmp_path / "alarm.queue").read_bytes() == b""


def test_nothing_is_lost_when_the_receiver_is_down_and_comes_back(tmp_path: Path) -> None:
    post = Post()
    post.close()
    sender = _sender(tmp_path, post.port)
    for eye in (RIGHT, LEFT, RIGHT):
        sender.report(_record(eye), True)
    time.sleep(0.5)
    assert sender.waiting == 3 and post.got == []
    post.open()
    assert post.wait(3) == ["nothing", "alarm", "nothing"]  # in their order, each one once
    sender.close()
    post.close()


def test_nothing_is_lost_when_the_door_program_ends_first(tmp_path: Path) -> None:
    post = Post()
    post.close()
    sender = _sender(tmp_path, post.port)
    sender.report(_record(LEFT), True)
    sender.close()
    lines = (tmp_path / "alarm.queue").read_text(encoding="ascii").splitlines()
    assert [len(line) for line in lines] == [2 * alarm.MESSAGE_BYTES]
    with (tmp_path / "alarm.queue").open("a", encoding="ascii") as queue:
        queue.write("ab12\nnot hex")  # a crash or a finger in the file
    post.open()
    again = _sender(tmp_path, post.port)
    assert post.wait(2) == ["alarm", "trouble"]  # trouble: something may be missing
    again.close()
    assert "2 unreadable" in (tmp_path / "alarm.log").read_text(encoding="utf-8")
    post.close()


def test_a_message_made_with_an_older_key_does_not_block_the_next_alarm(
    tmp_path: Path, post: Post
) -> None:
    """Review: the receiver never takes it, and everything behind it waited for ever."""
    old = alarm.seal(bytes(32), "alarm", time.time()).hex()
    good = alarm.seal(ALARM_KEY, "nothing", time.time()).hex()
    _private(tmp_path / "alarm.queue", f"{old}\n{good}\n{good[:-1]}0\n")
    sender = _sender(tmp_path, post.port)
    sender.report(_record(LEFT), True)
    assert post.wait(3) == ["nothing", "trouble", "alarm"]
    sender.close()
    aside = (tmp_path / "alarm.queue.unreadable").read_text(encoding="ascii").split()
    assert old in aside  # kept: it may have been an alarm


def test_an_alarm_is_in_the_file_while_the_network_is_slow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review: it was only in memory until the running delivery ended."""
    busy, go = threading.Event(), threading.Event()

    def stuck(_settings: object, _message: bytes) -> bool:
        busy.set()
        return go.wait(10) and False

    monkeypatch.setattr(alarm, "deliver", stuck)
    sender = _sender(tmp_path, 9)
    sender.report(_record(RIGHT), True)
    assert busy.wait(5)
    sender.report(_record(LEFT), True)
    end = time.monotonic() + 2
    kinds: list[str] = []
    while len(kinds) < 2 and time.monotonic() < end:
        time.sleep(0.02)
        lines = (tmp_path / "alarm.queue").read_text(encoding="ascii").split()
        kinds = [alarm.open_message(ALARM_KEY, bytes.fromhex(line))[0] for line in lines]
    assert kinds == ["nothing", "alarm"]
    go.set()
    sender.close()


def _kinds(folder: Path) -> list[str]:
    lines = (folder / "alarm.queue").read_text(encoding="ascii").split()
    return [alarm.open_message(ALARM_KEY, bytes.fromhex(line))[0] for line in lines]


class _BusyFile:
    """Another program holds the queue file for a moment: it cannot be exchanged."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.busy = True
        real = Path.replace

        def replace(path: Path, target: Path) -> Path:
            if self.busy and Path(target).name == "alarm.queue":
                raise PermissionError(13, "in use")
            return real(path, target)

        monkeypatch.setattr(alarm.Path, "replace", replace)


def test_an_alarm_that_could_not_be_saved_is_saved_when_the_program_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review: it was only in memory, and gone."""
    monkeypatch.setattr(alarm, "NETWORK_S", 0.1)
    monkeypatch.setattr(alarm, "deliver", lambda *_a: time.sleep(3) or False)  # it hangs
    sender = _sender(tmp_path, 9)
    sender.report(_record(RIGHT), True)
    time.sleep(0.3)
    file = _BusyFile(monkeypatch)
    sender.report(_record(LEFT), True)
    time.sleep(0.3)
    file.busy = False
    assert _kinds(tmp_path) == ["nothing"]
    sender.close()
    assert _kinds(tmp_path) == ["nothing", "alarm"]


def test_a_delivered_alarm_does_not_stay_in_the_file(
    tmp_path: Path, post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review: after a restart of both programs it was shown a second time."""
    sender = _sender(tmp_path, post.port)
    real = alarm.deliver
    file = _BusyFile(monkeypatch)
    file.busy = False

    def deliver(settings, message: bytes) -> bool:  # type: ignore[no-untyped-def]
        done = real(settings, message)
        file.busy = True  # just now the file cannot be changed
        return done

    monkeypatch.setattr(alarm, "deliver", deliver)
    sender.report(_record(LEFT), True)
    assert post.wait(1) == ["alarm"]
    time.sleep(0.2)
    file.busy = False
    end = time.monotonic() + 3
    while _kinds(tmp_path) and time.monotonic() < end:
        time.sleep(0.02)
    assert _kinds(tmp_path) == []  # tried again by itself, without a new attempt
    sender.close()


def test_the_note_about_unreadable_messages_cannot_get_lost(tmp_path: Path) -> None:
    """Second review: it was written after the lines were gone, so a crash between lost it."""
    old = alarm.seal(bytes(32), "alarm", time.time()).hex()
    _private(tmp_path / "alarm.queue", f"{old}\n")
    waiting = alarm.Queue(tmp_path / "alarm.queue", ALARM_KEY)
    assert _kinds(tmp_path) == ["trouble"]  # before anything else happens
    waiting.close()


def test_a_second_door_program_with_the_same_queue_is_refused(tmp_path: Path) -> None:
    """Review: each one overwrote the alarms of the other."""
    first = _sender(tmp_path, 9)
    with pytest.raises(alarm.AlarmError, match="already"):
        _sender(tmp_path, 9)
    first.close()
    _sender(tmp_path, 9).close()  # free again


def test_a_strange_network_error_does_not_end_the_sending(
    tmp_path: Path, post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = alarm.socket.create_connection
    calls: list[int] = []

    def odd(*args: object, **kw: object):  # type: ignore[no-untyped-def]
        calls.append(1)
        if len(calls) == 1:
            raise UnicodeError("label empty or too long")
        if len(calls) == 2:
            raise RuntimeError("something new")
        return real(*args, **kw)

    monkeypatch.setattr(alarm.socket, "create_connection", odd)
    sender = _sender(tmp_path, post.port)
    sender.report(_record(LEFT), True)
    assert post.wait(1) == ["alarm"] and len(calls) == 3
    sender.close()


def test_a_slow_way_to_the_receiver_still_leaves_time_for_its_answer(
    tmp_path: Path, post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review: a name with a dead first address used up the time, and nothing was ever taken."""
    real = alarm.socket.create_connection

    def slow(*args: object, **kw: object):  # type: ignore[no-untyped-def]
        time.sleep(0.5)
        return real(*args, **kw)

    monkeypatch.setattr(alarm.socket, "create_connection", slow)
    monkeypatch.setattr(alarm, "NETWORK_S", 0.4)
    settings = alarm.load_settings(_settings_file(tmp_path, post.port))
    assert alarm.deliver(settings, alarm.seal(ALARM_KEY, "alarm", time.time()))


def test_a_report_during_a_slow_delivery_is_sent_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found while writing it: such a report waited until the next attempt."""
    got: list[str] = []
    busy = threading.Event()

    def slow(settings, message: bytes) -> bool:  # type: ignore[no-untyped-def]
        busy.set()
        time.sleep(0.3)
        got.append(alarm.open_message(ALARM_KEY, message)[0])
        return True

    monkeypatch.setattr(alarm, "deliver", slow)
    sender = _sender(tmp_path, 9)
    sender.report(_record(RIGHT), True)
    assert busy.wait(5)
    sender.report(_record(LEFT), True)
    end = time.monotonic() + 5
    while len(got) < 2 and time.monotonic() < end:
        time.sleep(0.01)
    assert got == ["nothing", "alarm"]
    sender.close()


@pytest.mark.parametrize("reply", [b"", b"ok", bytes(32), "echo"])
def test_a_false_receiver_cannot_make_an_alarm_disappear(tmp_path: Path, reply: object) -> None:
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(5)
    port = listener.getsockname()[1]
    seen: list[bytes] = []

    def pretend() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                message = alarm.receive_exactly(connection, 60, time.monotonic() + 1)
                seen.append(message)
                connection.sendall(message[-32:] if reply == "echo" else reply)  # type: ignore[arg-type]

    thread = threading.Thread(target=pretend, daemon=True)
    thread.start()
    sender = _sender(tmp_path, port)
    sender.report(_record(LEFT), True)
    end = time.monotonic() + 5
    while len(seen) < 2 and time.monotonic() < end:
        time.sleep(0.01)
    assert len(seen) >= 2 and len(set(seen)) == 1  # tried again, still in the queue
    assert sender.waiting == 1
    listener.close()
    sender.close()


def test_a_full_disk_does_not_stop_the_alarm(
    tmp_path: Path, post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender = _sender(tmp_path, post.port)

    def full(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(alarm.os, "fsync", full)
    sender.report(_record(LEFT), True)
    assert post.wait(1) == ["alarm"]
    monkeypatch.undo()
    sender.close()
    log = (tmp_path / "alarm.log").read_text(encoding="utf-8")
    assert "receiver reached, 0 waiting" in log


def test_an_error_inside_becomes_trouble_and_the_next_one_still_works(
    tmp_path: Path, post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    sender = _sender(tmp_path, post.port)
    real = alarm.judge
    monkeypatch.setattr(alarm, "judge", lambda *_a: 1 / 0)
    sender.report(_record(RIGHT), True)
    assert post.wait(1) == ["trouble"]
    monkeypatch.setattr(alarm, "judge", real)
    sender.report(_record(LEFT), True)
    assert post.wait(2) == ["trouble", "alarm"]
    sender.close()


# --- the receiver -----------------------------------------------------------------------------


def test_the_receiver_counts_a_repeated_message_once_and_answers_no_stranger(
    post: Post, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = alarm.seal(ALARM_KEY, "alarm", time.time())
    settings = alarm.Settings(
        EYE_KEY, ALARM_KEY, ("127.0.0.1", post.port), LEFT, NONE, Path("q"), Path("l")
    )
    assert alarm.deliver(settings, message) and alarm.deliver(settings, message)
    assert post.wait(1) == ["alarm"]  # shown after the answer
    assert not alarm.deliver(settings, alarm.seal(EYE_KEY, "alarm", time.time()))
    monkeypatch.setattr(alarm, "NETWORK_S", 0.3)
    assert not alarm.deliver(settings, message[:-1])
    assert post.got == ["alarm"]


def test_a_silent_visitor_does_not_block_the_receiver(post: Post) -> None:
    idle = [socket.create_connection(("127.0.0.1", post.port)) for _ in range(5)]
    settings = alarm.Settings(
        EYE_KEY, ALARM_KEY, ("127.0.0.1", post.port), LEFT, NONE, Path("q"), Path("l")
    )
    start = time.monotonic()
    assert alarm.deliver(settings, alarm.seal(ALARM_KEY, "alarm", time.time()))
    assert time.monotonic() - start < 2
    for connection in idle:
        connection.close()


# --- nobody can see it ------------------------------------------------------------------------

PLATFORM = """
import sys
sys.path.insert(0, {src!r})
from iriskey.core.events import EventWriter
from iriskey.core.eyes import Hidden
w = EventWriter(sys.stdout, source="iriskey-verify", sign_key=bytes(range(2, 34)))
me, eye, look = sys.argv[1:]
tag = dict(attempt_id=me, input="camera")
for hint in ("ok", "wait", "done"):
    w.emit("guide", hint=hint, **tag)
hidden = Hidden(bytes(range(32)), me, eye, look)
w.emit("verify_result", decision="match", reason="", templates=2, demo=False, eye=hidden, **tag)
"""


def _door(tmp_path: Path, port: int, eye: str, look: str) -> list[str]:
    folder = tmp_path / f"{eye}-{look}"
    folder.mkdir()
    program = folder / "platform.py"
    program.write_text(PLATFORM.format(src=str(ROOT / "src")), encoding="utf-8")
    key = _private(folder / "events.key", EVENTS_KEY.hex())
    settings = _settings_file(folder, port)
    command = [sys.executable, str(program), "{attempt_id}", eye, look]
    base = ["--key-file", str(key), "--alarm", str(settings), "--text", "--", *command]
    assert screen.main(base) == 0
    return [str(folder / name) for name in ("alarm.log", "alarm.queue")]


def test_the_door_shows_and_logs_the_same_for_an_alarm(
    tmp_path: Path, post: Post, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(alarm, "DELAY_S", 0.05)
    cases = [(RIGHT, NONE), (LEFT, NONE), (RIGHT, RIGHT), (LEFT, RIGHT)]
    shown, logs = [], []
    for eye, look in cases:
        files = _door(tmp_path, post.port, eye, look)
        out = capsys.readouterr()
        shown.append((out.out.splitlines()[-1], out.err))
        logs.append([line[20:] for line in Path(files[0]).read_text("utf-8").splitlines()])
        assert Path(files[1]).read_bytes() == b""
        if os.name == "posix":
            assert all(os.stat(f).st_mode & 0o077 == 0 for f in files)
    assert post.wait(4) == ["nothing", "alarm", "alarm", "alarm"]
    assert shown == [("MATCH", "")] * 4
    assert logs == [["started, 0 waiting", "receiver reached, 0 waiting"]] * 4


def test_the_network_shows_the_same_bytes_at_the_same_moment(tmp_path: Path) -> None:
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(10)
    settings = alarm.load_settings(_settings_file(tmp_path, listener.getsockname()[1]))
    sender = alarm.AlarmSender(settings, delay_s=0.3, retry_s=60.0)
    rows = []
    for eye, matched in ((RIGHT, True), (LEFT, True), (RIGHT, False), (NONE, True)) * 2:
        start = time.monotonic()
        sender.report(_record(eye), matched)
        connection, _ = listener.accept()
        delay = time.monotonic() - start
        with connection:
            message = alarm.receive_exactly(connection, 100, time.monotonic() + 0.2)
            connection.sendall(alarm.answer_to(ALARM_KEY, message))
        rows.append((len(message), delay))
        while sender.waiting:
            time.sleep(0.005)
    sender.close()
    listener.close()
    assert {size for size, _ in rows} == {60}
    assert all(0.29 < delay < 0.6 for _, delay in rows), rows


def test_the_window_treats_every_match_the_same(tmp_path: Path) -> None:
    """The window hands over the attempt after it shows the answer, and never looks into it."""
    order: list[str] = []

    class Session:
        def poll(self):  # type: ignore[no-untyped-def]
            attempt = screen.Attempt(screen.Consumer(EVENTS_KEY, 10), MINE, allow_demo=False)
            attempt.answer, attempt.record = screen.Answer("MATCH"), _record(LEFT)
            return attempt

    window = object.__new__(screen.Window)
    window._session, window._running, window._hold, window._clear_at = Session(), True, 1.0, None
    window.show = lambda big, small: order.append(f"{big}|{small}")
    window._after = lambda attempt: order.append("after")
    window.root = type("Root", (), {"after": lambda *_a: None})()
    window.tick()
    assert order == ["MATCH|", "after"]


# --- settings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"alarm_eye": "both"},
        {"alarm_eye": "none", "alarm_look": "none"},
        {"alarm_eye": "up"},
        {"alarm_look": "down"},
        {"alarm_look": "right, "},
        {"alarm_look": "up, none"},
        {"alarm_look": "blind"},
        {"receiver": "somewhere"},
        {"receiver": "127.0.0.1:0"},
        {"receiver": ":8765"},
        {"receiver": "alarm..lan:8765"},
        {"receiver": "a" * 64 + ".lan:8765"},
        {"alarm_key_file": "missing.key"},
        {"eye_key_file": "alarm.json"},
        {"extra": "x"},
        {"log_file": ""},
        {"queue_file": 5},
    ],
)
def test_a_mistake_in_the_settings_is_shown_at_the_start(
    tmp_path: Path, changes: dict[str, object], capsys
) -> None:  # type: ignore[no-untyped-def]
    path = _settings_file(tmp_path, **changes)
    with pytest.raises(alarm.AlarmError):
        alarm.load_settings(path)
    key = _private(tmp_path / "events.key", EVENTS_KEY.hex())
    with pytest.raises(SystemExit) as stop:
        screen.main(["--key-file", str(key), "--alarm", str(path), "--text", "--", "{attempt_id}"])
    assert stop.value.code == 2 and "alarm settings" in capsys.readouterr().err


def test_a_log_that_cannot_be_written_is_shown_at_the_start(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    """Review: it is the only place that says that the receiver cannot be reached."""
    path = _settings_file(tmp_path, log_file="logs/alarm.log")
    key = _private(tmp_path / "events.key", EVENTS_KEY.hex())
    with pytest.raises(SystemExit) as stop:
        screen.main(["--key-file", str(key), "--alarm", str(path), "--text", "--", "{attempt_id}"])
    assert stop.value.code == 2 and "alarm settings" in capsys.readouterr().err


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize("name", ["alarm.json", "eye.key", "alarm.key", "alarm.queue", "alarm.log"])
def test_files_that_others_can_read_are_refused(tmp_path: Path, name: str) -> None:
    path = _settings_file(tmp_path)
    for made in ("alarm.queue", "alarm.log"):
        (tmp_path / made).touch(mode=0o600)
    (tmp_path / name).chmod(0o644)
    with pytest.raises(alarm.AlarmError, match="private"):
        alarm.AlarmSender(alarm.load_settings(path))


def test_the_settings_never_show_what_raises_the_alarm(tmp_path: Path) -> None:
    settings = alarm.load_settings(_settings_file(tmp_path))
    assert repr(settings) == "Settings()"


def test_the_commands(tmp_path: Path, post: Post, capsys) -> None:  # type: ignore[no-untyped-def]
    key = tmp_path / "new.key"
    assert alarm.main(["make-key", str(key)]) == 0
    assert len(alarm.load_key(key)) == 32 and alarm.main(["make-key", str(key)]) == 2
    path = _settings_file(tmp_path, post.port)
    assert alarm.main(["test", str(path)]) == 0 and post.wait(1) == ["test"]
    assert alarm.main(["test", str(_settings_file(tmp_path, 9))]) == 1
    out = capsys.readouterr()
    assert key.read_text(encoding="ascii").strip() not in out.out + out.err
