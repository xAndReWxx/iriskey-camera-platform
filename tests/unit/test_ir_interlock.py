"""Sprint 8: software IR interlock and GPIO port (P6 gate). Evidence: synthetic (fake
GPIO; no GPIO output on the real Pi, no IR light).

Every rule of ``iriskey.safety.ir`` has a test: never by config alone (approval token,
code-pinned document hash, strict status line), run-time arm by the arming thread,
hard limits (max on-time, duty, rest, session), deadline and watchdog force-off, GPIO
errors trip and keep retrying off, close/exit/crash/SIGTERM force off, pin roles.
"""

from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from iriskey.gpio import port
from iriskey.gpio.fake import FakeGpio
from iriskey.gpio.lgpio_backend import LgpioBackend
from iriskey.gpio.port import (
    ALLOWED_OUTPUT_PINS,
    IR_ENABLE_PINS,
    STIMULUS_PINS,
    GpioError,
    GpioOutput,
    PinNotAllowedError,
)
from iriskey.safety import ir as ir_module
from iriskey.safety.ir import (
    _TOKEN,
    APPROVED_EXPOSURE_SHA256,
    ARM_PHRASE,
    HARD_LIMITS,
    IrConfig,
    IrInterlock,
    IrLimits,
    IrSafetyError,
    build_ir_interlock,
    check_exposure_doc,
)

PIN = 17
APPROVED_DOC = "# IR exposure\n\nStatus: approved (2027-01-10, user + supervisor)\n\nnumbers\n"
REPO: Path
DIGEST: str


@pytest.fixture(autouse=True, scope="module")
def _approved_repo(tmp_path_factory: pytest.TempPathFactory) -> None:
    global REPO, DIGEST
    REPO, DIGEST = _repo(tmp_path_factory.mktemp("repo"))


@pytest.fixture(autouse=True)
def _no_leaked_claims() -> None:
    getattr(ir_module, "_HISTORY", {}).clear()  # per pin for the process; tests start clean
    yield
    port._CLAIMED.clear()  # a failed test must not block the pin for the next one


