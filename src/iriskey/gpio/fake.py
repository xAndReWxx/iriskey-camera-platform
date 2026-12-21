"""Fake GPIO backend for tests (synthetic evidence): records every transition with a
monotonic timestamp; can be told to fail. Never touches hardware."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class FakeGpio:
    fail_claim: bool = False
    fail_write: bool = False
    fail_release: bool = False
    levels: dict[int, bool] = field(default_factory=dict)
    claimed: set[int] = field(default_factory=set)
    log: list[tuple[int, bool, int]] = field(default_factory=list)  # pin, level, ns
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def claim_output(self, pin: int, level: bool) -> None:
        with self._lock:
            if self.fail_claim:
                raise OSError("fake claim failure")
            if pin in self.claimed:
                raise OSError(f"GPIO {pin} busy")
            self.claimed.add(pin)
            self._set(pin, level)

    def write(self, pin: int, level: bool) -> None:
        with self._lock:
            if pin not in self.claimed:
                raise OSError(f"GPIO {pin} not claimed")
            if self.fail_write:
                raise OSError("fake write failure")
            self._set(pin, level)

    def release(self, pin: int) -> None:
        with self._lock:
            if self.fail_release:
                raise OSError("fake release failure")
            self.claimed.discard(pin)

    def _set(self, pin: int, level: bool) -> None:
        self.levels[pin] = level
        self.log.append((pin, level, time.monotonic_ns()))

    def on_time_s(self, pin: int, until_ns: int | None = None) -> float:
        """Total time the pin was high (up to ``until_ns``, default now)."""
        end = time.monotonic_ns() if until_ns is None else until_ns
        total, since = 0, None
        for p, level, ns in self.log:
            if p != pin:
                continue
            if level and since is None:
                since = ns
            elif not level and since is not None:
                total += ns - since
                since = None
        if since is not None:
            total += end - since
        return total / 1e9
