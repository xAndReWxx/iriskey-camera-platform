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
from dataclasses import dataclass

from iriskey.vision.plr import PlrFeatures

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


@dataclass(frozen=True)
class LivenessResult:
    decision: str  # live | not_live | not_calibrated | invalid
    reasons: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return self.decision == "live"

    def event_fields(self) -> dict[str, object]:
        return {"decision": self.decision, "reasons": ",".join(self.reasons)}


def evaluate(features: PlrFeatures | None, calibration: Calibration | None) -> LivenessResult:
    if features is None:
        return LivenessResult("invalid", ("no_plr",))
    if calibration is None:
        return LivenessResult("not_calibrated", ("no_calibration",))
    reasons = []
    if features.coverage < MIN_COVERAGE:
        reasons.append("coverage")
    if features.ca_bpd < calibration.ca_bpd_min:
        reasons.append("no_constriction")
    if features.lat is None or not calibration.lat_min_s <= features.lat <= calibration.lat_max_s:
        reasons.append("latency")
    if features.cv < calibration.cv_min_mm_s:
        reasons.append("velocity")
    return LivenessResult("not_live" if reasons else "live", tuple(reasons))
