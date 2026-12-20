"""P2-T3 / P2-T4: sharpest LensPosition and pixel density at one target distance.

Evidence: **physical camera** on the Pi, **non-human target**: the printed checkerboard
``docs/targets/checkerboard-4mm.svg`` (printed at 100 %, 50 mm bar checked), standing
fixed and centred at ``--distance-cm`` from the front of the lens, steadily lit, IR
boards unplugged (ISSUE-036), nobody in front of the camera. Opens the camera only
through ``owned_camera()``; controls change only through ``CaptureManager.set_controls()``.

At the first mode (default ``eye-60``): manual exposure/gain base (default 8 ms x gain
8, as P2-T2), then ``--sweeps`` focus sweeps over LensPosition 0-15 (the lens stops at
15, ISSUE-040), alternately up and down. At each position the sharpness (4x4 block
measure, central half, ISSUE-041) is the median of ``--frames`` frames taken after the
measured control delay (P2-T2). The focus is the median of the sweep peaks; the spread
shows repeatability and lens hysteresis. At that focus the pixel density (px/mm, field of
view, iris diameter in px for an 11.7 mm iris) is measured from the checkerboard in
every mode of ``--modes``.

Prints one JSON document, numbers only (no frame data, no paths, no host names).

    .venv/bin/python scripts/focus_distance.py --distance-cm 12.5
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Any

import numpy as np

from iriskey.bench.control_latency import frame_levels
from iriskey.bench.focus import focus_peak, pixel_density, sweep_positions
from iriskey.bench.system import SystemSampler
from iriskey.camera.capture import CaptureManager
from iriskey.camera.controls import validate_controls
from iriskey.camera.source import CameraSource
from iriskey.core.bus import FrameBus
from iriskey.core.frame import Frame

LENS_MAX = 15.0  # reported LensPosition stops at 15 (ISSUE-040)
DEFAULT_MODES = "eye-60,wide-56,full-14"
BASE = {"ExposureTime": 8000, "AnalogueGain": 8.0}
HISTORY = 4096  # frames kept (numbers only)
FALLBACK_LENS = 8.0  # the profiles' focus (~12.5 cm), used when no peak is found


def expected_lens(distance_cm: float) -> float:
    """LensPosition is in dioptres: 1 / distance in metres."""
    return 100.0 / distance_cm


def _error_name(exc: BaseException) -> str:
    return type(exc).__name__  # class only: no paths in reports


class _Levels:
    """``on_frame`` hook: (index, LensPosition, mean, sharpness) per frame, bounded, and
    the latest frame (kept in memory only, for the pixel density)."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.rows: deque[tuple[int, float, float, float]] = deque(maxlen=HISTORY)
        self.last: Frame | None = None
        self.fps = 60.0
        self.alive: Callable[[], bool] = lambda: True  # the capture loop still runs

    def __call__(self, frame: Frame) -> None:
        mean, sharp = frame_levels(frame.pixels)
        lens = float(frame.metadata.get("LensPosition", math.nan))
        with self.cond:
            self.rows.append((frame.index, lens, mean, sharp))
            self.last = frame
            self.cond.notify_all()

    def collect(self, first_index: int, count: int) -> tuple[list[float], list[float], Frame]:
        """Means and sharpness of ``count`` frames from ``first_index`` on."""
        with self.cond:
            newest = self.rows[-1][0] if self.rows else 0
        # From now, not from frame 0 (ISSUE-046): the frames still to come, plus 5 s.
        ahead = max(0, first_index - newest) + count
        deadline = time.monotonic() + ahead / self.fps + 5.0
        with self.cond:
            while True:
                got = [r for r in self.rows if r[0] >= first_index][:count]
                if len(got) >= count and self.last is not None:
                    return [r[2] for r in got], [r[3] for r in got], self.last
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self.alive():
                    raise TimeoutError("frames did not arrive")
                self.cond.wait(min(remaining, 0.5))


