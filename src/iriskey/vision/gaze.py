"""Did the eye look to one side, or up, for a while? (Sprint 18, S18-T6, A41, A42)

Input: where the pupil was in each picture, first while the person looked into the camera
(``before``), then for ``WATCH_S`` (``add``). Output: ``right``, ``left``, ``up``, ``none``, or
``blind``: a whole look could be hidden in the time in which nobody could say where the eye looked
(the person was pulled away, something covers the camera, no light). That is not "looked nowhere".

An eye that turns does two things in the picture: the pupil gets **narrower** in the direction of
the turn, about cos(angle), and it **moves** that way, about 10 mm x sin(angle). A head that only
moves does the second, not the first. So every picture is asked two things:

1. In which direction did the pupil get narrower than that of the straight eye, and how much? At
   most ``MAX_SQUEEZE`` of before. Any direction, also a slanted one.
2. Did it move ``MIN_SHIFT_MM`` or more in that direction? That also tells right from left and up
   from down. What the head does across it does not matter.

Together: a turn of about 23 degrees or more.

**The straight eye** is not only the one from before the watching. The head moves on (20 mm on the
real eye), comes nearer or leans back; the pupil opens again after a flash. So its place, size and
shape follow the pictures in which the pupil is round (``_StraightEye``).

**The lid.** In an eye that looks far to the side the lid often hangs over the pupil. That makes it
lower, never narrower; and what the search says about the height is then only a guess. So for a look
to the side the **width** itself must be smaller than before, and much smaller (``LID_WIDTH``) when
the upper edge is hidden. A pupil that is far away and has lost ``NARROW`` of its width has turned,
whatever its height is; when nothing else shows it, it must be seen for ``LID_CLEAR_S``.

Over a **straight** eye a lid makes the pupil flat, like a look up. But the lid rises with an eye
that looks up: so that counts only when the upper edge of the pupil is free.

**What cannot be judged** (``PART``: a part of a pupil, or squeezed but hardly moved) counts as the
look beside it when the pupil is still at that place. ``CLEAR_S`` of a look must be clear without
that. The person must look there ``hold_s`` longer than to all other places; a loss of at most
``BLINK_S`` inside a look counts as that look.

``WATCH_S`` is longer than the look, because a person first hears the words and then turns the eye:
0.3 to 3.3 s on the real eye (2026-12-29, ISSUE-115; the words alone take 1.5 s). A look that begins
after 2.7 s is too late.

``right`` is the right side **of the person**. In a picture that is not mirrored and stands
upright, that is the left side of the picture.

Numbers only; nothing here is written to an event (``core.eyes`` hides the answer).
Evidence: synthetic (``scripts/look_benchmark.py``). An older form of the rule saw the first looks
of one real eye (docs/reports/sprint-18.md).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from iriskey.core.eyes import BLIND, LEFT, NONE, RIGHT, UP

WATCH_S = 4.5
HOLD_S = (1.6, 2.6)  # the shortest and the longest ``hold_s``
MIN_SHIFT_MM = 3.0
MAX_SQUEEZE = 0.92
ROUND = 0.95  # rounder than this: the eye looks straight. Between the two: nobody can say
WHOLE = (0.85, 1.35)  # x the size across, before: outside this it is not the whole pupil
# far to the side, with the lid over the pupil
FAR_MM = 4.0
NARROW = (0.40, 0.70)  # x the width before: 45 to 65 degrees
LID_WIDTH = 0.85  # x the width before, at most, when the upper edge is hidden: 32 degrees
MIN_NARROW_HEIGHT = 0.35  # smaller: some other dark spot
LEVEL_MM = 5.0  # who looks to the side does not look far up or down
# up
MIN_FLAT = 0.65  # of a look that is not to the side (50 degrees): flatter is a lid
FREE_TOP = 0.7  # share of the upper edge of the pupil that must be visible
SIDEWAYS = 0.5  # sine of 30 degrees: a lid does not make a pupil narrower in this direction
# the straight eye
REFERENCE_S = 0.5  # the last moment before the watching: the eye looks into the camera
MIN_REFERENCE = 3  # pictures of the pupil in that time
STRAIGHT_S = 1.0  # its place comes from this time: an eye that goes up in two steps is seen
GOES_ON_S = 0.5  # the head goes on moving for this long after the last of its pictures
NEW_PLACE_S = 0.2  # after a jump: an unbroken run of round pictures
MIN_APART_S = 0.15  # of two pictures that show how the head moves
SAME_EYE = (0.55, 1.8)  # x its size: more than any head movement or pupil does so fast
# time
SAME_PLACE_MM = 2.0
BLINK_S = 0.5
CLEAR_S = 0.3
LID_CLEAR_S = 1.0
MAX_STEP_S = 0.15  # one picture counts for at most this long, whatever was lost after it

PART = "part"  # cannot be judged alone
# Directions in degrees: 0 is the right side of the person, 90 is up, 180 is left. A slanted look
# belongs to two words; the nearer one wins. Lower right (a door handle) belongs to none.
SECTORS = {RIGHT: (0.0, -40.0, 60.0), UP: (90.0, -60.0, 60.0), LEFT: (180.0, -60.0, 40.0)}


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
    def matrix(self) -> tuple[float, float, float]:
        """xx, xy, yy: the size in a direction u is sqrt(u' M u)."""
        a = math.radians(self.angle)
        c, s, long2, short2 = math.cos(a), math.sin(a), self.major**2, self.minor**2
        return (
            long2 * c * c + short2 * s * s,
            (long2 - short2) * c * s,
            long2 * s * s + short2 * c * c,
        )

    @property
    def width(self) -> float:
        return math.sqrt(self.matrix[0])

    @property
    def height(self) -> float:
        return math.sqrt(self.matrix[2])


class _StraightEye:
    """The pupil when the eye last looked into the camera: place (px), size and shape."""

    def __init__(self, pictures: list[tuple[int, PupilPlace]]) -> None:
        self._last = pictures
        self._run: list[tuple[int, PupilPlace]] = []  # round pictures at a new place
        self._shape: tuple[float, float, float] | None = None
        # The lid always hangs over this pupil: its height is never seen.
        self.hooded = sum(p.top >= FREE_TOP for _, p in pictures) < MIN_REFERENCE
        self._measure()

    def _measure(self) -> None:
        places = [p for _, p in self._last]
        t = np.array([ts for ts, _ in self._last]) / 1e9
        xy = np.array([(p.cx, p.cy) for p in places])
        # The middle of all slopes: the way of the head, also when the eye jumped at the end.
        i, j = np.triu_indices(len(t), 1)
        apart = t[j] - t[i] >= MIN_APART_S
        i, j = i[apart], j[apart]
        self._speed = np.zeros(2)
        if len(i):
            self._speed = np.median((xy[j] - xy[i]) / (t[j] - t[i])[:, None], axis=0)
        self._middle_s, self._middle = float(np.median(t)), np.median(xy, axis=0)
        self._last_s = float(t[-1])
        free = [p.matrix for p in places if p.top >= FREE_TOP]
        if len(free) >= MIN_REFERENCE:
            xx, xy, yy = (float(v) for v in np.median(free, axis=0))
            self._shape = xx, xy, yy
        elif self._shape is None or self.hooded:  # what the lid leaves free is as wide as high
            wide = float(np.median([p.matrix[0] for p in places]))
            self._shape = wide, 0.0, wide

    def places(self, ts_ns: int) -> tuple[np.ndarray, np.ndarray]:
        """Where it was (px), and where it would be now if the head went on. The first one is right
        for an eye that turns in two steps, the second one for a head that moves all the time."""
        now = min(ts_ns / 1e9, self._last_s + GOES_ON_S)
        return self._middle, self._middle + self._speed * (now - self._middle_s)

    def follow(self, ts_ns: int, place: PupilPlace, near: bool) -> None:
        """A picture of a round pupil. At a new place it takes an unbroken run of them: a single
        one may be a turned eye with a lid over it."""
        if near:
            self._run.clear()
            self._last = [p for p in self._last if p[0] >= ts_ns - STRAIGHT_S * 1e9]
            self._last.append((ts_ns, place))
        else:
            self._run.append((ts_ns, place))
            if len(self._run) < MIN_REFERENCE or ts_ns - self._run[0][0] < NEW_PLACE_S * 1e9:
                return
            self._last, self._run = self._run, []
        self._measure()

    def broken(self) -> None:
        """Any other picture."""
        self._run.clear()

    def share(self, place: PupilPlace) -> tuple[float, float]:
        """Width and height, x those of the straight eye."""
        assert self._shape is not None  # noqa: S101 - _measure() has set it
        xx, _, yy = place.matrix
        return math.sqrt(xx / self._shape[0]), math.sqrt(yy / self._shape[2])

    def squeeze(self, place: PupilPlace) -> tuple[float, float, float, float]:
        """(smallest / largest share of the size before, over all directions; the largest one; the
        direction of the smallest one, x and y of the picture)."""
        assert self._shape is not None  # noqa: S101 - _measure() has set it
        a0, b0, c0 = self._shape
        a, b, c = place.matrix
        # The shares are the roots of det(M - s^2 M0) = 0.
        p, q, r = a0 * c0 - b0 * b0, a * c0 + c * a0 - 2 * b * b0, a * c - b * b
        root = math.sqrt(max(0.0, q * q - 4 * p * r))
        low, high = max(0.0, (q - root) / (2 * p)), (q + root) / (2 * p)
        rows = (a - low * a0, b - low * b0), (b - low * b0, c - low * c0)
        x, y = max(rows, key=lambda row: math.hypot(*row))
        size = math.hypot(x, y)
        ux, uy = (-y / size, x / size) if size > 0 else (1.0, 0.0)
        return math.sqrt(low / high), math.sqrt(high), ux, uy


@dataclass(frozen=True)
class _Seen:
    ts_ns: int
    look: float | str | None  # degrees; NONE; PART; None: no pupil, or nothing to compare it with
    x: float = 0.0  # mm, in the picture
    y: float = 0.0
    straight: bool = False  # a PART that no look is beside: probably only a lid
    guess: bool = False  # a look that only the width shows: the lid hides the height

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
        self._before: list[tuple[int, PupilPlace]] = []
        self._seen: list[_Seen] = []
        self._eye: _StraightEye | None = None

    def before(self, ts_ns: int, place: PupilPlace | None) -> None:
        """A picture from before the watching. A blink at its end takes nothing away."""
        if place is None:
            return
        self._before = [p for p in self._before if p[0] >= ts_ns - REFERENCE_S * 1e9]
        self._before.append((ts_ns, place))

    def add(self, ts_ns: int, place: PupilPlace | None) -> None:
        if not self._seen and len(self._before) >= MIN_REFERENCE:
            self._eye = _StraightEye(self._before)
        if self._eye is None or place is None:
            if self._eye is not None:
                self._eye.broken()
            self._seen.append(_Seen(ts_ns, None))
        else:
            self._seen.append(self._judge(self._eye, ts_ns, place))

    @property
    def last_place(self) -> PupilPlace | None:
        """The pupil in the last picture before the watching: look for it around there."""
        return self._before[-1][1] if self._before else None

    @property
    def started_ns(self) -> int:
        """The first picture of the watching."""
        return self._seen[0].ts_ns

    @property
    def done(self) -> bool:
        return bool(self._seen) and self._seen[-1].ts_ns - self.started_ns >= WATCH_S * 1e9

    def _judge(self, eye: _StraightEye, ts_ns: int, place: PupilPlace) -> _Seen:
        flat, across, ux, uy = eye.squeeze(place)
        at = np.array((place.cx, place.cy))
        steps = [(at - was) / self._px_per_mm for was in eye.places(ts_ns)]  # mm
        near = min(math.hypot(*step) for step in steps) <= MIN_SHIFT_MM
        x, y = (float(v) for v in max(steps, key=lambda step: abs(step[0] * ux + step[1] * uy)))
        moved = x * ux + y * uy  # in the direction in which the pupil got narrower
        if moved < 0:
            moved, ux, uy = -moved, -ux, -uy
        free = place.top >= FREE_TOP
        sideways = abs(uy) <= SIDEWAYS
        narrower = flat * across <= (MAX_SQUEEZE if free else LID_WIDTH)
        look: float | str = PART
        guess = False
        if (
            WHOLE[0] <= across <= WHOLE[1]
            and (NARROW[0] if sideways else MIN_FLAT) <= flat <= MAX_SQUEEZE
            and moved >= MIN_SHIFT_MM
            and (narrower if sideways else free)
        ):
            look = math.degrees(math.atan2(-uy, -ux))  # the picture is not mirrored, up is negative
        elif self._under_the_lid(eye, place, x, y):
            look, guess = 0.0 if x < 0 else 180.0, True
        elif flat > ROUND and SAME_EYE[0] <= across <= SAME_EYE[1] and (free or near or eye.hooded):
            look = NONE
            eye.follow(ts_ns, place, near)
        if look != NONE:
            eye.broken()
        # A pupil that is squeezed with its edge free does not look into the camera, wherever it is.
        only_a_lid = near and (flat > MAX_SQUEEZE or not (free or sideways))
        return _Seen(ts_ns, look, *(at / self._px_per_mm), straight=only_a_lid, guess=guess)

    @staticmethod
    def _under_the_lid(eye: _StraightEye, place: PupilPlace, x: float, y: float) -> bool:
        """Far to the side, very narrow, and the lid hides a part of the height. A head that leans
        back makes the pupil smaller in both directions and leaves its upper edge free."""
        wide, high = eye.share(place)
        return (
            abs(x) >= FAR_MM
            and abs(y) <= LEVEL_MM
            and NARROW[0] <= wide <= NARROW[1]
            and high >= MIN_NARROW_HEIGHT
            and (wide <= MAX_SQUEEZE * high or place.top < FREE_TOP)
        )

    # --- the whole time -------------------------------------------------------------------------

    def result(self) -> str:
        looks = self._without_blinks(self._joined())
        found = []
        for word, (middle, _, _) in SECTORS.items():
            inside = [look for look in looks if _is(look, word)]
            own = self._time(looks, lambda look, w=word: _is(look, w))
            other = self._time(looks, lambda look: isinstance(look, float)) - own
            seen = self._time([s.look for s in self._seen], lambda look, w=word: _is(look, w))
            sure = [None if s.guess else s.look for s in self._seen]
            clear = self._time(sure, lambda look, w=word: _is(look, w))
            if own - other >= self._hold_s and (clear >= CLEAR_S or seen >= LID_CLEAR_S):
                away = abs(float(np.mean([_from(look, middle) for look in inside])))
                found.append((-round(own - other, 1), away, word))
        if found:
            return min(found)[2]
        judged = [s.look if s.look != PART or s.straight else None for s in self._seen]
        unknown_s = WATCH_S - self._time(judged, lambda look: look is not None)
        return BLIND if unknown_s >= self._hold_s else NONE

    def _time(self, looks: list[float | str | None], which: Callable[..., bool]) -> float:
        steps = zip(self._seen, self._seen[1:], looks, strict=False)
        return sum(
            min((after.ts_ns - one.ts_ns) / 1e9, MAX_STEP_S)
            for one, after, look in steps
            if which(look)
        )

    def _joined(self) -> list[float | str | None]:
        """``PART`` counts as the look next to it at the same place. The head may move meanwhile:
        the place goes from picture to picture. The rest: a lid over a straight eye, or unknown."""
        out = [seen.look for seen in self._seen]
        for order in (range(len(out)), range(len(out) - 1, -1, -1)):
            last: _Seen | None = None
            look: float | str | None = None
            for i in order:
                if out[i] not in (None, NONE) and last is not None and self._seen[i].near(last):
                    # An eye that looks up cannot look down without a jump: only the head moved.
                    if out[i] == PART or abs(_from(out[i], look)) > 90.0:
                        out[i] = look
                if isinstance(out[i], float):
                    last, look = self._seen[i], out[i]
                elif out[i] is not None:
                    last = look = None
        return [
            (NONE if seen.straight else None) if look == PART else look
            for seen, look in zip(self._seen, out, strict=True)
        ]

    def _without_blinks(self, looks: list[float | str | None]) -> list[float | str | None]:
        out = list(looks)
        last: int | None = None
        for i, look in enumerate(looks):
            if look is None:
                continue
            if last is not None and i > last + 1 and _alike(looks[last], look):
                if self._seen[i].ts_ns - self._seen[last].ts_ns <= BLINK_S * 1e9:
                    out[last + 1 : i] = [looks[last]] * (i - last - 1)
            last = i
        return out


def _from(degrees: float, middle: float) -> float:
    """-180 to 180, seen from ``middle``."""
    return (degrees - middle + 180.0) % 360.0 - 180.0


def _is(look: float | str | None, word: str) -> bool:
    middle, low, high = SECTORS[word]
    return isinstance(look, float) and low <= _from(look, middle) <= high


def _alike(one: float | str | None, other: float | str | None) -> bool:
    if isinstance(one, float) and isinstance(other, float):
        return abs(_from(one, other)) <= 45.0
    return False
