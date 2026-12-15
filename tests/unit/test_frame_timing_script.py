"""The P2-T1 benchmark script (scripts/frame_timing.py) on a synthetic source.

Evidence: synthetic (SyntheticSource in real time; fake system readers; no camera).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import pytest

from iriskey.bench.system import SystemReaders, SystemSampler
from iriskey.camera.capabilities import EncoderSettings
from iriskey.camera.source import CameraSource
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


def test_an_encoder_on_a_source_without_encoders_fails_cleanly() -> None:
    source = SyntheticSource(64, 48, fps=100.0, realtime=True)
    with pytest.raises(Exception, match="(?i)encoder|capab"):
        ft.measure(
            source,
            _own,
            seconds=0.2,
            warmup=0.0,
            encoders=(EncoderSettings(),),
            sampler=_sampler(),
        )
    assert not source.is_running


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


def test_bad_arguments_are_refused() -> None:
    with pytest.raises(SystemExit):
        ft.main(["--seconds", "0"])
    with pytest.raises(SystemExit):
        ft.main(["--profile", "nope"])


def test_an_fps_above_the_mode_is_refused_before_the_camera_opens() -> None:
    with pytest.raises(SystemExit):
        ft.main(["--profile", "eye-120", "--fps", "200"])
