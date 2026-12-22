"""RawBurstRecorder: raw Y + metadata at full rate, as short bursts (D16, P1-T6).

Raw Y at 120 fps is ~159 MB/s; the SD card writes ~19 MB/s. So a burst is held in RAM
and written to the card in the background:

1. ``start(seconds)`` subscribes a ``fifo`` queue on the FrameBus, sized for the whole
   burst (at most ``max_ram_bytes``, default 1 GiB), and checks free disk space first.
2. A timer closes the subscription after ``seconds``: the queue then holds the rest.
3. A writer thread drains the queue into a recording (``core.recording`` format,
   ``.partial`` until it is complete) while frames still arrive. It syncs every 16 MB:
   a large dirty cache made every other SD writer (the video) wait seconds at the final
   flush, which stopped the camera pipeline (ISSUE-023).

**Recorder drops** are frames the queue refused (bus ``dropped_new``); the target is 0.
**Sensor gaps** (late or skipped sensor frames, ISSUE-015) are counted separately from
``sensor_ts_ns``. One burst at a time. A write error (disk full) closes the subscription
at once, frees the queued frames and keeps the ``.partial`` recording.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from pathlib import Path

from iriskey.camera.source import SourceInfo
from iriskey.core.bus import FrameBus, Subscription
from iriskey.core.frame import GAP_FACTOR
from iriskey.core.recording import ReplayWriter, error_text
from iriskey.sinks.datadir import DataDir

DEFAULT_MAX_SECONDS = 5.0  # D16
DEFAULT_MAX_RAM = 1024**3  # bytes; Pi 4 has 4 GB
INDEX_BYTES_PER_FRAME = 2048  # generous estimate of one metadata line
SIZING_MARGIN = 1.1  # frames planned above seconds * fps
SYNC_EVERY = 16 * 1024 * 1024  # keep the kernel's dirty cache small (ISSUE-023)


class BurstBusyError(RuntimeError):
    """A burst is still recording or being written."""


@dataclass(frozen=True)
class BurstResult:
    name: str
    path: Path  # the final recording, or the ``.partial`` directory if it failed
    complete: bool  # renamed to its final name
    frames_written: int
    recorder_drops: int  # frames the RAM queue refused (target: 0)
    sensor_gaps: int  # sensor intervals > GAP_FACTOR frame periods
    sensor_seconds: float  # first to last written sensor timestamp
    ended_early: bool  # the subscription ended before the timer (stop(), capture ended)
    max_queued_bytes: int
    error: str | None  # type and message only; never frame data
    last_ts_ns: int | None = None  # sensor time of the last written frame


class Burst:
    """Handle of one running burst."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._done = threading.Event()
        self._result: BurstResult | None = None
        self._sub: Subscription | None = None

    def wait(self, timeout: float | None = None) -> BurstResult:
        if not self._done.wait(timeout):
            raise TimeoutError(f"burst {self.name} is still being written")
        assert self._result is not None  # noqa: S101 - set before _done
        return self._result

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def stop(self) -> None:
        """End the capture part now; frames already queued are still written."""
        if self._sub is not None:
            self._sub.close()


