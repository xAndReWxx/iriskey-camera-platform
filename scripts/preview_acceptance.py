"""P1-T7 acceptance run on the Pi. Evidence: physical camera, non-human target.

Runs the H.264 recorder video (D16) and the preview stream together for ``--minutes``.
The preview listens on ``--host`` (one address of the Pi, e.g. its LAN address; never a
wildcard) and waits up to ``--wait`` seconds for the first viewer. Watch it from the
laptop with ``scripts/preview_check.py`` (or VLC through ``scripts/preview_proxy.py``);
both log in with the preview token (S7-T2).

Prints one JSON summary with numbers only (no paths, no frame data). Pass: the video ran
the whole time without error, the preview served a viewer the whole time with 0 encoder
errors, and the capture had no error. The recording is deleted at the end (biometric-class
data: never copy it off the Pi).

    .venv/bin/python scripts/preview_acceptance.py --host <pi-lan-address> --minutes 10
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.core.bus import FrameBus
from iriskey.core.sealed import DataKey
from iriskey.core.secret_file import load_secret_file
from iriskey.sinks.datadir import DataDir
from iriskey.sinks.preview_stream import DEFAULT_PORT, PreviewSettings, PreviewStream
from iriskey.sinks.video import VideoRecorder

DATA_DIR = Path.home() / "iriskey-data"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", required=True, help="one IP address of the Pi")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--minutes", type=float, default=10.0)
    parser.add_argument("--wait", type=float, default=120.0, help="s to wait for a viewer")
    parser.add_argument("--profile", default="eye-120")
    parser.add_argument("--token-file", type=Path, default=Path("~/.config/iriskey/preview.token"))
    args = parser.parse_args(argv)
    token = load_secret_file(args.token_file)  # S7-T2: viewers must log in

    # The acceptance runs on the trusted LAN with a non-human target (allow_lan, ISSUE-027).
    settings = PreviewSettings(enabled=True, host=args.host, port=args.port, allow_lan=True)
    work = Path(tempfile.mkdtemp(prefix="preview-acceptance-", dir=DATA_DIR))
    summary: dict[str, object] = {"profile": args.profile, "minutes": args.minutes}
    try:
        source = Picamera2Source(load_profile(args.profile), max_encoders=2)
        with owned_camera(source):
            manager = CaptureManager(source, FrameBus())
            manager.start()
            video = VideoRecorder(
                manager, DataDir(work, key=DataKey.generate()), max_seconds=args.minutes * 60 + 300
            )
            preview = PreviewStream(manager, settings, token=token)
            try:
                preview.start()
                print(f"listening; waiting up to {args.wait:.0f} s for a viewer", file=sys.stderr)
                deadline = time.monotonic() + args.wait
                while preview.stats().clients == 0 and time.monotonic() < deadline:
                    time.sleep(0.2)
                summary["viewer_connected"] = preview.stats().clients > 0
                video.start()
                f0, g0, t0 = manager.stats().frames, manager.stats().sensor_gaps, time.monotonic()
                min_clients = preview.stats().clients
                end = t0 + args.minutes * 60
                while time.monotonic() < end and manager.running:
                    time.sleep(1.0)
                    min_clients = min(min_clients, preview.stats().clients)
                elapsed = time.monotonic() - t0
                stats = manager.stats()
                summary["capture_fps"] = round((stats.frames - f0) / elapsed, 2)
                summary["sensor_gaps"] = stats.sensor_gaps - g0
                summary["applied_fps"] = source.info.fps
                summary["min_viewers"] = min_clients
            finally:
                result = video.stop()
                pstats = preview.stop()
                manager.stop()
            summary["video"] = (
                None
                if result is None
                else {
                    "seconds": round(result.seconds, 1),
                    "size_bytes": result.size_bytes,
                    "stopped_by": result.stopped_by,
                    "error": result.error,
                    "segments": len(result.segments),
                }
            )
            summary["preview"] = {
                "clients_total": pstats.clients_total,
                "clients_dropped_slow": pstats.clients_dropped_slow,
                "encoder_starts": pstats.encoder_starts,
                "encoder_errors": pstats.encoder_errors,
                "bytes_sent": pstats.bytes_sent,
                "last_error": pstats.last_error,
            }
            error = manager.error
            summary["capture_error"] = None if error is None else type(error).__name__
    finally:
        shutil.rmtree(work, ignore_errors=True)
    ok = (
        summary.get("viewer_connected") is True
        and summary.get("min_viewers", 0) >= 1
        and summary["capture_error"] is None
        and isinstance(summary.get("video"), dict)
        and summary["video"]["error"] is None  # type: ignore[index]
        and summary["video"]["stopped_by"] == "user"  # type: ignore[index]
        and summary["preview"]["encoder_errors"] == 0  # type: ignore[index]
    )
    summary["pass"] = ok
    print(json.dumps(summary))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
