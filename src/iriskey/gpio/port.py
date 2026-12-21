"""GPIO output port (Sprint 8, P2 gate "GPIO pin allow-list").

``GpioOutput`` drives one output pin through an ``OutputBackend``. The pin must be in
an allow-list (``ALLOWED_OUTPUT_PINS`` by default); any other number is refused before
the backend is touched. The pin is claimed **low** (off), and ``close()`` drives it low
and releases it (also when the write fails: the release still runs).

Allowed pins (A22, provisional): BCM 17 (IR driver enable, Sprint 8) and BCM 27
(visible indicator / PLR stimulus LED, Sprint 11). Both have a **pull-down at reset**
on the Pi 4 (BCM 0-8 are pulled up), so the driver input reads low while the Pi boots,
after the process dies and after the kernel frees the line. The hardware must keep
that: the IR driver's enable input needs its own pull-down resistor and must be
active-high (``docs/safety/ir-exposure.md``).
"""

from __future__ import annotations

import threading
from typing import Protocol

ALLOWED_OUTPUT_PINS: frozenset[int] = frozenset({17, 27})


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
    """One output pin, claimed low. Thread-safe; ``close()`` is idempotent."""

    def __init__(
        self,
        backend: OutputBackend,
        pin: int,
        allowed: frozenset[int] = ALLOWED_OUTPUT_PINS,
    ) -> None:
        self.pin = check_pin(pin, allowed)
        self._backend = backend
        self._lock = threading.Lock()
        self._level = False
        self._closed = False
        try:
            backend.claim_output(self.pin, False)
        except Exception as exc:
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
        if error is not None:
            raise GpioError(f"closing GPIO {self.pin} failed: {error}") from error