class Clock:
    """Manual clock for the limit rules (the watchdog uses it too)."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _repo(root: Path, text: str = APPROVED_DOC) -> tuple[Path, str]:
    safety = root / "docs" / "safety"
    safety.mkdir(parents=True, exist_ok=True)
    raw = text.encode("utf-8")
    (safety / "ir-exposure.md").write_bytes(raw)  # bytes: no newline translation
    return root, hashlib.sha256(raw).hexdigest()


def _config(digest: str, **kw: object) -> IrConfig:
    data = {
        "enabled": True,
        "hardware_ready": True,
        "exposure_doc": "docs/safety/ir-exposure.md",
        "exposure_doc_sha256": digest,
    }
    data.update(kw)
    return IrConfig.from_mapping(data)


def _interlock(
    limits: IrLimits = HARD_LIMITS,
    clock: Clock | None = None,
    events: list | None = None,
    gpio: FakeGpio | None = None,
    faults: list | None = None,
) -> tuple[IrInterlock, FakeGpio]:
    gpio = gpio or FakeGpio()
    cfg = IrConfig(enabled=True, hardware_ready=True, exposure_doc_sha256=DIGEST, limits=limits)
    il = build_ir_interlock(
        cfg,
        gpio,
        REPO,
        on_event=None if events is None else (lambda n, f: events.append((n, f))),
        on_fault=None if faults is None else (lambda: faults.append(1)),
        approved=frozenset({DIGEST}),
        **({} if clock is None else {"clock": clock}),
    )
    return il, gpio


def _wait_until(cond, timeout: float = 3.0) -> bool:  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


# --- GPIO port -------------------------------------------------------------------------


@pytest.mark.parametrize("pin", [0, 2, 3, 14, 18, 40, -1, True, 17.0, "17", None])
def test_pins_outside_the_allow_list_are_refused_before_the_backend(pin: object) -> None:
    gpio = FakeGpio()
    with pytest.raises(PinNotAllowedError):
        GpioOutput(gpio, pin, IR_ENABLE_PINS)  # type: ignore[arg-type]
    assert gpio.claimed == set() and gpio.log == []


def test_each_role_has_its_own_pins() -> None:
    """Reviews: one shared allow-list let the stimulus LED code claim the IR pin."""
    assert IR_ENABLE_PINS == {17} and STIMULUS_PINS == {27}
    assert not IR_ENABLE_PINS & STIMULUS_PINS
    assert ALLOWED_OUTPUT_PINS == IR_ENABLE_PINS | STIMULUS_PINS
    with pytest.raises(PinNotAllowedError):
        GpioOutput(FakeGpio(), 17, STIMULUS_PINS)
    with pytest.raises(PinNotAllowedError):
        GpioOutput(FakeGpio(), 27, IR_ENABLE_PINS)
    with pytest.raises(PinNotAllowedError):
        GpioOutput(FakeGpio(), 17, frozenset({17, 4}))  # not a role's set
    with pytest.raises(IrSafetyError):
        IrConfig.from_mapping({"pin": 27})
    assert all(9 <= p <= 27 for p in ALLOWED_OUTPUT_PINS)  # pull-down at reset (A22)


def test_a_pin_is_claimed_once_per_process() -> None:
    first = GpioOutput(FakeGpio(), PIN, IR_ENABLE_PINS)
    with pytest.raises(GpioError, match="already claimed"):
        GpioOutput(FakeGpio(), PIN, IR_ENABLE_PINS)  # another backend object, same pin
    first.close()
    GpioOutput(FakeGpio(), PIN, IR_ENABLE_PINS).close()  # free again after close


def test_output_is_claimed_low_and_closed_low() -> None:
    gpio = FakeGpio()
    out = GpioOutput(gpio, PIN, IR_ENABLE_PINS)
    assert gpio.levels[PIN] is False and PIN in gpio.claimed
    out.on()
    assert gpio.levels[PIN] is True
    out.close()
    out.close()  # idempotent
    assert gpio.levels[PIN] is False and PIN not in gpio.claimed
    with pytest.raises(GpioError):
        out.on()


def test_close_releases_the_pin_even_when_the_write_fails() -> None:
    gpio = FakeGpio()
    out = GpioOutput(gpio, PIN, IR_ENABLE_PINS)
    gpio.fail_write = True
    with pytest.raises(GpioError):
        out.close()
    assert PIN not in gpio.claimed


def test_backend_errors_become_gpio_errors() -> None:
    with pytest.raises(GpioError):
        GpioOutput(FakeGpio(fail_claim=True), PIN, IR_ENABLE_PINS)
    gpio = FakeGpio()
    out = GpioOutput(gpio, PIN, IR_ENABLE_PINS)  # a failed claim left no process claim
    gpio.fail_write = True
    with pytest.raises(GpioError):
        out.on()
    with pytest.raises(TypeError):
        out.set(1)  # type: ignore[arg-type]
    gpio.fail_write = False
    out.close()


class FakeLgpio:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def gpiochip_open(self, chip: int) -> int:
        self.calls.append(("open", chip))
        return 7

    def gpio_claim_output(self, h: int, pin: int, level: int) -> int:
        self.calls.append(("claim", h, pin, level))
        return 0

    def gpio_write(self, h: int, pin: int, level: int) -> int:
        self.calls.append(("write", h, pin, level))
        return -1 if pin == 99 else 0

    def gpio_free(self, h: int, pin: int) -> int:
        self.calls.append(("free", h, pin))
        return 0

    def gpiochip_close(self, h: int) -> None:
        self.calls.append(("close", h))


def test_lgpio_backend_maps_calls_and_errors() -> None:
    lg = FakeLgpio()
    backend = LgpioBackend(chip=0, module=lg)
    out = GpioOutput(backend, PIN, IR_ENABLE_PINS)
    out.on()
    out.close()
    backend.close()
    assert lg.calls == [
        ("open", 0),
        ("claim", 7, 17, 0),
        ("write", 7, 17, 1),
        ("write", 7, 17, 0),
        ("free", 7, 17),
        ("close", 7),
    ]
    with pytest.raises(OSError):
        LgpioBackend(module=FakeLgpio()).write(99, True)


# --- limits ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_on_s": 5.1},
        {"max_duty": 0.3},
        {"window_s": 30.0},
        {"min_off_s": 0.5},
        {"watchdog_s": 1.0},
        {"max_session_s": 121.0},
        {"max_on_s": 0},
        {"max_on_s": float("nan")},
        {"max_on_s": True},
        {"window_s": 7200.0},
        {"max_on_s": 5.0, "max_duty": 0.05, "window_s": 60.0},  # one pulse > duty budget
    ],
)
def test_limits_can_only_be_stricter_than_the_hard_limits(kwargs: dict) -> None:
    with pytest.raises(IrSafetyError):
        IrLimits(**kwargs).check()


def test_stricter_limits_are_accepted() -> None:
    IrLimits(
        max_on_s=2.0, max_duty=0.1, window_s=120.0, min_off_s=5.0, watchdog_s=0.2, max_session_s=30
    ).check()


# --- config and the exposure document ----------------------------------------------------


def test_ir_is_off_by_default_and_config_alone_never_switches_it_on(tmp_path: Path) -> None:
    root, digest = _repo(tmp_path)
    ok = frozenset({digest})
    assert IrConfig.from_mapping(None).enabled is False
    with pytest.raises(IrSafetyError, match="disabled"):
        build_ir_interlock(IrConfig(), FakeGpio(), root, approved=ok)
    with pytest.raises(IrSafetyError, match="hardware"):
        build_ir_interlock(_config(digest, hardware_ready=False), FakeGpio(), root, approved=ok)
    gpio = FakeGpio()
    il = build_ir_interlock(_config(digest), gpio, root, approved=ok)
    try:
        assert il.state == "disarmed" and gpio.levels[PIN] is False  # still needs arm()
        with pytest.raises(IrSafetyError):
            il.pulse(1.0)
        assert gpio.on_time_s(PIN) == 0
    finally:
        il.close()


def test_the_interlock_can_not_be_built_around_the_checks() -> None:
    """Architecture review (high): the constructor skipped the document check."""
    out = GpioOutput(FakeGpio(), PIN, IR_ENABLE_PINS)
    try:
        with pytest.raises(IrSafetyError, match="build_ir_interlock"):
            IrInterlock(out, HARD_LIMITS, object())
    finally:
        out.close()


def test_the_document_hash_must_be_approved_in_the_code(tmp_path: Path) -> None:
    """Architecture review: config + one file edit must not be enough."""
    root, digest = _repo(tmp_path)
    assert APPROVED_EXPOSURE_SHA256 == frozenset()  # nothing approved yet (P6-T1)
    with pytest.raises(IrSafetyError, match="not approved in the code"):
        check_exposure_doc(_config(digest), root)  # the code's (empty) set
    assert check_exposure_doc(_config(digest), root, frozenset({digest})) == digest
    with pytest.raises(IrSafetyError, match="not approved in the code"):
        build_ir_interlock(_config(digest), FakeGpio(), root)


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("# IR\n\nStatus: TEMPLATE - not approved\n", "status line"),
        ("# IR\n\nno status line\n", "status line"),
        ("# IR\n\nStatus: approved-pending\n", "status line"),
        ("# IR\n\nStatus: approved\n", "status line"),  # no date and names
        ("# IR\nStatus: draft\nStatus: approved (2027-01-10, a b)\n", "status line"),
        (
            "# IR\n\nStatus: approved (2027-01-10, user + supervisor)\n\nI_e = _____\n",
            "placeholders",
        ),
    ],
)
def test_an_unapproved_document_is_refused(tmp_path: Path, text: str, match: str) -> None:
    root, digest = _repo(tmp_path, text)
    with pytest.raises(IrSafetyError, match=match):
        check_exposure_doc(_config(digest), root, frozenset({digest}))


def test_a_changed_document_or_missing_hash_is_refused(tmp_path: Path) -> None:
    root, digest = _repo(tmp_path)
    ok = frozenset({digest})
    with pytest.raises(IrSafetyError, match="not set"):
        check_exposure_doc(IrConfig(enabled=True, hardware_ready=True), root, ok)
    (root / "docs" / "safety" / "ir-exposure.md").write_bytes((APPROVED_DOC + "edit\n").encode())
    with pytest.raises(IrSafetyError, match="changed"):
        check_exposure_doc(_config(digest), root, ok)


@pytest.mark.parametrize(
    "data",
    [
        {"enabled": "yes"},
        {"pin": 18},
        {"pin": "17"},
        {"exposure_doc": "../secret.md"},
        {"exposure_doc": "/etc/passwd"},
        {"exposure_doc": "docs/other/ir.md"},
        {"exposure_doc": "docs/safety/ir.txt"},
        {"exposure_doc": "docs\\safety\\ir.md"},
        {"exposure_doc_sha256": "ABC"},
        {"limits": {"max_on_s": 60}},
        {"limits": {"bogus": 1}},
        {"limits": [1, 2]},
        {"unknown": 1},
        [1, 2],
    ],
)
def test_hostile_ir_config_is_refused(data: object) -> None:
    with pytest.raises(IrSafetyError):
        IrConfig.from_mapping(data)


def test_the_app_config_reads_the_ir_section() -> None:
    from iriskey.app.config import ConfigError, parse_config

    assert parse_config({}).ir.enabled is False
    cfg = parse_config({"ir": {"enabled": True, "limits": {"max_on_s": 2.0}}})
    assert cfg.ir.enabled and cfg.ir.limits.max_on_s == 2.0
    with pytest.raises(ConfigError, match="ir"):
        parse_config({"ir": {"limits": {"max_duty": 0.9}}})


def test_the_exposure_template_in_the_repo_is_not_approved() -> None:
    root = Path(__file__).resolve().parents[2]
    digest = hashlib.sha256((root / "docs" / "safety" / "ir-exposure.md").read_bytes()).hexdigest()
    with pytest.raises(IrSafetyError, match="not approved"):
        check_exposure_doc(_config(digest), root, frozenset({digest}))


# --- arm, limits, force-off ---------------------------------------------------------------


def test_arm_needs_the_exact_phrase() -> None:
    il, gpio = _interlock()
    try:
        with pytest.raises(IrSafetyError):
            il.arm("yes")
        assert il.state == "disarmed"
        il.arm(ARM_PHRASE)
        with pytest.raises(IrSafetyError):
            il.arm(ARM_PHRASE)  # only from disarmed
    finally:
        il.close()


@pytest.mark.parametrize("seconds", [0, -1, 5.01, float("inf"), float("nan"), True, "1"])
def test_a_pulse_longer_than_max_on_or_malformed_is_refused(seconds: object) -> None:
    events: list = []
    il, gpio = _interlock(events=events)
    try:
        il.arm(ARM_PHRASE)
        with pytest.raises(IrSafetyError):
            il.pulse(seconds)  # type: ignore[arg-type]
        assert gpio.levels[PIN] is False and il.state == "armed"
        assert _wait_until(lambda: bool(events) and events[-1][0] == "ir_refused")
    finally:
        il.close()


def test_rest_between_pulses_and_duty_cycle_are_enforced() -> None:
    clock = Clock()
    il, gpio = _interlock(clock=clock)
    try:
        il.arm(ARM_PHRASE)
        il.pulse(5.0)
        clock.t += 5.0
        il.heartbeat()
        assert _wait_until(lambda: not il.is_on)  # deadline
        with pytest.raises(IrSafetyError, match="min_off"):
            il.pulse(1.0)
        # Budget: 0.25 x 60 s = 15 s in any 60 s window.
        for _ in range(2):
            clock.t += 1.0
            il.pulse(5.0)
            clock.t += 5.0
            assert _wait_until(lambda: not il.is_on)
        assert il.on_time_in_window() == pytest.approx(15.0)
        clock.t += 1.0
        with pytest.raises(IrSafetyError, match="duty"):
            il.pulse(0.5)
        clock.t += 60.0  # the window moves on
        il.pulse(5.0)
        il.off()
    finally:
        il.close()


def test_an_early_off_counts_only_the_real_on_time_and_old_pulses_leave_the_window() -> None:
    clock = Clock()
    il, _ = _interlock(clock=clock)
    try:
        il.arm(ARM_PHRASE)
        il.pulse(5.0)
        clock.t += 1.0
        il.off()
        assert il.on_time_in_window() == pytest.approx(1.0)
        clock.t += 59.5  # half of that pulse is still in the 60 s window
        assert il.on_time_in_window() == pytest.approx(0.5)
        clock.t += 1.0
        assert il.on_time_in_window() == pytest.approx(0.0)
    finally:
        il.close()


def test_the_session_cap_limits_the_total_on_time() -> None:
    clock = Clock()
    limits = IrLimits(max_session_s=9.0)
    il, _ = _interlock(limits=limits, clock=clock)
    try:
        il.arm(ARM_PHRASE)
        il.pulse(5.0)
        clock.t += 5.0
        assert _wait_until(lambda: not il.is_on)
        clock.t += 100.0
        with pytest.raises(IrSafetyError, match="session"):
            il.pulse(5.0)  # 10 s > 9 s per session
        il.pulse(4.0)
        il.off()
    finally:
        il.close()


def test_the_deadline_switches_off_without_any_call() -> None:
    events: list = []
    il, gpio = _interlock(events=events)
    try:
        il.arm(ARM_PHRASE)
        il.pulse(0.3)  # shorter than the 0.5 s watchdog: the deadline ends it
        assert _wait_until(lambda: not il.is_on, timeout=2.0)
        assert gpio.levels[PIN] is False
        assert 0.25 <= gpio.on_time_s(PIN) <= 0.45
        assert _wait_until(lambda: ("ir_off", {"reason": "deadline"}) in events)
    finally:
        il.close()


def test_a_missing_heartbeat_switches_off_early() -> None:
    events: list = []
    il, gpio = _interlock(events=events)
    try:
        il.arm(ARM_PHRASE)
        il.pulse(5.0)  # the caller hangs: no heartbeat
        assert _wait_until(lambda: not il.is_on, timeout=2.0)
        assert gpio.on_time_s(PIN) < 1.0  # watchdog_s = 0.5
        assert _wait_until(lambda: ("ir_off", {"reason": "watchdog"}) in events)
    finally:
        il.close()


def test_only_the_arming_thread_may_pulse_or_keep_ir_alive() -> None:
    """Code review: a helper thread must not keep a hung main loop's IR on."""
    il, gpio = _interlock()
    errors: list[Exception] = []
    try:
        il.arm(ARM_PHRASE)

        def other() -> None:
            try:
                il.pulse(1.0)
            except IrSafetyError as exc:
                errors.append(exc)

        t = threading.Thread(target=other)
        t.start()
        t.join()
        assert errors and "arming_thread" in str(errors[0])
        il.pulse(5.0)
        stop = threading.Event()
        beats = threading.Thread(
            target=lambda: [il.heartbeat() for _ in iter(lambda: stop.wait(0.05), True)]
        )
        beats.start()
        assert _wait_until(lambda: not il.is_on, timeout=2.0)  # foreign beats ignored
        stop.set()
        beats.join()
        assert gpio.on_time_s(PIN) < 1.0
    finally:
        il.close()


