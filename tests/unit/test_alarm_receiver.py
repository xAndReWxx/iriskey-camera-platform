"""The receiver that makes the noise (``alarm_receiver.py``, ``alarm_sound.py``; Sprint 18).

Questions: does the siren sound until somebody stops it, is an alarm ever lost or counted twice, and
does the answer on the network say nothing? No test here makes a real sound. Evidence: synthetic."""

from __future__ import annotations

import io
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import wave
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "examples" / "consumer"
sys.path.insert(0, str(FOLDER))

import alarm_receiver as rec  # noqa: E402
import alarm_sound as sound  # noqa: E402
import iriskey_alarm as alarm  # noqa: E402

KEY = bytes(range(1, 33))
SOUNDS = {name: sound.Sound(Path(name), 0.02) for name in sound.TONES}


def _until(check: Callable[[], object], seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.005)
    return False


def _message(kind: str = "alarm", ago: float = 0.0) -> bytes:
    return alarm.seal(KEY, kind, time.time() - ago)


class Speaker:
    """Plays nothing, and remembers what it was asked to play."""

    def __init__(self, works: bool = True) -> None:
        self.works = works
        self.played: list[str] = []
        self.at_once = self.most = 0

    def __call__(self, what: sound.Sound, stop: threading.Event) -> bool:
        self.at_once += 1
        self.most = max(self.most, self.at_once)
        self.played.append(what.path.stem)
        stop.wait(what.seconds)
        self.at_once -= 1
        return self.works


@pytest.fixture
def speaker() -> Speaker:
    return Speaker()


@pytest.fixture
def siren(speaker: Speaker) -> Iterator[sound.Siren]:
    siren = sound.Siren(SOUNDS, speaker)
    yield siren
    siren.close()


# --- the sound --------------------------------------------------------------------------------


def test_the_sounds_are_real_and_different(tmp_path: Path) -> None:
    made = sound.make_sounds(tmp_path)
    assert set(made) == {"alarm", "trouble", "beep"}
    loudest = {}
    for name, one in made.items():
        with wave.open(str(one.path), "rb") as wav:
            assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 22_050)
            data = memoryview(wav.readframes(wav.getnframes())).cast("h")
        assert one.seconds == pytest.approx(len(data) / 22_050) and 0.2 < one.seconds < 3
        loudest[name] = max(data)
        assert data[0] == 0 and abs(data[-1]) < 3000  # no click
    assert all(value > 25_000 for value in loudest.values())
    assert len({one.path.read_bytes() for one in made.values()}) == 3


def test_an_own_sound_must_be_a_usable_file(tmp_path: Path) -> None:
    good = sound.make_sounds(tmp_path)["trouble"]
    folder = tmp_path / "x"
    own = sound.make_sounds(folder, good.path)["alarm"]
    assert own == sound.Sound(folder / "alarm.wav", good.seconds)
    assert own.path.read_bytes() == good.path.read_bytes()  # a copy: the file may go away
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"RIFF")
    with pytest.raises(ValueError, match="bad.wav"):
        sound.make_sounds(folder, bad)
    with wave.open(str(bad), "wb") as out:
        out.setparams((1, 2, 8000, 0, "NONE", ""))
        out.writeframes(bytes(20))
    with pytest.raises(ValueError, match="seconds"):
        sound.make_sounds(folder, bad)
    with pytest.raises(OSError):
        sound.make_sounds(folder, tmp_path / "missing.wav")


def test_the_siren_goes_on_until_somebody_stops_it(siren: sound.Siren, speaker: Speaker) -> None:
    siren.ring()
    assert _until(lambda: len(speaker.played) >= 5) and siren.ringing
    siren.ring()  # a second alarm: still one sound
    siren.once("beep")  # not now
    assert _until(lambda: len(speaker.played) >= 10)
    siren.stop()
    assert siren.wait_quiet(1.0) and not siren.ringing
    count = len(speaker.played)
    time.sleep(0.1)
    assert speaker.played == ["alarm"] * count and speaker.most == 1
    siren.ring()  # and it works again
    assert _until(lambda: len(speaker.played) > count + 1)


