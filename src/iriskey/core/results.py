"""In-process results channel (A16; Sprint 11 architecture review): small results
between threads, **never pixels, never templates as events**.

A ``ResultsChannel`` has named lanes. Each lane is a bounded queue with a policy:
``fifo`` (keep the oldest, drop new items when full: PLR needs every sample, and a
drop is counted so the attempt can be refused) or ``latest`` (keep only the newest).
Every lane counts ``offered``, ``dropped`` and ``taken``. Items are tuples of scalars
(int, float, bool, str of at most 64 characters, None), so a frame or an image cannot
be put in by mistake. ``put`` never blocks (the camera thread may call it).

Lanes used from Sprint 11/12:

- ``pupil_sample``: ``(frame_index, sensor_ts_ns, diameter_mm or None, occluded)``
- ``stimulus_onset``: ``(onset_ns, flash_ms)``

The biometric probe (A27) does not use this channel: it is a template, not a scalar.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass
from typing import Literal

Policy = Literal["fifo", "latest"]
MAX_ITEMS = 100_000
MAX_FIELDS = 8
MAX_TEXT = 64


class ResultsError(ValueError):
    """A bad lane or item."""


@dataclass(frozen=True)
class LaneStats:
    offered: int
    dropped: int
    taken: int
    depth: int


class _Lane:
    def __init__(self, policy: Policy, maxsize: int) -> None:
        self.policy = policy
        self.maxsize = maxsize
        self.items: deque[tuple[object, ...]] = deque()
        self.offered = self.dropped = self.taken = 0


def check_item(item: object) -> tuple[object, ...]:
    if not isinstance(item, tuple) or not 0 < len(item) <= MAX_FIELDS:
        raise ResultsError(f"an item is a tuple of 1..{MAX_FIELDS} scalars")
    for v in item:
        if v is None or isinstance(v, bool):
            continue
        if isinstance(v, int):
            if not -(2**63) <= v < 2**63:
                raise ResultsError("integers must fit in 64 bits")
        elif isinstance(v, float):
            if not math.isfinite(v):
                raise ResultsError("floats must be finite")
        elif isinstance(v, str):
            if len(v) > MAX_TEXT:
                raise ResultsError("text too long")
        else:
            raise ResultsError(f"not a scalar: {type(v).__name__}")
    return item


class ResultsChannel:
    def __init__(self) -> None:
        self._lanes: dict[str, _Lane] = {}
        self._cond = threading.Condition()

    def lane(self, name: str, policy: Policy = "fifo", maxsize: int = 4096) -> None:
        if not isinstance(name, str) or not name.isidentifier() or len(name) > 32:
            raise ResultsError(f"bad lane name {name!r}")
        if policy not in ("fifo", "latest") or not 1 <= maxsize <= MAX_ITEMS:
            raise ResultsError("policy fifo|latest and 1 <= maxsize <= 100000")
        with self._cond:
            if name in self._lanes:
                raise ResultsError(f"lane {name!r} exists")
            self._lanes[name] = _Lane(policy, 1 if policy == "latest" else maxsize)

    def put(self, name: str, item: tuple[object, ...]) -> bool:
        """Queue an item; False if it was dropped (fifo full). Never blocks."""
        clean = check_item(item)
        with self._cond:
            lane = self._get(name)
            lane.offered += 1
            if lane.policy == "latest":
                if lane.items:
                    lane.items.popleft()
                    lane.dropped += 1
            elif len(lane.items) >= lane.maxsize:
                lane.dropped += 1
                return False
            lane.items.append(clean)
            self._cond.notify_all()
            return True

    def drain(self, name: str) -> list[tuple[object, ...]]:
        """Every queued item, oldest first."""
        with self._cond:
            lane = self._get(name)
            out = list(lane.items)
            lane.items.clear()
            lane.taken += len(out)
            return out

    def stats(self, name: str) -> LaneStats:
        with self._cond:
            lane = self._get(name)
            return LaneStats(lane.offered, lane.dropped, lane.taken, len(lane.items))

    def _get(self, name: str) -> _Lane:
        lane = self._lanes.get(name)
        if lane is None:
            raise ResultsError(f"no lane {name!r}")
        return lane
