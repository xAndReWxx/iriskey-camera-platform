"""P2-T1: frame rate, drops and timestamp jitter per camera mode (Sprint 3).

Evidence: **physical camera** on the Pi (non-human target only). Measures the platform's
real path: ``owned_camera()`` → ``Picamera2Source`` → ``CaptureManager`` (capture thread).
Timing comes from ``SensorTimestamp`` (``iriskey.bench``); temperature, throttle state,
CPU and RSS are sampled every second.

``--encode`` adds the hardware H.264 encoders of Sprint 2 into a stream that **discards**
every byte (nothing is written to disk or the network), to measure their cost on the
capture rate (ISSUE-015, ISSUE-026): ``video`` = recorder settings (every 2nd frame,
8 Mbit/s), ``preview`` = preview settings (every 6th frame, 2 Mbit/s). The measurement
window starts after the encoders run and ends before they stop.

``--fps`` runs the same mode at a lower frame rate (diagnostic sweep, ISSUE-015).

``--workload`` (G1, Sprint 4, P3-T1) runs a per-frame workload on the capture thread,
after the timing collector (``iriskey.bench.workloads``): ``w1`` capture only (default),
``w2`` + ROI crop, CLAHE, blur, ``w3`` + pupil ellipse fit. A slow workload shows up as
sensor-frame drops; the result adds its processing time and the latency from
``SensorTimestamp`` to the end of processing.

Prints one JSON line per mode as soon as it ends (a later failure loses nothing), then
the summary. Numbers only: no frame data, no paths, no host names.

    .venv/bin/python scripts/frame_timing.py --seconds 600
    .venv/bin/python scripts/frame_timing.py --profile eye-120 --seconds 120 --encode video
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import re
import statistics
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from typing import Any

from iriskey.bench.collector import TimingCollector
from iriskey.bench.metrics import analyse_intervals, latency_stats, same_clock
from iriskey.bench.system import SystemSampler
from iriskey.camera.capabilities import EncoderSettings
from iriskey.camera.capture import CaptureManager
from iriskey.camera.profiles import CameraProfile
from iriskey.camera.source import CameraSource
from iriskey.core.bus import FrameBus
from iriskey.sinks.preview_stream import PREVIEW_ENCODER

PROFILES = ("eye-60", "eye-120", "wide-56", "full-14")
WORKLOADS = ("w1", "w2", "w3")
VIDEO = EncoderSettings()  # recorder default (D16)
PREVIEW = PREVIEW_ENCODER  # A13
ENCODE = {"none": (), "video": (VIDEO,), "preview": (PREVIEW,), "video+preview": (VIDEO, PREVIEW)}
TARGET = re.compile(r"[a-z0-9 _-]{0,40}")
CAPACITY_MARGIN = 1.2  # collector room above (warm-up + seconds) x fps


class DiscardOutput:
    """Encoder output that counts bytes and keeps none (no image leaves the process)."""

    def __init__(self) -> None:
        self.bytes = 0

    def writable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def readable(self) -> bool:
        return False

    def write(self, data: bytes | bytearray | memoryview) -> int:
        size = memoryview(data).nbytes
        self.bytes += size
        return size

    def flush(self) -> None:
        return None

    def close(self) -> None:
        return None


def _error_name(exc: BaseException) -> str:
    return type(exc).__name__  # class only: no paths or names in reports


def measure(
    source: CameraSource,
    own: Callable[[CameraSource], AbstractContextManager[Any]],
    *,
    seconds: float,
    warmup: float,
    encoders: tuple[EncoderSettings, ...] = (),
    sampler: SystemSampler | None = None,
    clock: Callable[[], int] = time.monotonic_ns,
    workload: tuple[str, Callable[[Any], Any]] | None = None,
) -> dict[str, Any]:
    """One run: own and start ``source``, start the encoders, measure ``seconds`` after
    ``warmup`` seconds of sensor time, stop. Always returns a result; ``error`` names
    the first failure (exception class only). Every started part is stopped."""
    capacity = max(2, math.ceil((warmup + seconds) * source.info.fps * CAPACITY_MARGIN))
    collector = TimingCollector(capacity, warmup_ns=int(warmup * 1e9), clock=clock)
    tap = None
    on_frame: Callable[[Any], None] = collector
    if workload is not None:
        from iriskey.bench.workloads import WorkloadTap

        tap = WorkloadTap(collector, workload[1], capacity=capacity, clock=clock)
        on_frame = tap
    sampler = sampler or SystemSampler()
    outputs = [DiscardOutput() for _ in encoders]
    errors: list[str] = []
    stats = None
    startup_s: float | None = None
    info = source.info
    t_open = time.monotonic()
    try:
        with own(source):
            startup_s = time.monotonic() - t_open
            manager = CaptureManager(source, FrameBus(), on_frame=on_frame)
            manager.start()
            handles: list[int] = []
            sampling = False
            try:
                for settings, out in zip(encoders, outputs, strict=True):
                    handles.append(manager.start_video(settings, out))  # type: ignore[arg-type]
                collector.arm()
                sampler.start()
                sampling = True
                end = time.monotonic() + warmup + seconds
                while time.monotonic() < end and manager.running:
                    time.sleep(0.2)
            except Exception as exc:  # noqa: BLE001 - recorded; cleanup below
                errors.append(_error_name(exc))
            finally:
                collector.disarm()  # the encoder stop is not measured
                if sampling:
                    sampler.stop()
                for handle in handles:
                    try:
                        manager.stop_video(handle)
                    except Exception as exc:  # noqa: BLE001 - recorded; keep stopping
                        errors.append(_error_name(exc))
                info = manager.info
                manager.stop()
                stats = manager.stats()
                if manager.error is not None:
                    errors.insert(0, _error_name(manager.error))
    except Exception as exc:  # noqa: BLE001 - open/close failure: still report the run
        errors.append(_error_name(exc))
    result: dict[str, Any] = {
        "source": info.name,
        "size": [info.width, info.height],
        "applied_fps": round(info.fps, 3),
        "seconds": seconds,
        "warmup_s": warmup,
        "startup_s": None if startup_s is None else round(startup_s, 2),
        "encoders": [
            {"frame_skip": s.frame_skip, "bitrate": s.bitrate, "mb_out": round(o.bytes / 1e6, 1)}
            for s, o in zip(encoders, outputs, strict=True)
        ],
        "controls": collector.controls,
        "capture": None
        if stats is None
        else {"frames": stats.frames, "sensor_gaps": stats.sensor_gaps},
        "collector_overflow": collector.overflow,
        "error": errors[0] if errors else None,
        "workload": {"name": "w1"} if workload is None else {"name": workload[0], **tap.summary()},  # type: ignore[union-attr]
        "system": sampler.summary(),
        "frame_duration_us": None,
        "timing": None,
        "latency_clock": None,
        "latency_ms": None,
    }
    stamps = collector.stamps()
    if len(stamps) >= 2:
        durations = collector.durations_us()
        if durations.size:
            period_ns = float(statistics.median(durations.tolist())) * 1000
            result["frame_duration_us"] = {
                "min": float(durations.min()),
                "max": float(durations.max()),
            }
        else:
            period_ns = 1e9 / info.fps
        result["timing"] = analyse_intervals(stamps.tolist(), period_ns).as_dict()
        delays = collector.delays()
        # Delivery latency (SensorTimestamp -> capture thread, after the copy), reported
        # only if the clocks are evidently the same (all delays in (0, 1 s)).
        if same_clock(delays.tolist()):
            result["latency_clock"] = "SensorTimestamp vs time.monotonic_ns (same clock)"
            result["latency_ms"] = vars(latency_stats(delays.tolist()))
        else:
            result["latency_clock"] = "different clocks: latency not reported"
            if workload is not None:
                result["workload"]["end_latency_ms"] = None  # same clock rule (ISSUE-045)
    return result


def with_fps(profile: CameraProfile, fps: float | None) -> CameraProfile:
    """The same mode and controls at a lower frame rate (diagnostic sweep, ISSUE-015).

    Only lowering is allowed: the profile's rate is already the mode's limit, and a
    longer period always fits the profile's exposure."""
    if fps is None:
        return profile
    if not (isinstance(fps, int | float) and math.isfinite(fps) and 0 < fps <= profile.fps):
        raise ValueError(f"fps must be in (0, {profile.fps}] for {profile.name}, got {fps!r}")
    return dataclasses.replace(profile, fps=float(fps))