def test_a_gpio_error_on_off_trips_reports_a_fault_and_keeps_retrying() -> None:
    """Code review (high): a failed off write was reported as ir_off and never retried."""
    events: list = []
    faults: list = []
    il, gpio = _interlock(events=events, faults=faults)
    il.arm(ARM_PHRASE)
    il.pulse(2.0)
    gpio.fail_write = True
    il.off()
    assert il.state == "tripped" and il.fault == "off_write" and not il.off_confirmed
    assert _wait_until(lambda: ("ir_fault", {"reason": "off_write"}) in events)
    assert ("ir_off", {"reason": "requested"}) not in events
    assert _wait_until(lambda: faults == [1])  # the app is told to end the process
    assert gpio.levels[PIN] is True  # honest: the pin may still be high
    time.sleep(0.3)
    assert gpio.levels[PIN] is True and not il.off_confirmed  # still failing, still trying
    gpio.fail_write = False
    assert _wait_until(lambda: il.off_confirmed, timeout=2.0)
    assert gpio.levels[PIN] is False
    assert _wait_until(lambda: ("ir_off", {"reason": "fault_retry"}) in events)
    with pytest.raises(IrSafetyError):
        il.pulse(1.0)
    with pytest.raises(IrSafetyError):
        il.arm(ARM_PHRASE)
    il.close()
    assert PIN not in gpio.claimed


