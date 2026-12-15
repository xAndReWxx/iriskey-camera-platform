"""Frame-timing metrics from sensor timestamps (P2-T1, camera-benchmarking skill).

All timing comes from ``SensorTimestamp`` (ns), never from wall-clock time.

Definitions (fixed before the measurement):
- **interval**: difference of two consecutive delivered sensor timestamps.
- **missed frames** of one interval: ``max(0, round_half_up(interval / period) - 1)``.
  So an interval of 1.4 periods is jitter, 1.5 or more is at least one missing frame.
- **drop %**: ``missed / (delivered + missed) * 100``.
- **late gaps**: intervals longer than 1.5 periods (same rule as the CaptureManager).
  An interval of exactly 1.5 periods is a missed frame but not a late gap.
- **jitter**: population standard deviation of all intervals (ms); with drops it
  mostly measures the drops. **jitter on time**: the same over intervals that round to
  one period (no frame missing), i.e. the timestamp jitter itself.
- **fps**: ``(frames - 1) / span``, span = last - first timestamp.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

import numpy as np

GAP_FACTOR = 1.5


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile (numpy default), ``q`` in 0..100."""
    if not 0 <= q <= 100:  # also false for NaN
        raise ValueError(f"q must be in 0..100, got {q!r}")
    if len(values) == 0:
        raise ValueError("percentile of an empty sequence")
    return float(np.percentile(np.asarray(values, dtype=np.float64), q))


@dataclass(frozen=True)
class Distribution:
    """Summary of a distribution, in milliseconds."""

    min: float
    p50: float
    p95: float
    p99: float
    max: float
    mean: float


def _distribution_ms(values_ns: np.ndarray) -> Distribution:
    ms = values_ns.astype(np.float64) / 1e6
    p50, p95, p99 = (float(v) for v in np.percentile(ms, [50, 95, 99]))
    return Distribution(
        min=float(ms.min()),
        p50=p50,
        p95=p95,
        p99=p99,
        max=float(ms.max()),
        mean=float(ms.mean()),
    )


@dataclass(frozen=True)
class IntervalStats:
    frames: int
    span_s: float
    fps: float
    period_ms: float  # the period the drops are counted against
    interval_ms: Distribution
    jitter_ms: float
    jitter_on_time_ms: float
    missed: int
    drop_pct: float
    late_gaps: int
    longest_gap_periods: int

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def analyse_intervals(stamps_ns: Sequence[int], period_ns: float) -> IntervalStats:
    """Interval, jitter and drop statistics of delivered sensor timestamps.

    ``period_ns``: the frame period the camera was asked for or applied (e.g. the
    ``FrameDuration`` metadata). Raises ValueError for fewer than two stamps, stamps
    that do not strictly increase, or a period that is not a positive finite number.
    """
    if not (isinstance(period_ns, int | float) and math.isfinite(period_ns) and period_ns > 0):
        raise ValueError(f"period must be a positive finite number, got {period_ns!r}")
    if len(stamps_ns) < 2:
        raise ValueError("need at least two timestamps")
    stamps = np.asarray(stamps_ns, dtype=np.int64)
    gaps = np.diff(stamps)
    if (gaps <= 0).any():
        raise ValueError("timestamps must strictly increase")
    # Round half up (np.rint rounds 2.5 to 2): 1.5 periods counts as one missing frame.
    periods = np.floor(gaps / period_ns + 0.5).astype(np.int64)
    missed = int(np.clip(periods - 1, 0, None).sum())
    on_time = gaps[periods == 1]
    frames = len(stamps)
    span_ns = int(stamps[-1] - stamps[0])
    return IntervalStats(
        frames=frames,
        span_s=span_ns / 1e9,
        fps=(frames - 1) / (span_ns / 1e9),
        period_ms=period_ns / 1e6,
        interval_ms=_distribution_ms(gaps),
        jitter_ms=float(gaps.astype(np.float64).std() / 1e6),
        jitter_on_time_ms=float(on_time.astype(np.float64).std() / 1e6) if on_time.size else 0.0,
        missed=missed,
        drop_pct=100.0 * missed / (frames + missed),
        late_gaps=int((gaps > GAP_FACTOR * period_ns).sum()),
        longest_gap_periods=int(max(1, periods.max())),
    )


SAME_CLOCK_LIMIT_NS = 1_000_000_000


def same_clock(delays_ns: Sequence[int], limit_ns: int = SAME_CLOCK_LIMIT_NS) -> bool:
    """True if every ``clock - SensorTimestamp`` delay is in (0, limit): only then are
    the two clocks taken to be the same (CLOCK_MONOTONIC on the Pi) and the delays
    reported as latency. An empty sequence is not evidence: False."""
    arr = np.asarray(delays_ns, dtype=np.int64)
    return bool(arr.size) and bool(((arr > 0) & (arr < limit_ns)).all())


def latency_stats(latencies_ns: Sequence[int]) -> Distribution:
    """Distribution (ms) of latencies given in nanoseconds."""
    if len(latencies_ns) == 0:
        raise ValueError("latency of an empty sequence")
    return _distribution_ms(np.asarray(latencies_ns, dtype=np.int64))
