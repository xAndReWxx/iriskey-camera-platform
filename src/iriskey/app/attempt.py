"""One verification attempt, frame by frame (Sprint 14; split out of ``verify_flow``).

``AttemptAnalysis`` takes the frames around one flash, in order, and keeps only what the
decision needs: the pupil size over time, the good pictures of the last ``BASELINE_S``
before the flash, and the frame with the smallest pupil after it. Replay and live camera
use the same code; the only difference is **when the flash time is known**: a replay sets
it before the first frame, the live path (``app.live``) in the middle.

``conclude`` turns it into a decision (``VerifyResult``) with the rules of A28, A31 and A34:

- the picture that is compared is the **sharpest good one** of the baseline (the smallest
  ``edge_blur_px`` of the frames that passed iris quality);
- the pupil must be tracked in **every** frame of the baseline, near the compared one, so
  nobody can swap a print for an eye there;
- lost frames, or a changed exposure, make the liveness ``invalid``;
- the frame that shows the reflex must show the same iris as the compared picture, and it
  must really show the smallest pupil: a reflex that only bad pictures show may belong to
  another eye (ISSUE-083);
- the pupil must get smaller **compared with its iris**: a print that is pulled back gets
  smaller too, but as a whole (ISSUE-084);
- without a match limit or without liveness ranges there is **never** a match.

Pictures stay in memory and are gone when the attempt ends.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

import numpy as np

from iriskey.app.biometrics import (
    AnyThreshold,
    Attempt,
    DemoThreshold,
    Gallery,
    VerifyResult,
    verify_attempt,
)
from iriskey.core.eyes import NONE
from iriskey.core.frame import Frame
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import Scale
from iriskey.modules.eye.detector import PupilResult
from iriskey.modules.eye.quality import IrisQuality, QualityResult
from iriskey.modules.eye.tracker import PupilTracker
from iriskey.vision.gaze import PupilPlace
from iriskey.vision.iris import (
    Circle,
    IrisCode,
    IrisSegmentation,
    IrisSegmenter,
    encode,
    hamming,
    normalize,
)
from iriskey.vision.liveness import Calibration, LivenessResult, evaluate
from iriskey.vision.plr import (
    BASELINE_S,
    MAX_RESPONSE_GAP_S,
    RAW_MEDIAN,
    RESPONSE_S,
    WINDOW_S,
    PlrError,
    features,
    running_median,
)

MAX_DRIFT = 0.5  # x pupil diameter: the tracked pupil must stay this close to the picture
AFTER_WINDOW_S = 0.2  # a little more than the PLR window
NEAR_SMALLEST = 1.03  # x the smallest pupil: only such a frame can show whose reflex it was.
# Must stay well below any constriction that counts (``Calibration.ca_bpd_min``).
MAX_SIZE_CHANGE = 0.05  # iris size, compared picture to reflex frame (about 6 mm of distance)
_NOT_LOOKED = QualityResult(False, ())


@dataclass(frozen=True)
class Shot:
    """A picture good enough for an iris code (in memory only)."""

    pixels: np.ndarray
    pupil: Circle
    ts_ns: int
    blur: float


@dataclass(frozen=True)
class Look:
    """What one frame showed (for the guide)."""

    pupil: PupilResult | None
    quality: QualityResult


@dataclass(frozen=True)
class FlowOutcome:
    verify: VerifyResult
    liveness: LivenessResult
    frames: int
    pupil_found: int
    look: str = field(default=NONE, repr=False)  # to which side after the flash (A41); hidden


def place_of(pupil: PupilResult | None) -> PupilPlace | None:
    if pupil is None:
        return None
    return PupilPlace(pupil.cx, pupil.cy, pupil.major, pupil.minor, pupil.angle, pupil.top_coverage)


WATCH_HALF_PX = 320  # an eye that looks far to the side moves by up to 16 mm in the picture


def watch_tracker(
    settings: Mapping[str, object],
    centre: tuple[float, float] | None,
    picture: tuple[int, int],
    scale: Scale,
    fps: float,
    max_blink_ms: float,
) -> PupilTracker:
    """The search while a person may look to the side or up: for turned eyes, and only around
    ``centre``, the last pupil. The region of the settings is for an eye that looks straight; one
    near its border would leave it. ``picture``: height, width."""
    region: dict[str, object] = {}
    if centre is not None:
        (x, y), (high, wide) = (round(centre[0]), round(centre[1])), picture
        region = {
            "roi_x0": max(0, x - WATCH_HALF_PX),
            "roi_y0": max(0, y - WATCH_HALF_PX),
            "roi_x1": min(wide, x + WATCH_HALF_PX),
            "roi_y1": min(high, y + WATCH_HALF_PX),
        }
    detector = make_detector({**settings, **region}, turned=True)
    return make_tracker(detector, scale, fps, max_blink_ms)


def circle_of(pupil: PupilResult) -> Circle:
    return Circle(pupil.cx, pupil.cy, pupil.diameter / 2)


class AttemptAnalysis:
    def __init__(
        self, tracker: PupilTracker, quality: IrisQuality, window_s: float = WINDOW_S
    ) -> None:
        """``window_s``: how long the pupil is watched after the flash (``vision.plr``)."""
        self._tracker = tracker
        self._quality = quality
        self.window_s = window_s
        self.onset_ns: int | None = None
        self.frames = 0
        self.pupil_found = 0
        self.hole = False  # frames missing, or the exposure changed
        self.ts: list[int] = []
        self.diameters: list[float | None] = []
        self._shots: deque[Shot] = deque()  # good pictures, at most BASELINE_S old
        self._path: deque[tuple[int, Circle | None]] = deque()  # the pupil in each frame
        self.reflex: Shot | None = None  # good picture with the smallest pupil after the flash
        self._radii: list[float] = []  # px, the pupil after the flash in every picture
        self._last_index: int | None = None

    def set_onset(self, onset_ns: int) -> None:
        """The time of the flash, on the frames' clock. Set once."""
        if self.onset_ns is not None:
            raise RuntimeError("an attempt has one flash")
        self.onset_ns = int(onset_ns)

    @property
    def done(self) -> bool:
        return self.onset_ns is not None and bool(self.ts) and self.ts[-1] > self.end_ns

    @property
    def end_ns(self) -> int:
        assert self.onset_ns is not None  # noqa: S101
        return self.onset_ns + int((self.window_s + AFTER_WINDOW_S) * 1e9)

    @property
    def baseline_ready(self) -> bool:
        """Before the flash: the last ``BASELINE_S`` are complete, the pupil was tracked
        all the time and there is a picture to compare. Only then is a flash useful."""
        return (
            bool(self.ts)
            and self.ts[-1] - self.ts[0] >= BASELINE_S * 1e9
            and bool(self._shots)
            and all(place is not None for _, place in self._path)
        )

    def add(self, frame: Frame, *, settled: bool = True) -> Look:
        """``settled``: the frame was taken with the exposure that was asked for."""
        now = frame.sensor_ts_ns
        onset = self.onset_ns
        self.frames += 1
        if self._last_index is not None and frame.index != self._last_index + 1:
            self.hole = True
        if self.ts and (onset is None or now > onset - BASELINE_S * 1e9):
            self.hole = self.hole or now - self.ts[-1] > MAX_RESPONSE_GAP_S * 1e9
        self.hole = self.hole or not settled
        self._last_index = frame.index
        r = self._tracker.update(frame.index, now, frame.pixels)
        pupil = self._tracker.last_pupil
        self.ts.append(now)
        usable = r.found and "occluded" not in r.flags
        self.diameters.append(float(r.diameter_mm) if usable and r.diameter_mm else None)
        self.pupil_found += int(r.found)
        quality = _NOT_LOOKED
        if onset is None or now < onset:
            start = (now if onset is None else onset) - int(BASELINE_S * 1e9)
            self._path.append((now, circle_of(pupil) if pupil is not None else None))
            while self._path and self._path[0][0] < start:
                self._path.popleft()
            while self._shots and self._shots[0].ts_ns < start:
                self._shots.popleft()
            if onset is None or now >= start:  # a replay may start long before the flash
                quality = self._quality.assess(frame.pixels, pupil)
                if pupil is not None and usable and quality.passed:
                    self._shots.append(self._shot(frame, pupil))
        elif usable and pupil is not None and now <= onset + RESPONSE_S * 1e9:
            r_px = pupil.diameter / 2
            self._radii.append(r_px)
            if self.reflex is None or r_px < self.reflex.pupil.r:
                quality = self._quality.assess(frame.pixels, pupil)
                if quality.passed:
                    self.reflex = self._shot(frame, pupil)
        return Look(pupil, quality)

    @staticmethod
    def _shot(frame: Frame, pupil: PupilResult) -> Shot:
        return Shot(frame.pixels, circle_of(pupil), frame.sensor_ts_ns, pupil.edge_blur_px)

    @property
    def smallest_r(self) -> float | None:
        """The smallest pupil after the flash (px), in good and bad pictures, without single
        wrong measurements: the same running median as the reflex features use."""
        if not self._radii:
            return None
        return float(np.min(running_median(np.asarray(self._radii), RAW_MEDIAN)))

    def probe(self) -> Shot | None:
        """The sharpest good picture of the baseline."""
        if self.onset_ns is None:
            return None
        start = self.onset_ns - int(BASELINE_S * 1e9)
        shots = [s for s in self._shots if start <= s.ts_ns < self.onset_ns]
        return min(shots, key=lambda s: s.blur, default=None)

    def tracked_around(self, probe: Shot) -> bool:
        """The pupil was found in every baseline frame, near the probe's place."""
        assert self.onset_ns is not None  # noqa: S101
        start = self.onset_ns - int(BASELINE_S * 1e9)
        c = probe.pupil
        for ts, place in self._path:
            if not start <= ts < self.onset_ns:
                continue
            if place is None:
                return False
            if math.hypot(place.cx - c.cx, place.cy - c.cy) > MAX_DRIFT * 2 * c.r:
                return False
        return True