def test_a_gpio_error_on_the_on_write_trips_and_ends_low() -> None:
    events: list = []
    il, gpio = _interlock(events=events)
    il.arm(ARM_PHRASE)
    gpio.fail_write = True
    with pytest.raises(IrSafetyError, match="error"):
        il.pulse(1.0)
    assert il.state == "tripped"
    gpio.fail_write = False
    assert _wait_until(lambda: il.off_confirmed, timeout=2.0)
    assert gpio.levels[PIN] is False
    il.close()


class InterruptingGpio(FakeGpio):
    """The on write succeeds, then a KeyboardInterrupt arrives (before the state)."""

    def write(self, pin: int, level: bool) -> None:
        super().write(pin, level)
        if level:
            raise KeyboardInterrupt


def test_an_interrupt_right_after_the_on_write_leaves_ir_off() -> None:
    """Code review: state was set after the write; an interrupt left IR on, unwatched."""
    il, gpio = _interlock(gpio=InterruptingGpio())
    il.arm(ARM_PHRASE)
    with pytest.raises(KeyboardInterrupt):
        il.pulse(5.0)
    assert gpio.levels[PIN] is False and il.state == "armed"
    il.close()


def test_disarm_and_close_force_off_and_release() -> None:
    events: list = []
    il, gpio = _interlock(events=events)
    il.arm(ARM_PHRASE)
    il.pulse(3.0)
    il.disarm()
    assert gpio.levels[PIN] is False and il.state == "disarmed"
    il.arm(ARM_PHRASE)
    time.sleep(1.05)  # min_off_s with the real clock
    il.pulse(3.0)
    il.close()
    il.close()
    assert gpio.levels[PIN] is False and PIN not in gpio.claimed and il.state == "closed"
    assert [e[1]["reason"] for e in events if e[0] == "ir_off"] == ["disarm", "close"]


