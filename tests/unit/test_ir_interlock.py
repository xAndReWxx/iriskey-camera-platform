"""Sprint 8: software IR interlock and GPIO port (P6 gate). Evidence: synthetic (fake
GPIO; no GPIO output on the real Pi, no IR light).

Every rule of ``iriskey.safety.ir`` has a test: never by config alone, run-time arm,
hard limits (max on-time, duty, rest), deadline and watchdog force-off, GPIO errors
trip, close/exit/crash/SIGTERM force off, pin allow-list.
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

from iriskey.gpio.fake import FakeGpio
from iriskey.gpio.lgpio_backend import LgpioBackend
from iriskey.gpio.port import ALLOWED_OUTPUT_PINS, GpioError, GpioOutput, PinNotAllowedError
from iriskey.safety.ir import (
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
APPROVED_DOC = "# IR exposure\n\nStatus: approved (2027-01-10, user + supervisor)\n"


class Clock:
    """Manual clock for the limit rules (the watchdog uses it too)."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _interlock(
    limits: IrLimits = HARD_LIMITS, clock: Clock | None = None, events: list | None = None
) -> tuple[IrInterlock, FakeGpio]:
    gpio = FakeGpio()
    sink = None if events is None else (lambda name, fields: events.append((name, fields)))
    kwargs = {} if clock is None else {"clock": clock}
    il = IrInterlock(GpioOutput(gpio, PIN), limits, on_event=sink, **kwargs)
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
        GpioOutput(gpio, pin)  # type: ignore[arg-type]
    assert gpio.claimed == set() and gpio.log == []


def test_allowed_pins_are_pulled_down_at_reset() -> None:
    # A22: BCM 9-27 have a pull-down at reset on the Pi 4; 0-8 a pull-up (never allowed).
    assert ALLOWED_OUTPUT_PINS == {17, 27}
    assert all(9 <= p <= 27 for p in ALLOWED_OUTPUT_PINS)


def test_output_is_claimed_low_and_closed_low() -> None:
    gpio = FakeGpio()
    out = GpioOutput(gpio, PIN)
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
    out = GpioOutput(gpio, PIN)
    gpio.fail_write = True
    with pytest.raises(GpioError):
        out.close()
    assert PIN not in gpio.claimed


def test_backend_errors_become_gpio_errors() -> None:
    with pytest.raises(GpioError):
        GpioOutput(FakeGpio(fail_claim=True), PIN)
    gpio = FakeGpio()
    out = GpioOutput(gpio, PIN)
    gpio.fail_write = True
    with pytest.raises(GpioError):
        out.on()
    with pytest.raises(TypeError):
        out.set(1)  # type: ignore[arg-type]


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
    out = GpioOutput(backend, PIN)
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
    IrLimits(max_on_s=2.0, max_duty=0.1, window_s=120.0, min_off_s=5.0, watchdog_s=0.2).check()


# --- config and the exposure document ----------------------------------------------------


def _repo(tmp_path: Path, text: str = APPROVED_DOC) -> tuple[Path, str]:
    safety = tmp_path / "docs" / "safety"
    safety.mkdir(parents=True)
    raw = text.encode("utf-8")
    (safety / "ir-exposure.md").write_bytes(raw)  # bytes: no newline translation
    return tmp_path, hashlib.sha256(raw).hexdigest()


def _config(digest: str, **kw: object) -> IrConfig:
    data = {
        "enabled": True,
        "hardware_ready": True,
        "exposure_doc": "docs/safety/ir-exposure.md",
        "exposure_doc_sha256": digest,
    }
    data.update(kw)
    return IrConfig.from_mapping(data)


