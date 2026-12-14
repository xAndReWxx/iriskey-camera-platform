"""SyntheticSource: a deterministic fake camera for tests (evidence type: synthetic).

Timestamps use exact integer maths: frame n of the sensor is at
``start_ts_ns + floor(n * 1e9 / fps)`` with ``fps`` taken as an exact decimal, so
there is no drift over long runs. Images are seeded and reproducible.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from fractions import Fraction

import numpy as np

from iriskey.camera.source import (
    CameraSource,
    EndOfStream,
    SourceInfo,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.core.frame import Frame

_NS_PER_S = 10**9


def _positive_int(name: str, value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a positive int, got {value!r}")
    return value


class SyntheticSource(CameraSource):
    """Deterministic frames with exact sensor timestamps.

    Args:
        width, height: frame size in pixels.
        fps: nominal frame rate (> 0); converted exactly from its decimal form.
        seed: image seed; the same seed gives identical frames.
        start_ts_ns: sensor timestamp of sensor frame 0.
        drop_every: if set (>= 2), every N-th sensor frame (N-1, 2N-1, ...) is dropped,
            which shows as a timestamp gap, like a real dropped frame.
        max_frames: deliver this many frames, then raise EndOfStream (None = endless).
        realtime: if True, read() waits until each frame is due (wall-clock pacing);
            stop() from another thread interrupts the wait.
        clock, sleep: injectable monotonic clock (ns) and sleep, for tests. With the
            default sleep the wait is interruptible by stop().
    """

    def __init__(
        self,
        width: int = 1536,
        height: int = 864,
        fps: float = 120.0,
        *,
        seed: int = 0,
        start_ts_ns: int = 0,
        drop_every: int | None = None,
        max_frames: int | None = None,
        realtime: bool = False,
        clock: Callable[[], int] = time.monotonic_ns,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        width = _positive_int("width", width)
        height = _positive_int("height", height)
        if isinstance(fps, bool) or not isinstance(fps, int | float) or not fps > 0:
            raise ValueError(f"fps must be > 0, got {fps!r}")
        if not isinstance(start_ts_ns, int) or start_ts_ns < 0:
            raise ValueError(f"start_ts_ns must be an int >= 0, got {start_ts_ns!r}")
        if drop_every is not None and (not isinstance(drop_every, int) or drop_every < 2):
            raise ValueError(f"drop_every must be None or an int >= 2, got {drop_every!r}")
        if max_frames is not None and (not isinstance(max_frames, int) or max_frames < 0):
            raise ValueError(f"max_frames must be None or an int >= 0, got {max_frames!r}")

        self._info = SourceInfo(name="synthetic", width=width, height=height, fps=float(fps))
        self._period = Fraction(_NS_PER_S) / Fraction(str(fps))  # exact ns per frame
        self._start_ts_ns = start_ts_ns
        self._drop_every = drop_every
        self._max_frames = max_frames
        self._realtime = realtime
        self._clock = clock
        self._sleep = sleep
        self._base = self._make_base(width, height, seed)
        self._running = False
        self._used = False
        self._stop_event = threading.Event()
        self._sensor_seq = 0  # sensor frames produced, including dropped ones
        self._delivered = 0  # frames returned by read()
        self._t0_ns = 0

    @staticmethod
    def _make_base(width: int, height: int, seed: int) -> np.ndarray:
        rng = np.random.default_rng(seed)
        gradient = np.linspace(0, 160, width, dtype=np.float64)[np.newaxis, :]
        noise = rng.integers(0, 64, size=(height, width))
        return (gradient + noise).clip(0, 255).astype(np.uint8)

    @property
    def info(self) -> SourceInfo:
        return self._info

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        if self._running:
            raise SourceNotStartedError("SyntheticSource is already running")
        if self._used:
            raise SourceNotStartedError("SyntheticSource is single-use; create a new one")
        self._used = True
        self._running = True
        self._t0_ns = self._clock()

    def stop(self) -> None:
        self._used = True  # stop() before start() also uses up the source (ISSUE-016)
        self._running = False
        self._stop_event.set()

    def _wait(self, seconds: float) -> None:
        """Wait, but end early with SourceStoppedError if stop() is called."""
        if self._sleep is not None:
            self._sleep(seconds)
            stopped = self._stop_event.is_set()
        else:
            stopped = self._stop_event.wait(seconds)
        if stopped:
            raise SourceStoppedError("source stopped while waiting for a frame")

    def _offset_ns(self, sensor_seq: int) -> int:
        return int(sensor_seq * self._period)  # floor for non-negative values

    def _is_dropped(self, sensor_seq: int) -> bool:
        return self._drop_every is not None and sensor_seq % self._drop_every == (
            self._drop_every - 1
        )

    def read(self, timeout: float | None = None) -> Frame:
        if not self._running:
            raise SourceNotStartedError("call start() before read()")
        if self._max_frames is not None and self._delivered >= self._max_frames:
            raise EndOfStream
        while self._is_dropped(self._sensor_seq):
            self._sensor_seq += 1
        seq = self._sensor_seq
        offset = self._offset_ns(seq)
        if self._realtime:
            wait_ns = self._t0_ns + offset - self._clock()
            if wait_ns > 0:
                if timeout is not None and wait_ns > timeout * _NS_PER_S:
                    # Wait the timeout first (a retry loop must not spin), then give up;
                    # the frame is not consumed (ISSUE-021).
                    self._wait(timeout)
                    raise TimeoutError("next synthetic frame is not due within the timeout")
                self._wait(wait_ns / _NS_PER_S)
        ts = self._start_ts_ns + offset
        pixels = np.roll(self._base, seq % self._info.width, axis=1)
        pixels.setflags(write=False)
        frame = Frame(
            index=self._delivered,
            sensor_ts_ns=ts,
            pixels=pixels,
            metadata={"SensorTimestamp": ts, "Synthetic": True},
        )
        self._sensor_seq += 1
        self._delivered += 1
        return frame
