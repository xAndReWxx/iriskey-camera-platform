"""P4-T2: ModuleRunner isolation and budgets (fault injection).

A module that raises, hangs, overruns its budget or emits a forbidden event is stopped
with ``module_failed``; the camera (CaptureManager on a SyntheticSource) keeps running.
Evidence: synthetic.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Iterator

import numpy as np
import pytest

from iriskey.camera.capture import CaptureManager
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.bus import FrameBus
from iriskey.core.events import CallbackSink, EventBus
from iriskey.core.frame import Frame
from iriskey.core.module import ModuleEvent, ModuleManifest, VisionModule
from iriskey.core.module_runner import ModuleRunner
from iriskey.modules.frame_stats import FrameStats


def _manifest(name: str, **kw: object) -> ModuleManifest:
    return ModuleManifest(name=name, version="1.0", emits={"tick": frozenset({"n"})}, **kw)


class Crash(VisionModule):
    manifest = _manifest("crash")

    def process(self, frame: Frame) -> Iterable[ModuleEvent]:
        if frame.index >= 3:
            raise RuntimeError("/secret/path in a message")
        return ()


class Hang(VisionModule):
    manifest = _manifest("hang", budget_ms=1.0)
    release = threading.Event()

    def process(self, frame: Frame) -> Iterable[ModuleEvent]:
        Hang.release.wait(10)
        return ()


class Slow(VisionModule):
    manifest = _manifest("slow", budget_ms=1.0)

    def process(self, frame: Frame) -> Iterable[ModuleEvent]:
        time.sleep(0.004)
        return ()


class Leaky(VisionModule):
    manifest = _manifest("leaky")

    def process(self, frame: Frame) -> Iterator[ModuleEvent]:
        yield ModuleEvent("tick", {"n": frame.pixels})  # type: ignore[dict-item]


class Undeclared(VisionModule):
    manifest = _manifest("undeclared")

    def process(self, frame: Frame) -> Iterator[ModuleEvent]:
        yield ModuleEvent("camera_error", {"reason": "spoofed"})


class Camera:
    """A running CaptureManager on a synthetic real-time source, plus an event log."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.bus_events = EventBus([CallbackSink(self.events.append)], source="test")
        self.source = SyntheticSource(64, 48, 200.0, realtime=True)
        self.manager = CaptureManager(self.source, FrameBus())

    def __enter__(self) -> Camera:
        self.source.start()
        self.manager.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.manager.stop()
        self.source.stop()
        self.bus_events.close()

    def types(self) -> list[str]:
        self.bus_events.close()
        # by time stamp: core events may overtake queued module events (docs/events.md)
        return [e["event_type"] for e in sorted(self.events, key=lambda e: e["ts_mono_ns"])]

    def failed(self) -> dict:
        self.bus_events.close()
        return next(e["payload"] for e in self.events if e["event_type"] == "module_failed")


