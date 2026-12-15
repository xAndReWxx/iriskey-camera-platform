"""Frame-timing metrics for the Sprint 3 benchmarks (P2-T1). Evidence: synthetic.

Hand-built sensor timestamps with known intervals, drops and jitter.
"""

from __future__ import annotations

import math

import pytest

from iriskey.bench.metrics import analyse_intervals, latency_stats, percentile, same_clock

PERIOD_NS = 8_333_333  # 120 fps


def _stamps(intervals: list[int], start: int = 1_000_000_000) -> list[int]:
    out = [start]
    for gap in intervals:
        out.append(out[-1] + gap)
    return out


def test_percentile_matches_linear_interpolation() -> None:
    values = [1.0, 2.0, 3.0, 4.0]
    assert percentile(values, 0) == 1.0
    assert percentile(values, 100) == 4.0
    assert percentile(values, 50) == 2.5
    assert percentile([7.0], 99) == 7.0


@pytest.mark.parametrize("q", [-1, 101, math.nan])
def test_percentile_rejects_bad_q(q: float) -> None:
    with pytest.raises(ValueError, match="q"):
        percentile([1.0], q)


def test_percentile_rejects_empty() -> None:
    with pytest.raises(ValueError, match="empty"):
        percentile([], 50)


def test_perfect_stream_has_no_drops_and_no_jitter() -> None:
    stats = analyse_intervals(_stamps([PERIOD_NS] * 1200), PERIOD_NS)
    assert stats.frames == 1201
    assert stats.missed == 0
    assert stats.drop_pct == 0.0
    assert stats.late_gaps == 0
    assert stats.fps == pytest.approx(120.0, rel=1e-6)
    assert stats.interval_ms.p50 == pytest.approx(8.333333, abs=1e-6)
    assert stats.interval_ms.p99 == pytest.approx(8.333333, abs=1e-6)
    assert stats.jitter_ms == pytest.approx(0.0, abs=1e-9)
    assert stats.longest_gap_periods == 1


def test_missing_frames_are_counted_from_gap_length() -> None:
    # 100 normal intervals, one gap of 2 periods (1 frame missing), one of 4 (3 missing).
    intervals = [PERIOD_NS] * 100 + [2 * PERIOD_NS] + [PERIOD_NS] * 50 + [4 * PERIOD_NS]
    stats = analyse_intervals(_stamps(intervals), PERIOD_NS)
    assert stats.frames == 153
    assert stats.missed == 4
    assert stats.drop_pct == pytest.approx(100 * 4 / (153 + 4))
    assert stats.late_gaps == 2
    assert stats.longest_gap_periods == 4
    assert stats.interval_ms.p50 == pytest.approx(PERIOD_NS / 1e6)
    assert stats.interval_ms.max == pytest.approx(4 * PERIOD_NS / 1e6)


def test_half_periods_round_up() -> None:
    # 1.5 periods -> 1 missing, 2.5 periods -> 2 missing (no banker's rounding).
    period = 10_000_000
    stats = analyse_intervals(_stamps([period, 15_000_000, period, 25_000_000]), period)
    assert stats.missed == 3


def test_small_jitter_is_not_a_drop() -> None:
    # +-1 ms around the period: no frame is missing, but jitter is reported.
    intervals = [PERIOD_NS + (1_000_000 if i % 2 else -1_000_000) for i in range(1000)]
    stats = analyse_intervals(_stamps(intervals), PERIOD_NS)
    assert stats.missed == 0
    assert stats.late_gaps == 0
    assert stats.jitter_ms == pytest.approx(1.0, rel=1e-3)
    assert stats.interval_ms.p99 == pytest.approx(PERIOD_NS / 1e6 + 1.0, rel=1e-6)


def test_a_slower_real_period_is_visible_against_the_nominal_one() -> None:
    # Sensor runs at 100 fps although 120 was asked: every interval is 1.2 periods,
    # not a drop (round(1.2) = 1) but fps and p50 show it.
    stats = analyse_intervals(_stamps([10_000_000] * 500), PERIOD_NS)
    assert stats.missed == 0
    assert stats.fps == pytest.approx(100.0)
    assert stats.interval_ms.p50 == pytest.approx(10.0)


def test_as_dict_is_numbers_only() -> None:
    stats = analyse_intervals(_stamps([PERIOD_NS] * 10), PERIOD_NS)
    flat = stats.as_dict()
    assert flat["frames"] == 11
    assert set(flat["interval_ms"]) == {"min", "p50", "p95", "p99", "max", "mean"}

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        else:
            assert isinstance(value, int | float), value

    walk(flat)


@pytest.mark.parametrize(
    ("stamps", "period", "match"),
    [
        ([1], PERIOD_NS, "two"),
        ([1, 2, 2], PERIOD_NS, "increase"),
        ([3, 2], PERIOD_NS, "increase"),
        ([1, 2], 0, "period"),
        ([1, 2], -5, "period"),
        ([1, 2], math.inf, "period"),
    ],
)
def test_bad_input_is_rejected(stamps: list[int], period: float, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        analyse_intervals(stamps, period)


def test_latency_stats() -> None:
    lat = latency_stats([1_000_000, 2_000_000, 3_000_000, 4_000_000])
    assert lat.p50 == pytest.approx(2.5)
    assert lat.max == pytest.approx(4.0)
    assert lat.min == pytest.approx(1.0)
    with pytest.raises(ValueError, match="empty"):
        latency_stats([])


def test_on_time_jitter_ignores_the_drop_gaps() -> None:
    intervals = [PERIOD_NS + (100_000 if i % 2 else -100_000) for i in range(200)]
    intervals[50] = 3 * PERIOD_NS  # a drop gap: large in jitter_ms, absent in on-time
    stats = analyse_intervals(_stamps(intervals), PERIOD_NS)
    assert stats.jitter_ms > 1.0
    assert stats.jitter_on_time_ms == pytest.approx(0.1, rel=0.02)


def test_on_time_jitter_is_zero_without_on_time_intervals() -> None:
    stats = analyse_intervals(_stamps([3 * PERIOD_NS] * 5), PERIOD_NS)
    assert stats.jitter_on_time_ms == 0.0


@pytest.mark.parametrize(
    ("delays", "same"),
    [
        ([5_000_000, 60_000_000], True),
        ([], False),
        ([0, 5_000_000], False),
        ([-1, 5_000_000], False),
        ([5_000_000, 2_000_000_000], False),
    ],
)
def test_same_clock(delays: list[int], same: bool) -> None:
    assert same_clock(delays) is same
