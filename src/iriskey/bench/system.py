"""System sampler for benchmarks: temperature, throttle state, CPU and memory (P2-T1).

Samples once per ``interval`` (default 1 s, camera-benchmarking skill) on a background
thread. Readers are injectable so the logic is tested off the Pi. Numbers only.

- ``temp_c``: SoC temperature from ``/sys/class/thermal/thermal_zone0/temp``.
- ``throttled``: ``vcgencmd get_throttled`` bits (0 = never throttled or under-voltage).
- ``cpu_core_pct``: busy share of each core over the run, from ``/proc/stat``.
- ``cpu_process_pct``: this process (all threads), 100 % = one full core.
- ``rss_mb``: resident memory of this process; ``peak_hwm`` is the kernel's high-water mark;
  ``growth_mb_per_h``: least-squares slope of RSS after the first 60 s (start-up
  allocations are not a leak; P2-T6 soak).
- ``arm_mhz`` / ``core_mhz``: ``vcgencmd measure_clock arm|core``. The ``ondemand`` CPU
  governor lowers both under light load, and the ISP runs on the core clock, so the
  camera's frame rate depends on them (ISSUE-033): record them with every result.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

TEMP_FILE = Path("/sys/class/thermal/thermal_zone0/temp")
PROC_STAT = Path("/proc/stat")
PROC_STATUS = Path("/proc/self/status")


def parse_proc_stat(text: str) -> list[tuple[int, int]]:
    """(busy, total) jiffies per core from /proc/stat; idle and iowait count as idle."""
    cores = []
    for line in text.splitlines():
        fields = line.split()
        if not fields or not fields[0].startswith("cpu") or fields[0] == "cpu":
            continue
        values = [int(v) for v in fields[1:]]
        total = sum(values[:8])  # user nice system idle iowait irq softirq steal
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        cores.append((total - idle, total))
    return cores


def parse_status_memory(text: str) -> tuple[int | None, int | None]:
    """(VmRSS, VmHWM) in kB from /proc/self/status."""
    found: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in {"VmRSS", "VmHWM"}:
            found[key] = int(rest.split()[0])
    return found.get("VmRSS"), found.get("VmHWM")


def parse_throttled(text: str) -> int | None:
    """Bits of ``throttled=0x...`` (vcgencmd output)."""
    _, sep, value = text.strip().partition("=")
    if not sep:
        return None
    try:
        return int(value, 16)
    except ValueError:
        return None


def parse_clock_hz(text: str) -> int | None:
    """Hz of ``frequency(n)=...`` (vcgencmd measure_clock output)."""
    _, sep, value = text.strip().partition("=")
    if not sep:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def parse_temp_millic(text: str) -> float | None:
    try:
        return int(text.strip()) / 1000
    except ValueError:
        return None


def _read_temp() -> float | None:
    return parse_temp_millic(TEMP_FILE.read_text(encoding="ascii")) if TEMP_FILE.exists() else None


def _read_throttled() -> int | None:
    exe = shutil.which("vcgencmd")
    if exe is None:
        return None
    out = subprocess.run(  # noqa: S603 - fixed executable and arguments
        [exe, "get_throttled"], capture_output=True, text=True, check=False, timeout=2
    )
    return parse_throttled(out.stdout)


def _read_clocks() -> tuple[int | None, int | None]:
    exe = shutil.which("vcgencmd")
    if exe is None:
        return None, None
    found = []
    for clock in ("arm", "core"):
        out = subprocess.run(  # noqa: S603 - fixed executable and arguments
            [exe, "measure_clock", clock], capture_output=True, text=True, check=False, timeout=2
        )
        found.append(parse_clock_hz(out.stdout))
    return found[0], found[1]


def _read_cpu_times() -> list[tuple[int, int]]:
    return parse_proc_stat(PROC_STAT.read_text(encoding="ascii")) if PROC_STAT.exists() else []


def _read_process_cpu() -> float:
    t = os.times()
    return t.user + t.system


def _read_memory() -> tuple[int | None, int | None]:
    if not PROC_STATUS.exists():
        return None, None
    return parse_status_memory(PROC_STATUS.read_text(encoding="ascii"))


@dataclass(frozen=True)
class SystemReaders:
    temp_c: Callable[[], float | None] = _read_temp
    throttled: Callable[[], int | None] = _read_throttled
    cpu_times: Callable[[], list[tuple[int, int]]] = _read_cpu_times
    process_cpu_s: Callable[[], float] = _read_process_cpu
    memory_kb: Callable[[], tuple[int | None, int | None]] = _read_memory
    clocks_hz: Callable[[], tuple[int | None, int | None]] = _read_clocks
    monotonic: Callable[[], float] = time.monotonic


def _safe(reader: Callable[[], object], errors: list[int]) -> object:
    try:
        return reader()
    except Exception:  # noqa: BLE001 - a missing reading never stops the benchmark
        errors[0] += 1
        return None


RSS_SETTLE_S = 60.0


def _rss_growth(times: list[float], rss_kb: list[int]) -> dict[str, float | None]:
    late = [(t, kb) for t, kb in zip(times, rss_kb, strict=True) if t >= RSS_SETTLE_S]
    after = late[0][1] / 1024 if late else None
    if len(late) < 2 or late[-1][0] <= late[0][0]:
        return {"after_60s": after, "growth_mb_per_h": None}
    n = len(late)
    mean_t = sum(t for t, _ in late) / n
    mean_kb = sum(kb for _, kb in late) / n
    cov = sum((t - mean_t) * (kb - mean_kb) for t, kb in late)
    var = sum((t - mean_t) ** 2 for t, _ in late)
    slope_kb_per_s = cov / var
    return {"after_60s": after, "growth_mb_per_h": round(slope_kb_per_s * 3600 / 1024, 2)}


def _spread(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {
        "min": round(min(values), 1),
        "mean": round(sum(values) / len(values), 1),
        "max": round(max(values), 1),
    }


class SystemSampler:
    """Sample the system every ``interval`` seconds between start() and stop()."""

    def __init__(self, readers: SystemReaders | None = None, *, interval: float = 1.0) -> None:
        if not interval > 0:
            raise ValueError("interval must be > 0")
        self._r = readers or SystemReaders()
        self._interval = interval
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._errors = [0]
        self._samples = 0
        self._temps: list[float] = []
        self._throttled: list[int] = []
        self._rss_kb: list[int] = []
        self._rss_t: list[float] = []
        self._t0: float | None = None
        self._hwm_kb = 0
        self._proc_pct: list[float] = []
        self._arm_mhz: list[float] = []
        self._core_mhz: list[float] = []
        self._first_cores: list[tuple[int, int]] | None = None
        self._last_cores: list[tuple[int, int]] | None = None
        self._last_proc: tuple[float, float] | None = None  # (wall, cpu seconds)

    def sample(self) -> None:
        """Take one sample now (the thread calls this; tests call it directly)."""
        errors = self._errors
        temp = _safe(self._r.temp_c, errors)
        throttled = _safe(self._r.throttled, errors)
        cores = _safe(self._r.cpu_times, errors)
        cpu = _safe(self._r.process_cpu_s, errors)
        memory = _safe(self._r.memory_kb, errors)
        clocks = _safe(self._r.clocks_hz, errors)
        now = self._r.monotonic()
        with self._lock:
            self._samples += 1
            if self._t0 is None:
                self._t0 = now
            if isinstance(temp, float | int):
                self._temps.append(float(temp))
            if isinstance(throttled, int):
                self._throttled.append(throttled)
            if isinstance(cores, list):
                if self._first_cores is None:
                    self._first_cores = cores
                self._last_cores = cores
            if isinstance(cpu, float | int):
                if self._last_proc is not None and now > self._last_proc[0]:
                    pct = 100.0 * (cpu - self._last_proc[1]) / (now - self._last_proc[0])
                    self._proc_pct.append(pct)
                self._last_proc = (now, float(cpu))
            if isinstance(clocks, tuple):
                for value, store in zip(clocks, (self._arm_mhz, self._core_mhz), strict=False):
                    if isinstance(value, int):
                        store.append(value / 1e6)
            if isinstance(memory, tuple):
                rss, hwm = memory
                if rss is not None:
                    self._rss_kb.append(rss)
                    self._rss_t.append(now - self._t0)
                if hwm is not None:
                    self._hwm_kb = max(self._hwm_kb, hwm)

    def _run(self) -> None:
        while True:
            self.sample()
            if self._stop.wait(self._interval):
                return

    def start(self) -> None:
        """Single-use: one start(), then stop()."""
        if self._thread is not None:
            raise RuntimeError("SystemSampler is single-use and already started")
        self._thread = threading.Thread(target=self._run, name="iriskey-sampler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.sample()  # one last sample at the end of the run

    def summary(self) -> dict[str, object]:
        with self._lock:
            cores: list[float] = []
            if self._first_cores and self._last_cores:
                for (b0, t0), (b1, t1) in zip(self._first_cores, self._last_cores, strict=False):
                    cores.append(100.0 * (b1 - b0) / (t1 - t0) if t1 > t0 else 0.0)
            bits = 0
            for value in self._throttled:
                bits |= value
            return {
                "samples": self._samples,
                "arm_mhz": _spread(self._arm_mhz),
                "core_mhz": _spread(self._core_mhz),
                "errors": self._errors[0],
                "temp_c": (
                    {"min": min(self._temps), "max": max(self._temps), "last": self._temps[-1]}
                    if self._temps
                    else None
                ),
                "throttled_any": hex(bits) if self._throttled else None,
                "throttled_last": hex(self._throttled[-1]) if self._throttled else None,
                "cpu_process_pct": (
                    {
                        "mean": sum(self._proc_pct) / len(self._proc_pct),
                        "max": max(self._proc_pct),
                    }
                    if self._proc_pct
                    else None
                ),
                "cpu_core_pct": cores,
                "rss_mb": (
                    {
                        "first": self._rss_kb[0] / 1024,
                        "last": self._rss_kb[-1] / 1024,
                        "peak_hwm": max(self._hwm_kb, max(self._rss_kb)) / 1024,
                        **_rss_growth(self._rss_t, self._rss_kb),
                    }
                    if self._rss_kb
                    else None
                ),
            }