def test_a_broken_event_sink_never_blocks_the_off_path() -> None:
    def sink(name: str, fields: object) -> None:
        raise RuntimeError("sink down")

    gpio = FakeGpio()
    cfg = IrConfig(enabled=True, hardware_ready=True, exposure_doc_sha256=DIGEST)
    il = build_ir_interlock(cfg, gpio, REPO, on_event=sink, approved=frozenset({DIGEST}))
    il.arm(ARM_PHRASE)
    il.pulse(1.0)
    il.off()
    assert gpio.levels[PIN] is False
    il.close()


def test_events_are_delivered_outside_the_lock() -> None:
    """Reviews: a sink that calls back into the interlock (or blocks) must not stall the
    watchdog; close() from the watchdog thread's ir_off callback must not deadlock."""
    holder: list[IrInterlock] = []
    seen: list[str] = []

    def sink(name: str, fields: object) -> None:
        seen.append(name)
        if name == "ir_off":
            holder[0].close()  # re-enters the interlock from the watchdog thread

    gpio = FakeGpio()
    cfg = IrConfig(enabled=True, hardware_ready=True, exposure_doc_sha256=DIGEST)
    il = build_ir_interlock(cfg, gpio, REPO, on_event=sink, approved=frozenset({DIGEST}))
    holder.append(il)
    il.arm(ARM_PHRASE)
    il.pulse(0.2)
    assert _wait_until(lambda: il.state == "closed", timeout=3.0)
    assert gpio.levels[PIN] is False and "ir_off" in seen


