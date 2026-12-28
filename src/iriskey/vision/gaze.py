"""Did the eye look to one side for a while? (Sprint 18, S18-T6, A41)

Input: where the pupil was in each picture, first while the person looked into the camera
(``before``), then for ``WATCH_S`` (``add``). Output: ``right``, ``left`` or ``none``.

An eye that turns does two things in the picture: the pupil moves to that side, about 10 mm x
sin(angle), **and** it gets narrower in that direction, about cos(angle). A head that only moves
does the first, not the second. So a picture counts for a side only when both are there:

- moved at least ``MIN_SHIFT_MM`` from where it was;
- width / height of the pupil at most ``MAX_SQUEEZE`` x what it was. Together: about 20 degrees.

The person must look to that side ``hold_s`` longer than to the other one. A loss of at most
``BLINK_S`` between two pictures of the same side counts as that side: a blink, or a pupil at the
edge of the eye. An eye that turns so far that the pupil is not found any more counts as nothing:
then the look is **missed** (docs/which-eye-proposal.md).

``WATCH_S`` is longer than the look, because a person first hears the words and then turns the eye:
1.1 to 1.4 s on the real eye (2026-12-29, ISSUE-115). In an eye that is turned far, the search
sometimes finds only a part of the pupil, or a lash with it. The height of a pupil does not change
when the eye turns, so where it is a quarter smaller or larger the shape says nothing: such a
picture counts as the look before or after it when the pupil is still at that place.

``right`` is the right side **of the person**. In a picture that is not mirrored and stands
upright, that is the left side of the picture.

Numbers only; nothing here is written to an event (``core.eyes`` hides the answer).
Evidence: synthetic, and the first looks of one real eye (docs/reports/sprint-18.md).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np

from iriskey.core.eyes import LEFT, NONE, RIGHT

WATCH_S = 4.0
HOLD_S = (1.6, 2.6)  # the shortest and the longest ``hold_s``
REFERENCE_S = 0.5  # the last moment before the watching: the eye looks into the camera
MIN_REFERENCE = 3  # pictures of the pupil in that time
MIN_SHIFT_MM = 2.0
MAX_SQUEEZE = 0.95
SIZE = (
    0.75,
    1.25,
)  # x the long axis before: outside this it is not the whole pupil, or not only it
SAME_PLACE_MM = 2.0
BLINK_S = 0.5
PART = "part"  # not the whole pupil, or not only the pupil
MAX_STEP_S = 0.15  # one picture counts for at most this long, whatever was lost after it


@dataclass(frozen=True)
class PupilPlace:
    """The pupil ellipse in one picture (px, degrees; ``angle`` = direction of the long axis)."""

    cx: float
    cy: float
    major: float
    minor: float
    angle: float

    @property
    def width_to_height(self) -> float:
        a, c = math.radians(self.angle), math.cos
        long2, short2 = self.major**2, self.minor**2
        wide = long2 * c(a) ** 2 + short2 * math.sin(a) ** 2
        high = long2 * math.sin(a) ** 2 + short2 * c(a) ** 2
        return math.sqrt(wide / high) if high > 0 else math.inf


class GazeWatch:
    def __init__(self, px_per_mm: float, hold_s: float = 2.0) -> None:
        if not (math.isfinite(px_per_mm) and px_per_mm > 0):
            raise ValueError("px_per_mm must be a positive number")
        if not HOLD_S[0] <= hold_s <= HOLD_S[1]:
            raise ValueError(f"hold_s must be between {HOLD_S[0]} and {HOLD_S[1]}")
        self._px_per_mm = px_per_mm
        self._hold_s = hold_s
        self._before: deque[tuple[int, PupilPlace]] = deque()
        # time, side, moved (mm). None: no pupil found. PART: the shape says nothing.
        self._seen: list[tuple[int, str | None, float]] = []
        self._reference: tuple[float, float, float] | None = None

    def before(self, ts_ns: int, place: PupilPlace | None) -> None:
        """A picture from before the watching."""
        if place is not None:
            self._before.append((ts_ns, place))
        while self._before and self._before[0][0] < ts_ns - REFERENCE_S * 1e9:
            self._before.popleft()

    def add(self, ts_ns: int, place: PupilPlace | None) -> None:
        if not self._seen and len(self._before) >= MIN_REFERENCE:
            places = [p for _, p in self._before]
            self._reference = (
                float(np.median([p.cx for p in places])),
                float(np.median([p.width_to_height for p in places])),
                float(np.median([p.major for p in places])),
            )
        self._seen.append((ts_ns, *((None, 0.0) if place is None else self._side(place))))

    @property
    def started_ns(self) -> int:
        """The first picture of the watching."""
        return self._seen[0][0]

    @property
    def done(self) -> bool:
        return bool(self._seen) and self._seen[-1][0] - self._seen[0][0] >= WATCH_S * 1e9

    def result(self) -> str:
        seconds = {RIGHT: 0.0, LEFT: 0.0}
        sides = self._without_blinks(self._whole())
        for (ts, *_), (after, *_), side in zip(self._seen, self._seen[1:], sides, strict=False):
            if side in seconds:
                seconds[side] += min((after - ts) / 1e9, MAX_STEP_S)
        more = seconds[RIGHT] - seconds[LEFT]  # who looks around has looked to no side
        if abs(more) < self._hold_s:
            return NONE
        return RIGHT if more > 0 else LEFT

    def _side(self, place: PupilPlace) -> tuple[str, float]:
        if self._reference is None:
            return NONE, 0.0
        x, shape, size = self._reference
        moved = (place.cx - x) / self._px_per_mm
        if abs(moved) < MIN_SHIFT_MM:
            return NONE, moved
        if not SIZE[0] * size <= place.major <= SIZE[1] * size:
            return PART, moved
        if place.width_to_height > MAX_SQUEEZE * shape:
            return NONE, moved
        return (RIGHT if moved < 0 else LEFT), moved  # the picture is not mirrored

    def _whole(self) -> list[str | None]:
        """A part of the pupil counts as the look next to it at the same place, or as not found."""
        out = [side for _, side, _ in self._seen]
        for order in (range(len(out)), range(len(out) - 1, -1, -1)):
            side, at = NONE, 0.0
            for i in order:
                moved = self._seen[i][2]
                if out[i] in (RIGHT, LEFT):
                    if self._seen[i][1] != PART:
                        side, at = str(out[i]), moved
                elif out[i] == PART and side != NONE and abs(moved - at) <= SAME_PLACE_MM:
                    out[i] = side
                elif out[i] is not None:
                    side = NONE
        return [None if side == PART else side for side in out]

    def _without_blinks(self, sides: list[str | None]) -> list[str | None]:
        out = list(sides)
        last: int | None = None
        for i, side in enumerate(sides):
            if side is None:
                continue
            if last is not None and i > last + 1 and sides[last] == side:
                if self._seen[i][0] - self._seen[last][0] <= BLINK_S * 1e9:
                    out[last + 1 : i] = [side] * (i - last - 1)
            last = i
        return out
