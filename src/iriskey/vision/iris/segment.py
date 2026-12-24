"""P7-T1: ``IrisSegmenter``: pupil and iris circles, plus eyelid/glint masks later.

Pupil: a circle given by the caller (in the verify flow: the Sprint 6 ``PupilDetector``
ellipse as centre + mean radius; modules never import each other, so the caller passes
it). Iris (outer, limbus): Daugman's **integro-differential
operator** on the lateral sectors only (left and right, ±``SECTOR_DEG`` around the
horizontal, where lids rarely reach): for candidate centres near the pupil centre and
radii from ``MIN_RATIO`` to ``MAX_RATIO`` x pupil radius, the mean level on each circle
arc; the iris edge is where that mean rises fastest (Gaussian-smoothed derivative over
the radius). Pupil and iris are **not** concentric: 0.2-0.3 mm apart on average (Yang et
al. 2002), up to about 0.6 mm, whatever the pupil size. So the centre is searched in
steps relative to the **iris** radius, coarse to fine (ISSUE-071).

The masks (eyelids, lashes, glints) are made on the normalised strip (``normalize.py``),
where lids are rows of skin-level samples.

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
FIRST_SEARCH = 0.15  # x pupil radius: centres of the first, rough search
CENTRE_REACH = 0.15  # x iris radius (~0.9 mm): how far the centres may be apart (ISSUE-071)
RADIUS_SMOOTH = 1.5  # Gaussian sigma (in radius steps) before the derivative
# Grey levels per pixel of radius at the iris edge: weaker = no boundary. Real eyes in the red light
# of the room: 1.7 to 2.7 (it was 2.5, set on drawn eyes: one real eye gave no code, ISSUE-101).
MIN_EDGE = 1.2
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
        reach = int(MAX_RATIO * p.r * (1 + CENTRE_REACH) + 8)
        ox, oy = max(0, int(p.cx) - reach), max(0, int(p.cy) - reach)
        crop = y[oy : int(p.cy) + reach + 1, ox : int(p.cx) + reach + 1]
        found = self._iris_in(crop, Circle(p.cx - ox, p.cy - oy, p.r))
        if found is None:
            return None
        c, strength = found
        return Circle(c.cx + ox, c.cy + oy, c.r), strength

    def _iris_in(self, y: np.ndarray, p: Circle) -> tuple[Circle, float] | None:
        """Coarse to fine: a first radius from centres near the pupil's, then centres up to
        ``CENTRE_REACH`` x that radius away, then two finer grids around the best."""
        smooth = cv2.GaussianBlur(y, (0, 0), 1.5).astype(np.float32)
        step = max(1.0, p.r / 20)
        radii = np.arange(MIN_RATIO * p.r, MAX_RATIO * p.r, step, dtype=np.float32)
        if len(radii) < 8:
            return None
        span = FIRST_SEARCH * p.r
        first = self._search(smooth, _grid(p.cx, p.cy, span, 3), radii)
        if first is None:
            return None
        best = first[1]
        reach = CENTRE_REACH * best.r
        around = p  # first the whole reach around the pupil, then around the best so far
        for span, count, share, radius_step in (
            (reach, 7, 0.25, 1.5),
            (reach / 3, 5, 0.10, 1.0),
            (reach / 9, 5, 0.05, 0.5),
        ):
            width = max(share * best.r, 6.0)  # how far from the last radius to look
            low, high = max(best.r - width, MIN_RATIO * p.r), best.r + width
            fine = np.arange(low, high, radius_step, dtype=np.float32)
            if len(fine) < 8:
                return None
            found = self._search(smooth, _grid(around.cx, around.cy, span, count), fine)
            if found is None:
                return None
            around = best = found[1]
        # Is it a real boundary? Judged on the whole radius range, as before.
        check = self._search(smooth, np.array([[best.cx, best.cy]], np.float32), radii)
        if check is None or abs(check[1].r - best.r) > 2 * step + 1:
            return None  # another edge is stronger from this centre: no clear iris
        strength = check[0] / step  # grey levels per pixel of radius
        return (best, strength) if strength >= MIN_EDGE else None

    def _search(
        self, smooth: np.ndarray, centres: np.ndarray, radii: np.ndarray
    ) -> tuple[float, Circle] | None:
        """The centre and radius where the mean level along the arcs rises fastest."""
        h, w = smooth.shape
        cos, sin = np.cos(self._angles), np.sin(self._angles)
        best: tuple[float, Circle] | None = None
        for cx, cy in centres:
            mx = float(cx) + radii[:, None] * cos[None, :]
            my = float(cy) + radii[:, None] * sin[None, :]
            inside = (mx >= 0) & (mx <= w - 1) & (my >= 0) & (my <= h - 1)
            samples = cv2.remap(smooth, mx, my, cv2.INTER_LINEAR)
            # Rows whose arc leaves the image use only their inside samples.
            counts = inside.sum(axis=1)
            usable = counts >= ARC_POINTS // 4
            if usable.sum() < 8:
                continue
            means = np.where(usable, (samples * inside).sum(axis=1) / np.maximum(counts, 1), np.nan)
            grad = np.gradient(_smooth1d(_fill(means), RADIUS_SMOOTH))
            grad[~usable] = -np.inf
            grad[[0, -1]] = -np.inf  # a peak needs a radius on both sides
            i = int(np.argmax(grad))
            score = float(grad[i])
            if math.isfinite(score) and (best is None or score > best[0]):
                best = score, Circle(float(cx), float(cy), float(radii[i]))
        return best


def _grid(cx: float, cy: float, span: float, count: int) -> np.ndarray:
    """``count`` x ``count`` centres within ``span`` px of (cx, cy)."""
    d = np.linspace(-span, span, count, dtype=np.float32)
    dx, dy = np.meshgrid(d, d)
    return np.column_stack([cx + dx.ravel(), cy + dy.ravel()]).astype(np.float32)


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
