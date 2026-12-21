"""P8-T1: stimulus controller for the visible indicator / PLR LED (Sprint 11).

The LED is on BCM 27 (``STIMULUS_PINS``, A22), through a resistor, **visible light
only** (A5), never IR. Limits are constants in this file, **not configurable**
(P8 gate: "limits not overridable by config"):

- flash length ``FLASH_MIN_S``..``FLASH_MAX_S`` (20 ms .. 1 s);
- flash onsets at least ``MIN_ONSET_INTERVAL_S`` (0.4 s) apart: below 3 Hz at any
  time (photosensitive epilepsy guidance keeps flashing under 3 per second);
- at most ``MAX_FLASHES`` flashes per controller (one session) and at most
  ``MAX_ON_FRACTION`` of any ``WINDOW_S`` on;
- a watchdog thread switches the LED off at the end of each flash even if the caller
  hangs; ``close()`` (also at exit) switches it off and releases the pin; a GPIO error
  stops the controller for good (``stimulus_fault``).

``flash()`` returns the monotonic time (ns) of the on write: the PLR analysis needs
the stimulus onset on the same clock as the frames (``SensorTimestamp`` is
CLOCK_MONOTONIC on the Pi; P2-T5 measures the LED-to-frame delay). Events
(``on_event``, outside the lock): ``stimulus_on`` (flash_ms), ``stimulus_off``
(reason), ``stimulus_refused`` (reason), ``stimulus_fault`` (reason).
"""

from __future__ import annotations

import atexit
import math
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Mapping

from iriskey.gpio.port import STIMULUS_PINS, GpioOutput, OutputBackend

FLASH_MIN_S = 0.02
FLASH_MAX_S = 1.0
MIN_ONSET_INTERVAL_S = 0.4  # < 3 Hz with margin (2.5 Hz at most)
MAX_FLASHES = 50
WINDOW_S = 10.0
MAX_ON_FRACTION = 0.3

EventSink = Callable[[str, Mapping[str, object]], None]


class StimulusError(RuntimeError):
    """A flash was refused (limits, state) or the controller is stopped."""


_LIVE: weakref.WeakSet[StimulusController] = weakref.WeakSet()
_registered = False
_reg_lock = threading.Lock()


def _close_all() -> None:
    for c in list(_LIVE):
        c.close()


def build_stimulus(
    backend: OutputBackend,
    pin: int = 27,
    *,
    on_event: EventSink | None = None,
    clock_ns: Callable[[], int] = time.monotonic_ns,
) -> StimulusController:
    """The stimulus LED on its role's pin (BCM 27 only)."""
    output = GpioOutput(backend, pin, STIMULUS_PINS)
    try:
        return StimulusController(output, on_event=on_event, clock_ns=clock_ns)
    except BaseException:
        output.close()
        raise


