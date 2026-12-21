"""P8-T1: stimulus controller for the visible indicator / PLR LED (Sprint 11).

The LED is on BCM 27 (``STIMULUS_PINS``, A22), through a resistor, **visible light
only** (A5), never IR. Limits are constants in this file, **not configurable**
(P8 gate: "limits not overridable by config"):

- flash length ``FLASH_MIN_S``..``FLASH_MAX_S`` (20 ms .. 1 s);
- flash onsets at least ``MIN_ONSET_INTERVAL_S`` (0.4 s) apart: below 3 Hz at any
  time (photosensitive epilepsy guidance keeps flashing under 3 per second);
- at most ``MAX_FLASHES`` flashes per process and at most ``MAX_ON_FRACTION`` of any
  ``WINDOW_S`` on.

The limits are kept **per pin for the whole process** (code review: a new controller
must not start with an empty history, or build/flash/close loops could flash fast).
The limits and the watchdog always use ``time.monotonic_ns`` (``clock_ns`` exists for
tests only). A watchdog thread switches the LED off at the end of each flash; a flash
is refused if the watchdog is not running. Events go to a separate delivery thread
through a bounded queue, so a slow sink never delays an off. ``close()`` (also at exit)
switches the LED off and releases the pin; a GPIO error stops the controller for good
(``stimulus_fault``). After ``kill -9`` during a flash the LED stays on (GPIO lines keep
their level on this Pi, ISSUE-059): use a driver with a hardware time limit for the
LED too.

``flash()`` returns the monotonic time (ns) of the on write and, with a
``ResultsChannel``, puts ``(onset_ns, flash_ms)`` into its ``stimulus_onset`` lane: the
PLR analysis needs the onset on the frames' clock (``SensorTimestamp`` is
CLOCK_MONOTONIC on the Pi; P2-T5 measures the LED-to-frame delay). Events
(``on_event``): ``stimulus_on`` (flash_ms), ``stimulus_off`` (reason),
``stimulus_refused`` (reason), ``stimulus_fault`` (reason).
"""

from __future__ import annotations

import atexit
import math
import queue
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Mapping

from iriskey.core.results import ResultsChannel
from iriskey.gpio.port import STIMULUS_PINS, GpioOutput, OutputBackend

FLASH_MIN_S = 0.02
FLASH_MAX_S = 1.0
MIN_ONSET_INTERVAL_S = 0.4  # < 3 Hz with margin (2.5 Hz at most)
MAX_FLASHES = 50
WINDOW_S = 10.0
MAX_ON_FRACTION = 0.3
EVENT_QUEUE = 64
ONSET_LANE = "stimulus_onset"

EventSink = Callable[[str, Mapping[str, object]], None]


class StimulusError(RuntimeError):
    """A flash was refused (limits, state) or the controller is stopped."""


class _PinHistory:
    """Per pin, for the whole process: last onset, flash count, on intervals."""

    def __init__(self) -> None:
        self.last_onset: int | None = None
        self.flashes = 0
        self.intervals: deque[list[int]] = deque()  # [on_ns, off_ns]


_HISTORY: dict[int, _PinHistory] = {}
_LIVE: weakref.WeakSet[StimulusController] = weakref.WeakSet()
_registered = False
_reg_lock = threading.Lock()


def _close_all() -> None:
    for c in list(_LIVE):
        c.close()


def build_stimulus(
    backend: OutputBackend,
    pin: int = min(STIMULUS_PINS),
    *,
    on_event: EventSink | None = None,
    results: ResultsChannel | None = None,
    clock_ns: Callable[[], int] = time.monotonic_ns,
) -> StimulusController:
    """The stimulus LED on its role's pin (BCM 27 only). ``clock_ns``: tests only."""
    output = GpioOutput(backend, pin, STIMULUS_PINS)
    try:
        return StimulusController(output, on_event=on_event, results=results, clock_ns=clock_ns)
    except BaseException:
        output.close()
        raise


