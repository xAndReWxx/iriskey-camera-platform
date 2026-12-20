"""P2-T2: control latency â€” sensor frames until ExposureTime, AnalogueGain and
LensPosition take effect (Sprint 3; libcamera has no sensor delays for imx708_noir,
ISSUE-006).

Evidence: **physical camera** on the Pi, **non-human, constant-brightness target** (no
person in front of the camera; keep the light steady during the run). Opens the camera
only through ``owned_camera()``; controls change only through
``CaptureManager.set_controls()`` (A11).

Exposure and gain are first set to a fixed manual base (default 8 ms x gain 8,
``--exposure-us``/``--gain``; the profile's 4 ms x gain 2 left the rig target at level
~22/255). Each control then alternates between half its base value and the base value
(focus: 4.0 blurred and 8.0 in focus) ``--steps`` times (default 50); after each change
the script waits ``--settle`` seconds. The base value is restored after each control.
No automatic exposure or focus: they would change the same controls. For every step it
reports, in sensor frames after the last frame read before the change
(``iriskey.bench.control_latency``):
- metadata delay: first frame whose metadata reports the new value;
- image delay: first frame whose brightness (exposure, gain) or sharpness (lens) moved
  past the midpoint. Not measurable on a dark or flat target (reported as missing).

Prints one JSON document, numbers only (no frame data, no paths, no host names).

    .venv/bin/python scripts/control_latency.py --steps 50 [--exposure-us 8000 --gain 8]
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import sys
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Any

import numpy as np

from iriskey.bench.control_latency import ControlCollector, analyse_step, summarise_delays
from iriskey.bench.system import SystemSampler
from iriskey.camera.capture import CaptureManager
from iriskey.camera.controls import ControlRequest
from iriskey.camera.profiles import BUFFER_RANGE, CameraProfile
from iriskey.camera.source import CameraSource
from iriskey.core.bus import FrameBus
from iriskey.core.frame import Frame

PROFILE = "eye-60"  # D18: no drops, so delivered frames = sensor frames
EXPOSURE_RANGE_US = (200, 16000)  # the base; 16 ms still fits a 60 fps frame (16.7 ms)
GAIN_RANGE = (2.0, 16.0)  # the base; half of it is still >= 1.0
# Blurred <-> in focus: the profile's 8.0 is in focus at the rig distance; two values on
# opposite sides of the focus blur the image equally and show no change (ISSUE-039).
LENS_STEP: tuple[float, float, str] = (4.0, 8.0, "sharp")


def steps_for(
    exposure_us: int, gain: float
) -> tuple[dict[str, float], dict[str, tuple[float, float, str]]]:
    """(base controls, steps) for a manual exposure/gain base. Steps: key -> (first value,
    second value, image view); the first value is half the base, so every step is a real
    change."""
    low, high = EXPOSURE_RANGE_US
    if isinstance(exposure_us, bool) or not low <= exposure_us <= high:
        raise ValueError(f"exposure must be {low}..{high} us, got {exposure_us!r}")
    if not (math.isfinite(gain) and GAIN_RANGE[0] <= gain <= GAIN_RANGE[1]):
        raise ValueError(f"gain must be {GAIN_RANGE[0]}..{GAIN_RANGE[1]}, got {gain!r}")
    base: dict[str, float] = {"ExposureTime": exposure_us, "AnalogueGain": gain}
    steps = {
        "ExposureTime": (exposure_us // 2, exposure_us, "mean"),
        "AnalogueGain": (gain / 2, gain, "mean"),
        "LensPosition": LENS_STEP,
    }
    return base, steps


BASE, STEPS = steps_for(8000, 8.0)
START_S = 1.0  # let the camera settle before the first step


def with_buffers(profile: CameraProfile, buffers: int | None) -> CameraProfile:
    """The same profile with another ``buffer_count`` (diagnostic: libcamera queues every
    buffer as a request, and a control rides on the next request queued, ISSUE-035)."""
    if buffers is None:
        return profile
    low, high = BUFFER_RANGE
    if isinstance(buffers, bool) or not isinstance(buffers, int) or not low <= buffers <= high:
        raise ValueError(f"buffer_count must be an int in {low}..{high}, got {buffers!r}")
    return dataclasses.replace(profile, buffer_count=buffers)


def _error_name(exc: BaseException) -> str:
    return type(exc).__name__  # class only: no paths in reports


class _FirstValues:
    """Remembers the controls of the first frame (to restore them after each control)."""

    def __init__(self, collector: ControlCollector) -> None:
        self.collector = collector
        self.values: dict[str, float] = {}
        self.seen = threading.Event()

    def __call__(self, frame: Frame) -> None:
        if not self.seen.is_set():
            self.values = {k: float(frame.metadata[k]) for k in STEPS if k in frame.metadata}
            self.seen.set()
        self.collector(frame)


def measure(
    source: CameraSource,
    own: Callable[[CameraSource], AbstractContextManager[Any]],
    *,
    steps: int,
    settle_s: float,
    keys: Mapping[str, tuple[float, float, str]] = STEPS,
    base: Mapping[str, float] = BASE,
    sampler: SystemSampler | None = None,
) -> dict[str, Any]:
    frames_needed = (START_S + (len(keys) * (steps + 1) + 1) * settle_s + 5) * source.info.fps
    collector = ControlCollector(math.ceil(frames_needed * 1.2))
    hook = _FirstValues(collector)
    sampler = sampler or SystemSampler()
    plan: list[tuple[str, float, ControlRequest]] = []
    restores: dict[str, Any] = {}
    errors: list[str] = []
    stats = None
    try:
        with own(source):
            manager = CaptureManager(source, FrameBus(), on_frame=hook)
            manager.start()
            sampler.start()
            try:
                hook.seen.wait(5)
                manager.set_controls(dict(base))
                time.sleep(START_S)
                for key, (first, second, _) in keys.items():
                    try:
                        for n in range(steps):
                            value = first if n % 2 == 0 else second
                            plan.append((key, value, manager.set_controls({key: value})))
                            time.sleep(settle_s)
                    finally:
                        restore = base.get(key, hook.values.get(key))
                        if restore is not None:  # back to the base (or the profile's) value
                            restores[key] = manager.set_controls({key: restore})
                            time.sleep(settle_s)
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
    rec = collector.records()
    result: dict[str, Any] = {
        "source": source.info.name,
        "steps": steps,
        "settle_s": settle_s,
        "error": errors[0] if errors else None,
        "capture": None
        if stats is None
        else {"frames": stats.frames, "sensor_gaps": stats.sensor_gaps},
        "collector_overflow": collector.overflow,
        "start_values": hook.values,
        "base": dict(base),
        "image_level": None,
        "system": sampler.summary(),
        "controls": {},
    }
    if len(rec["ts"]) < 2 or not plan:
        return result
    # How bright and how structured the target is: a dark or flat target cannot show
    # the image delay (the levels are mean brightness 0-255 and the sharpness measure).
    result["image_level"] = {
        "mean": round(float(np.median(rec["mean"])), 2),
        "sharp": round(float(np.median(rec["sharp"])), 3),
    }
    period_ns = float(np.median(np.diff(rec["ts"])))
    result["period_ms"] = period_ns / 1e6
    last_index = int(rec["index"][-1])
    for key, (_, _, view) in keys.items():
        mine = [(v, r) for k, v, r in plan if k == key]
        steps_out = []
        for n, (value, request) in enumerate(mine):
            if request.after_index is None or request.after_ts_ns is None:
                continue
            if n + 1 < len(mine):
                nxt = mine[n + 1][1].after_index
            else:  # the last step ends where the base value is restored (ISSUE-044)
                nxt = restores[key].after_index if key in restores else None
            end = nxt if nxt is not None else last_index
            steps_out.append(
                analyse_step(
                    rec,
                    after_index=request.after_index,
                    after_ts=request.after_ts_ns,
                    key=key,
                    value=value,
                    end_index=end,
                    period_ns=period_ns,
                    image=view,
                )
            )
        changes = [abs(s.image_change) for s in steps_out if s.image_change is not None]
        result["controls"][key] = {
            "values": list(keys[key][:2]),
            "image_view": view,
            "metadata": summarise_delays([s.metadata_frames for s in steps_out]),
            "image": summarise_delays([s.image_frames for s in steps_out]),
            "image_change_median": float(np.median(changes)) if changes else None,
            "metadata_minus_image": summarise_delays(
                [
                    s.image_frames - s.metadata_frames
                    for s in steps_out
                    if s.image_frames is not None and s.metadata_frames is not None
                ]
            ),
        }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--steps", type=int, default=50, help="changes per control")
    parser.add_argument("--settle", type=float, default=0.4, help="seconds after each change")
    parser.add_argument("--buffers", type=int, help="buffer_count override (diagnostic)")
    parser.add_argument("--exposure-us", type=int, default=8000, help="manual exposure base")
    parser.add_argument("--gain", type=float, default=8.0, help="manual analogue gain base")
    args = parser.parse_args(argv)
    if not 1 <= args.steps <= 1000:
        parser.error("--steps must be 1..1000")
    if not (math.isfinite(args.settle) and 0 < args.settle <= 5):
        parser.error("--settle must be in (0, 5] s")
    try:
        base, keys = steps_for(args.exposure_us, args.gain)
    except ValueError as exc:
        parser.error(str(exc))

    from iriskey.camera.ownership import foreign_camera_processes, owned_camera
    from iriskey.camera.picamera2_source import Picamera2Source
    from iriskey.camera.profiles import load_profile

    if foreign_camera_processes():
        print(json.dumps({"error": "camera busy"}))
        return 3
    try:
        profile = with_buffers(load_profile(PROFILE), args.buffers)
    except ValueError as exc:
        parser.error(str(exc))
    source = Picamera2Source(profile)
    result = measure(
        source, owned_camera, steps=args.steps, settle_s=args.settle, keys=keys, base=base
    )
    head = {"task": "P2-T2", "evidence": "physical camera", "profile": PROFILE}
    print(json.dumps({**head, "buffer_count": profile.buffer_count, **result}))
    return 0 if result["error"] is None else 1


if __name__ == "__main__":
    sys.exit(main())
