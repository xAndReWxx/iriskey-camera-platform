"""Events v1 (P4-T3): one JSON object per event, same envelope as v0 (P1-T8).

::

    {"schema": "iriskey.event/v1", "event_type": "camera_error",
     "event_id": "<32 hex>", "ts_wall": "2026-12-14T16:59:47.231152Z",
     "ts_mono_ns": 61046475826814, "source": "iriskey-run",
     "run_id": "<16 hex, one per process>", "attempt": 0,
     "payload": {"reason": "simulated", "error": "SimulatedCameraLoss: ..."}}

Schema v1 (``docs/events.md``): every ``event_type`` declares its payload fields in
``EVENT_FIELDS``; unknown event types and unknown fields are refused. A new event type
is one new entry there: the envelope never changes. Values are scalars only (str, int,
float, bool, None), finite, and text is short and printable: arrays, bytes, lists,
dicts and long strings are refused, so no image, template (IrisCode) or frame data can
leave in an event (rule 6, gate S9). Only ``error`` texts are cut instead of refused.

Two ways to emit:

- ``EventWriter.emit()``: synchronous, for the main thread (the runner, the supervisor).
- ``EventBus.publish()``: for the capture thread and module threads. It checks the
  event in the caller's thread, then puts it in a bounded queue and returns at once; a
  writer thread hands it to the sinks (stream, ``JsonlSink``, ``CallbackSink``). A full
  queue drops the event and counts it; the count is reported later as
  ``events_dropped``. So a slow stdout or disk never blocks the camera (ISSUE-029,
  the ISSUE-023 failure mode).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import queue
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Protocol, TextIO

SCHEMA = "iriskey.event/v1"
MAX_TEXT = 200
CUT_FIELDS = frozenset({"error"})  # cut to MAX_TEXT instead of refused
FIELD_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")

_MODULE = frozenset({"module"})
EVENT_FIELDS: Mapping[str, frozenset[str]] = {
    "camera_started": frozenset({"profile", "camera", "width", "height", "fps"}),
    "camera_stopped": frozenset({"exit_code", "frames"}),
    "camera_error": frozenset({"reason", "error"}),
    "storage_error": frozenset({"error"}),
    "internal_error": frozenset({"error"}),
    "recording_started": frozenset({"kind", "name"}),
    "recording_stopped": frozenset(
        {"kind", "name", "seconds", "size_bytes", "segments", "stopped_by", "error"}
    ),
    "burst_written": frozenset({"name", "complete", "frames", "recorder_drops", "error"}),
    "still_taken": frozenset({"name", "width", "height"}),
    "preview_listening": frozenset({"host", "port", "authenticated"}),
    "preview_stopped": frozenset(
        {"stopped_by", "clients_total", "clients_dropped_slow", "encoder_errors", "error"}
    ),
    "process_stopped": frozenset({"reason", "exit_code"}),
    "process_restarted": frozenset({"attempt", "exit_code", "delay_s"}),
    "supervisor_stopped": frozenset({"reason", "exit_code", "restarts", "window_s"}),
    # P4: vision modules (the runner adds ``module`` to every module event)
    "module_started": _MODULE | {"version", "policy", "budget_ms"},
    "module_stopped": _MODULE
    | {"frames", "events", "overruns", "errors", "bus_dropped", "processing_p95_ms"},
    "module_failed": _MODULE | {"reason", "error", "frames"},
    "frame_stats": _MODULE | {"frame_index", "mean", "std", "frames"},
    "events_dropped": frozenset({"count"}),
}
EVENT_NAMES = frozenset(EVENT_FIELDS)

Scalar = str | int | float | bool | None
Record = dict[str, Any]


class EventError(ValueError):
    """An event name or field is not allowed."""


def _clean(name: str, value: object) -> Scalar:
    if value is None or isinstance(value, bool | int):
        return value  # type: ignore[return-value]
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


def check_payload(event_type: str, payload: Mapping[str, object]) -> dict[str, Scalar]:
    allowed = EVENT_FIELDS.get(event_type) if isinstance(event_type, str) else None
    if allowed is None:
        raise EventError(f"unknown event {event_type!r}")
    clean: dict[str, Scalar] = {}
    for key, value in payload.items():
        if not isinstance(key, str) or not FIELD_RE.fullmatch(key):
            raise EventError(f"field name {key!r} is not allowed")
        if key not in allowed:
            raise EventError(f"field {key!r} is not part of {event_type}")
        clean[key] = _clean(key, value)
    return clean


def _wall() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _Identity:
    def __init__(self, source: str, run_id: str | None, attempt: int) -> None:
        self.source = _clean("source", source)
        self.run_id = run_id or secrets.token_hex(8)  # one per process
        self.attempt = int(attempt)

    def record(self, event_type: str, payload: dict[str, Scalar]) -> Record:
        return {
            "schema": SCHEMA,
            "event_type": event_type,
            "event_id": secrets.token_hex(16),
            "ts_wall": _wall(),
            "ts_mono_ns": time.monotonic_ns(),
            "source": self.source,
            "run_id": self.run_id,
            "attempt": self.attempt,
            "payload": payload,
        }


def to_line(record: Record) -> str:
    return json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n"


class EventWriter:
    """Thread-safe synchronous JSONL writer. A failed write (closed stdout) is counted,
    never raised: events must not take the camera process down."""

    def __init__(
        self, stream: TextIO | None = None, *, source: str = "iriskey", attempt: int = 0
    ) -> None:
        self._stream = stream if stream is not None else sys.stdout
        self._id = _Identity(source, None, attempt)
        self._lock = threading.Lock()
        self.failed_writes = 0

    @property
    def run_id(self) -> str:
        return self._id.run_id

    @property
    def attempt(self) -> int:
        return self._id.attempt

    @property
    def source(self) -> str:
        return str(self._id.source)

    def emit(self, event_type: str, /, **payload: object) -> Record:
        record = self._id.record(event_type, check_payload(event_type, payload))
        self.write_record(record)
        return record

    def write_record(self, record: Record) -> None:
        line = to_line(record)
        with self._lock:
            try:
                self._stream.write(line)
                self._stream.flush()
            except (OSError, ValueError):
                self.failed_writes += 1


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


_STOP = object()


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
    ) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._sinks = list(sinks)
        self._id = _Identity(source, run_id, attempt)
        self._queue: queue.Queue[object] = queue.Queue(maxsize)
        self._lock = threading.Lock()
        self._closed = False
        self.dropped = 0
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
        )

    def publish(self, event_type: str, /, **payload: object) -> None:
        """Check the event now (raises ``EventError``), queue it, never block."""
        record = self._id.record(event_type, check_payload(event_type, payload))
        with self._lock:
            if self._closed:
                self.dropped += 1
                return
            try:
                self._queue.put_nowait(record)
            except queue.Full:
                self.dropped += 1

    def _deliver(self, record: Record) -> None:
        for sink in self._sinks:
            try:
                sink.write(record)
            except Exception:  # noqa: BLE001 - one bad sink never stops the others
                with self._lock:
                    self.sink_errors += 1

    def _report_drops(self) -> None:
        with self._lock:
            new = self.dropped - self._reported_drops
            self._reported_drops = self.dropped
        if new > 0:
            self._deliver(self._id.record("events_dropped", {"count": new}))

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is _STOP:
                self._report_drops()
                return
            self._report_drops()
            self._deliver(item)  # type: ignore[arg-type]

    def close(self, timeout: float = 5.0) -> None:
        """Deliver what is queued, stop the writer thread, close the sinks. Idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._queue.put(_STOP)  # blocks only if full: the writer is draining it
        self._thread.join(timeout)
        for sink in self._sinks:
            try:
                sink.close()
            except Exception:  # noqa: BLE001 - closing must not raise
                with self._lock:
                    self.sink_errors += 1
