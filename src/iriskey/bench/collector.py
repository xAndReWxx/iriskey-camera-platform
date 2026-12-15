"""Bounded per-frame timing collector for benchmarks (P2-T1; reused by P2-T6 and G1).

Runs as the CaptureManager's ``on_frame`` hook on the capture thread, so it does very
little: it stores the sensor timestamp, the delivery delay and ``FrameDuration`` into
preallocated numpy arrays (fixed memory: a long soak never grows RSS) and counts what
did not fit. It keeps numbers only, never pixels.

Measurement window: frames are ignored until ``arm()`` and after ``disarm()``, so the
caller can leave encoder start and stop out of the measurement; after arming,
``warmup_ns`` of sensor time is skipped as well.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import numpy as np

from iriskey.core.frame import Frame

CONTROL_KEYS = ("ExposureTime", "AnalogueGain", "LensPosition")


class TimingCollector:
    def __init__(
        self,
        capacity: int,
        *,
        warmup_ns: int = 0,
        clock: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 2:
            raise ValueError("capacity must be an int >= 2")
        if warmup_ns < 0:
            raise ValueError("warmup_ns must be >= 0")
        self._clock = clock
        self._warmup_ns = warmup_ns
        self._armed = threading.Event()
        self._first_ts: int | None = None
        self._stamps = np.zeros(capacity, dtype=np.int64)
        self._delays = np.zeros(capacity, dtype=np.int64)
        self._durations = np.zeros(capacity, dtype=np.float64)
        self._has_duration = np.zeros(capacity, dtype=bool)
        self._count = 0
        self.overflow = 0
        self.controls: dict[str, float] = {}

    def arm(self) -> None:
        self._armed.set()

    def disarm(self) -> None:
        self._armed.clear()

    def __call__(self, frame: Frame) -> None:
        now = self._clock()
        if not self._armed.is_set():
            return
        ts = frame.sensor_ts_ns
        if self._first_ts is None:
            self._first_ts = ts
        if ts - self._first_ts < self._warmup_ns:
            return
        i = self._count
        if i >= len(self._stamps):
            self.overflow += 1
            return
        self._stamps[i] = ts
        self._delays[i] = now - ts
        m = frame.metadata
        duration = m.get("FrameDuration")
        if duration is not None:
            self._durations[i] = float(duration)
            self._has_duration[i] = True
        if not self.controls:
            self.controls = {k: round(float(m[k]), 3) for k in CONTROL_KEYS if k in m}
        self._count = i + 1

    @property
    def count(self) -> int:
        return self._count

    def stamps(self) -> np.ndarray:
        """Collected sensor timestamps (ns); read after the capture thread stopped."""
        return self._stamps[: self._count].copy()

    def delays(self) -> np.ndarray:
        """``clock() - sensor_ts_ns`` at delivery (ns), per collected frame."""
        return self._delays[: self._count].copy()

    def durations_us(self) -> np.ndarray:
        n = self._count
        return self._durations[:n][self._has_duration[:n]].copy()
