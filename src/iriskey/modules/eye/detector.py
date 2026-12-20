"""P5-T2: ``PupilDetector``: dark pupil → sub-pixel ellipse (OpenCV).

Steps (all on the Y plane, numbers out, no pixels kept):

1. **Coarse search:** the frame reduced 4x and box-filtered at about the smallest pupil
   size; the darkest spot is the pupil candidate. No candidate if the spot is not
   clearly darker than the frame (``MIN_CONTRAST``).
2. **First ellipse:** in a region around the candidate, threshold between the pupil
   level and the surrounding level, take the dark component under the candidate and
   fit an ellipse to its outline.
3. **Sub-pixel edge:** ``RAYS`` rays from that centre; along each (bilinear samples
   every 0.25 px on a lightly smoothed image) the strongest dark→bright step is the
   edge, refined with a parabola through the derivative peak. A ray is rejected when
   the level just outside the edge is much brighter than the typical outside level
   (a glint, or an eyelid's skin over the pupil) or when its step is weak.
4. **Robust fit:** ellipse through the accepted edge points, then points farther than
   ``max(1 px, 3 x MAD)`` from it are dropped and the ellipse is fitted again (3 rounds).

``coverage`` = the share of rays that gave an accepted edge point: low coverage means
a lid, glints or a partly hidden pupil (P5-T3 flags). Below ``MIN_COVERAGE``, or for a
flat ellipse (``MIN_AXIS_RATIO``), there is no pupil (e.g. the iris strip under a
nearly closed lid). Accuracy on the synthetic eyes
of ``tests/fixtures/synth_eye.py`` is an upper bound, not real performance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import cv2
import numpy as np

COARSE = 4  # reduction for the coarse search
MIN_CONTRAST = 25.0  # grey levels between the darkest spot and the frame median
RAYS = 72
STEP = 0.25  # px along a ray
SMOOTH_SIGMA = 1.0
MIN_EDGE_STEP = 0.1  # of (outside - pupil level), per px (blur spreads the step)
MAX_LEVEL_STEP = 15.0  # first threshold at most this far above the pupil level
MIN_RAY_CONTRAST = 12.0  # outside - pupil along the rays (dark irises are close)
INSIDE_PX = 2.0  # the level this far inside an edge must still be pupil-dark
MAX_OUTSIDE_RISE = 0.5  # reject if outside > median outside + this x (median - pupil)
MIN_POINTS = 12
MIN_COVERAGE = 0.35  # fewer accepted rays: not a pupil (e.g. an iris strip under a lid)
MIN_AXIS_RATIO = 0.45  # minor / major: a pupil is close to round at the rig's angles
FIT_ROUNDS = 3


@dataclass(frozen=True)
class PupilResult:
    cx: float
    cy: float
    major: float  # full axis lengths (px)
    minor: float
    angle: float  # degrees, direction of the major axis, 0..180
    coverage: float  # share of rays with an accepted edge point
    contrast: float  # outside level - pupil level (grey levels)
    edge_blur_px: float  # Gaussian sigma of the pupil edge (optics + motion), px

    @property
    def diameter(self) -> float:
        return (self.major + self.minor) / 2


class PupilDetector:
    def __init__(self, min_diameter: float = 12.0, max_diameter: float = 140.0) -> None:
        if not 4 <= min_diameter < max_diameter:
            raise ValueError("need 4 <= min_diameter < max_diameter")
        self.min_d = float(min_diameter)
        self.max_d = float(max_diameter)
        angles = np.linspace(0, 2 * np.pi, RAYS, endpoint=False)
        self._cos = np.cos(angles).astype(np.float32)
        self._sin = np.sin(angles).astype(np.float32)

    # --- 1. coarse search ---------------------------------------------------------------

    def _candidate(self, y: np.ndarray) -> tuple[float, float] | None:
        # Every COARSE-th pixel (a view, no copy): the box blur below averages the noise,
        # so an area-average reduction (3 ms on the Pi) is not needed.
        small = y[COARSE // 2 :: COARSE, COARSE // 2 :: COARSE]
        k = max(3, int(self.min_d / COARSE) | 1)
        level = cv2.blur(small, (k, k))
        lo, _, loc, _ = cv2.minMaxLoc(level)
        if float(np.median(small[::2, ::2])) - lo < MIN_CONTRAST:
            return None
        return loc[0] * COARSE + COARSE // 2, loc[1] * COARSE + COARSE // 2

    # --- 2. first ellipse ---------------------------------------------------------------

    def _first(self, y: np.ndarray, cand: tuple[float, float]) -> tuple | None:
        h, w = y.shape
        half = int(self.max_d * 0.8)
        x0, y0 = max(0, int(cand[0]) - half), max(0, int(cand[1]) - half)
        x1, y1 = min(w, int(cand[0]) + half + 1), min(h, int(cand[1]) + half + 1)
        roi = y[y0:y1, x0:x1]
        if roi.size == 0:
            return None
        smooth = cv2.GaussianBlur(roi, (5, 5), 0)
        cx, cy = int(cand[0]) - x0, int(cand[1]) - y0
        r0 = max(1, int(self.min_d / 4))
        pupil = float(
            np.median(smooth[max(0, cy - r0) : cy + r0 + 1, max(0, cx - r0) : cx + r0 + 1])
        )
        around = float(np.median(smooth[::4, ::4]))  # a sample is enough for a level
        if around - pupil < MIN_CONTRAST:
            return None
        # Just above the pupil: a dark iris must not merge with the pupil.
        level = pupil + min(0.4 * (around - pupil), MAX_LEVEL_STEP)
        _, mask = cv2.threshold(smooth, level, 255, cv2.THRESH_BINARY_INV)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        label = labels[min(cy, labels.shape[0] - 1), min(cx, labels.shape[1] - 1)]
        if label == 0:
            return None
        area = stats[label, cv2.CC_STAT_AREA]
        if not (math.pi / 4 * self.min_d**2 * 0.5 <= area <= math.pi / 4 * self.max_d**2):
            return None
        blob = (labels == label).astype(np.uint8)
        contours, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        contour = max(contours, key=len)
        if len(contour) < 5:
            return None
        (ex, ey), (a, b), _ = cv2.fitEllipse(contour)
        return ex + x0, ey + y0, (a + b) / 4, pupil, level

    # --- 3. + 4. sub-pixel edge and robust fit ------------------------------------------

    def detect(
        self,
        y: np.ndarray,
        region: tuple[int, int, int, int] | None = None,
        hint: tuple[float, float, float] | None = None,
    ) -> PupilResult | None:
        """The pupil in ``y``, or None. ``region`` = (x0, y0, x1, y1): search only there
        (the tracker's window around the last pupil); the result is in frame
        coordinates either way. ``hint`` = (cx, cy, radius) of the last pupil: the
        rays start from it directly (steps 1-2 skipped); if that fails, the normal
        search runs."""
        if y.ndim != 2 or y.dtype != np.uint8:
            raise ValueError("detect() takes a 2-D uint8 Y plane")
        if hint is not None:
            found = self._from_hint(y, hint)
            if found is not None:
                return found
        if region is not None:
            h, w = y.shape
            rx0, ry0 = max(0, int(region[0])), max(0, int(region[1]))
            rx1, ry1 = min(w, int(region[2])), min(h, int(region[3]))
            if rx1 - rx0 < self.min_d * 2 or ry1 - ry0 < self.min_d * 2:
                return None
            found = self._detect(y[ry0:ry1, rx0:rx1])
            if found is None:
                return None
            return replace(found, cx=found.cx + rx0, cy=found.cy + ry0)
        return self._detect(y)

    def _from_hint(self, y: np.ndarray, hint: tuple[float, float, float]) -> PupilResult | None:
        cx, cy, r = (float(v) for v in hint)
        h, w = y.shape
        if not (0 <= cx < w and 0 <= cy < h and self.min_d / 2 <= r <= self.max_d / 2):
            return None
        k = max(1, int(r / 3))
        ix, iy = int(cx), int(cy)
        core = y[max(0, iy - k) : iy + k + 1, max(0, ix - k) : ix + k + 1]
        ring = y[
            max(0, iy - 2 * int(r)) : iy + 2 * int(r) + 1 : 4,
            max(0, ix - 2 * int(r)) : ix + 2 * int(r) + 1 : 4,
        ]
        pupil = float(np.median(core))
        around = float(np.median(ring))
        if around - pupil < MIN_CONTRAST:
            return None
        level = pupil + min(0.4 * (around - pupil), MAX_LEVEL_STEP)
        found = self._rays(y, cx, cy, r, pupil, level)
        if found is not None and math.hypot(found.cx - cx, found.cy - cy) > max(5.0, 0.2 * r):
            # A fast eye movement: rays from a far off-centre start are weaker; once
            # more from the new centre (small moves are accurate in one pass).
            found = self._rays(y, found.cx, found.cy, found.diameter / 2, pupil, level)
        return found

    def _detect(self, y: np.ndarray) -> PupilResult | None:
        cand = self._candidate(y)
        if cand is None:
            return None
        first = self._first(y, cand)
        if first is None:
            return None
        cx, cy, r, pupil_level, dark_level = first
        return self._rays(y, cx, cy, r, pupil_level, dark_level)

    def _rays(
        self, y: np.ndarray, cx: float, cy: float, r: float, pupil_level: float, dark_level: float
    ) -> PupilResult | None:
        r = max(r, self.min_d / 2)
        h, w = y.shape
        span_in, span_out = 0.5 * r, 0.6 * r + 6
        x0, y0 = max(0, int(cx - r - span_out - 4)), max(0, int(cy - r - span_out - 4))
        x1, y1 = min(w, int(cx + r + span_out + 5)), min(h, int(cy + r + span_out + 5))
        roi = cv2.GaussianBlur(y[y0:y1, x0:x1].astype(np.float32), (0, 0), SMOOTH_SIGMA)
        t = np.arange(r - span_in, r + span_out, STEP, dtype=np.float32)
        map_x = (cx - x0) + self._cos[:, None] * t[None, :]
        map_y = (cy - y0) + self._sin[:, None] * t[None, :]
        prof = cv2.remap(roi, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        deriv = np.empty_like(prof)
        deriv[:, 1:-1] = (prof[:, 2:] - prof[:, :-2]) / (2 * STEP)
        deriv[:, 0] = deriv[:, 1]
        deriv[:, -1] = deriv[:, -2]
        # Only an edge whose inside is still pupil-dark (not the iris-sclera edge).
        back = int(INSIDE_PX / STEP)
        inside = np.full_like(prof, np.inf)
        inside[:, back:] = prof[:, :-back]
        allowed = inside <= dark_level
        i = np.argmax(np.where(allowed, deriv, -np.inf), axis=1)
        i = np.clip(i, 1, len(t) - 2)
        rows = np.arange(RAYS)
        d0, d1, d2 = deriv[rows, i - 1], deriv[rows, i], deriv[rows, i + 1]
        denom = d0 - 2 * d1 + d2
        safe = np.abs(denom) > 1e-6
        frac = np.divide(0.5 * (d0 - d2), denom, out=np.zeros_like(denom), where=safe)
        edge_r = t[i] + np.clip(frac, -0.5, 0.5) * STEP
        # level just outside the edge (2..6 px) on each ray
        window = np.arange(int(2 / STEP), int(6 / STEP))
        cols = np.clip(i[:, None] + window[None, :], 0, len(t) - 1)
        outside = prof[rows[:, None], cols].max(axis=1)
        typical = float(np.median(outside))
        contrast = typical - pupil_level
        if contrast < MIN_RAY_CONTRAST:
            return None
        ok = allowed[rows, i] & (outside <= typical + MAX_OUTSIDE_RISE * contrast)
        ok &= d1 >= MIN_EDGE_STEP * contrast
        # A ray whose edge or outside window leaves the frame reads the replicated
        # border: not an edge (ISSUE-049). The pupil then shows low coverage instead.
        reach = edge_r + 6.0
        fx, fy = cx + self._cos * reach, cy + self._sin * reach
        ok &= (fx >= 0) & (fx <= w - 1) & (fy >= 0) & (fy <= h - 1)
        if ok.sum() < MIN_POINTS:
            return None
        px = (cx + self._cos * edge_r).astype(np.float32)
        py = (cy + self._sin * edge_r).astype(np.float32)
        keep = ok.copy()
        ellipse = None
        for _ in range(FIT_ROUNDS):
            pts = np.stack([px[keep], py[keep]], axis=1)
            if len(pts) < MIN_POINTS:
                return None
            ellipse = cv2.fitEllipse(pts)
            resid = _residuals(ellipse, px, py)
            mad = float(np.median(np.abs(resid[keep] - np.median(resid[keep]))))
            new_keep = ok & (np.abs(resid) <= max(1.0, 3 * 1.4826 * mad))
            if np.array_equal(new_keep, keep):
                break
            keep = new_keep
        assert ellipse is not None  # noqa: S101 - FIT_ROUNDS >= 1
        (ex, ey), (a, b), ang = ellipse
        if not all(math.isfinite(v) for v in (ex, ey, a, b, ang)):
            return None
        if not (self.min_d <= (a + b) / 2 <= self.max_d):
            return None
        major, minor = (a, b) if a >= b else (b, a)
        coverage = float(keep.sum() / RAYS)
        # Edge width: a Gaussian step of height C has a peak slope C / (sigma sqrt(2 pi));
        # the detector's own smoothing is removed in quadrature.
        slope = float(np.median(d1[keep]))
        sigma = contrast / (slope * math.sqrt(2 * math.pi)) if slope > 0 else math.inf
        edge_blur = math.sqrt(max(0.0, sigma**2 - SMOOTH_SIGMA**2))
        if coverage < MIN_COVERAGE or minor < MIN_AXIS_RATIO * major:
            return None
        angle = ang if a >= b else ang + 90.0
        return PupilResult(
            cx=float(ex),
            cy=float(ey),
            major=float(major),
            minor=float(minor),
            angle=float(angle % 180.0),
            coverage=coverage,
            edge_blur_px=round(edge_blur, 2),
            contrast=round(contrast, 1),
        )


def _residuals(ellipse: tuple, px: np.ndarray, py: np.ndarray) -> np.ndarray:
    """Approximate distance (px) of each point from the ellipse: distance from the
    centre minus the ellipse radius in that direction."""
    (ex, ey), (a, b), ang = ellipse
    t = math.radians(ang)
    dx, dy = px - ex, py - ey
    u = dx * math.cos(t) + dy * math.sin(t)
    v = -dx * math.sin(t) + dy * math.cos(t)
    d = np.hypot(u, v)
    phi = np.arctan2(v, u)
    ra, rb = a / 2, b / 2
    radius = ra * rb / np.sqrt((rb * np.cos(phi)) ** 2 + (ra * np.sin(phi)) ** 2 + 1e-12)
    return d - radius
