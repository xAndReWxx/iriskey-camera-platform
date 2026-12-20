"""``ModuleRunner`` (P4-T2): runs one ``VisionModule`` beside the camera, isolated.

Each module gets its own FrameBus subscription (its manifest's policy and queue) and
its own thread. The capture loop only offers frames to the bus, which never blocks, so
nothing a module does can slow or stop the camera. The runner stops the module, and
emits ``module_failed``, when it:

- raises (``exception``; the event names the exception class only, never its text:
  messages can hold paths or values);
- hangs: one ``process()`` call longer than ``hang_timeout_s`` (``hang``), found by a
  watchdog thread. Python cannot kill a thread: the stuck thread is left behind
  (daemon) and its later results are ignored; the process restart path (A12) is the
  final remedy if it holds resources;
- overruns its budget (``manifest.budget_ms``) on ``overrun_limit`` frames in a row
  (``budget``);
- emits an event it did not declare, or one the schema refuses, e.g. with an image
  in it (``bad_event``): the event is not published.

Events go through the ``EventBus`` (never the synchronous writer); the runner adds the
field ``module`` to every module event.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Mapping

import numpy as np

from iriskey.core.bus import BusClosedError, FrameBus, Subscription
from iriskey.core.events import EventBus, EventError
from iriskey.core.module import ModuleContext, VisionModule

GET_TIMEOUT_S = 0.2
TIMING_WINDOW = 1000  # recent frames kept for processing_p95_ms
DEFAULT_OVERRUN_LIMIT = 120  # 2 s at 60 fps


class ModuleRunner:
    def __init__(
        self,
        module: VisionModule,
        bus: FrameBus,
        events: EventBus,
        *,
        hang_timeout_s: float | None = None,
        overrun_limit: int = DEFAULT_OVERRUN_LIMIT,
        clock: Callable[[], int] = time.perf_counter_ns,
        context: ModuleContext | None = None,
    ) -> None:
        if overrun_limit < 1:
            raise ValueError("overrun_limit must be >= 1")
        self.module = module
        self.manifest = module.manifest
        self._bus = bus
        self._events = events
        budget_s = self.manifest.budget_ms / 1000
        self._hang_s = hang_timeout_s if hang_timeout_s is not None else max(1.0, 100 * budget_s)
        if not self._hang_s > 0:
            raise ValueError("hang_timeout_s must be > 0")
        self._budget_ns = int(self.manifest.budget_ms * 1e6)
        self._overrun_limit = overrun_limit
        self._clock = clock
        self._context = context
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sub: Subscription | None = None
        self._worker: threading.Thread | None = None
        self._watchdog: threading.Thread | None = None
        self._busy_since: float | None = None  # time.monotonic() when process() began
        self._times = deque[int](maxlen=TIMING_WINDOW)
        self._in_a_row = 0
        self.frames = 0
        self.events_out = 0
        self.overruns = 0
        self.errors = 0
        self.failed = False
        self.fail_reason: str | None = None

    @property
    def name(self) -> str:
        return self.manifest.name

    # --- lifecycle ----------------------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._worker is not None:
                raise RuntimeError(f"module {self.name} was already started")
            m = self.manifest
            for event_type, fields in m.emits.items():
                self._events.register(event_type, fields)  # EventError: a bad manifest
            self._sub = self._bus.subscribe(f"module:{m.name}", m.policy, m.queue)
            self._worker = threading.Thread(
                target=self._run, name=f"iriskey-module-{m.name}", daemon=True
            )
            self._watchdog = threading.Thread(
                target=self._watch, name=f"iriskey-watchdog-{m.name}", daemon=True
            )
        self._events.publish(
            "module_started",
            module=m.name,
            version=m.version,
            policy=m.policy,
            budget_ms=m.budget_ms,
        )
        self._worker.start()
        self._watchdog.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the module. Waits at most ``timeout`` for a busy ``process()``; a hung
        thread is left behind. Emits ``module_stopped`` unless the module failed."""
        self._stop.set()
        sub = self._sub
        if sub is not None:
            sub.close()
        worker, watchdog = self._worker, self._watchdog
        if worker is None:
            return
        worker.join(timeout)
        if watchdog is not None:
            watchdog.join(timeout)
        if worker.is_alive():
            # Hung during shutdown: report it; the module is not closed (it may still be
            # inside process()). ISSUE-047.
            self._fail("hang", f"did not stop within {timeout:g} s")
            return
        try:
            self.module.close()
        except Exception:  # noqa: BLE001 - counted; stopping must go on
            self.errors += 1
        if not self.failed:
            stats = sub.stats() if sub is not None else None
            self._events.publish(
                "module_stopped",
                module=self.name,
                frames=self.frames,
                events=self.events_out,
                overruns=self.overruns,
                errors=self.errors,
                bus_dropped=stats.dropped if stats is not None else 0,
                processing_p95_ms=self.processing_p95_ms(),
            )

    def processing_p95_ms(self) -> float | None:
        times = list(self._times)
        if not times:
            return None
        return round(float(np.percentile(times, 95)) / 1e6, 3)

    # --- failure ------------------------------------------------------------------------

    def _fail(self, reason: str, error: str | None = None) -> None:
        with self._lock:
            if self.failed:
                return
            self.failed = True
            self.fail_reason = reason
        self._stop.set()
        self._events.publish(
            "module_failed", module=self.name, reason=reason, error=error, frames=self.frames
        )
        sub = self._sub
        if sub is not None:
            sub.close()  # stop queueing frames for a module that will not read them

    def _watch(self) -> None:
        step = min(0.05, self._hang_s / 4)
        while not self._stop.wait(step):
            with self._lock:  # the worker clears _busy_since under the same lock
                since = self._busy_since
                hung = since is not None and time.monotonic() - since > self._hang_s
            if hung:
                self._fail("hang", f"process() longer than {self._hang_s:g} s")
                return

    def _done(self) -> bool:
        """End of one process() call; True if the watchdog already gave up on it."""
        with self._lock:
            self._busy_since = None
            return self.failed

    # --- the module thread --------------------------------------------------------------

    def _run(self) -> None:
        sub = self._sub
        assert sub is not None  # noqa: S101 - set in start()
        if self._context is not None:
            try:
                self.module.open(self._context)
            except Exception as exc:  # noqa: BLE001 - isolate the module from the camera
                self.errors += 1
                self._fail("exception", type(exc).__name__)
                return
        while not self._stop.is_set():
            try:
                frame = sub.get(timeout=GET_TIMEOUT_S)
            except TimeoutError:
                continue
            except BusClosedError:
                return
            with self._lock:
                self._busy_since = time.monotonic()
            t0 = self._clock()
            try:
                results = list(self.module.process(frame))
            except Exception as exc:  # noqa: BLE001 - isolate the module from the camera
                self.errors += 1
                if not self._done():
                    self._fail("exception", type(exc).__name__)
                return
            elapsed = self._clock() - t0
            if self._done():  # the watchdog gave up on this call: ignore its results
                return
            self.frames += 1
            self._times.append(elapsed)
            if elapsed > self._budget_ns:
                self.overruns += 1
                self._in_a_row += 1
                if self._in_a_row >= self._overrun_limit:
                    limit = f"{self._in_a_row} frames over {self.manifest.budget_ms:g} ms"
                    self._fail("budget", limit)
                    return
            else:
                self._in_a_row = 0
            for event in results:
                if not self._publish(event):
                    return

    def _publish(self, event: object) -> bool:
        """Publish one module event; any malformed object fails the module instead of
        killing its thread (ISSUE-047)."""
        try:
            event_type = getattr(event, "event_type", None)
            payload = getattr(event, "payload", None)
            if not isinstance(event_type, str) or not isinstance(payload, Mapping):
                raise TypeError("not a ModuleEvent")
            if event_type not in self.manifest.emits:
                self._fail("bad_event", "event not declared in the manifest")
                return False
            fields = dict(payload.items())
            if "module" in fields:
                raise TypeError("a module must not set the field module")
            self._events.publish(event_type, module=self.name, **fields)
        except (EventError, TypeError):
            self._fail("bad_event", "event refused by the schema")
            return False
        except Exception as exc:  # noqa: BLE001 - e.g. a payload whose items() raises
            self._fail("bad_event", type(exc).__name__)
            return False
        self.events_out += 1
        return True
