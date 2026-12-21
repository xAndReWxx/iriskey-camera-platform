"""GPIO output port (Sprint 8, P2 gate "GPIO pin allow-list").

``GpioOutput`` drives one output pin through an ``OutputBackend``. Every output has a
**role**, and each role has its own pin set (A22): ``IR_ENABLE_PINS`` = {17} (IR driver
enable, only through ``safety.ir``), ``STIMULUS_PINS`` = {27} (visible indicator / PLR
LED, Sprint 11). A pin outside the role's set is refused before the backend is touched,
and a pin can be claimed only once in the process. The pin is claimed **low** (off);
``close()`` drives it low and releases it (the release runs even if the write fails).

Both pins have a pull-down at reset on the Pi 4 (BCM 0-8 are pulled up), so they read
low while the Pi boots. **But after the process dies the line keeps its last level**
on this Pi (``pinctrl_bcm2835.persist_gpio_outputs = Y``, checked 2026-12-21,
ISSUE-059): a pull-down cannot switch IR off after a kill during a pulse. The IR driver
must therefore switch off by itself when the pin stops toggling or stays high too long
(a hardware time limit, ``docs/safety/ir-exposure.md`` section 4).
"""

from __future__ import annotations

import threading
from typing import Protocol

IR_ENABLE_PINS: frozenset[int] = frozenset({17})
STIMULUS_PINS: frozenset[int] = frozenset({27})
ALLOWED_OUTPUT_PINS: frozenset[int] = IR_ENABLE_PINS | STIMULUS_PINS  # every role

_CLAIMED: set[int] = set()  # pins claimed by any GpioOutput in this process
_CLAIMED_LOCK = threading.Lock()


class GpioError(RuntimeError):
    """A GPIO backend failed (claim, write or release)."""


class PinNotAllowedError(GpioError, ValueError):
    """The pin is not in the allow-list."""


class OutputBackend(Protocol):
    """What a GPIO library must offer. Levels: True = high (on), False = low (off)."""

    def claim_output(self, pin: int, level: bool) -> None: ...

    def write(self, pin: int, level: bool) -> None: ...

    def release(self, pin: int) -> None: ...


def check_pin(pin: object, allowed: frozenset[int] = ALLOWED_OUTPUT_PINS) -> int:
    if isinstance(pin, bool) or not isinstance(pin, int) or pin not in allowed:
        raise PinNotAllowedError(f"GPIO pin {pin!r} is not allowed (allowed: {sorted(allowed)})")
    return pin


class GpioOutput:
    """One output pin of one role, claimed low. Thread-safe; ``close()`` is idempotent.
    ``allowed`` is the role's pin set (no default: every caller names its role)."""

    def __init__(self, backend: OutputBackend, pin: int, allowed: frozenset[int]) -> None:
        if not isinstance(allowed, frozenset) or not allowed <= ALLOWED_OUTPUT_PINS:
            raise PinNotAllowedError("allowed must be a role's pin set")
        self.pin = check_pin(pin, allowed)
        self._backend = backend
        self._lock = threading.Lock()
        self._level = False
        self._closed = False
        with _CLAIMED_LOCK:
            if self.pin in _CLAIMED:
                raise GpioError(f"GPIO {self.pin} is already claimed in this process")
            _CLAIMED.add(self.pin)
        try:
            backend.claim_output(self.pin, False)
        except Exception as exc:
            with _CLAIMED_LOCK:
                _CLAIMED.discard(self.pin)
            raise GpioError(f"claiming GPIO {self.pin} failed: {exc}") from exc

    @property
    def level(self) -> bool:
        return self._level

    @property
    def closed(self) -> bool:
        return self._closed

    def set(self, level: bool) -> None:
        if not isinstance(level, bool):
            raise TypeError("level must be a bool")
        with self._lock:
            if self._closed:
                raise GpioError(f"GPIO {self.pin} is closed")
            try:
                self._backend.write(self.pin, level)
            except Exception as exc:
                raise GpioError(f"writing GPIO {self.pin} failed: {exc}") from exc
            self._level = level

    def on(self) -> None:
        self.set(True)

    def off(self) -> None:
        self.set(False)

    def close(self) -> None:
        """Drive low, then release; the release runs even if the write fails."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            error: Exception | None = None
            try:
                self._backend.write(self.pin, False)
                self._level = False
            except Exception as exc:
                error = exc
            try:
                self._backend.release(self.pin)
            except Exception as exc:
                error = error or exc
            with _CLAIMED_LOCK:
                _CLAIMED.discard(self.pin)
        if error is not None:
            raise GpioError(f"closing GPIO {self.pin} failed: {error}") from error