def read_iris(segmenter: IrisSegmenter, shot: Shot) -> tuple[IrisCode, IrisSegmentation] | None:
    seg = segmenter.segment(shot.pixels, shot.pupil)
    return None if seg is None else (encode(normalize(shot.pixels, seg)), seg)


def code_of(segmenter: IrisSegmenter, shot: Shot) -> IrisCode | None:
    found = read_iris(segmenter, shot)
    return None if found is None else found[0]


def conclude(
    analysis: AttemptAnalysis,
    gallery: Gallery,
    subject: str,
    limit: AnyThreshold | None,
    calibration: Calibration | None,
    scale: Scale,
) -> FlowOutcome:
    """The decision about one attempt. ``limit`` or ``calibration`` None = its file is
    missing: ``no_decision``."""
    if calibration is not None and calibration.scale_source != scale.source:
        calibration = None  # ranges in other millimetres say nothing here
    segmenter = IrisSegmenter()
    shot = analysis.probe()
    seen = read_iris(segmenter, shot) if shot is not None else None
    if analysis.hole:
        liveness = LivenessResult("invalid", ("dropped_frames",))
    else:
        tracked = shot is not None and analysis.tracked_around(shot)
        liveness = _liveness(analysis, calibration, shot.ts_ns if shot and tracked else None)
    if seen is not None and calibration is not None and liveness.passed:
        liveness = _same_eye(segmenter, seen, analysis, liveness, limit, calibration)
    demo = isinstance(limit, DemoThreshold)
    if seen is None or shot is None:
        result = VerifyResult("no_decision", None, None, 0, "quality")
    elif limit is None:
        result = VerifyResult("no_decision", None, None, 0, "no_threshold")
    else:
        attempt = Attempt(seen[0], quality_passed=True, liveness=liveness, probe_ts_ns=shot.ts_ns)
        result = verify_attempt(gallery, subject, attempt, limit)
    return FlowOutcome(replace(result, demo=demo), liveness, analysis.frames, analysis.pupil_found)


