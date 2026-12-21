"""Software IR interlock (Sprint 8, P6 gate). **No IR on a human eye before the ICNIRP
calculation in ``docs/safety/ir-exposure.md`` is approved (D3).**

The IR driver's enable pin is driven only through ``IrInterlock``. Rules, all enforced
in code (tests: ``tests/unit/test_ir_interlock.py``, synthetic, fake GPIO):

1. **Never by config alone.** ``build_ir_interlock`` refuses unless the config has
   ``enabled: true`` *and* ``hardware_ready: true`` *and* names an exposure document in
   ``docs/safety/`` whose SHA-256 matches and whose status line says ``approved``.
   Even then the interlock starts **disarmed**: a running program must call
   ``arm(ARM_PHRASE)`` (an operator action at run time, e.g. a CLI confirmation).
2. **Hard limits in code** (``HARD_LIMITS``): config can only make them stricter.
   Every ``pulse(seconds)`` is at most ``max_on_s``; the on-time in any ``window_s``
   window (counting the requested pulse in full) is at most ``max_duty`` of it; at least
   ``min_off_s`` between pulses.
3. **Forced off:** a watchdog thread switches IR off at the pulse deadline and when
   ``heartbeat()`` is not called for ``watchdog_s`` (a hung main loop). Any GPIO error
   trips the interlock: off, and it refuses everything until the process restarts.
   ``close()`` runs at exit (atexit; signals reach it through the entrypoint's
   handlers, A7). After SIGKILL no code runs: then the kernel frees the GPIO line and
   the driver's pull-down keeps IR off (hardware rule, A22; checked by the user with a
   visible LED, ``docs/todo-for-user.md``).

Events (``on_event(name, fields)``): ``ir_on`` (seconds), ``ir_off`` (reason:
``deadline`` | ``requested`` | ``watchdog`` | ``disarm`` | ``close`` | ``error``),
``ir_refused`` (reason). Numbers and words only.
"""

from __future__ import annotations

import atexit
import hashlib
import math
import re
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from iriskey.gpio.port import ALLOWED_OUTPUT_PINS, GpioOutput, OutputBackend, check_pin

ARM_PHRASE = "IR exposure approved and no unapproved person in front of the camera"
SAFETY_DIR = PurePosixPath("docs/safety")
APPROVED_LINE = re.compile(r"^Status:\s*approved\b", re.IGNORECASE | re.MULTILINE)
MAX_DOC_BYTES = 256 * 1024

EventSink = Callable[[str, Mapping[str, object]], None]


class IrSafetyError(RuntimeError):
    """IR refused (config, document, state or limits)."""


