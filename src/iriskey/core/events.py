"""Events v0 (P1-T8): one JSON object per line on a text stream (stdout by default).

A small first version for the CLI and the supervisor: ``camera_error`` and friends.
The versioned EventBus with schema v1 and sinks comes in P4-T3 and replaces this.

Rules (gate S9, rule 6): an event has a fixed name from ``EVENT_NAMES`` and only scalar
fields (str, int, float, bool, None). Strings are short and printable. Arrays, bytes,
dicts and lists are refused, so no image, template or frame data can ever be emitted.
"""

from __future__ import annotations

import json
import math
import re
import sys
import threading
import time
from typing import TextIO

EVENT_VERSION = 0
MAX_TEXT = 200
FIELD_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
EVENT_NAMES = frozenset(
    {
        "camera_started",
        "camera_error",
        "storage_error",
        "recording_started",
        "recording_stopped",
        "burst_written",
        "still_taken",
        "preview_listening",
        "preview_stopped",
        "process_stopped",
        "process_restart",
        "supervisor_stopped",
    }
)
RESERVED = frozenset({"v", "event", "source", "wall_ts", "mono_ns"})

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


class EventWriter:
    """Thread-safe JSONL writer. A failed write (closed stdout) is counted, never raised:
    events must not take the camera process down."""

    def __init__(self, stream: TextIO | None = None, *, source: str = "iriskey") -> None:
        self._stream = stream if stream is not None else sys.stdout
        self._source = _clean("source", source)
        self._lock = threading.Lock()
        self.failed_writes = 0

    def emit(self, name: str, /, **fields: object) -> dict[str, Scalar]:
        if name not in EVENT_NAMES:
            raise EventError(f"unknown event {name!r}")
        record: dict[str, Scalar] = {
            "v": EVENT_VERSION,
            "event": name,
            "source": self._source,
            "wall_ts": round(time.time(), 6),
            "mono_ns": time.monotonic_ns(),
        }
        for key, value in fields.items():
            if key in RESERVED or not FIELD_RE.fullmatch(key):
                raise EventError(f"field name {key!r} is not allowed")
            record[key] = _clean(key, value)
        line = json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n"
        with self._lock:
            try:
                self._stream.write(line)
                self._stream.flush()
            except (OSError, ValueError):
                self.failed_writes += 1
        return record
