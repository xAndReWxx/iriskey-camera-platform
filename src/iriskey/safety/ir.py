"""Software IR interlock (Sprint 8, P6 gate). **No IR on a human eye before the ICNIRP
calculation in ``docs/safety/ir-exposure.md`` is approved (D3).**

The software is **one** layer. On this Pi a GPIO line keeps its last level after the
process dies (ISSUE-059), so the IR driver must also switch off by itself (a hardware
time limit, ``docs/safety/ir-exposure.md`` section 4). Rules enforced here (tests:
``tests/unit/test_ir_interlock.py``, synthetic, fake GPIO):

1. **Never by config alone.** ``build_ir_interlock`` is the only way to get an
   interlock (the constructor needs a private approval token it makes). It refuses
   unless the config has ``enabled: true`` *and* ``hardware_ready: true`` *and* names an
   exposure document in ``docs/safety/`` whose SHA-256 equals the config's **and** is in
   ``APPROVED_EXPOSURE_SHA256`` in this file (changed only by a reviewed commit), and
   whose status line is ``Status: approved (YYYY-MM-DD, names)`` with no template
   placeholders left. The interlock starts **disarmed**: a running program must call
   ``arm(ARM_PHRASE)`` (an operator action at run time, typed, never from config).
2. **Hard limits in code** (``HARD_LIMITS``, A23): config can only make them stricter.
   Each ``pulse(seconds)`` is at most ``max_on_s``; the on-time in any ``window_s`` (with
   the requested pulse counted in full) is at most ``max_duty`` of it; at least
   ``min_off_s`` between pulses; at most ``max_session_s`` on-time per process. The
   history is kept per pin for the process, so a rebuilt interlock does not reset it
   (ISSUE-068). The real on-time can exceed a pulse by the watchdog latency (~50 ms, more
   under heavy load): the hardware time limit is the bound that holds.
3. **Forced off:** a watchdog thread switches IR off at the pulse deadline and when the
   arming thread's ``heartbeat()`` is missing for ``watchdog_s``. A GPIO error trips the
   interlock (final): it reports ``ir_fault``, keeps retrying the off write from the
   watchdog until one succeeds, refuses everything else, and ``on_fault`` tells the app
   to end the process (A14: exiting closes the GPIO chip). ``close()`` runs at exit
   (atexit; signals reach it through the entrypoint's handlers, A7).

Events (``on_event(name, fields)``, called **only by a separate delivery thread**
through a bounded queue, so a slow sink never delays the watchdog's off; Sprint 11
review): ``ir_on``
(seconds), ``ir_off`` (reason: ``deadline`` | ``requested`` | ``watchdog`` | ``disarm`` |
``close`` | ``fault_retry``), ``ir_refused`` (reason), ``ir_fault`` (reason). Numbers
and words only. Their names are in the event schema (``core.events``). In the program only
``app/light.py`` builds an interlock (S15-P5, checked by a compat test).
"""

from __future__ import annotations

import atexit
import hashlib
import math
import queue
import re
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from iriskey.gpio.port import IR_ENABLE_PINS, GpioOutput, OutputBackend, check_pin

ARM_PHRASE = "IR exposure approved and no unapproved person in front of the camera"
SAFETY_DIR = PurePosixPath("docs/safety")
STATUS_LINE = re.compile(r"^Status:[^\n]*$", re.MULTILINE)
APPROVED_STATUS = re.compile(r"Status: approved \(\d{4}-\d{2}-\d{2}, [^()\n]{3,}\)")
PLACEHOLDERS = ("TEMPLATE", "_____")
MAX_DOC_BYTES = 256 * 1024
FAULT_RETRY_S = 0.1
EVENT_QUEUE = 64

# SHA-256 of every exposure document version the user and the supervisor approved.
# Empty until P6-T1 is signed off; add a hash only in a reviewed commit (A23).
APPROVED_EXPOSURE_SHA256: frozenset[str] = frozenset()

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
    max_session_s: float = 120.0  # total on-time of the pin in one process

    NAMES = ("max_on_s", "max_duty", "window_s", "min_off_s", "watchdog_s", "max_session_s")

    def check(self) -> IrLimits:
        """Validate, and refuse anything looser than ``HARD_LIMITS``."""
        hard = HARD_LIMITS
        for name in self.NAMES:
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
        if self.max_session_s > hard.max_session_s:
            raise IrSafetyError(f"ir.max_session_s must be <= {hard.max_session_s} s (hard limit)")
        if self.max_on_s > self.max_duty * self.window_s:
            raise IrSafetyError("ir.max_on_s must fit in max_duty x window_s")
        return self


