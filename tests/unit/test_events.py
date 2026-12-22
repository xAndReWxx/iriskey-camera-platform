"""P4-T3: events schema v1 (per-event field lists), EventBus, JSONL and callback sinks.

Evidence: synthetic. Includes the P4 exit-gate tests with crafted payloads.
"""

from __future__ import annotations

import io
import json
import os
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from iriskey.core.events import (
    EVENT_FIELDS,
    EVENT_NAMES,
    SCHEMA,
    CallbackSink,
    EventBus,
    EventError,
    EventWriter,
)
from iriskey.sinks.jsonl import JsonlSink


def test_schema_is_v1_and_every_event_declares_its_fields() -> None:
    assert SCHEMA == "iriskey.event/v1"
    assert set(EVENT_FIELDS) == EVENT_NAMES
    for name in ("module_started", "module_stopped", "module_failed", "events_dropped"):
        assert name in EVENT_NAMES
    assert "frame_stats" not in EVENT_NAMES  # declared by its module (P4-T4 rule)


def test_envelope_is_unchanged_from_v0() -> None:
    out = io.StringIO()
    record = EventWriter(out, source="t").emit("camera_error", reason="busy", error="x")
    assert set(record) == {
        "schema",
        "event_type",
        "event_id",
        "ts_wall",
        "ts_mono_ns",
        "source",
        "run_id",
        "attempt",
        "payload",
    }
    assert json.loads(out.getvalue()) == record


# --- crafted payloads (P4 exit gate) -------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {"reason": "busy", "image": "x"},  # unknown field
        {"reason": np.zeros((4, 4), np.uint8)},  # an image array
        {"reason": b"\x01\x02" * 256},  # IrisCode-like bytes
        {"reason": bytearray(8)},
        {"reason": [1, 2, 3]},
        {"reason": {"nested": 1}},
        {"reason": float("nan")},
        {"reason": "a" * 2000},  # a long blob in a text field
        {"Reason": "busy"},  # bad field name
    ],
)
def test_crafted_payloads_are_rejected(payload: dict) -> None:
    with pytest.raises(EventError):
        EventWriter(io.StringIO()).emit("camera_error", **payload)


def test_unknown_event_types_are_rejected() -> None:
    with pytest.raises(EventError):
        EventWriter(io.StringIO()).emit("iris_template", code="00ff")


def test_error_text_is_cut_not_refused() -> None:
    record = EventWriter(io.StringIO()).emit("internal_error", error="e" * 500)
    assert len(record["payload"]["error"]) <= 200


# --- EventBus -----------------------------------------------------------------------


def _bus(*sinks: object, maxsize: int = 100) -> EventBus:
    bus = EventBus(list(sinks), source="test", maxsize=maxsize)  # type: ignore[arg-type]
    bus.register("frame_stats", frozenset({"frame_index", "mean", "std", "frames"}))
    return bus


def test_bus_delivers_to_every_sink_in_order() -> None:
    a: list[dict] = []
    b: list[dict] = []
    bus = _bus(CallbackSink(a.append), CallbackSink(b.append))
    for i in range(5):
        bus.publish("frame_stats", module="m", frame_index=i, mean=1.0, std=0.0, frames=i)
    bus.close()
    assert [r["payload"]["frame_index"] for r in a] == list(range(5))
    assert a == b


def test_publish_validates_in_the_callers_thread() -> None:
    bus = _bus()
    with pytest.raises(EventError):
        bus.publish("frame_stats", module="m", pixels=np.zeros(3))
    bus.close()


def test_a_slow_sink_never_blocks_publish_and_drops_are_reported() -> None:
    gate = threading.Event()
    seen: list[dict] = []

    def slow(record: dict) -> None:
        gate.wait(5)
        seen.append(record)

    bus = _bus(CallbackSink(slow), maxsize=3)
    t0 = time.monotonic()
    for i in range(50):
        bus.publish("frame_stats", module="m", frame_index=i, mean=0.0, std=0.0, frames=i)
    assert time.monotonic() - t0 < 0.5  # never waited for the sink
    assert bus.dropped > 0
    gate.set()
    bus.close()
    dropped = [r for r in seen if r["event_type"] == "events_dropped"]
    assert dropped and dropped[0]["payload"]["count"] == bus.dropped


def test_a_failing_sink_is_counted_and_the_others_still_get_events() -> None:
    def boom(_: dict) -> None:
        raise OSError("disk")

    good: list[dict] = []
    bus = _bus(CallbackSink(boom), CallbackSink(good.append))
    bus.publish("module_started", module="m", version="1.0", policy="latest", budget_ms=8.0)
    bus.close()
    assert len(good) == 1
    assert bus.sink_errors == 1


def test_publish_after_close_is_counted_not_raised() -> None:
    bus = _bus()
    bus.close()
    bus.publish("module_started", module="m", version="1", policy="latest", budget_ms=1.0)
    assert bus.dropped == 1