def _wait(cond: object, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():  # type: ignore[operator]
            return
        time.sleep(0.01)
    raise AssertionError("condition not met")


def _camera_keeps_running(cam: Camera) -> None:
    before = cam.manager.stats().frames
    time.sleep(0.1)
    assert cam.manager.running and cam.manager.stats().frames > before


def test_a_working_module_emits_started_events_and_stopped() -> None:
    with Camera() as cam:
        runner = ModuleRunner(FrameStats({"every_n": 5}), cam.manager.bus, cam.bus_events)
        runner.start()
        _wait(lambda: runner.frames >= 20)
        runner.stop()
        assert not runner.failed
        types = cam.types()
    assert types[0] == "module_started"
    assert types[-1] == "module_stopped"
    assert types.count("frame_stats") >= 3
    stats = next(e for e in cam.events if e["event_type"] == "frame_stats")["payload"]
    assert stats["module"] == "frame_stats"
    stopped = cam.events[-1]["payload"]
    assert stopped["frames"] >= 20 and stopped["errors"] == 0
    assert stopped["processing_p95_ms"] is not None


def test_an_exception_stops_the_module_not_the_camera() -> None:
    with Camera() as cam:
        runner = ModuleRunner(Crash(), cam.manager.bus, cam.bus_events)
        runner.start()
        _wait(lambda: runner.failed)
        _camera_keeps_running(cam)
        runner.stop()
        failed = cam.failed()
    assert failed["reason"] == "exception"
    assert failed["error"] == "RuntimeError"  # class only: no message, no paths
    assert failed["module"] == "crash"


def test_a_hang_is_detected_by_the_watchdog() -> None:
    Hang.release.clear()
    with Camera() as cam:
        runner = ModuleRunner(Hang(), cam.manager.bus, cam.bus_events, hang_timeout_s=0.2)
        runner.start()
        _wait(lambda: runner.failed)
        _camera_keeps_running(cam)
        t0 = time.monotonic()
        runner.stop(timeout=0.2)  # does not wait for the stuck thread
        assert time.monotonic() - t0 < 1.0
        Hang.release.set()
        assert cam.failed()["reason"] == "hang"


def test_repeated_budget_overruns_stop_the_module() -> None:
    with Camera() as cam:
        runner = ModuleRunner(Slow(), cam.manager.bus, cam.bus_events, overrun_limit=5)
        runner.start()
        _wait(lambda: runner.failed)
        _camera_keeps_running(cam)
        runner.stop()
        assert cam.failed()["reason"] == "budget"


@pytest.mark.parametrize("module", [Leaky, Undeclared])
def test_a_forbidden_event_stops_the_module_and_is_not_published(module: type) -> None:
    with Camera() as cam:
        runner = ModuleRunner(module(), cam.manager.bus, cam.bus_events)
        runner.start()
        _wait(lambda: runner.failed)
        runner.stop()
        types = cam.types()
        assert cam.failed()["reason"] == "bad_event"
    assert "camera_error" not in types
    assert "tick" not in types


def test_stop_unsubscribes_from_the_bus() -> None:
    bus = FrameBus()
    events = EventBus([], source="test")
    runner = ModuleRunner(FrameStats(), bus, events)
    runner.start()
    assert len(bus.stats()) == 1
    runner.stop()
    assert len(bus.stats()) == 0
    bus.publish(Frame(0, 1, np.zeros((4, 4), np.uint8), {}))  # nobody listening: fine
    events.close()


def test_start_twice_is_refused() -> None:
    events = EventBus([], source="test")
    runner = ModuleRunner(FrameStats(), FrameBus(), events)
    runner.start()
    with pytest.raises(RuntimeError):
        runner.start()
    runner.stop()
    events.close()


class Unhashable(VisionModule):
    manifest = _manifest("unhashable")

    def process(self, frame: Frame) -> Iterator[ModuleEvent]:
        yield ModuleEvent(["tick"], {})  # type: ignore[arg-type]


def test_a_malformed_event_object_fails_the_module_instead_of_killing_the_thread() -> None:
    """ISSUE-047: an unhashable event_type raised outside any try: no module_failed."""
    with Camera() as cam:
        runner = ModuleRunner(Unhashable(), cam.manager.bus, cam.bus_events)
        runner.start()
        _wait(lambda: runner.failed)
        runner.stop()
        assert cam.failed()["reason"] == "bad_event"


class Chatty(VisionModule):
    manifest = _manifest("chatty")

    def process(self, frame: Frame) -> Iterator[ModuleEvent]:
        for i in range(50):
            yield ModuleEvent("tick", {"n": i})
        if frame.index >= 5:
            raise RuntimeError("after flooding")


def test_module_failed_survives_a_flood_of_module_events() -> None:
    """Architecture review: lifecycle events must never be dropped behind data events."""
    gate = threading.Event()
    seen: list[dict] = []

    def slow(record: dict) -> None:
        gate.wait(5)
        seen.append(record)

    events = EventBus([CallbackSink(slow)], source="test", maxsize=8)
    source = SyntheticSource(32, 24, 200.0, realtime=True)
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    runner = ModuleRunner(Chatty(), manager.bus, events)
    runner.start()
    try:
        _wait(lambda: runner.failed)
    finally:
        runner.stop()
        manager.stop()
        source.stop()
        gate.set()
        events.close()
    types = [r["event_type"] for r in seen]
    assert events.dropped > 0  # data events were dropped ...
    assert "module_started" in types and "module_failed" in types  # ... lifecycle never
    assert "events_dropped" in types


class SeesContext(VisionModule):
    manifest = _manifest("sees_context")
    got: list = []

    def open(self, ctx: object) -> None:
        SeesContext.got.append(ctx)

    def process(self, frame: Frame) -> Iterable[ModuleEvent]:
        return ()


def test_open_gets_the_stream_context_before_frames() -> None:
    from iriskey.core.module import ModuleContext

    SeesContext.got.clear()
    ctx = ModuleContext(width=64, height=48, fps=200.0, profile="synthetic")
    with Camera() as cam:
        runner = ModuleRunner(SeesContext(), cam.manager.bus, cam.bus_events, context=ctx)
        runner.start()
        _wait(lambda: runner.frames > 2)
        runner.stop()
    assert SeesContext.got == [ctx]


def test_a_module_that_hangs_during_stop_is_reported() -> None:
    """ISSUE-047 (L3): stop() returned with neither module_failed nor module_stopped."""
    Hang.release.clear()
    with Camera() as cam:
        runner = ModuleRunner(Hang(), cam.manager.bus, cam.bus_events, hang_timeout_s=30)
        runner.start()
        _wait(lambda: runner._busy_since is not None)
        runner.stop(timeout=0.2)
        Hang.release.set()
        failed = cam.failed()
    assert failed["reason"] == "hang"
