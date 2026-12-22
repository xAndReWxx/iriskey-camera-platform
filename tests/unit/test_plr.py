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
    import iriskey.stimulus.controller as ctl

    ctl._HISTORY.clear()  # per-pin history lives for the process; tests start clean
    yield
    port._CLAIMED.clear()
    ctl._HISTORY.clear()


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

    limits = {"FLASH_MAX_S", "MIN_ONSET_INTERVAL_S", "MAX_FLASHES", "MAX_ON_FRACTION"}
    for fn in (build_stimulus, StimulusController):
        names = set(inspect.signature(fn).parameters)
        assert names <= {"backend", "pin", "output", "on_event", "results", "clock_ns"}
        assert not {n.lower() for n in limits} & names


def test_a_gpio_error_stops_the_stimulus_for_good() -> None:
    events: list = []
    gpio = FakeGpio()
    s = build_stimulus(gpio, on_event=lambda n, f: events.append((n, f)))
    s.flash(0.5)
    gpio.fail_write = True
    s.off()
    assert s.state == "stopped"
    assert _wait(lambda: ("stimulus_fault", {"reason": "off_write"}) in events)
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


@pytest.mark.parametrize("fps", [30.0, 60.0])
@pytest.mark.parametrize("ca", [0.4, 1.2, 2.0])
def test_a_shorter_window_changes_nothing_that_the_rules_use(fps: float, ca: float) -> None:
    """S15-P5: with infrared the light ends 1.75 s after the flash. The re-dilation is then
    not measured; size, latency and speed of the reflex are the same."""
    params = PlrParams(bpd=5.0, ca=ca, fps=fps)
    (ts, d, _), onset = make_plr(params), params.onset_ns
    n = sum(t <= onset + 1_700_000_000 for t in ts)
    long, short = features(ts, d, onset), features(ts[:n], d[:n], onset, window_s=1.5)
    for name in ("bpd", "ca", "ca_bpd", "lat", "cv", "jump"):
        assert getattr(short, name) == pytest.approx(getattr(long, name), abs=1e-6), name
    with pytest.raises(PlrError):  # the long window needs the long recording
        features(ts[:n], d[:n], onset)
    for wrong in (0.5, 1.4, 4.1):
        with pytest.raises(ValueError, match="window_s"):
            features(ts, d, onset, window_s=wrong)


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


WINDOW = (0, 10**12)


def test_rules_with_a_test_calibration() -> None:
    cal = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/test.md")
    assert evaluate(_feat(), cal, WINDOW).passed
    assert evaluate(_feat(), cal).decision == "invalid"  # no frame window: not bound
    flat = evaluate(_feat(ca=0.0), cal, WINDOW)
    assert flat.decision == "not_live" and "no_constriction" in flat.reasons
    late = evaluate(_feat(l0=0.9), cal, WINDOW)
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
for _ in range(600):  # short sleeps, like the runner's 0.2 s poll: a signal that lands just
    time.sleep(0.05)  # before one long sleep is seen only at its end (ISSUE-079)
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


# --- Sprint 11 review fixes ----------------------------------------------------------------


def test_the_rate_limit_holds_across_rebuilt_controllers() -> None:
    """Code review: build/flash/close loops started with an empty history."""
    gpio = FakeGpio()
    s = build_stimulus(gpio)
    s.flash(0.02)
    s.close()
    again = build_stimulus(gpio)
    try:
        with pytest.raises(StimulusError, match="rate"):
            again.flash(0.02)
    finally:
        again.close()


def test_a_blocking_event_sink_never_keeps_the_led_on() -> None:
    release = threading.Event()
    gpio = FakeGpio()
    s = build_stimulus(gpio, on_event=lambda n, f: release.wait(10))
    try:
        s.flash(0.1)
        assert _wait(lambda: not s.is_on, timeout=1.0)
        assert gpio.levels[LED] is False and gpio.on_time_s(LED) < 0.3
    finally:
        release.set()
        s.close()


def test_onsets_go_to_the_results_channel() -> None:
    from iriskey.core.results import ResultsChannel

    results = ResultsChannel()
    results.lane("stimulus_onset")
    s = build_stimulus(FakeGpio(), results=results)
    try:
        onset = s.flash(0.05)
        assert results.drain("stimulus_onset") == [(onset, 50)]
    finally:
        s.close()


def test_nan_features_never_pass() -> None:
    from iriskey.vision.plr import PlrFeatures

    cal = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/t.md")
    nan = float("nan")
    for f in (
        PlrFeatures(5.0, nan, nan, 0.3, nan, None, nan, 0.1),
        PlrFeatures(5.0, 1.0, 0.2, None, 3.0, 1.0, 1.0, 0.1),
        PlrFeatures(5.0, 1.0, 0.2, 0.3, float("inf"), 1.0, 1.0, 0.1),
        PlrFeatures(5.0, 1.0, 0.2, 0.3, 3.0, 1.0, 1.0, nan),
    ):
        assert evaluate(f, cal, WINDOW).decision == "invalid"


