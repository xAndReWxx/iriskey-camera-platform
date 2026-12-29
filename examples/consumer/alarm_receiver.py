"""The receiver of the silent alarm: it makes the noise that the door must not make (Sprint 18).

    python examples/consumer/alarm_receiver.py --key-file alarm.key

Run it on a computer **in another room**, where the person is who should help. A sound beside the
camera would also warn the person who forces somebody. It runs on Windows, on Linux and on the
Raspberry Pi. It calls nobody and sends nothing on (S18-T5 is not built).

What comes from ``iriskey_alarm.py`` after every attempt:

- ALARM: the siren, **until somebody presses ENTER** (or for ``--minutes``);
- TROUBLE: a short low sound. The alarm of the door does not work as it should, for example because
  of a wrong key; or after a match nobody could see the eye any more, for example because the person
  went away too early, was pulled away, or something covers the camera: have a look;
- TEST: a short beep;
- "nothing": no sound and no word (``--show-all`` shows it, to see that a message comes every time).

**No alarm is lost or counted twice.** Each message is written to a private file (``--memory``)
before it is answered, and is crossed out there when it was shown; an alarm only when somebody
pressed ENTER. After a restart, an alarm that nobody saw sounds again, and a message that comes
twice is still known. Everything before the answer is the same for all kinds, so the time of the
answer says nothing on the network.

Standard library only. A computer that sleeps, or whose sound is off, cannot warn anybody: listen to
the beep at the start.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import queue
import socketserver
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from pathlib import Path

import alarm_sound
from iriskey_alarm import (
    ALARM,
    MESSAGE_BYTES,
    NETWORK_S,
    NOTHING,
    TEST,
    TROUBLE,
    AlarmError,
    _hold,
    _open_private,
    _sync_folder,
    answer_to,
    load_key,
    open_message,
    receive_exactly,
)

MAX_CONNECTIONS = 16
SEEN_LIMIT = 10_000  # messages that are remembered: a year with 27 attempts a day
LATE_S = 60.0
CAME, DONE = b"+", b"-"

Show = Callable[[str, int], object]  # kind, time of the attempt; True: open until acknowledge()


class Memory:
    """The messages that came, oldest first, and which of them nobody has seen yet. One short line
    is added for each change, the same for every kind. Without a ``path`` only in memory."""

    def __init__(self, path: Path | None = None, key: bytes = b"") -> None:
        self._path = path
        self._seen: OrderedDict[bytes, bool] = OrderedDict()  # True: open
        self._lines = 0
        self._writing = threading.Lock()  # one change of the file at a time
        self._lock = threading.Lock()  # for ``_seen``; never held during a write
        self._held = -1
        self.saved = True
        self.unreadable = 0  # open messages of another key
        if path is None:
            return
        try:
            self._held = _hold(path.with_name(path.name + ".lock"))
        except AlarmError as exc:
            if "already uses" in str(exc):
                raise AlarmError("another receiver already uses this memory file") from None
            raise
        try:
            self._load(path, key)
            self._rewrite(self._seen)
            if not self.saved:
                raise AlarmError(f"cannot write {path.name}")
        except BaseException:
            self.close()
            raise

    def _load(self, path: Path, key: bytes) -> None:
        try:
            stream = os.fdopen(_open_private(path, os.O_RDONLY), "rb")
        except FileNotFoundError:
            return
        strange: OrderedDict[bytes, bytes] = OrderedDict()
        with stream:
            for line in stream:
                try:
                    message = bytes.fromhex(line[1:].decode("ascii").strip())
                except ValueError:
                    continue
                if line[:1] not in (CAME, DONE) or len(message) != MESSAGE_BYTES:
                    continue  # the end of a line that a crash cut off: it was never answered
                if open_message(key, message) is None:
                    strange[message] = line[:1]
                else:
                    self._seen[message] = line[:1] == CAME
        if strange:  # kept, because one of them may be an alarm made with an older key
            self.unreadable = sum(mark == CAME for mark in strange.values())
            aside = path.with_name(path.name + ".unreadable")
            fd = _open_private(aside, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
            with os.fdopen(fd, "ab") as out:
                out.write(b"".join(_line(mark, m) for m, mark in strange.items()))
                out.flush()
                os.fsync(out.fileno())

    def __len__(self) -> int:
        with self._lock:
            return len(self._seen)

    @property
    def open(self) -> list[bytes]:
        with self._lock:
            return [message for message, waits in self._seen.items() if waits]

    def came(self, message: bytes) -> bool:
        """True: it is new. When this returns, it is on the disk. A message that comes again never
        waits for the disk: else a stranger could measure what the receiver writes."""
        if self._knows(message):
            return False
        with self._writing:
            if self._knows(message):  # it came twice at the same moment
                return False
            self._change(message, waits=True)
            return True

    def shown(self, message: bytes, waits: bool) -> None:
        """Somebody could see it. One line for every kind, also when it stays open."""
        with self._writing:
            self._change(message, waits)

    def _knows(self, message: bytes) -> bool:
        with self._lock:
            return message in self._seen

    def _change(self, message: bytes, waits: bool) -> None:
        with self._lock:
            after = self._seen.copy()
        after[message] = waits
        while len(after) > SEEN_LIMIT:
            old = next((m for m, still_open in after.items() if not still_open), None)
            if old is None:
                break  # all are open: never forget one of those
            del after[old]
        self._add(_line(CAME if waits else DONE, message), after)
        with self._lock:
            self._seen = after

    def _add(self, line: bytes, after: Mapping[bytes, bool]) -> None:
        if self._path is None:
            return
        if not self.saved or self._lines > 4 * SEEN_LIMIT:
            self._rewrite(after)  # everything, also what could not be written before
            return
        try:
            fd = _open_private(self._path, os.O_WRONLY | os.O_APPEND)
            with os.fdopen(fd, "ab") as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
            self._lines += 1
        except (OSError, AlarmError):  # a full disk: it is still in memory, and the alarm sounds
            self.saved = False

    def _rewrite(self, messages: Mapping[bytes, bool]) -> None:
        """Written new and exchanged, so a crash leaves the old or the new file."""
        if self._path is None:
            return
        new = self._path.with_name(self._path.name + ".new")
        try:
            new.unlink(missing_ok=True)
            fd = _open_private(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            with os.fdopen(fd, "wb") as stream:
                for message, waits in messages.items():
                    stream.write(_line(CAME if waits else DONE, message))
                stream.flush()
                os.fsync(stream.fileno())
            new.replace(self._path)
            _sync_folder(self._path.parent)
            self._lines = len(messages)
            self.saved = True
        except (OSError, AlarmError):
            self.saved = False

    def close(self) -> None:
        with self._writing:
            if self._held >= 0:
                if not self.saved:
                    self._rewrite(self._seen)
                os.close(self._held)
                self._held = -1


def _line(mark: bytes, message: bytes) -> bytes:
    return mark + message.hex().encode() + b"\n"


class Receiver(socketserver.ThreadingTCPServer):
    allow_reuse_address = sys.platform != "win32"  # on Windows it would let two programs listen
    daemon_threads = True

    def __init__(
        self, address: tuple[str, int], key: bytes, show: Show, memory: Memory | None = None
    ) -> None:
        """``show``: called once for every new message, on its own thread, after the answer. When it
        returns True, the message stays open until ``acknowledge``."""
        self._key, self._show = key, show
        self._memory = memory if memory is not None else Memory()
        self._lock = threading.Lock()
        self._places = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.refused = 0
        self.last_contact: float | None = None  # when the last real message came
        self._new = threading.local()  # what the connection of this thread brought
        self._desk = threading.Lock()  # one message or one ENTER at a time; never held for long
        self._waiting: list[bytes] = []  # shown, and nobody pressed ENTER yet
        self._news: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        for message in self._memory.open:  # nobody saw them before the restart
            self._news.put(message)
        self._teller = threading.Thread(target=self._tell, name="show", daemon=True)
        super().__init__(address, _Connection)  # calls server_close() when the port is taken
        self._teller.start()

    def process_request(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        if not self._places.acquire(blocking=False):  # a flood must not take all the memory
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except RuntimeError:  # no new thread could be started
            self._places.release()
            raise

    def process_request_thread(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        self._new.message = None
        try:
            super().process_request_thread(request, client_address)
        finally:  # answered and closed: only now the program does something that others could time
            self._places.release()
            if self._new.message is not None:
                self._news.put(self._new.message)

    def handle_error(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        with self._lock:
            self.refused += 1

    def take(self, message: bytes) -> bytes | None:
        """The answer to a real message, after it was stored; None: not made with our key. The same
        work for every kind. It is shown when the connection is closed."""
        found = open_message(self._key, message)
        with self._lock:
            if found is None:
                self.refused += 1
                return None
            self.last_contact = time.time()
        if self._memory.came(message):
            self._new.message = message
        return answer_to(self._key, message)

    def acknowledge(self, quiet: Callable[[], None] = lambda: None) -> int:
        """Somebody saw the open alarms. ``quiet`` stops the sound. Returns how many there were."""
        with self._desk:
            quiet()
            seen, self._waiting = self._waiting, []
            for message in seen:
                self._memory.shown(message, waits=False)
            return len(seen)

    def server_close(self) -> None:
        """What was answered is shown before this returns."""
        super().server_close()
        self._news.put(None)
        if self._teller.ident is not None:  # it was started
            self._teller.join(NETWORK_S)
        self._memory.close()

    def _tell(self) -> None:
        while (message := self._news.get()) is not None:
            found = open_message(self._key, message)
            if found is None:
                continue
            with self._desk:
                try:
                    waits = self._show(*found) is True
                except Exception:  # noqa: BLE001 - a broken screen must not end the next alarm
                    waits = True  # not crossed out: it is shown again after a restart
                if waits:
                    self._waiting.append(message)
                self._memory.shown(message, waits)


class _Connection(socketserver.BaseRequestHandler):
    server: Receiver

    def handle(self) -> None:
        until = time.monotonic() + NETWORK_S
        answer = self.server.take(receive_exactly(self.request, MESSAGE_BYTES, until))
        if answer is not None:
            self.request.sendall(answer)


class Words:
    """Prints on its own thread. A frozen terminal (Ctrl+S, or marked text in a Windows console)
    must not keep back the next sound or the ENTER key."""

    def __init__(self) -> None:
        self._lines: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._print, name="words", daemon=True)
        self._thread.start()

    def __call__(self, text: str) -> None:
        self._lines.put(text)

    def close(self, seconds: float = 1.0) -> None:
        self._lines.put(None)
        self._thread.join(seconds)

    def _print(self) -> None:
        while (text := self._lines.get()) is not None:
            with contextlib.suppress(OSError, ValueError):  # the terminal is gone
                print(text, flush=True)


class Desk:
    """What the person at the receiver sees and hears."""

    def __init__(
        self, siren: alarm_sound.Siren | None, say: Callable[[str], None], show_all: bool = False
    ) -> None:
        self._siren, self._say, self._show_all = siren, say, show_all

    def __call__(self, kind: str, when: int) -> bool:
        if self._siren is not None and kind == ALARM:
            self._siren.ring()
        elif self._siren is not None and kind in (TROUBLE, TEST):
            self._siren.once(alarm_sound.TROUBLE if kind == TROUBLE else alarm_sound.BEEP)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
        late = time.time() - when
        after = f"  ({late / 60:.0f} min late)" if late > LATE_S else ""
        if kind == ALARM:
            self._say(f"\n*** ALARM ***  {stamp}{after}\nPress ENTER when you have seen it.")
        elif kind != NOTHING or self._show_all:
            why = f"  {WHY_TROUBLE}" if kind == TROUBLE else ""
            self._say(f"{kind.upper()}  {stamp}{after}{why}")
        return kind == ALARM


WHY_TROUBLE = (
    "The eye was gone too early after a match, or the alarm of the door does not work. Have a look."
)
NO_SOUND = "\a*** NO SOUND *** The sound output does not work. Watch this screen."


def _serve(receiver: Receiver, siren: alarm_sound.Siren | None, say: Callable[[str], None]) -> None:
    """ENTER acknowledges, until Ctrl+C."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(errors="replace")  # a strange key must not end the program
    for _text in sys.stdin:
        count = receiver.acknowledge(siren.stop if siren is not None else lambda: None)
        last = receiver.last_contact
        at = "none yet" if last is None else time.strftime("%H:%M:%S", time.localtime(last))
        say(f"{count or 'No'} alarm(s) stopped. Last message from the door: {at}.")
    say("No keyboard: an alarm stays open until the next start.")
    while True:
        time.sleep(0.5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1", help="the address to listen on")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--memory", type=Path, help="private file (default: <key file>.seen)")
    parser.add_argument("--show-all", action="store_true", help="also show 'nothing'")
    parser.add_argument("--no-sound", action="store_true", help="only words")
    parser.add_argument("--sound", type=Path, help="a WAV file instead of the siren")
    parser.add_argument("--device", default="", help="sound output, a name from 'aplay -L' (Linux)")
    parser.add_argument(
        "--minutes", type=float, default=0.0, help="the siren ends by itself (default: never)"
    )
    args = parser.parse_args(argv)
    if not 0 <= args.minutes <= 1440:
        parser.error("--minutes must be 0..1440")
    memory_file = args.memory or args.key_file.with_name(args.key_file.name + ".seen")
    with contextlib.ExitStack() as closing:  # closed in the opposite order
        say = Words()
        closing.callback(say.close)
        siren = None
        try:
            key = load_key(args.key_file)
            memory = Memory(memory_file, key)
            closing.callback(memory.close)
            if not args.no_sound:
                # Not in the folder for temporary files: the Raspberry Pi empties that one after
                # 10 days, and the siren would be silent when it is needed.
                sounds = alarm_sound.make_sounds(
                    memory_file.with_name(memory_file.name + ".sounds"), args.sound
                )
                play = alarm_sound.player(args.device)
                if play is None:
                    raise AlarmError("no way to play a sound was found (see --no-sound)")
                siren = alarm_sound.Siren(
                    sounds, play, limit_s=60 * args.minutes, problem=lambda: say(NO_SOUND)
                )
                closing.callback(siren.close)
            desk = Desk(siren, say, args.show_all)
            receiver = Receiver((args.host, args.port), key, desk, memory)
        except (AlarmError, ValueError, OSError, OverflowError) as exc:
            print(f"alarm_receiver: {exc}", file=sys.stderr)
            return 2
        closing.enter_context(receiver)
        threading.Thread(target=receiver.serve_forever, args=(0.1,), daemon=True).start()
        closing.callback(receiver.shutdown)
        port = receiver.server_address[1]
        say(f"Alarm receiver on port {port}. ENTER: stop an alarm. Ctrl+C: end.")
        if memory.unreadable:
            say(
                f"{memory.unreadable} message(s) that nobody has seen were made with another key. "
                f"They are kept in {memory_file.name}.unreadable."
            )
        if siren is not None:
            siren.once(alarm_sound.BEEP)
            say("You should hear one short beep now. If not: check the volume.")
        try:
            _serve(receiver, siren, say)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
