"""System sampler for the Sprint 3 benchmarks (P2-T1). Evidence: synthetic.

Parsers get hand-written /proc and vcgencmd text; the sampler gets fake readers, so
the tests run on the laptop.
"""

from __future__ import annotations

import pytest

from iriskey.bench.system import (
    SystemReaders,
    SystemSampler,
    parse_clock_hz,
    parse_proc_stat,
    parse_status_memory,
    parse_temp_millic,
    parse_throttled,
)

PROC_STAT = """cpu  100 0 100 800 0 0 0 0 0 0
cpu0 10 0 10 80 0 0 0 0 0 0
cpu1 40 0 40 20 0 0 0 0 0 0
intr 12345
"""


def test_parse_proc_stat_gives_busy_and_total_per_core() -> None:
    # busy = total - idle - iowait; the aggregate "cpu" line is skipped.
    assert parse_proc_stat(PROC_STAT) == [(20, 100), (80, 100)]


def test_parse_proc_stat_counts_iowait_as_idle() -> None:
    text = "cpu0 10 0 10 70 10 0 0 0 0 0\n"
    assert parse_proc_stat(text) == [(20, 100)]


def test_parse_status_memory() -> None:
    text = "Name:\tpython\nVmHWM:\t  200000 kB\nVmRSS:\t  150000 kB\n"
    assert parse_status_memory(text) == (150000, 200000)
    assert parse_status_memory("Name:\tx\n") == (None, None)


@pytest.mark.parametrize(
    ("text", "value"),
    [("throttled=0x0\n", 0), ("throttled=0x50005", 0x50005), ("garbage", None), ("", None)],
)
def test_parse_throttled(text: str, value: int | None) -> None:
    assert parse_throttled(text) == value


@pytest.mark.parametrize(("text", "value"), [("46200\n", 46.2), ("x", None), ("", None)])
def test_parse_temp(text: str, value: float | None) -> None:
    assert parse_temp_millic(text) == value


@pytest.mark.parametrize(
    ("text", "value"),
    [("frequency(48)=1800404352\n", 1800404352), ("frequency(1)=0", 0), ("x", None), ("", None)],
)
def test_parse_clock(text: str, value: int | None) -> None:
    assert parse_clock_hz(text) == value


class FakeSystem:
    def __init__(self) -> None:
        self.step = 0

    def cores(self) -> list[tuple[int, int]]:
        s = self.step
        return [(10 * s, 100 * s), (50 * s, 100 * s)]

    def readers(self) -> SystemReaders:
        return SystemReaders(
            temp_c=lambda: [45.0, 47.5, 46.0][min(self.step, 2)],
            throttled=lambda: [0, 0x4, 0x50000][min(self.step, 2)],
            cpu_times=self.cores,
            process_cpu_s=lambda: 0.25 * self.step,
            memory_kb=lambda: (100_000 + 1024 * self.step, 150_000),
            clocks_hz=lambda: [(1_100_000_000, 325_000_000), (1_800_000_000, 500_000_000)][
                min(self.step, 1)
            ],
            monotonic=lambda: float(self.step),
        )


def test_sampler_summary_from_fake_readers() -> None:
    fake = FakeSystem()
    sampler = SystemSampler(fake.readers(), interval=1.0)
    for step in range(3):
        fake.step = step
        sampler.sample()
    s = sampler.summary()
    assert s["samples"] == 3
    assert s["temp_c"] == {"min": 45.0, "max": 47.5, "last": 46.0}
    assert s["throttled_any"] == "0x50004"  # OR of every sample
    assert s["throttled_last"] == "0x50000"
    # 0.25 s CPU per 1 s wall: 25 % of one core.
    assert s["cpu_process_pct"]["mean"] == pytest.approx(25.0)
    assert s["cpu_process_pct"]["max"] == pytest.approx(25.0)
    assert s["cpu_core_pct"] == [pytest.approx(10.0), pytest.approx(50.0)]
    assert s["rss_mb"]["first"] == pytest.approx(100_000 / 1024, abs=0.01)
    assert s["rss_mb"]["last"] == pytest.approx((100_000 + 2048) / 1024, abs=0.01)
    assert s["rss_mb"]["peak_hwm"] == pytest.approx(150_000 / 1024, abs=0.01)
    # ARM and core (ISP) clocks: they set the camera pipeline's speed (ISSUE-033).
    assert s["arm_mhz"] == {"min": 1100.0, "mean": pytest.approx(1566.7, abs=0.1), "max": 1800.0}
    assert s["core_mhz"]["min"] == 325.0
    assert s["core_mhz"]["max"] == 500.0


