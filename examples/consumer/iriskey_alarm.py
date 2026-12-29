"""The silent alarm of a door program (Sprint 18, ``docs/which-eye-proposal.md``).

It is used by ``iriskey_screen.py --alarm settings.json`` and, like it, **imports nothing from
IrisKey** (standard library only).

**What must stay secret:** that an alarm was sent, and what raises it. So everything here is the
same for both answers "alarm" and "nothing":

- the screen shows its answer first; ``AlarmSender.report`` only puts it into a queue;
- **one message after every attempt**, 60 bytes, after the same delay. Without the key nobody can
  tell the kinds apart, on the network or in the queue file;
- when the receiver does not answer, both kinds wait in the same queue and are sent again in the
  same rhythm. The queue is a private file, written at once and not only when the network is
  free, so what waits survives a restart;
- the log is private (0600) and says only how many messages wait, never which kind.

The receiver answers with a code that only the owner of the key can make. A message leaves the
queue only after that, so a false receiver cannot make an alarm disappear. Lines of the queue file
that the present key cannot read (the key was changed, the file is damaged) would block it for
ever: they are moved to ``<queue_file>.unreadable``, and the receiver gets "trouble".

**Settings** (JSON, private, never in a repository; file names are relative to this file)::

    {"eye_key_file": "eye.key",          a copy from the Pi: reads the hidden code
     "alarm_key_file": "alarm.key",      shared with the receiver ("make-key" makes one)
     "receiver": "192.0.2.10:8765",
     "alarm_eye": "left",                right, left or none
     "alarm_look": "right, up",          looking there after the match: right, left, up (one or more
                                         of them, with commas) or none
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
import queue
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

RIGHT, LEFT, UP, BLIND, NONE = "right", "left", "up", "blind", "none"
WORDS = (NONE, RIGHT, LEFT)  # which eye it was
LOOKS = (*WORDS, UP, BLIND)  # where it looked; blind: the eye was not seen long enough to say it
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
    alarm_look: frozenset[str]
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
    looks = frozenset(word.strip() for word in data["alarm_look"].split(","))
    if data["alarm_eye"] not in WORDS:
        raise AlarmError(f"alarm_eye must be one of {WORDS}")
    if not looks <= {*LOOKS} - {BLIND} or (NONE in looks and len(looks) > 1):
        raise AlarmError(f"alarm_look must be one of {(*WORDS, UP)}, or some of them with commas")
    if data["alarm_eye"] == NONE and looks == {NONE}:
        raise AlarmError("nothing would ever raise the alarm")
    host, _, port = data["receiver"].rpartition(":")
    host = host.strip("[]")
    try:
        usable = bool(host.encode("idna")) and port.isdecimal() and 0 < int(port) < 65536
    except UnicodeError:  # a part of the name is empty or too long
        usable = False
    if not usable:
        raise AlarmError("receiver must be <address>:<port>")
    folder = path.resolve().parent
    return Settings(
        load_key(folder / data["eye_key_file"]),
        load_key(folder / data["alarm_key_file"]),
        (host, int(port)),
        data["alarm_eye"],
        looks,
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
        for look in LOOKS:
            text = "\0".join(("iriskey.eye/v2", *names, f"{eye:<5}/{look:<5}"))
            wanted = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
            if hmac.compare_digest(wanted.encode(), code.encode("utf-8", "replace")):
                found = (eye, look)
    return found


def judge(settings: Settings, record: Mapping[str, object] | None, matched: bool) -> str:
    """Which message follows this attempt? ``matched``: the screen showed MATCH."""
    seen = read_eye(settings.eye_key, record or {})
    if not matched:
        return NOTHING
    if seen is None:
        return TROUBLE  # wrong eye.key, or another version of the platform
    eye, look = seen
    raised = (
        eye != NONE and eye == settings.alarm_eye,
        look != NONE and look in settings.alarm_look,
    )
    if any(raised):
        return ALARM
    # The matched code was saved without an eye: an alarm by the eye would never come. Or the eye
    # was gone after the match: somebody may have pulled the person away, or covered the camera.
    unknown_eye = eye == NONE and settings.alarm_eye != NONE
    unseen_look = look == BLIND and settings.alarm_look != {NONE}
    return TROUBLE if unknown_eye or unseen_look else NOTHING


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
    try:
        with socket.create_connection(settings.receiver, timeout=NETWORK_S) as connection:
            until = time.monotonic() + NETWORK_S  # a name with a dead first address takes longer
            connection.sendall(message)
            answer = receive_exactly(connection, ANSWER_BYTES, until)
    except (OSError, ValueError):  # ValueError: a name that cannot be written as an address
        return False
    return hmac.compare_digest(answer, answer_to(settings.alarm_key, message))


# --- the queue ----------------------------------------------------------------------------------


def _hold(path: Path) -> int:
    """An exclusive lock for as long as this program lives (also after a crash it is free again).
    Two programs with one queue file would overwrite each other's alarms."""
    fd = _open_private(path, os.O_RDWR | os.O_CREAT)
    try:
        if os.name == "posix":
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            import msvcrt

            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        os.close(fd)
        raise AlarmError("another door program already uses this queue file") from None
    return fd


