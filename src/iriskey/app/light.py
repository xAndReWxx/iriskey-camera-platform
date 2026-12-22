"""The light of one attempt or recording (S15-P5, S15-P6, A38).

``RoomLight``: nothing to switch, always on, no limits. This is what ``enrol`` and ``verify``
use while infrared is off in the config.

``InfraredLight``: pulses through the interlock (``safety.ir``) that also count for the day
(``app.day_light``). It never asks for more than the limits allow, and it is not trusted to: the
interlock checks every pulse again and ends it by itself.

``open_infrared`` is the only way to it. Everything that forbids infrared is checked by
``check_infrared`` **before the camera opens**, first of all the approval of the safety document:

    document not approved → config says no → hardware not marked ready → phrase not typed

Whoever holds a light must call ``beat`` for every frame: without it the interlock switches off
after half a second.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol

from iriskey.app.config import CHECKOUT
from iriskey.app.day_light import FILE_NAME as DAY_FILE
from iriskey.app.day_light import DayLight
from iriskey.gpio.port import OutputBackend
from iriskey.safety.ir import (
    ARM_PHRASE,
    IrConfig,
    IrInterlock,
    IrSafetyError,
    build_ir_interlock,
    check_exposure_doc,
)

REFUSED = (
    "No infrared light. You and your supervisor must approve docs/safety/ir-exposure.md first, "
    "also for a few seconds"
)


class LightError(RuntimeError):
    """The light was not switched on."""


class Light(Protocol):
    timed: bool  # False: always on, nothing to plan

    def left_s(self) -> float:
        """Light that is still allowed now, over all limits."""

    def wait_s(self, seconds: float) -> float:
        """How long until a pulse of this length is allowed; ``inf`` = not today."""

    def pulse(self, seconds: float) -> int:
        """Switch on for at most ``seconds``. Returns when it went on (ns, the clock of the
        frames)."""

    def lasting_s(self) -> float:
        """How long the running pulse still lasts; 0 = dark."""

    def beat(self) -> None: ...

    def off(self) -> None: ...


class RoomLight:
    timed = False

    def left_s(self) -> float:
        return math.inf

    def wait_s(self, seconds: float) -> float:
        return 0.0

    def pulse(self, seconds: float) -> int:
        return 0

    def lasting_s(self) -> float:
        return math.inf

    def beat(self) -> None:
        pass

    def off(self) -> None:
        pass


class InfraredLight:
    timed = True

    def __init__(self, interlock: IrInterlock, day: DayLight) -> None:
        self._interlock = interlock
        self._day = day
        self._before: float | None = None  # on-time before the pulse that is not counted yet

    def left_s(self) -> float:
        return min(self._interlock.left_s(), self._day.left_s())

    def wait_s(self, seconds: float) -> float:
        return math.inf if self._day.left_s() < seconds else self._interlock.wait_s(seconds)

    def pulse(self, seconds: float) -> int:
        self._count()
        if self._day.left_s() < seconds:
            raise LightError("the light of this day is used up")
        self._before = self._interlock.session_s
        self._day.start(seconds)
        try:
            end = self._interlock.pulse(seconds)
        except IrSafetyError as exc:
            self._before = None  # it stays counted in full: after an error it may have been on
            raise LightError(str(exc)) from None
        return int((end - seconds) * 1e9)

    def lasting_s(self) -> float:
        return self._interlock.remaining_s()

    def beat(self) -> None:
        self._interlock.heartbeat()

    def off(self) -> None:
        self._interlock.off()
        self._count()

    def close(self) -> None:
        self._interlock.close()
        self._count()

    def _count(self) -> None:
        """Write the real length of the last pulse, once it is over."""
        if self._before is not None and not self._interlock.is_on:
            seconds, self._before = self._interlock.session_s - self._before, None
            self._day.finish(seconds)


def check_infrared(config: IrConfig) -> None:
    """Raises ``LightError`` unless infrared is allowed at all. Switches nothing."""
    try:
        check_exposure_doc(config, CHECKOUT)
    except IrSafetyError as exc:
        raise LightError(f"{REFUSED} ({exc}).") from None
    if not config.enabled or not config.hardware_ready:
        raise LightError("infrared is off in the config (ir.enabled, ir.hardware_ready)")


def ask_phrase() -> str:
    """The safety phrase, typed by a person in this run. Another program (a pipe, a service)
    cannot give it: without a keyboard the answer is always empty."""
    if sys.stdin is None or not sys.stdin.isatty():
        return ""
    sys.stderr.write(
        "Infrared light is on in the config. Look around: nobody without the approval may be "
        f"in front of the camera.\nType this line to go on:\n{ARM_PHRASE}\n> "
    )
    sys.stderr.flush()
    return sys.stdin.readline().strip()


def open_infrared(
    config: IrConfig,
    backend: OutputBackend,
    phrase: str,
    day: DayLight,
    on_event: Callable[[str, Mapping[str, object]], None] | None = None,
) -> InfraredLight:
    """``phrase``: what the person at the keyboard typed in this run (``safety.ir``), never a
    value from a file."""
    check_infrared(config)
    interlock: IrInterlock | None = None
    try:
        interlock = build_ir_interlock(config, backend, CHECKOUT, on_event=on_event)
        interlock.arm(phrase)
    except IrSafetyError as exc:
        if interlock is not None:
            interlock.close()
        raise LightError(str(exc)) from None
    return InfraredLight(interlock, day)


def day_light(state_dir: Path) -> DayLight:
    return DayLight(state_dir / DAY_FILE)
