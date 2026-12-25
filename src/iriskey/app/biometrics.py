"""Enrolment and verification on stored templates (Sprint 10; the full verify flow
with capture, quality and liveness is Sprint 12, P9-T1). Decisions: A26, A27.

- ``enroll``: only a probe that **passed** iris quality is stored (P7 gate); the
  quality numbers go with the template. Template writers run only while this process
  owns the camera (``owned_camera``) or holds the data lock, like ``delete-subject``
  (A19), so a deletion and an enrolment never race.
- ``Gallery``: loads and decrypts every subject's templates **once** (packed for fast
  matching), and records per subject whether its templates are usable. A damaged,
  forged or old-format template is never skipped silently: that subject is marked
  ``gallery_error`` and is not matched (fail closed), the others still work. Reload it
  after an enrolment or deletion.
- ``ThresholdSpec``: the threshold with what it is valid for (code format, matcher
  version) and where it came from (target FMR, n, report). ``verify`` refuses a spec of
  another format or matcher, or one whose FMR target the evaluation could not show.
- Every template searched adds risk (ISSUE-070): ``verify`` refuses more templates per
  person than the evaluation compared, ``identify`` a gallery whose summed risk is over
  ``MAX_FALSE_IDENTIFICATION``. A 1:1 threshold is far too loose for a 1:N search.
- ``verify_attempt`` (Sprint 11, P8 gate): a match is **refused** (``no_decision``,
  reason ``liveness`` or ``quality``) unless the attempt passed iris quality **and** PLR
  liveness; a skipped liveness check is a failed one.
- ``DemoThreshold`` (Sprint 14, A36): a limit **without** enough tested people, only for
  ``iriskey verify --demo``. Every result made with it says ``demo: true`` in its signed
  event, and ``identify`` never takes it.
- **Two eyes of one person (Sprint 18, A41):** each template says which eye it is. ``verify``
  always compares with all of them, and ``core.eyes.closer_entry`` decides: both inside the limit,
  or nearly the same, is ``no_decision`` (``unclear``), never a guess. ``VerifyResult.eye`` is
  never in ``event_fields`` or ``repr``. ``check_eye``: a new code under the wrong word is refused.
- ``verify`` (1:1) and ``identify`` (1:N, A2: small gallery): the decision plus the
  best normalised HD for the caller; **events carry the decision and counts only,
  never a distance** (a score in events helps a hill-climbing attack) and never a list.
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from iriskey.core.eyes import EYES, LEFT, NONE, RIGHT, UNCLEAR, closer_entry
from iriskey.sinks.templates import TemplateError, TemplateRecord, TemplateStore
from iriskey.vision.iris import MATCHER_VERSION, IrisCode, MatchResult, PackedCode, Probe
from iriskey.vision.iris.template import TemplateFormatError, from_payload, to_payload
from iriskey.vision.liveness import LivenessResult

DECISIONS = ("match", "no_match", "no_decision")
MAX_FALSE_IDENTIFICATION = 0.01  # per 1:N search, over the whole gallery (A32)
MAX_DEMO_TEMPLATES = 8  # a demo limit was never tested with any number: keep it small
# Enrolling a second code: nearer than this is the same eye. Between the farthest pair of one eye
# (0.338) and the closest pair of two eyes (0.408) in docs/reports/sprint-15-part2.md; provisional.
SAME_SAVED_EYE = 0.37
_ENROL_LOCK = threading.Lock()


class EnrollmentRefused(ValueError):
    """The probe did not pass quality (or is not a usable code)."""


def _check_threshold(t: object) -> None:
    if isinstance(t, bool) or not isinstance(t, int | float) or not math.isfinite(t):
        raise ValueError("threshold must be a finite number")
    if not -0.5 < t < 0.5:
        raise ValueError("threshold must be in (-0.5, 0.5) (normalised HD)")


@dataclass(frozen=True)
class ThresholdSpec:
    """An operating threshold from the P7-T7 evaluation (``scripts/iris_eval.py``)."""

    threshold: float  # normalised HD: accept when best <= threshold
    code_format: str
    matcher: str
    target_fmr: float
    subjects: int
    genuine: int
    impostor: int
    report: str  # e.g. docs/reports/p7-t7.md

    def __post_init__(self) -> None:
        _check_threshold(self.threshold)
        if not 0 < self.target_fmr < 1:
            raise ValueError("target_fmr must be in (0, 1)")
        if self.subjects < 3 or self.genuine < 2 or self.impostor < 2:
            raise ValueError("a threshold needs an evaluation with n stated")
        if not 1.0 - 0.05 ** (1.0 / self.pairs) <= self.target_fmr:  # zero errors, 95 %
            raise ValueError("target FMR not shown by this many pairs of people (about 3/n)")
        if not re.fullmatch(r"docs/reports/[\w.-]+\.md", self.report):
            raise ValueError("a threshold must name its report in docs/reports/")

    @property
    def pairs(self) -> int:
        """Independent impostor trials: pairs of people, never comparisons (ISSUE-070)."""
        return min(self.impostor, self.subjects * (self.subjects - 1) // 2)

    @property
    def templates_per_person(self) -> int:
        """Comparisons behind each pair in the evaluation: ``target_fmr`` holds for a
        search over at most this many templates of one person."""
        return max(1, self.impostor // self.pairs)

    def false_match_bound(self, templates: Iterable[int]) -> float:
        """Upper bound of a false match in a search over people with these template
        counts (sum of the single risks)."""
        per = self.templates_per_person
        return self.target_fmr * sum(math.ceil(n / per) for n in templates)


@dataclass(frozen=True)
class DemoThreshold:
    """A limit nobody has tested on enough people (A36). It says nothing about how often
    a stranger is accepted, so it works only where the caller asked for a demo."""

    threshold: float
    code_format: str
    matcher: str
    source: str  # where the number comes from, in words

    def __post_init__(self) -> None:
        _check_threshold(self.threshold)
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("a demo threshold must say where it comes from")

    @property
    def templates_per_person(self) -> int:
        return MAX_DEMO_TEMPLATES


AnyThreshold = ThresholdSpec | DemoThreshold


@dataclass(frozen=True)
class VerifyResult:
    decision: str  # match | no_match | no_decision
    best_hd: float | None  # for the caller (and tests); never in events
    bits: int | None  # common bits at the best shift
    templates: int
    reason: str = ""  # no_decision: no_templates|gallery_error|too_many_templates|
    # too_few_bits|unclear|quality|liveness; the live path adds more (docs/events.md)
    demo: bool = False  # made with a DemoThreshold: not a real recognition
    # Of a match: which eye (NONE: the template does not say). Never shown or logged (A41).
    eye: str = field(default=NONE, repr=False)

    def __post_init__(self) -> None:
        if self.decision not in DECISIONS:
            raise ValueError(f"decision must be one of {DECISIONS}")
        if self.eye not in (*EYES, NONE) or (self.eye != NONE and self.decision != "match"):
            raise ValueError("only a match can name an eye")

    def event_fields(self) -> dict[str, object]:
        """Scalars only, no distance (A26): decision, reason, counts and the demo flag."""
        return {
            "decision": self.decision,
            "reason": self.reason,
            "templates": self.templates,
            "demo": self.demo,
        }


@dataclass(frozen=True)
class IdentifyResult:
    subject: str | None  # None: no gallery template within the threshold
    best_hd: float | None
    skipped_subjects: int = 0  # subjects with a gallery_error

    def event_fields(self) -> dict[str, object]:
        return {"identified": self.subject is not None, "skipped": self.skipped_subjects}


def enroll(
    store: TemplateStore,
    code: IrisCode,
    *,
    quality_passed: bool,
    quality: Mapping[str, float] | None = None,
    min_usable_bits: int = 4096,
    eye: str = NONE,
) -> str:
    if quality_passed is not True:
        raise EnrollmentRefused("enrolment needs an image that passed iris quality")
    if not isinstance(code, IrisCode):
        raise EnrollmentRefused("not an iris code")
    if code.usable_bits < min_usable_bits:
        raise EnrollmentRefused(f"too few usable bits ({code.usable_bits} < {min_usable_bits})")
    record = TemplateRecord(code.format, to_payload(code), dict(quality or {}), eye)
    with _ENROL_LOCK:  # the per-subject template limit is checked and used atomically
        return store.save(record)


def check_eye(store: TemplateStore, code: IrisCode, eye: str) -> str:
    """Does ``code`` fit the word ``eye``? "" = yes or nobody can know; else the reason. One code
    under the wrong word would be a false alarm, or an alarm that never comes."""
    saved = _load(store)
    if saved.error:
        raise TemplateError("a saved template cannot be read")  # never enrol next to it unseen
    probe = Probe(code)
    near = {word: _nearest(probe, saved.of(word)) for word in EYES}
    other = near[LEFT if eye == RIGHT else RIGHT]
    if other is not None and other <= SAME_SAVED_EYE:
        return "saved_as_other_eye"
    own = near[eye]
    if own is not None and own > SAME_SAVED_EYE:
        return "not_the_saved_eye"
    return ""


@dataclass(frozen=True)
class _Subject:
    codes: tuple[PackedCode, ...]
    error: str | None  # damaged | stale_format | None
    eyes: tuple[str, ...] = field(default=(), repr=False)  # one word for each code

    def of(self, eye: str) -> tuple[PackedCode, ...]:
        return tuple(c for c, word in zip(self.codes, self.eyes, strict=True) if word == eye)


class Gallery:
    """Every subject's templates, decrypted and packed once (A26)."""

    def __init__(self, stores: Iterable[TemplateStore]) -> None:
        self._subjects: dict[str, _Subject] = {}
        for store in stores:
            self._subjects[store.subject] = _load(store)

    @property
    def subjects(self) -> list[str]:
        return sorted(self._subjects)

    @property
    def errors(self) -> dict[str, int]:
        """Counts per error kind (for a ``gallery_error`` event), never names."""
        out: dict[str, int] = {}
        for s in self._subjects.values():
            if s.error:
                out[s.error] = out.get(s.error, 0) + 1
        return out

    def verify(self, subject: str, probe: IrisCode, spec: AnyThreshold) -> VerifyResult:
        result = self._verify(subject, probe, spec)
        return replace(result, demo=isinstance(spec, DemoThreshold))

    def _verify(self, subject: str, probe: IrisCode, spec: AnyThreshold) -> VerifyResult:
        _check_spec(spec, probe, (ThresholdSpec, DemoThreshold))
        entry = self._subjects.get(subject)
        if entry is None or not entry.codes:
            if entry is not None and entry.error:
                return VerifyResult("no_decision", None, None, 0, "gallery_error")
            return VerifyResult("no_decision", None, None, 0, "no_templates")
        if entry.error:
            return VerifyResult("no_decision", None, None, len(entry.codes), "gallery_error")
        if len(entry.codes) > spec.templates_per_person:
            return VerifyResult("no_decision", None, None, len(entry.codes), "too_many_templates")
        return _which(Probe(probe), entry, spec)

    def identify(self, probe: IrisCode, spec: ThresholdSpec) -> IdentifyResult:
        _check_spec(spec, probe)
        usable = [len(e.codes) for e in self._subjects.values() if not e.error]
        bound = spec.false_match_bound(usable)
        if bound > MAX_FALSE_IDENTIFICATION:
            raise ValueError(
                f"threshold not valid for this gallery: up to {bound:.0%} false identification "
                f"({len(usable)} people), allowed {MAX_FALSE_IDENTIFICATION:.0%}"
            )
        rotated = Probe(probe)
        best_subject, best_hd, skipped = None, None, 0
        for name, entry in sorted(self._subjects.items()):
            if entry.error:
                skipped += 1
                continue
            r = _best(rotated, entry.codes, spec)
            if r.best_hd is not None and (best_hd is None or r.best_hd < best_hd):
                best_subject, best_hd = name, r.best_hd
        if best_hd is None or best_hd > spec.threshold:
            return IdentifyResult(None, best_hd, skipped)
        return IdentifyResult(best_subject, best_hd, skipped)


