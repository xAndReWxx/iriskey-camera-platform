"""Events v1 (P4-T3): one JSON object per event, same envelope as v0 (P1-T8).

::

    {"schema": "iriskey.event/v1", "event_type": "camera_error",
     "event_id": "<32 hex>", "ts_wall": "2026-12-14T16:59:47.231152Z",
     "ts_mono_ns": 61046475826814, "source": "iriskey-run",
     "run_id": "<16 hex, one per process>", "attempt": 0,
     "payload": {"reason": "simulated", "error": "SimulatedCameraLoss: ..."}}

Schema v1 (``docs/events.md``): every ``event_type`` declares its payload fields in
``EVENT_FIELDS``; unknown event types and unknown fields are refused. A new event type
is one new entry there. The envelope keeps its keys; within v1 only **optional**
envelope keys may be added (``sig``, Sprint 12, A29) and consumers ignore keys they do
not know. Values are scalars only (str, int,
float, bool, None), finite, and text is short and printable: arrays, bytes, lists,
dicts and long strings are refused, so no image, template (IrisCode) or frame data can
leave in an event (rule 6, gate S9). Only ``error`` texts are cut instead of refused.

Module event types (e.g. ``frame_stats``) are not listed here: each module declares
its events and their fields in its manifest, and the ``ModuleRunner`` registers them on
the ``EventBus`` (``EventBus.register``). A new module therefore never edits this file
(P4-T4). A module event type cannot reuse a core name, and every module event gets the
field ``module``. Integers must fit in 64 bits (a template packed into one big int is
refused).

**Signed events (Sprint 12, P9 gate, A29):** with a ``sign_key`` (32 random bytes,
``events.key`` in the keys dir, created by ``init-keys``) every record gets one more
envelope key, ``sig``: hex HMAC-SHA256 over the record's canonical JSON (sorted keys,
no spaces, without ``sig``). A consumer with the same key checks it
(``verify_signature``) and refuses duplicates and stale events by ``event_id``,
``ts_wall`` and ``ts_mono_ns`` (``examples/consumer``). The signature proves the event
came from a holder of the key; it does not hide the payload.

Two ways to emit:

- ``EventWriter.emit()``: for the main thread (the runner, the supervisor). The event is
  on the stream when it returns, but a reader that stopped reading holds it at most
  ``STALL_S`` seconds, once (ISSUE-067: the camera must always be released).
- ``EventBus.publish()``: for the capture thread and module threads. It checks the
  event in the caller's thread, then puts it in a bounded queue and returns at once; a
  writer thread hands it to the sinks (stream, ``JsonlSink``, ``CallbackSink``). A full
  queue drops the event and counts it; the count is reported later as
  ``events_dropped``. So a slow stdout or disk never blocks the camera (ISSUE-029,
  the ISSUE-023 failure mode). Core events (lifecycle and errors, e.g.
  ``module_failed``) use their own lane, which is delivered first and is not shared
  with module data events, so a chatty module cannot push them out (ISSUE-047).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol, TextIO

from iriskey.core.eyes import Hidden

SCHEMA = "iriskey.event/v1"
HIDDEN_EVENT, HIDDEN_FIELD = "verify_result", "eye"  # the only place for a ``Hidden`` (A41)
MAX_TEXT = 200
CUT_FIELDS = frozenset({"error"})  # cut to MAX_TEXT instead of refused
FIELD_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
INT_MIN, INT_MAX = -(2**63), 2**63 - 1
STALL_S = 2.0  # longest wait for a reader of stdout that does not read
STALL_LINES = 1024  # kept while it is stuck; more are dropped and counted
CORE_LANE_SIZE = 4096  # lifecycle/error events: far more than a session emits

_MODULE = frozenset({"module"})
EVENT_FIELDS: Mapping[str, frozenset[str]] = {
    "camera_started": frozenset({"profile", "camera", "width", "height", "fps"}),
    "camera_stopped": frozenset({"exit_code", "frames", "sensor_gaps"}),
    "camera_error": frozenset({"reason", "error"}),
    "storage_error": frozenset({"error"}),
    "internal_error": frozenset({"error"}),
    "recording_started": frozenset({"kind", "name", "encrypted"}),
    "recording_stopped": frozenset(
        {"kind", "name", "seconds", "size_bytes", "segments", "stopped_by", "error"}
    ),
    "burst_written": frozenset({"name", "complete", "frames", "recorder_drops", "error"}),
    "still_taken": frozenset({"name", "width", "height"}),
    "preview_listening": frozenset({"host", "port", "authenticated"}),
    "preview_stopped": frozenset(
        {
            "stopped_by",
            "clients_total",
            "clients_dropped_slow",
            "encoder_errors",
            "clients_auth_failed",
            "error",
        }
    ),
    "process_stopped": frozenset({"reason", "exit_code"}),
    "process_restarted": frozenset({"attempt", "exit_code", "delay_s"}),
    "supervisor_stopped": frozenset({"reason", "exit_code", "restarts", "window_s"}),
    # P4: vision modules (the runner adds ``module`` to every module event)
    "module_started": _MODULE | {"version", "policy", "budget_ms"},
    "module_stopped": _MODULE
    | {"frames", "events", "overruns", "errors", "bus_dropped", "processing_p95_ms"},
    "module_failed": _MODULE | {"reason", "error", "frames"},
    "events_dropped": frozenset({"count"}),
    # Sprint 10 (A26): biometric outcomes. Decision and counts only: never a distance,
    # a score list, a template or a subject code.
    # ``demo``: made with a limit that was not tested on enough people (A36).
    # ``eye``: which eye, and where it looked, as a code only the door program can read (A41).
    "verify_result": frozenset(
        {"decision", "reason", "templates", "demo", "attempt_id", "input", HIDDEN_FIELD}
    ),
    # Sprint 14 (A36): enrolment outcome, and the words that guide the person.
    "enrol_result": frozenset({"decision", "reason", "templates", "attempt_id", "input"}),
    "guide": frozenset({"hint", "attempt_id", "input"}),
    "identify_result": frozenset({"identified", "skipped"}),
    "gallery_error": frozenset({"damaged", "stale_format"}),
    # Sprint 12: PLR liveness of one attempt (A28): decision and reason names only.
    "liveness_result": frozenset({"decision", "reasons", "attempt_id", "input"}),
    # Sprint 8/11 (A23, A28): IR interlock and PLR stimulus, core lane (never dropped
    # behind module data). Onset times are not events (ts_mono_ns is publish time).
    "ir_on": frozenset({"seconds"}),
    "ir_off": frozenset({"reason"}),
    "ir_refused": frozenset({"reason"}),
    "ir_fault": frozenset({"reason"}),
    "stimulus_on": frozenset({"flash_ms"}),
    "stimulus_off": frozenset({"reason"}),
    "stimulus_refused": frozenset({"reason"}),
    "stimulus_fault": frozenset({"reason"}),
}
EVENT_NAMES = frozenset(EVENT_FIELDS)

Scalar = str | int | float | bool | None
Record = dict[str, Any]


class EventError(ValueError):
    """An event name or field is not allowed."""


def _clean(name: str, value: object) -> Scalar:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if not INT_MIN <= value <= INT_MAX:
            raise EventError(f"field {name} must fit in 64 bits")
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise EventError(f"field {name} must be a finite number")
        return value
    if isinstance(value, str):
        text = "".join(ch for ch in value if ch.isprintable())
        if len(text) > MAX_TEXT:
            if name not in CUT_FIELDS:
                raise EventError(f"field {name} is longer than {MAX_TEXT} characters")
            text = text[:MAX_TEXT]
        return text
    raise EventError(f"field {name} must be str, int, float, bool or None, not {type(value)}")


def check_payload(
    event_type: str,
    payload: Mapping[str, object],
    extra: Mapping[str, frozenset[str]] | None = None,
) -> dict[str, Scalar]:
    allowed = None
    if isinstance(event_type, str):
        allowed = EVENT_FIELDS.get(event_type)
        if allowed is None and extra is not None:
            allowed = extra.get(event_type)
    if allowed is None:
        raise EventError(f"unknown event {event_type!r}")
    clean: dict[str, Any] = {}  # scalars, and at most one Hidden: ``_record`` makes it a text
    for key, value in payload.items():
        if not isinstance(key, str) or not FIELD_RE.fullmatch(key):
            raise EventError(f"field name {key!r} is not allowed")
        if key not in allowed:
            raise EventError(f"field {key!r} is not part of {event_type}")
        if ((event_type, key) == (HIDDEN_EVENT, HIDDEN_FIELD)) != isinstance(value, Hidden):
            raise EventError("which eye it was leaves the platform only as a hidden code")
        clean[key] = value if isinstance(value, Hidden) else _clean(key, value)
    return clean


def _wall() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


SIGN_KEY_BYTES = 32


def canonical(record: Mapping[str, object]) -> bytes:
    """The bytes a signature covers: the record without ``sig``, sorted keys."""
    body = {k: v for k, v in record.items() if k != "sig"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sign(record: Mapping[str, object], key: bytes) -> str:
    return hmac.new(key, canonical(record), hashlib.sha256).hexdigest()


def verify_signature(record: Mapping[str, object], key: bytes) -> bool:
    sig = record.get("sig")
    if not isinstance(sig, str) or not re.fullmatch(r"[0-9a-f]{64}", sig):
        return False
    try:
        expected = sign(record, key)
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(sig, expected)


def _check_key(key: bytes | None) -> bytes | None:
    if key is not None and (not isinstance(key, bytes) or len(key) < SIGN_KEY_BYTES):
        raise ValueError(f"sign_key must be at least {SIGN_KEY_BYTES} bytes")
    return key


class _Identity:
    def __init__(
        self, source: str, run_id: str | None, attempt: int, sign_key: bytes | None = None
    ) -> None:
        self.source = _clean("source", source)
        self.run_id = run_id or secrets.token_hex(8)  # one per process
        self.attempt = int(attempt)
        self.sign_key = _check_key(sign_key)

    def record(self, event_type: str, payload: dict[str, Scalar]) -> Record:
        record = self._record(event_type, payload)
        if self.sign_key is not None:
            record["sig"] = sign(record, self.sign_key)
        return record

    def _record(self, event_type: str, payload: dict[str, Scalar]) -> Record:
        event_id = secrets.token_hex(16)
        for name, value in payload.items():
            if isinstance(value, Hidden):  # new in every event: it depends on the event id
                payload = {**payload, name: value.code(event_id)}
        return {
            "schema": SCHEMA,
            "event_type": event_type,
            "event_id": event_id,
            "ts_wall": _wall(),
            "ts_mono_ns": time.monotonic_ns(),
            "source": self.source,
            "run_id": self.run_id,
            "attempt": self.attempt,
            "payload": payload,
        }


def to_line(record: Record) -> str:
    return json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n"


class _FdLines:
    """Writes lines to a file descriptor on its own thread (ISSUE-067).

    ``put`` waits until its line is written, at most ``stall_s``. After one such timeout
    the stream counts as stalled and ``put`` only queues (bounded) until the reader has
    caught up. The raw descriptor is used, not the text stream: a blocked or broken pipe
    then leaves nothing in Python's buffers, which would block the exit of the process
    or change its exit code to 120.
    """

    def __init__(self, stream: TextIO, stall_s: float) -> None:
        self._stream = stream
        self._stall_s = stall_s
        self._cond = threading.Condition()
        self._lines: deque[bytes] = deque()
        self._accepted = 0
        self._written = 0
        self._thread: threading.Thread | None = None
        self.stalled = False
        self.failed = 0

    def put(self, line: str) -> None:
        with self._cond:
            if len(self._lines) >= STALL_LINES:
                self.failed += 1
                return
            if self._thread is None:
                # daemon: a write that never returns must not keep the process alive
                self._thread = threading.Thread(target=self._loop, name="iriskey-event-out")
                self._thread.daemon = True
                self._thread.start()
            self._lines.append(line.encode("utf-8"))
            self._accepted += 1
            ticket = self._accepted
            self._cond.notify_all()
            if not self.stalled:
                self.stalled = not self._cond.wait_for(
                    lambda: self._written >= ticket, self._stall_s
                )

    def flush(self, timeout: float) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._written >= self._accepted, timeout)

    def _loop(self) -> None:
        while True:
            with self._cond:
                while not self._lines:
                    self._cond.wait()
                rest = memoryview(self._lines.popleft())
            ok = True
            try:
                while rest:
                    # asked each time: a closed stream's number may belong to another file
                    rest = rest[os.write(self._stream.fileno(), rest) :]
            except (OSError, ValueError):
                ok = False
            with self._cond:
                self._written += 1
                self.failed += int(not ok)
                if not self._lines:
                    self.stalled = False
                self._cond.notify_all()


class EventWriter:
    """Thread-safe JSONL writer. The event is written when ``emit`` returns, except when
    the reader of the stream does not read: see ``STALL_S``. A failed or dropped write is
    counted, never raised: events must not take the camera process down."""

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        source: str = "iriskey",
        attempt: int = 0,
        sign_key: bytes | None = None,
        stall_s: float = STALL_S,
    ) -> None:
        self._stream = stream if stream is not None else sys.stdout
        self._id = _Identity(source, None, attempt, sign_key)
        self._lock = threading.Lock()
        self._failed = 0
        try:
            self._stream.fileno()
            self._out: _FdLines | None = _FdLines(self._stream, stall_s)
        except (AttributeError, OSError, ValueError):  # in memory: a write cannot block
            self._out = None

    @property
    def run_id(self) -> str:
        return self._id.run_id

    @property
    def attempt(self) -> int:
        return self._id.attempt

    @property
    def source(self) -> str:
        return str(self._id.source)

    @property
    def sign_key(self) -> bytes | None:
        return self._id.sign_key

    @property
    def failed_writes(self) -> int:
        return self._failed + (self._out.failed if self._out is not None else 0)

    @property
    def stalled(self) -> bool:
        """The reader stopped reading; events are queued, not waited for."""
        return self._out is not None and self._out.stalled

    def emit(self, event_type: str, /, **payload: object) -> Record:
        record = self._id.record(event_type, check_payload(event_type, payload))
        self.write_record(record)
        return record

    def write_record(self, record: Record) -> None:
        line = to_line(record)
        if self._out is not None:
            self._out.put(line)
            return
        with self._lock:
            try:
                self._stream.write(line)
                self._stream.flush()
            except (OSError, ValueError):
                self._failed += 1

    def flush(self, timeout: float = STALL_S) -> bool:
        """Wait for queued events (after a stall); False if some are still not written."""
        return self._out is None or self._out.flush(timeout)


class Sink(Protocol):
    def write(self, record: Record) -> None: ...

    def close(self) -> None: ...


class CallbackSink:
    """Calls ``fn(record)`` on the bus's writer thread (in-process consumers, A3)."""

    def __init__(self, fn: Callable[[Record], None]) -> None:
        self._fn = fn

    def write(self, record: Record) -> None:
        self._fn(record)

    def close(self) -> None:
        return None


