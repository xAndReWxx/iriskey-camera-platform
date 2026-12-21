"""Sprint 11: stimulus controller (P8-T1), PLR curve and features (P8-T2), liveness rule
skeleton (P8-T3). Evidence: synthetic (fake GPIO, synthetic PLR curves)."""

from __future__ import annotations

import threading
import time

import pytest

from fixtures.synth_plr import PlrParams, make_plr
from iriskey.gpio import port
from iriskey.gpio.fake import FakeGpio
from iriskey.gpio.port import IR_ENABLE_PINS, GpioOutput, PinNotAllowedError
from iriskey.stimulus.controller import (
    MAX_FLASHES,
    MIN_ONSET_INTERVAL_S,
    StimulusController,
    StimulusError,
    build_stimulus,
)
from iriskey.vision.liveness import Calibration, evaluate
from iriskey.vision.plr import PlrError, features

LED = 27


@pytest.fixture(autouse=True)
def _no_leaked_claims() -> None:
    yield
    port._CLAIMED.clear()


class Clock:
    def __init__(self) -> None:
        self.ns = 10**12

    def __call__(self) -> int:
        return self.ns

    def advance(self, seconds: float) -> None:
        self.ns += int(seconds * 1e9)


def _wait(cond, timeout: float = 3.0) -> bool:  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


# --- P8-T1 stimulus controller -----------------------------------------------------------


def test_the_stimulus_uses_only_its_own_pin() -> None:
    with pytest.raises(PinNotAllowedError):
        build_stimulus(FakeGpio(), pin=17)  # the IR pin
    out = GpioOutput(FakeGpio(), 17, IR_ENABLE_PINS)
    try:
        with pytest.raises(StimulusError):
            StimulusController(out)
    finally:
        out.close()


def test_a_flash_switches_off_by_itself_and_returns_its_onset() -> None:
    events: list = []
    gpio = FakeGpio()
    s = build_stimulus(gpio, on_event=lambda n, f: events.append((n, f)))
    try:
        before = time.monotonic_ns()
        onset = s.flash(0.2)
        assert before <= onset <= time.monotonic_ns()
        assert gpio.levels[LED] is True
        assert _wait(lambda: not s.is_on)
        assert gpio.levels[LED] is False
        assert 0.15 <= gpio.on_time_s(LED) <= 0.35
        assert ("stimulus_on", {"flash_ms": 200}) in events
        assert _wait(lambda: ("stimulus_off", {"reason": "end"}) in events)
        assert s.onsets_ns == [onset]
    finally:
        s.close()


def test_flashing_at_3_hz_or_faster_is_refused() -> None:
    clock = Clock()
    s = build_stimulus(FakeGpio(), clock_ns=clock)
    try:
        s.flash(0.05)
        clock.advance(0.06)
        assert _wait(lambda: not s.is_on)
        clock.advance(1 / 3 - 0.06)  # exactly 3 Hz
        with pytest.raises(StimulusError, match="rate"):
            s.flash(0.05)
        clock.advance(MIN_ONSET_INTERVAL_S)
        s.flash(0.05)
        s.off()
    finally:
        s.close()


@pytest.mark.parametrize("seconds", [0.0, 0.01, 1.01, float("nan"), True, "0.2"])
def test_flash_length_is_limited(seconds: object) -> None:
    s = build_stimulus(FakeGpio())
    try:
        with pytest.raises(StimulusError):
            s.flash(seconds)  # type: ignore[arg-type]
    finally:
        s.close()


