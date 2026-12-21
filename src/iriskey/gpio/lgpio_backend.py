"""lgpio backend (Raspberry Pi OS ships ``python3-lgpio``). Lazy import: only on the Pi.

Not exercised on the real Pi by the automated tests (project rule: no GPIO output on
the real Pi without the user; Sprint 8). Unit tests run it against a fake ``lgpio``
module. lgpio frees every claimed line when the process ends (also on SIGKILL), **but
the line keeps driving its last level** on this Pi (``persist_gpio_outputs = Y``,
ISSUE-059): safety after a kill comes from the hardware time limit, not from here.
"""

from __future__ import annotations

import threading
from typing import Any


class LgpioBackend:
    def __init__(self, chip: int = 0, module: Any = None) -> None:
        if module is None:
            import lgpio as module  # noqa: PLC0415 - lazy: only on the Pi
        self._lg = module
        self._lock = threading.Lock()
        self._handle = module.gpiochip_open(chip)

    def claim_output(self, pin: int, level: bool) -> None:
        with self._lock:
            self._check(self._lg.gpio_claim_output(self._handle, pin, int(level)))

    def write(self, pin: int, level: bool) -> None:
        with self._lock:
            self._check(self._lg.gpio_write(self._handle, pin, int(level)))

    def release(self, pin: int) -> None:
        with self._lock:
            self._check(self._lg.gpio_free(self._handle, pin))

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                self._lg.gpiochip_close(self._handle)
                self._handle = None

    def _check(self, status: object) -> None:
        if isinstance(status, int) and status < 0:
            raise OSError(f"lgpio error {status}")
