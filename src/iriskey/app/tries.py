"""A limit on verification tries that survives a restart (Sprint 14, A36).

Without a limit somebody can try as often as they like, with a new picture or video each
time. A **try** is one flash: it is written to the file just **before** the flash, so
ending the program in the middle does not hide it. Aiming without a flash costs nothing
and tells nothing, so it is not counted.

At most ``max_tries`` in ``window_s``; then ``blocked_s`` says how long to wait. A match
takes back **its own** try only: the tries of somebody else before it still count, so an
enrolled person cannot give an attacker new tries. The limit is for the whole device, not
per person, so the file holds only times: no subject code.

**Time since boot, not the clock (ISSUE-085):** the Pi has no hardware clock, so its clock can
jump by hours, and a jump would make all tries look old. The times here count from the start
of the computer. Tries from before a restart count as made at the start: with all tries used,
a restart means waiting the whole window again. A damaged file counts as "all tries used"
(fail closed) and is written new.
"""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Callable
from pathlib import Path

FILE_NAME = "verify-tries.json"
MAX_BYTES = 64 * 1024
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def boot_id() -> str:
    """Names this start of the computer; "" where there is no such name (the laptop)."""
    try:
        return BOOT_ID.read_text(encoding="ascii").strip()
    except OSError:
        return ""


class TryLimit:
    """Used only by the process that holds the camera lock, so there is one writer."""

    def __init__(
        self,
        path: Path,
        max_tries: int,
        window_s: float,
        clock: Callable[[], float] = time.monotonic,
        boot: Callable[[], str] = boot_id,
    ) -> None:
        if isinstance(max_tries, bool) or not isinstance(max_tries, int) or max_tries < 1:
            raise ValueError("max_tries must be an int >= 1")
        if not math.isfinite(window_s) or window_s <= 0:
            raise ValueError("window_s must be > 0")
        self._path = path
        self._max = max_tries
        self._window = float(window_s)
        self._clock = clock
        self._boot = boot()

    def blocked_s(self) -> float:
        """Seconds until the next try is allowed; 0 = now."""
        now = self._clock()
        times = self._load(now)
        if len(times) < self._max:
            return 0.0
        return max(0.0, times[-self._max] + self._window - now)

    def start(self) -> None:
        """Count one try. Call it right before the flash."""
        now = self._clock()
        self._save([*self._load(now), now][-self._max :])

    def forgive(self) -> None:
        """After a match: take back the newest try, and only that one."""
        self._save(self._load(self._clock())[:-1])

    def _load(self, now: float) -> list[float]:
        try:
            with self._path.open("rb") as stream:
                raw = stream.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return []
        try:
            data = json.loads(raw)
            if len(raw) > MAX_BYTES or not isinstance(data, dict) or set(data) != {"boot", "times"}:
                raise ValueError("not a list of tries")
            times = [float(v) for v in data["times"]]
            if not all(math.isfinite(v) for v in times):
                raise ValueError("not a time")
        except (TypeError, ValueError, RecursionError):
            times = [now] * self._max
            self._save(times)  # else the block would start again at every look
            return times
        if data["boot"] != self._boot:
            times = [0.0] * len(times)  # before this start of the computer
        elif any(t > now for t in times):  # a restart that has no name
            times = [min(t, now) for t in times]
            self._save(times)
        return sorted(t for t in times if t > now - self._window)

    def _save(self, times: list[float]) -> None:
        tmp = self._path.with_name(f".{self._path.name}.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            json.dump({"boot": self._boot, "times": times}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self._path)
        if os.name == "posix":  # the new name must survive a power cut too
            folder = os.open(self._path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
