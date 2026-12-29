"""Sprint 18 (A41): which eye, where it looked, and how that is hidden. Evidence: synthetic."""

from __future__ import annotations

import io
import json
import math

import pytest

from iriskey.core.events import EventError, EventWriter, check_payload
from iriskey.core.eyes import (
    BLIND,
    EYES,
    LEFT,
    LOOKS,
    NONE,
    RIGHT,
    UNCLEAR,
    UP,
    WORDS,
    Hidden,
    closer_entry,
)
from iriskey.vision.gaze import WATCH_S, GazeWatch, PupilPlace

KEY = bytes(range(32))
RESULT = {"decision": "match", "reason": "", "templates": 2, "demo": False, "input": "camera"}


# --- the hidden code --------------------------------------------------------------------------


def _event(eye: str, look: str, key: bytes = KEY) -> dict[str, object]:
    out = io.StringIO()
    writer = EventWriter(out, sign_key=bytes(32))
    writer.emit(
        "verify_result", **RESULT, attempt_id="a" * 32, eye=Hidden(key, "a" * 32, eye, look)
    )
    record = json.loads(out.getvalue())
    record["size"] = len(out.getvalue())
    return record


def test_every_value_has_the_same_length_and_a_new_code_in_every_event() -> None:
    records = [_event(eye, look) for eye in WORDS for look in LOOKS for _ in range(3)]
    codes = [r["payload"]["eye"] for r in records]  # type: ignore[index]
    assert {len(c) for c in codes} == {64} and len(set(codes)) == len(codes)
    assert len({r["size"] for r in records}) == 1
    assert {tuple(sorted(r["payload"])) for r in records} == {  # type: ignore[arg-type]
        tuple(sorted([*RESULT, "attempt_id", "eye"]))
    }


def test_the_code_can_be_read_only_with_the_key() -> None:
    record = _event(LEFT, NONE)
    code, event_id = record["payload"]["eye"], str(record["event_id"])  # type: ignore[index]

    def read(key: bytes, attempt: str = "a" * 32) -> list[tuple[str, str]]:
        found = [(e, k) for e in WORDS for k in LOOKS]
        return [(e, k) for e, k in found if Hidden(key, attempt, e, k).code(event_id) == code]

    assert read(KEY) == [(LEFT, NONE)]
    assert read(bytes(32)) == [] and read(KEY, "b" * 32) == []


def test_the_word_itself_can_never_leave() -> None:
    for word in (LEFT, "0" * 64):
        with pytest.raises(EventError, match="hidden"):
            check_payload("verify_result", {**RESULT, "eye": word})
    with pytest.raises(EventError):
        check_payload("verify_result", {**RESULT, "reason": Hidden(KEY, "a", LEFT, NONE)})
    with pytest.raises(EventError):
        check_payload("enrol_result", {"eye": Hidden(KEY, "a", LEFT, NONE)})
    hidden = Hidden(KEY, "a", LEFT, RIGHT)
    assert repr(hidden) == str(hidden) == "Hidden()" and not hasattr(hidden, "__dict__")
    with pytest.raises(ValueError, match="one of") as caught:
        Hidden(KEY, "a", "leftt", NONE)
    assert "leftt" not in str(caught.value)
    with pytest.raises(ValueError, match="one of"):
        Hidden(KEY, "a", UP, NONE)  # a look, not an eye
    with pytest.raises(ValueError, match="32 bytes"):
        Hidden(b"short", "a", LEFT, NONE)


# --- two saved eyes ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("right", "left", "answer"),
    [
        (0.20, 0.45, RIGHT),
        (0.45, 0.20, LEFT),
        (0.45, 0.40, NONE),
        (0.20, 0.25, UNCLEAR),
        (0.31, 0.34, UNCLEAR),
        (0.20, math.inf, UNCLEAR),
        (math.nan, 0.45, UNCLEAR),
    ],
)
def test_never_a_guess(right: float, left: float, answer: str) -> None:
    assert closer_entry(right, left, 0.32) == answer


# --- looking to one side ----------------------------------------------------------------------

PX = 14.0  # px per mm
FPS = 30


def _place(degrees: float = 0.0, moved_mm: float = 0.0) -> PupilPlace:
    """The pupil of an eye that turned to the right of the person, in a head that moved."""
    a = math.radians(degrees)
    x = 768.0 - PX * (9.8 * math.sin(a) + moved_mm)
    return PupilPlace(x, 432.0, 56.0, 56.0 * math.cos(a), 90.0)


