"""S15-T3, S15-T4: two eyes as two entries, from distances only. Evidence: synthetic."""

from __future__ import annotations

import math

import numpy as np
import pytest

from iriskey.bench.two_eyes import (
    LEFT,
    NONE,
    RIGHT,
    UNCLEAR,
    Take,
    evaluate,
    spread,
    which_eye,
)

LIMIT, MARGIN = 0.32, 0.05


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (0.20, 0.47, LEFT),
        (0.47, 0.20, RIGHT),
        (0.32, 0.47, LEFT),  # the limit itself is inside, like Gallery.verify
        (0.33, 0.47, NONE),
        (0.20, 0.31, UNCLEAR),  # both inside: never a guess
        (0.31, 0.34, UNCLEAR),  # one inside, but the other is nearly as close
        (0.20, math.inf, UNCLEAR),  # the other entry could not be compared
        (math.nan, 0.47, UNCLEAR),
        (math.inf, math.inf, UNCLEAR),
    ],
)
def test_the_answer_is_never_a_guess(left: float, right: float, expected: str) -> None:
    assert which_eye(left, right, LIMIT, MARGIN) == expected


def _world(per_recording: int = 3, same: float = 0.2, other: float = 0.47):  # type: ignore[no-untyped-def]
    """Two eyes in 4 recordings, and 2 recordings of one eye that nobody noted (it is the left)."""
    takes = [Take(r, eye) for r in range(4) for eye in (LEFT, RIGHT) for _ in range(per_recording)]
    takes += [Take(r) for r in (4, 5) for _ in range(per_recording)]
    who = [t.eye or LEFT for t in takes]
    d = np.array([[same if a == b else other for b in who] for a in who])
    np.fill_diagonal(d, 0.0)
    return takes, d


def test_clear_eyes_are_always_right_and_the_bound_says_how_little_that_proves() -> None:
    takes, d = _world()
    out = evaluate(takes, d, limit=LIMIT, margin=MARGIN)
    assert out is not None
    for eye in (LEFT, RIGHT):
        part = out[eye]
        assert (part["takes"], part["recordings"], part["accepted"]) == (12, 4, 1.0)
        wrong = part["wrong_eye"]
        assert part["refused"] == wrong  # nothing went wrong, and the bounds are the same
        assert (wrong["takes"], wrong["recordings"]) == (0, 0)
        assert wrong["upper95_if_takes_were_independent"] == pytest.approx(0.2209, abs=1e-3)
        assert wrong["upper95_by_recording"] == pytest.approx(0.5271, abs=1e-3)  # 1 - 0.05^(1/4)
    assert out["eye_not_noted"]["answers"] == {LEFT: 1.0, RIGHT: 0.0, NONE: 0.0, UNCLEAR: 0.0}
    assert "wrong_eye" not in out["eye_not_noted"]  # nobody knows what is wrong there


def test_one_bad_take_counts_even_if_it_is_wrong_in_few_draws() -> None:
    takes, d = _world()
    bad = 0  # a left take of recording 0 that looks like ONE right take of recording 1
    twin = next(n for n, t in enumerate(takes) if t.recording == 1 and t.eye == RIGHT)
    lefts = [n for n, t in enumerate(takes) if t.eye == LEFT and n != bad]
    d[bad, lefts] = d[lefts, bad] = 0.40
    d[bad, twin] = d[twin, bad] = 0.25
    out = evaluate(takes, d, limit=LIMIT, margin=MARGIN)
    assert out is not None
    wrong = out[LEFT]["wrong_eye"]
    assert (wrong["takes"], wrong["recordings"]) == (1, 1)
    assert 0 < out[LEFT]["answers"][RIGHT] < 0.05
    assert out[RIGHT]["wrong_eye"]["takes"] == 0
    refused = out[LEFT]["refused"]  # the bad take, and the others when the bad one is stored
    assert (refused["takes"], refused["recordings"]) == (10, 4)
    assert refused["upper95_by_recording"] == 1.0


def test_takes_of_the_same_recording_are_never_compared() -> None:
    takes, d = _world(same=0.45)  # nothing agrees over recordings ...
    for i, a in enumerate(takes):
        for j, b in enumerate(takes):
            if a.recording == b.recording and a.eye == b.eye:
                d[i, j] = 0.05  # ... only inside one, where it proves nothing
    out = evaluate(takes, d, limit=LIMIT, margin=MARGIN)
    assert out is not None
    assert out[LEFT]["accepted"] == out[RIGHT]["accepted"] == 0.0
    assert out[LEFT]["answers"][NONE] == 1.0
    assert spread(takes, d)[LEFT]["min"] == 0.45


def test_more_stored_codes_need_more_recordings() -> None:
    takes, d = _world()
    three = evaluate(takes, d, limit=LIMIT, margin=MARGIN, stored=3)
    assert three is not None
    assert three["stored_per_eye"] == 3
    assert evaluate(takes, d, limit=LIMIT, margin=MARGIN, stored=5) is None
    one_eye = [Take(t.recording, LEFT) for t in takes]
    assert evaluate(one_eye, d, limit=LIMIT, margin=MARGIN) is None


def test_a_take_that_cannot_be_compared_is_unclear_not_wrong() -> None:
    takes, d = _world()
    d[0, 1:] = d[1:, 0] = math.nan
    out = evaluate(takes, d, limit=LIMIT, margin=MARGIN)
    assert out is not None
    assert out[LEFT]["wrong_eye"]["takes"] == 0
    assert out[LEFT]["answers"][UNCLEAR] > 0


def test_the_same_seed_gives_the_same_numbers_and_spread_leaves_out_unknown_eyes() -> None:
    takes, d = _world()
    a = evaluate(takes, d, limit=LIMIT, margin=MARGIN, seed=3)
    assert a == evaluate(takes, d, limit=LIMIT, margin=MARGIN, seed=3)
    s = spread(takes, d)
    assert s["left_against_right"]["pairs"] == 12 * 12
    assert s[LEFT]["pairs"] == 12 * 11 // 2 - 4 * 3  # without the pairs inside a recording


def test_bad_input_is_refused() -> None:
    takes, d = _world()
    with pytest.raises(ValueError, match="every two takes"):
        spread(takes, d[:3])
    lopsided = d.copy()
    lopsided[0, 1] = 0.4
    with pytest.raises(ValueError, match="b to a"):
        evaluate(takes, lopsided, limit=LIMIT, margin=MARGIN)
    with pytest.raises(ValueError, match="at least 1"):
        evaluate(takes, d, limit=LIMIT, margin=MARGIN, stored=0)
    with pytest.raises(ValueError, match="eye must be"):
        Take(0, "right")
