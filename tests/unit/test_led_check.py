"""The test of the flash LED (P2-T5), with a drawn LED and a fake pin. Evidence: synthetic."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import led_check as tool  # noqa: E402

from iriskey.core.frame import Frame  # noqa: E402
from iriskey.gpio import fake, lgpio_backend  # noqa: E402

PERIOD_NS = 16_666_667


class Rig:
    """A camera at 60 pictures/s that sees an LED. The light shows ``late_ms`` after the write."""

    def __init__(self, late_ms: float = 12.0, levels: int = 120, stuck: bool = False) -> None:
        self.now = 5_000_000_000
        self._late, self._levels, self._stuck = int(late_ms * 1e6), levels, stuck
        self.flashes: list[tuple[int, float]] = []
        self._i = 0
        self._noise = np.random.default_rng(0)

    def flash(self, seconds: float) -> int:
        onset = self.now + 3_000_000  # between two pictures
        self.flashes.append((onset, seconds))
        return onset

    def read(self) -> Frame:
        self.now += PERIOD_NS
        self._i += 1
        img = self._noise.normal(60, 2, (216, 384))
        for onset, seconds in self.flashes:
            end = onset + int(seconds * 1e9)
            if onset + self._late <= self.now and (self._stuck or self.now < end + self._late):
                img[80:112, 200:232] += self._levels
        return Frame(self._i, self.now, np.clip(img, 0, 255).astype(np.uint8), {})


def test_the_delay_of_the_light_is_measured() -> None:
    rig = Rig(late_ms=30.0)
    times, rise, period = tool.measure(rig.read, rig.flash, count=12)
    numbers, good = tool.report(times, rise, period)
    assert good and numbers["seen"] == numbers["ended"] == 12
    assert numbers["brighter_levels"] == pytest.approx(120, abs=15)
    assert numbers["ms_between_pictures"] == pytest.approx(16.67, abs=0.01)
    bright, dark = numbers["bright_after_ms"], numbers["dark_after_ms"]
    assert 30 <= bright["min"] and bright["max"] <= 30 + 17  # type: ignore[index]
    assert 130 <= dark["min"] and dark["max"] <= 130 + 17  # type: ignore[index]
    onsets = [onset for onset, _ in rig.flashes]
    assert min(b - a for a, b in zip(onsets, onsets[1:], strict=False)) >= 0.4e9  # below 3 Hz


def test_an_led_that_is_not_there_or_stays_on_is_told() -> None:
    with pytest.raises(tool.LedError, match="no light"):
        rig = Rig(levels=5)
        tool.measure(rig.read, rig.flash, count=3)
    rig = Rig(stuck=True)
    times, rise, period = tool.measure(rig.read, rig.flash, count=3)
    numbers, good = tool.report(times, rise, period)
    assert not good and numbers["ended"] == 0


@pytest.mark.parametrize("seen_right", [True, False])
def test_the_person_does_not_know_how_many_flashes_there_are(seen_right: bool) -> None:
    done: list[float] = []

    def flash(seconds: float) -> int:
        done.append(seconds)
        return 0

    counts = set()
    for _ in range(40):
        done.clear()
        answer = lambda _q: str(len(done) + (not seen_right))  # noqa: E731
        assert tool.look(flash, answer, lambda _s: None) is seen_right
        counts.add(len(done))
    assert counts == {3, 4, 5, 6}


class _Terminal:
    def __init__(self, person: bool) -> None:
        self._person = person

    def isatty(self) -> bool:
        return self._person


def test_the_pin_is_not_touched_before_a_person_typed_the_words(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pins: list[fake.FakeGpio] = []
    monkeypatch.setattr(
        lgpio_backend, "LgpioBackend", lambda: pins.append(fake.FakeGpio()) or pins[-1]
    )
    monkeypatch.setattr(tool.time, "sleep", lambda _s: None)
    monkeypatch.setattr(sys, "stdin", _Terminal(False))
    assert tool.main(["look"], ask=lambda _q: tool.PHRASE) == tool.EXIT_USAGE
    monkeypatch.setattr(sys, "stdin", _Terminal(True))
    for words in ("", "yes", "wiring checked"):
        assert tool.main(["look"], ask=lambda _q, w=words: w) == tool.EXIT_USAGE
    assert not pins and "5 V" in capsys.readouterr().out


def test_look_switches_the_led_off_in_the_end(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = fake.FakeGpio()
    monkeypatch.setattr(lgpio_backend, "LgpioBackend", lambda: pin)
    monkeypatch.setattr(sys, "stdin", _Terminal(True))
    monkeypatch.setattr(tool, "LOOK_FLASH_S", 0.03)
    monkeypatch.setattr(tool, "LOOK_PAUSE_S", 0.45)

    def ask(question: str) -> str:
        on = [level for number, level, _ in pin.log if number == 27 and level]
        return tool.PHRASE if "Type" in question else str(len(on))

    assert tool.main(["look"], ask=ask) == tool.EXIT_OK
    assert pin.levels[27] is False and not pin.claimed
    assert {number for number, _, _ in pin.log} == {27}
