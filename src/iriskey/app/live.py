"""The live path for one person in front of the camera (Sprint 14, S14-T5, A36).

    verify:  aim → wait a random time → flash → 4 s of frames → ``conclude``
    enrol:   aim → collect the sharpest pictures of 2 s → check they agree → store one

**Aim:** the newest frame only (older ones are skipped), a hint for the person, until the
eye was right for ``READY_S``. **Wait:** from here every frame counts. The flash comes
``MIN_WAIT_S`` to ``MAX_WAIT_S`` later, at a time nobody can know (system random numbers),
and only when the last half second is complete. An eye that is lost goes back to aiming.
The whole aiming time is limited.

A **random flash time** makes a video that simply runs useless, unless its reflex falls at the
right moment by luck: about the width of the accepted latency range divided by the waiting
range, on each try. That is one reason why the number of tries is limited (``app.tries``).
It does **not** stop a device that sees the flash and then starts its video: that needs no
luck (``docs/verify.md``, known limits).

``LiveSession`` knows nothing about cameras or GPIO: it gets frames from a feed and calls
``flash()``, which returns the flash time on the frames' clock. So the same code runs on
the camera and on drawn eyes in the tests.
"""

from __future__ import annotations

import random
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from iriskey.app.attempt import (
    AttemptAnalysis,
    FlowOutcome,
    Shot,
    circle_of,
    code_of,
    conclude,
)
from iriskey.app.biometrics import AnyThreshold, EnrollmentRefused, Gallery, VerifyResult, enroll
from iriskey.app.guide import TEXTS, Guide
from iriskey.app.tries import TryLimit
from iriskey.app.verify_flow import MAX_BLINK_MS, Emit
from iriskey.camera.capture import CaptureManager
from iriskey.camera.source import SourceFailedError
from iriskey.core.bus import BusClosedError
from iriskey.core.frame import Frame
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import Scale
from iriskey.modules.eye.quality import IrisQuality, QualityResult
from iriskey.sinks.templates import TemplateStore
from iriskey.stimulus.controller import StimulusError
from iriskey.vision.iris import IrisCode, IrisSegmenter, hamming
from iriskey.vision.liveness import Calibration, LivenessResult

AIM_TIMEOUT_S = 20.0  # verify: from the first frame to the flash
ENROL_TIMEOUT_S = 40.0
MIN_WAIT_S, MAX_WAIT_S = 1.5, 4.0  # the flash, after the eye was right
LOST_S = 0.3  # shorter than this may be a blink
SLOT_S, SLOTS, MIN_SHOTS = 0.4, 5, 3  # enrol: the sharpest picture of each slot
SAME_EYE_HD = 0.30  # pictures of one enrolment must agree this well (provisional, A36)
QUEUE_FRAMES = 600  # the bus also limits the memory (256 MB: about 3 s at 60 fps)

Tell = Callable[[str], None]
Flash = Callable[[], int]


class FrameFeed(Protocol):
    def next(self, *, newest: bool = False) -> Frame | None:
        """The next frame, or with ``newest`` the latest one (older ones are skipped).
        None: there are no more frames."""


class IterFeed:
    """Frames from a recording or a test, one after the other."""

    def __init__(self, frames: Iterable[Frame]) -> None:
        self._frames = iter(frames)

    def next(self, *, newest: bool = False) -> Frame | None:
        return next(self._frames, None)


class BusFeed:
    """Frames from the running camera. The queue is large enough to keep every frame of
    the measured part while the program is busy; a frame that does not fit is missing in
    the numbering, and the attempt is then invalid."""

    def __init__(self, manager: CaptureManager, hang_s: float) -> None:
        self._manager = manager
        self._hang_s = hang_s
        self._sub = manager.bus.subscribe("recognise", "fifo", maxsize=QUEUE_FRAMES)

    def next(self, *, newest: bool = False) -> Frame | None:
        while True:
            try:
                frame = self._sub.get(timeout=0.2)
                while newest and self._sub.stats().depth:
                    frame = self._sub.get(timeout=0.2)
                return frame
            except TimeoutError:
                if self._manager.silent_s > self._hang_s:
                    raise SourceFailedError(  # noqa: B904 - the timeout says nothing more
                        "the capture thread is stuck in the camera library"
                    )
            except BusClosedError:
                return None

    def close(self) -> None:
        self._sub.close()


