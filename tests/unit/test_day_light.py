"""S15-P5/P6: the light of a day, counted for both eyes together. Evidence: synthetic."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from iriskey.app.day_light import DAY_LIMIT_S, DAY_S, MAX_BYTES, DayLight


class Clock:
    now = 5_000.0  # since the start of the computer
    wall = 1_800_000_000.0
    is_set = True
    boot = "first"

    def later(self, seconds: float) -> None:
        self.now += seconds
        self.wall += seconds

    def restart(self, off_s: float, *, boot: str = "second", is_set: bool = True) -> None:
        self.wall += off_s
        self.now, self.boot, self.is_set = 20.0, boot, is_set


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _day(tmp_path: Path, c: Clock, **kw: float) -> DayLight:
    return DayLight(
        tmp_path / "day.json",
        clock=lambda: c.now,
        wall=lambda: c.wall,
        time_is_set=lambda: c.is_set,
        boot=lambda: c.boot,
        **kw,
    )


def test_five_minutes_a_day_and_never_more(tmp_path: Path, clock: Clock) -> None:
    day = _day(tmp_path, clock)
    assert (DAY_LIMIT_S, day.left_s()) == (300.0, 300.0)
    for _ in range(75):
        day.start(4.0)
        clock.later(20)
    assert day.used_s() == 300.0 and day.left_s() == 0.0
    with pytest.raises(ValueError, match="light of a day"):
        _day(tmp_path, clock, limit_s=301.0)
    assert _day(tmp_path, clock, limit_s=200.0).left_s() == 0.0  # stricter is possible


def test_light_counts_before_it_goes_on_and_then_with_its_real_length(
    tmp_path: Path, clock: Clock
) -> None:
    day = _day(tmp_path, clock)
    first = day.start(4.0)
    assert _day(tmp_path, clock).used_s() == 4.0  # a killed program hides nothing
    day.finish(first, 1.25)
    assert day.used_s() == 1.25
    clock.later(2)
    day.finish(day.start(4.0), 0.01)
    assert day.used_s() == 1.75  # a very short pulse counts as half a second


def test_light_is_forgotten_after_24_hours(tmp_path: Path, clock: Clock) -> None:
    day = _day(tmp_path, clock)
    day.start(100.0)
    clock.later(DAY_S - 1)
    assert day.used_s() == 100.0
    clock.later(2)
    assert day.used_s() == 0.0


def test_over_a_restart_only_a_sure_clock_counts(tmp_path: Path, clock: Clock) -> None:
    _day(tmp_path, clock).start(100.0)
    clock.restart(off_s=10 * 3600)
    assert _day(tmp_path, clock).used_s() == 100.0
    clock.later(15 * 3600)
    assert _day(tmp_path, clock).used_s() == 0.0  # 25 hours, and the clock is right


@pytest.mark.parametrize("before", [True, False])
def test_a_clock_that_jumps_never_gives_new_light(
    tmp_path: Path, clock: Clock, before: bool
) -> None:
    clock.is_set = before
    _day(tmp_path, clock).start(100.0)
    clock.restart(off_s=400 * DAY_S, is_set=not before)  # one of the two times is not sure
    assert _day(tmp_path, clock).used_s() == 100.0
    clock.later(DAY_S)
    assert _day(tmp_path, clock).used_s() == 0.0  # a whole day after the restart


def test_a_clock_that_goes_back_never_gives_new_light(tmp_path: Path, clock: Clock) -> None:
    _day(tmp_path, clock).start(100.0)
    clock.restart(off_s=-90 * DAY_S)
    assert _day(tmp_path, clock).used_s() == 100.0
    clock.boot = ""  # a computer without a name for its start
    clock.now = 10.0
    assert _day(tmp_path, clock).used_s() == 100.0


@pytest.mark.parametrize(
    "junk",
    [
        b"",
        b"null",
        b"{}",
        b"[1]",
        b'[{"seconds": 1}]',
        b"\xff\xfe",
        b"[" * 5000,
        b'[{"boot": "first", "since_boot": 1, "wall": 1, "sure": true, "seconds": NaN}]',
        b'[{"boot": "first", "since_boot": 1, "wall": 1, "sure": true, "seconds": -50}]',
        b'[{"boot": "first", "since_boot": true, "wall": 1, "sure": 1, "seconds": 1}]',
        b" " * (MAX_BYTES + 1),
    ],
)
def test_a_damaged_file_counts_as_all_light_used(tmp_path: Path, clock: Clock, junk: bytes) -> None:
    (tmp_path / "day.json").write_bytes(junk)
    assert _day(tmp_path, clock).left_s() == 0.0
    clock.later(DAY_S + 1)  # ... once, not for ever
    assert _day(tmp_path, clock).left_s() == 300.0


def test_the_file_is_private_and_names_nobody(tmp_path: Path, clock: Clock) -> None:
    _day(tmp_path, clock).start(4.0)
    path = tmp_path / "day.json"
    (entry,) = json.loads(path.read_bytes())
    assert set(entry) == {"boot", "since_boot", "wall", "sure", "seconds"}
    assert [p.name for p in tmp_path.iterdir()] == ["day.json"]
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("seconds", [0, -1, float("nan"), float("inf")])
def test_impossible_pulses_are_refused(tmp_path: Path, clock: Clock, seconds: float) -> None:
    with pytest.raises(ValueError, match="longer"):
        _day(tmp_path, clock).start(seconds)


def test_the_end_of_one_pulse_never_changes_another(tmp_path: Path, clock: Clock) -> None:
    """ISSUE-092: a stop while a new pulse was being written made the one before it shorter."""
    day = _day(tmp_path, clock)
    first = day.start(4.0)
    clock.later(10)
    day.finish(first + 1.0, 0.0)  # an entry that was never written
    assert day.used_s() == 4.0
    clock.boot = "second"
    day = _day(tmp_path, clock)
    day.finish(first, 0.0)  # the same number after a restart is another pulse
    assert day.used_s() == 4.0