def _camera_processes() -> list[str]:
    from iriskey.camera.ownership import foreign_camera_processes

    return [str(p) for p in foreign_camera_processes()]


def _one_mode(name: str, args: argparse.Namespace) -> dict[str, Any]:
    from iriskey.camera.ownership import owned_camera
    from iriskey.camera.picamera2_source import Picamera2Source
    from iriskey.camera.profiles import load_profile

    encoders = ENCODE[args.encode]
    profile = with_fps(load_profile(name), args.fps)
    source = Picamera2Source(profile, max_encoders=max(1, len(encoders)))
    workload = None
    if args.workload != "w1":
        from iriskey.bench.workloads import make_workload

        workload = (args.workload, make_workload(args.workload))
    result = measure(
        source,
        owned_camera,
        seconds=args.seconds,
        warmup=args.warmup,
        encoders=encoders,
        workload=workload,
    )
    result["requested_fps"] = profile.fps
    result["requested_controls"] = {
        "ExposureTime": profile.exposure_time_us,
        "AnalogueGain": profile.analogue_gain,
        "LensPosition": profile.lens_position,
    }
    return result


def _runs(
    args: argparse.Namespace,
    one_mode: Callable[[str, argparse.Namespace], dict[str, Any]] = _one_mode,
) -> Iterator[tuple[str, dict[str, Any]]]:
    for i, name in enumerate(args.profile or PROFILES):
        if i:
            time.sleep(args.pause)  # let the camera close fully before the next mode
        key = name if args.fps is None else f"{name}@{args.fps:g}"
        try:
            result = one_mode(name, args)
        except Exception as exc:  # noqa: BLE001 - one failed mode never loses the others
            result = {"error": _error_name(exc)}
        yield key, result