def test_a_failed_build_never_leaves_the_pin_claimed(monkeypatch: pytest.MonkeyPatch) -> None:
    import iriskey.safety.ir as ir

    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("thread start failed")

    monkeypatch.setattr(ir.IrInterlock, "__init__", boom)
    gpio = FakeGpio()
    cfg = IrConfig(enabled=True, hardware_ready=True, exposure_doc_sha256=DIGEST)
    with pytest.raises(RuntimeError):
        build_ir_interlock(cfg, gpio, REPO, approved=frozenset({DIGEST}))
    assert PIN not in gpio.claimed and PIN not in port._CLAIMED


def test_the_token_is_private_to_the_factory() -> None:
    assert type(_TOKEN).__name__ == "_Approval"


# --- process exit: crash, exit, SIGTERM -----------------------------------------------------

CHILD = textwrap.dedent(
    """
    import signal, sys, time
    from pathlib import Path
    from iriskey.safety.ir import ARM_PHRASE, IrConfig, build_ir_interlock

    class FileGpio:  # records levels in a file the parent reads after the child ends
        def __init__(self, path):
            self.path = path
        def claim_output(self, pin, level):
            self.write(pin, level)
        def write(self, pin, level):
            with open(self.path, "a") as f:
                f.write(f"{int(level)}\\n")
        def release(self, pin):
            with open(self.path, "a") as f:
                f.write("released\\n")

    signal.signal(signal.SIGTERM, lambda *a: sys.exit(143))  # entrypoint policy (A7)
    levels, repo, digest, mode = sys.argv[1:5]
    cfg = IrConfig(enabled=True, hardware_ready=True, exposure_doc_sha256=digest)
    il = build_ir_interlock(cfg, FileGpio(levels), Path(repo), approved=frozenset({digest}))
    il.arm(ARM_PHRASE)
    il.pulse(5.0)
    print("on", flush=True)
    if mode == "crash":
        raise RuntimeError("boom")
    if mode == "exit":
        sys.exit(0)
    while True:
        il.heartbeat()
        time.sleep(0.05)
    """
)


