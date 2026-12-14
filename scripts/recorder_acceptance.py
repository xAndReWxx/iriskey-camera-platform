"""P1-T6 acceptance run on the Pi (D16). Evidence: physical camera, non-human target.

Runs H.264 video for ``--minutes`` and, at the same time, repeated raw Y bursts of
``--burst-seconds`` (the next burst starts when the previous one is on the card).
Prints one JSON summary with numbers only (no paths, no frame data). Pass: every burst
complete with 0 recorder drops, video ran the whole time, capture had no error.

Recordings go to a temporary folder under ``~/iriskey-data`` and are deleted at the end
unless ``--keep`` (they are biometric-class data: never copy them off the Pi).

    .venv/bin/python scripts/recorder_acceptance.py --minutes 5 --burst-seconds 5
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.core.bus import FrameBus
from iriskey.sinks.burst import RawBurstRecorder
from iriskey.sinks.datadir import DataDir
from iriskey.sinks.video import VideoRecorder

DATA_DIR = Path.home() / "iriskey-data"


def _run(args: list[str]) -> str:
    exe = shutil.which(args[0])
    if exe is None:
        return ""
    out = subprocess.run([exe, *args[1:]], capture_output=True, text=True, check=False)  # noqa: S603
    return out.stdout.strip()


def _video_packets(path: Path) -> int | None:
    text = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_packets",
            "-show_entries",
            "stream=nb_read_packets",
            "-of",
            "csv=p=0",
            str(path),
        ]
    )
    first = next((line for line in text.splitlines() if line.strip()), "")
    return int(first) if first.strip().isdigit() else None  # MPEG-TS: printed per program


def _rss_mb() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return 0.0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--minutes", type=float, default=5.0)
    parser.add_argument("--burst-seconds", type=float, default=5.0)
    parser.add_argument("--profile", default="eye-120")
    parser.add_argument("--keep", action="store_true", help="keep the recordings")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="acceptance-", dir=DATA_DIR))
    bursts: list[dict] = []
    peak_rss = 0.0
    try:
        source = Picamera2Source(load_profile(args.profile))
        with owned_camera(source):
            manager = CaptureManager(source, FrameBus())
            manager.start()
            data = DataDir(work)
            time.sleep(1.0)
            video = VideoRecorder(manager, data, max_seconds=args.minutes * 60 + 60)
            video_path = video.start()
            recorder = RawBurstRecorder(manager.bus, data, source.info, profile=args.profile)
            end = time.monotonic() + args.minutes * 60
            while time.monotonic() + args.burst_seconds < end and manager.running:
                t0 = time.monotonic()
                burst = recorder.start(args.burst_seconds)
                while not burst.done:
                    peak_rss = max(peak_rss, _rss_mb())
                    time.sleep(0.5)
                r = burst.wait(0)
                fps = (r.frames_written - 1) / r.sensor_seconds if r.sensor_seconds else 0.0
                bursts.append(
                    {
                        "complete": r.complete,
                        "frames": r.frames_written,
                        "fps": round(fps, 1),
                        "recorder_drops": r.recorder_drops,
                        "sensor_gaps": r.sensor_gaps,
                        "seconds_to_card": round(time.monotonic() - t0, 1),
                        "peak_queue_mb": round(r.max_queued_bytes / 1e6),
                        "error": r.error,
                    }
                )
                time.sleep(2.0)
            while time.monotonic() < end and manager.running:
                time.sleep(0.5)
            result = video.stop()
            stats = manager.stats()
            manager.stop()
            error = manager.error
        summary = {
            "evidence": "physical camera",
            "minutes": args.minutes,
            "profile": args.profile,
            "capture": {
                "frames": stats.frames,
                "sensor_gaps": stats.sensor_gaps,
                "error": None if error is None else type(error).__name__,
            },
            "video": {
                "seconds": round(result.seconds, 1) if result else None,
                "mb": round(result.size_bytes / 1e6, 1) if result else None,
                "packets": _video_packets(video_path),
                "stopped_by": result.stopped_by if result else None,
            },
            "bursts": bursts,
            "total_recorder_drops": sum(b["recorder_drops"] for b in bursts),
            "peak_rss_mb": round(peak_rss),
            "throttled": _run(["vcgencmd", "get_throttled"]),
            "temp": _run(["vcgencmd", "measure_temp"]),
        }
        ok = (
            error is None
            and bursts
            and all(b["complete"] and b["recorder_drops"] == 0 for b in bursts)
            and result is not None
            and result.stopped_by == "user"
        )
        summary["pass"] = bool(ok)
        print(json.dumps(summary, indent=1))
        return 0 if ok else 1
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
