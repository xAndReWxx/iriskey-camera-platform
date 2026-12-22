"""Sprint 14: the limit on verification tries. Evidence: synthetic."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from iriskey.app.tries import TryLimit


class Clock:
    now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _limit(tmp_path: Path, clock: Clock) -> TryLimit:
    return TryLimit(tmp_path / "tries.json", 3, 600.0, clock)


def test_the_limit_blocks_until_the_oldest_try_is_over(tmp_path: Path, clock: Clock) -> None:
    limit = _limit(tmp_path, clock)
    for _ in range(3):
        assert limit.blocked_s() == 0.0
        limit.start()
        clock.now += 10
    assert limit.blocked_s() == pytest.approx(570.0)
    clock.now += 571
    assert limit.blocked_s() == 0.0


def test_the_count_survives_a_restart(tmp_path: Path, clock: Clock) -> None:
    for _ in range(3):
        _limit(tmp_path, clock).start()  # a new object each time = a new process
    assert _limit(tmp_path, clock).blocked_s() == pytest.approx(600.0)


def test_a_match_clears_the_count(tmp_path: Path, clock: Clock) -> None:
    limit = _limit(tmp_path, clock)
    for _ in range(3):
        limit.start()
    limit.clear()
    assert limit.blocked_s() == 0.0


def test_a_clock_that_goes_back_never_blocks_longer_than_the_window(
    tmp_path: Path, clock: Clock
) -> None:
    limit = _limit(tmp_path, clock)
    for _ in range(3):
        limit.start()
    clock.now -= 50_000  # the Pi started without a network: an old time
    assert limit.blocked_s() == pytest.approx(600.0)
    clock.now += 601
    assert limit.blocked_s() == 0.0


@pytest.mark.parametrize("junk", [b"", b"{}", b"[1, null]", b"[NaN]", b"\xff", b'["a"]'])
def test_a_damaged_file_counts_as_all_tries_used(tmp_path: Path, clock: Clock, junk: bytes) -> None:
    (tmp_path / "tries.json").write_bytes(junk)
    limit = _limit(tmp_path, clock)
    assert limit.blocked_s() == pytest.approx(600.0)
    clock.now += 601  # ... once, not for ever
    assert limit.blocked_s() == 0.0


def test_the_file_is_private_and_holds_only_times(tmp_path: Path, clock: Clock) -> None:
    _limit(tmp_path, clock).start()
    path = tmp_path / "tries.json"
    assert json.loads(path.read_bytes()) == [clock.now]
    assert [p.name for p in tmp_path.iterdir()] == ["tries.json"]  # no leftover
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("args", [(0, 60.0), (True, 60.0), (3, 0.0), (3, float("inf"))])
def test_bad_limits_are_refused(tmp_path: Path, args: tuple[int, float]) -> None:
    with pytest.raises(ValueError, match="must be"):
        TryLimit(tmp_path / "t", *args)
