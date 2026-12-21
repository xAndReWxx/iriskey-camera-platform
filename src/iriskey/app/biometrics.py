"""Enrolment and verification on stored templates (Sprint 10; the full verify flow
with capture, quality and liveness is Sprint 12, P9-T1).

- ``enroll``: only a probe that **passed** iris quality is stored (P7 gate: enrolment
  requires passing quality); the quality numbers go with the template.
- ``verify`` (1:1): the best (lowest) Hamming distance against the subject's templates,
  and a decision at a threshold that must come from the P7-T7 evaluation. The result
  holds one number, never the list of scores (P7 gate: events and logs never expose
  the gallery score list).
- ``identify`` (1:N, A2: small gallery): the best subject and its distance only.

Results are plain values for events: scalars only (``core.events`` refuses lists).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from iriskey.sinks.templates import TemplateRecord, TemplateStore
from iriskey.vision.iris import IrisCode, hamming
from iriskey.vision.iris.template import from_payload, to_payload


class EnrollmentRefused(ValueError):
    """The probe did not pass quality (or is not a usable code)."""


@dataclass(frozen=True)
class VerifyResult:
    decision: str  # match | no_match | no_decision
    best_hd: float | None  # normalised HD (A24), the decision value
    bits: int | None  # common bits at the best shift
    templates: int

    def event_fields(self) -> dict[str, object]:
        """Scalars only: the decision, the best distance and the counts."""
        return {
            "decision": self.decision,
            "best_hd": self.best_hd,
            "bits": self.bits,
            "templates": self.templates,
        }


@dataclass(frozen=True)
class IdentifyResult:
    subject: str | None  # None: no gallery template within the threshold
    best_hd: float | None


def _check_threshold(threshold: float) -> float:
    if isinstance(threshold, bool) or not isinstance(threshold, int | float):
        raise ValueError("threshold must be a number")
    if not math.isfinite(threshold) or not 0.0 < threshold < 0.5:
        raise ValueError("threshold must be in (0, 0.5): it comes from P7-T7, not a guess")
    return float(threshold)


def enroll(
    store: TemplateStore,
    code: IrisCode,
    *,
    quality_passed: bool,
    quality: Mapping[str, float] | None = None,
    min_usable_bits: int = 4096,
) -> str:
    if quality_passed is not True:
        raise EnrollmentRefused("enrolment needs an image that passed iris quality")
    if not isinstance(code, IrisCode):
        raise EnrollmentRefused("not an iris code")
    if code.usable_bits < min_usable_bits:
        raise EnrollmentRefused(f"too few usable bits ({code.usable_bits} < {min_usable_bits})")
    record = TemplateRecord(code.format, to_payload(code), dict(quality or {}))
    return store.save(record)


def _codes(store: TemplateStore) -> list[IrisCode]:
    return [from_payload(r.code_format, r.payload) for _, r in store.load_all()]


def verify(store: TemplateStore, probe: IrisCode, threshold: float) -> VerifyResult:
    t = _check_threshold(threshold)
    codes = _codes(store)
    best = None
    for code in codes:
        r = hamming(code, probe)
        if r is not None and (best is None or r.hd_norm < best.hd_norm):
            best = r
    if best is None:
        return VerifyResult("no_decision", None, None, len(codes))
    decision = "match" if best.hd_norm <= t else "no_match"
    return VerifyResult(decision, best.hd_norm, best.common_bits, len(codes))


def identify(stores: Iterable[TemplateStore], probe: IrisCode, threshold: float) -> IdentifyResult:
    t = _check_threshold(threshold)
    best_subject, best_hd = None, None
    for store in stores:
        result = verify(store, probe, t)
        if result.best_hd is not None and (best_hd is None or result.best_hd < best_hd):
            best_subject, best_hd = store.subject, result.best_hd
    if best_hd is None or best_hd > t:
        return IdentifyResult(None, best_hd)
    return IdentifyResult(best_subject, best_hd)
