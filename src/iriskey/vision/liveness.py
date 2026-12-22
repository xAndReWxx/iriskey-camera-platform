"""P8-T3: PLR liveness rules — **skeleton, not calibrated** (Sprint 11).

A live pupil constricts after a visible flash with a latency of a few hundred ms; a
print, a screen or a glass eye does not. The rules compare PLR features
(``vision.plr``) with **ranges calibrated from our own recordings** (P8-T3; plan in
``docs/reports/p8-t3-plan.md``). Until a calibration exists, ``evaluate`` never passes:
it returns ``not_calibrated`` (P8 gate: a match is refused when liveness is skipped or
failed). This is a research prototype: results are **not** an ISO/IEC 30107-3
presentation attack detection evaluation.

``Calibration`` holds the ranges and where they came from (n subjects, n attempts, the
report). Its numbers must come from data, never from the literature alone.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from iriskey.vision.plr import PlrFeatures, is_finite

MAX_JUMP = 0.4  # x the constriction in one step between frames: photos, not a pupil (ISSUE-087).
# A drawn reflex needs about 0.09 at 30 fps, and 0.3 with the longest gap that is allowed.
MIN_COVERAGE = 0.8


@dataclass(frozen=True)
class Calibration:
    ca_bpd_min: float  # relative constriction at least
    lat_min_s: float
    lat_max_s: float
    cv_min_mm_s: float
    subjects: int  # how many people the ranges came from
    attempts: int
    source: str  # report file, e.g. docs/reports/p8-t3.md
    onset_offset_ns: int = 0  # LED-to-frame delay (P2-T5) used for these ranges
    scale_source: str = "calculated"  # px/mm: "configured" (measured) or "calculated"

    def __post_init__(self) -> None:
        nums = (self.ca_bpd_min, self.lat_min_s, self.lat_max_s, self.cv_min_mm_s)
        if not all(isinstance(v, int | float) and math.isfinite(v) for v in nums):
            raise ValueError("calibration ranges must be finite numbers")
        if not (0 < self.ca_bpd_min < 1 and 0 <= self.lat_min_s < self.lat_max_s <= 2):
            raise ValueError("calibration ranges out of a plausible PLR range")
        if self.subjects < 1 or self.attempts < self.subjects:
            raise ValueError("a calibration needs subjects and attempts")
        if not self.source.startswith("docs/reports/"):
            raise ValueError("a calibration must name its report")
        if not 0 <= self.onset_offset_ns <= 200_000_000:
            raise ValueError("onset_offset_ns must be 0..200 ms")
        if self.scale_source not in ("configured", "calculated"):
            raise ValueError("scale_source must be configured or calculated")


DECISIONS = ("live", "not_live", "not_calibrated", "invalid")
_EVALUATED = object()  # only evaluate() can make a result that passes


@dataclass(frozen=True)
class LivenessResult:
    """The liveness of **one** attempt: ``window_ns`` is the time span of the frames it
    was measured on; ``verify_attempt`` refuses a probe frame outside it (a pass is
    never reused for another capture). Only ``evaluate`` makes a result that passes."""

    decision: str  # live | not_live | not_calibrated | invalid
    reasons: tuple[str, ...]
    window_ns: tuple[int, int] | None = None
    _proof: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.decision not in DECISIONS:
            raise ValueError(f"decision must be one of {DECISIONS}")
        if self.decision == "live" and self.reasons:
            raise ValueError("a live result has no reasons")

    @property
    def passed(self) -> bool:
        return self.decision == "live" and self._proof is _EVALUATED and self.window_ns is not None

    def covers(self, ts_ns: int) -> bool:
        return self.window_ns is not None and self.window_ns[0] <= ts_ns <= self.window_ns[1]

    def event_fields(self) -> dict[str, object]:
        """Decision and reason names only, never feature values (A28)."""
        return {"decision": self.decision, "reasons": ",".join(self.reasons)}


def evaluate(
    features: PlrFeatures | None,
    calibration: Calibration | None,
    window_ns: tuple[int, int] | None = None,
) -> LivenessResult:
    """``window_ns``: first and last frame timestamp of the attempt."""
    if features is None:
        return LivenessResult("invalid", ("no_plr",))
    if calibration is None:
        return LivenessResult("not_calibrated", ("no_calibration",))
    f = features
    # No latency at all is normal for a pupil that did not constrict, and only then.
    lat = 0.0 if f.lat is None and f.ca_bpd < calibration.ca_bpd_min else f.lat
    if not is_finite(f.bpd, f.ca, f.ca_bpd, f.cv, f.coverage, f.jump, lat):
        return LivenessResult("invalid", ("not_finite",))  # NaN must never pass
    if window_ns is None or window_ns[0] >= window_ns[1]:
        return LivenessResult("invalid", ("no_window",))
    reasons = []
    if features.coverage < MIN_COVERAGE:
        reasons.append("coverage")
    if features.ca_bpd < calibration.ca_bpd_min:
        reasons.append("no_constriction")
    if features.lat is None or not calibration.lat_min_s <= features.lat <= calibration.lat_max_s:
        reasons.append("latency")
    if features.cv < calibration.cv_min_mm_s:
        reasons.append("velocity")
    if features.jump > MAX_JUMP and features.ca_bpd >= calibration.ca_bpd_min:
        reasons.append("jump")
    if reasons:
        return LivenessResult("not_live", tuple(reasons), window_ns)
    return LivenessResult("live", (), window_ns, _EVALUATED)
