"""Did the eye look to one side, or up, for a while? (Sprint 18, S18-T6, A41, A42)

Input: where the pupil was in each picture, first while the person looked into the camera
(``before``), then for ``WATCH_S`` (``add``). Output: ``right``, ``left``, ``up``, ``none``, or
``blind``: a whole look could be hidden in the time in which no pupil was seen (the person was
pulled away, something covers the camera, no light). That is not the same as "looked nowhere".

An eye that turns does two things in the picture: the pupil moves that way, about 10 mm x
sin(angle), **and** it gets narrower in that direction, about cos(angle). A head that only moves
does the first, not the second. So a picture counts for a look only when both are there:

- moved at least ``MIN_SHIFT_MM`` from where it was when the eye last looked straight (the head may
  have moved on since the watching began);
- its size in that direction, compared with its size across it, is at most ``MAX_SQUEEZE`` x what it
  was. Together: about 23 degrees.

The person must look there ``hold_s`` longer than to all other places. A loss of at most ``BLINK_S``
between two pictures of the same look counts as that look: a blink, or a pupil at the edge of the
eye.

``WATCH_S`` is longer than the look, because a person first hears the words and then turns the eye:
0.3 to 3.3 s on the real eye (2026-12-29, ISSUE-115; the words alone take 1.5 s). A look that begins
after 2.7 s is too late.

**The lid.** In an eye that looks far to the side the lid often hangs over the pupil. That makes the
pupil lower, never narrower. So a pupil that is far away and has lost ``NARROW`` of its width has
turned, whatever its height is. Any other picture that is neither a clear look nor clearly round
says nothing by its shape (``PART``): it counts as the look before or after it when the pupil is
still at that place. ``CLEAR_S`` of the look must be clear without that.

A lid that hangs over the pupil of a **straight** eye makes it flat too, like a look up. But the lid
rises with an eye that looks up. So a look up counts only when the upper edge of the pupil is free.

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

from iriskey.core.eyes import BLIND, LEFT, NONE, RIGHT, UP

WATCH_S = 4.5
HOLD_S = (1.6, 2.6)  # the shortest and the longest ``hold_s``
REFERENCE_S = 0.5  # the last moment before the watching: the eye looks into the camera
MIN_REFERENCE = 3  # pictures of the pupil in that time
STRAIGHT_S = 1.0  # the place of a straight eye: the middle of its last pictures. It follows slowly,
NEW_PLACE_S = 0.3  # so an eye that goes up in two steps is not lost; a new place needs less
MIN_SHIFT_MM = 3.0
MAX_SQUEEZE = 0.92
ROUND = 0.95  # between this and MAX_SQUEEZE: neither a look nor a straight eye
WHOLE = (0.85, 1.25)  # x the size across, before: outside this it is not the whole pupil
FAR_MM = 4.0
NARROW = (0.40, 0.70)  # x the width before: 45 to 65 degrees
MIN_NARROW_HEIGHT = 0.35  # smaller: some other dark spot
MIN_FLAT = 0.65  # height / width of a look up (50 degrees): flatter is a lid
FREE_TOP = 0.7  # share of the upper edge of the pupil that must be visible for a look up
LEVEL_MM = 5.0  # who looks to the side does not look far up or down
SAME_PLACE_MM = 2.0
BLINK_S = 0.5
CLEAR_S = 0.3
MAX_STEP_S = 0.15  # one picture counts for at most this long, whatever was lost after it
PART = "part"  # not the whole pupil, or not only the pupil


@dataclass(frozen=True)
class PupilPlace:
    """The pupil ellipse in one picture (px, degrees; ``angle`` = direction of the long axis).
    ``top``: how much of its upper edge was visible, 0 to 1."""

    cx: float
    cy: float
    major: float
    minor: float
    angle: float
    top: float = 1.0

    @property
    def width(self) -> float:
        a = math.radians(self.angle)
        return math.hypot(self.major * math.cos(a), self.minor * math.sin(a))

    @property
    def height(self) -> float:
        a = math.radians(self.angle)
        return math.hypot(self.major * math.sin(a), self.minor * math.cos(a))

    @property
    def width_to_height(self) -> float:
        return self.width / self.height if self.height > 0 else math.inf


@dataclass(frozen=True)
class _Seen:
    ts_ns: int
    look: str | None  # None: no pupil found
    x: float = 0.0  # mm from where it was
    y: float = 0.0

    def near(self, other: _Seen) -> bool:
        return math.hypot(self.x - other.x, self.y - other.y) <= SAME_PLACE_MM


class GazeWatch:
    def __init__(self, px_per_mm: float, hold_s: float = 1.8) -> None:
        if not (math.isfinite(px_per_mm) and px_per_mm > 0):
            raise ValueError("px_per_mm must be a positive number")
        if not HOLD_S[0] <= hold_s <= HOLD_S[1]:
            raise ValueError(f"hold_s must be between {HOLD_S[0]} and {HOLD_S[1]}")
        self._px_per_mm = px_per_mm
        self._hold_s = hold_s
        self._before: deque[tuple[int, PupilPlace]] = deque()
        self._seen: list[_Seen] = []
        self._size: tuple[float, float] | None = None  # px, the pupil of the straight eye
        self._straight: list[tuple[int, float, float]] = []  # its last places
        self._elsewhere: list[tuple[int, float, float]] = []  # straight too, but at a new place

    def before(self, ts_ns: int, place: PupilPlace | None) -> None:
        """A picture from before the watching. A blink at its end takes nothing away."""
        if place is None:
            return
        self._before.append((ts_ns, place))
        while self._before[0][0] < ts_ns - REFERENCE_S * 1e9:
            self._before.popleft()

    def add(self, ts_ns: int, place: PupilPlace | None) -> None:
        if not self._seen and len(self._before) >= MIN_REFERENCE:
            places = [p for _, p in self._before]
            wide, high = ([getattr(p, name) for p in places] for name in ("width", "height"))
            self._size = float(np.median(wide)), float(np.median(high))
            self._straight = [(ts, p.cx, p.cy) for ts, p in self._before]
        self._seen.append(_Seen(ts_ns, None) if place is None else self._judge(ts_ns, place))

    @property
    def started_ns(self) -> int:
        """The first picture of the watching."""
        return self._seen[0].ts_ns

    @property
    def done(self) -> bool:
        return bool(self._seen) and self._seen[-1].ts_ns - self.started_ns >= WATCH_S * 1e9

    def result(self) -> str:
        clear = self.seconds([seen.look for seen in self._seen])
        seconds = self.seconds(self._without_blinks(self._whole()))
        sides = {name: seconds[name] for name in (RIGHT, LEFT, UP)}
        look = max(sides, key=lambda name: sides[name])
        more = 2 * sides[look] - sum(sides.values())  # who looks around has looked nowhere
        if more >= self._hold_s and clear[look] >= CLEAR_S:
            return look
        return BLIND if WATCH_S - sum(clear.values()) >= self._hold_s else NONE

    def seconds(self, looks: list[str | None]) -> dict[str, float]:
        """How long each look was, and ``none``: a pupil that was seen and looked nowhere."""
        out = {RIGHT: 0.0, LEFT: 0.0, UP: 0.0, NONE: 0.0}
        for one, after, look in zip(self._seen, self._seen[1:], looks, strict=False):
            if look in out:
                out[look] += min((after.ts_ns - one.ts_ns) / 1e9, MAX_STEP_S)
        return out

    def _judge(self, ts_ns: int, place: PupilPlace) -> _Seen:
        if self._size is None:
            return _Seen(ts_ns, None)  # nothing to compare it with
        wide, high = place.width / self._size[0], place.height / self._size[1]
        whole_width, whole_height = (WHOLE[0] <= size <= WHOLE[1] for size in (wide, high))
        x, y = (  # mm; the picture stands upright: up is negative
            (now - float(np.median(was))) / self._px_per_mm
            for now, was in zip(
                (place.cx, place.cy), list(zip(*self._straight, strict=True))[1:], strict=True
            )
        )
        clearly_round = whole_width and whole_height and ROUND < wide / high < 1 / ROUND
        if clearly_round:
            self._looks_straight(ts_ns, place, math.hypot(x, y) <= MIN_SHIFT_MM)
        side = RIGHT if x < 0 else LEFT  # the picture is not mirrored
        look = NONE
        if abs(x) >= MIN_SHIFT_MM and whole_height and wide <= MAX_SQUEEZE * high:
            look = side
        elif -y >= MIN_SHIFT_MM and whole_width and high <= MAX_SQUEEZE * wide:
            free = place.top >= FREE_TOP and high >= MIN_FLAT * wide
            look = UP if free else PART
        elif (
            abs(x) >= FAR_MM
            and abs(y) <= LEVEL_MM
            and NARROW[0] <= wide <= NARROW[1]
            and high >= MIN_NARROW_HEIGHT
        ):
            look = side
        elif max(abs(x), -y) >= MIN_SHIFT_MM and not clearly_round:
            look = PART
        if look not in (NONE, PART):
            self._elsewhere.clear()
        return _Seen(ts_ns, look, x, y)

    def _looks_straight(self, ts_ns: int, place: PupilPlace, near: bool) -> None:
        """The head moves slowly, so the place moves on with it. At a new place it takes some
        pictures: a single one may be a turned eye with a lid over it."""
        places, span_s = (self._straight, STRAIGHT_S) if near else (self._elsewhere, NEW_PLACE_S)
        places[:] = [p for p in places if p[0] >= ts_ns - span_s * 1e9]
        places.append((ts_ns, place.cx, place.cy))
        if near or len(places) >= MIN_REFERENCE:
            self._straight, self._elsewhere = places, []

    def _whole(self) -> list[str | None]:
        """``PART`` counts as the look next to it at the same place, or as not found."""
        out = [seen.look for seen in self._seen]
        for order in (range(len(out)), range(len(out) - 1, -1, -1)):
            last: _Seen | None = None
            look: str | None = None
            for i in order:
                seen = self._seen[i]
                if out[i] == PART and last is not None and seen.near(last):
                    out[i] = look
                if out[i] not in (None, NONE, PART):
                    last, look = seen, out[i]
                elif out[i] is not None:
                    last = look = None
        return [None if look == PART else look for look in out]

    def _without_blinks(self, looks: list[str | None]) -> list[str | None]:
        out = list(looks)
        last: int | None = None
        for i, look in enumerate(looks):
            if look is None:
                continue
            if last is not None and i > last + 1 and looks[last] == look:
                if self._seen[i].ts_ns - self._seen[last].ts_ns <= BLINK_S * 1e9:
                    out[last + 1 : i] = [look] * (i - last - 1)
            last = i
        return out