@pytest.mark.parametrize("mode", ["crash", "exit", "sigterm"])
def test_ir_is_forced_off_when_the_process_ends(tmp_path: Path, mode: str) -> None:
    if mode == "sigterm" and os.name != "posix":
        pytest.skip("SIGTERM to a child: POSIX only")
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    levels = tmp_path / "levels.txt"
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    proc = subprocess.Popen(  # noqa: S603 - fixed interpreter and test script
        [sys.executable, str(script), str(levels), str(REPO), DIGEST, mode],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == b"on"
    if mode == "sigterm":
        proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=10)
    lines = levels.read_text().split()
    assert lines[:2] == ["0", "1"]  # claimed low, then on
    assert lines[-2:] == ["0", "released"]  # forced off, then released


def test_a_blocking_event_sink_never_delays_the_off() -> None:
    """Sprint 11 review: the watchdog called the sink itself; a blocked sink kept IR on."""
    release = threading.Event()
    gpio = FakeGpio()
    cfg = IrConfig(enabled=True, hardware_ready=True, exposure_doc_sha256=DIGEST)
    il = build_ir_interlock(
        cfg, gpio, REPO, on_event=lambda n, f: release.wait(10), approved=frozenset({DIGEST})
    )
    try:
        il.arm(ARM_PHRASE)
        il.pulse(0.2)  # the sink blocks on ir_on
        assert _wait_until(lambda: not il.is_on, timeout=1.5)
        assert gpio.levels[PIN] is False and gpio.on_time_s(PIN) < 0.4
    finally:
        release.set()
        il.close()


# --- ISSUE-068: the limits hold for the process, not for one interlock object ------------


def _pulse_once(clock: Clock, seconds: float, gpio: FakeGpio | None = None) -> None:
    """Build, arm, pulse for ``seconds``, close: what a loop over sessions would do."""
    il, _ = _interlock(clock=clock, gpio=gpio)
    try:
        il.arm(ARM_PHRASE)
        il.pulse(seconds)
        clock.t += seconds
        il.off()
    finally:
        il.close()


def test_rebuilding_the_interlock_does_not_reset_the_rest_time_or_the_duty() -> None:
    clock = Clock()
    _pulse_once(clock, 5.0)
    with pytest.raises(IrSafetyError, match="min_off"):
        _pulse_once(clock, 5.0)
    on = 5.0
    refused = ""
    start = clock.t - 5.0
    for _ in range(40):
        clock.t += HARD_LIMITS.min_off_s
        try:
            _pulse_once(clock, 5.0)
        except IrSafetyError as exc:
            refused = str(exc)
            break
        on += 5.0
    assert "duty" in refused and clock.t - start < HARD_LIMITS.window_s
    assert on <= HARD_LIMITS.max_duty * HARD_LIMITS.window_s


