"""The P2-T1 benchmark script (scripts/frame_timing.py) on a synthetic source.

Evidence: synthetic (SyntheticSource in real time; fake system readers; no camera).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import pytest

from iriskey.bench.system import SystemReaders, SystemSampler
from iriskey.camera.capabilities import CapabilityError, EncoderSettings
from iriskey.camera.source import CameraBusyError, CameraCloseError, CameraSource
from iriskey.camera.synthetic_source import SyntheticSource

PATH = Path(__file__).resolve().parents[2] / "scripts" / "frame_timing.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("frame_timing", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["frame_timing"] = module  # dataclasses look the module up
    spec.loader.exec_module(module)
    return module


ft = _load()


@contextmanager
def _own(source: CameraSource) -> Iterator[CameraSource]:
    with source:
        yield source


def _sampler() -> SystemSampler:
    readers = SystemReaders(
        temp_c=lambda: 40.0,
        throttled=lambda: 0,
        cpu_times=list,
        process_cpu_s=lambda: 0.0,
        memory_kb=lambda: (1024, 2048),
    )
    return SystemSampler(readers, interval=0.05)


def test_measure_reports_timing_drops_and_system() -> None:
    source = SyntheticSource(64, 48, fps=200.0, realtime=True, drop_every=10)
    result = ft.measure(source, _own, seconds=1.0, warmup=0.1, sampler=_sampler())
    assert result["error"] is None
    timing = result["timing"]
    assert timing["frames"] > 100
    # Every 10th sensor frame is dropped: 10 % of the sensor frames are missing.
    assert timing["drop_pct"] == pytest.approx(10.0, abs=1.5)
    assert timing["interval_ms"]["p50"] == pytest.approx(5.0, abs=0.5)
    assert result["system"]["temp_c"]["max"] == 40.0
    assert result["system"]["throttled_any"] == "0x0"
    assert result["encoders"] == []
    json.dumps(result)  # numbers and strings only


def test_a_workload_runs_on_every_measured_frame_and_is_timed() -> None:
    """G1 (P3-T1): the workload runs on the capture thread after the collector."""
    calls = []

    def slow(pixels: object) -> None:
        calls.append(1)
        time.sleep(0.002)

    source = SyntheticSource(64, 48, fps=100.0, realtime=True)
    result = ft.measure(
        source, _own, seconds=0.5, warmup=0.0, sampler=_sampler(), workload=("slow", slow)
    )
    assert result["error"] is None
    w = result["workload"]
    assert w["name"] == "slow"
    assert w["frames"] == result["timing"]["frames"] == len(calls)
    assert w["processing_ms"]["p50"] >= 1.5
    assert w["errors"] == 0
    json.dumps(result)


def test_without_a_workload_the_result_says_w1() -> None:
    source = SyntheticSource(64, 48, fps=100.0, realtime=True)
    result = ft.measure(source, _own, seconds=0.2, warmup=0.0, sampler=_sampler())
    assert result["workload"] == {"name": "w1"}


def test_warmup_frames_are_not_measured() -> None:
    source = SyntheticSource(64, 48, fps=100.0, realtime=True)
    result = ft.measure(source, _own, seconds=0.5, warmup=0.3, sampler=_sampler())
    # 0.5 s at 100 fps ~ 50 frames; without the warm-up cut it would be ~80.
    assert 35 <= result["timing"]["frames"] <= 62
    assert result["capture"]["frames"] > result["timing"]["frames"]


def test_latency_is_dropped_when_the_clocks_differ() -> None:
    # Synthetic timestamps start at 0, not on time.monotonic_ns: no latency claim.
    source = SyntheticSource(64, 48, fps=100.0, realtime=True, start_ts_ns=0)
    result = ft.measure(
        source, _own, seconds=0.2, warmup=0.0, sampler=_sampler(), clock=lambda: 10**18
    )
    assert result["latency_ms"] is None


def test_latency_is_reported_when_the_clocks_match() -> None:
    # Timestamps on time.monotonic_ns (as SensorTimestamp on the Pi): small, positive.
    source = SyntheticSource(64, 48, fps=100.0, realtime=True, start_ts_ns=time.monotonic_ns())
    result = ft.measure(source, _own, seconds=0.3, warmup=0.0, sampler=_sampler())
    assert result["latency_clock"].endswith("(same clock)")
    assert 0 < result["latency_ms"]["p50"] < 1000


def test_an_encoder_on_a_source_without_encoders_is_a_recorded_error() -> None:
    source = SyntheticSource(64, 48, fps=100.0, realtime=True)
    result = ft.measure(
        source,
        _own,
        seconds=0.2,
        warmup=0.0,
        encoders=(EncoderSettings(),),
        sampler=_sampler(),
    )
    assert result["error"] == "CapabilityError"
    assert result["timing"] is None  # never armed: nothing measured
    assert not source.is_running


class EncodingSource(SyntheticSource):
    """Synthetic source with fake encoders; the second start fails."""

    def __init__(self, *args: object, fail_start: int | None = None, **kw: object) -> None:
        super().__init__(*args, **kw)  # type: ignore[arg-type]
        self.running: set[int] = set()
        self.starts = 0
        self.fail_start = fail_start

    @property
    def encoders_running(self) -> int:
        return len(self.running)

    def start_encoder(self, settings: EncoderSettings, output: object) -> int:
        self.starts += 1
        if self.starts == self.fail_start:
            raise CapabilityError("fake encoder start failed")
        self.running.add(self.starts)
        output.write(b"x" * 1000)  # type: ignore[attr-defined]
        return self.starts

    def stop_encoder(self, handle: int) -> None:
        self.running.discard(handle)


def test_encoders_run_during_the_measurement_and_are_stopped() -> None:
    source = EncodingSource(64, 48, fps=100.0, realtime=True)
    result = ft.measure(
        source, _own, seconds=0.3, warmup=0.0, encoders=(ft.VIDEO, ft.PREVIEW), sampler=_sampler()
    )
    assert result["error"] is None
    assert [e["frame_skip"] for e in result["encoders"]] == [2, 6]
    assert result["encoders"][0]["mb_out"] == 0.0  # 1000 bytes, rounded
    assert source.running == set()
    assert result["timing"]["frames"] > 10


def test_a_failed_second_encoder_stops_the_first_and_releases_the_camera() -> None:
    source = EncodingSource(64, 48, fps=100.0, realtime=True, fail_start=2)
    result = ft.measure(
        source, _own, seconds=0.3, warmup=0.0, encoders=(ft.VIDEO, ft.PREVIEW), sampler=_sampler()
    )
    assert result["error"] == "CapabilityError"
    assert source.running == set()
    assert not source.is_running


def test_an_open_failure_is_reported_not_raised() -> None:
    @contextmanager
    def busy(source: CameraSource) -> Iterator[CameraSource]:
        raise CameraBusyError("held by another process")
        yield source  # pragma: no cover

    result = ft.measure(
        SyntheticSource(64, 48, fps=100.0), busy, seconds=0.1, warmup=0.0, sampler=_sampler()
    )
    assert result["error"] == "CameraBusyError"
    assert result["startup_s"] is None
    assert result["timing"] is None


def test_discard_output_keeps_no_bytes() -> None:
    out = ft.DiscardOutput()
    assert out.write(b"abc") == 3
    assert out.write(memoryview(b"defg")) == 4
    assert out.bytes == 7
    assert out.writable() and not out.seekable()
    assert not hasattr(out, "data")


def test_encode_presets_match_the_sprint_2_defaults() -> None:
    from iriskey.sinks.preview_stream import PREVIEW_ENCODER

    assert ft.PREVIEW == PREVIEW_ENCODER
    assert EncoderSettings() == ft.VIDEO
    assert ft.ENCODE["video+preview"] == (ft.VIDEO, ft.PREVIEW)


def test_fps_override_keeps_the_mode_and_controls() -> None:
    from iriskey.camera.profiles import load_profile

    base = load_profile("eye-120")
    slower = ft.with_fps(base, 60.0)
    assert slower.fps == 60.0
    assert slower.libcamera_controls()["FrameDurationLimits"] == (16666, 16666)
    assert (slower.width, slower.height, slower.exposure_time_us) == (
        base.width,
        base.height,
        base.exposure_time_us,
    )
    assert ft.with_fps(base, None) is base


@pytest.mark.parametrize("fps", [0.0, -1.0, 121.0, float("nan")])
def test_fps_override_is_validated(fps: float) -> None:
    from iriskey.camera.profiles import load_profile

    with pytest.raises(ValueError, match="fps"):
        ft.with_fps(load_profile("eye-120"), fps)


@pytest.mark.parametrize(
    "argv",
    [
        ["--seconds", "0"],
        ["--seconds", "nan"],
        ["--seconds", "inf"],
        ["--warmup", "nan"],
        ["--warmup", "-1"],
        ["--pause", "-1"],
        ["--profile", "nope"],
        ["--target", "Printed Eye"],
        ["--target", "host.local"],
        ["--target", "x" * 41],
        ["--workload", "w9"],
    ],
)
def test_bad_arguments_are_refused(argv: list[str]) -> None:
    def never(name: str, args: object) -> dict[str, object]:
        raise AssertionError("the camera must not open")

    with pytest.raises(SystemExit):
        ft.main(argv, one_mode=never)


def test_one_failed_mode_keeps_the_others(capsys: pytest.CaptureFixture[str]) -> None:
    def one_mode(name: str, args: object) -> dict[str, object]:
        if name == "wide-56":
            raise CameraCloseError("/home/someone/secret path")
        return {"error": None, "timing": {"frames": 3}}

    code = ft.main(["--pause", "0", "--target", "printed eye"], one_mode=one_mode)
    lines = capsys.readouterr().out.strip().splitlines()
    assert code == 1
    assert len(lines) == len(ft.PROFILES) + 1  # one line per mode, then the summary
    summary = json.loads(lines[-1])
    assert summary["runs"]["eye-120"]["timing"] == {"frames": 3}
    assert summary["runs"]["wide-56"] == {"error": "CameraCloseError"}
    assert summary["runs"]["full-14"]["error"] is None
    assert "secret" not in "".join(lines)


def test_the_summary_names_the_g1_task_and_workload(capsys: pytest.CaptureFixture[str]) -> None:
    def one_mode(name: str, args: object) -> dict[str, object]:
        return {"error": None}

    code = ft.main(["--profile", "eye-60", "--workload", "w3"], one_mode=one_mode)
    summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert code == 0
    assert summary["task"] == "P3-T1"
    assert summary["workload"] == "w3"


def test_an_fps_above_the_mode_is_refused_before_the_camera_opens() -> None:
    with pytest.raises(SystemExit):
        ft.main(["--profile", "eye-120", "--fps", "200"])


def test_workload_end_latency_needs_the_same_clock() -> None:
    """ISSUE-045: end latency is reported only when SensorTimestamp is our clock."""
    source = SyntheticSource(64, 48, fps=100.0, realtime=True)
    result = ft.measure(
        source,
        _own,
        seconds=0.3,
        warmup=0.0,
        sampler=_sampler(),
        clock=lambda: 10**18,  # a different clock: delays far outside (0, 1 s)
        workload=("noop", lambda _p: None),
    )
    assert result["latency_ms"] is None
    assert result["workload"]["end_latency_ms"] is None
    assert result["workload"]["processing_ms"] is not None