def test_bus_shares_the_writers_identity() -> None:
    out = io.StringIO()
    writer = EventWriter(out, source="iriskey-run", attempt=2)
    bus = EventBus.for_writer(writer)
    bus.publish("module_started", module="m", version="1", policy="latest", budget_ms=1.0)
    bus.close()
    record = json.loads(out.getvalue())
    assert record["run_id"] == writer.run_id and record["attempt"] == 2
    assert record["source"] == "iriskey-run"


# --- JSONL sink ---------------------------------------------------------------------


def test_jsonl_sink_appends_lines_with_owner_only_permissions(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    bus = _bus(JsonlSink(path))
    bus.publish("module_started", module="m", version="1", policy="latest", budget_ms=1.0)
    bus.close()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["event_type"] == "module_started"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlinks and modes")
def test_jsonl_sink_refuses_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "other"
    target.write_text("")
    link = tmp_path / "events.jsonl"
    link.symlink_to(target)
    with pytest.raises(OSError):
        JsonlSink(link)


def test_jsonl_sink_tightens_an_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_text("")
    if os.name == "posix":
        path.chmod(0o644)
    JsonlSink(path).close()
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


# --- review fixes (ISSUE-047) -------------------------------------------------------


def test_huge_integers_are_refused() -> None:
    """A 2048-bit IrisCode packed into one int must not pass (code review M2)."""
    code = int.from_bytes(b"\x01" * 256, "big")
    with pytest.raises(EventError):
        EventWriter(io.StringIO()).emit("camera_stopped", exit_code=0, frames=code)
    EventWriter(io.StringIO()).emit("camera_stopped", exit_code=0, frames=2**63 - 1)


def test_close_never_blocks_on_a_stuck_sink() -> None:
    """Code review M3: close() blocked forever when the queue was full and the sink stuck."""
    stuck = threading.Event()

    def never(_: dict) -> None:
        stuck.wait(10)

    bus = _bus(CallbackSink(never), maxsize=2)
    for i in range(20):
        bus.publish("module_started", module=f"m{i}", version="1", policy="latest", budget_ms=1.0)
    t0 = time.monotonic()
    bus.close(timeout=0.3)
    assert time.monotonic() - t0 < 2.0
    stuck.set()


def test_module_event_types_are_registered_on_the_bus() -> None:
    seen: list[dict] = []
    bus = _bus(CallbackSink(seen.append))
    bus.register("pupil_lost", frozenset({"frames"}))
    bus.register("pupil_lost", frozenset({"frames"}))  # same again: fine
    with pytest.raises(EventError):
        bus.register("pupil_lost", frozenset({"other"}))  # a different schema: refused
    with pytest.raises(EventError):
        bus.register("camera_error", frozenset({"x"}))  # a core event: refused
    bus.publish("pupil_lost", module="m", frames=3)
    with pytest.raises(EventError):
        bus.publish("pupil_lost", module="m", pixels=1)
    bus.close()
    assert seen[0]["payload"] == {"module": "m", "frames": 3}


def test_module_events_are_unknown_to_the_synchronous_writer() -> None:
    with pytest.raises(EventError):
        EventWriter(io.StringIO()).emit("frame_stats", frames=1)


# --- ISSUE-067: a stuck or dead reader of stdout never holds the camera -----------------


def _pipe_writer(**kwargs):  # type: ignore[no-untyped-def]
    r, w = os.pipe()
    return r, w, EventWriter(os.fdopen(w, "w", encoding="utf-8"), source="t", **kwargs)


def test_a_reader_that_stops_reading_blocks_an_event_only_for_a_short_time() -> None:
    r, _w, writer = _pipe_writer(stall_s=0.3)
    t0 = time.monotonic()
    for _ in range(3000):  # about 0.9 MB: far more than any pipe buffer
        writer.emit("camera_error", reason="x" * 100, error="y" * 100)
    took = time.monotonic() - t0
    assert took < 5.0
    assert writer.stalled and writer.failed_writes > 0  # dropped events are counted
    # The reader comes back: the queued events arrive, whole and in order.
    chunks: list[bytes] = []
    done = threading.Event()

    def drain() -> None:
        while not done.is_set():
            chunks.append(os.read(r, 65536))

    t = threading.Thread(target=drain, daemon=True)
    t.start()
    assert writer.flush(10.0) and not writer.stalled
    writer.emit("camera_stopped", exit_code=0, frames=1)
    deadline = time.monotonic() + 5
    while b"camera_stopped" not in b"".join(chunks) and time.monotonic() < deadline:
        time.sleep(0.01)
    done.set()
    lines = b"".join(chunks).decode().strip().split("\n")
    assert json.loads(lines[-1])["event_type"] == "camera_stopped"
    assert all(json.loads(x)["schema"] == SCHEMA for x in lines)


def test_an_event_is_on_the_stream_when_emit_returns() -> None:
    r, _w, writer = _pipe_writer()
    for i in range(50):
        writer.emit("events_dropped", count=i)
        assert json.loads(os.read(r, 65536))["payload"] == {"count": i}


def test_a_closed_reader_is_counted_and_never_raises() -> None:
    r, _w, writer = _pipe_writer()
    os.close(r)
    writer.emit("events_dropped", count=1)
    writer.emit("events_dropped", count=2)
    assert writer.failed_writes == 2 and not writer.stalled