class StimulusController:
    def __init__(
        self,
        output: GpioOutput,
        *,
        on_event: EventSink | None = None,
        results: ResultsChannel | None = None,
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        global _registered
        if output.pin not in STIMULUS_PINS:
            raise StimulusError("the stimulus drives only the stimulus pin")
        self._out = output
        self._emit_cb = on_event
        self._results = results
        self._clock = clock_ns
        self._cond = threading.Condition()
        self._events: queue.Queue[tuple[str, dict[str, object]] | None] = queue.Queue(EVENT_QUEUE)
        self.events_dropped = 0
        with _reg_lock:
            self._hist = _HISTORY.setdefault(output.pin, _PinHistory())
        self.state = "ready"  # ready | on | stopped | closed
        self._off_at = 0
        self._thread = threading.Thread(target=self._watch, name="iriskey-stimulus")
        self._thread.daemon = True  # backstop: close() stops it (A10)
        self._thread.start()
        self._sender = threading.Thread(target=self._deliver, name="iriskey-stimulus-events")
        self._sender.daemon = True
        self._sender.start()
        _LIVE.add(self)
        with _reg_lock:
            if not _registered:
                atexit.register(_close_all)
                _registered = True

    @property
    def onsets_ns(self) -> list[int]:
        """Onsets of this pin's flashes in this process (a copy)."""
        with self._cond:
            return [iv[0] for iv in self._hist.intervals]

    def flash(self, seconds: float) -> int:
        """Switch the LED on for ``seconds``; returns the onset (monotonic ns)."""
        with self._cond:
            self._check(seconds)
            now = self._clock()
            # Recorded before the write: an interrupt after it still counts the flash.
            self.state = "on"
            self._off_at = now + int(float(seconds) * 1e9)
            self._hist.last_onset = now
            self._hist.flashes += 1
            self._hist.intervals.append([now, self._off_at])
            try:
                self._out.on()
            except BaseException as exc:
                self._off_or_stop("error")
                if isinstance(exc, Exception):
                    self._stop("on_write")
                    self._refuse("error")
                raise
            onset = self._clock()
            self._hist.last_onset = onset
            self._hist.intervals[-1][0] = onset
            self._queue("stimulus_on", {"flash_ms": round(float(seconds) * 1e3)})
            self._cond.notify_all()
        if self._results is not None:
            self._results.put(ONSET_LANE, (onset, round(float(seconds) * 1e3)))
        return onset

    def off(self) -> None:
        with self._cond:
            if self.state == "on":
                self._off_or_stop("requested")

    def close(self) -> None:
        with self._cond:
            if self.state == "closed":
                return
            if self.state == "on":
                self._off_or_stop("close")
            self.state = "closed"
            self._cond.notify_all()
        try:
            self._out.close()
        except Exception:  # noqa: S110 - a visible LED; the pin is released at exit anyway
            pass
        self._queue_end()
        if threading.current_thread() not in (self._thread, self._sender):
            self._thread.join(timeout=2.0)
            self._sender.join(timeout=2.0)

    @property
    def is_on(self) -> bool:
        return self.state == "on"

    # --- internals (lock held) ----------------------------------------------------

    def _check(self, seconds: object) -> None:
        if self.state != "ready":
            self._refuse(f"state_{self.state}")
        if not self._thread.is_alive():
            self._refuse("watchdog_dead")
        if isinstance(seconds, bool) or not isinstance(seconds, int | float):
            self._refuse("bad_duration")
        if not math.isfinite(seconds) or not FLASH_MIN_S <= seconds <= FLASH_MAX_S:  # type: ignore[operator,arg-type]
            self._refuse("flash_length")
        now = self._clock()
        last = self._hist.last_onset
        if last is not None and now - last < MIN_ONSET_INTERVAL_S * 1e9:
            self._refuse("rate")  # never 3 Hz or faster, across controllers too
        if self._hist.flashes >= MAX_FLASHES:
            self._refuse("max_flashes")
        start = now - int(WINDOW_S * 1e9)
        on = sum(min(e, now) - max(s, start) for s, e in self._hist.intervals if e > start)
        if on + float(seconds) * 1e9 > MAX_ON_FRACTION * WINDOW_S * 1e9:  # type: ignore[arg-type]
            self._refuse("on_fraction")

    def _off_or_stop(self, reason: str) -> None:
        now = self._clock()
        if self._hist.intervals and self._hist.intervals[-1][1] > now:
            self._hist.intervals[-1][1] = now
        try:
            self._out.off()
        except Exception:
            self._stop("off_write")
            return
        if self.state == "on":
            self.state = "ready"
        if self._hist.intervals:  # the real off time (a late watchdog counts too)
            self._hist.intervals[-1][1] = max(self._hist.intervals[-1][0], now)
        self._queue("stimulus_off", {"reason": reason})
        self._cond.notify_all()

    def _stop(self, reason: str) -> None:
        self.state = "stopped"
        self._queue("stimulus_fault", {"reason": reason})
        try:
            self._out.close()  # one more try to drive it low and release it
        except Exception:  # noqa: S110 - nothing more to do (visible LED)
            pass

    def _refuse(self, reason: str) -> None:
        self._queue("stimulus_refused", {"reason": reason})
        raise StimulusError(f"stimulus refused: {reason}")

    def _queue(self, name: str, fields: dict[str, object]) -> None:
        try:
            self._events.put_nowait((name, fields))
        except queue.Full:
            self.events_dropped += 1

    def _queue_end(self) -> None:
        try:
            self._events.put(None, timeout=0.5)
        except queue.Full:
            pass

    def _deliver(self) -> None:
        """The only thread that calls the sink: a slow sink never delays an off."""
        while True:
            item = self._events.get()
            if item is None:
                return
            if self._emit_cb is None:
                continue
            try:
                self._emit_cb(*item)
            except Exception:  # noqa: S110 - a sink never blocks the off path
                pass

    def _watch(self) -> None:
        with self._cond:
            while self.state not in ("closed", "stopped"):
                if self.state == "on":
                    now = self._clock()
                    if now >= self._off_at:
                        self._off_or_stop("end")
                    else:
                        self._cond.wait(min(0.01, (self._off_at - now) / 1e9))
                else:
                    self._cond.wait(0.5)
