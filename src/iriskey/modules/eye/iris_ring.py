"""Is there an iris around this dark spot? (Sprint 14, S14-T2, ISSUE-053.)

A pupil is dark and round, but so are a nostril, a gap in the eyebrow and a corner in the
shadow. Only the pupil lies in the middle of a second, larger circle: the iris, darker than
the white of the eye next to it. ``iris_around`` looks to the left and to the right of the
spot and wants, **on both sides**, a clear step from darker to brighter at nearly the same
distance. Each side is looked at in three overlapping fans (up, middle, down), because a
lid can hide the upper or the lower part. The left and the right fan that agree best
count, not the clearest ones: the clearest edge can be the line of the lashes.

The iris of an eye that is turned far to the side is narrower too. ``turned`` accepts that; the
detector uses it only while a look is watched for.

It is a quick check (one centre, no search), used by the detector for every find.
The exact iris circle comes later from ``vision.iris.segment``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

SECTOR_DEG = 32.0  # half width of the left and the right sector
RAYS_PER_SIDE = 17
FANS = (slice(0, 9), slice(4, 13), slice(8, 17))  # of the rays of one side
MIN_RATIO, MAX_RATIO = 1.22, 11.0  # iris / pupil radius; wide, a first outline is rough
IRIS_PX = (35.0, 180.0)  # iris radius in the eye modes: from about 25 cm to about 6 cm
TURNED = 0.5  # x the smallest iris radius: the iris of an eye that is turned by 60 degrees
STEP_PX = 1.0
WINDOW_PX = 7  # levels are compared over this many px before and after the edge
MIN_RISE = 7.0  # grey levels from iris to white, on the weaker side
MIN_RELATIVE_RISE = 0.05  # of the level outside
MAX_SIDE_DIFFERENCE = 0.30  # left and right radius: the pupil may sit off-centre
MIN_AGREE = 0.65  # share of the rays of a fan that show the step at the same place


@dataclass(frozen=True)
class IrisRing:
    radius: float  # px, mean of both sides
    rise: float  # grey levels, the weaker side


class IrisCheck:
    def __init__(self, turned: bool = False) -> None:
        self._smallest = IRIS_PX[0] * (TURNED if turned else 1.0)
        half = math.radians(SECTOR_DEG)
        side = np.linspace(-half, half, RAYS_PER_SIDE, dtype=np.float32)
        angles = np.concatenate([side, side + math.pi])
        self._cos, self._sin = np.cos(angles), np.sin(angles)

    def iris_around(self, y: np.ndarray, cx: float, cy: float, r: float) -> IrisRing | None:
        """The ring around a dark spot of radius ``r``, or None: no iris there."""
        h, w = y.shape
        if not (all(map(math.isfinite, (cx, cy, r))) and 0 <= cx < w and 0 <= cy < h and r > 0):
            return None  # a first outline can lie outside the picture (ISSUE-055)
        low = max(MIN_RATIO * r, self._smallest) - WINDOW_PX
        high = min(MAX_RATIO * r, IRIS_PX[1]) + WINDOW_PX
        t = np.arange(max(low, 1.1 * r), high, STEP_PX, dtype=np.float32)
        if len(t) < 3 * WINDOW_PX:
            return None
        reach = float(t[-1]) + 2
        x0, y0 = max(0, int(cx - reach)), max(0, int(cy - reach))
        x1, y1 = min(w, int(cx + reach) + 2), min(h, int(cy + reach) + 2)
        view = y[y0:y1, x0:x1]
        mx = (cx - x0) + self._cos[:, None] * t[None, :]
        my = (cy - y0) + self._sin[:, None] * t[None, :]
        prof = cv2.remap(view, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        found = []
        for rows in (slice(0, RAYS_PER_SIDE), slice(RAYS_PER_SIDE, None)):
            side = prof[rows]
            edges = [e for fan in FANS if (e := self._edge(side[fan], t)) is not None]
            if not edges:
                return None
            found.append(edges)
        pairs = [(a, b) for a in found[0] for b in found[1]]
        (ra, rise_a), (rb, rise_b) = min(pairs, key=lambda p: abs(p[0][0] - p[1][0]))
        radius = (ra + rb) / 2
        if abs(ra - rb) > MAX_SIDE_DIFFERENCE * radius:
            return None
        return IrisRing(radius, min(rise_a, rise_b))

    @staticmethod
    def _edge(prof: np.ndarray, t: np.ndarray) -> tuple[float, float] | None:
        """(radius, rise) of the clearest step up in one fan. The median over the rays
        ignores single hairs and reflections."""
        middle = len(prof) // 2  # np.median does the same, but 4x slower on small arrays
        line = np.partition(prof, middle, axis=0)[middle].astype(np.float32)
        total = np.concatenate([[0.0], np.cumsum(line)])
        n = WINDOW_PX
        i = np.arange(n, len(line) - n + 1)
        before = (total[i] - total[i - n]) / n
        after = (total[i + n] - total[i]) / n
        step = after - before
        k = int(np.argmax(step))
        if k in (0, len(step) - 1):
            return None  # still rising from the spot itself, or not reached
        rise = float(step[k])
        if rise < max(MIN_RISE, MIN_RELATIVE_RISE * float(after[k])):
            return None
        # An iris edge is one curve: most single rays step up there too. Hairs and folds
        # that happen to make a step in the median do so at different places.
        a, b = i[k] - n, i[k] + n
        single = prof[:, i[k] : b].mean(axis=1) - prof[:, a : i[k]].mean(axis=1)
        if float((single >= 0.5 * rise).mean()) < MIN_AGREE:
            return None
        return float(t[i[k]]), rise
