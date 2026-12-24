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

QUESTION = (  # the command line asks it (``cli.ask_phrase``)
    "Infrared light is on in the config. Look around: nobody without the approval may be in "
    f"front of the camera.\nType this line to go on:\n{ARM_PHRASE}\n> "
)


class LightError(RuntimeError):
    """The light was not switched on."""


class LightFault(RuntimeError):
    """The lamp pin did not obey: the light may still be on. Not a ``LightError``, so nobody
    takes it for "no light": it ends the program (exit code 1), which frees the pin."""


FAULT_WORDS = (
    "WARNING! The infrared light may still be ON. Move your face away now and pull the plug of the "
    "lamp."
)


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
        # The pulse that is not counted yet: name in the day file, on-time before it, length.
        self._open: tuple[float, float, float] | None = None

    def left_s(self) -> float:
        return min(self._interlock.left_s(), self._day.left_s())

    def wait_s(self, seconds: float) -> float:
        self._check()
        return math.inf if self._day.left_s() < seconds else self._interlock.wait_s(seconds)

    def pulse(self, seconds: float) -> int:
        self._count()
        if self._day.left_s() < seconds:
            raise LightError("the light of this day is used up")
        before = self._interlock.session_s
        started = self._day.start(seconds)  # a stop in here leaves it counted in full
        self._open = started, before, float(seconds)
        try:
            end = self._interlock.pulse(seconds)
        except IrSafetyError as exc:
            self._check()
            self._open = None  # refused, stays counted in full
            raise LightError(str(exc)) from None
        return int((end - seconds) * 1e9)

    def lasting_s(self) -> float:
        return self._interlock.remaining_s()

    def beat(self) -> None:
        self._check()
        self._interlock.heartbeat()

    def off(self) -> None:
        self._interlock.off()
        self._check()
        self._count()

    def close(self) -> None:
        """Never raises for a fault: the program is ending because of it already."""
        self._interlock.close()
        self._count()

    def _check(self) -> None:
        if self._interlock.fault is not None:
            raise LightFault(f"the infrared lamp did not obey ({self._interlock.fault})")

    def _count(self) -> None:
        """Write the real length of the last pulse, once it is over. After a fault never less
        than planned, and the whole day if nobody knows whether the lamp went off."""
        if self._open is None or self._interlock.is_on:
            return
        started, before, planned = self._open
        self._open = None
        seconds = self._interlock.session_s - before
        if self._interlock.fault is not None:
            sure = self._interlock.off_confirmed
            seconds = max(planned, seconds) if sure else self._day.limit_s
        self._day.finish(started, seconds)


def check_infrared(config: IrConfig) -> None:
    """Raises ``LightError`` unless infrared is allowed at all. Switches nothing."""
    try:
        check_exposure_doc(config, CHECKOUT)
    except IrSafetyError as exc:
        raise LightError(f"{REFUSED} ({exc}).") from None
    if not config.enabled or not config.hardware_ready:
        raise LightError("infrared is off in the config (ir.enabled, ir.hardware_ready)")


def open_infrared(
    config: IrConfig,
    backend: OutputBackend,
    phrase: str,
    day: DayLight,
    on_event: Callable[[str, Mapping[str, object]], None] | None = None,
    on_fault: Callable[[], None] | None = None,
) -> InfraredLight:
    """``phrase``: what the person at the keyboard typed in this run (``safety.ir``), never a
    value from a file. ``on_fault``: called at once, from another thread, when the pin does not
    obey; tell the person (``FAULT_WORDS``)."""
    check_infrared(config)
    interlock: IrInterlock | None = None
    try:
        interlock = build_ir_interlock(
            config, backend, CHECKOUT, on_event=on_event, on_fault=on_fault
        )
        interlock.arm(phrase)
    except IrSafetyError as exc:
        if interlock is not None:
            interlock.close()
        raise LightError(str(exc)) from None
    return InfraredLight(interlock, day)


def day_light(state_dir: Path) -> DayLight:
    return DayLight(state_dir / DAY_FILE)
