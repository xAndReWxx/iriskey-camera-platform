"""P5-T5 (Sprint 7): see your eye in a window on the Pi's own screen, record bursts.

One process owns the camera (``owned_camera``) and does both: a live window (OpenCV,
half size, on the local screen only; no network, nothing saved) and, on a key press, a
5 s raw burst sealed into ``~/iriskey-data/subjects/<code>/`` (S7-T1). When you quit,
every burst of this session is analysed here (``eye_analysis``: numbers only) and the
results are written next to ``~`` as JSON lines.

Keys in the window:  R / Space = record 5 s   E / e = exposure up / down
                     G / g = gain up / down   A = auto exposure on / off
                     Q / Esc = quit (then analysis)

The status line shows the exposure and gain **the camera used** (frame metadata), also
with auto exposure. E/e/G/g switch auto exposure off and start from the current values.
Each burst stores the AE state and the exposure/gain read from the frames during it.

The window shows every 3rd frame (``--show-every``) at half size (``--scale``), so the
capture keeps 60 fps while recording (P5-T5 lost ~12 fps with every frame shown).

    .venv/bin/python scripts/eye_capture.py --subject s001          # eye-60-auto
    .venv/bin/python scripts/eye_capture.py --measure 30            # no person, no recording

``--measure N``: no analysis; runs the window for N s and prints the capture rate and
the frames lost (from SensorTimestamp), as one JSON line. With ``--measure-burst`` it
also records one sealed 5 s burst (from second 3) into a temporary folder in the data
dir, never a subject folder, and deletes that folder afterwards. **No person in view.**

Visible light only (IR boards unplugged). Run it from a terminal on the Pi desktop.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from iriskey.app.config import load_config
from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import owned_camera
from iriskey.camera.profiles import load_profile
from iriskey.camera.replay_source import FileReplaySource, ReplayFormatError
from iriskey.core.bus import FrameBus
from iriskey.core.recording import error_text
from iriskey.core.sealed import DataKey
from iriskey.modules.eye import EyePipeline
from iriskey.sinks.burst import RawBurstRecorder
from iriskey.sinks.datadir import DataDir, DataDirError

WINDOW = "IrisKey eye (R record, A auto, E/e exposure, G/g gain, Q quit)"
BURST_SECONDS = 5.0
EYE = EyePipeline.SETTINGS
GAIN_STEPS = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 11.0, 16.0)


@dataclass
class Exposure:
    """Exposure (us), gain and auto exposure changed by keys, kept inside the mode."""

    exposure_us: int
    gain: float
    max_exposure_us: int
    auto: bool = False

    def follow(self, metadata: Mapping[str, object]) -> None:
        """While AE is on, track what the camera chose (so A/E/G start from there)."""
        if not self.auto:
            return
        exp, gain = metadata.get("ExposureTime"), metadata.get("AnalogueGain")
        if isinstance(exp, int | float) and not isinstance(exp, bool):
            self.exposure_us = max(100, min(self.max_exposure_us, int(exp)))
        if isinstance(gain, int | float) and not isinstance(gain, bool):
            self.gain = max(GAIN_STEPS[0], min(GAIN_STEPS[-1], float(gain)))

    def key(self, ch: str) -> bool:
        """Apply one key; True if a control changed."""
        before = (self.exposure_us, self.gain, self.auto)
        if ch in ("A", "a"):
            self.auto = not self.auto
            return True
        if ch in ("E", "e", "G", "g"):
            self.auto = False  # a manual key ends auto exposure
        if ch == "E":
            self.exposure_us = min(self.max_exposure_us, int(self.exposure_us * 1.25) + 1)
        elif ch == "e":
            self.exposure_us = max(100, int(self.exposure_us / 1.25))
        elif ch in ("G", "g"):
            steps = list(GAIN_STEPS)
            i = min(range(len(steps)), key=lambda k: abs(steps[k] - self.gain))
            i = min(i + 1, len(steps) - 1) if ch == "G" else max(i - 1, 0)
            self.gain = steps[i]
        return (self.exposure_us, self.gain, self.auto) != before

    def controls(self) -> dict[str, float]:
        if self.auto:
            return {"AeEnable": True}
        return {"AeEnable": False, "ExposureTime": self.exposure_us, "AnalogueGain": self.gain}


def metadata_settings(metadata: Mapping[str, object]) -> tuple[float, float] | None:
    """(exposure us, gain) the camera used for a frame, or None if not reported."""
    exp, gain = metadata.get("ExposureTime"), metadata.get("AnalogueGain")
    ok = all(isinstance(v, int | float) and not isinstance(v, bool) for v in (exp, gain))
    return (float(exp), float(gain)) if ok else None  # type: ignore[arg-type]


def settings_summary(samples: list[tuple[float, float]]) -> dict[str, float | int | None]:
    """Median/min/max exposure and gain over the frames seen during a burst."""
    if not samples:
        return {"samples": 0, "exposure_us_median": None, "gain_median": None}
    exps = sorted(s[0] for s in samples)
    gains = sorted(s[1] for s in samples)
    return {
        "samples": len(samples),
        "exposure_us_median": statistics.median(exps),
        "exposure_us_min": exps[0],
        "exposure_us_max": exps[-1],
        "gain_median": round(statistics.median(gains), 3),
        "gain_min": round(gains[0], 3),
        "gain_max": round(gains[-1], 3),
    }


@dataclass
class CaptureGaps:
    """Frames the capture lost, from (delivered index, SensorTimestamp) of the frames the
    window saw: between two seen frames the sensor made round(dt / period) frames, the
    capture delivered (index difference) of them. Works with a latest-only view."""

    period_ns: float
    first: tuple[int, int] | None = None
    last: tuple[int, int] | None = None
    lost: int = 0

    def add(self, index: int, ts_ns: int) -> None:
        if self.last is not None and index > self.last[0] and ts_ns > self.last[1]:
            sensor = round((ts_ns - self.last[1]) / self.period_ns)
            self.lost += max(0, sensor - (index - self.last[0]))
        if self.first is None:
            self.first = (index, ts_ns)
        self.last = (index, ts_ns)

    def report(self) -> dict[str, float | int | None]:
        if self.first is None or self.last is None or self.last[1] <= self.first[1]:
            return {"delivered_fps": None, "sensor_frames": 0, "capture_lost": 0}
        seconds = (self.last[1] - self.first[1]) / 1e9
        delivered = self.last[0] - self.first[0]
        sensor = delivered + self.lost
        return {
            "seconds": round(seconds, 2),
            "delivered_fps": round(delivered / seconds, 2),
            "sensor_frames": sensor,
            "capture_lost": self.lost,
            "lost_pct": round(100.0 * self.lost / sensor, 2) if sensor else 0.0,
        }


def overlay(y: np.ndarray, text: str, recording: bool, scale: int = 2) -> np.ndarray:
    """1/scale-size BGR view with a centre cross and a status line (display only)."""
    import cv2

    small = np.ascontiguousarray(y[::scale, ::scale])
    view = cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
    h, w = small.shape
    cv2.line(view, (w // 2 - 20, h // 2), (w // 2 + 20, h // 2), (0, 255, 0), 1)
    cv2.line(view, (w // 2, h // 2 - 20), (w // 2, h // 2 + 20), (0, 255, 0), 1)
    cv2.rectangle(view, (0, 0), (w, 26), (0, 0, 0), -1)
    cv2.putText(view, text, (6, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    if recording:
        cv2.circle(view, (w - 20, 13), 8, (0, 0, 255), -1)
    return view


def main(argv: list[str] | None = None) -> int:
    """Runs the session; a ``--measure-burst`` scratch folder is removed on every way
    out (error, Ctrl+C, timeout), never only on success (code review)."""
    scratch_dirs: list[Path] = []
    try:
        return _main(argv, scratch_dirs)
    finally:
        for folder in scratch_dirs:
            shutil.rmtree(folder, ignore_errors=True)


def _main(argv: list[str] | None, scratch_dirs: list[Path]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--subject", default="s001")
    parser.add_argument("--profile", default="eye-60-auto")
    parser.add_argument("--exposure-us", type=int, default=16000, help="start if AE is off")
    parser.add_argument("--gain", type=float, default=8.0, help="start if AE is off")
    parser.add_argument("--show-every", type=int, default=3, help="show every Nth frame")
    parser.add_argument("--scale", type=int, choices=(2, 3, 4), default=2, help="1/N size")
    parser.add_argument("--measure", type=float, help="seconds: measure only (no person)")
    parser.add_argument("--measure-burst", action="store_true", help="with --measure")
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    if args.show_every < 1:
        parser.error("--show-every must be >= 1")
    if args.measure is not None and not 10 <= args.measure <= 600:
        parser.error("--measure must be 10..600 seconds")
    if args.measure_burst and args.measure is None:
        parser.error("--measure-burst needs --measure")

    import cv2

    from iriskey.camera.picamera2_source import Picamera2Source

    measuring = args.measure is not None
    key: DataKey | None = None
    data: DataDir | None = None
    scratch: Path | None = None
    if not measuring or args.measure_burst:  # --measure alone touches no data at all
        config = load_config(args.config)
        config.check_keys_dir()
        key = DataKey.load(config.data_key_path)
        reserve = config.reserve_mb * 1024 * 1024
        base = DataDir(config.data_path, reserve_bytes=reserve, key=key)
        if measuring:  # never a subject folder; removed at the end
            scratch = Path(tempfile.mkdtemp(prefix=".measure-", dir=config.data_path))
            scratch_dirs.append(scratch)  # removed by main() whatever happens
            data = DataDir(scratch, reserve_bytes=reserve, key=key)
        else:
            data = base.for_subject(args.subject)
    profile = load_profile(args.profile)
    period_us = int(1e6 / profile.fps)
    exposure = Exposure(
        min(args.exposure_us, period_us - 500),
        args.gain,
        period_us - 500,
        auto=profile.auto_exposure,
    )
    gaps = CaptureGaps(1e9 / profile.fps)
    bursts: list[dict[str, object]] = []  # name + the settings used for it (code review)
    stamp = time.strftime("%Y%m%dT%H%M%S")

    source = Picamera2Source(profile)
    with owned_camera(source):
        manager = CaptureManager(source, FrameBus())
        manager.start()
        try:
            manager.set_controls(exposure.controls())
            view = manager.bus.subscribe("eye-view", "latest")
            ends = time.monotonic() + args.measure if measuring else None
            shown = -args.show_every
            seen: tuple[float, float] | None = None
            recorder = None
            if data is not None:
                recorder = RawBurstRecorder(manager.bus, data, manager.info, profile=args.profile)
            cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
            burst = None
            while manager.running:
                try:
                    frame = view.get(timeout=1.0)
                except TimeoutError:
                    continue
                gaps.add(frame.index, frame.sensor_ts_ns)
                seen = metadata_settings(frame.metadata) or seen
                exposure.follow(frame.metadata)
                rec = burst is not None and not burst.done
                if rec and seen is not None:
                    bursts[-1]["seen"].append(seen)  # type: ignore[union-attr]
                if ends is not None and time.monotonic() >= ends:
                    break
                auto_burst = measuring and recorder is not None and burst is None
                if auto_burst and ends is not None and ends - time.monotonic() < args.measure - 3:
                    burst = recorder.start(BURST_SECONDS)  # type: ignore[union-attr]
                    bursts.append({"name": burst.name, "burst": burst, "seen": []})
                if frame.index - shown < args.show_every:
                    continue  # lighter window: the capture keeps its frame rate
                shown = frame.index
                level = float(frame.pixels[::8, ::8].mean())
                exp_ms = seen[0] / 1000 if seen else exposure.exposure_us / 1000
                gain = seen[1] if seen else exposure.gain
                text = (
                    f"{'AUTO' if exposure.auto else 'man'} exp {exp_ms:.1f} ms gain {gain:.1f}  "
                    f"level {level:.0f}  bursts {len(bursts)}" + ("  REC" if rec else "")
                )
                cv2.imshow(WINDOW, overlay(frame.pixels, text, rec, args.scale))
                k = cv2.waitKey(10) & 0xFF
                if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                    break  # the window was closed with its X button
                ch = chr(k) if k < 128 else ""
                if k == 27 or ch in ("q", "Q"):
                    break
                if ch in ("r", "R", " ") and recorder is not None and not recorder.active:
                    try:
                        burst = recorder.start(BURST_SECONDS)
                    except (DataDirError, OSError, ValueError) as exc:
                        print(json.dumps({"burst_refused": error_text(exc)}), flush=True)
                        continue
                    bursts.append(
                        {
                            "name": burst.name,
                            "burst": burst,
                            "auto_exposure": exposure.auto,
                            "seen": [] if seen is None else [seen],
                        }
                    )
                    print(json.dumps({"burst_started": burst.name}), flush=True)
                elif ch and exposure.key(ch):
                    manager.set_controls(exposure.controls())
            if burst is not None:
                result = burst.wait(120)
                print(
                    json.dumps(
                        {
                            "burst": result.name,
                            "complete": result.complete,
                            "frames": result.frames_written,
                            "recorder_drops": result.recorder_drops,
                            "error": result.error,
                        }
                    ),
                    flush=True,
                )
        finally:
            cv2.destroyAllWindows()
            manager.stop()

    if measuring:
        line: dict[str, object] = {
            "evidence": "physical camera",
            "profile": args.profile,
            "show_every": args.show_every,
            "scale": args.scale,
            **gaps.report(),
        }
        if bursts:
            result = bursts[0]["burst"].wait(120)  # type: ignore[attr-defined]
            line["burst_frames"] = result.frames_written
            line["burst_recorder_drops"] = result.recorder_drops
            line["burst_complete"] = result.complete
        print(json.dumps(line), flush=True)
        return 0
    if not bursts:
        print("no burst recorded")
        return 0
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from eye_analysis import analyse

    # Numbers only, but about one subject: 0600, named per subject (ISSUE-054).
    out = Path.home() / f"iriskey-eye-{args.subject}-{stamp}-results.jsonl"
    print(f"analysing {len(bursts)} burst(s)...", flush=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as results:
        for entry in bursts:
            result = entry["burst"].wait(120)  # type: ignore[attr-defined]
            try:
                with FileReplaySource(result.path, key=key, salvage=not result.complete) as replay:
                    report = analyse(
                        replay,
                        distance_mm=EYE["distance_mm"].default,
                        px_per_mm=EYE["px_per_mm"].default,
                        quality_every=EYE["quality_every"].default,
                        max_blink_ms=EYE["max_blink_ms"].default,
                    )
            except ReplayFormatError as exc:
                print(f"{entry['name']}: not readable ({exc})", flush=True)
                continue
            line = {
                "recording": entry["name"],
                "auto_exposure": entry["auto_exposure"],
                **settings_summary(entry["seen"]),  # type: ignore[arg-type]
                "complete": result.complete,
                "recorder_drops": result.recorder_drops,
                "report": report,
            }
            results.write(json.dumps(line) + "\n")
            print(f"{entry['name']}: found {report['found_pct']} %", flush=True)
    print(f"results: {out.name}. Tell Claude in the chat that you are done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