class StreamSink:
    """Hands records to an ``EventWriter`` (stdout): one stream, one lock."""

    def __init__(self, writer: EventWriter) -> None:
        self._writer = writer

    def write(self, record: Record) -> None:
        self._writer.write_record(record)

    def close(self) -> None:
        return None


class EventBus:
    """Bounded, non-blocking event queue with a writer thread (see module docstring)."""

    def __init__(
        self,
        sinks: Iterable[Sink],
        *,
        source: str = "iriskey",
        run_id: str | None = None,
        attempt: int = 0,
        maxsize: int = 1024,
        sign_key: bytes | None = None,
    ) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._sinks = list(sinks)
        self._id = _Identity(source, run_id, attempt, sign_key)
        self._maxsize = maxsize
        self._core: deque[Record] = deque()  # lifecycle and errors: delivered first
        self._data: deque[Record] = deque()  # module data events
        self._extra: dict[str, frozenset[str]] = {}
        self._cond = threading.Condition()
        self._closed = False
        self.dropped = 0
        self.dropped_after_close = 0
        self.lost_on_close = 0
        self._reported_drops = 0
        self.sink_errors = 0
        self._thread = threading.Thread(target=self._loop, name="iriskey-events", daemon=True)
        self._thread.start()

    @classmethod
    def for_writer(
        cls, writer: EventWriter, extra: Iterable[Sink] = (), *, maxsize: int = 1024
    ) -> EventBus:
        """A bus that writes to ``writer``'s stream with the same run id and attempt."""
        return cls(
            [StreamSink(writer), *extra],
            source=writer.source,
            run_id=writer.run_id,
            attempt=writer.attempt,
            maxsize=maxsize,
            sign_key=writer.sign_key,
        )

    def register(self, event_type: str, fields: frozenset[str]) -> None:
        """Allow a module event type with these payload fields (plus ``module``).
        A core name, or the same name with other fields, is refused."""
        if not isinstance(event_type, str) or not FIELD_RE.fullmatch(event_type):
            raise EventError(f"event name {event_type!r} is not allowed")
        if event_type in EVENT_FIELDS:
            raise EventError(f"{event_type!r} is a core event")
        if not isinstance(fields, frozenset) or not all(
            isinstance(f, str) and FIELD_RE.fullmatch(f) for f in fields
        ):
            raise EventError("fields must be a frozenset of field names")
        full = fields | {"module"}
        with self._cond:
            known = self._extra.get(event_type)
            if known is not None and known != full:
                raise EventError(f"{event_type!r} is already registered with other fields")
            self._extra[event_type] = full

    def publish(self, event_type: str, /, **payload: object) -> None:
        """Check the event now (raises ``EventError``), queue it, never block."""
        with self._cond:
            extra = dict(self._extra)
        record = self._id.record(event_type, check_payload(event_type, payload, extra))
        core = event_type in EVENT_FIELDS
        with self._cond:
            if self._closed:
                self.dropped += 1
                self.dropped_after_close += 1
                return
            lane, limit = (self._core, CORE_LANE_SIZE) if core else (self._data, self._maxsize)
            if len(lane) >= limit:
                self.dropped += 1
                return
            lane.append(record)
            self._cond.notify()

    def _deliver(self, record: Record) -> None:
        for sink in self._sinks:
            try:
                sink.write(record)
            except Exception:  # noqa: BLE001 - one bad sink never stops the others
                with self._cond:
                    self.sink_errors += 1

    def _report_drops(self) -> None:
        with self._cond:
            new = self.dropped - self.dropped_after_close - self._reported_drops
            self._reported_drops += max(new, 0)
        if new > 0:
            self._deliver(self._id.record("events_dropped", {"count": new}))

    def _loop(self) -> None:
        while True:
            with self._cond:
                while not (self._core or self._data or self._closed):
                    self._cond.wait()
                if self._core:
                    record = self._core.popleft()
                elif self._data:
                    record = self._data.popleft()
                else:  # closed and empty
                    record = None
            self._report_drops()
            if record is None:
                return
            self._deliver(record)

    def close(self, timeout: float = 5.0) -> None:
        """Deliver what is queued (at most ``timeout`` s), stop the writer, close the
        sinks. Never blocks longer than ``timeout``: if a sink is stuck, the rest is
        counted in ``lost_on_close`` and the sinks are left open (the writer may still
        be inside one). Idempotent."""
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._cond.notify_all()
        self._thread.join(timeout)
        if self._thread.is_alive():
            with self._cond:
                self.lost_on_close = len(self._core) + len(self._data)
            return
        for sink in self._sinks:
            try:
                sink.close()
            except Exception:  # noqa: BLE001 - closing must not raise
                with self._cond:
                    self.sink_errors += 1