def test_rebuilding_the_interlock_does_not_reset_the_session_time() -> None:
    clock = Clock()
    on = 0.0
    with pytest.raises(IrSafetyError, match="session"):
        for _ in range(100):
            _pulse_once(clock, 5.0)
            on += 5.0
            clock.t += HARD_LIMITS.window_s  # the duty window is empty again
    assert on == HARD_LIMITS.max_session_s


def test_ir_that_stays_on_after_a_failed_off_write_is_counted() -> None:
    clock = Clock()
    il, gpio = _interlock(clock=clock)
    il.arm(ARM_PHRASE)
    il.pulse(1.0)
    gpio.fail_write = True
    il.off()  # fails: tripped, the light may still be on
    assert il.state == "tripped" and not il.off_confirmed
    clock.t += 7.0
    gpio.fail_write = False
    assert _wait_until(lambda: il.off_confirmed)
    il.close()
    again, _ = _interlock(clock=clock)
    assert again.on_time_in_window() == pytest.approx(7.0, abs=0.1)
    again.close()


def test_a_failed_on_write_counts_until_the_off_write_works() -> None:
    clock = Clock()
    il, gpio = _interlock(clock=clock)
    il.arm(ARM_PHRASE)
    gpio.fail_write = True
    with pytest.raises(IrSafetyError):
        il.pulse(1.0)
    clock.t += 3.0
    gpio.fail_write = False
    assert _wait_until(lambda: il.off_confirmed)
    il.close()
    again, _ = _interlock(clock=clock)
    assert again.on_time_in_window() == pytest.approx(3.0, abs=0.1)
    again.close()


# --- S15-P5: questions for planning. They must agree with what ``pulse`` really allows ------


def test_the_interlock_says_how_long_to_wait_and_is_right() -> None:
    """At the moment that ``wait_s`` names the pulse is allowed, and just before it is not."""
    import random

    rng = random.Random(5)  # noqa: S311 - a test
    for _ in range(40):
        ir_module._HISTORY.clear()
        clock = Clock()
        il, _ = _interlock(clock=clock)
        il.arm(ARM_PHRASE)
        for _ in range(rng.randint(0, 6)):
            wait = il.wait_s(length := rng.uniform(0.5, 5.0))
            clock.t += wait + rng.uniform(0.001, 3.0)
            il.pulse(length)
            clock.t += rng.uniform(0.1, length)
            il.off()
        asked = rng.uniform(0.5, 5.0)
        wait = il.wait_s(asked)
        if wait > 0.02:
            clock.t += wait - 0.01
            with pytest.raises(IrSafetyError):
                il.pulse(asked)
            clock.t += 0.01
        clock.t += 1e-6
        il.pulse(asked)
        il.close()


def test_the_interlock_says_how_much_light_is_left() -> None:
    clock = Clock()
    il, _ = _interlock(clock=clock)
    assert il.wait_s(1.0) == float("inf")  # not armed
    il.arm(ARM_PHRASE)
    assert (il.left_s(), il.wait_s(5.0), il.remaining_s(), il.session_s) == (15.0, 0.0, 0.0, 0.0)
    il.pulse(5.0)
    clock.t += 2.0
    assert il.remaining_s() == pytest.approx(3.0) and il.left_s() == pytest.approx(13.0)
    assert il.wait_s(1.0) == float("inf")  # one pulse at a time
    il.off()
    assert (il.remaining_s(), il.session_s) == (0.0, pytest.approx(2.0))
    assert il.wait_s(5.0) == pytest.approx(1.0)  # the rest
    assert il.wait_s(5.1) == float("inf")  # longer than any pulse may be
    il.close()


def test_the_interlock_says_when_the_session_is_used_up() -> None:
    clock = Clock()
    il, _ = _interlock(limits=IrLimits(max_session_s=6.0), clock=clock)
    il.arm(ARM_PHRASE)
    il.pulse(4.0)
    clock.t += 4.0
    il.off()
    clock.t += 100.0
    assert il.left_s() == pytest.approx(2.0)
    assert il.wait_s(3.0) == float("inf") and il.wait_s(2.0) == 0.0
    il.close()