@dataclass(frozen=True)
class IrLimits:
    max_on_s: float = 5.0  # longest single pulse (a raw burst is <= 5 s, D16)
    max_duty: float = 0.25  # on-time share in any window
    window_s: float = 60.0
    min_off_s: float = 1.0  # rest between pulses
    watchdog_s: float = 0.5  # heartbeat needed this often while on

    def check(self) -> IrLimits:
        """Validate, and refuse anything looser than ``HARD_LIMITS``."""
        hard = HARD_LIMITS
        for name in ("max_on_s", "max_duty", "window_s", "min_off_s", "watchdog_s"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise IrSafetyError(f"ir.{name} must be a number")
            if not math.isfinite(value) or value <= 0:
                raise IrSafetyError(f"ir.{name} must be a finite number > 0")
        if self.max_on_s > hard.max_on_s:
            raise IrSafetyError(f"ir.max_on_s must be <= {hard.max_on_s} s (hard limit)")
        if self.max_duty > hard.max_duty:
            raise IrSafetyError(f"ir.max_duty must be <= {hard.max_duty} (hard limit)")
        if self.window_s < hard.window_s:
            raise IrSafetyError(f"ir.window_s must be >= {hard.window_s} s (hard limit)")
        if self.window_s > 3600:
            raise IrSafetyError("ir.window_s must be <= 3600 s")
        if self.min_off_s < hard.min_off_s:
            raise IrSafetyError(f"ir.min_off_s must be >= {hard.min_off_s} s (hard limit)")
        if self.watchdog_s > hard.watchdog_s:
            raise IrSafetyError(f"ir.watchdog_s must be <= {hard.watchdog_s} s (hard limit)")
        if self.max_on_s > self.max_duty * self.window_s:
            raise IrSafetyError("ir.max_on_s must fit in max_duty x window_s")
        return self


# Code limits, never loosened by config (P6 gate). Provisional (A23) until the ICNIRP
# calculation gives the allowed exposure; then they may only get stricter.
HARD_LIMITS = IrLimits(max_on_s=5.0, max_duty=0.25, window_s=60.0, min_off_s=1.0, watchdog_s=0.5)


@dataclass(frozen=True)
class IrConfig:
    """The ``ir:`` section of the app config. Off by default; all keys optional."""

    enabled: bool = False
    pin: int = 17
    hardware_ready: bool = False
    exposure_doc: str = "docs/safety/ir-exposure.md"
    exposure_doc_sha256: str = ""
    limits: IrLimits = field(default_factory=IrLimits)

    KEYS = frozenset(
        {"enabled", "pin", "hardware_ready", "exposure_doc", "exposure_doc_sha256", "limits"}
    )

    @classmethod
    def from_mapping(cls, data: object) -> IrConfig:
        if data is None:
            return cls()
        if not isinstance(data, Mapping):
            raise IrSafetyError("ir must be a mapping")
        unknown = sorted(map(str, set(data) - cls.KEYS))
        if unknown:
            raise IrSafetyError(f"ir: unknown key(s) {unknown}")
        kwargs: dict[str, Any] = {}
        for key in ("enabled", "hardware_ready"):
            if key in data:
                if not isinstance(data[key], bool):
                    raise IrSafetyError(f"ir.{key} must be true or false")
                kwargs[key] = data[key]
        if "pin" in data:
            try:
                kwargs["pin"] = check_pin(data["pin"], ALLOWED_OUTPUT_PINS)
            except ValueError as exc:
                raise IrSafetyError(f"ir.pin: {exc}") from None
        if "exposure_doc" in data:
            kwargs["exposure_doc"] = _doc_path(data["exposure_doc"])
        if "exposure_doc_sha256" in data:
            digest = data["exposure_doc_sha256"]
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise IrSafetyError("ir.exposure_doc_sha256 must be 64 lowercase hex digits")
            kwargs["exposure_doc_sha256"] = digest
        if "limits" in data:
            limits = data["limits"]
            if not isinstance(limits, Mapping):
                raise IrSafetyError("ir.limits must be a mapping")
            names = {"max_on_s", "max_duty", "window_s", "min_off_s", "watchdog_s"}
            bad = sorted(map(str, set(limits) - names))
            if bad:
                raise IrSafetyError(f"ir.limits: unknown key(s) {bad}")
            kwargs["limits"] = replace(IrLimits(), **dict(limits)).check()
        return cls(**kwargs)


def _doc_path(value: object) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise IrSafetyError("ir.exposure_doc must be a relative path in docs/safety/")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or path.parent != SAFETY_DIR:
        raise IrSafetyError("ir.exposure_doc must be a file directly in docs/safety/")
    if path.suffix != ".md":
        raise IrSafetyError("ir.exposure_doc must be a .md file")
    return value


def check_exposure_doc(config: IrConfig, repo_root: Path) -> str:
    """The exposure document exists in ``docs/safety/``, is a plain file, matches the
    configured SHA-256 and says ``Status: approved``. Returns its SHA-256."""
    rel = _doc_path(config.exposure_doc)
    path = repo_root / rel
    safety = (repo_root / SAFETY_DIR).resolve()
    if path.is_symlink() or not path.is_file() or path.resolve().parent != safety:
        raise IrSafetyError(f"exposure document {rel} missing or not a plain file")
    raw = path.read_bytes()
    if len(raw) > MAX_DOC_BYTES:
        raise IrSafetyError("exposure document too large")
    digest = hashlib.sha256(raw).hexdigest()
    if not config.exposure_doc_sha256:
        raise IrSafetyError("ir.exposure_doc_sha256 is not set (the approved version)")
    if digest != config.exposure_doc_sha256:
        raise IrSafetyError("exposure document changed since it was approved (SHA-256)")
    if not APPROVED_LINE.search(raw.decode("utf-8", errors="replace")):
        raise IrSafetyError("exposure document is not approved (no 'Status: approved' line)")
    return digest


def build_ir_interlock(
    config: IrConfig,
    backend: OutputBackend,
    repo_root: Path,
    *,
    on_event: EventSink | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> IrInterlock:
    """The only way the app gets an interlock: every precondition of rule 1."""
    if not config.enabled:
        raise IrSafetyError("IR is disabled in the config (ir.enabled: false)")
    if not config.hardware_ready:
        raise IrSafetyError("IR hardware is not marked ready (ir.hardware_ready: false)")
    check_exposure_doc(config, repo_root)
    output = GpioOutput(backend, config.pin)
    return IrInterlock(output, config.limits.check(), on_event=on_event, clock=clock)


_LIVE: weakref.WeakSet[IrInterlock] = weakref.WeakSet()


def _close_all_at_exit() -> None:
    for interlock in list(_LIVE):
        interlock.close()


atexit.register(_close_all_at_exit)


class IrInterlock:
    """See the module docstring. States: ``disarmed`` → ``armed`` ⇄ ``on``;
    ``tripped`` and ``closed`` are final."""

    def __init__(
        self,
        output: GpioOutput,
        limits: IrLimits = HARD_LIMITS,
        *,
        on_event: EventSink | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._out = output
        self.limits = limits.check()
        self._emit_cb = on_event
        self._clock = clock
        self._cond = threading.Condition()
        self.state = "disarmed"
        self._deadline = 0.0
        self._beat = 0.0
        self._on_since: float | None = None
        self._last_off = -math.inf
        self._history: deque[tuple[float, float]] = deque()  # (start, end) of past pulses
        self._thread = threading.Thread(target=self._watch, name="iriskey-ir-watchdog")
        self._thread.daemon = True  # backstop only: close() stops it (A10)
        self._thread.start()
        _LIVE.add(self)

    # --- operator / app API ---------------------------------------------------------

    def arm(self, phrase: str) -> None:
        with self._cond:
            if self.state != "disarmed":
                raise IrSafetyError(f"cannot arm in state {self.state}")
            if phrase != ARM_PHRASE:
                self._refuse("arm_phrase")
            self.state = "armed"

    def disarm(self) -> None:
        with self._cond:
            if self.state == "on":
                self._switch_off("disarm")
            if self.state == "armed":
                self.state = "disarmed"

    def pulse(self, seconds: float) -> float:
        """Switch IR on for ``seconds`` (forced off then); returns the deadline."""
        with self._cond:
            if self.state != "armed":
                self._refuse(f"state_{self.state}")
            if isinstance(seconds, bool) or not isinstance(seconds, int | float):
                self._refuse("bad_duration")
            if not math.isfinite(seconds) or not 0 < seconds <= self.limits.max_on_s:
                self._refuse("max_on")
            now = self._clock()
            if now - self._last_off < self.limits.min_off_s:
                self._refuse("min_off")
            if self._on_time(now) + seconds > self.limits.max_duty * self.limits.window_s:
                self._refuse("duty")
            try:
                self._out.on()
            except Exception:
                self._trip()
                self._refuse("error")
            self.state = "on"
            self._on_since = now
            self._deadline = now + seconds
            self._beat = now
            self._cond.notify_all()
        self._emit("ir_on", {"seconds": round(float(seconds), 3)})
        return self._deadline

    def heartbeat(self) -> None:
        with self._cond:
            if self.state == "on":
                self._beat = self._clock()

    def off(self) -> None:
        with self._cond:
            if self.state == "on":
                self._switch_off("requested")

    def close(self) -> None:
        """Off, release the pin, stop the watchdog. Idempotent; never raises."""
        with self._cond:
            if self.state == "closed":
                return
            if self.state == "on":
                self._switch_off("close")
            self.state = "closed"
            self._cond.notify_all()
        try:
            self._out.close()
        except Exception:  # noqa: S110 - nothing more to do; the pull-down holds it off
            pass
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout=2.0)

    @property
    def is_on(self) -> bool:
        return self.state == "on"

    def on_time_in_window(self) -> float:
        with self._cond:
            return self._on_time(self._clock())

    # --- internals ------------------------------------------------------------------

    def _on_time(self, now: float) -> float:
        start = now - self.limits.window_s
        while self._history and self._history[0][1] <= start:
            self._history.popleft()
        total = sum(min(e, now) - max(s, start) for s, e in self._history if e > start)
        if self._on_since is not None:
            total += now - max(self._on_since, start)
        return total

    def _switch_off(self, reason: str) -> None:
        """Caller holds the lock and state is 'on'."""
        now = self._clock()
        try:
            self._out.off()
        except Exception:
            self._trip()
            reason = "error"
        if self._on_since is not None:
            self._history.append((self._on_since, now))
        self._on_since = None
        self._last_off = now
        if self.state == "on":
            self.state = "armed"
        self._cond.notify_all()
        self._emit("ir_off", {"reason": reason})

    def _trip(self) -> None:
        """A GPIO error: try off once more, then refuse everything (final)."""
        self.state = "tripped"
        try:
            self._out.close()
        except Exception:  # noqa: S110 - the pull-down is the last line of defence
            pass

    def _refuse(self, reason: str) -> None:
        self._emit("ir_refused", {"reason": reason})
        raise IrSafetyError(f"IR refused: {reason}")

    def _emit(self, name: str, fields: Mapping[str, object]) -> None:
        if self._emit_cb is None:
            return
        try:
            self._emit_cb(name, dict(fields))
        except Exception:  # noqa: S110 - an event sink never blocks the safety path
            pass

    def _watch(self) -> None:
        with self._cond:
            while self.state not in ("closed", "tripped"):
                if self.state != "on":
                    self._cond.wait(0.5)
                    continue
                now = self._clock()
                if now >= self._deadline:
                    self._switch_off("deadline")
                    continue
                if now - self._beat >= self.limits.watchdog_s:
                    self._switch_off("watchdog")
                    continue
                wait = min(self._deadline, self._beat + self.limits.watchdog_s) - now
                self._cond.wait(max(0.001, min(wait, 0.05)))