@dataclass(frozen=True)
class EnrolOutcome:
    decision: str  # stored | refused
    reason: str
    templates: int  # of this subject, after this enrolment

    def event_fields(self) -> dict[str, object]:
        return {"decision": self.decision, "reason": self.reason, "templates": self.templates}


class LiveSession:
    def __init__(
        self,
        feed: FrameFeed,
        *,
        scale: Scale,
        fps: float,
        settings: Mapping[str, object],
        emit: Emit,
        tell: Tell,
        attempt_id: str,
        source: str,
        settled: Callable[[Frame], bool] = lambda _frame: True,
        rng: random.Random | None = None,
    ) -> None:
        """``settings``: the ``eye`` module's settings (detector). ``settled``: the frame
        has the exposure that was asked for. ``rng``: tests only."""
        self._feed = feed
        self._scale = scale
        self._emit = emit
        self._tell = tell
        self._tag = {"attempt_id": attempt_id, "input": source}
        self._settled = settled
        self._rng = rng if rng is not None else secrets.SystemRandom()
        self._tracker = make_tracker(make_detector(settings), scale, fps, MAX_BLINK_MS)
        self._quality = IrisQuality()
        self._guide = Guide(scale)
        self._said = ""
        self._deadline: int | None = None

    # --- verify -------------------------------------------------------------------------

    def verify(
        self,
        gallery: Gallery,
        subject: str,
        limit: AnyThreshold | None,
        calibration: Calibration | None,
        flash: Flash,
        tries: TryLimit,
    ) -> FlowOutcome:
        if tries.blocked_s() > 0:  # again, now that this process holds the camera lock
            return refused("too_many_tries")
        while True:
            reason = self._aim(AIM_TIMEOUT_S)
            if reason:
                return refused(reason)
            analysis = AttemptAnalysis(self._tracker, self._quality)
            state = self._wait_for_flash(analysis)
            if state == "flash":
                break
            if state != "lost":
                return refused(state)
        tries.start()  # before the flash: ending the program now does not hide the try
        try:
            analysis.set_onset(flash())
        except StimulusError:
            return refused("no_stimulus")
        while not analysis.done:
            frame = self._feed.next()
            if frame is None:
                analysis.hole = True
                break
            analysis.add(frame, settled=self._settled(frame))
        self._say("done")
        outcome = conclude(analysis, gallery, subject, limit, calibration, self._scale)
        if outcome.verify.decision == "match":
            tries.forgive()
        return outcome

    def _wait_for_flash(self, analysis: AttemptAnalysis) -> str:
        """``flash``: now; ``lost``: aim again; anything else: the reason to stop."""
        wait_ns = int(self._rng.uniform(MIN_WAIT_S, MAX_WAIT_S) * 1e9)
        first: int | None = None
        bad_since: int | None = None
        while True:
            frame = self._feed.next()
            if frame is None:
                return "frames_ended"
            now = frame.sensor_ts_ns
            first = now if first is None else first
            if self._late(now):
                return "aim_timeout"
            look = analysis.add(frame, settled=self._settled(frame))
            hint = self._guide.update(now, frame.pixels, look.pupil, look.quality)
            self._say(self._guide.shown)
            if hint == "ok":
                bad_since = None
            else:
                bad_since = now if bad_since is None else bad_since
            if analysis.hole or (bad_since is not None and now - bad_since > LOST_S * 1e9):
                return "lost"
            if now - first >= wait_ns and hint == "ok" and analysis.baseline_ready:
                return "flash"

    # --- enrol --------------------------------------------------------------------------

    def enrol(self, store: TemplateStore) -> EnrolOutcome:
        count = len(store.names())
        while True:
            reason = self._aim(ENROL_TIMEOUT_S)
            if reason:
                return EnrolOutcome("refused", reason, count)
            shots = self._collect()
            if shots is not None:
                break
        self._say("done")
        if len(shots) < MIN_SHOTS:
            return EnrolOutcome("refused", "few_good_pictures", count)
        segmenter = IrisSegmenter()
        codes = [(code_of(segmenter, shot), shot) for shot in shots]
        best = most_typical([(code, shot) for code, shot in codes if code is not None])
        if best is None:
            return EnrolOutcome("refused", "pictures_disagree", count)
        code, shot = best
        try:
            enroll(store, code, quality_passed=True, quality={"edge_blur_px": shot.blur})
        except EnrollmentRefused:
            return EnrolOutcome("refused", "too_few_bits", count)
        return EnrolOutcome("stored", "", len(store.names()))

    def _collect(self) -> list[Shot] | None:
        """The sharpest good picture of each slot; None: the eye was lost, aim again."""
        best: list[Shot | None] = [None] * SLOTS
        first: int | None = None
        bad_since: int | None = None
        while True:
            frame = self._feed.next()
            if frame is None:
                break
            now = frame.sensor_ts_ns
            first = now if first is None else first
            slot = int((now - first) / (SLOT_S * 1e9))
            if slot >= SLOTS:
                break
            if not self._settled(frame):
                continue
            hint, quality = self._look(frame)
            pupil = self._tracker.last_pupil
            if hint == "ok" and pupil is not None and quality.passed:
                bad_since = None
                old = best[slot]
                if old is None or pupil.edge_blur_px < old.blur:
                    best[slot] = Shot(frame.pixels, circle_of(pupil), now, pupil.edge_blur_px)
            else:
                bad_since = now if bad_since is None else bad_since
                if now - bad_since > LOST_S * 1e9:
                    return None
        return [shot for shot in best if shot is not None]

    # --- shared -------------------------------------------------------------------------

    def _aim(self, timeout_s: float) -> str:
        """Guide the person until the eye is right. Returns "" or the reason to stop."""
        self._guide.restart()
        while True:
            frame = self._feed.next(newest=True)
            if frame is None:
                return "frames_ended"
            now = frame.sensor_ts_ns
            if self._deadline is None:  # counts through every return to aiming
                self._deadline = now + int(timeout_s * 1e9)
            if self._late(now):
                return "aim_timeout"
            if not self._settled(frame):
                continue
            self._look(frame)
            if self._guide.ready(now):
                return ""

    def _late(self, now: int) -> bool:
        return self._deadline is not None and now > self._deadline

    def _look(self, frame: Frame) -> tuple[str, QualityResult]:
        self._tracker.update(frame.index, frame.sensor_ts_ns, frame.pixels)
        pupil = self._tracker.last_pupil
        quality = self._quality.assess(frame.pixels, pupil)
        hint = self._guide.update(frame.sensor_ts_ns, frame.pixels, pupil, quality)
        self._say(self._guide.shown)
        return hint, quality

    def _say(self, hint: str) -> None:
        """Each change of the hint: words for the person and a signed ``guide`` event."""
        if hint and hint != self._said:
            self._said = hint
            self._tell(TEXTS[hint])
            self._emit("guide", {"hint": hint, **self._tag})


def refused(reason: str, *, demo: bool = False) -> FlowOutcome:
    """``no_decision`` without a measurement."""
    result = VerifyResult("no_decision", None, None, 0, reason, demo)
    return FlowOutcome(result, LivenessResult("invalid", ("not_measured",)), 0, 0)


def most_typical(codes: list[tuple[IrisCode, Shot]]) -> tuple[IrisCode, Shot] | None:
    """The code closest to all the others, if at least ``MIN_SHOTS`` codes exist and all
    agree with it (else a wrong dark spot, or two eyes, may be among them)."""
    if len(codes) < MIN_SHOTS:
        return None
    best: tuple[float, int] | None = None
    for i, (code, _) in enumerate(codes):
        found = [hamming(code, other) for j, (other, _) in enumerate(codes) if j != i]
        distances = [f.hd_norm for f in found if f is not None]
        if len(distances) < len(codes) - 1 or max(distances) > SAME_EYE_HD:
            continue
        mean = float(np.mean(distances))
        if best is None or mean < best[0]:
            best = mean, i
    return None if best is None else codes[best[1]]
