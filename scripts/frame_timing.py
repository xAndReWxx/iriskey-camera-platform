"""P2-T1: frame rate, drops and timestamp jitter per camera mode (Sprint 3).

Evidence: **physical camera** on the Pi (non-human target only). Measures the platform's
real path: ``owned_camera()`` → ``Picamera2Source`` → ``CaptureManager`` (capture thread).
Timing comes from ``SensorTimestamp`` (``iriskey.bench.metrics``); temperature, throttle
state, CPU and RSS are sampled every second (``iriskey.bench.system``).

``--encode`` adds the hardware H.264 encoders of Sprint 2 into a stream that **discards**
every byte (nothing is written to disk or the network), to measure their cost on the
capture rate (ISSUE-015, ISSUE-026): ``video`` = recorder settings (every 2nd frame,
8 Mbit/s), ``preview`` = preview settings (every 6th frame, 2 Mbit/s).

Prints one JSON document with numbers only (no frame data, no paths, no host names).

    .venv/bin/python scripts/frame_timing.py --seconds 600
    .venv/bin/python scripts/frame_timing.py --profile eye-120 --seconds 120 --encode video
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import statistics
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any

from iriskey.bench.metrics import analyse_intervals, latency_stats
from iriskey.bench.system import SystemSampler
from iriskey.camera.capabilities import EncoderSettings
from iriskey.camera.capture import CaptureManager
from iriskey.camera.profiles import CameraProfile
from iriskey.camera.source import CameraSource
from iriskey.core.bus import FrameBus
from iriskey.core.frame import Frame
from iriskey.sinks.preview_stream import PREVIEW_ENCODER

PROFILES = ("eye-120", "wide-56", "full-14")
VIDEO = EncoderSettings()  # recorder default (D16)
PREVIEW = PREVIEW_ENCODER  # A13
ENCODE = {"none": (), "video": (VIDEO,), "preview": (PREVIEW,), "video+preview": (VIDEO, PREVIEW)}
MAX_LATENCY_NS = 10_000_000_000  # outside (0, 10 s): the clocks differ, latency not reported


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


@dataclass
class Collector:
    """Runs on the capture thread (``on_frame``): keeps only numbers."""

    warmup_ns: int
    clock: Callable[[], int] = time.monotonic_ns
    first_ts: int | None = None
    stamps: list[int] = field(default_factory=list)
    latencies: list[int] = field(default_factory=list)
    durations_us: list[float] = field(default_factory=list)
    controls: dict[str, float] = field(default_factory=dict)

    def __call__(self, frame: Frame) -> None:
        now = self.clock()
        if self.first_ts is None:
            self.first_ts = frame.sensor_ts_ns
        if frame.sensor_ts_ns - self.first_ts < self.warmup_ns:
            return
        self.stamps.append(frame.sensor_ts_ns)
        self.latencies.append(now - frame.sensor_ts_ns)
        m = frame.metadata
        if "FrameDuration" in m:
            self.durations_us.append(float(m["FrameDuration"]))
        if not self.controls:
            for key in ("ExposureTime", "AnalogueGain", "LensPosition"):
                if key in m:
                    self.controls[key] = round(float(m[key]), 3)


def measure(
    source: CameraSource,
    own: Callable[[CameraSource], AbstractContextManager[Any]],
    *,
    seconds: float,
    warmup: float,
    encoders: tuple[EncoderSettings, ...] = (),
    sampler: SystemSampler | None = None,
    clock: Callable[[], int] = time.monotonic_ns,
) -> dict[str, Any]:
    """One run: own and start ``source``, capture for ``warmup + seconds``, analyse."""
    collector = Collector(warmup_ns=int(warmup * 1e9), clock=clock)
    sampler = sampler or SystemSampler()
    outputs = [DiscardOutput() for _ in encoders]
    error: str | None = None
    t_open = time.monotonic()
    with own(source):
        startup_s = time.monotonic() - t_open
        manager = CaptureManager(source, FrameBus(), on_frame=collector)
        manager.start()
        handles: list[int] = []
        try:
            for settings, out in zip(encoders, outputs, strict=True):
                handles.append(manager.start_video(settings, out))  # type: ignore[arg-type]
            sampler.start()
            end = time.monotonic() + warmup + seconds
            while time.monotonic() < end and manager.running:
                time.sleep(0.2)
            sampler.stop()
            for handle in handles:
                manager.stop_video(handle)
        finally:
            stats = manager.stats()
            manager.stop()
            if manager.error is not None:
                error = type(manager.error).__name__
        info = source.info
    result: dict[str, Any] = {
        "source": info.name,
        "size": [info.width, info.height],
        "applied_fps": round(info.fps, 3),
        "seconds": seconds,
        "warmup_s": warmup,
        "startup_s": round(startup_s, 2),
        "encoders": [
            {"frame_skip": s.frame_skip, "bitrate": s.bitrate, "mb_out": round(o.bytes / 1e6, 1)}
            for s, o in zip(encoders, outputs, strict=True)
        ],
        "controls": collector.controls,
        "capture": {"frames": stats.frames, "sensor_gaps": stats.sensor_gaps},
        "error": error,
        "system": sampler.summary(),
    }
    if len(collector.stamps) >= 2:
        if collector.durations_us:
            period_ns = statistics.median(collector.durations_us) * 1000
        else:
            period_ns = 1e9 / info.fps
        result["frame_duration_us"] = (
            {"min": min(collector.durations_us), "max": max(collector.durations_us)}
            if collector.durations_us
            else None
        )
        result["timing"] = analyse_intervals(collector.stamps, period_ns).as_dict()
        lat = collector.latencies
        if all(0 < v < MAX_LATENCY_NS for v in lat):
            result["latency_ms"] = vars(latency_stats(lat))
        else:
            result["latency_ms"] = None  # SensorTimestamp is not on time.monotonic_ns here
    else:
        result["timing"] = None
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


def _runs(args: argparse.Namespace) -> Iterator[tuple[str, dict[str, Any]]]:
    from iriskey.camera.ownership import owned_camera
    from iriskey.camera.picamera2_source import Picamera2Source
    from iriskey.camera.profiles import load_profile

    encoders = ENCODE[args.encode]
    for i, name in enumerate(args.profile or PROFILES):
        if i:
            time.sleep(args.pause)  # let the camera close fully before the next mode
        profile = with_fps(load_profile(name), args.fps)
        source = Picamera2Source(profile, max_encoders=max(1, len(encoders)))
        result = measure(
            source, owned_camera, seconds=args.seconds, warmup=args.warmup, encoders=encoders
        )
        result["requested_fps"] = profile.fps
        result["requested_controls"] = {
            "ExposureTime": profile.exposure_time_us,
            "AnalogueGain": profile.analogue_gain,
            "LensPosition": profile.lens_position,
        }
        yield (name if args.fps is None else f"{name}@{args.fps:g}"), result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", action="append", choices=PROFILES, help="repeatable")
    parser.add_argument("--seconds", type=float, default=600.0, help="measured time per mode")
    parser.add_argument("--warmup", type=float, default=2.0, help="seconds not measured")
    parser.add_argument("--encode", choices=sorted(ENCODE), default="none")
    parser.add_argument("--pause", type=float, default=5.0, help="seconds between modes")
    parser.add_argument("--fps", type=float, help="lower frame rate, same mode (diagnostic)")
    parser.add_argument("--target", default="", help="what the camera looks at (non-human)")
    args = parser.parse_args(argv)
    if args.seconds <= 0 or args.warmup < 0:
        parser.error("--seconds must be > 0 and --warmup >= 0")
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
    for name, result in _runs(args):
        runs[name] = result
        print(f"{name}: done", file=sys.stderr, flush=True)
    summary = {
        "task": "P2-T1",
        "evidence": "physical camera",
        "target": args.target,
        "encode": args.encode,
        "runs": runs,
    }
    print(json.dumps(summary, indent=1))
    return 0 if all(r["error"] is None for r in runs.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