# Code limits, never loosened by config (P6 gate). Provisional (A23) until the ICNIRP
# calculation gives the allowed exposure; then they may only get stricter.
HARD_LIMITS = IrLimits()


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
                kwargs["pin"] = check_pin(data["pin"], IR_ENABLE_PINS)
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
            bad = sorted(map(str, set(limits) - set(IrLimits.NAMES)))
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


def check_exposure_doc(
    config: IrConfig, repo_root: Path, approved: frozenset[str] | None = None
) -> str:
    """The exposure document exists in ``docs/safety/``, is a plain file, matches the
    configured SHA-256, that SHA-256 is one of ``approved`` (default: the code's
    ``APPROVED_EXPOSURE_SHA256``), and its first status line is an approval with a date
    and names, with no template placeholders left. Returns its SHA-256."""
    approved = APPROVED_EXPOSURE_SHA256 if approved is None else approved
    rel = _doc_path(config.exposure_doc)
    path = repo_root / rel
    safety = (repo_root / SAFETY_DIR).resolve()
    if path.is_symlink() or not path.is_file() or path.resolve().parent != safety:
        raise IrSafetyError(f"exposure document {rel} missing or not a plain file")
    raw = path.read_bytes()
    if len(raw) > MAX_DOC_BYTES:
        raise IrSafetyError("exposure document too large")
    text = raw.decode("utf-8", errors="replace")
    status = STATUS_LINE.search(text)
    if status is None or not APPROVED_STATUS.fullmatch(status.group(0).strip()):
        raise IrSafetyError("exposure document is not approved (status line)")
    if any(mark in text for mark in PLACEHOLDERS):
        raise IrSafetyError("exposure document is not approved (template placeholders left)")
    digest = hashlib.sha256(raw).hexdigest()
    if not config.exposure_doc_sha256:
        raise IrSafetyError("ir.exposure_doc_sha256 is not set (the approved version)")
    if digest != config.exposure_doc_sha256:
        raise IrSafetyError("exposure document changed since it was approved (SHA-256)")
    if digest not in approved:
        raise IrSafetyError("exposure document version is not approved in the code")
    return digest


class _Approval:
    """Proof that ``build_ir_interlock`` checked every rule-1 precondition."""

    __slots__ = ()


_TOKEN = _Approval()