def _up(degrees: float = 0.0, moved_mm: float = 0.0, free: float = 1.0) -> PupilPlace:
    """The pupil of an eye that turned up, in a head that went up. ``free``: of its upper edge."""
    a = math.radians(degrees)
    y = 432.0 - PX * (9.8 * math.sin(a) + moved_mm)
    return PupilPlace(768.0, y, 56.0, 56.0 * math.cos(a), 0.0, free)


def _part(
    degrees: float, moved_mm: float = 0.0, wide: float = 0.6, high: float = 0.6, free: float = 0.2
) -> PupilPlace:
    """What the lid leaves free of the pupil. ``free``: of its upper edge."""
    whole = _place(degrees, moved_mm)
    return PupilPlace(whole.cx, whole.cy, 56.0 * high, 56.0 * wide, 90.0, free)


def _far(size: float, moved_mm: float = 0.0, degrees: float = 0.0) -> PupilPlace:
    """The head leans back (or comes nearer), or the pupil gets smaller (or larger)."""
    p = _place(degrees, moved_mm)
    return PupilPlace(p.cx, p.cy, p.major * size, p.minor * size, p.angle)


def _slanted(degrees: float, direction: float) -> PupilPlace:
    """The eye turned in any direction (0: to the right of the person, 90: up)."""
    a, d = math.radians(degrees), math.radians(direction)
    r = PX * 9.8 * math.sin(a)
    x, y = 768.0 - r * math.cos(d), 432.0 - r * math.sin(d)
    return PupilPlace(x, y, 56.0, 56.0 * math.cos(a), (direction + 90.0) % 180.0)


