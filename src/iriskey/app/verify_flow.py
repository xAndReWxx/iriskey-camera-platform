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

from iriskey.app.attempt import AttemptAnalysis, FlowOutcome, conclude
from iriskey.app.biometrics import AnyThreshold, Gallery
from iriskey.core.frame import Frame
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import Scale
from iriskey.modules.eye.quality import IrisQuality
from iriskey.vision.liveness import Calibration

__all__ = ["Emit", "FlowOutcome", "VerifyFlow", "emit_outcome"]

MAX_FRAMES = 2000  # a bounded attempt
MAX_BLINK_MS = 500.0

Emit = Callable[[str, Mapping[str, object]], None]


def emit_outcome(emit: Emit, outcome: FlowOutcome, attempt_id: str, source: str) -> None:
    tag = {"attempt_id": attempt_id, "input": source}
    emit("liveness_result", {**outcome.liveness.event_fields(), **tag})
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
    ) -> None:
        """``settings``: the ``eye`` module's settings (detector, eye region)."""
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
        tracker = make_tracker(make_detector(self._settings), self._scale, self._fps, MAX_BLINK_MS)
        analysis = AttemptAnalysis(tracker, IrisQuality())
        analysis.set_onset(onset_ns)
        analysis.hole = dropped_frames > 0
        for frame in frames:
            if analysis.frames >= MAX_FRAMES or frame.sensor_ts_ns > analysis.end_ns:
                break
            analysis.add(frame)
        outcome = conclude(
            analysis, self._gallery, subject, self._spec, self._calibration, self._scale
        )
        if emit is not None:
            emit_outcome(emit, outcome, attempt_id, source)
        return outcome
