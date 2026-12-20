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
IN_FOCUS = 8.0  # the eye-60 profile's LensPosition (about 12.5 cm, the rig distance)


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
        level = int(min(250, image["ExposureTime"] * image["AnalogueGain"] / 640))
        pixels = np.full((32, 64), level, dtype=np.uint8)
        # A real lens: sharpest at the in-focus position (8.0 = the profile's), equally
        # blurred on both sides of it (ISSUE-039).
        stripe = int(max(0.0, 16 - abs(image["LensPosition"] - IN_FOCUS) * 4))
        pixels[:, (np.arange(64) // 8) % 2 == 0] = min(255, level + stripe)  # coarse edges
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


def test_each_step_is_a_real_change_from_the_base_value() -> None:
    base = {**cl.BASE, "LensPosition": IN_FOCUS}
    for key, (first, second, _) in cl.STEPS.items():
        assert first != base[key] and first != second


def test_default_base_is_brighter_than_the_profile() -> None:
    """The profile's 4 ms x gain 2 left the rig target at level ~22/255 (P2-T2 run,
    physical camera); the default base is 8 ms x gain 8 and each step halves one of them."""
    assert cl.BASE == {"ExposureTime": 8000, "AnalogueGain": 8.0}
    assert cl.STEPS["ExposureTime"][:2] == (4000, 8000)
    assert cl.STEPS["AnalogueGain"][:2] == (4.0, 8.0)


def test_steps_follow_the_base() -> None:
    base, steps = cl.steps_for(6000, 4.0)
    assert base == {"ExposureTime": 6000, "AnalogueGain": 4.0}
    assert steps["ExposureTime"][:2] == (3000, 6000)
    assert steps["AnalogueGain"][:2] == (2.0, 4.0)
    assert steps["LensPosition"] == cl.STEPS["LensPosition"]


@pytest.mark.parametrize("exposure_us, gain", [(199, 8.0), (16001, 8.0), (8000, 1.9), (8000, 16.1)])
def test_base_values_are_validated(exposure_us: int, gain: float) -> None:
    with pytest.raises(ValueError):
        cl.steps_for(exposure_us, gain)


def test_lens_steps_cross_the_focus_peak() -> None:
    """One lens value must be the in-focus one: two values on opposite sides of the focus
    blur the image about equally, so no image change is visible (ISSUE-039)."""
    first, second, view = cl.STEPS["LensPosition"]
    assert view == "sharp"
    assert IN_FOCUS in (first, second)
    assert abs(first - second) >= 4.0


def test_the_base_value_is_restored_after_each_control() -> None:
    source = DelayedControlSource()
    result = cl.measure(source, _own, steps=3, settle_s=0.05, keys=cl.STEPS)
    assert source.meta == {"ExposureTime": 8000.0, "AnalogueGain": 8.0, "LensPosition": 8.0}
    assert result["base"] == {"ExposureTime": 8000, "AnalogueGain": 8.0}


def test_a_source_without_controls_reports_an_error() -> None:
    result = cl.measure(
        SyntheticSource(64, 32, 120.0, realtime=True), _own, steps=2, settle_s=0.05, keys=cl.STEPS
    )
    assert result["error"] == "CapabilityError"


@pytest.mark.parametrize(
    "argv",
    [
        ["--steps", "0"],
        ["--steps", "1001"],
        ["--settle", "0"],
        ["--settle", "nan"],
        ["--exposure-us", "50"],
        ["--gain", "40"],
    ],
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


def test_an_odd_step_count_measures_the_last_step_too() -> None:
    """ISSUE-044: the last step ended at the end of the recording, not at the restore."""
    source = DelayedControlSource(meta_delay=2, image_delay=3)
    result = cl.measure(source, _own, steps=3, settle_s=0.12, keys=cl.STEPS)
    for key in ("ExposureTime", "AnalogueGain"):
        assert result["controls"][key]["image"]["counts"] == {"3": 3}, key
