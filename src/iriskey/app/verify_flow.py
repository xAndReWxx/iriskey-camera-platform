"""P9-T1: the verify flow on a sequence of frames (replay first; Sprint 12).

    frames → pupil per frame (tracker) → PLR features around the stimulus onset →
    liveness → first baseline frame with passing iris quality → segment → encode →
    the same iris in the frame that shows the reflex (ISSUE-069) →
    match (``verify_attempt``: no match without quality **and** liveness) → events

One attempt = the frames of one recording (about 0.5 s before the flash to 4 s after),
the stimulus onset on the frames' clock (``SensorTimestamp``, CLOCK_MONOTONIC; the
stimulus controller returns the same clock, A28), and the claimed subject. Frames are
read once, in order; only the two chosen frames' pixels are kept until the end of the
attempt (in memory, never written). Results leave as events with decisions and counts
only (A26): ``liveness_result`` and ``verify_result``.

**Whose reflex was it?** The matched frame comes from before the flash, the reflex from
after it. A print of the enrolled eye, swapped for a living person around the flash, would
pass both checks alone. So the frame with the **smallest pupil** in the response, the one
the constriction is measured from, must show the same iris as the matched frame. This does
not stop a video with a reflex at the right moment: only a random flash time does (A29,
not built yet).

The live path (camera, stimulus, this flow under ``owned_camera``) is **not wired**
(ISSUE-065); ``run`` needs the onset before the first frame, which a live run does not
know yet. There is no door or lock logic here (D5).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

import numpy as np

from iriskey.app.biometrics import Attempt, Gallery, ThresholdSpec, VerifyResult, verify_attempt
from iriskey.core.frame import Frame
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import Scale
from iriskey.modules.eye.quality import IrisQuality
from iriskey.vision.iris import Circle, IrisCode, IrisSegmenter, encode, hamming, normalize
from iriskey.vision.liveness import Calibration, LivenessResult, evaluate
from iriskey.vision.plr import (
    BASELINE_S,
    MAX_RESPONSE_GAP_S,
    RESPONSE_S,
    WINDOW_S,
    PlrError,
    features,
)

MAX_FRAMES = 2000  # a bounded attempt (the live path stops after the window)
MAX_DRIFT = 0.5  # x pupil diameter: probe-to-onset tracking must stay this close

Emit = Callable[[str, Mapping[str, object]], None]


@dataclass(frozen=True)
class FlowOutcome:
    verify: VerifyResult
    liveness: LivenessResult
    frames: int
    pupil_found: int


class VerifyFlow:
    def __init__(
        self,
        gallery: Gallery,
        spec: ThresholdSpec,
        calibration: Calibration | None,
        scale: Scale,
        fps: float,
    ) -> None:
        self._gallery = gallery
        self._spec = spec
        self._calibration = calibration
        self._scale = scale
        self._fps = fps
        self._quality = IrisQuality()
        self._segmenter = IrisSegmenter()

    def run(
        self,
        frames: Iterable[Frame],
        onset_ns: int,
        subject: str,
        emit: Emit | None = None,
        *,
        attempt_id: str = "",
        source: str = "replay",
        dropped_frames: int = 0,
    ) -> FlowOutcome:
        """``attempt_id``: echoed in the events (a consumer matches the answer to its
        request); ``source``: ``replay`` or ``camera``; ``dropped_frames``: frames the
        subscription dropped (fifo): any drop, a gap in frame indices, or more than
        ``MAX_RESPONSE_GAP_S`` between two frames (lost by the sensor: the camera numbers
        delivered frames only) makes the liveness invalid (A29)."""
        tracker = make_tracker(make_detector({}), self._scale, self._fps, 500.0)
        ts: list[int] = []
        diam: list[float | None] = []
        best: tuple[np.ndarray, Circle, int] | None = None
        reflex: tuple[np.ndarray, Circle] | None = None  # smallest pupil in the response
        last_index: int | None = None
        hole = False
        unbroken = True  # the pupil tracked in every frame from the probe to the onset
        start = onset_ns - int(BASELINE_S * 1e9)
        response_end = onset_ns + int(RESPONSE_S * 1e9)
        end = onset_ns + int(WINDOW_S * 1e9) + 200_000_000
        n = found = 0
        for frame in frames:
            if n >= MAX_FRAMES or frame.sensor_ts_ns > end:
                break
            n += 1
            if last_index is not None and frame.index != last_index + 1:
                hole = True
            if ts and frame.sensor_ts_ns > start:
                hole = hole or frame.sensor_ts_ns - ts[-1] > MAX_RESPONSE_GAP_S * 1e9
            last_index = frame.index
            r = tracker.update(frame.index, frame.sensor_ts_ns, frame.pixels)
            ts.append(frame.sensor_ts_ns)
            usable = r.found and "occluded" not in r.flags
            diam.append(float(r.diameter_mm) if usable and r.diameter_mm else None)
            found += int(r.found)
            pupil = tracker.last_pupil
            ts_now = frame.sensor_ts_ns
            if best is not None and ts_now < onset_ns:
                c = best[1]
                near = pupil is not None and (
                    np.hypot(pupil.cx - c.cx, pupil.cy - c.cy) <= MAX_DRIFT * 2 * c.r
                )
                unbroken = unbroken and r.found and near
            # The iris frame: in the liveness baseline (just before the flash, pupil not
            # constricted), quality passed. Code review: never earlier, so a print shown
            # before the baseline cannot become the probe (splice attack).
            if best is None and usable and pupil is not None and start <= ts_now < onset_ns:
                if self._quality.assess(frame.pixels, pupil).passed:
                    circle = Circle(pupil.cx, pupil.cy, pupil.diameter / 2)
                    best = (frame.pixels, circle, ts_now)
            if usable and pupil is not None and onset_ns < ts_now <= response_end:
                if reflex is None or pupil.diameter / 2 < reflex[1].r:
                    if self._quality.assess(frame.pixels, pupil).passed:
                        circle = Circle(pupil.cx, pupil.cy, pupil.diameter / 2)
                        reflex = (frame.pixels, circle)
        probe_ts = best[2] if best is not None else None
        if dropped_frames or hole:
            liveness = LivenessResult("invalid", ("dropped_frames",))
        else:
            liveness = self._liveness(ts, diam, onset_ns, probe_ts if unbroken else None)
        probe = self._code(best[0], best[1]) if best is not None else None
        if probe is not None and liveness.passed:
            liveness = self._same_eye(probe, reflex, liveness)
        if probe is None or best is None:
            result = VerifyResult("no_decision", None, None, 0, "quality")
        else:
            attempt = Attempt(probe, quality_passed=True, liveness=liveness, probe_ts_ns=best[2])
            result = verify_attempt(self._gallery, subject, attempt, self._spec)
        if emit is not None:
            tag = {"attempt_id": attempt_id, "input": source}
            emit("liveness_result", {**liveness.event_fields(), **tag})
            emit("verify_result", {**result.event_fields(), **tag})
        return FlowOutcome(result, liveness, n, found)

    def _code(self, y: np.ndarray, pupil: Circle) -> IrisCode | None:
        seg = self._segmenter.segment(y, pupil)
        return None if seg is None else encode(normalize(y, seg))

    def _same_eye(
        self, probe: IrisCode, reflex: tuple[np.ndarray, Circle] | None, live: LivenessResult
    ) -> LivenessResult:
        """``live`` if the reflex frame shows the probe's iris, else invalid (ISSUE-069)."""
        code = self._code(*reflex) if reflex is not None else None
        if code is None:
            return LivenessResult("invalid", ("no_reflex_frame",))
        same = hamming(probe, code)
        if same is None or same.hd_norm > self._spec.threshold:
            return LivenessResult("invalid", ("eye_changed",))
        return live

    def _liveness(
        self, ts: list[int], diam: list[float | None], onset_ns: int, probe_ts: int | None
    ) -> LivenessResult:
        offset = 0 if self._calibration is None else self._calibration.onset_offset_ns
        try:
            plr = features(ts, diam, onset_ns, offset)
        except PlrError:
            return LivenessResult("invalid", ("plr",))
        # Bound to the probe frame and the frames after it (A28): the pupil was tracked
        # without a break from the probe frame to the flash, else no window (invalid).
        window = (probe_ts, ts[-1]) if probe_ts is not None and ts else None
        return evaluate(plr, self._calibration, window)
