"""Did the eye look to one side for a while? (Sprint 18, S18-T6, A41)

Input: where the pupil was in each picture, first while the person looked into the camera
(``before``), then for ``WATCH_S`` (``add``). Output: ``right``, ``left`` or ``none``.

An eye that turns does two things in the picture: the pupil moves to that side, about 10 mm x
sin(angle), **and** it gets narrower in that direction, about cos(angle). A head that only moves
does the first, not the second. So a picture counts for a side only when both are there:

- moved at least ``MIN_SHIFT_MM`` from where it was;
- width / height of the pupil at most ``MAX_SQUEEZE`` x what it was. Together: about 20 degrees.

The person must look to that side for ``hold_s`` in total. A loss of at most ``BLINK_S`` between two
pictures of the same side counts as that side (a blink). An eye that turns so far that the pupil is
not found any more counts as nothing: then the look is **missed** (docs/which-eye-proposal.md).

``right`` is the right side **of the person**. In a picture that is not mirrored and stands
upright, that is the left side of the picture.

Numbers only; nothing here is written to an event (``core.eyes`` hides the answer).
Evidence: synthetic. How often a look is missed or seen by mistake must be measured on real eyes.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np

from iriskey.core.eyes import LEFT, NONE, RIGHT

WATCH_S = 3.0
REFERENCE_S = 0.5  # the last moment before the watching: the eye looks into the camera
MIN_REFERENCE = 3  # pictures of the pupil in that time
MIN_SHIFT_MM = 2.0
MAX_SQUEEZE = 0.95
BLINK_S = 0.3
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
        if not WATCH_S / 2 < hold_s < WATCH_S:  # above the half, two sides can never both win
            raise ValueError(f"hold_s must be between {WATCH_S / 2} and {WATCH_S}")
        self._px_per_mm = px_per_mm
        self._hold_s = hold_s
        self._before: deque[tuple[int, PupilPlace]] = deque()
        self._seen: list[tuple[int, str | None]] = []  # None: no pupil found
        self._reference: tuple[float, float] | None = None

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
            )
        self._seen.append((ts_ns, None if place is None else self._side(place)))

    @property
    def started_ns(self) -> int:
        """The first picture of the watching."""
        return self._seen[0][0]

    @property
    def done(self) -> bool:
        return bool(self._seen) and self._seen[-1][0] - self._seen[0][0] >= WATCH_S * 1e9

    def result(self) -> str:
        seconds = {RIGHT: 0.0, LEFT: 0.0}
        sides = self._without_blinks()
        for (ts, _), (after, _), side in zip(self._seen, self._seen[1:], sides, strict=False):
            if side in seconds:
                seconds[side] += min((after - ts) / 1e9, MAX_STEP_S)
        return next((side for side, s in seconds.items() if s >= self._hold_s), NONE)

    def _side(self, place: PupilPlace) -> str:
        if self._reference is None:
            return NONE
        x, shape = self._reference
        moved = (place.cx - x) / self._px_per_mm
        if abs(moved) < MIN_SHIFT_MM or place.width_to_height > MAX_SQUEEZE * shape:
            return NONE
        return RIGHT if moved < 0 else LEFT  # the picture is not mirrored

    def _without_blinks(self) -> list[str | None]:
        out = [side for _, side in self._seen]
        last: int | None = None
        for i, side in enumerate(out):
            if side is None:
                continue
            if last is not None and i > last + 1 and out[last] == side:
                if self._seen[i][0] - self._seen[last][0] <= BLINK_S * 1e9:
                    out[last + 1 : i] = [side] * (i - last - 1)
            last = i
        return out
