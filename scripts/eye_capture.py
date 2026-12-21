"""P5-T5 (Sprint 7): see your eye in a window on the Pi's own screen, record bursts.

One process owns the camera (``owned_camera``) and does both: a live window (OpenCV,
half size, on the local screen only; no network, nothing saved) and, on a key press, a
5 s raw burst sealed into ``~/iriskey-data/subjects/<code>/`` (S7-T1). When you quit,
every burst of this session is analysed here (``eye_analysis``: numbers only) and the
results are written next to ``~`` as JSON lines.

Keys in the window:  R / Space = record 5 s   E / e = exposure up / down
                     G / g = gain up / down   Q / Esc = quit (then analysis)

    .venv/bin/python scripts/eye_capture.py --subject s001

Visible light only (IR boards unplugged). Run it from a terminal on the Pi desktop.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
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

WINDOW = "IrisKey eye (R record, E/e exposure, G/g gain, Q quit)"
BURST_SECONDS = 5.0
EYE = EyePipeline.SETTINGS
GAIN_STEPS = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 11.0, 16.0)


@dataclass
class Exposure:
    """Exposure (us) and gain changed by keys, kept inside what the mode allows."""

    exposure_us: int
    gain: float
    max_exposure_us: int

    def key(self, ch: str) -> bool:
        """Apply one key; True if a control changed."""
        before = (self.exposure_us, self.gain)
        if ch == "E":
            self.exposure_us = min(self.max_exposure_us, int(self.exposure_us * 1.25) + 1)
        elif ch == "e":
            self.exposure_us = max(100, int(self.exposure_us / 1.25))
        elif ch in ("G", "g"):
            steps = list(GAIN_STEPS)
            i = min(range(len(steps)), key=lambda k: abs(steps[k] - self.gain))
            i = min(i + 1, len(steps) - 1) if ch == "G" else max(i - 1, 0)
            self.gain = steps[i]
        return (self.exposure_us, self.gain) != before

    def controls(self) -> dict[str, float]:
        return {"ExposureTime": self.exposure_us, "AnalogueGain": self.gain}


def overlay(y: np.ndarray, text: str, recording: bool) -> np.ndarray:
    """Half-size BGR view with a centre cross and a status line (display only)."""
    import cv2

    small = np.ascontiguousarray(y[::2, ::2])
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
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--subject", default="s001")
    parser.add_argument("--profile", default="eye-60")
    parser.add_argument("--exposure-us", type=int, default=16000, help="start (room light)")
    parser.add_argument("--gain", type=float, default=8.0, help="start (room light)")
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)

    import cv2

    from iriskey.camera.picamera2_source import Picamera2Source

    config = load_config(args.config)
    config.check_keys_dir()
    key = DataKey.load(config.data_key_path)
    base = DataDir(config.data_path, reserve_bytes=config.reserve_mb * 1024 * 1024, key=key)
    data = base.for_subject(args.subject)
    profile = load_profile(args.profile)
    period_us = int(1e6 / profile.fps)
    exposure = Exposure(min(args.exposure_us, period_us - 500), args.gain, period_us - 500)
    bursts: list[dict[str, object]] = []  # name + the settings used for it (code review)
    stamp = time.strftime("%Y%m%dT%H%M%S")

    source = Picamera2Source(profile)
    with owned_camera(source):
        manager = CaptureManager(source, FrameBus())
        manager.start()
        try:
            manager.set_controls(exposure.controls())
            view = manager.bus.subscribe("eye-view", "latest")
            recorder = RawBurstRecorder(manager.bus, data, manager.info, profile=args.profile)
            cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
            burst = None
            while manager.running:
                try:
                    frame = view.get(timeout=1.0)
                except TimeoutError:
                    continue
                level = float(frame.pixels[::8, ::8].mean())
                rec = burst is not None and not burst.done
                text = (
                    f"exp {exposure.exposure_us / 1000:.1f} ms  gain {exposure.gain:g}  "
                    f"level {level:.0f}/255  bursts {len(bursts)}" + ("  REC" if rec else "")
                )
                cv2.imshow(WINDOW, overlay(frame.pixels, text, rec))
                k = cv2.waitKey(10) & 0xFF
                if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                    break  # the window was closed with its X button
                ch = chr(k) if k < 128 else ""
                if k == 27 or ch in ("q", "Q"):
                    break
                if ch in ("r", "R", " ") and not recorder.active:
                    try:
                        burst = recorder.start(BURST_SECONDS)
                    except (DataDirError, OSError, ValueError) as exc:
                        print(json.dumps({"burst_refused": error_text(exc)}), flush=True)
                        continue
                    bursts.append({"name": burst.name, "burst": burst, **exposure.controls()})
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
                "exposure_us": entry["ExposureTime"],
                "gain": entry["AnalogueGain"],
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
