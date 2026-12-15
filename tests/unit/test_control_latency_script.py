"""The P2-T2 driver (scripts/control_latency.py) on a synthetic source with known delays.

Evidence: synthetic (metadata shows a change 2 frames after the call, the image 3).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import numpy as np
import pytest

from iriskey.camera.source import CameraSource
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.frame import Frame

PATH = Path(__file__).resolve().parents[2] / "scripts" / "control_latency.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("control_latency_script", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["control_latency_script"] = module
    spec.loader.exec_module(module)
    return module


cl = _load()


class DelayedControlSource(SyntheticSource):
    """Metadata shows a change ``meta_delay`` frames after set_controls(), the image
    ``image_delay`` frames after it (brightness ~ exposure x gain, sharpness ~ lens)."""

    def __init__(self, meta_delay: int = 2, image_delay: int = 3) -> None:
        super().__init__(64, 32, 120.0, realtime=True)
        self.meta_delay, self.image_delay = meta_delay, image_delay
        self.lock = threading.Lock()
        self.meta = {"ExposureTime": 4000.0, "AnalogueGain": 2.0, "LensPosition": 8.0}
        self.image = dict(self.meta)
        self.pending: list[tuple[int, int, dict[str, float]]] = []
        self.reads = 0

    def set_controls(self, controls: Mapping[str, float]) -> None:
        with self.lock:
            self.pending.append(
                (
                    self.reads + self.meta_delay - 1,
                    self.reads + self.image_delay - 1,
                    dict(controls),
                )
            )

    def read(self, timeout: float | None = None) -> Frame:
        frame = super().read(timeout)
        with self.lock:
            for meta_at, image_at, c in self.pending:
                if meta_at == self.reads:
                    self.meta.update(c)
                if image_at == self.reads:
                    self.image.update(c)
            self.reads += 1
            meta, image = dict(self.meta), dict(self.image)
        level = int(min(250, image["ExposureTime"] * image["AnalogueGain"] / 80))
        pixels = np.full((32, 64), level, dtype=np.uint8)
        stripe = int(abs(image["LensPosition"] - 4.0) * 4)  # sharper away from 4.0
        pixels[:, ::2] = min(255, level + stripe)
        return Frame(frame.index, frame.sensor_ts_ns, pixels, {**frame.metadata, **meta})


@contextmanager
def _own(source: CameraSource) -> Iterator[CameraSource]:
    with source:
        yield source


def test_measure_finds_the_known_delays() -> None:
    source = DelayedControlSource(meta_delay=2, image_delay=3)
    result = cl.measure(source, _own, steps=6, settle_s=0.12, keys=cl.STEPS)
    assert result["error"] is None
    for key in ("ExposureTime", "AnalogueGain", "LensPosition"):
        r = result["controls"][key]
        assert r["metadata"]["counts"] == {"2": 6}, (key, r)
        assert r["image"]["counts"] == {"3": 6}, (key, r)
    json.dumps(result)


def test_each_step_is_a_real_change_from_the_profile_value() -> None:
    profile_values = {"ExposureTime": 4000, "AnalogueGain": 2.0, "LensPosition": 8.0}
    for key, (first, second, _) in cl.STEPS.items():
        assert first != profile_values[key] and first != second


def test_the_profile_value_is_restored_after_each_control() -> None:
    source = DelayedControlSource()
    cl.measure(source, _own, steps=3, settle_s=0.05, keys=cl.STEPS)
    assert source.meta == {"ExposureTime": 4000.0, "AnalogueGain": 2.0, "LensPosition": 8.0}


def test_a_source_without_controls_reports_an_error() -> None:
    result = cl.measure(
        SyntheticSource(64, 32, 120.0, realtime=True), _own, steps=2, settle_s=0.05, keys=cl.STEPS
    )
    assert result["error"] == "CapabilityError"


@pytest.mark.parametrize(
    "argv", [["--steps", "0"], ["--steps", "1001"], ["--settle", "0"], ["--settle", "nan"]]
)
def test_bad_arguments_are_refused(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        cl.main(argv)


def test_buffers_override_changes_only_the_buffer_count() -> None:
    from iriskey.camera.profiles import load_profile

    base = load_profile("eye-60")
    fewer = cl.with_buffers(base, 3)
    assert fewer.buffer_count == 3
    assert fewer.fps == base.fps and fewer.exposure_time_us == base.exposure_time_us
    assert cl.with_buffers(base, None) is base


@pytest.mark.parametrize("buffers", [0, 1, 99, True])
def test_buffers_override_is_validated(buffers: object) -> None:
    from iriskey.camera.profiles import load_profile

    with pytest.raises(ValueError, match="buffer"):
        cl.with_buffers(load_profile("eye-60"), buffers)  # type: ignore[arg-type]


def test_the_target_level_is_reported() -> None:
    source = DelayedControlSource()
    result = cl.measure(source, _own, steps=2, settle_s=0.05, keys=cl.STEPS)
    assert result["image_level"]["mean"] > 50  # bright enough to see a step
    assert result["image_level"]["sharp"] >= 0
