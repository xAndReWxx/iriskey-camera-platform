"""P5-T4: ``IrisQuality``: is this frame good enough for iris recognition?

Measured around a found pupil (numbers only):

- ``iris_px``: iris diameter. ``RAYS`` rays from the pupil centre; on each, the iris
  border is the strongest step up from a wide "before" window to a wide "after" window
  (``STEP_WINDOW_PX`` each side), so iris texture and small glints do not count as the
  border. The diameter is twice the median border radius of the rays within 45° of
  horizontal (lids usually cover the top and bottom, not the sides).
- ``occlusion``: share of the iris ring (pupil edge → iris border) hidden on average
  over all rays: a ray whose border comes early (a lid's skin) is partly hidden.
- ``edge_blur_px``: blur of the pupil edge (from the detector: optics + motion).
- ``glint_fraction``: share of the iris disc that is saturated-bright (reflections).
- ``pupil_iris_ratio``: pupil / iris diameter (very small or very large pupils hide or
  squeeze the iris pattern).
- ``weak_pupil``: the pupil is not much darker than the iris right beside it. The outline is then
  not the pupil's (a shadow inside the iris), and the iris code would be a stranger's: the
  program answered "not the same eye" to the right eye (ISSUE-107, A40).

Pass when every value is inside its limit; otherwise the reasons are named
(``iris_small``, ``blur``, ``occluded``, ``pupil_ratio``, ``glints``, ``weak_pupil``, ``no_pupil``,
``no_iris``). Limits are starting values for the rig (iris ≈ 166 px at 12.5 cm,
``docs/reports/p2-t3.md``), to be tuned on real eyes in Sprint 7.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from iriskey.modules.eye.detector import PupilResult

RAYS = 72
STEP_PX = 0.5
STEP_WINDOW_PX = 6.0
MAX_IRIS_RADIUS_PX = 160.0
GLINT_LEVEL = 230

MIN_IRIS_PX = 120.0
MAX_EDGE_BLUR_PX = 2.5
MAX_OCCLUSION = 0.3
PUPIL_IRIS_RATIO = (0.2, 0.7)
MAX_GLINT_FRACTION = 0.02
# (iris - pupil) / iris, grey levels beside the pupil; a share, so the exposure does not matter. Two
# real eyes in red light: 0.50 to 0.62; wrong outlines in 5 recordings: 0.22 to 0.37 (A40).
MIN_PUPIL_CONTRAST = 0.42
BESIDE_PUPIL = (1.12, 1.4)  # x pupil radius


@dataclass(frozen=True)
class QualityResult:
    passed: bool
    reasons: tuple[str, ...]
    iris_px: float | None = None
    edge_blur_px: float | None = None
    occlusion: float | None = None
    pupil_iris_ratio: float | None = None
    glint_fraction: float | None = None


class IrisQuality:
    def __init__(self) -> None:
        angles = np.linspace(0, 2 * np.pi, RAYS, endpoint=False)
        self._cos = np.cos(angles).astype(np.float32)
        self._sin = np.sin(angles).astype(np.float32)
        self._side = np.abs(self._cos) >= math.cos(math.radians(45))

    def assess(self, y: np.ndarray, pupil: PupilResult | None) -> QualityResult:
        if pupil is None:
            return QualityResult(False, ("no_pupil",))
        rp = pupil.diameter / 2
        h, w = y.shape
        r_max = MAX_IRIS_RADIUS_PX
        x0, y0 = max(0, int(pupil.cx - r_max - 2)), max(0, int(pupil.cy - r_max - 2))
        x1, y1 = min(w, int(pupil.cx + r_max + 3)), min(h, int(pupil.cy + r_max + 3))
        roi = y[y0:y1, x0:x1]  # no blur: the wide step windows below average the noise
        t = np.arange(rp + 2.0, r_max, STEP_PX, dtype=np.float32)
        win = int(STEP_WINDOW_PX / STEP_PX)
        if len(t) < 2 * win + 2:
            return QualityResult(False, ("no_iris",))
        mx = (pupil.cx - x0) + self._cos[:, None] * t[None, :]
        my = (pupil.cy - y0) + self._sin[:, None] * t[None, :]
        prof = cv2.remap(roi, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        prof = prof.astype(np.float32)
        csum = np.concatenate([np.zeros((RAYS, 1), np.float32), np.cumsum(prof, axis=1)], 1)
        j = np.arange(win, len(t) - win)
        before = (csum[:, j] - csum[:, j - win]) / win
        after = (csum[:, j + win] - csum[:, j]) / win
        step = after - before
        best = np.argmax(step, axis=1)
        border = t[j[best]]
        rise = step[np.arange(RAYS), best]
        good = rise > 15.0
        side = good & self._side
        if side.sum() < 4:
            return QualityResult(False, ("no_iris",), edge_blur_px=pupil.edge_blur_px)
        r_iris = float(np.median(border[side]))
        iris_px = 2 * r_iris
        ring = max(1.0, r_iris - rp)
        hidden = np.clip((r_iris - border) / ring, 0.0, 1.0)
        hidden = np.where(good, np.where(border < 0.9 * r_iris, hidden, 0.0), 1.0)
        occlusion = float(hidden.mean())
        beside = (t >= BESIDE_PUPIL[0] * rp) & (t <= BESIDE_PUPIL[1] * rp)
        level = float(np.median(prof[:, beside])) if beside.any() else 0.0
        # glints: saturated pixels inside the iris disc (OpenCV: fast on the Pi)
        disc = np.zeros(roi.shape, np.uint8)
        centre = (round(pupil.cx - x0), round(pupil.cy - y0))
        cv2.circle(disc, centre, round(r_iris), 255, -1)
        _, bright = cv2.threshold(roi, GLINT_LEVEL - 1, 255, cv2.THRESH_BINARY)
        area = max(1, cv2.countNonZero(disc))
        glint = cv2.countNonZero(cv2.bitwise_and(bright, disc)) / area
        ratio = pupil.diameter / iris_px
        reasons = []
        if iris_px < MIN_IRIS_PX:
            reasons.append("iris_small")
        if pupil.edge_blur_px > MAX_EDGE_BLUR_PX:
            reasons.append("blur")
        if occlusion > MAX_OCCLUSION:
            reasons.append("occluded")
        if not PUPIL_IRIS_RATIO[0] <= ratio <= PUPIL_IRIS_RATIO[1]:
            reasons.append("pupil_ratio")
        if glint > MAX_GLINT_FRACTION:
            reasons.append("glints")
        if pupil.contrast < MIN_PUPIL_CONTRAST * level or level <= 0:
            reasons.append("weak_pupil")
        return QualityResult(
            passed=not reasons,
            reasons=tuple(reasons),
            iris_px=round(iris_px, 1),
            edge_blur_px=pupil.edge_blur_px,
            occlusion=round(occlusion, 3),
            pupil_iris_ratio=round(ratio, 3),
            glint_fraction=round(glint, 4),
        )