def test_enter_cuts_a_long_sound(speaker: Speaker) -> None:
    siren = sound.Siren({**SOUNDS, "alarm": sound.Sound(Path("alarm"), 30.0)}, speaker)
    siren.ring()
    assert _until(lambda: speaker.played == ["alarm"])
    siren.stop()
    assert siren.wait_quiet(1.0)
    siren.close()


def test_a_second_alarm_starts_the_limit_anew(speaker: Speaker) -> None:
    siren = sound.Siren(SOUNDS, speaker, limit_s=1.0)
    siren.ring()
    time.sleep(0.7)
    siren.ring()
    time.sleep(0.7)
    assert siren.ringing
    assert _until(lambda: not siren.ringing, 2.0)
    siren.close()


def test_an_alarm_does_not_wait_for_a_short_sound(speaker: Speaker) -> None:
    slow = {**SOUNDS, "beep": sound.Sound(Path("beep"), 30.0)}
    siren = sound.Siren(slow, speaker)
    siren.once("beep")
    assert _until(lambda: speaker.played == ["beep"])
    siren.ring()
    assert _until(lambda: "alarm" in speaker.played, 1.0)
    siren.close()


def test_the_siren_ends_by_itself_only_with_a_limit(speaker: Speaker) -> None:
    siren = sound.Siren(SOUNDS, speaker, limit_s=0.2)
    start = time.monotonic()
    siren.ring()
    assert _until(lambda: not siren.ringing) and 0.15 < time.monotonic() - start < 1.0
    siren.ring()
    assert siren.ringing
    siren.close()


def test_a_broken_speaker_is_said_once_and_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sound, "AGAIN_S", 0.02)
    broken, said = Speaker(works=False), []
    siren = sound.Siren(SOUNDS, broken, problem=lambda: said.append("no sound"))
    siren.ring()
    assert _until(lambda: len(broken.played) >= 4) and said == ["no sound"]
    broken.works = True
    count = len(broken.played)
    assert _until(lambda: len(broken.played) > count + 2) and siren.ringing
    siren.close()

    def explodes(_sound: sound.Sound, _stop: threading.Event) -> bool:
        raise RuntimeError("strange driver")

    def screen_is_gone() -> None:
        said.append("again")
        raise OSError("no terminal")

    siren = sound.Siren(SOUNDS, explodes, problem=screen_is_gone)
    siren.ring()
    assert _until(lambda: said == ["no sound", "again"]) and siren.ringing
    siren._play = broken  # the speaker is back: the thread must still be there
    count = len(broken.played)
    assert _until(lambda: len(broken.played) > count)
    siren.close()


def test_a_player_program_is_stopped_and_judged(tmp_path: Path) -> None:
    def command(code: str) -> list[str]:
        return [sys.executable, "-c", code]

    stop, long = threading.Event(), sound.Sound(tmp_path / "x.wav", 30.0)
    assert sound._program(command("pass"), long, stop)
    assert not sound._program(command("raise SystemExit(1)"), long, stop)
    assert not sound._program([str(tmp_path / "no-such-program")], long, stop)
    threading.Timer(0.3, stop.set).start()
    start = time.monotonic()
    assert sound._program(command("import time; time.sleep(30)"), long, stop)
    assert time.monotonic() - start < 5