def _sync_folder(folder: Path) -> None:
    """A new name in a folder survives a power cut only after this (POSIX)."""
    if os.name == "posix":
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class Queue:
    """Sealed messages, oldest first. The file is a copy for a restart, one line of the same
    length for each message; what is in memory counts."""

    def __init__(self, path: Path, key: bytes) -> None:
        self._path = path
        self._lock = _hold(path.with_name(path.name + ".lock"))
        self._items: deque[bytes] = deque()
        self.saved = True
        self.unreadable = 0  # lines that this key cannot read
        try:
            if path.exists() or path.is_symlink():
                self._load(key)
            else:
                os.close(_open_private(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
        except BaseException:
            self.close()
            raise

    def _load(self, key: bytes) -> None:
        with os.fdopen(_open_private(self._path, os.O_RDONLY), "rb") as stream:
            lines = [line for line in stream.read().splitlines() if line]
        strange = []
        for line in lines:
            try:
                item = bytes.fromhex(line.decode("ascii"))
            except ValueError:
                item = b""
            if open_message(key, item) is None:
                strange.append(line)
            else:
                self._items.append(item)
        self.unreadable = len(strange)
        if strange:  # kept, because one of them may be an alarm made with an older key
            self._items.append(seal(key, TROUBLE, time.time()))  # the receiver must know about it
            aside = self._path.with_name(self._path.name + ".unreadable")
            fd = _open_private(aside, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
            with os.fdopen(fd, "ab") as stream:
                stream.write(b"".join(line + b"\n" for line in strange))
                stream.flush()
                os.fsync(stream.fileno())
            self.save()

    def __len__(self) -> int:
        return len(self._items)

    @property
    def first(self) -> bytes:
        return self._items[0]

    def add(self, message: bytes) -> None:
        self._items.append(message)
        self.save()

    def drop_first(self) -> None:
        self._items.popleft()
        self.save()

    def save(self) -> None:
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
            _sync_folder(self._path.parent)
            self.saved = True
        except (OSError, AlarmError):  # a full disk: the message is still in memory and is sent
            self.saved = False

    def close(self) -> None:
        if not self.saved:
            self.save()
        if self._lock >= 0:
            os.close(self._lock)
            self._lock = -1


Report = tuple[Mapping[str, object] | None, bool, float]  # event, matched, time of the attempt


class AlarmSender:
    """Sends one message after every attempt. ``report`` never blocks, never raises, and is the
    same for every answer.

    Two threads: one seals each message and writes it to the queue file at once, the other one
    sends. So a slow network never keeps an alarm out of the file."""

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
        # A log that cannot be written is a mistake to show now: it is the only place that says
        # that the receiver cannot be reached.
        os.close(_open_private(settings.log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND))
        self._queue = Queue(settings.queue_file, settings.alarm_key)
        self._log_state = ""
        strange = self._queue.unreadable
        extra = f", {strange} unreadable" if strange else ""
        self._log(f"started, {len(self._queue)} waiting{extra}")
        self._changed = threading.Condition()
        self._stopping = self._closed = False
        self._next = clock()  # not before this moment
        self._reports: queue.SimpleQueue[Report | None] = queue.SimpleQueue()
        self._writer = threading.Thread(target=self._write, name="messages-file", daemon=True)
        self._sender = threading.Thread(target=self._send, name="messages", daemon=True)
        self._writer.start()
        self._sender.start()

    def report(self, record: Mapping[str, object] | None, matched: bool) -> None:
        """Call it after every attempt, when its answer is on the screen."""
        self._reports.put((record, matched, time.time()))

    @property
    def waiting(self) -> int:
        with self._changed:
            return len(self._queue) + self._reports.qsize()

    def close(self) -> None:
        """Everything is in the file when this returns. What is due is sent once more; the rest is
        sent after the next start."""
        self._reports.put(None)
        self._writer.join()
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
        self._sender.join(self._delay + 3 * NETWORK_S)
        with self._changed:
            self._closed = True  # a delivery that still runs changes nothing any more
            self._queue.close()
            if not self._queue.saved:
                self._log(f"stopped, {len(self._queue)} waiting")

    def _write(self) -> None:
        while (report := self._reports.get()) is not None:
            record, matched, when = report
            try:
                kind = judge(self._settings, record, matched)
            except Exception:  # noqa: BLE001 - a strange event must not end the alarm for ever
                kind = TROUBLE
            message = seal(self._settings.alarm_key, kind, when)
            with self._changed:
                if not len(self._queue):  # nothing waits for the receiver: the usual delay
                    self._next = self._clock() + self._delay
                self._queue.add(message)
                self._changed.notify_all()

    def _send(self) -> None:
        while True:
            with self._changed:
                while not len(self._queue) or self._clock() < self._next:
                    if self._stopping and not len(self._queue):
                        return
                    left = max(0.0, self._next - self._clock()) if len(self._queue) else None
                    if not self._queue.saved:  # try again soon, whatever the network does
                        left = min(self._retry, left if left is not None else self._retry)
                    self._changed.wait(left)
                    if not self._queue.saved:
                        self._queue.save()
                message, last_try = self._queue.first, self._stopping
            try:  # without the lock: the network may be slow
                sent = deliver(self._settings, message)
            except Exception:  # noqa: BLE001 - whatever it is, the next try comes
                sent = False
            with self._changed:
                if self._closed:
                    return
                if sent:
                    self._queue.drop_first()  # only this thread takes messages out
                else:
                    self._next = self._clock() + self._retry
                word = "reached" if sent else "not reached"
                if not (sent and len(self._queue)):  # not one line for each of a long queue
                    self._log(f"receiver {word}, {len(self._queue)} waiting")
            if last_try and not sent:
                return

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