def test_session_and_on_fraction_limits() -> None:
    clock = Clock()
    s = build_stimulus(FakeGpio(), clock_ns=clock)
    try:
        for _ in range(3):  # 3 x 1 s = 30 % of 10 s
            s.flash(1.0)
            clock.advance(1.0)
            assert _wait(lambda: not s.is_on)
            clock.advance(0.5)
        with pytest.raises(StimulusError, match="on_fraction"):
            s.flash(0.5)
        clock.advance(20.0)
        for _ in range(MAX_FLASHES - 3):
            s.flash(0.02)
            clock.advance(0.03)
            assert _wait(lambda: not s.is_on)
            clock.advance(0.5)
        with pytest.raises(StimulusError, match="max_flashes"):
            s.flash(0.02)
    finally:
        s.close()


def test_the_limits_are_not_configurable() -> None:
    import inspect

    sig = inspect.signature(build_stimulus)
    assert set(sig.parameters) == {"backend", "pin", "on_event", "clock_ns"}
    sig = inspect.signature(StimulusController)
    assert set(sig.parameters) == {"output", "on_event", "clock_ns"}


def test_a_gpio_error_stops_the_stimulus_for_good() -> None:
    events: list = []
    gpio = FakeGpio()
    s = build_stimulus(gpio, on_event=lambda n, f: events.append((n, f)))
    s.flash(0.5)
    gpio.fail_write = True
    s.off()
    assert s.state == "stopped" and ("stimulus_fault", {"reason": "off_write"}) in events
    gpio.fail_write = False
    with pytest.raises(StimulusError):
        s.flash(0.1)
    s.close()


def test_close_switches_the_led_off_and_releases_it() -> None:
    gpio = FakeGpio()
    s = build_stimulus(gpio)
    s.flash(1.0)
    s.close()
    assert gpio.levels[LED] is False and LED not in gpio.claimed and s.state == "closed"


def test_flash_from_two_threads_is_serialised() -> None:
    s = build_stimulus(FakeGpio())
    results: list[object] = []

    def go() -> None:
        try:
            results.append(s.flash(0.1))
        except StimulusError as exc:
            results.append(exc)

    threads = [threading.Thread(target=go) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    s.close()
    assert sum(isinstance(r, int) for r in results) == 1  # the others: state or rate


# --- P8-T2 PLR features --------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        PlrParams(),
        PlrParams(bpd=6.5, ca=1.8, l0=0.25, tc=0.7, tr=1.2, seed=1),
        PlrParams(bpd=3.5, ca=0.6, l0=0.18, tc=0.5, tr=0.8, seed=2),
        PlrParams(fps=120.0, seed=3),
        PlrParams(blinks=((1.8, 0.15),), seed=4),  # a short blink during re-dilation
    ],
)
def test_features_are_recovered_within_tolerance(params: PlrParams) -> None:
    ts, d, truth = make_plr(params)
    f = features(ts, d, params.onset_ns)
    assert f.bpd == pytest.approx(truth["bpd"], abs=0.03)
    assert f.ca == pytest.approx(truth["ca"], rel=0.06)
    assert f.ca_bpd == pytest.approx(truth["ca_bpd"], rel=0.06)
    assert f.lat == pytest.approx(truth["lat"], abs=0.03)
    assert f.cv == pytest.approx(truth["cv"], rel=0.15)
    assert f.t63 == pytest.approx(truth["t63"], rel=0.1)
    assert f.coverage > 0.9


def test_no_reflex_gives_no_constriction() -> None:
    ts, d, _ = make_plr(PlrParams(ca=0.0, seed=5))
    f = features(ts, d, PlrParams().onset_ns)
    assert f.ca < 0.08 and f.ca_bpd < 0.02


@pytest.mark.parametrize("bad", ["backwards", "repeated"])
def test_non_monotonic_timestamps_invalidate_the_attempt(bad: str) -> None:
    ts, d, _ = make_plr(PlrParams())
    ts = list(ts)
    if bad == "backwards":
        ts[100], ts[101] = ts[101], ts[100]
    else:
        ts[100] = ts[99]
    with pytest.raises(PlrError, match="strictly increase"):
        features(ts, d, PlrParams().onset_ns)