def test_a_player_that_hangs_is_not_a_sound(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(sound, "HANGS_S", 0.2)
    command = [sys.executable, "-c", "import time; time.sleep(30)"]
    assert not sound._program(command, sound.Sound(tmp_path / "x.wav", 0.1), threading.Event())


@pytest.mark.skipif(sys.platform == "win32", reason="Windows plays with winsound")
def test_the_player_of_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[str]] = []
    monkeypatch.setattr(sound, "_program", lambda command, *_a: asked.append(command) or True)
    there = {"aplay": "/usr/bin/aplay", "pw-play": "/usr/bin/pw-play"}
    monkeypatch.setattr(sound.shutil, "which", there.get)
    for device in ("", "plughw:CARD=Headphones"):
        play = sound.player(device)
        assert play is not None and play(SOUNDS["beep"], threading.Event())
    assert asked == [
        ["/usr/bin/aplay", "-q"],
        ["/usr/bin/aplay", "-q", "-D", "plughw:CARD=Headphones"],
    ]
    del there["aplay"]
    play = sound.player()
    assert play is not None and play(SOUNDS["beep"], threading.Event())
    assert asked[-1] == ["/usr/bin/pw-play"]
    assert sound.player("plughw:0") is None  # only aplay knows this device
    there.clear()
    assert sound.player() is None


@pytest.mark.skipif(sys.platform != "win32", reason="winsound")
def test_the_player_of_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    import winsound

    asked: list[object] = []
    monkeypatch.setattr(winsound, "PlaySound", lambda what, how: asked.append((what, how)))
    play = sound.player()
    assert play is not None and play(SOUNDS["beep"], threading.Event())
    how = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
    assert asked == [("beep", how), (None, 0)]

    def fails(_what: object, _how: int) -> None:
        raise RuntimeError("Failed to play sound")

    monkeypatch.setattr(winsound, "PlaySound", fails)
    assert not play(SOUNDS["beep"], threading.Event())


# --- the memory -------------------------------------------------------------------------------


