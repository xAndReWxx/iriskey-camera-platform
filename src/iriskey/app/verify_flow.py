"""P9-T1: the verify flow on a sequence of frames (replay first; Sprint 12).

    frames → pupil per frame (tracker) → PLR features around the stimulus onset →
    liveness → best baseline frame with passing iris quality → segment → encode →
    match (``verify_attempt``: no match without quality **and** liveness) → events

One attempt = the frames of one recording (about 0.5 s before the flash to 4 s after),
the stimulus onset on the frames' clock (``SensorTimestamp``, CLOCK_MONOTONIC; the
stimulus controller returns the same clock, A28), and the claimed subject. Frames are
read once, in order; only the chosen frame's pixels are kept until the end of the
attempt (in memory, never written). Results leave as events with decisions and counts
only (A26): ``liveness_result`` and ``verify_result``.

The live path (camera + stimulus + this flow, under ``owned_camera``) is the same code
with frames from the ``FrameBus``; it is wired when the IR gate and the PLR calibration
exist (A27, A28). There is no door or lock logic here (D5).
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
from iriskey.vision.iris import Circle, IrisSegmenter, encode, normalize
from iriskey.vision.liveness import Calibration, LivenessResult, evaluate
from iriskey.vision.plr import PlrError, features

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
        self, frames: Iterable[Frame], onset_ns: int, subject: str, emit: Emit | None = None
    ) -> FlowOutcome:
        tracker = make_tracker(make_detector({}), self._scale, self._fps, 500.0)
        ts: list[int] = []
        diam: list[float | None] = []
        best: tuple[np.ndarray, Circle, int] | None = None
        n = found = 0
        for frame in frames:
            n += 1
            r = tracker.update(frame.index, frame.sensor_ts_ns, frame.pixels)
            ts.append(frame.sensor_ts_ns)
            usable = r.found and "occluded" not in r.flags
            diam.append(float(r.diameter_mm) if usable and r.diameter_mm else None)
            found += int(r.found)
            pupil = tracker.last_pupil
            # The iris frame: before the flash (pupil not constricted), quality passed.
            if best is None and usable and pupil is not None and frame.sensor_ts_ns < onset_ns:
                if self._quality.assess(frame.pixels, pupil).passed:
                    circle = Circle(pupil.cx, pupil.cy, pupil.diameter / 2)
                    best = (frame.pixels, circle, frame.sensor_ts_ns)
        liveness = self._liveness(ts, diam, onset_ns)
        probe = None
        if best is not None:
            seg = self._segmenter.segment(best[0], best[1])
            if seg is not None:
                probe = encode(normalize(best[0], seg))
        if probe is None or best is None:
            result = VerifyResult("no_decision", None, None, 0, "quality")
        else:
            attempt = Attempt(probe, quality_passed=True, liveness=liveness, probe_ts_ns=best[2])
            result = verify_attempt(self._gallery, subject, attempt, self._spec)
        if emit is not None:
            emit("liveness_result", liveness.event_fields())
            emit("verify_result", result.event_fields())
        return FlowOutcome(result, liveness, n, found)

    def _liveness(self, ts: list[int], diam: list[float | None], onset_ns: int) -> LivenessResult:
        offset = 0 if self._calibration is None else self._calibration.onset_offset_ns
        try:
            plr = features(ts, diam, onset_ns, offset)
        except PlrError:
            return LivenessResult("invalid", ("plr",))
        # Bound to this attempt's frames: the probe frame must lie inside (A28).
        return evaluate(plr, self._calibration, (ts[0], ts[-1]) if ts else None)