def _load(store: TemplateStore) -> _Subject:
    try:
        records = store.load_all()
    except TemplateError:
        return _Subject((), "damaged")
    codes = []
    eyes = tuple(record.eye for _, record in records)
    for _, record in records:
        try:
            codes.append(PackedCode(from_payload(record.code_format, record.payload)))
        except TemplateFormatError:
            return _Subject((), "stale_format")
    return _Subject(tuple(codes), None, eyes)


def _check_spec(
    spec: AnyThreshold, probe: IrisCode, kinds: tuple[type, ...] = (ThresholdSpec,)
) -> None:
    if not isinstance(spec, kinds):
        raise TypeError("a ThresholdSpec from the P7-T7 evaluation is needed")
    if spec.code_format != probe.format:
        raise ValueError(f"threshold is for {spec.code_format}, the probe is {probe.format}")
    if spec.matcher != MATCHER_VERSION:
        raise ValueError(f"threshold is for matcher {spec.matcher}, this is {MATCHER_VERSION}")


def _which(probe: Probe, entry: _Subject, spec: AnyThreshold) -> VerifyResult:
    """The decision over all codes of one person, and which eye it was. Every code is compared,
    whatever comes out: the work must not depend on the eye."""
    found = [probe.against(code) for code in entry.codes]
    parts = {
        word: _decide([r for r, w in zip(found, entry.eyes, strict=True) if w == word], spec)
        for word in (RIGHT, LEFT)
    }
    everything = _decide(found, spec)
    right, left = parts[RIGHT], parts[LEFT]
    if right.templates and left.templates:
        near = [math.inf if r.best_hd is None else r.best_hd for r in (right, left)]
        eye = closer_entry(near[0], near[1], spec.threshold)
        if eye == UNCLEAR:
            reason = "too_few_bits" if math.inf in near else UNCLEAR
            return replace(everything, decision="no_decision", reason=reason)
    elif right.decision == "match":
        eye = RIGHT
    else:
        eye = LEFT if left.decision == "match" else NONE
    # A match with NONE: only a code without a word fits. It is this person, but nobody knows
    # which eye it was.
    return replace(everything, eye=eye) if everything.decision == "match" else everything