def _private(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    path.chmod(0o600)
    return path


def test_the_memory_survives_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "seen"
    first, second, foreign = _message(), _message("nothing"), alarm.seal(bytes(32), "alarm", 1)
    memory = rec.Memory(path, KEY)
    assert memory.came(first) and memory.came(second) and not memory.came(first)
    memory.shown(first, waits=True)
    memory.shown(second, waits=False)
    copy = path.read_bytes()  # what a crash leaves behind
    memory.close()
    cut = b"+" + _message().hex().encode()[:50]
    other = _private(tmp_path / "copy", copy + b"+" + foreign.hex().encode() + b"\n?\n\n" + cut)
    again = rec.Memory(other, KEY)
    assert again.open == [first] and not again.came(first) and not again.came(second)
    again.shown(first, waits=False)
    assert again.unreadable == 1  # of another key: kept, because it may be an alarm
    again.close()
    aside = tmp_path / "copy.unreadable"
    assert aside.read_bytes() == b"+" + foreign.hex().encode() + b"\n"
    last = rec.Memory(other, KEY)
    assert last.open == [] and len(last) == 2 and last.unreadable == 0
    last.close()


def test_a_repeated_message_never_waits_for_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else a stranger who repeats an old message could measure what the receiver writes."""
    memory = rec.Memory(tmp_path / "seen", KEY)
    known, free = _message(), threading.Event()
    memory.came(known)
    monkeypatch.setattr(os, "fsync", lambda _fd: free.wait(10))
    slow = threading.Thread(target=memory.came, args=(_message(),))
    slow.start()
    start = time.monotonic()
    assert not memory.came(known) and time.monotonic() - start < 1
    free.set()
    slow.join()
    memory.close()


def test_every_kind_leaves_the_same_line(tmp_path: Path) -> None:
    memory = rec.Memory(tmp_path / "seen", KEY)
    sizes, before = set(), 0
    for kind in alarm.KINDS:
        message = _message(kind)
        memory.came(message)
        for _ in range(2):  # when it came, and when it was shown
            size = (tmp_path / "seen").stat().st_size
            sizes.add(size - before)
            before = size
            memory.shown(message, waits=kind == "alarm")
        before = (tmp_path / "seen").stat().st_size
    memory.close()
    assert sizes == {2 * alarm.MESSAGE_BYTES + 2}


def test_the_memory_has_an_end_but_never_forgets_an_open_alarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rec, "SEEN_LIMIT", 5)
    memory = rec.Memory(tmp_path / "seen", KEY)
    unseen = _message()
    memory.came(unseen)
    for _ in range(40):
        message = _message("nothing")
        memory.came(message)
        memory.shown(message, waits=False)
    assert len(memory) == 5 and memory.open == [unseen]
    assert len((tmp_path / "seen").read_bytes().splitlines()) <= 4 * 5 + 2
    memory.close()


def test_a_full_disk_does_not_keep_the_alarm_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = rec.Memory(tmp_path / "seen", KEY)

    def full(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    message = _message()
    assert memory.came(message) and memory.open == [message] and not memory.saved
    monkeypatch.undo()
    later = _message("nothing")
    memory.came(later)  # now everything is written
    memory.close()
    again = rec.Memory(tmp_path / "seen", KEY)
    assert again.open == [message, later]
    again.close()


def test_two_receivers_never_share_a_memory(tmp_path: Path) -> None:
    memory = rec.Memory(tmp_path / "seen", KEY)
    with pytest.raises(alarm.AlarmError, match="another receiver"):
        rec.Memory(tmp_path / "seen", KEY)
    memory.close()
    rec.Memory(tmp_path / "seen", KEY).close()
    with pytest.raises((alarm.AlarmError, OSError)):
        rec.Memory(tmp_path / "missing" / "seen", KEY)


# --- the receiver -------------------------------------------------------------------------------


class Room:
    """A receiver with a desk, a siren that plays nothing, and a way to send to it."""

    def __init__(self, folder: Path, show_all: bool = False) -> None:
        self.speaker = Speaker()
        self.siren = sound.Siren(SOUNDS, self.speaker)
        self.say = rec.Words()
        desk = rec.Desk(self.siren, self.say, show_all)
        memory = rec.Memory(folder / "seen", KEY)
        self.server = rec.Receiver(("127.0.0.1", 0), KEY, desk, memory)
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        port = self.server.server_address[1]
        self.settings = alarm.Settings(
            KEY, KEY, ("127.0.0.1", port), "left", "none", folder / "q", folder / "l"
        )

    def send(self, message: bytes) -> bool:
        return alarm.deliver(self.settings, message)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.siren.close()
        self.say.close()


class Frozen(io.StringIO):
    """A terminal that somebody stopped with Ctrl+S."""

    def __init__(self) -> None:
        super().__init__()
        self.go_on = threading.Event()

    def write(self, text: str) -> int:
        self.go_on.wait(20)
        return super().write(text)


def test_a_frozen_terminal_keeps_neither_the_sound_nor_enter_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = Frozen()
    monkeypatch.setattr(sys, "stdout", frozen)
    room = Room(tmp_path)
    assert room.send(_message("test")) and room.send(_message())
    assert _until(lambda: room.siren.ringing) and frozen.getvalue() == ""
    assert _until(lambda: len(room.server._waiting) == 1)
    assert room.server.acknowledge(room.siren.stop) == 1 and not room.siren.ringing
    frozen.go_on.set()
    room.close()
    assert "TEST" in frozen.getvalue() and "ALARM" in frozen.getvalue()


def test_an_alarm_that_comes_while_enter_is_handled_still_sounds(tmp_path: Path) -> None:
    room = Room(tmp_path)
    assert room.send(_message()) and _until(lambda: len(room.server._waiting) == 1)
    second = _message()

    def quiet() -> None:  # the exact moment
        assert room.send(second)
        time.sleep(0.2)
        room.siren.stop()

    assert room.server.acknowledge(quiet) == 1
    assert _until(lambda: room.siren.ringing) and room.server._memory.open == [second]
    room.close()


def test_the_alarm_sounds_until_enter_and_only_the_alarm(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    room = Room(tmp_path)
    assert room.send(_message("nothing")) and room.send(_message("test"))
    assert _until(lambda: room.speaker.played == ["beep"]) and not room.siren.ringing
    room.siren.wait_quiet(2)
    assert room.send(_message("trouble"))
    assert _until(lambda: room.speaker.played == ["beep", "trouble"])
    assert room.server.acknowledge(room.siren.stop) == 0
    one = _message(ago=3600)
    assert room.send(one) and room.send(one)  # sent twice: one alarm
    assert _until(lambda: room.siren.ringing)
    assert room.send(_message())
    assert _until(lambda: len(room.server._waiting) == 2)
    assert room.server.acknowledge(room.siren.stop) == 2 and not room.siren.ringing
    room.siren.wait_quiet(2)
    count = len(room.speaker.played)
    assert room.send(one)  # even now it is known
    time.sleep(0.1)
    assert len(room.speaker.played) == count
    room.close()
    words = capsys.readouterr().out
    assert words.count("*** ALARM ***") == 2 and "(60 min late)" in words
    assert "NOTHING" not in words and "TEST" in words
    assert "The eye was gone too early after a match, or the alarm of the door" in words


def test_an_alarm_that_nobody_saw_sounds_again_after_a_restart(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    room = Room(tmp_path, show_all=True)
    message = _message()
    assert room.send(message) and room.send(_message("nothing"))
    assert _until(lambda: "NOTHING" in capsys.readouterr().out)
    room.close()
    again = Room(tmp_path, show_all=True)
    assert _until(lambda: again.siren.ringing)
    assert again.send(message)
    assert again.server.acknowledge(again.siren.stop) == 1
    again.close()
    assert capsys.readouterr().out.count("ALARM") == 1
    last = Room(tmp_path)
    assert last.send(message)  # recorded on the network and sent again: not a new alarm
    time.sleep(0.1)
    assert last.speaker.played == [] and capsys.readouterr().out == ""
    last.close()


def test_the_answer_comes_before_anything_is_shown() -> None:
    """Else the time of the answer, or of the end of the connection, would tell an alarm from
    "nothing"."""
    may_show, shown = threading.Event(), []

    def slow(kind: str, _when: int) -> None:
        may_show.wait(10)
        shown.append(kind)

    receiver = rec.Receiver(("127.0.0.1", 0), KEY, slow)
    threading.Thread(target=receiver.serve_forever, args=(0.01,), daemon=True).start()
    settings = alarm.Settings(
        KEY, KEY, ("127.0.0.1", receiver.server_address[1]), "left", "none", Path("q"), Path("l")
    )
    start = time.monotonic()
    assert alarm.deliver(settings, _message()) and alarm.deliver(settings, _message("nothing"))
    assert time.monotonic() - start < 3 and shown == []
    may_show.set()
    receiver.shutdown()
    receiver.server_close()
    assert shown == ["alarm", "nothing"]  # what was answered is still shown at the end


def test_nothing_is_handed_over_before_the_connection_is_closed(tmp_path: Path) -> None:
    order: list[str] = []

    class News(queue.SimpleQueue):  # type: ignore[type-arg]
        def put(self, item: object, *_a: object, **_kw: object) -> None:
            order.append("handed over")
            super().put(item)

    class Slow(rec.Receiver):
        def shutdown_request(self, request) -> None:  # type: ignore[no-untyped-def]
            super().shutdown_request(request)
            time.sleep(0.05)  # anything that was handed over too early would win now
            order.append("closed")

    receiver = Slow(("127.0.0.1", 0), KEY, lambda _kind, _when: None)
    receiver._news.put(None)  # its thread ends: it must not wait at the queue that goes away
    receiver._teller.join(5)
    receiver._news = News()
    threading.Thread(target=receiver.serve_forever, args=(0.01,), daemon=True).start()
    address = ("127.0.0.1", receiver.server_address[1])
    way = alarm.Settings(KEY, KEY, address, "left", "none", tmp_path / "q", tmp_path / "l")
    assert alarm.deliver(way, _message()) and _until(lambda: len(order) == 2)
    assert order == ["closed", "handed over"]
    receiver.shutdown()
    receiver.server_close()


def test_what_was_answered_is_shown_before_the_end(tmp_path: Path) -> None:
    room = Room(tmp_path, show_all=True)
    said: list[str] = []
    room.server._show._say = said.append  # type: ignore[attr-defined]
    for _ in range(5):
        assert room.send(_message("nothing"))
    assert _until(lambda: room.server._news.qsize() + len(said) >= 5)
    room.close()
    assert len(said) == 5


def test_a_broken_screen_does_not_end_the_next_alarm(tmp_path: Path) -> None:
    calls: list[str] = []

    def desk(kind: str, _when: int) -> bool:
        calls.append(kind)
        if len(calls) == 1:
            raise OSError("the terminal is gone")
        return kind == "alarm"

    room = Room(tmp_path)
    room.server._show = desk
    first = _message("trouble")
    assert room.send(first) and room.send(_message())
    assert _until(lambda: calls == ["trouble", "alarm"])
    room.close()
    memory = rec.Memory(tmp_path / "seen", KEY)
    assert first in memory.open and len(memory.open) == 2  # shown again after a restart
    memory.close()


# --- the program --------------------------------------------------------------------------------


def _key_file(folder: Path) -> Path:
    return _private(folder / "alarm.key", KEY.hex().encode())


@pytest.mark.parametrize(
    "extra",
    [["--minutes", "-1"], ["--minutes", "nan"], ["--sound", "missing.wav"], ["--port", "70000"]],
)
def test_a_mistake_is_said_at_the_start(tmp_path: Path, extra: list[str], capsys) -> None:  # type: ignore[no-untyped-def]
    base = ["--key-file", str(_key_file(tmp_path)), "--port", "0", *extra]
    try:
        assert rec.main(base) == 2
    except SystemExit as stop:
        assert stop.code == 2
    err = capsys.readouterr().err
    assert ("alarm_receiver: " in err or "error: --minutes" in err) and "Traceback" not in err


def test_a_port_that_is_taken_is_said_at_the_start(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = str(other.getsockname()[1])
        base = ["--key-file", str(_key_file(tmp_path)), "--port", port, "--no-sound"]
        assert rec.main(base) == 2
    assert "alarm_receiver: " in capsys.readouterr().err
    rec.Memory(tmp_path / "alarm.key.seen", KEY).close()  # nothing stays locked


def test_a_computer_without_a_player_is_refused(tmp_path: Path, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(sound, "player", lambda _device: None)
    assert rec.main(["--key-file", str(_key_file(tmp_path)), "--port", "0"]) == 2
    assert "--no-sound" in capsys.readouterr().err


def test_the_program_from_the_message_to_the_enter_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:  # type: ignore[no-untyped-def]
    speaker = Speaker()
    monkeypatch.setattr(sound, "player", lambda _device: speaker)
    made: list[rec.Receiver] = []
    real = rec.Receiver
    monkeypatch.setattr(rec, "Receiver", lambda *a: made.append(real(*a)) or made[-1])

    class Keyboard(io.StringIO):
        """Presses ENTER when the alarm sounds, and then Ctrl+C."""

        def __iter__(self):  # type: ignore[no-untyped-def]
            address = ("127.0.0.1", made[0].server_address[1])
            way = alarm.Settings(KEY, KEY, address, "left", "none", Path("q"), Path("l"))
            assert _until(lambda: speaker.played == ["beep"])
            yield "\n"
            assert alarm.deliver(way, _message())
            assert _until(lambda: speaker.played.count("alarm") > 0)
            yield "\n"
            raise KeyboardInterrupt

    limits: list[float] = []
    siren = sound.Siren
    monkeypatch.setattr(
        sound, "Siren", lambda *a, **kw: limits.append(kw["limit_s"]) or siren(*a, **kw)
    )
    monkeypatch.setattr(sys, "stdin", Keyboard())
    base = ["--key-file", str(_key_file(tmp_path)), "--port", "0", "--minutes", "5"]
    assert rec.main(base) == 0
    assert limits == [300]
    assert (tmp_path / "alarm.key.seen.sounds" / "alarm.wav").stat().st_size > 10_000  # not in /tmp
    words = capsys.readouterr().out
    order = ["short beep", "No alarm(s) stopped", "none yet", "*** ALARM ***", "1 alarm(s) stopped"]
    places = [words.index(part) for part in order]
    assert places == sorted(places)
    memory = rec.Memory(tmp_path / "alarm.key.seen", KEY)  # the default place, and free again
    assert memory.open == [] and len(memory) == 1
    memory.close()


def test_a_speaker_that_does_not_work_is_said(tmp_path: Path, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    speaker = Speaker(works=False)
    monkeypatch.setattr(sound, "player", lambda _device: speaker)

    class Keyboard(io.StringIO):
        def __iter__(self):  # type: ignore[no-untyped-def]
            assert _until(lambda: speaker.played)
            time.sleep(0.4)
            raise KeyboardInterrupt

    monkeypatch.setattr(sys, "stdin", Keyboard())
    assert rec.main(["--key-file", str(_key_file(tmp_path)), "--port", "0"]) == 0
    assert "NO SOUND" in capsys.readouterr().out


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_the_memory_is_private(tmp_path: Path) -> None:
    memory = rec.Memory(tmp_path / "seen", KEY)
    memory.came(_message())
    memory.close()
    assert (tmp_path / "seen").stat().st_mode & 0o777 == 0o600
    (tmp_path / "seen").chmod(0o644)
    with pytest.raises(alarm.AlarmError, match="private"):
        rec.Memory(tmp_path / "seen", KEY)


class Program:
    """The real program in its own process."""

    def __init__(self, folder: Path, keyboard: int = subprocess.PIPE) -> None:
        self._folder = folder
        self.process = subprocess.Popen(  # noqa: S603 - our own program
            [
                *(sys.executable, "-u", str(FOLDER / "alarm_receiver.py"), "--no-sound"),
                *("--port", "0", "--key-file", str(_key_file(folder))),
            ],
            stdin=keyboard,
            stdout=subprocess.PIPE,
            encoding="utf-8",
        )

    def read_until(self, word: str) -> str:
        text = ""
        while word not in text:
            line = self.process.stdout.readline()  # type: ignore[union-attr]
            assert line, f"the receiver has ended: {text}"
            text += line
        return text

    def way(self, text: str) -> alarm.Settings:
        port = int(text.split(" on port ")[1].split(".")[0])
        q, log = self._folder / "q", self._folder / "l"
        return alarm.Settings(KEY, KEY, ("127.0.0.1", port), "left", "none", q, log)

    def __enter__(self) -> Program:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.process.kill()
        self.process.communicate()


def test_a_killed_receiver_keeps_what_it_answered(tmp_path: Path) -> None:
    with Program(tmp_path) as program:
        text = program.read_until("Ctrl+C")
        assert "ALARM" not in text and alarm.deliver(program.way(text), _message())
    with Program(tmp_path) as program:  # an alarm may come before the first words
        text = program.read_until("Ctrl+C")
        assert alarm.deliver(program.way(text), _message("test"))
        text += program.read_until("TEST")
    assert text.count("*** ALARM ***") == 1


def test_a_strange_key_does_not_end_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Half an Arabic letter, left over after Backspace in an SSH terminal."""
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8:strict")
    with Program(tmp_path) as program:
        program.read_until("Ctrl+C")
        program.process.stdin.buffer.write(b"\xd8\n")  # type: ignore[union-attr]
        program.process.stdin.buffer.flush()  # type: ignore[union-attr]
        assert "No alarm(s) stopped" in program.read_until("stopped")


def test_it_goes_on_without_a_keyboard(tmp_path: Path) -> None:
    with Program(tmp_path, keyboard=subprocess.DEVNULL) as program:
        text = program.read_until("No keyboard")
        time.sleep(0.3)
        assert alarm.deliver(program.way(text), _message()) and program.process.poll() is None
        program.read_until("ALARM")
