"""The P2-T3/P2-T4 driver (scripts/focus_distance.py) on a synthetic camera.

Evidence: synthetic (a checkerboard whose blur grows with the distance of LensPosition
from a known in-focus value).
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

PATH = Path(__file__).resolve().parents[2] / "scripts" / "focus_distance.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("focus_distance_script", PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["focus_distance_script"] = module
    spec.loader.exec_module(module)
    return module


fd = _load()
W, H = 384, 216
SQUARE_PX = 12  # with 4 mm squares: 3 px/mm


def _blurred_boards() -> list[np.ndarray]:
    yy, xx = np.mgrid[0:H, 0:W]
    img = np.where(((xx // SQUARE_PX) + (yy // SQUARE_PX)) % 2, 40.0, 160.0)
    boards = []
    for _ in range(12):
        boards.append(img.copy())
        for _ in range(3):
            img = (
                img + np.roll(img, 1, 0) + np.roll(img, -1, 0) + np.roll(img, 1, 1)
            ) / 4 * 0.8 + img.mean() * 0.2
    return boards


BOARDS = _blurred_boards()


class FocusSource(SyntheticSource):
    """Sharpest at ``in_focus``; blur grows by one level per dioptre away from it."""

    def __init__(self, in_focus: float | None = 7.0) -> None:
        super().__init__(W, H, 240.0, realtime=True)
        self.in_focus = in_focus
        self.lock = threading.Lock()
        self.meta = {"ExposureTime": 8000.0, "AnalogueGain": 8.0, "LensPosition": 8.0}
        self.rng = np.random.default_rng(5)

    def set_controls(self, controls: Mapping[str, float]) -> None:
        with self.lock:
            self.meta.update(controls)

    def read(self, timeout: float | None = None) -> Frame:
        frame = super().read(timeout)
        with self.lock:
            meta = dict(self.meta)
        if self.in_focus is None:
            img = np.full((H, W), 90.0)
        else:
            level = min(len(BOARDS) - 1, round(abs(meta["LensPosition"] - self.in_focus)))
            img = BOARDS[level]
        pixels = np.clip(img + self.rng.normal(0, 2.0, (H, W)), 0, 255).astype(np.uint8)
        return Frame(frame.index, frame.sensor_ts_ns, pixels, {**frame.metadata, **meta})


@contextmanager
def _own(source: CameraSource) -> Iterator[CameraSource]:
    with source:
        yield source


def _sweep(source: CameraSource, **kw: object) -> dict:
    args = {"square_mm": 4.0, "sweeps": 2, "step": 1.0, "frames": 2, "extra_frames": 1}
    return fd.measure(source, _own, **{**args, **kw})


def test_finds_the_focus_and_the_pixel_density() -> None:
    result = _sweep(FocusSource(in_focus=7.0))
    assert result["error"] is None
    assert result["focus"]["lens"] == pytest.approx(7.0, abs=0.3)
    assert result["focus"]["spread"] <= 0.5
    assert len(result["sweeps"]) == 2
    assert result["sweeps"][0]["direction"] == "up" and result["sweeps"][1]["direction"] == "down"
    d = result["density"]
    assert d["px_per_mm_x"] == pytest.approx(3.0, rel=0.03)
    assert d["iris_px"] == pytest.approx(3.0 * 11.7, rel=0.03)
    json.dumps(result)  # numbers only, serialisable


def test_flat_view_reports_no_focus() -> None:
    result = _sweep(FocusSource(in_focus=None))
    assert result["error"] is None
    assert result["focus"]["lens"] is None
    assert result["density"]["px_per_mm_x"] is None


def test_a_source_without_controls_reports_an_error() -> None:
    result = _sweep(SyntheticSource(W, H, 240.0, realtime=True))
    assert result["error"] == "CapabilityError"


def test_density_at_a_fixed_lens_position() -> None:
    result = fd.density_at(FocusSource(in_focus=7.0), _own, lens=7.0, square_mm=4.0, frames=2)
    assert result["error"] is None
    assert result["lens"] == 7.0
    assert result["px_per_mm_x"] == pytest.approx(3.0, rel=0.03)


def test_exit_code_with_the_swept_mode_density() -> None:
    """ISSUE-042: the first mode's entry is the sweep's density dict (no "error" key)."""
    sweep = _sweep(FocusSource(in_focus=None))
    modes = {"eye-60": sweep["density"], "wide-56": {"error": None}, "full-14": None}
    assert fd.exit_code(sweep, modes) == 0
    assert fd.exit_code(sweep, {**modes, "wide-56": {"error": "CameraError"}}) == 1
    assert fd.exit_code({**sweep, "error": "CameraError"}, modes) == 1


def test_expected_dioptres_from_the_distance() -> None:
    assert fd.expected_lens(12.5) == pytest.approx(8.0)
    assert fd.expected_lens(20) == pytest.approx(5.0)


@pytest.mark.parametrize(
    "argv",
    [
        ["--distance-cm", "3"],
        ["--distance-cm", "50"],
        ["--distance-cm", "12", "--square-mm", "0"],
        ["--distance-cm", "12", "--sweeps", "0"],
        ["--distance-cm", "12", "--step", "5"],
        ["--distance-cm", "12", "--modes", "eye-60,../x"],
        ["--distance-cm", "12", "--gain", "40"],
    ],
)
def test_bad_arguments_are_refused(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        fd.main(argv)


def test_collect_stops_waiting_when_the_capture_loop_ended() -> None:
    """ISSUE-046: a dead camera was noticed only after (index / fps + 5) s."""
    import time as _time

    levels = fd._Levels()
    levels.alive = lambda: False
    t0 = _time.monotonic()
    with pytest.raises(TimeoutError):
        levels.collect(5000, 3)
    assert _time.monotonic() - t0 < 2.0
