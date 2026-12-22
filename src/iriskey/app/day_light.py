"""How much infrared light an eye got in the last 24 hours (S15-P5, S15-P6, A38).

The safety document allows 5 minutes a day **for both eyes together**, because the light
reaches both eyes, also when only one is recorded. The count is for the whole device, not for
one person, so the file holds no subject code; with several people it is too strict, never too
loose.

A pulse is written with its full length **before** the light goes on. Ending the program in
the middle therefore never hides light. Afterwards the entry gets the real time.

**Which clock?** The Pi has no hardware clock (ISSUE-085), and a clock that jumps forward would
make all light look old. So the age of an entry is always the shortest that is certain: within
one start of the computer the time since that start; over a restart the wall clock, but only
if the time service had confirmed it both times; else only the time since the restart. A
damaged file counts as "all light used" and is written new.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from pathlib import Path

from iriskey.app.state_file import boot_id, load_state, save_state

FILE_NAME = "light-day.json"
DAY_LIMIT_S = 300.0  # docs/safety/ir-exposure.md, section 7: may only become stricter
DAY_S = 24 * 3600.0
MIN_COUNT_S = 0.5  # a shorter pulse counts as this much (it also keeps the file small)
MAX_BYTES = 256 * 1024
TIME_IS_SET = Path("/run/systemd/timesync/synchronized")
KEYS = {"boot", "since_boot", "wall", "sure", "seconds"}


def clock_is_sure() -> bool:
    """The time service has set the clock since this start of the Pi (it has no hardware
    clock, ISSUE-085). It stays true without a network until the next restart."""
    return TIME_IS_SET.exists()


class DayLight:
    """Used only by the process that holds the camera lock, so there is one writer."""

    def __init__(
        self,
        path: Path,
        *,
        limit_s: float = DAY_LIMIT_S,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        time_is_set: Callable[[], bool] = clock_is_sure,
        boot: Callable[[], str] = boot_id,
    ) -> None:
        if not 0 < limit_s <= DAY_LIMIT_S:
            raise ValueError(f"the light of a day must be in (0, {DAY_LIMIT_S:g}] seconds")
        self._path = path
        self.limit_s = float(limit_s)
        self._clock = clock
        self._wall = wall
        self._time_is_set = time_is_set
        self._boot = boot()

    def used_s(self) -> float:
        return sum(float(e["seconds"]) for e in self._load())  # type: ignore[arg-type]

    def left_s(self) -> float:
        return max(0.0, self.limit_s - self.used_s())

    def start(self, seconds: float) -> float:
        """Count a pulse of this length. Call it right before the light goes on. Returns the
        name of the entry for ``finish``."""
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("a pulse must be longer than 0 s")
        entries, entry = self._load(), self._entry(seconds)
        self._save([*entries, entry])
        return float(entry["since_boot"])  # type: ignore[arg-type]

    def finish(self, started: float, seconds: float) -> None:
        """The pulse of this ``start`` is over: it really lasted this long. Never touches the
        entry of another pulse (ISSUE-092)."""
        entries = self._load()
        for entry in entries:
            if entry["boot"] == self._boot and entry["since_boot"] == started:
                entry["seconds"] = max(MIN_COUNT_S, float(seconds))
                self._save(entries)
                return

    def _entry(self, seconds: float) -> dict[str, object]:
        return {
            "boot": self._boot,
            "since_boot": self._clock(),
            "wall": self._wall(),
            "sure": bool(self._time_is_set()),
            "seconds": max(MIN_COUNT_S, float(seconds)),
        }

    def _age(self, entry: dict[str, object]) -> float:
        now = self._clock()
        then = float(entry["since_boot"])  # type: ignore[arg-type]
        if entry["boot"] == self._boot and then <= now:
            return now - then
        if entry["sure"] and self._time_is_set():
            return max(0.0, self._wall() - float(entry["wall"]))  # type: ignore[arg-type]
        return now  # it was before this start of the computer: at least this old

    def _load(self) -> list[dict[str, object]]:
        try:
            data = load_state(self._path, MAX_BYTES)
            if data is None:
                return []
            if not isinstance(data, list):
                raise ValueError("not a list")
            for entry in data:
                if not isinstance(entry, dict) or set(entry) != KEYS:
                    raise ValueError("not a light entry")
                numbers = [entry[k] for k in ("since_boot", "wall", "seconds")]
                if not all(type(v) in (int, float) and math.isfinite(v) for v in numbers):
                    raise ValueError("not a number")
                if entry["seconds"] <= 0 or not isinstance(entry["sure"], bool):
                    raise ValueError("not a light entry")
        except ValueError:
            data = [self._entry(self.limit_s)]
            self._save(data)  # else the block would start again at every look
        return [entry for entry in data if self._age(entry) < DAY_S]

    def _save(self, entries: list[dict[str, object]]) -> None:
        save_state(self._path, entries)