def test_ir_is_off_by_default_and_config_alone_never_switches_it_on(tmp_path: Path) -> None:
    root, digest = _repo(tmp_path)
    assert IrConfig.from_mapping(None).enabled is False
    with pytest.raises(IrSafetyError, match="disabled"):
        build_ir_interlock(IrConfig(), FakeGpio(), root)
    with pytest.raises(IrSafetyError, match="hardware"):
        build_ir_interlock(_config(digest, hardware_ready=False), FakeGpio(), root)
    gpio = FakeGpio()
    il = build_ir_interlock(_config(digest), gpio, root)
    try:
        assert il.state == "disarmed" and gpio.levels[PIN] is False  # still needs arm()
        with pytest.raises(IrSafetyError):
            il.pulse(1.0)
        assert gpio.on_time_s(PIN) == 0
    finally:
        il.close()


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("# IR\n\nStatus: TEMPLATE - not approved\n", "not approved"),
        ("# IR\n\nno status line\n", "not approved"),
    ],
)
def test_an_unapproved_document_is_refused(tmp_path: Path, text: str, match: str) -> None:
    root, digest = _repo(tmp_path, text)
    with pytest.raises(IrSafetyError, match=match):
        check_exposure_doc(_config(digest), root)


def test_a_changed_document_or_missing_hash_is_refused(tmp_path: Path) -> None:
    root, digest = _repo(tmp_path)
    with pytest.raises(IrSafetyError, match="not set"):
        check_exposure_doc(IrConfig(enabled=True, hardware_ready=True), root)
    (root / "docs" / "safety" / "ir-exposure.md").write_bytes((APPROVED_DOC + "edit\n").encode())
    with pytest.raises(IrSafetyError, match="changed"):
        check_exposure_doc(_config(digest), root)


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
        check_exposure_doc(_config(digest), root)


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
        assert events[-1][0] == "ir_refused"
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


def test_the_deadline_switches_off_without_any_call() -> None:
    events: list = []
    il, gpio = _interlock(events=events)
    try:
        il.arm(ARM_PHRASE)
        il.pulse(0.3)
        threading.Thread(
            target=lambda: [il.heartbeat() or time.sleep(0.05) for _ in range(20)]
        ).start()
        assert _wait_until(lambda: not il.is_on, timeout=2.0)
        assert gpio.levels[PIN] is False
        assert 0.25 <= gpio.on_time_s(PIN) <= 0.6
        assert ("ir_off", {"reason": "deadline"}) in events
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
        assert ("ir_off", {"reason": "watchdog"}) in events
    finally:
        il.close()


def test_a_gpio_error_trips_the_interlock_for_good() -> None:
    il, gpio = _interlock()
    il.arm(ARM_PHRASE)
    il.pulse(2.0)
    gpio.fail_write = True
    il.off()
    assert il.state == "tripped"
    gpio.fail_write = False
    with pytest.raises(IrSafetyError):
        il.pulse(1.0)
    with pytest.raises(IrSafetyError):
        il.arm(ARM_PHRASE)
    il.close()
    assert PIN not in gpio.claimed


def test_disarm_and_close_force_off_and_release() -> None:
    events: list = []
    il, gpio = _interlock(events=events)
    il.arm(ARM_PHRASE)
    il.pulse(3.0)
    il.disarm()
    assert gpio.levels[PIN] is False and il.state == "disarmed"
    il.arm(ARM_PHRASE)
    clock_skip = time.monotonic() + 1.05
    while time.monotonic() < clock_skip:  # min_off_s with the real clock
        time.sleep(0.05)
    il.pulse(3.0)
    il.close()
    il.close()
    assert gpio.levels[PIN] is False and PIN not in gpio.claimed and il.state == "closed"
    assert [e[1]["reason"] for e in events if e[0] == "ir_off"] == ["disarm", "close"]


def test_a_broken_event_sink_never_blocks_the_off_path() -> None:
    def sink(name: str, fields: object) -> None:
        raise RuntimeError("sink down")

    gpio = FakeGpio()
    il = IrInterlock(GpioOutput(gpio, PIN), on_event=sink)
    il.arm(ARM_PHRASE)
    il.pulse(1.0)
    il.off()
    assert gpio.levels[PIN] is False
    il.close()


# --- process exit: crash, exit, SIGTERM -----------------------------------------------------

CHILD = textwrap.dedent(
    """
    import os, signal, sys, time
    from iriskey.gpio.port import GpioOutput
    from iriskey.safety.ir import ARM_PHRASE, IrInterlock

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
    il = IrInterlock(GpioOutput(FileGpio(sys.argv[1]), 17))
    il.arm(ARM_PHRASE)
    il.pulse(5.0)
    print("on", flush=True)
    mode = sys.argv[2]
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
        [sys.executable, str(script), str(levels), mode],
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
