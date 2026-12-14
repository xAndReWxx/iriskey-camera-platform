"""Events v0 (P1-T8): one JSON object per line on a text stream (stdout by default).

The envelope already has the shape of the planned schema v1 (P4-T3, plan 7.6), so
consumers written now keep working; P4-T3 adds schema validation, the EventBus and
sinks. Every event and its fields are listed in ``docs/events.md``::

    {"schema": "iriskey.event/v0", "event_type": "camera_error",
     "event_id": "<32 hex>", "ts_wall": "2026-12-14T16:59:47.231152Z",
     "ts_mono_ns": 61046475826814, "source": "iriskey-run",
     "run_id": "<16 hex, one per process>", "attempt": 0,
     "payload": {"reason": "simulated", "error": "SimulatedCameraLoss: ..."}}

Rules (gate S9, rule 6): ``event_type`` comes from ``EVENT_NAMES``; payload values are
scalars only (str, int, float, bool, None); strings are short and printable. Arrays,
bytes, lists and dicts are refused, so no image, template or frame data can be emitted.

**Main thread only (v0):** ``emit()`` writes and flushes synchronously. Emitters on the
capture thread or module threads (e.g. ``frames_dropped``, ``module_failed``) need the
bounded queue + writer thread of P4-T3 first, so a slow stdout never blocks the camera
(ISSUE-029, the ISSUE-023 failure mode).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import secrets
import sys
import threading
import time
from typing import TextIO

SCHEMA = "iriskey.event/v0"
MAX_TEXT = 200
FIELD_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
EVENT_NAMES = frozenset(
    {
        "camera_started",
        "camera_stopped",
        "camera_error",
        "storage_error",
        "internal_error",
        "recording_started",
        "recording_stopped",
        "burst_written",
        "still_taken",
        "preview_listening",
        "preview_stopped",
        "process_stopped",
        "process_restarted",
        "supervisor_stopped",
    }
)

Scalar = str | int | float | bool | None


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
        return "".join(ch for ch in value if ch.isprintable())[:MAX_TEXT]
    raise EventError(f"field {name} must be str, int, float, bool or None, not {type(value)}")


def _wall() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class EventWriter:
    """Thread-safe JSONL writer. A failed write (closed stdout) is counted, never raised:
    events must not take the camera process down."""

    def __init__(
        self, stream: TextIO | None = None, *, source: str = "iriskey", attempt: int = 0
    ) -> None:
        self._stream = stream if stream is not None else sys.stdout
        self._source = _clean("source", source)
        self.run_id = secrets.token_hex(8)  # one per process: ties its events together
        self.attempt = int(attempt)
        self._lock = threading.Lock()
        self.failed_writes = 0

    def emit(self, event_type: str, /, **payload: object) -> dict[str, object]:
        if event_type not in EVENT_NAMES:
            raise EventError(f"unknown event {event_type!r}")
        clean: dict[str, Scalar] = {}
        for key, value in payload.items():
            if not FIELD_RE.fullmatch(key):
                raise EventError(f"field name {key!r} is not allowed")
            clean[key] = _clean(key, value)
        record: dict[str, object] = {
            "schema": SCHEMA,
            "event_type": event_type,
            "event_id": secrets.token_hex(16),
            "ts_wall": _wall(),
            "ts_mono_ns": time.monotonic_ns(),
            "source": self._source,
            "run_id": self.run_id,
            "attempt": self.attempt,
            "payload": clean,
        }
        line = json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n"
        with self._lock:
            try:
                self._stream.write(line)
                self._stream.flush()
            except (OSError, ValueError):
                self.failed_writes += 1
        return record
