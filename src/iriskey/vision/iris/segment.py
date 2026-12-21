"""P7-T1: ``IrisSegmenter``: pupil and iris circles, plus eyelid/glint masks later.

Pupil: a circle given by the caller (in the verify flow: the Sprint 6 ``PupilDetector``
ellipse as centre + mean radius; modules never import each other, so the caller passes
it). Iris (outer, limbus): Daugman's **integro-differential
operator** on the lateral sectors only (left and right, ±``SECTOR_DEG`` around the
horizontal, where lids rarely reach): for candidate centres near the pupil centre and
radii from ``MIN_RATIO`` to ``MAX_RATIO`` x pupil radius, the mean level on each circle
arc; the iris edge is where that mean rises fastest (Gaussian-smoothed derivative over
the radius). The masks (eyelids, lashes, glints) are made on the normalised strip
(``normalize.py``), where lids are rows of skin-level samples.

Numbers only: circles in frame pixels; no pixels are kept. Evidence so far: synthetic
irises (``tests/fixtures/synth_eye.py``), an upper bound; real NIR images need IR
(Sprint 8 gate) and manual annotations (P7-T1 acceptance).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

SECTOR_DEG = 40.0  # half width of each lateral sector
MIN_RATIO = 1.35  # iris radius / pupil radius search range: pupil 14-74 % of the iris
MAX_RATIO = 7.0  # (dilated in the dark NIR rig ~0.7; constricted ~0.17)
ARC_POINTS = 64  # samples per arc (both sectors)
CENTRE_SEARCH = 0.15  # x pupil radius: how far the iris centre may be from the pupil's
CENTRE_STEPS = 5  # per axis
RADIUS_SMOOTH = 1.5  # Gaussian sigma (in radius steps) before the derivative
MIN_EDGE = 2.5  # grey levels per pixel of radius at the iris edge: weaker = no boundary
MAX_SIDE = 4096  # refuse absurd inputs (adversarial images)


class SegmentationError(ValueError):
    """The input is not a usable eye image (refused cleanly, never a crash)."""


@dataclass(frozen=True)
class Circle:
    cx: float
    cy: float
    r: float


@dataclass(frozen=True)
class IrisSegmentation:
    pupil: Circle
    iris: Circle
    edge_strength: float  # level rise per pixel of radius at the iris edge (grey levels/px)

    @property
    def dilation(self) -> float:
        """Pupil radius / iris radius (0.2-0.7 for real eyes)."""
        return self.pupil.r / self.iris.r


def check_image(y: object) -> np.ndarray:
    """A 2-D uint8 image of a sane size, or SegmentationError."""
    if not isinstance(y, np.ndarray) or y.ndim != 2 or y.dtype != np.uint8:
        raise SegmentationError("expected a 2-D uint8 Y image")
    h, w = y.shape
    if h < 64 or w < 64 or h > MAX_SIDE or w > MAX_SIDE:
        raise SegmentationError(f"image size {w}x{h} outside 64..{MAX_SIDE}")
    return y


class IrisSegmenter:
    def __init__(self) -> None:
        a = math.radians(SECTOR_DEG)
        half = ARC_POINTS // 2
        right = np.linspace(-a, a, half, dtype=np.float32)
        self._angles = np.concatenate([right, right + math.pi])

    def segment(self, y: object, pupil: Circle) -> IrisSegmentation | None:
        """Iris circle around the given pupil circle, or None if no clear iris boundary
        is found. Raises SegmentationError for malformed input."""
        img = check_image(y)
        if not isinstance(pupil, Circle):
            raise SegmentationError("pupil must be a Circle")
        h, w = img.shape
        try:
            values = tuple(float(v) for v in (pupil.cx, pupil.cy, pupil.r))  # numpy reals too
        except (TypeError, ValueError):
            raise SegmentationError("pupil circle values must be numbers") from None
        if not all(math.isfinite(v) for v in values):
            raise SegmentationError("pupil circle has non-finite values")
        pupil = Circle(*values)
        if not (0 <= pupil.cx < w and 0 <= pupil.cy < h and 3 <= pupil.r <= min(h, w) / 4):
            raise SegmentationError("pupil circle outside the image or of an absurd size")
        p = Circle(float(pupil.cx), float(pupil.cy), float(pupil.r))
        found = self._iris(img, p)
        if found is None:
            return None
        iris, strength = found
        return IrisSegmentation(p, iris, round(strength, 2))

    def _iris(self, y: np.ndarray, p: Circle) -> tuple[Circle, float] | None:
        # Only the part of the frame the search can reach (no full-frame blur).
        reach = int(MAX_RATIO * p.r + CENTRE_SEARCH * p.r + 8)
        ox, oy = max(0, int(p.cx) - reach), max(0, int(p.cy) - reach)
        crop = y[oy : int(p.cy) + reach + 1, ox : int(p.cx) + reach + 1]
        found = self._iris_in(crop, Circle(p.cx - ox, p.cy - oy, p.r))
        if found is None:
            return None
        c, strength = found
        return Circle(c.cx + ox, c.cy + oy, c.r), strength

    def _iris_in(self, y: np.ndarray, p: Circle) -> tuple[Circle, float] | None:
        h, w = y.shape
        smooth = cv2.GaussianBlur(y, (0, 0), 1.5).astype(np.float32)
        radii = np.arange(MIN_RATIO * p.r, MAX_RATIO * p.r, max(1.0, p.r / 20), dtype=np.float32)
        if len(radii) < 8:
            return None
        span = CENTRE_SEARCH * p.r
        offsets = np.linspace(-span, span, CENTRE_STEPS, dtype=np.float32)
        cos, sin = np.cos(self._angles), np.sin(self._angles)
        best: tuple[float, float, float, float] | None = None
        step = float(radii[1] - radii[0])
        for dy in offsets:
            for dx in offsets:
                cx, cy = p.cx + float(dx), p.cy + float(dy)
                mx = cx + radii[:, None] * cos[None, :]
                my = cy + radii[:, None] * sin[None, :]
                inside = (mx >= 0) & (mx <= w - 1) & (my >= 0) & (my <= h - 1)
                samples = cv2.remap(
                    smooth, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR
                )
                # Rows whose arc leaves the image use only their inside samples.
                counts = inside.sum(axis=1)
                if (counts < ARC_POINTS // 4).any():
                    usable = counts >= ARC_POINTS // 4
                    if usable.sum() < 8:
                        continue
                else:
                    usable = np.ones(len(radii), dtype=bool)
                means = np.where(
                    usable, (samples * inside).sum(axis=1) / np.maximum(counts, 1), np.nan
                )
                means = _fill(means)
                grad = np.gradient(_smooth1d(means, RADIUS_SMOOTH))
                grad[~usable] = -np.inf
                grad[[0, -1]] = -np.inf  # a peak needs a radius on both sides
                i = int(np.argmax(grad))
                score = float(grad[i])
                if best is None or score > best[0]:
                    best = (score, cx, cy, float(radii[i]))
        if best is None or not math.isfinite(best[0]):
            return None
        score, cx, cy, r = best
        strength = score / step  # grey levels per pixel of radius
        if strength < MIN_EDGE:
            return None
        return Circle(cx, cy, r), strength


def _fill(values: np.ndarray) -> np.ndarray:
    """NaN rows filled from their neighbours (edges of the image)."""
    out = values.copy()
    ok = np.isfinite(out)
    if ok.all() or not ok.any():
        return np.nan_to_num(out)
    idx = np.arange(len(out))
    out[~ok] = np.interp(idx[~ok], idx[ok], out[ok])
    return out


def _smooth1d(values: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian smoothing of a 1-D profile (edge values repeated)."""
    half = max(1, int(3 * sigma))
    x = np.arange(-half, half + 1, dtype=np.float32)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= kernel.sum()
    padded = np.pad(values, half, mode="edge")
    return np.convolve(padded, kernel, mode="valid")