def test_a_hand_made_live_result_does_not_pass() -> None:
    from iriskey.vision.liveness import LivenessResult

    assert not LivenessResult("live", (), WINDOW).passed  # not from evaluate()
    with pytest.raises(ValueError):
        LivenessResult("alive", ())
    with pytest.raises(ValueError):
        LivenessResult("live", ("latency",))


@pytest.mark.parametrize("fps", [30.0, 60.0])
def test_a_lone_glitch_between_missing_frames_does_not_fake_a_reflex(fps: float) -> None:
    p = PlrParams(ca=0.0, fps=fps, seed=7)
    ts, d, _ = make_plr(p)
    d = list(d)
    k = next(i for i, t in enumerate(ts) if t - p.onset_ns > 0.3e9)
    d[k] = 1.5  # one bad detection at 0.3 s ...
    d[k - 1] = d[k + 1] = None  # ... with the frames around it lost
    f = features(ts, d, p.onset_ns)
    assert f.ca < 0.1


def test_slow_frames_or_a_gap_in_the_response_invalidate_the_attempt() -> None:
    slow = PlrParams(fps=20.0)
    ts, d, _ = make_plr(slow)
    with pytest.raises(PlrError, match="slower"):
        features(ts, d, slow.onset_ns)
    p = PlrParams(blinks=((0.2, 0.2),))  # 0.2 s gap right where LAT is measured
    ts, d, _ = make_plr(p)
    with pytest.raises(PlrError, match="response"):
        features(ts, d, p.onset_ns)


def test_timestamps_must_be_integers_and_the_offset_shifts_the_onset() -> None:
    p = PlrParams()
    ts, d, truth = make_plr(p)
    with pytest.raises(PlrError, match="integers"):
        features([float(t) for t in ts], d, p.onset_ns)
    shifted = features(ts, d, p.onset_ns, onset_offset_ns=50_000_000)
    assert shifted.lat == pytest.approx(truth["lat"] - 0.05, abs=0.03)


# --- ISSUE-072: every liveness rule has a test that fails without it ---------------------

GOOD = {"bpd": 5.0, "ca": 1.0, "ca_bpd": 0.2, "lat": 0.25, "cv": 3.0, "t63": 1.0}
GOOD |= {"coverage": 1.0, "jump": 0.1}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"coverage": 0.5}, "coverage"),
        ({"ca": 0.35, "ca_bpd": 0.07}, "no_constriction"),
        ({"lat": 0.05}, "latency"),  # faster than any eye: a cut or a screen, not a reflex
        ({"lat": 0.7}, "latency"),
        ({"cv": 0.4}, "velocity"),
        ({"jump": 0.5}, "jump"),  # two photos
    ],
)
def test_each_liveness_rule_refuses_on_its_own(change: dict, reason: str) -> None:
    from iriskey.vision.plr import PlrFeatures

    cal = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/t.md")
    assert evaluate(PlrFeatures(**GOOD), cal, WINDOW).passed
    result = evaluate(PlrFeatures(**{**GOOD, **change}), cal, WINDOW)
    assert result.decision == "not_live" and result.reasons == (reason,)


def test_a_pupil_that_does_not_move_at_all_is_not_live() -> None:
    """A still picture measured without any noise has no latency: that is a refusal with
    its reason (``no_constriction``), not a technical fault (``invalid``)."""
    from iriskey.vision.plr import PlrFeatures

    cal = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/t.md")
    flat = {**GOOD, "ca": 0.0, "ca_bpd": 0.0, "lat": None, "cv": 0.0, "t63": None}
    result = evaluate(PlrFeatures(**flat), cal, WINDOW)
    assert result.decision == "not_live"
    assert result.reasons == ("no_constriction", "latency", "velocity")


@pytest.mark.parametrize("fps", [30.0, 60.0])
@pytest.mark.parametrize("tc", [0.35, 0.6])
def test_a_real_reflex_takes_many_steps(fps: float, tc: float) -> None:
    from iriskey.vision.liveness import MAX_JUMP

    for seed in range(5):
        p = PlrParams(fps=fps, tc=tc, ca=0.6, noise_mm=0.03, seed=seed)
        ts, d, _ = make_plr(p)
        assert features(ts, d, p.onset_ns).jump < MAX_JUMP
    p = PlrParams(fps=fps, blinks=((0.45, 0.07),))  # some lost frames in the steepest part
    ts, d, _ = make_plr(p)
    assert features(ts, d, p.onset_ns).jump < MAX_JUMP


@pytest.mark.parametrize("fps", [30.0, 60.0])
def test_two_photos_are_one_step(fps: float) -> None:
    p = PlrParams(fps=fps, ca=0.0)
    ts, d, _ = make_plr(p)
    swap = p.onset_ns + 300_000_000
    d = [v if v is None or t < swap else v - 0.8 for t, v in zip(ts, d, strict=True)]
    f = features(ts, d, p.onset_ns)
    assert f.jump > 0.8
    cal = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/t.md")
    assert evaluate(f, cal, WINDOW).reasons == ("jump",)
