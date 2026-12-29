"""The live path for one person in front of the camera (Sprint 14, S14-T5, A36).

    verify:  aim → wait a random time → flash → 4 s of frames → ``conclude``
    enrol:   aim → collect the sharpest pictures of 2 s → check they agree → store one

**With infrared (S15-P5, A38, ISSUE-082)** the light may be on for 5 s at a time and 15 s in any
minute, so an attempt has three parts with a dark rest of 1 s between them::

    aim: a pulse of at most 5 s (a second one if needed) → dark →
    measure: one pulse of 4.5 s = at least 0.5 s before the flash, 1.5 s + 0.2 s after it → dark →
    watch: one pulse of 4.65 s, only if that much is left. If not, the look is ``blind``

An aiming pulse starts only when enough light is left for the measurement after it. The flash
comes at a random time inside the second pulse, and only when the light will last long
enough after it. If the eye is lost, the light goes off at once.

**Aim:** the newest frame only (older ones are skipped), a hint for the person, until the
eye was right for ``READY_S``. **Wait:** from here every frame counts. The flash comes
``MIN_WAIT_S`` to ``MAX_WAIT_S`` later, at a time nobody can know (system random numbers),
and only when the last half second is complete. An eye that is lost goes back to aiming.
The whole aiming time is limited.

**After the measurement (S18-T6, A41, A42)** the eye is watched for 4.5 s more, after every attempt
with a flash: did it look to one side, or up? Nobody may see that something happened there. So
everybody hears the same words, the guide says nothing while it watches, and everything comes at a
**fixed moment** of the frames' clock: the end of the measurement ``MEASURED_S`` after its last
frame, "done" and the end of the light ``DONE_S``, the answer ``ANSWER_S`` after the watching.
Without that, the longer search for an eye that looks away would give it away. (Known
limit: at 60 fps the program can fall behind by more than ``MEASURED_S`` during the measurement,
ISSUE-109.)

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

import math
import random
import secrets
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Protocol

import numpy as np

from iriskey.app.attempt import (
    AFTER_WINDOW_S,
    AttemptAnalysis,
    FlowOutcome,
    Shot,
    circle_of,
    code_of,
    conclude,
    place_of,
    watch_tracker,
)
from iriskey.app.biometrics import (
    AnyThreshold,
    EnrollmentRefused,
    Gallery,
    VerifyResult,
    check_eye,
    enroll,
)
from iriskey.app.guide import TEXTS, Guide
from iriskey.app.light import Light, LightError, RoomLight
from iriskey.app.meter import LightMeter
from iriskey.app.tries import TryLimit
from iriskey.app.verify_flow import MAX_BLINK_MS, Emit
from iriskey.camera.capture import CaptureManager
from iriskey.camera.source import SourceFailedError
from iriskey.core.bus import BusClosedError
from iriskey.core.eyes import NONE
from iriskey.core.frame import Frame
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import Scale
from iriskey.modules.eye.quality import IrisQuality, QualityResult
from iriskey.modules.eye.tracker import PupilTracker
from iriskey.sinks.templates import TemplateStore
from iriskey.stimulus.controller import StimulusError
from iriskey.vision.gaze import WATCH_S, GazeWatch
from iriskey.vision.iris import IrisCode, IrisSegmenter, hamming
from iriskey.vision.liveness import Calibration, LivenessResult
from iriskey.vision.plr import RESPONSE_S, WINDOW_S

AIM_TIMEOUT_S = 20.0  # verify: from the first frame to the flash
ENROL_TIMEOUT_S = 40.0
MIN_WAIT_S, MAX_WAIT_S = 1.5, 4.0  # the flash, after the eye was right
LOST_S = 0.3  # shorter than this may be a blink
SLOT_S, SLOTS, MIN_SHOTS = 0.4, 5, 3  # enrol: the sharpest picture of each slot
SAME_EYE_HD = 0.30  # pictures of one enrolment must agree this well (provisional, A36)
QUEUE_FRAMES = 600  # the bus also limits the memory (256 MB: about 3 s at 60 fps)

# Infrared pulses (A38). They must fit ``safety.ir.HARD_LIMITS``; a test checks that.
AIM_PULSE_S = 5.0
MEASURE_PULSE_S = 4.5
ENROL_PULSE_S = 2.5  # SLOT_S x SLOTS, and a little for the first frames
SETTLE_S = 0.05  # frames of the first moment may be half dark
WATCH_PULSE_S = WATCH_S + SETTLE_S + 0.1  # a look to one side or up; if this much light is left
MEASURED_S = 0.5  # after the last frame of the measurement: time to work off what was waiting
DONE_S = 0.4  # from the end of the watching to "done": more than the slowest search of a picture
ANSWER_S = 1.0  # from the end of the watching to the answer: more than the decision ever takes
AFTER_FLASH_S = RESPONSE_S + AFTER_WINDOW_S + 0.05  # light that is needed after the flash
# The flash, counted from the light. The first good moment is about 0.6 s (half a second
# before the flash must be complete).
PULSE_MIN_WAIT_S, PULSE_MAX_WAIT_S = 0.8, MEASURE_PULSE_S - AFTER_FLASH_S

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
        light: Light | None = None,
        meter: LightMeter | None = None,
        rng: random.Random | None = None,
        look_hold_s: float = 1.8,
    ) -> None:
        """``settings``: the ``eye`` module's settings (detector). ``settled``: the frame
        has the exposure that was asked for. ``light``: None = the light of the room.
        ``meter``: sets the exposure while the person aims, and then says itself what is
        ``settled`` (A39). ``rng``: tests only. ``look_hold_s``: how long the eye must look to
        one side or up after the measurement (A41, A42)."""
        self._feed = feed
        self._scale = scale
        self._emit = emit
        self._tell = tell
        self._tag = {"attempt_id": attempt_id, "input": source}
        self._meter = meter
        self._settled = settled if meter is None else meter.settled
        self._light: Light = light if light is not None else RoomLight()
        self._lit_from = 0  # ns: frames before this moment do not count
        self._now_ns = 0  # the time of the last frame
        self._pulses = 0
        self._rng = rng if rng is not None else secrets.SystemRandom()
        self._tracker = make_tracker(make_detector(settings), scale, fps, MAX_BLINK_MS)
        self._settings, self._fps = settings, fps
        self._quality = IrisQuality()
        self._guide = Guide(scale)
        self._gaze = GazeWatch(scale.px_per_mm, look_hold_s)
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
        try:
            analysis = self._measure(flash, tries)
            if isinstance(analysis, str):
                return refused(analysis)
            self._light.off()
            answer_ns = self._watch()
        finally:
            self._light.off()
        self._say("done")
        outcome = conclude(analysis, gallery, subject, limit, calibration, self._scale)
        if outcome.verify.decision == "match":
            tries.forgive()
        self._wait_until(answer_ns)
        return replace(outcome, look=self._gaze.result())

    def _watch(self) -> int:
        """Watch the eye for ``WATCH_S``, whatever it does: no words, no early end. Returns when the
        answer leaves (frames' clock). Without light, or without frames, the look is ``blind``."""
        too_little = self._light.timed and self._light.left_s() < WATCH_PULSE_S
        dark = too_little or bool(self._light_on(WATCH_PULSE_S))  # no limit is raised for this
        self._say("wait")  # with infrared after the dark rest: from now on a look is seen
        if dark:
            return self._now_ns + int(ANSWER_S * 1e9)
        tracker: PupilTracker | None = None
        while not self._gaze.done:
            frame = self._next(newest=True)  # never far behind the camera
            if frame is None:
                return self._now_ns  # no more frames: nothing to wait for
            if frame.sensor_ts_ns < self._lit_from:
                continue
            tracker = tracker or self._sideways(frame)
            tracker.update(frame.index, frame.sensor_ts_ns, frame.pixels)
            self._gaze.add(frame.sensor_ts_ns, place_of(tracker.last_pupil))
        end_ns = self._gaze.started_ns + int(WATCH_S * 1e9)
        self._wait_until(end_ns + int(DONE_S * 1e9))  # infrared is off by then, always by itself
        return end_ns + int(ANSWER_S * 1e9)

    def _sideways(self, frame: Frame) -> PupilTracker:
        last = self._gaze.last_place
        centre = None if last is None else (last.cx, last.cy)
        shape = frame.pixels.shape[0], frame.pixels.shape[1]
        return watch_tracker(self._settings, centre, shape, self._scale, self._fps, MAX_BLINK_MS)

    def _wait_until(self, end_ns: int) -> None:
        while self._now_ns < end_ns:
            if self._next(newest=True) is None:
                return

    def _measure(self, flash: Flash, tries: TryLimit) -> AttemptAnalysis | str:
        """The frames around one flash, or the reason why there was none."""
        window_s = RESPONSE_S if self._light.timed else WINDOW_S
        while True:
            reason = self._aim(AIM_TIMEOUT_S, MEASURE_PULSE_S)
            reason = reason or self._light_on(MEASURE_PULSE_S)
            if reason:
                return reason
            analysis = AttemptAnalysis(self._tracker, self._quality, window_s)
            state = self._wait_for_flash(analysis)
            if state == "flash":
                break
            self._light.off()
            if state != "lost":
                return state
        tries.start()  # before the flash: ending the program now does not hide the try
        try:
            analysis.set_onset(flash())
        except StimulusError:
            return "no_stimulus"
        while not analysis.done:
            frame = self._next()
            if frame is None:
                analysis.hole = True
                break
            analysis.add(frame, settled=self._settled(frame))
            self._gaze.before(frame.sensor_ts_ns, place_of(self._tracker.last_pupil))
        self._wait_until(analysis.end_ns + int(MEASURED_S * 1e9))
        return analysis

    def _wait_for_flash(self, analysis: AttemptAnalysis) -> str:
        """``flash``: now; ``lost``: aim again; anything else: the reason to stop."""
        timed = self._light.timed
        waits = (PULSE_MIN_WAIT_S, PULSE_MAX_WAIT_S) if timed else (MIN_WAIT_S, MAX_WAIT_S)
        wait_ns = int(self._rng.uniform(*waits) * 1e9)
        first: int | None = None
        bad_since: int | None = None
        while True:
            frame = self._next()
            if frame is None:
                return "frames_ended"
            now = frame.sensor_ts_ns
            if now < self._lit_from:
                continue
            first = now if first is None else first
            if self._late(now):
                return "aim_timeout"
            if self._light.lasting_s() < AFTER_FLASH_S:  # too late for a flash in this pulse
                return "lost"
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

    def enrol(self, store: TemplateStore, eye: str = NONE) -> EnrolOutcome:
        """``eye``: right or left, of the person; it is saved inside the encrypted file."""
        count = len(store.names())
        best = self.best_code()
        if isinstance(best, str):
            return EnrolOutcome("refused", best, count)
        code, shot = best
        reason = "" if eye == NONE else check_eye(store, code, eye)
        if reason:
            return EnrolOutcome("refused", reason, count)
        try:
            quality = {"edge_blur_px": shot.blur}
            enroll(store, code, quality_passed=True, quality=quality, eye=eye)
        except EnrollmentRefused:
            return EnrolOutcome("refused", "too_few_bits", count)
        return EnrolOutcome("stored", "", len(store.names()))

    def best_code(self) -> tuple[IrisCode, Shot] | str:
        """Aim, take pictures for two seconds, and give the iris code that agrees best with the
        others; or the reason why there is none. Stores nothing. **No liveness check.**"""
        while True:
            try:
                reason = self._aim(ENROL_TIMEOUT_S, ENROL_PULSE_S)
                reason = reason or self._light_on(ENROL_PULSE_S)
                if reason:
                    return reason
                shots = self._collect()
            finally:
                self._light.off()
            if shots is not None:
                break
        self._say("done")
        if len(shots) < MIN_SHOTS:
            return "few_good_pictures"
        segmenter = IrisSegmenter()
        codes = [(code_of(segmenter, shot), shot) for shot in shots]
        best = most_typical([(code, shot) for code, shot in codes if code is not None])
        return "pictures_disagree" if best is None else best

    def _collect(self) -> list[Shot] | None:
        """The sharpest good picture of each slot; None: the eye was lost, aim again."""
        best: list[Shot | None] = [None] * SLOTS
        first: int | None = None
        bad_since: int | None = None
        while True:
            frame = self._next()
            if frame is None:
                break
            now = frame.sensor_ts_ns
            if now < self._lit_from:
                continue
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

    def _aim(self, timeout_s: float, then_s: float) -> str:
        """Guide the person until the eye is right. Returns "" or the reason to stop.
        ``then_s``: the light that must be left for the pulse after the aiming."""
        self._guide.restart()
        while True:
            if self._light.lasting_s() <= 0:  # infrared: the first pulse, or the last is over
                reason = self._light_on(AIM_PULSE_S, then_s)
                if reason:
                    return reason
                self._guide.restart()
            frame = self._next(newest=True)
            if frame is None:
                return "frames_ended"
            now = frame.sensor_ts_ns
            if self._deadline is None:  # counts through every return to aiming
                self._deadline = now + int(timeout_s * 1e9)
            if self._late(now):
                return "aim_timeout"
            if now < self._lit_from or not self._settled(frame):
                continue
            if self._meter is not None and self._meter.adjust(frame):
                self._guide.restart()  # "good" must be earned with the new exposure
                continue
            self._look(frame)
            if self._guide.ready(now):
                self._light.off()
                return ""

    def _next(self, *, newest: bool = False) -> Frame | None:
        frame = self._feed.next(newest=newest)
        if frame is not None:
            self._now_ns = frame.sensor_ts_ns
        self._light.beat()
        return frame

    def _light_on(self, seconds: float, then_s: float = 0.0) -> str:
        """Infrared: wait for the rest between two pulses, then switch on. Returns "" or the
        reason why there is no light. The light of the room needs nothing."""
        if not self._light.timed:
            return ""
        self._light.off()  # a pulse at its end may still be "on" for a few milliseconds
        if self._light.left_s() < seconds + then_s:
            return "aim_timeout" if self._pulses else "light_limit"
        while self._light.wait_s(seconds) > 0:  # frames go by in the dark
            if math.isinf(self._light.wait_s(seconds)):
                return "light_limit"
            if self._next(newest=True) is None:
                return "frames_ended"
        try:
            on_ns = self._light.pulse(seconds)
        except LightError:
            return "no_light"
        self._pulses += 1
        self._lit_from = on_ns + int(SETTLE_S * 1e9)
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
