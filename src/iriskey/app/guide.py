"""Words that help a person hold the eye in the right place (Sprint 14, A36).

``Guide.update`` looks at one frame's measurements and gives one hint; ``shown`` is the
hint for the person, changed only after it stayed the same for ``STEADY_S`` (so it does
not flicker). ``ready`` is true once everything was right for ``READY_S`` without a break.

Distance comes from the **size of the iris**: it is nearly the same for everybody (about
11.7 mm across), so more pixels means closer. The good range is ``SIZE_BAND`` around the
size at the rig distance. This is a help for sharp pictures, **not a safety device**: it
does not measure the distance to a lamp (docs/safety/ir-exposure.md needs a real spacer).

Only words leave this file, never a size or a distance.
"""

from __future__ import annotations

from collections import deque

import cv2
import numpy as np

from iriskey.modules.eye.calibration import Scale
from iriskey.modules.eye.detector import PupilResult
from iriskey.modules.eye.quality import MAX_IRIS_RADIUS_PX, PUPIL_IRIS_RATIO, QualityResult

IRIS_MM = 11.7  # typical iris diameter
SIZE_BAND = (0.85, 1.15)  # x the iris size at the rig distance: about +-2 cm at 12.5 cm
MAX_SPEED_MM_S = 20.0  # faster: motion blur over 1 px at the 4 ms exposure of eye-60
STEADY_S = 0.25
READY_S = 0.6
DARK_LEVEL = 12.0  # mean grey level: nothing to see
BRIGHT_LEVEL = 235.0

TEXTS = {
    "no_eye": "I cannot see an eye. Look into the camera.",
    "closer": "Come closer.",
    "further": "Move further away.",
    "hold_still": "Hold still.",
    "open_eye": "Open your eye wide.",
    "reflection": "There is a bright reflection on the eye. Turn a little.",
    "too_dark": "The picture is too dark.",
    "too_bright": "The picture is too bright.",
    "ok": "Good. Keep looking into the camera.",
    "wait": "Nearly done. Keep looking into the camera.",
    "done": "Done. You can move.",
}


class Guide:
    def __init__(self, scale: Scale) -> None:
        self._px_per_mm = scale.px_per_mm
        nominal = IRIS_MM * scale.px_per_mm
        self._low, self._high = (nominal * share for share in SIZE_BAND)
        self._places: deque[tuple[int, float, float]] = deque(maxlen=8)
        self._raw = ""
        self._raw_since = 0
        self.shown = ""

    def restart(self) -> None:
        """``ready`` must be earned again (the eye was lost)."""
        self._raw = ""
        self._places.clear()

    def update(
        self, ts_ns: int, y: np.ndarray, pupil: PupilResult | None, quality: QualityResult
    ) -> str:
        hint = self._hint(ts_ns, y, pupil, quality)
        if hint != self._raw:
            self._raw, self._raw_since = hint, ts_ns
        if self.shown != hint and ts_ns - self._raw_since >= STEADY_S * 1e9:
            self.shown = hint
        return hint

    def ready(self, ts_ns: int) -> bool:
        return self._raw == "ok" and ts_ns - self._raw_since >= READY_S * 1e9

    def _hint(
        self, ts_ns: int, y: np.ndarray, pupil: PupilResult | None, quality: QualityResult
    ) -> str:
        if pupil is None:
            self._places.clear()
            level = float(cv2.mean(y)[0])
            if level < DARK_LEVEL:
                return "too_dark"
            return "too_bright" if level > BRIGHT_LEVEL else "no_eye"
        self._places.append((ts_ns, pupil.cx, pupil.cy))
        iris = quality.iris_px
        if iris is None:
            # No iris edge inside the largest radius: a big pupil means much too close.
            big = pupil.diameter / 2 > PUPIL_IRIS_RATIO[1] * MAX_IRIS_RADIUS_PX / 2
            return "further" if big else "no_eye"
        if "pupil_ratio" in quality.reasons:
            return "no_eye"  # no real eye has this shape: another dark spot was found
        if iris < self._low:
            return "closer"
        if iris > self._high:
            return "further"
        if "occluded" in quality.reasons:
            return "open_eye"
        if "blur" in quality.reasons or self._speed() > MAX_SPEED_MM_S * self._px_per_mm:
            return "hold_still"
        if "glints" in quality.reasons:
            return "reflection"
        return "ok" if quality.passed else "no_eye"

    def _speed(self) -> float:
        """Median speed of the pupil centre over the last frames (px/s); the median
        ignores one jump of the detector."""
        if len(self._places) < 3:
            return 0.0
        a = np.array(self._places, dtype=float)
        dt = np.diff(a[:, 0]) / 1e9
        return float(np.median(np.hypot(np.diff(a[:, 1]), np.diff(a[:, 2])) / dt))
