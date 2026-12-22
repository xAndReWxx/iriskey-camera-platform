"""A limit on verification tries that survives a restart (Sprint 14, A36).

Without a limit somebody can try as often as they like, with a new picture or video each
time. A **try** is one flash: it is written to the file just **before** the flash, so
ending the program in the middle does not hide it. Aiming without a flash costs nothing
and tells nothing, so it is not counted.

At most ``max_tries`` in ``window_s``; then ``blocked_s`` says how long to wait. A match
clears the list. The limit is for the whole device, not per person, so the file holds
only times: no subject code.

The Pi has no hardware clock, so the clock may jump. A time in the future counts as now:
that can make a block at most ``window_s`` long, never longer. A damaged file counts as
"all tries used" (fail closed) and is written new.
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


class TryLimit:
    """Used only by the process that holds the camera lock, so there is one writer."""

    def __init__(
        self,
        path: Path,
        max_tries: int,
        window_s: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if isinstance(max_tries, bool) or not isinstance(max_tries, int) or max_tries < 1:
            raise ValueError("max_tries must be an int >= 1")
        if not math.isfinite(window_s) or window_s <= 0:
            raise ValueError("window_s must be > 0")
        self._path = path
        self._max = max_tries
        self._window = float(window_s)
        self._clock = clock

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

    def clear(self) -> None:
        """After a match."""
        self._save([])

    def _load(self, now: float) -> list[float]:
        try:
            with self._path.open("rb") as stream:
                raw = stream.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return []
        try:
            data = json.loads(raw)
            if not isinstance(data, list) or len(raw) > MAX_BYTES:
                raise ValueError("not a list of times")
            times = [float(v) for v in data]
            if not all(math.isfinite(v) for v in times):
                raise ValueError("not a time")
        except (TypeError, ValueError, RecursionError):
            times = [now] * self._max
            self._save(times)  # else the block would start again at every look
            return times
        if any(t > now for t in times):  # the clock went back
            times = [min(t, now) for t in times]
            self._save(times)
        return sorted(t for t in times if t > now - self._window)

    def _save(self, times: list[float]) -> None:
        tmp = self._path.with_name(f".{self._path.name}.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            json.dump(times, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self._path)