def build_ir_interlock(
    config: IrConfig,
    backend: OutputBackend,
    repo_root: Path,
    *,
    on_event: EventSink | None = None,
    on_fault: Callable[[], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    approved: frozenset[str] | None = None,
) -> IrInterlock:
    """The only way to get an interlock: every precondition of rule 1. ``approved``
    replaces the code's hash set (tests only)."""
    if not config.enabled:
        raise IrSafetyError("IR is disabled in the config (ir.enabled: false)")
    if not config.hardware_ready:
        raise IrSafetyError("IR hardware is not marked ready (ir.hardware_ready: false)")
    check_exposure_doc(config, repo_root, approved)
    limits = config.limits.check()
    output = GpioOutput(backend, config.pin, IR_ENABLE_PINS)
    try:
        return IrInterlock(
            output, limits, _TOKEN, on_event=on_event, on_fault=on_fault, clock=clock
        )
    except BaseException:
        output.close()  # never leave the pin claimed
        raise


class _PinHistory:
    """Per pin, for the whole process (ISSUE-068): a new interlock must not start with an
    empty history, or build/pulse/close loops would have no duty, rest or session limit."""

    def __init__(self) -> None:
        self.last_off = -math.inf
        self.session_on = 0.0
        self.pulses: deque[tuple[float, float]] = deque()  # (start, end) of past pulses

    def add(self, start: float, end: float) -> None:
        self.pulses.append((start, end))
        self.session_on += end - start
        self.last_off = end


_HISTORY: dict[int, _PinHistory] = {}
_LIVE: weakref.WeakSet[IrInterlock] = weakref.WeakSet()
_ATEXIT = threading.Lock()
_atexit_registered = False


def _close_all_at_exit() -> None:
    for interlock in list(_LIVE):
        interlock.close()


class IrInterlock:
    """See the module docstring. States: ``disarmed`` → ``armed`` ⇄ ``on``;
    ``tripped`` and ``closed`` are final. Build it with ``build_ir_interlock``."""

    def __init__(
        self,
        output: GpioOutput,
        limits: IrLimits,
        approval: object,
        *,
        on_event: EventSink | None = None,
        on_fault: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        global _atexit_registered
        if approval is not _TOKEN:
            raise IrSafetyError("use build_ir_interlock(): it checks the approval first")
        self._out = output
        self.limits = limits.check()
        self._emit_cb = on_event
        self._fault_cb = on_fault
        self._clock = clock
        self._cond = threading.Condition()
        self._events: list[tuple[str, dict[str, object]]] = []
        self.state = "disarmed"
        self.fault: str | None = None
        self._off_confirmed = True
        self._owner: int | None = None  # the arming thread: only it may heartbeat
        self._deadline = 0.0
        self._beat = 0.0
        self._on_since: float | None = None
        with _ATEXIT:
            self._hist = _HISTORY.setdefault(output.pin, _PinHistory())
        self._outbox: queue.Queue[tuple[str, dict[str, object]] | None] = queue.Queue(EVENT_QUEUE)
        self.events_dropped = 0
        self._thread = threading.Thread(target=self._watch, name="iriskey-ir-watchdog")
        self._thread.daemon = True  # backstop only: close() stops it (A10)
        self._thread.start()
        self._sender = threading.Thread(target=self._deliver, name="iriskey-ir-events")
        self._sender.daemon = True
        self._sender.start()
        _LIVE.add(self)
        with _ATEXIT:
            if not _atexit_registered:  # registered with the first interlock, not at import
                atexit.register(_close_all_at_exit)
                _atexit_registered = True

    # --- operator / app API ---------------------------------------------------------

    def arm(self, phrase: str) -> None:
        try:
            with self._cond:
                if self.state != "disarmed":
                    self._refuse(f"state_{self.state}")
                if phrase != ARM_PHRASE:
                    self._refuse("arm_phrase")
                self.state = "armed"
                self._owner = threading.get_ident()
        finally:
            self._flush()

    def disarm(self) -> None:
        with self._cond:
            if self.state == "on":
                self._switch_off("disarm")
            if self.state == "armed":
                self.state = "disarmed"
        self._flush()

    def pulse(self, seconds: float) -> float:
        """Switch IR on for ``seconds`` (forced off then); returns the deadline."""
        try:
            with self._cond:
                self._check_pulse(seconds)
                now = self._clock()
                # State first, then the write: an exception (also KeyboardInterrupt or
                # SystemExit) after the write can never leave IR on without a deadline.
                self.state = "on"
                self._on_since = now
                self._deadline = now + float(seconds)
                self._beat = now
                self._off_confirmed = False
                try:
                    self._out.on()
                except BaseException as exc:
                    if isinstance(exc, Exception):
                        self._trip("on_write")
                        self._refuse("error")
                    self._switch_off("requested")
                    raise
                self._events.append(("ir_on", {"seconds": round(float(seconds), 3)}))
                self._cond.notify_all()
                return self._deadline
        finally:
            self._flush()

    def heartbeat(self) -> None:
        """Keep a pulse alive; only from the thread that armed the interlock."""
        with self._cond:
            if self.state == "on" and threading.get_ident() == self._owner:
                self._beat = self._clock()

    def off(self) -> None:
        with self._cond:
            if self.state == "on":
                self._switch_off("requested")
        self._flush()

    def close(self) -> None:
        """Off, release the pin, stop the watchdog. Idempotent; never raises."""
        with self._cond:
            if self.state == "closed":
                return
            if self.state == "on":
                self._switch_off("close")
            self.state = "closed"
            self._cond.notify_all()
        self._flush()
        try:
            self._out.close()
        except Exception:  # noqa: S110 - nothing more to do here; hardware limit holds it
            pass
        try:
            self._outbox.put(None, timeout=0.5)
        except queue.Full:
            pass
        if threading.current_thread() not in (self._thread, self._sender):
            self._thread.join(timeout=2.0)
            self._sender.join(timeout=2.0)

    @property
    def is_on(self) -> bool:
        return self.state == "on"

    @property
    def off_confirmed(self) -> bool:
        """False while a failed off write has not been retried successfully."""
        return self._off_confirmed

    def on_time_in_window(self) -> float:
        with self._cond:
            return self._on_time(self._clock())

    # Questions for planning (S15-P5). They change nothing; ``pulse`` checks again.

    @property
    def session_s(self) -> float:
        """Finished on-time of this pin in this process."""
        with self._cond:
            return self._hist.session_on

    def remaining_s(self) -> float:
        """How long the running pulse still lasts; 0 when the light is off."""
        with self._cond:
            return max(0.0, self._deadline - self._clock()) if self.state == "on" else 0.0

    def left_s(self) -> float:
        """On-time that the window and the session still allow now."""
        with self._cond:
            limits = self.limits
            window = limits.max_duty * limits.window_s - self._on_time(self._clock())
            return max(0.0, min(window, limits.max_session_s - self._hist.session_on))

    def wait_s(self, seconds: float) -> float:
        """How long until a pulse of ``seconds`` is allowed: 0 = now, ``inf`` = never in this
        process, or not while the light is on."""
        with self._cond:
            limits, now = self.limits, self._clock()
            if self.state != "armed" or not 0 < seconds <= limits.max_on_s:
                return math.inf
            if self._hist.session_on + seconds > limits.max_session_s:
                return math.inf
            wait = max(0.0, self._hist.last_off + limits.min_off_s - now)
            excess = self._on_time(now) + seconds - limits.max_duty * limits.window_s
            for start, end in self._hist.pulses:  # the oldest light leaves the window first
                if excess <= 0:
                    break
                start = max(start, now - limits.window_s)
                if end - start >= excess:
                    return max(wait, start + excess + limits.window_s - now)
                excess -= end - start
            return wait

    # --- internals (caller holds the lock unless said otherwise) ---------------------

    def _check_pulse(self, seconds: object) -> None:
        if self.state != "armed":
            self._refuse(f"state_{self.state}")
        if threading.get_ident() != self._owner:
            self._refuse("not_the_arming_thread")
        if isinstance(seconds, bool) or not isinstance(seconds, int | float):
            self._refuse("bad_duration")
        if not math.isfinite(seconds) or not 0 < seconds <= self.limits.max_on_s:  # type: ignore[arg-type,operator]
            self._refuse("max_on")
        now = self._clock()
        if now - self._hist.last_off < self.limits.min_off_s:
            self._refuse("min_off")
        if self._on_time(now) + seconds > self.limits.max_duty * self.limits.window_s:  # type: ignore[operator]
            self._refuse("duty")
        if self._hist.session_on + seconds > self.limits.max_session_s:  # type: ignore[operator]
            self._refuse("session")

    def _on_time(self, now: float) -> float:
        start = now - self.limits.window_s
        pulses = self._hist.pulses
        while pulses and pulses[0][1] <= start:
            pulses.popleft()
        total = sum(min(e, now) - max(s, start) for s, e in pulses if e > start)
        if self._on_since is not None:
            total += now - max(self._on_since, start)
        return total

    def _switch_off(self, reason: str) -> None:
        """State is 'on' (or a failed 'on' write is being undone)."""
        now = self._clock()
        if self._on_since is not None:
            self._hist.add(self._on_since, now)
        self._on_since = None
        self._hist.last_off = now
        try:
            self._out.off()
        except Exception:
            self._trip("off_write")
            return
        self._off_confirmed = True
        if self.state == "on":
            self.state = "armed"
        self._cond.notify_all()
        self._events.append(("ir_off", {"reason": reason}))

    def _trip(self, reason: str) -> None:
        """A GPIO error: final. The watchdog keeps retrying the off write."""
        self.state = "tripped"
        self.fault = reason
        self._off_confirmed = False
        if self._on_since is not None:  # the 'on' write failed: it may still have worked
            self._hist.add(self._on_since, self._clock())
            self._on_since = None
        self._cond.notify_all()
        self._events.append(("ir_fault", {"reason": reason}))
        self._events.append(("__fault__", {}))

    def _refuse(self, reason: str) -> None:
        self._events.append(("ir_refused", {"reason": reason}))
        raise IrSafetyError(f"IR refused: {reason}")

    def _flush(self) -> None:
        """Hand queued events to the delivery thread (never blocks; a full outbox drops
        and counts)."""
        with self._cond:
            events, self._events = self._events, []
        for item in events:
            try:
                self._outbox.put_nowait(item)
            except queue.Full:
                self.events_dropped += 1

    def _deliver(self) -> None:
        """The only thread that calls the sink and the fault callback."""
        while True:
            item = self._outbox.get()
            if item is None:
                return
            name, fields = item
            try:
                if name == "__fault__":
                    if self._fault_cb is not None:
                        self._fault_cb()
                elif self._emit_cb is not None:
                    self._emit_cb(name, fields)
            except Exception:  # noqa: S110 - an event sink never blocks the safety path
                pass

    def _watch(self) -> None:
        while True:
            with self._cond:
                if self.state == "closed":
                    break
                if self.state == "tripped":
                    if self._off_confirmed:
                        break
                    try:
                        self._out.off()
                        self._off_confirmed = True
                        # The light may have been on since the failed write: count it.
                        self._hist.add(self._hist.last_off, self._clock())
                        self._events.append(("ir_off", {"reason": "fault_retry"}))
                    except Exception:
                        self._cond.wait(FAULT_RETRY_S)
                elif self.state != "on":
                    self._cond.wait(0.5)
                else:
                    now = self._clock()
                    if now >= self._deadline:
                        self._switch_off("deadline")
                    elif now - self._beat >= self.limits.watchdog_s:
                        self._switch_off("watchdog")
                    else:
                        wait = min(self._deadline, self._beat + self.limits.watchdog_s) - now
                        self._cond.wait(max(0.001, min(wait, 0.05)))
            self._flush()
