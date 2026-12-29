"""P9-T1: the verify flow on recorded frames with a known flash time (Sprint 12).

    frames → ``AttemptAnalysis`` (pupil, pictures, reflex) → ``conclude`` → events

One attempt = the frames of one recording (about 0.5 s before the flash to 4 s after),
the stimulus onset on the frames' clock (``SensorTimestamp``, CLOCK_MONOTONIC; the
stimulus controller returns the same clock, A28), and the claimed subject. Frames are
read once, in order. Results leave as events with decisions and counts only (A26):
``liveness_result`` and ``verify_result``.

**Whose reflex was it?** The matched frame comes from before the flash, the reflex from
after it. A print of the enrolled eye, swapped for a living person around the flash, would
pass both checks alone. So the frame with the **smallest pupil** in the response, the one
the constriction is measured from, must show the same iris as the matched frame. This does
not stop a video with a reflex at the right moment: the live path (``app.live``) flashes at
a random time to make that hard (A36).

There is no door or lock logic here (D5).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace

from iriskey.app.attempt import (
    AttemptAnalysis,
    FlowOutcome,
    conclude,
    place_of,
    watch_tracker,
)
from iriskey.app.biometrics import AnyThreshold, Gallery
from iriskey.core.eyes import NONE, Hidden
from iriskey.core.frame import Frame
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import Scale
from iriskey.modules.eye.quality import IrisQuality
from iriskey.modules.eye.tracker import PupilTracker
from iriskey.vision.gaze import GazeWatch
from iriskey.vision.liveness import Calibration

__all__ = ["Emit", "FlowOutcome", "VerifyFlow", "emit_outcome"]

MAX_FRAMES = 2000  # a bounded attempt
MAX_BLINK_MS = 500.0

Emit = Callable[[str, Mapping[str, object]], None]


def emit_outcome(
    emit: Emit, outcome: FlowOutcome, attempt_id: str, source: str, eye_key: bytes
) -> None:
    """The two events of one attempt. Every ``verify_result`` has the hidden code, with the same
    length; only a match says something in it (A41)."""
    tag: dict[str, object] = {"attempt_id": attempt_id, "input": source}
    emit("liveness_result", {**outcome.liveness.event_fields(), **tag})
    match = outcome.verify.decision == "match"
    look = outcome.look if match else NONE
    tag["eye"] = Hidden(eye_key, attempt_id, outcome.verify.eye, look)
    emit("verify_result", {**outcome.verify.event_fields(), **tag})


class VerifyFlow:
    def __init__(
        self,
        gallery: Gallery,
        spec: AnyThreshold | None,
        calibration: Calibration | None,
        scale: Scale,
        fps: float,
        settings: Mapping[str, object] | None = None,
        look_hold_s: float = 1.8,
    ) -> None:
        """``settings``: the ``eye`` module's settings (detector, eye region). ``look_hold_s``: how
        long the eye must look to one side or up after the measurement (A41, A42)."""
        self._look_hold_s = look_hold_s
        self._gallery = gallery
        self._spec = spec
        self._calibration = calibration
        self._scale = scale
        self._fps = fps
        self._settings = {} if settings is None else settings

    def run(
        self,
        frames: Iterable[Frame],
        onset_ns: int,
        subject: str,
        *,
        dropped_frames: int = 0,
    ) -> FlowOutcome:
        """``dropped_frames``: frames the
        subscription dropped (fifo): any drop, a gap in frame indices, or more than
        ``MAX_RESPONSE_GAP_S`` between two frames (lost by the sensor: the camera numbers
        delivered frames only) makes the liveness invalid (A29)."""
        tracker = make_tracker(make_detector(self._settings), self._scale, self._fps, MAX_BLINK_MS)
        side_tracker: PupilTracker | None = None  # only for the watching
        analysis = AttemptAnalysis(tracker, IrisQuality())
        analysis.set_onset(onset_ns)
        analysis.hole = dropped_frames > 0
        gaze = GazeWatch(self._scale.px_per_mm, self._look_hold_s)
        for n, frame in enumerate(frames):
            ts = frame.sensor_ts_ns
            if n >= MAX_FRAMES or gaze.done:
                break
            if ts <= analysis.end_ns:
                analysis.add(frame)
                gaze.before(ts, place_of(tracker.last_pupil))
            else:  # the recording may end before the watching does: then no look was seen
                if side_tracker is None:
                    last = gaze.last_place
                    side_tracker = watch_tracker(
                        self._settings,
                        None if last is None else (last.cx, last.cy),
                        (frame.pixels.shape[0], frame.pixels.shape[1]),
                        self._scale,
                        self._fps,
                        MAX_BLINK_MS,
                    )
                side_tracker.update(frame.index, ts, frame.pixels)
                gaze.add(ts, place_of(side_tracker.last_pupil))
        outcome = conclude(
            analysis, self._gallery, subject, self._spec, self._calibration, self._scale
        )
        return replace(outcome, look=gaze.result())
