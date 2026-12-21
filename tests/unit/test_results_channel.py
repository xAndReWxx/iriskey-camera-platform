"""A16 results channel (Sprint 11 architecture review). Evidence: synthetic."""

from __future__ import annotations

import numpy as np
import pytest

from iriskey.core.results import ResultsChannel, ResultsError


def test_fifo_keeps_order_counts_and_drops_new_when_full() -> None:
    ch = ResultsChannel()
    ch.lane("pupil_sample", "fifo", maxsize=3)
    for i in range(5):
        ch.put("pupil_sample", (i, 1000 + i, 4.5, False))
    s = ch.stats("pupil_sample")
    assert (s.offered, s.dropped, s.depth) == (5, 2, 3)
    assert [x[0] for x in ch.drain("pupil_sample")] == [0, 1, 2]
    assert ch.stats("pupil_sample").taken == 3


def test_latest_keeps_only_the_newest() -> None:
    ch = ResultsChannel()
    ch.lane("view", "latest")
    for i in range(4):
        ch.put("view", (i,))
    assert ch.drain("view") == [(3,)] and ch.stats("view").dropped == 3


@pytest.mark.parametrize(
    "item",
    [
        (np.zeros((2, 2)),),  # pixels can never go in
        (b"bytes",),
        ([1, 2],),
        (float("nan"),),
        (2**70,),
        ("x" * 100,),
        (),
        tuple(range(9)),
        [1, 2],
    ],
)
def test_only_small_scalar_tuples_are_accepted(item: object) -> None:
    ch = ResultsChannel()
    ch.lane("a")
    with pytest.raises(ResultsError):
        ch.put("a", item)  # type: ignore[arg-type]


def test_lanes_are_checked() -> None:
    ch = ResultsChannel()
    ch.lane("a")
    with pytest.raises(ResultsError):
        ch.lane("a")
    with pytest.raises(ResultsError):
        ch.lane("bad name")
    with pytest.raises(ResultsError):
        ch.lane("b", "lifo")  # type: ignore[arg-type]
    with pytest.raises(ResultsError):
        ch.put("missing", (1,))
