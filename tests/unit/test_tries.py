"""Sprint 14: the limit on verification tries. Evidence: synthetic."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from iriskey.app.tries import TryLimit


class Clock:
    """Seconds since the computer started, and the name of this start."""

    now = 50_000.0
    boot = "first"

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _limit(tmp_path: Path, clock: Clock) -> TryLimit:
    return TryLimit(tmp_path / "tries.json", 3, 600.0, clock, lambda: clock.boot)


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


def test_a_match_takes_back_only_its_own_try(tmp_path: Path, clock: Clock) -> None:
    """Else an enrolled person could give an attacker new tries again and again."""
    limit = _limit(tmp_path, clock)
    limit.start()
    limit.start()  # two tries of somebody else
    for _ in range(4):  # then matches
        assert limit.blocked_s() == 0.0
        limit.start()
        limit.forgive()
    limit.start()
    assert limit.blocked_s() > 0


def test_a_restart_never_gives_new_tries(tmp_path: Path, clock: Clock) -> None:
    for _ in range(3):
        _limit(tmp_path, clock).start()
    clock.now, clock.boot = 30.0, "second"  # 30 s after a restart
    assert _limit(tmp_path, clock).blocked_s() == pytest.approx(570.0)
    clock.now = 601.0
    assert _limit(tmp_path, clock).blocked_s() == 0.0


def test_a_restart_without_a_name_never_gives_new_tries(tmp_path: Path, clock: Clock) -> None:
    clock.boot = ""  # not Linux
    for _ in range(3):
        _limit(tmp_path, clock).start()
    clock.now = 30.0
    assert _limit(tmp_path, clock).blocked_s() == pytest.approx(600.0)
    clock.now = 631.0
    assert _limit(tmp_path, clock).blocked_s() == 0.0


def test_the_clock_of_the_computer_does_not_matter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-085: the clock of the Pi may jump by hours when the network comes back."""
    import time

    for _ in range(3):
        TryLimit(tmp_path / "tries.json", 3, 600.0).start()
    monkeypatch.setattr(time, "time", lambda: 4_000_000_000.0)
    assert TryLimit(tmp_path / "tries.json", 3, 600.0).blocked_s() > 0


@pytest.mark.parametrize(
    "junk",
    [b"", b"{}", b"[1]", b'{"boot": "first", "times": [NaN]}', b"\xff", b'{"boot": 1, "times": 2}'],
)
def test_a_damaged_file_counts_as_all_tries_used(tmp_path: Path, clock: Clock, junk: bytes) -> None:
    (tmp_path / "tries.json").write_bytes(junk)
    limit = _limit(tmp_path, clock)
    assert limit.blocked_s() == pytest.approx(600.0)
    clock.now += 601  # ... once, not for ever
    assert limit.blocked_s() == 0.0


def test_the_file_is_private_and_holds_only_times(tmp_path: Path, clock: Clock) -> None:
    _limit(tmp_path, clock).start()
    path = tmp_path / "tries.json"
    assert json.loads(path.read_bytes()) == {"boot": "first", "times": [clock.now]}
    assert [p.name for p in tmp_path.iterdir()] == ["tries.json"]  # no leftover
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("args", [(0, 60.0), (True, 60.0), (3, 0.0), (3, float("inf"))])
def test_bad_limits_are_refused(tmp_path: Path, args: tuple[int, float]) -> None:
    with pytest.raises(ValueError, match="must be"):
        TryLimit(tmp_path / "t", *args)