def main(
    argv: list[str] | None = None,
    one_mode: Callable[[str, argparse.Namespace], dict[str, Any]] = _one_mode,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", action="append", choices=PROFILES, help="repeatable")
    parser.add_argument("--seconds", type=float, default=600.0, help="measured time per mode")
    parser.add_argument("--warmup", type=float, default=2.0, help="seconds not measured")
    parser.add_argument("--encode", choices=sorted(ENCODE), default="none")
    parser.add_argument("--pause", type=float, default=5.0, help="seconds between modes")
    parser.add_argument("--fps", type=float, help="lower frame rate, same mode (diagnostic)")
    parser.add_argument("--workload", choices=WORKLOADS, default="w1", help="G1 per-frame work")
    parser.add_argument(
        "--target", default="", help="what the camera looks at (non-human), e.g. 'printed eye'"
    )
    args = parser.parse_args(argv)
    numbers = (args.seconds, args.warmup, args.pause)
    if not all(math.isfinite(v) for v in numbers) or args.seconds <= 0 or min(numbers) < 0:
        parser.error("--seconds must be finite and > 0; --warmup and --pause finite and >= 0")
    if not TARGET.fullmatch(args.target):
        parser.error("--target: use 0-40 of a-z, 0-9, space, '-' or '_' (no names or hosts)")
    if args.fps is not None:
        from iriskey.camera.profiles import load_profile

        for name in args.profile or PROFILES:
            try:
                with_fps(load_profile(name), args.fps)
            except ValueError as exc:
                parser.error(str(exc))
    busy = _camera_processes()
    if busy:
        print(json.dumps({"error": "camera busy", "processes": len(busy)}))
        return 3
    runs = {}
    for key, result in _runs(args, one_mode):
        runs[key] = result
        print(json.dumps({"mode": key, **result}), flush=True)
    summary = {
        "task": "P2-T1" if args.workload == "w1" else "P3-T1",
        "evidence": "physical camera",
        "target": args.target,
        "encode": args.encode,
        "workload": args.workload,
        "runs": runs,
    }
    print(json.dumps(summary))
    return 0 if all(r.get("error") is None for r in runs.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