def _settled(manager: CaptureManager, controls: Mapping[str, float], extra: int) -> int:
    request = manager.set_controls(dict(controls))
    return request.effective_index + extra


def measure(
    source: CameraSource,
    own: Callable[[CameraSource], AbstractContextManager[Any]],
    *,
    square_mm: float,
    sweeps: int,
    step: float,
    frames: int,
    extra_frames: int = 2,
    base: Mapping[str, float] = BASE,
    sampler: SystemSampler | None = None,
) -> dict[str, Any]:
    levels = _Levels()
    levels.fps = source.info.fps
    sampler = sampler or SystemSampler()
    errors: list[str] = []
    sweep_out: list[dict[str, Any]] = []
    density: dict[str, Any] = {}
    image: dict[str, float] = {}
    stats = None
    try:
        with own(source):
            manager = CaptureManager(source, FrameBus(), on_frame=levels)
            levels.alive = lambda: manager.running  # noqa: B023 - this manager only
            manager.start()
            sampler.start()
            try:
                levels.collect(0, 1)
                first = _settled(manager, base, extra_frames)
                levels.collect(first, 1)
                for n in range(sweeps):
                    positions = sweep_positions(0.0, LENS_MAX, step, n)
                    sharp: list[float] = []
                    for lens in positions:
                        start = _settled(manager, {"LensPosition": lens}, extra_frames)
                        _, values, _ = levels.collect(start, frames)
                        sharp.append(float(np.median(values)))
                    sweep_out.append(
                        {
                            "direction": "up" if n % 2 == 0 else "down",
                            "positions": positions,
                            "sharpness": [round(v, 3) for v in sharp],
                            "peak": focus_peak(positions, sharp),
                        }
                    )
                peaks = [s["peak"]["lens"] for s in sweep_out if s["peak"]["lens"] is not None]
                target = float(np.median(peaks)) if peaks else None
                lens_now = target if target is not None else FALLBACK_LENS
                start = _settled(manager, {"LensPosition": lens_now}, extra_frames)
                means, values, last = levels.collect(start, frames)
                image = {"mean": round(float(np.median(means)), 2)}
                image["sharp"] = round(float(np.median(values)), 3)
                density = pixel_density(last.pixels, square_mm)
            except Exception as exc:  # noqa: BLE001 - recorded; cleanup below
                errors.append(_error_name(exc))
            finally:
                sampler.stop()
                manager.stop()
                stats = manager.stats()
                if manager.error is not None:
                    errors.insert(0, _error_name(manager.error))
    except Exception as exc:  # noqa: BLE001 - open/close failure: still report the run
        errors.append(_error_name(exc))
    peaks = [s["peak"]["lens"] for s in sweep_out if s["peak"]["lens"] is not None]
    return {
        "source": source.info.name,
        "error": errors[0] if errors else None,
        "base": dict(base),
        "capture": None
        if stats is None
        else {"frames": stats.frames, "sensor_gaps": stats.sensor_gaps},
        "focus": {
            "lens": round(float(np.median(peaks)), 3) if peaks else None,
            "spread": round(max(peaks) - min(peaks), 3) if peaks else None,
            "peaks": peaks,
            "at_range_end": any(s["peak"]["at_range_end"] for s in sweep_out),
        },
        "image_level": image or None,
        "density": density or None,
        "sweeps": sweep_out,
        "system": sampler.summary(),
    }