def _nearest(probe: Probe, codes: tuple[PackedCode, ...]) -> float | None:
    found = [r.hd_norm for code in codes if (r := probe.against(code)) is not None]
    return min(found, default=None)


def _best(probe: Probe, codes: tuple[PackedCode, ...], spec: AnyThreshold) -> VerifyResult:
    return _decide([probe.against(code) for code in codes], spec)


def _decide(found: Sequence[MatchResult | None], spec: AnyThreshold) -> VerifyResult:
    best = min((r for r in found if r is not None), key=lambda r: r.hd_norm, default=None)
    if best is None:
        return VerifyResult("no_decision", None, None, len(found), "too_few_bits")
    decision = "match" if best.hd_norm <= spec.threshold else "no_match"
    return VerifyResult(decision, best.hd_norm, best.common_bits, len(found))


@dataclass(frozen=True)
class Attempt:
    """One verification attempt: the probe, the timestamp of the frame it came from,
    and what was checked before matching."""

    probe: IrisCode
    quality_passed: bool
    liveness: LivenessResult | None  # None = liveness was skipped
    probe_ts_ns: int = -1  # SensorTimestamp of the probe frame


def verify_attempt(
    gallery: Gallery, subject: str, attempt: Attempt, spec: AnyThreshold
) -> VerifyResult:
    """1:1 with the P8 gate: no match without passed quality and passed liveness."""
    demo = isinstance(spec, DemoThreshold)
    if attempt.quality_passed is not True:
        return VerifyResult("no_decision", None, None, 0, "quality", demo)
    if not isinstance(attempt.liveness, LivenessResult) or not attempt.liveness.passed:
        return VerifyResult("no_decision", None, None, 0, "liveness", demo)
    if not attempt.liveness.covers(attempt.probe_ts_ns):
        return VerifyResult("no_decision", None, None, 0, "liveness", demo)  # another capture
    return gallery.verify(subject, attempt.probe, spec)


def identify_attempt(gallery: Gallery, attempt: Attempt, spec: ThresholdSpec) -> IdentifyResult:
    """1:N with the same P8 gate as ``verify_attempt`` (no identity without quality and
    liveness of this capture)."""
    ok = (
        attempt.quality_passed is True
        and isinstance(attempt.liveness, LivenessResult)
        and attempt.liveness.passed
        and attempt.liveness.covers(attempt.probe_ts_ns)
    )
    if not ok:
        return IdentifyResult(None, None, 0)
    return gallery.identify(attempt.probe, spec)


def verify(store: TemplateStore, probe: IrisCode, spec: ThresholdSpec) -> VerifyResult:
    """One subject, loading its templates now (tests and tools; the app keeps a
    ``Gallery``)."""
    return Gallery([store]).verify(store.subject, probe, spec)


def identify(
    stores: Iterable[TemplateStore], probe: IrisCode, spec: ThresholdSpec
) -> IdentifyResult:
    return Gallery(stores).identify(probe, spec)