class StimulusController:
    def __init__(
        self,
        output: GpioOutput,
        *,
        on_event: EventSink | None = None,
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        global _registered
        if output.pin not in STIMULUS_PINS:
            raise StimulusError("the stimulus drives only the stimulus pin")
        self._out = output
        self._emit_cb = on_event
        self._clock = clock_ns
        self._cond = threading.Condition()
        self._events: list[tuple[str, dict[str, object]]] = []
        self.state = "ready"  # ready | on | stopped | closed
        self._off_at = 0
        self._last_onset: int | None = None
        self._flashes = 0
        self._history: deque[tuple[int, int]] = deque()  # (on_ns, off_ns)
        self.onsets_ns: list[int] = []
        self._thread = threading.Thread(target=self._watch, name="iriskey-stimulus")
        self._thread.daemon = True  # backstop: close() stops it (A10)
        self._thread.start()
        _LIVE.add(self)
        with _reg_lock:
            if not _registered:
                atexit.register(_close_all)
                _registered = True

    def flash(self, seconds: float) -> int:
        """Switch the LED on for ``seconds``; returns the onset (monotonic ns)."""
        try:
            with self._cond:
                self._check(seconds)
                now = self._clock()
                self.state = "on"
                self._off_at = now + int(float(seconds) * 1e9)
                try:
                    self._out.on()
                except BaseException as exc:
                    self._off_or_stop("error")
                    if isinstance(exc, Exception):
                        self._stop("on_write")
                        self._refuse("error")
                    raise
                onset = self._clock()
                self._last_onset = onset
                self._flashes += 1
                self._history.append((onset, self._off_at))
                self.onsets_ns.append(onset)
                self._events.append(("stimulus_on", {"flash_ms": round(float(seconds) * 1e3)}))
                self._cond.notify_all()
                return onset
        finally:
            self._flush()

    def off(self) -> None:
        with self._cond:
            if self.state == "on":
                self._off_or_stop("requested")
        self._flush()

    def close(self) -> None:
        with self._cond:
            if self.state == "closed":
                return
            if self.state == "on":
                self._off_or_stop("close")
            self.state = "closed"
            self._cond.notify_all()
        self._flush()
        try:
            self._out.close()
        except Exception:  # noqa: S110 - a visible LED; the pin is released at exit anyway
            pass
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout=2.0)

    @property
    def is_on(self) -> bool:
        return self.state == "on"

    # --- internals (lock held) ----------------------------------------------------

    def _check(self, seconds: object) -> None:
        if self.state != "ready":
            self._refuse(f"state_{self.state}")
        if isinstance(seconds, bool) or not isinstance(seconds, int | float):
            self._refuse("bad_duration")
        if not math.isfinite(seconds) or not FLASH_MIN_S <= seconds <= FLASH_MAX_S:  # type: ignore[operator,arg-type]
            self._refuse("flash_length")
        now = self._clock()
        if self._last_onset is not None and now - self._last_onset < MIN_ONSET_INTERVAL_S * 1e9:
            self._refuse("rate")  # never 3 Hz or faster
        if self._flashes >= MAX_FLASHES:
            self._refuse("max_flashes")
        start = now - int(WINDOW_S * 1e9)
        on = sum(min(e, now) - max(s, start) for s, e in self._history if e > start)
        if on + float(seconds) * 1e9 > MAX_ON_FRACTION * WINDOW_S * 1e9:  # type: ignore[arg-type]
            self._refuse("on_fraction")

    def _off_or_stop(self, reason: str) -> None:
        now = self._clock()
        if self._history and self._history[-1][1] > now:
            s, _ = self._history[-1]
            self._history[-1] = (s, now)
        try:
            self._out.off()
        except Exception:
            self._stop("off_write")
            return
        if self.state == "on":
            self.state = "ready"
        self._events.append(("stimulus_off", {"reason": reason}))
        self._cond.notify_all()

    def _stop(self, reason: str) -> None:
        self.state = "stopped"
        self._events.append(("stimulus_fault", {"reason": reason}))
        try:
            self._out.close()  # one more try to drive it low and release it
        except Exception:  # noqa: S110 - nothing more to do (visible LED)
            pass

    def _refuse(self, reason: str) -> None:
        self._events.append(("stimulus_refused", {"reason": reason}))
        raise StimulusError(f"stimulus refused: {reason}")

    def _flush(self) -> None:
        with self._cond:
            events, self._events = self._events, []
        for name, fields in events:
            if self._emit_cb is None:
                continue
            try:
                self._emit_cb(name, fields)
            except Exception:  # noqa: S110 - a sink never blocks the off path
                pass

    def _watch(self) -> None:
        while True:
            with self._cond:
                if self.state in ("closed", "stopped"):
                    break
                if self.state == "on":
                    now = self._clock()
                    if now >= self._off_at:
                        self._off_or_stop("end")
                    else:
                        self._cond.wait(min(0.01, (self._off_at - now) / 1e9))
                else:
                    self._cond.wait(0.5)
            self._flush()
