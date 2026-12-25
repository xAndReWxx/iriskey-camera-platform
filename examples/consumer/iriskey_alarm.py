"""The silent alarm of a door program (Sprint 18, ``docs/which-eye-proposal.md``).

It is used by ``iriskey_screen.py --alarm settings.json`` and, like it, **imports nothing from
IrisKey** (standard library only).

**What must stay secret:** that an alarm was sent, and what raises it. So everything here is the
same for both answers "alarm" and "nothing":

- the screen shows its answer first; ``AlarmSender.report`` only puts it into a queue;
- **one message after every attempt**, 60 bytes, after the same delay. Without the key nobody can
  tell the kinds apart, on the network or in the queue file;
- when the receiver does not answer, both kinds wait in the same queue (a private file, so they
  survive a restart) and are sent again in the same rhythm;
- the log is private (0600) and says only how many messages wait, never which kind.

The receiver answers with a code that only the owner of the key can make. A message leaves the
queue only after that, so a false receiver cannot make an alarm disappear.

**Settings** (JSON, private, never in a repository; file names are relative to this file)::

    {"eye_key_file": "eye.key",          a copy from the Pi: reads the hidden code
     "alarm_key_file": "alarm.key",      shared with the receiver ("make-key" makes one)
     "receiver": "192.0.2.10:8765",
     "alarm_eye": "left",                right, left or none
     "alarm_look": "right",              looking there after the match: right, left or none
     "queue_file": "alarm.queue",
     "log_file": "alarm.log"}

    python examples/consumer/iriskey_alarm.py make-key alarm.key
    python examples/consumer/iriskey_alarm.py test settings.json     # does the receiver answer?

A message is not encrypted in the usual sense: it is a keyed code (HMAC-SHA256) for one of four
known words, which hides the word just as well. It protects against a listener, not against
somebody who has this computer or its keys.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import socket
import stat
import struct
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

RIGHT, LEFT, NONE = "right", "left", "none"
WORDS = (NONE, RIGHT, LEFT)
NOTHING, ALARM, TROUBLE, TEST = "nothing", "alarm", "trouble", "test"
KINDS = (NOTHING, ALARM, TROUBLE, TEST)
MAGIC = b"IKA1"
MESSAGE_BYTES = 60  # magic 4, random 16, time 8, code 32
ANSWER_BYTES = 32
KEY_BYTES = 32
DELAY_S = 2.0  # after the answer on the screen, for every message
RETRY_S = 5.0
NETWORK_S = 5.0  # longest wait for the receiver
MAX_FILE = 64 * 1024
SETTINGS = {
    "eye_key_file",
    "alarm_key_file",
    "receiver",
    "alarm_eye",
    "alarm_look",
    "queue_file",
    "log_file",
}


class AlarmError(ValueError):
    """The settings or a key cannot be used. Shown to the operator at the start, never later."""


# --- private files ------------------------------------------------------------------------------


def _open_private(path: Path, flags: int) -> int:
    """A regular file of this user with mode 0600 (POSIX); a new one is made like that."""
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    info = os.fstat(fd)
    private = os.name != "posix" or (
        info.st_uid == os.getuid() and not stat.S_IMODE(info.st_mode) & 0o077
    )
    if not stat.S_ISREG(info.st_mode) or not private:
        os.close(fd)
        raise AlarmError(f"{path.name} must be a private file of this user (mode 0600)")
    return fd


def _read_private(path: Path) -> bytes:
    try:
        with os.fdopen(_open_private(path, os.O_RDONLY), "rb") as stream:
            data = stream.read(MAX_FILE + 1)
    except OSError as exc:
        raise AlarmError(f"cannot read {path.name} ({type(exc).__name__})") from None
    if len(data) > MAX_FILE:
        raise AlarmError(f"{path.name} is too large")
    return data


def load_key(path: Path) -> bytes:
    try:
        key = bytes.fromhex(_read_private(path).decode("ascii").strip())
    except ValueError as exc:
        if isinstance(exc, AlarmError):
            raise
        raise AlarmError(f"{path.name} is not a key file") from None
    if len(key) < KEY_BYTES:
        raise AlarmError(f"{path.name} is too short for a key")
    return key


def make_key(path: Path) -> None:
    fd = _open_private(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        stream.write(secrets.token_hex(KEY_BYTES) + "\n")


@dataclass(frozen=True)
class Settings:
    eye_key: bytes
    alarm_key: bytes
    receiver: tuple[str, int]
    alarm_eye: str
    alarm_look: str
    queue_file: Path
    log_file: Path

    def __repr__(self) -> str:
        return "Settings()"  # what raises the alarm is private


def load_settings(path: Path) -> Settings:
    try:
        data = json.loads(_read_private(path))
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, AlarmError):
            raise
        raise AlarmError("the alarm settings are not valid JSON") from None
    if not isinstance(data, dict) or set(data) != SETTINGS:
        raise AlarmError(f"the alarm settings need exactly these names: {sorted(SETTINGS)}")
    if not all(isinstance(value, str) and value for value in data.values()):
        raise AlarmError("every alarm setting is a text")
    if data["alarm_eye"] not in WORDS or data["alarm_look"] not in WORDS:
        raise AlarmError(f"alarm_eye and alarm_look must be one of {WORDS}")
    if data["alarm_eye"] == data["alarm_look"] == NONE:
        raise AlarmError("nothing would ever raise the alarm")
    host, _, port = data["receiver"].rpartition(":")
    if not host or not port.isdecimal() or not 0 < int(port) < 65536:
        raise AlarmError("receiver must be <address>:<port>")
    folder = path.resolve().parent
    return Settings(
        load_key(folder / data["eye_key_file"]),
        load_key(folder / data["alarm_key_file"]),
        (host.strip("[]"), int(port)),
        data["alarm_eye"],
        data["alarm_look"],
        folder / data["queue_file"],
        folder / data["log_file"],
    )


# --- what the platform saw ----------------------------------------------------------------------


def read_eye(key: bytes, record: Mapping[str, object]) -> tuple[str, str] | None:
    """(eye, look) from the hidden code of a ``verify_result``, or None: another key, or no code.
    Always tries every value, so the time says nothing."""
    payload = record.get("payload")
    payload = payload if isinstance(payload, Mapping) else {}
    code = str(payload.get("eye"))
    names = (str(record.get("event_id")), str(payload.get("attempt_id")))
    found = None
    for eye in WORDS:
        for look in WORDS:
            text = "\0".join(("iriskey.eye/v1", *names, f"{eye:<5}/{look:<5}"))
            wanted = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
            if hmac.compare_digest(wanted.encode(), code.encode("utf-8", "replace")):
                found = (eye, look)
    return found


def judge(settings: Settings, record: Mapping[str, object] | None, matched: bool) -> str:
    """Which message follows this attempt? ``matched``: the screen showed MATCH."""
    seen = read_eye(settings.eye_key, record or {})
    if not matched:
        return NOTHING
    if seen is None or seen[0] == NONE:
        return TROUBLE  # wrong eye.key, or the matched code was saved without an eye
    eye, look = seen
    raised = (eye == settings.alarm_eye, look != NONE and look == settings.alarm_look)
    return ALARM if any(raised) else NOTHING


# --- messages -----------------------------------------------------------------------------------


def _code(key: bytes, head: bytes, kind: str) -> bytes:
    return hmac.new(key, b"iriskey.alarm/v1\0" + head + f"{kind:<8}".encode(), "sha256").digest()


def seal(key: bytes, kind: str, now: float) -> bytes:
    if kind not in KINDS:
        raise ValueError("unknown kind of message")
    head = MAGIC + secrets.token_bytes(16) + struct.pack(">Q", int(now))
    return head + _code(key, head, kind)


def open_message(key: bytes, message: bytes) -> tuple[str, int] | None:
    """(kind, time of the attempt), or None: not made with this key."""
    if len(message) != MESSAGE_BYTES or not message.startswith(MAGIC):
        return None
    head, code = message[:-32], message[-32:]
    kinds = [kind for kind in KINDS if hmac.compare_digest(_code(key, head, kind), code)]
    return (kinds[0], struct.unpack(">Q", head[-8:])[0]) if kinds else None


def answer_to(key: bytes, message: bytes) -> bytes:
    """What the real receiver sends back when it has the message."""
    return hmac.new(key, b"iriskey.alarm-answer/v1\0" + message, "sha256").digest()


def receive_exactly(connection: socket.socket, size: int, until: float) -> bytes:
    """``size`` bytes, or fewer: the other side stopped, or ``until`` (monotonic) is over."""
    data = b""
    while len(data) < size:
        left = until - time.monotonic()
        if left <= 0:
            break
        connection.settimeout(left)
        try:
            part = connection.recv(size - len(data))
        except TimeoutError:
            break
        if not part:
            break
        data += part
    return data


def deliver(settings: Settings, message: bytes) -> bool:
    """One connection for one message. True: the real receiver has it."""
    until = time.monotonic() + NETWORK_S
    try:
        with socket.create_connection(settings.receiver, timeout=NETWORK_S) as connection:
            connection.sendall(message)
            answer = receive_exactly(connection, ANSWER_BYTES, until)
    except OSError:
        return False
    return hmac.compare_digest(answer, answer_to(settings.alarm_key, message))


# --- the queue ----------------------------------------------------------------------------------


class Queue:
    """Sealed messages, oldest first. The file is a copy for a restart, one line of the same
    length for each message; what is in memory counts."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.saved = True
        self.damaged = 0  # lines that were cut off or changed
        self._items: deque[bytes] = deque()
        if path.exists() or path.is_symlink():
            with os.fdopen(_open_private(path, os.O_RDONLY), "rb") as stream:
                lines = [line for line in stream.read().splitlines() if line]
            for line in lines:
                with contextlib.suppress(ValueError):
                    item = bytes.fromhex(line.decode("ascii", "replace"))
                    if len(item) == MESSAGE_BYTES:
                        self._items.append(item)
            self.damaged = len(lines) - len(self._items)
        else:
            os.close(_open_private(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL))

    def __len__(self) -> int:
        return len(self._items)

    @property
    def first(self) -> bytes:
        return self._items[0]

    def add(self, message: bytes) -> None:
        self._items.append(message)
        self._save()

    def drop_first(self) -> None:
        self._items.popleft()
        self._save()

    def _save(self) -> None:
        """Written new and exchanged, so a crash leaves the old or the new queue."""
        new = self._path.with_name(self._path.name + ".new")
        try:
            new.unlink(missing_ok=True)
            fd = _open_private(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            with os.fdopen(fd, "wb") as stream:
                stream.write(b"".join(item.hex().encode() + b"\n" for item in self._items))
                stream.flush()
                os.fsync(stream.fileno())
            new.replace(self._path)
            self.saved = True
        except OSError:  # a full disk: the message is still in memory and is sent
            self.saved = False


class AlarmSender:
    """Sends one message after every attempt, on its own thread. ``report`` never blocks, never
    raises, and is the same for every answer."""

    def __init__(
        self,
        settings: Settings,
        *,
        delay_s: float = DELAY_S,
        retry_s: float = RETRY_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._delay, self._retry, self._clock = delay_s, retry_s, clock
        self._queue = Queue(settings.queue_file)
        self._log_state = ""
        damaged = f", {self._queue.damaged} damaged" if self._queue.damaged else ""
        self._log(f"started, {len(self._queue)} waiting{damaged}")
        # (event, matched, time of the attempt, when its message is due)
        self._reports: deque[tuple[Mapping[str, object] | None, bool, float, float]] = deque()
        self._next = clock() if len(self._queue) else float("inf")
        self._stopping = False
        self._wake = threading.Condition()
        self._thread = threading.Thread(target=self._run, name="messages", daemon=True)
        self._thread.start()

    def report(self, record: Mapping[str, object] | None, matched: bool) -> None:
        """Call it after every attempt, when its answer is on the screen."""
        with self._wake:
            self._reports.append((record, matched, time.time(), self._clock() + self._delay))
            self._wake.notify()

    @property
    def waiting(self) -> int:
        with self._wake:
            return len(self._queue) + len(self._reports)

    def close(self) -> None:
        """Send what is due once more, then stop. What is left stays in the queue file."""
        with self._wake:
            self._stopping = True
            self._wake.notify()
        self._thread.join(self._delay + 2 * NETWORK_S)

    def _run(self) -> None:
        while True:
            with self._wake:
                while not self._reports and self._clock() < self._next:
                    if self._stopping and not len(self._queue):
                        return
                    left = self._next - self._clock()
                    self._wake.wait(None if left == float("inf") else max(0.0, left))
                stopping = self._stopping
                while self._reports:  # also one that came while the last ones were sent
                    record, matched, when, due_at = self._reports[0]
                    self._queue.add(self._message(record, matched, when))
                    self._reports.popleft()
                    self._next = min(self._next, due_at)
                due = len(self._queue) > 0 and self._clock() >= self._next
            if not due:
                continue
            sent = self._send()
            with self._wake:
                self._next = float("inf") if sent else self._clock() + self._retry
            if stopping:
                return

    def _message(self, record: Mapping[str, object] | None, matched: bool, when: float) -> bytes:
        try:
            kind = judge(self._settings, record, matched)
        except Exception:  # noqa: BLE001 - a strange event must not end the alarm for ever
            kind = TROUBLE
        return seal(self._settings.alarm_key, kind, when)

    def _send(self) -> bool:
        """Everything that waits, oldest first; stops at the first one that is not taken."""
        while True:
            with self._wake:
                if not len(self._queue):
                    self._log("receiver reached, 0 waiting")
                    return True
                message = self._queue.first
            if not deliver(self._settings, message):
                self._log(f"receiver not reached, {len(self._queue)} waiting")
                return False
            with self._wake:
                self._queue.drop_first()

    def _log(self, text: str) -> None:
        """Changes only. Never which kind of message it is."""
        text += "" if self._queue.saved else " (the queue file cannot be written)"
        if text == self._log_state:
            return
        self._log_state = text
        with contextlib.suppress(OSError, AlarmError):
            fd = _open_private(self._settings.log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
            with os.fdopen(fd, "a", encoding="utf-8") as stream:
                stream.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("make-key", help="a new key for this door and its receiver").add_argument(
        "file", type=Path
    )
    sub.add_parser("test", help="send a test message").add_argument("settings", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "make-key":
            make_key(args.file)
            print("Key made. Give a copy only to the receiver.")
            return 0
        settings = load_settings(args.settings)
    except (AlarmError, OSError) as exc:
        name = exc if isinstance(exc, AlarmError) else type(exc).__name__
        print(f"iriskey_alarm: {name}", file=sys.stderr)
        return 2
    if deliver(settings, seal(settings.alarm_key, TEST, time.time())):
        print("The receiver answered.")
        return 0
    print("No answer from the receiver.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