def _same_eye(
    segmenter: IrisSegmenter,
    probe: tuple[IrisCode, IrisSegmentation],
    analysis: AttemptAnalysis,
    live: LivenessResult,
    limit: AnyThreshold | None,
    calibration: Calibration,
) -> LivenessResult:
    """``live`` if the frame with the reflex shows the compared iris (ISSUE-069, 083), at the
    same size, with a pupil that is smaller **within that iris** (ISSUE-084); else invalid."""
    reflex, smallest = analysis.reflex, analysis.smallest_r
    if reflex is None or smallest is None or reflex.pupil.r > NEAR_SMALLEST * smallest:
        return LivenessResult("invalid", ("no_reflex_frame",))
    seen = read_iris(segmenter, reflex)
    if seen is None:
        return LivenessResult("invalid", ("no_reflex_frame",))
    if limit is None:
        return LivenessResult("invalid", ("no_threshold",))  # nothing to compare with
    same = hamming(probe[0], seen[0])
    if same is None or same.hd_norm > limit.threshold:
        return LivenessResult("invalid", ("eye_changed",))
    before, after = probe[1], seen[1]
    constriction = 1.0 - after.dilation / before.dilation
    if (
        abs(after.iris.r / before.iris.r - 1.0) > MAX_SIZE_CHANGE
        or constriction < calibration.ca_bpd_min
    ):
        return LivenessResult("invalid", ("size_changed",))
    return live


def _liveness(
    analysis: AttemptAnalysis, calibration: Calibration | None, probe_ts: int | None
) -> LivenessResult:
    offset = 0 if calibration is None else calibration.onset_offset_ns
    assert analysis.onset_ns is not None  # noqa: S101
    try:
        plr = features(
            analysis.ts, analysis.diameters, analysis.onset_ns, offset, analysis.window_s
        )
    except PlrError:
        return LivenessResult("invalid", ("plr",))
    # Bound to the compared picture and the frames after it (A28): without an unbroken
    # track around that picture there is no window, so the result is invalid.
    window = (probe_ts, analysis.ts[-1]) if probe_ts is not None and analysis.ts else None
    return evaluate(plr, calibration, window)