def _look(places, hold_s: float = 1.8, before=None) -> str:  # type: ignore[no-untyped-def]
    watch = GazeWatch(PX, hold_s)
    for i in range(FPS):
        watch.before(i * 10**9 // FPS, _place() if before is None else before(i))
    i = FPS
    while not watch.done:
        watch.add(i * 10**9 // FPS, places((i - FPS) / FPS))
        i += 1
    assert (i - 1 - FPS) / FPS == pytest.approx(WATCH_S, abs=0.05)  # never earlier, never later
    return watch.result()


@pytest.mark.parametrize(
    ("places", "look"),
    [
        (lambda t: _place(), NONE),
        (lambda t: _place(30 if t > 0.5 else 0), RIGHT),
        (lambda t: _place(-30 if t > 0.5 else 0), LEFT),
        (lambda t: _place(30 if 0.5 < t < 1.9 else 0), NONE),  # too short
        (lambda t: _place(30 if t % 1.5 < 0.7 else -30), NONE),  # looks around
        (lambda t: _place(0, moved_mm=5), NONE),  # the head moved, the eye did not turn
        (lambda t: _place(30 if t > 2.4 else 0), RIGHT),  # hears the words, then turns the eye
        (lambda t: _up(30) if t > 1.4 else _up(), UP),
        (lambda t: _up(30) if 1.0 < t < 2.4 else _up(), NONE),  # too short
        (lambda t: _up(-30), NONE),  # down
        (lambda t: _up(moved_mm=6), NONE),  # the head goes up
        (lambda t: _up(30) if t < 2.2 else _place(30), NONE),  # looks around
        # the smallest looks, and what is just too small
        (lambda t: _up(26 if t > 1 else 0), UP),
        (lambda t: _place(26 if t > 1 else 0), RIGHT),
        (lambda t: _up(20 if t > 1 else 0), BLIND),  # neither a look nor a straight eye
        (lambda t: _place(20 if t > 1 else 0), BLIND),
        (lambda t: _up(15 if t > 1 else 0), NONE),
        (lambda t: _place(15 if t > 1 else 0), NONE),
        (lambda t: _place(30, -2.5), BLIND),  # narrow, but only 2.4 mm away: where does it look?
        # it relaxes for a moment, or goes there in two steps
        (lambda t: _up(22 if 1.5 < t < 1.62 else 28 if t > 0.7 else 0), UP),
        (lambda t: _up(28 if t > 1.0 else 20 if t > 0.7 else 0), UP),
        (lambda t: _up(28 if t > 1.0 else 15 if t > 0.7 else 0), UP),
        # a part of the pupil: the lid comes down over a turned eye
        (lambda t: _part(35, wide=0.8) if t > 0.5 else _place(35), RIGHT),
        (lambda t: _part(35, wide=0.8) if t % 1.0 < 0.8 else _place(35), RIGHT),
        (lambda t: _part(35, wide=0.8) if t > 0.2 else _place(35), BLIND),  # too little is clear
        (lambda t: _part(35, 6, wide=0.8) if t > 1.0 else _place(35), BLIND),  # another place
        (lambda t: _part(55, wide=0.55, high=0.45) if t > 1.0 else _place(), RIGHT),  # very narrow
        (lambda t: _up(30, free=0.2 if t > 0.6 else 1.0), UP),
        (lambda t: _up(30, free=0.2), BLIND),  # a lid over the pupil of a straight eye looks so
        # what is no turned eye
        (lambda t: _far(0.75, 5), NONE),  # the head goes back
        (lambda t: _far(0.65, 5), NONE),
        (lambda t: _far(max(0.45, 1 - 0.2 * t), 2 * t), NONE),  # and further back, slowly
        (lambda t: _far(1.3, -5), NONE),  # it comes nearer
        (lambda t: _part(0, 5, wide=0.95, high=0.5), BLIND),  # the head moves, the lid hangs
        (lambda t: _part(0, 0, wide=0.98, high=0.8), NONE),  # only the lid
        # under a lid the height is a guess: only the width counts, and it must be much smaller
        (lambda t: _part(0, 5, wide=0.9, high=1.05), BLIND),
        (lambda t: _part(30, 1, wide=0.83, high=1.05), RIGHT),
        # very narrow for a moment, then nothing: a dark spot beside a closed eye
        (lambda t: _part(55, wide=0.5, high=0.5) if t % 0.5 < 0.05 else None, BLIND),
        (lambda t: _far(0.2, 9), BLIND),  # some dark spot
        (lambda t: _part(0, 3.5, wide=0.55, high=0.6), BLIND),  # narrow, but too near
        (lambda t: _part(0, 6, wide=0.35, high=0.6), BLIND),  # narrower than any look
        (lambda t: PupilPlace(768, 432 - PX * 5, 56, 28, 0.0), BLIND),  # flatter than a look up
        (lambda t: PupilPlace(768 - PX * 6, 432 - PX * 9, 34, 31, 90.0), BLIND),  # far above
        # no pupil: for a moment, or so long that a whole look could be hidden in it
        (lambda t: None if 1.2 < t < 1.45 else _place(30), RIGHT),  # a blink
        (lambda t: None if t % 0.8 < 0.45 else _place(45), RIGHT),  # far out: found now and then
        (lambda t: None if t % 1.2 < 0.7 else _place(45), BLIND),
        (lambda t: None if 0.3 < t < 3.2 else _place(30), BLIND),
        (lambda t: _place() if t < 3.0 else None, NONE),  # goes away at the end
        (lambda t: _place() if t < 2.4 else None, BLIND),  # is pulled away, or a hand comes
        (lambda t: _place(30) if t < 2.5 else None, RIGHT),  # what was seen counts
        (lambda t: None, BLIND),
    ],
)
def test_a_look_needs_a_turned_eye_for_long_enough(places, look: str) -> None:  # type: ignore[no-untyped-def]
    assert _look(places) == look


def test_a_look_is_measured_from_the_last_place_of_the_straight_eye() -> None:
    """On the real eye the head went down by 4 mm before the eye went up by 6 (try 18)."""

    def slow(t: float) -> float:
        return -4.0 * min(1.0, t / 1.5)  # mm up

    assert _look(lambda t: _up(30 if t > 2.2 else 0, slow(t))) == UP
    assert _look(lambda t: _up(0, slow(t))) == NONE
    assert _look(lambda t: _up(0, -8 * min(1.0, t))) == NONE  # the head only
    # at a new place it takes some pictures: a single one may be a turned eye with a lid over it
    assert _look(lambda t: _place(0, 7) if 2.0 < t < 2.04 else _place(45 if t > 1 else 0)) == RIGHT
    lid = lambda t: _part(30, wide=0.87, high=0.9) if 2.0 < t < 2.12 else None  # noqa: E731
    assert _look(lambda t: lid(t) or _place(30 if t > 1 else 0)) == RIGHT
    # the eye looks straight again after the head jumped by 6 mm, and then up
    assert _look(lambda t: _up(30 if t > 2.0 else 0, -6.0 if t > 1.0 else 0.0)) == UP


@pytest.mark.parametrize("rate", [1.0, 2.7, 4.0])  # mm/s against the look, all the time
def test_a_head_that_moves_on_does_not_end_a_look(rate: float) -> None:
    assert _look(lambda t: _up(28 if t > 1.3 else 0, -rate * t)) == UP
    assert _look(lambda t: _place(45 if t > 1.3 else 0, -rate * t)) == RIGHT


@pytest.mark.parametrize("size", [0.66, 0.83, 1.3, 1.45])
def test_the_size_of_the_straight_eye_follows(size: float) -> None:
    """The head goes back by 2.5 cm (0.83), or the pupil opens again after a flash (1.45)."""

    def now(t: float) -> float:
        return 1 + (size - 1) * min(1.0, t / 0.8)

    assert _look(lambda t: _far(now(t), degrees=45 if t > 1.6 else 0)) == RIGHT
    assert _look(lambda t: _far(now(t))) == NONE


@pytest.mark.parametrize("degrees", [28, 35, 45])
@pytest.mark.parametrize("direction", [0, 20, 45, 70, 90, 120, 150, 180, 250, 300])
def test_a_look_in_any_direction(degrees: float, direction: float) -> None:
    """A slanted look belongs to the nearer word. Down, and to the lower right (the handle of the
    door), is no signal, but it is a look somewhere."""
    word = _look(lambda t: _slanted(degrees if t > 1 else 0, direction))
    wanted = {0: RIGHT, 20: RIGHT, 70: UP, 90: UP, 120: UP, 150: LEFT, 180: LEFT, 250: NONE}
    assert word == wanted.get(direction, NONE) if direction != 45 else word in (RIGHT, UP)


def test_a_pupil_that_only_got_higher_did_not_look_to_the_side() -> None:
    """The lid cut it before, and nobody saw that: skin and iris can be equally bright."""

    def before(_i: int) -> PupilPlace:
        return _part(0, 0, wide=1.0, high=0.87, free=1.0)

    assert _look(lambda t: _place(0, 2 * t), before=before) in (NONE, BLIND)


def test_a_lid_over_the_pupil_before_the_watching() -> None:
    """Its height is not known then. When the eye opens, the pupil gets higher: that is no look to
    the side; and an eye that looks up lifts the lid: that is one."""

    def before(_i: int) -> PupilPlace:
        return _part(0, 0, wide=1.0, high=0.85)

    assert _look(lambda t: _place(0, 2 * t), before=before) == NONE
    assert _look(lambda t: _up(28 if t > 1.3 else 0), before=before) == UP
    assert _look(lambda t: _place(45 if t > 1.3 else 0), before=before) == RIGHT


def test_a_blink_before_the_watching_takes_nothing_away() -> None:
    """The eye was closed for the last half second of the measurement."""
    assert _look(lambda t: _place(30), before=lambda i: _place() if i < FPS // 2 else None) == RIGHT


def test_without_a_view_before_nothing_is_claimed() -> None:
    assert _look(lambda t: _place(30), before=lambda i: None) == BLIND


def test_no_light_or_no_pictures_is_not_the_same_as_looking_nowhere() -> None:
    assert GazeWatch(PX).result() == BLIND
    watch = GazeWatch(PX)
    for i in range(2 * FPS):  # the camera stops after 1 s
        (watch.before if i < FPS else watch.add)(i * 10**9 // FPS, _place())
    assert not watch.done and watch.result() == BLIND


def test_the_shape_is_measured_against_the_same_eye_before() -> None:
    """A camera a little from the side sees every pupil narrower: that alone is no look."""
    assert _look(lambda t: _place(18, moved_mm=2), before=lambda i: _place(18)) == NONE


def test_one_late_picture_does_not_count_for_the_whole_gap() -> None:
    watch = GazeWatch(PX)
    for i in range(15):
        watch.before(i * 33_000_000, _place())
    for ms in (0, 100, round(1000 * WATCH_S) - 100, round(1000 * WATCH_S)):
        watch.add(500_000_000 + ms * 1_000_000, _place(30))
    assert watch.done and watch.result() == BLIND


@pytest.mark.parametrize("hold", [0.5, 1.5, 3.0, math.nan])
def test_a_hold_time_that_is_too_short_or_too_long_is_refused(hold: float) -> None:
    with pytest.raises(ValueError, match="hold_s"):
        GazeWatch(PX, hold)


def test_the_size_of_the_ellipse_does_not_depend_on_how_it_is_written() -> None:
    for place, wide, high in (
        (PupilPlace(0, 0, 60.0, 50.0, 0.0), 60.0, 50.0),
        (PupilPlace(0, 0, 60.0, 50.0, 90.0), 50.0, 60.0),
        (PupilPlace(0, 0, 60.0, 50.0, 180.0), 60.0, 50.0),
    ):
        assert (place.width, place.height) == pytest.approx((wide, high))
    slanted = PupilPlace(0, 0, 60.0, 50.0, 45.0)
    assert slanted.width == pytest.approx(slanted.height)
    assert set(EYES) < set(WORDS)