class RawBurstRecorder:
    def __init__(
        self,
        bus: FrameBus,
        data_dir: DataDir,
        info: SourceInfo,
        *,
        max_seconds: float = DEFAULT_MAX_SECONDS,
        max_ram_bytes: int = DEFAULT_MAX_RAM,
        profile: str = "",
    ) -> None:
        if not 0 < max_seconds <= 60:
            raise ValueError("max_seconds must be in (0, 60]")
        if (
            isinstance(max_ram_bytes, bool)
            or not isinstance(max_ram_bytes, int)
            or max_ram_bytes < 1
        ):
            raise ValueError("max_ram_bytes must be an int >= 1")
        self._bus = bus
        self._data = data_dir
        self._info = info
        self._max_seconds = float(max_seconds)
        self._max_ram = max_ram_bytes
        self._profile = profile
        self._lock = threading.Lock()
        self._current: Burst | None = None
        self._count = 0

    @property
    def active(self) -> bool:
        with self._lock:
            return self._current is not None and not self._current.done

    def plan(self, seconds: float) -> tuple[int, int]:
        """(frames, RAM bytes) a burst of ``seconds`` needs; ValueError if over the limits."""
        if isinstance(seconds, bool) or not isinstance(seconds, int | float):
            raise ValueError("seconds must be a number")
        if not 0 < seconds <= self._max_seconds:
            raise ValueError(f"a burst is 0 < seconds <= {self._max_seconds}")
        frames = math.ceil(seconds * self._info.fps * SIZING_MARGIN) + 4
        ram = frames * self._info.width * self._info.height
        if ram > self._max_ram:
            raise ValueError(
                f"a {seconds} s burst needs {ram / 1e6:.0f} MB of RAM, "
                f"limit {self._max_ram / 1e6:.0f} MB"
            )
        return frames, ram

    def start(self, seconds: float, name: str | None = None) -> Burst:
        frames, ram = self.plan(seconds)
        with self._lock:
            if self._current is not None and not self._current.done:
                raise BurstBusyError("a burst is still recording or being written")
            name = name or self._data.new_name("burst")
            path = self._data.path(name)
            self._data.require_free(ram + frames * INDEX_BYTES_PER_FRAME)
            writer = ReplayWriter(
                path,
                width=self._info.width,
                height=self._info.height,
                fps=self._info.fps,
                source=self._info.name,
                profile=self._profile,
                data_root=self._data.root,
                sync_every_bytes=SYNC_EVERY,
                key=self._data.key,
            )
            writer.open()  # fails here (exists, permissions) before any frame is queued
            self._count += 1
            burst = Burst(name)
            try:
                sub = self._bus.subscribe(
                    f"burst-{self._count}", "fifo", maxsize=frames, max_bytes=ram
                )
            except BaseException:
                writer.close()  # an empty recording (header only) is left; harmless
                raise
            burst._sub = sub
            self._current = burst
        timer = threading.Timer(seconds, sub.close)
        timer.daemon = True
        thread = threading.Thread(
            target=self._write, args=(burst, sub, writer, timer), name="iriskey-burst", daemon=True
        )
        timer.start()
        thread.start()
        return burst

    def _write(
        self, burst: Burst, sub: Subscription, writer: ReplayWriter, timer: threading.Timer
    ) -> None:
        error: BaseException | None = None
        gaps = 0
        first_ts: int | None = None
        last_ts: int | None = None
        period_ns = 1e9 / self._info.fps
        try:
            for frame in sub:
                writer.write(frame)
                if last_ts is not None and frame.sensor_ts_ns - last_ts > GAP_FACTOR * period_ns:
                    gaps += 1
                first_ts = frame.sensor_ts_ns if first_ts is None else first_ts
                last_ts = frame.sensor_ts_ns
        except BaseException as exc:  # noqa: BLE001 - reported in the result
            error = exc
            sub.close()
            for _frame in sub:  # free the queued frames (RAM) at once
                pass
        ended_early = timer.is_alive()
        timer.cancel()
        if error is None:
            try:
                writer.close()  # complete: renamed to its final name
            except BaseException as exc:  # noqa: BLE001 - reported in the result
                error = exc
        else:
            writer.abort()  # torn tail possible: stays .partial (read with salvage=True)
        complete = error is None
        stats = sub.stats()
        burst._result = BurstResult(
            name=burst.name,
            path=writer.directory if complete else writer.partial_directory,
            complete=complete,
            frames_written=writer.count,
            recorder_drops=stats.dropped_new,
            sensor_gaps=gaps,
            sensor_seconds=0.0
            if first_ts is None or last_ts is None
            else (last_ts - first_ts) / 1e9,
            ended_early=ended_early,
            max_queued_bytes=stats.max_depth * self._info.width * self._info.height,
            error=None if error is None else error_text(error),
            last_ts_ns=last_ts,
        )
        burst._done.set()