def test_missing_readings_are_reported_as_none() -> None:
    readers = SystemReaders(
        temp_c=lambda: None,
        throttled=lambda: None,
        cpu_times=list,
        process_cpu_s=lambda: 0.0,
        memory_kb=lambda: (None, None),
        clocks_hz=lambda: (None, None),
        monotonic=lambda: 0.0,
    )
    sampler = SystemSampler(readers, interval=1.0)
    sampler.sample()
    s = sampler.summary()
    assert s["arm_mhz"] is None
    assert s["core_mhz"] is None
    assert s["temp_c"] is None
    assert s["throttled_any"] is None
    assert s["rss_mb"] is None
    assert s["cpu_core_pct"] == []


def test_a_failing_reader_never_stops_the_sampler() -> None:
    def boom() -> float:
        raise OSError("no such file")

    readers = SystemReaders(
        temp_c=boom,
        throttled=lambda: 0,
        cpu_times=list,
        process_cpu_s=lambda: 0.0,
        memory_kb=lambda: (1024, 1024),
        monotonic=lambda: 0.0,
    )
    sampler = SystemSampler(readers, interval=1.0)
    sampler.sample()
    assert sampler.summary()["temp_c"] is None
    assert sampler.summary()["errors"] == 1


def test_thread_start_stop() -> None:
    fake = FakeSystem()
    sampler = SystemSampler(fake.readers(), interval=0.01)
    sampler.start()
    sampler.stop()
    assert sampler.summary()["samples"] >= 1
    with pytest.raises(RuntimeError, match="single-use"):
        sampler.start()


def test_interval_is_validated() -> None:
    with pytest.raises(ValueError, match="interval"):
        SystemSampler(FakeSystem().readers(), interval=0)


def test_rss_growth_rate_ignores_the_first_minute() -> None:
    """P2-T6: a leak shows as MB per hour after start-up (allocations in the first
    minute are not a leak)."""
    t = [0.0]
    rss = [100_000]
    readers = SystemReaders(
        temp_c=lambda: None,
        throttled=lambda: None,
        cpu_times=list,
        process_cpu_s=lambda: 0.0,
        memory_kb=lambda: (rss[0], rss[0]),
        clocks_hz=lambda: (None, None),
        monotonic=lambda: t[0],
    )
    sampler = SystemSampler(readers, interval=1.0)
    for second in range(0, 3601, 60):
        t[0] = float(second)
        # +50 MB in the first minute (start-up), then +1024 kB every 10 minutes.
        rss[0] = 100_000 + (51_200 if second >= 60 else 0) + 1024 * (max(0, second - 60) // 600)
        sampler.sample()
    s = sampler.summary()
    assert s["rss_mb"]["growth_mb_per_h"] == pytest.approx(6.0, abs=0.7)
    assert s["rss_mb"]["after_60s"] == pytest.approx((100_000 + 51_200) / 1024, abs=0.01)


def test_rss_growth_rate_needs_two_samples_after_the_first_minute() -> None:
    fake = FakeSystem()
    sampler = SystemSampler(fake.readers(), interval=1.0)
    sampler.sample()
    assert sampler.summary()["rss_mb"]["growth_mb_per_h"] is None