def density_at(
    source: CameraSource,
    own: Callable[[CameraSource], AbstractContextManager[Any]],
    *,
    lens: float,
    square_mm: float,
    frames: int,
    extra_frames: int = 2,
    base: Mapping[str, float] = BASE,
) -> dict[str, Any]:
    """Pixel density in another mode at a fixed LensPosition."""
    levels = _Levels()
    levels.fps = source.info.fps
    result: dict[str, Any] = {"source": source.info.name, "lens": lens, "error": None}
    try:
        with own(source):
            manager = CaptureManager(source, FrameBus(), on_frame=levels)
            levels.alive = lambda: manager.running  # noqa: B023 - this manager only
            manager.start()
            try:
                levels.collect(0, 1)
                start = _settled(manager, {**base, "LensPosition": lens}, extra_frames)
                means, values, last = levels.collect(start, frames)
                result["image_level"] = {
                    "mean": round(float(np.median(means)), 2),
                    "sharp": round(float(np.median(values)), 3),
                }
                result["size"] = [int(last.pixels.shape[1]), int(last.pixels.shape[0])]
                result.update(pixel_density(last.pixels, square_mm))
            finally:
                manager.stop()
                if manager.error is not None:
                    result["error"] = _error_name(manager.error)
    except Exception as exc:  # noqa: BLE001 - recorded in the report
        result["error"] = result["error"] or _error_name(exc)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--distance-cm", type=float, required=True, help="lens to target")
    parser.add_argument("--square-mm", type=float, default=4.0, help="checkerboard square")
    parser.add_argument("--sweeps", type=int, default=3)
    parser.add_argument("--step", type=float, default=0.5, help="LensPosition step")
    parser.add_argument("--frames", type=int, default=3, help="frames per position")
    parser.add_argument("--exposure-us", type=int, default=8000)
    parser.add_argument("--gain", type=float, default=8.0)
    parser.add_argument("--modes", default=DEFAULT_MODES, help="profiles; the first is swept")
    args = parser.parse_args(argv)
    if not (math.isfinite(args.distance_cm) and 5 <= args.distance_cm <= 40):
        parser.error("--distance-cm must be 5..40")
    if not (math.isfinite(args.square_mm) and 0.5 <= args.square_mm <= 20):
        parser.error("--square-mm must be 0.5..20")
    if not 1 <= args.sweeps <= 10:
        parser.error("--sweeps must be 1..10")
    if not (math.isfinite(args.step) and 0.1 <= args.step <= 2):
        parser.error("--step must be 0.1..2")
    if not 1 <= args.frames <= 30:
        parser.error("--frames must be 1..30")
    try:
        base = validate_controls({"ExposureTime": args.exposure_us, "AnalogueGain": args.gain})
    except ValueError as exc:
        parser.error(str(exc))

    from iriskey.camera.profiles import ProfileError, load_profile

    try:
        profiles = [load_profile(name) for name in args.modes.split(",")]
    except ProfileError as exc:
        parser.error(str(exc))

    from iriskey.camera.ownership import foreign_camera_processes, owned_camera
    from iriskey.camera.picamera2_source import Picamera2Source

    if foreign_camera_processes():
        print(json.dumps({"error": "camera busy"}))
        return 3
    sweep = measure(
        Picamera2Source(profiles[0]),
        owned_camera,
        square_mm=args.square_mm,
        sweeps=args.sweeps,
        step=args.step,
        frames=args.frames,
        base=base,
    )
    lens = sweep["focus"]["lens"]
    modes: dict[str, Any] = {profiles[0].name: sweep["density"]}
    for profile in profiles[1:]:
        if lens is None:
            modes[profile.name] = None
            continue
        modes[profile.name] = density_at(
            Picamera2Source(profile),
            owned_camera,
            lens=lens,
            square_mm=args.square_mm,
            frames=args.frames,
            base=base,
        )
    head = {
        "task": "P2-T3/P2-T4",
        "evidence": "physical camera",
        "distance_cm": args.distance_cm,
        "expected_lens": round(expected_lens(args.distance_cm), 3),
        "square_mm": args.square_mm,
        "profile": profiles[0].name,
    }
    print(json.dumps({**head, **sweep, "modes": modes}))
    return exit_code(sweep, modes)


def exit_code(sweep: Mapping[str, Any], modes: Mapping[str, Any]) -> int:
    """1 if the sweep or any mode failed. The swept mode's entry has no "error" key."""
    errors = [sweep.get("error")] + [m.get("error") for m in modes.values() if isinstance(m, dict)]
    return 0 if not any(errors) else 1


if __name__ == "__main__":
    sys.exit(main())
