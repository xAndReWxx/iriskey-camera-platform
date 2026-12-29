"""P5-T2: ``PupilDetector``: dark pupil → sub-pixel ellipse (OpenCV).

Steps (all on the Y plane, numbers out, no pixels kept):

1. **Coarse search (eye region, Sprint 7 follow-up, ISSUE-053):** on the frame reduced
   4x, a *local-contrast* score at a few pupil scales: the mean of a box (the dark
   core) against 8 boxes around it (the ring). The score is the **second-lowest** ring
   box minus the core, so a dark spot counts only if it is brighter around it on
   (almost) every side: the edge of a large shadow, hair or an eyebrow (dark on one
   side or along a band) scores low; a pupil inside a brighter iris, or an iris inside
   sclera/skin, scores high. The best place is then refined to the darkest small spot
   near it (the pupil inside the iris). Optional configured ``roi`` (an eye region in
   frame pixels): search only there. The candidate must be darker than its own
   surround by ``max(min_contrast, min_relative_contrast x surround)`` (relative to the
   local level, not to the frame median).
2. **First ellipse:** in a region around the candidate, threshold between the pupil
   level and the surrounding level, take the dark component under the candidate and
   fit an ellipse to its outline (same relative contrast rule).
3. **Sub-pixel edge:** ``RAYS`` rays from that centre; along each (bilinear samples
   every 0.25 px on a lightly smoothed image) the strongest dark→bright step is the
   edge, refined with a parabola through the derivative peak. A ray is rejected when
   the level just outside the edge is much brighter than the typical outside level
   (a glint, or an eyelid's skin over the pupil) or when its step is weak.
4. **Robust fit:** ellipse through the accepted edge points, then points farther than
   ``max(1 px, 3 x MAD)`` from it are dropped and the ellipse is fitted again (3 rounds).

5. **Iris check (Sprint 14, ``iris_ring``):** a find counts only if there is an iris around
   it. On the drawn hard scenes (``scripts/pupil_benchmark.py``) most finds without this
   check were wrong: eyebrows, dark corners, round shadows (ISSUE-053). If it fails, a
   lower first threshold is tried (a dark iris had merged with the pupil), then the next
   place.

``coverage`` = the share of rays that gave an accepted edge point: low coverage means
a lid, glints or a partly hidden pupil (P5-T3 flags). Below ``MIN_COVERAGE``, or for a
flat ellipse (``MIN_AXIS_RATIO``), there is no pupil (e.g. the iris strip under a
nearly closed lid). Accuracy on the synthetic eyes
of ``tests/fixtures/synth_eye.py`` is an upper bound, not real performance.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Literal

import cv2
import numpy as np

from iriskey.modules.eye.iris_ring import IrisCheck

COARSE = 4  # reduction for the coarse search
# Darker than the local surround by at least max(MIN_CONTRAST, MIN_RELATIVE_CONTRAST x
# surround level). Sprint 6 used 25 levels against the frame median; the real eye under
# visible light gave 11-22 levels against the iris (P5-T5), so the rule is now local.
MIN_CONTRAST = 10.0
MIN_RELATIVE_CONTRAST = 0.15
SCALE_STEP = 1.8  # pupil scales of the coarse search: min_d, x1.8, ... up to max_d
MAX_CANDIDATES = 8  # places tried per search (stages 2 to 5 reject false ones)
PEAKS_PER_SCALE = 3  # a dark spot elsewhere must not hide the pupil at its own scale
RING_OFFSET = 0.85  # ring boxes at this x scale from the core (core box = 0.7 x scale)
RAYS = 72
STEP = 0.25  # px along a ray
SMOOTH_SIGMA = 1.0
MIN_EDGE_STEP = 0.1  # of (outside - pupil level), per px (blur spreads the step)
MAX_LEVEL_STEP = 15.0  # first threshold at most this far above the pupil level
LEVEL_STEPS = (MAX_LEVEL_STEP, 7.0)  # second try: an iris only a little brighter
MIN_RAY_CONTRAST = 12.0  # outside - pupil along the rays (dark irises are close)
INSIDE_PX = 2.0  # the level this far inside an edge must still be pupil-dark
MAX_OUTSIDE_RISE = 0.5  # reject if outside > median outside + this x (median - pupil)
MIN_POINTS = 12
MIN_COVERAGE = 0.35  # fewer accepted rays: not a pupil (e.g. an iris strip under a lid)
MIN_AXIS_RATIO = 0.45  # minor / major: a pupil is close to round at the rig's angles
STRETCHED = 0.80  # flatter than this, lashes or a lid may have pulled the ellipse ...
FULL_COVERAGE = 0.92  # ... unless nearly every ray agrees (an eye that looks sideways)
# ``turned``: width / height of a pupil that turns to the side or up, the roundest first
TURNED_SHAPES = (1.0, 0.9, 1 / 0.9, 0.8, 1 / 0.8, 0.7, 1 / 0.7, 0.6, 1 / 0.6, 0.5)
MORE_RAYS = 1.05  # a flatter shape needs this many times the rays of a rounder one
VOTE_TOLERANCE = 0.06  # x radius: rays that agree with a circle
FIT_ROUNDS = 3


@dataclass(frozen=True)
class Candidate:
    """Coarse search result (frame pixels): the dark core and its local surround."""

    x: float
    y: float
    core: float  # mean level of the dark core box
    surround: float  # second-lowest ring box level
    scale_px: float  # the pupil scale (diameter, full-size px) that scored best

    @property
    def contrast(self) -> float:
        return self.surround - self.core


@dataclass(frozen=True)
class FirstEllipse:
    """Stage 2 result: a first pupil outline and the two levels the rays use."""

    cx: float
    cy: float
    r: float
    pupil_level: float
    dark_level: float


Stage = Literal[
    "no_candidate", "low_contrast", "first_ellipse_failed", "ray_fit_failed", "no_iris", "found"
]


@dataclass(frozen=True)
class Diagnosis:
    """Where ``detect`` stops for one frame (``stage``) and what each stage gave."""

    stage: Stage
    candidate: Candidate | None
    first: FirstEllipse | None
    result: PupilResult | None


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
    top_coverage: float = 1.0  # the same share, only of the top third of the edge (the lid)

    @property
    def diameter(self) -> float:
        return (self.major + self.minor) / 2


class PupilDetector:
    def __init__(
        self,
        min_diameter: float = 12.0,
        max_diameter: float = 140.0,
        *,
        min_contrast: float = MIN_CONTRAST,
        min_relative_contrast: float = MIN_RELATIVE_CONTRAST,
        roi: tuple[int, int, int, int] | None = None,
        check_iris: bool = True,
        turned: bool = False,
    ) -> None:
        """``check_iris``: False only to compare with the detector before Sprint 14.
        ``turned``: only while somebody may look to the side or up (``vision.gaze``). The pupil is
        then a flat ellipse, and a lash over its edge must not make a circle of it (ISSUE-115).
        ``min_contrast`` (grey levels) and ``min_relative_contrast`` (share of the
        surround level): how much darker than its surround a pupil must be. ``roi`` =
        (x0, y0, x1, y1) in frame pixels: the configured eye region searched when no
        ``region`` is given (None = whole frame)."""
        if not 4 <= min_diameter < max_diameter:
            raise ValueError("need 4 <= min_diameter < max_diameter")
        if not (math.isfinite(min_contrast) and 1.0 <= min_contrast <= 128.0):
            raise ValueError("min_contrast must be in [1, 128] grey levels")
        if not (math.isfinite(min_relative_contrast) and 0.0 <= min_relative_contrast < 1.0):
            raise ValueError("min_relative_contrast must be in [0, 1)")
        if roi is not None:
            if len(roi) != 4 or not all(isinstance(v, int) and v >= 0 for v in roi):
                raise ValueError("roi must be 4 non-negative ints (x0, y0, x1, y1)")
            if roi[2] - roi[0] < 2 * min_diameter or roi[3] - roi[1] < 2 * min_diameter:
                raise ValueError("roi must be at least 2 x min_diameter wide and high")
        self.min_d = float(min_diameter)
        self.max_d = float(max_diameter)
        self.min_contrast = float(min_contrast)
        self.min_relative_contrast = float(min_relative_contrast)
        self.roi = None if roi is None else tuple(roi)
        angles = np.linspace(0, 2 * np.pi, RAYS, endpoint=False)
        self._cos = np.cos(angles).astype(np.float32)
        self._sin = np.sin(angles).astype(np.float32)
        self._top = self._sin < -0.5  # up is negative: 60 degrees to each side of the top
        scales, d = [], self.min_d
        while d < self.max_d:
            scales.append(d)
            d *= SCALE_STEP
        if self.max_d / scales[-1] > math.sqrt(SCALE_STEP):
            scales.append(self.max_d)
        self._scales = tuple(scales)
        self._iris = IrisCheck(turned) if check_iris else None
        self._turned = turned

    def needed_contrast(self, surround: float) -> float:
        """Grey levels a pupil must be below a surround at this level."""
        return max(self.min_contrast, self.min_relative_contrast * surround)

    # --- 1. coarse search ---------------------------------------------------------------

    def candidate(self, y: np.ndarray) -> Candidate | None:
        """Best local-contrast dark spot (stage 1), or None if the frame is too small.
        The caller checks ``contrast`` against ``needed_contrast(surround)``."""
        found = self.candidates(y, 1)
        return found[0] if found else None

    def candidates(self, y: np.ndarray, limit: int = MAX_CANDIDATES) -> list[Candidate]:
        """Up to ``limit`` candidates, best score first: the best place of each pupil
        scale, places closer than their scale to a better one left out. A small dark
        thing (a hair tip) can win at the smallest scale while the eye wins at a larger
        one, so ``detect`` tries them in order and a false one fails at stage 2/3."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be an int >= 1")
        # Every COARSE-th pixel (a view, no copy): the box filters below average the
        # noise, so an area-average reduction (3 ms on the Pi) is not needed.
        # uint8 throughout (blur, min/max, saturating subtract): 4x less memory traffic
        # than float on the Pi; a negative score saturates at 0 (never a candidate).
        small = np.ascontiguousarray(y[COARSE // 2 :: COARSE, COARSE // 2 :: COARSE])
        sh, sw = small.shape
        found: list[tuple[float, int, int, float, float, float]] = []
        reduced: dict[int, np.ndarray] = {1: small}
        for scale in self._scales:
            s = scale / COARSE
            # Larger scales on a further reduced image (area average): every scale costs
            # about the same and the refine step below gives back the detail.
            f = max(1, int(s // 4))
            if sw // f < 3 or sh // f < 3:
                continue
            if f not in reduced:
                # Crop to a multiple of f first, so the factor back is exactly f.
                crop = small[: sh // f * f, : sw // f * f]
                reduced[f] = cv2.resize(crop, (sw // f, sh // f), interpolation=cv2.INTER_AREA)
            work, sf = reduced[f], s / f
            wh, ww = work.shape
            k = max(3, int(0.7 * sf) | 1)  # core box (odd), inside the pupil
            o = max(k, round(RING_OFFSET * sf + k / 2))  # ring box centres, axis directions
            od = max(1, round(o / math.sqrt(2)))  # diagonal directions
            if wh <= 2 * o or ww <= 2 * o:
                continue
            level = cv2.blur(work, (k, k))
            core = level[o : wh - o, o : ww - o]
            shifts = [(-o, 0), (o, 0), (0, -o), (0, o), (-od, -od), (od, -od), (-od, od), (od, od)]
            low1 = level[o - o : wh - o - o, o : ww - o].copy()  # first shift (-o, 0)
            low2 = np.full_like(low1, 255)
            tmp = np.empty_like(low1)
            for dy, dx in shifts[1:]:
                side = level[o + dy : wh - o + dy, o + dx : ww - o + dx]
                np.maximum(low1, side, out=tmp)
                np.minimum(low2, tmp, out=low2)
                np.minimum(low1, side, out=low1)
            score = cv2.subtract(low2, core)
            for peak in range(PEAKS_PER_SCALE):
                _, top, _, loc = cv2.minMaxLoc(score)
                if peak > 0 and top <= 0:
                    break
                c, sur = float(core[loc[1], loc[0]]), float(low2[loc[1], loc[0]])
                cx = min(sw - 1, (loc[0] + o) * f + f // 2)
                cy = min(sh - 1, (loc[1] + o) * f + f // 2)
                found.append((top, cx, cy, c, sur, s))
                near = max(1, round(sf))  # the next peak is another place
                score[max(0, loc[1] - near) : loc[1] + near + 1, :][
                    :, max(0, loc[0] - near) : loc[0] + near + 1
                ] = 0
        found.sort(key=lambda f: -f[0])
        kept: list[tuple[float, int, int, float, float, float]] = []
        for f in found:
            if all(math.hypot(f[1] - g[1], f[2] - g[2]) > max(f[5], g[5]) / 2 for g in kept):
                kept.append(f)
            if len(kept) >= limit:
                break
        return [self._refine(small, *f[1:]) for f in kept]

    def _refine(
        self, small: np.ndarray, cx: int, cy: int, core_level: float, surround: float, s: float
    ) -> Candidate:
        """The darkest min_d-scale spot within the found blob (the pupil in the iris)."""
        sh, sw = small.shape
        k = max(3, int(self.min_d / COARSE) | 1)
        r = max(1, round(s / 2))
        x0, y0 = max(0, cx - r), max(0, cy - r)
        patch = cv2.blur(
            small[max(0, y0 - k) : cy + r + k + 1, max(0, x0 - k) : cx + r + k + 1], (k, k)
        )
        oy, ox = min(k, y0), min(k, x0)
        inner = patch[oy : oy + (min(sh, cy + r + 1) - y0), ox : ox + (min(sw, cx + r + 1) - x0)]
        if inner.size:
            _, _, loc, _ = cv2.minMaxLoc(inner)
            # Contrast stays measured at the scored place (core vs its own ring);
            # only the position moves to the darkest spot (the pupil in the iris).
            cx, cy = x0 + loc[0], y0 + loc[1]
        return Candidate(
            x=float(cx * COARSE + COARSE // 2),
            y=float(cy * COARSE + COARSE // 2),
            core=round(core_level, 2),
            surround=round(surround, 2),
            scale_px=round(s * COARSE, 1),
        )

    # --- 2. first ellipse ---------------------------------------------------------------

    def first_ellipse(self, y: np.ndarray, cand: Candidate) -> FirstEllipse | None:
        """Stage 2: a first outline around the candidate, or None."""
        found = next(self._first(y, (cand.x, cand.y), LEVEL_STEPS[:1]), None)
        return None if found is None else FirstEllipse(*found)

    def fit_rays(self, y: np.ndarray, first: FirstEllipse) -> PupilResult | None:
        """Stages 3-4: sub-pixel edge points and the robust ellipse, or None."""
        return self._rays(y, first.cx, first.cy, first.r, first.pupil_level, first.dark_level)

    def diagnose(self, y: np.ndarray) -> Diagnosis:
        """The whole-frame search (no hint, ``roi`` applied) stage by stage, exactly as
        ``detect`` runs it: the first candidate that gives a pupil, else where the best
        candidate stopped. Coordinates are frame pixels."""
        if y.ndim != 2 or y.dtype != np.uint8:
            raise ValueError("diagnose() takes a 2-D uint8 Y plane")
        return self._search(y, None, MAX_CANDIDATES)

    def _search(
        self, y: np.ndarray, region: tuple[int, int, int, int] | None, limit: int
    ) -> Diagnosis:
        """One code path for ``detect`` and ``diagnose``: stages 1-4 on the region (the
        tracker's window, clipped to ``roi``; or ``roi``; or the whole frame)."""
        box = self._clip(y.shape, region)
        if box is None:
            return Diagnosis("no_candidate", None, None, None)
        x0, y0, x1, y1 = box
        view = y[y0:y1, x0:x1]
        first_try: Diagnosis | None = None
        for cand in self.candidates(view, limit):
            d = self._try(view, cand, y, (x0, y0))
            if d.stage == "found":
                return _shifted(d, x0, y0)
            first_try = first_try or d
        return (
            _shifted(first_try, x0, y0)
            if first_try
            else Diagnosis("no_candidate", None, None, None)
        )

    def _clip(
        self, shape: tuple[int, ...], region: tuple[int, int, int, int] | None
    ) -> tuple[int, int, int, int] | None:
        """The search box in frame pixels: ``region`` and ``roi`` intersected, clipped
        to the frame; None if it is smaller than 2 x min_d."""
        h, w = shape[0], shape[1]
        x0, y0, x1, y1 = 0, 0, w, h
        for box in (region, self.roi):
            if box is not None:
                x0, y0 = max(x0, int(box[0])), max(y0, int(box[1]))
                x1, y1 = min(x1, int(box[2])), min(y1, int(box[3]))
        if x1 - x0 < self.min_d * 2 or y1 - y0 < self.min_d * 2:
            return None
        return x0, y0, x1, y1

    def _in_roi(self, result: PupilResult) -> bool:
        if self.roi is None:
            return True
        x0, y0, x1, y1 = self.roi
        return x0 <= result.cx < x1 and y0 <= result.cy < y1

    def _try(
        self,
        y: np.ndarray,
        cand: Candidate,
        frame: np.ndarray | None = None,
        origin: tuple[int, int] = (0, 0),
    ) -> Diagnosis:
        """Stages 2 to 5 for one place. ``y`` may be a part of ``frame`` that starts at
        ``origin``: the iris can reach outside that part, so its check uses the frame."""
        whole = y if frame is None else frame
        ox, oy = origin
        if cand.contrast < self.needed_contrast(cand.surround):
            return Diagnosis("low_contrast", cand, None, None)
        best = Diagnosis("first_ellipse_failed", cand, None, None)
        for found in self._first(
            y, (cand.x, cand.y), LEVEL_STEPS if self._iris else LEVEL_STEPS[:1]
        ):
            first = FirstEllipse(*found)
            # The quick look for an iris (0.1 ms) comes before the ray fit (0.7 ms).
            if not self._has_iris(whole, first.cx + ox, first.cy + oy, first.r):
                best = Diagnosis("no_iris", cand, first, None)
                continue
            result = self.fit_rays(y, first)
            if result is None:
                best = Diagnosis("ray_fit_failed", cand, first, None)
            elif self._has_iris(whole, result.cx + ox, result.cy + oy, result.diameter / 2):
                return Diagnosis("found", cand, first, result)
            else:
                best = Diagnosis("no_iris", cand, first, None)
        return best

    def _has_iris(self, y: np.ndarray, cx: float, cy: float, r: float) -> bool:
        return self._iris is None or self._iris.iris_around(y, cx, cy, r) is not None

    def _first(
        self, y: np.ndarray, cand: tuple[float, float], steps: tuple[float, ...]
    ) -> Iterator[tuple[float, float, float, float, float]]:
        """One outline for each threshold that gives one; the picture is smoothed once."""
        h, w = y.shape
        half = int(self.max_d * 0.8)
        x0, y0 = max(0, int(cand[0]) - half), max(0, int(cand[1]) - half)
        x1, y1 = min(w, int(cand[0]) + half + 1), min(h, int(cand[1]) + half + 1)
        roi = y[y0:y1, x0:x1]
        if roi.size == 0:
            return
        smooth = cv2.GaussianBlur(roi, (5, 5), 0)
        cx, cy = int(cand[0]) - x0, int(cand[1]) - y0
        r0 = max(1, int(self.min_d / 4))
        pupil = float(
            np.median(smooth[max(0, cy - r0) : cy + r0 + 1, max(0, cx - r0) : cx + r0 + 1])
        )
        around = float(np.median(smooth[::4, ::4]))  # a sample is enough for a level
        if around - pupil < self.needed_contrast(around):
            return
        last = math.inf
        for step in steps:
            # Just above the pupil: a dark iris must not merge with the pupil.
            level = pupil + min(0.4 * (around - pupil), step)
            if level >= last:
                continue  # the same threshold again
            last = level
            outline = self._outline(smooth, cx, cy, level)
            if outline is not None:
                ex, ey, r = outline
                yield ex + x0, ey + y0, r, pupil, level

    def _outline(
        self, smooth: np.ndarray, cx: int, cy: int, level: float
    ) -> tuple[float, float, float] | None:
        """Centre and mean radius of the dark component at (cx, cy), or None."""
        _, mask = cv2.threshold(smooth, level, 255, cv2.THRESH_BINARY_INV)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        label = labels[min(cy, labels.shape[0] - 1), min(cx, labels.shape[1] - 1)]
        if label == 0:
            return None
        left, top, width, height, area = (int(v) for v in stats[label])
        if not (math.pi / 4 * self.min_d**2 * 0.5 <= area <= math.pi / 4 * self.max_d**2):
            return None
        blob = (labels[top : top + height, left : left + width] == label).astype(np.uint8)
        contours, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        contour = max(contours, key=len)
        if len(contour) < 5:
            return None
        (ex, ey), (a, b), _ = cv2.fitEllipse(contour)
        return ex + left, ey + top, (a + b) / 4

    # --- 3. + 4. sub-pixel edge and robust fit ------------------------------------------

    def detect(
        self,
        y: np.ndarray,
        region: tuple[int, int, int, int] | None = None,
        hint: tuple[float, float, float] | None = None,
        max_candidates: int = MAX_CANDIDATES,
    ) -> PupilResult | None:
        """The pupil in ``y``, or None. ``region`` = (x0, y0, x1, y1): search only there
        (the tracker's window around the last pupil); the result is in frame
        coordinates either way. ``hint`` = (cx, cy, radius) of the last pupil: the
        rays start from it directly (steps 1-2 skipped); if that fails, the normal
        search runs. ``max_candidates``: how many search candidates to try. A configured
        ``roi`` limits the region and the hint too (a hinted pupil outside it is not
        accepted)."""
        if y.ndim != 2 or y.dtype != np.uint8:
            raise ValueError("detect() takes a 2-D uint8 Y plane")
        if isinstance(max_candidates, bool) or not isinstance(max_candidates, int):
            raise ValueError("max_candidates must be an int >= 1")
        if max_candidates < 1:
            raise ValueError("max_candidates must be an int >= 1")
        if hint is not None:
            found = self._from_hint(y, hint)
            if (
                found is not None
                and self._in_roi(found)
                and self._has_iris(y, found.cx, found.cy, found.diameter / 2)
            ):
                return found
        return self._search(y, region, max_candidates).result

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
        if around - pupil < self.needed_contrast(around):
            return None
        level = pupil + min(0.4 * (around - pupil), MAX_LEVEL_STEP)
        found = self._rays(y, cx, cy, r, pupil, level)
        if found is not None and math.hypot(found.cx - cx, found.cy - cy) > max(5.0, 0.2 * r):
            # A fast eye movement: rays from a far off-centre start are weaker; once
            # more from the new centre (small moves are accurate in one pass).
            found = self._rays(y, found.cx, found.cy, found.diameter / 2, pupil, level)
        return found

    def _rays(
        self, y: np.ndarray, cx: float, cy: float, r: float, pupil_level: float, dark_level: float
    ) -> PupilResult | None:
        r = max(r, self.min_d / 2)
        h, w = y.shape
        values = (cx, cy, r, pupil_level, dark_level)
        if not all(math.isfinite(v) for v in values) or not (0 <= cx < w and 0 <= cy < h):
            return None  # a first ellipse centred outside the image (ISSUE-055)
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
        # The pupil against its own surround (the iris along the rays): the same relative
        # rule as the search, never below MIN_RAY_CONTRAST.
        if contrast < max(MIN_RAY_CONTRAST, self.needed_contrast(typical)):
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
        if keep.sum() < MIN_POINTS:
            return None  # the last round threw most points out
        (ex, ey), (a, b), ang = ellipse
        clean = keep.sum() >= FULL_COVERAGE * RAYS
        if min(a, b) < STRETCHED * max(a, b) and not clean and self._iris is not None:
            voted = _turned_vote(px, py, ok) if self._turned else _round_vote(px, py, ok)
            if voted is None:
                return None
            keep, ((ex, ey), (a, b), ang) = voted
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
            top_coverage=float(keep[self._top].mean()),
        )


Vote = tuple[np.ndarray, tuple]  # the rays, and the ellipse through them


def _round_vote(px: np.ndarray, py: np.ndarray, ok: np.ndarray) -> Vote | None:
    keep = _circle_vote(px, py, ok)
    return None if keep is None else _through(px, py, keep, 1.0)


def _turned_vote(px: np.ndarray, py: np.ndarray, ok: np.ndarray) -> Vote | None:
    """``_circle_vote`` for a pupil that may have turned to the side or up: made wide again, it is a
    circle. The shape that most rays agree with; a rounder one when the difference is small and the
    ellipse through its rays is really that round. (Under a hanging lid only the lower part of the
    edge is left, and nearly every shape fits it.)"""
    found = []
    for shape in TURNED_SHAPES:
        keep = _circle_vote(px / shape, py, ok, bounded=True)
        if keep is not None:
            found.append((shape, keep))
    most = max((int(keep.sum()) for _, keep in found), default=0)
    for shape, keep in found:
        if MORE_RAYS * keep.sum() >= most and (vote := _through(px, py, keep, shape)) is not None:
            return vote
    return None


def _through(px: np.ndarray, py: np.ndarray, keep: np.ndarray, shape: float) -> Vote | None:
    ellipse = cv2.fitEllipse(np.stack([px[keep], py[keep]], axis=1))
    a, b = ellipse[1]
    flat = STRETCHED * min(shape, 1 / shape) * max(a, b)
    return (keep, ellipse) if min(a, b) >= flat else None


def _circle_vote(
    px: np.ndarray, py: np.ndarray, ok: np.ndarray, bounded: bool = False
) -> np.ndarray | None:
    """The rays that agree with the circle most rays agree with (fixed triples of rays,
    no random numbers), or None. A pupil is nearly round; a lash is not on its circle. ``bounded``:
    only circles as large as the points themselves. Three points in one line, along a lid, give a
    circle of 20 m, and 6 % of that is near enough for every ray."""
    i = np.flatnonzero(ok)
    n = len(i)
    if n < MIN_POINTS:
        return None
    first = np.arange(n)
    triples = [(first, (first + n // k) % n, (first + 2 * n // k) % n) for k in (3, 4, 6)]
    a, b, c = (i[np.concatenate(t)] for t in zip(*triples, strict=True))
    bx, by, cx, cy = px[b] - px[a], py[b] - py[a], px[c] - px[a], py[c] - py[a]
    d = 2.0 * (bx * cy - by * cx)
    good = np.abs(d) > 1e-3
    if not good.any():
        return None
    a, bx, by, cx, cy, d = (v[good] for v in (a, bx, by, cx, cy, d))
    b2, c2 = bx * bx + by * by, cx * cx + cy * cy
    ux, uy = (cy * b2 - by * c2) / d, (bx * c2 - cx * b2) / d
    r = np.hypot(ux, uy)
    if bounded:
        fits = r <= max(np.ptp(px[i]), np.ptp(py[i]))
        if not fits.any():
            return None
        a, ux, uy, r = (v[fits] for v in (a, ux, uy, r))
    x, y = px[a] + ux, py[a] + uy
    away = np.abs(np.hypot(px[i][None, :] - x[:, None], py[i][None, :] - y[:, None]) - r[:, None])
    agree = away <= np.maximum(1.5, VOTE_TOLERANCE * r)[:, None]
    best = agree[int(np.argmax(agree.sum(axis=1)))]
    if best.sum() < MIN_POINTS:
        return None
    keep = np.zeros_like(ok)
    keep[i[best]] = True
    return keep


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


def _shifted(d: Diagnosis, x0: int, y0: int) -> Diagnosis:
    """A diagnosis from a cropped view, in frame pixels."""
    if x0 == 0 and y0 == 0:
        return d
    cand = (
        None
        if d.candidate is None
        else replace(d.candidate, x=d.candidate.x + x0, y=d.candidate.y + y0)
    )
    first = None if d.first is None else replace(d.first, cx=d.first.cx + x0, cy=d.first.cy + y0)
    res = None if d.result is None else replace(d.result, cx=d.result.cx + x0, cy=d.result.cy + y0)
    return Diagnosis(d.stage, cand, first, res)