def test_a_long_blink_or_missing_window_invalidates_the_attempt() -> None:
    p = PlrParams(blinks=((0.2, 0.6),))
    ts, d, _ = make_plr(p)
    with pytest.raises(PlrError, match="gap"):
        features(ts, d, p.onset_ns)
    short = PlrParams(end=2.0)
    ts, d, _ = make_plr(short)
    with pytest.raises(PlrError, match="cover"):
        features(ts, d, short.onset_ns)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda ts, d: (ts[:5], d[:5]),
        lambda ts, d: (ts, d[:-1]),
        lambda ts, d: (ts, [None] * len(d)),
        lambda ts, d: (ts, [80.0] * len(d)),  # not a pupil
    ],
)
def test_malformed_inputs_are_refused(mutate) -> None:  # type: ignore[no-untyped-def]
    ts, d, _ = make_plr(PlrParams())
    ts2, d2 = mutate(list(ts), list(d))
    with pytest.raises(PlrError):
        features(ts2, d2, PlrParams().onset_ns)


def test_a_single_wild_sample_does_not_fake_a_reflex() -> None:
    p = PlrParams(ca=0.0, seed=6)
    ts, d, _ = make_plr(p)
    d = list(d)
    d[80] = 1.5  # one bad detection right after the onset
    f = features(ts, d, p.onset_ns)
    assert f.ca < 0.1


# --- P8-T3 liveness skeleton ----------------------------------------------------------------


def _feat(**kw: object):  # type: ignore[no-untyped-def]
    ts, d, _ = make_plr(PlrParams(**kw))  # type: ignore[arg-type]
    return features(ts, d, PlrParams().onset_ns)


def test_without_a_calibration_liveness_never_passes() -> None:
    result = evaluate(_feat(), None)
    assert result.decision == "not_calibrated" and not result.passed
    assert evaluate(None, None).decision == "invalid"


def test_rules_with_a_test_calibration() -> None:
    cal = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/test.md")
    assert evaluate(_feat(), cal).passed
    flat = evaluate(_feat(ca=0.0), cal)
    assert flat.decision == "not_live" and "no_constriction" in flat.reasons
    late = evaluate(_feat(l0=0.9), cal)
    assert "latency" in late.reasons
    assert set(late.event_fields()) == {"decision", "reasons"}


@pytest.mark.parametrize(
    "kw",
    [
        {"ca_bpd_min": 1.5},
        {"lat_min_s": 0.7, "lat_max_s": 0.6},
        {"subjects": 0},
        {"attempts": 0},
        {"source": "somewhere.md"},
        {"cv_min_mm_s": float("nan")},
    ],
)
def test_bad_calibrations_are_refused(kw: dict) -> None:
    base = dict(
        ca_bpd_min=0.08,
        lat_min_s=0.1,
        lat_max_s=0.6,
        cv_min_mm_s=0.5,
        subjects=1,
        attempts=5,
        source="docs/reports/x.md",
    )
    base.update(kw)
    with pytest.raises(ValueError):
        Calibration(**base)  # type: ignore[arg-type]


CHILD = """
import signal, sys, time
from iriskey.stimulus.controller import build_stimulus

class FileGpio:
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
s = build_stimulus(FileGpio(sys.argv[1]))
s.flash(1.0)
print("on", flush=True)
if sys.argv[2] == "crash":
    raise RuntimeError("boom")
time.sleep(30)
"""


@pytest.mark.parametrize("mode", ["crash", "sigterm"])
def test_the_led_is_off_when_the_process_ends(tmp_path, mode: str) -> None:  # type: ignore[no-untyped-def]
    import os
    import signal
    import subprocess
    import sys
    from pathlib import Path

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
    assert proc.stdout is not None and proc.stdout.readline().strip() == b"on"
    if mode == "sigterm":
        proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=10)
    lines = levels.read_text().split()
    assert lines[:2] == ["0", "1"] and lines[-2:] == ["0", "released"]
