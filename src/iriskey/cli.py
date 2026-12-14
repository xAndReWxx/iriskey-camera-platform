"""``iriskey`` command line (P1-T8): ``info``, ``run``, ``record``, ``still``, ``supervise``.

    python -m iriskey info
    python -m iriskey run [--video] [--preview] [--seconds S]
    python -m iriskey record --seconds 60 [--burst 5] [--preview]
    python -m iriskey still [--count 1]
    python -m iriskey supervise -- run --video        # restart after camera_error (A12)

Events (``core.events``, one JSON line each) go to stdout; ``info`` prints one JSON
object. Output holds names and numbers only, never frame data (gate S9). Exit codes:
0 done, 2 usage, 3 camera error (the supervisor restarts), 4 storage (disk full or data
dir unsafe; no restart), 128+n stopped by signal n.

``--source synthetic`` runs without a camera (tests, laptop); it needs ``--lock-dir``
and has no encoder or stills. ``--simulate-camera-loss-after N`` is fault injection for
the P1-T8 acceptance: it applies only to the first attempt under the supervisor.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

from iriskey import __version__
from iriskey.app.config import AppConfig, ConfigError, load_config
from iriskey.app.runner import EXIT_USAGE, Runner, RunRequest, UsageError
from iriskey.app.supervisor import ATTEMPT_ENV, SUPERVISOR_ENV, supervise
from iriskey.camera.ownership import (
    CameraBusyError,
    CameraLock,
    default_lock_path,
    foreign_camera_processes,
)
from iriskey.camera.profiles import DEFAULT_PROFILES_DIR, load_profile
from iriskey.camera.source import CameraSource
from iriskey.core.events import EventWriter

CHILD_COMMANDS = ("run", "record", "still")


def camera_source(config: AppConfig) -> CameraSource:
    from iriskey.camera.picamera2_source import Picamera2Source  # only on the Pi

    still = load_profile(config.still_profile) if config.still_profile else None
    # The recorder video and the preview each need a hardware encoder (P1-T7).
    encoders = 2 if config.preview.enabled else 1
    return Picamera2Source(load_profile(config.profile), still_profile=still, max_encoders=encoders)


def synthetic_source(config: AppConfig) -> CameraSource:
    from iriskey.camera.synthetic_source import SyntheticSource

    profile = load_profile(config.profile)
    return SyntheticSource(profile.width, profile.height, profile.fps, realtime=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="iriskey", description="IrisKey camera platform")
    parser.add_argument("--version", action="version", version=f"iriskey {__version__}")
    parser.add_argument("--config", type=Path, help="config file (default config/iriskey.yaml)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("info", help="environment, config and camera lock status (JSON)")

    def session(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--source", choices=("camera", "synthetic"), default="camera")
        p.add_argument("--lock-dir", type=Path, help="lock directory (synthetic source only)")
        p.add_argument("--seconds", type=float)
        p.add_argument("--preview", action="store_true", help="serve the preview stream")
        p.add_argument("--simulate-camera-loss-after", type=int, metavar="FRAMES")
        return p

    run = session("run", "capture until stopped (optional video and preview)")
    run.add_argument("--video", action="store_true", help="record H.264 video (D16)")
    record = session("record", "record H.264 video for --seconds (optional raw burst)")
    record.add_argument("--burst", type=float, metavar="SECONDS", help="one raw Y burst")
    still = session("still", "take full-resolution stills")
    still.add_argument("--count", type=int, default=1)

    sup = sub.add_parser("supervise", help="run a command and restart it after camera_error")
    sup.add_argument("--max-restarts", type=int, default=5)
    sup.add_argument("--window", type=float, default=300.0, help="seconds")
    sup.add_argument("--backoff", type=float, default=1.0, help="first delay, seconds")
    sup.add_argument("child", nargs=argparse.REMAINDER, help="-- run|record|still [options]")
    return parser


def _info(config: AppConfig) -> dict[str, Any]:
    lock_state = "free"
    lock = CameraLock()
    try:
        lock.acquire()
    except CameraBusyError:
        lock_state = "held"
    except OSError as exc:
        lock_state = f"unavailable ({type(exc).__name__})"
    else:
        lock.release()
    data = config.data_path
    try:
        picamera2_version: str | None = metadata.version("picamera2")
    except metadata.PackageNotFoundError:
        picamera2_version = None
    return {
        "iriskey": __version__,
        "python": platform.python_version(),
        "machine": platform.machine(),
        "picamera2": picamera2_version,
        "profiles": sorted(p.stem for p in DEFAULT_PROFILES_DIR.glob("*.yaml")),
        "profile": config.profile,
        "still_profile": config.still_profile,
        "data_dir_exists": data.is_dir(),
        "video_enabled": config.video.enabled,
        "preview_enabled": config.preview.enabled,
        "preview_address": f"{config.preview.host}:{config.preview.port}",
        "camera_lock": lock_state,
        "camera_lock_file": default_lock_path().name,
        "camera_processes": [name for _pid, name in foreign_camera_processes()],
    }


def _request(args: argparse.Namespace, config: AppConfig) -> RunRequest:
    attempt = os.environ.get(ATTEMPT_ENV, "0")
    fault = args.simulate_camera_loss_after if attempt == "0" else None
    if args.command == "run":
        return RunRequest(
            seconds=args.seconds,
            video=args.video or config.video.enabled,
            preview=args.preview or config.preview.enabled,
            simulate_loss_after=fault,
        )
    if args.command == "record":
        if args.seconds is None:
            raise UsageError("record needs --seconds")
        return RunRequest(
            seconds=args.seconds,
            video=True,
            preview=args.preview,
            burst_seconds=args.burst,
            simulate_loss_after=fault,
        )
    return RunRequest(seconds=args.seconds, stills=args.count, preview=args.preview)


def _session(args: argparse.Namespace, config: AppConfig, events: EventWriter) -> int:
    request = _request(args, config)
    if request.preview and not config.preview.enabled:
        # --preview turns it on for this run, still bound to the configured address only.
        from dataclasses import replace

        config = replace(config, preview=replace(config.preview, enabled=True))
    if args.source == "synthetic":
        if args.lock_dir is None:
            raise UsageError("--source synthetic needs --lock-dir")
        factory, lock, check = synthetic_source, CameraLock(args.lock_dir / "camera.lock"), False
    else:
        if args.lock_dir is not None:
            raise UsageError("--lock-dir is only for --source synthetic (A6: one lock path)")
        factory, lock, check = camera_source, None, True
    runner = Runner(
        config,
        events,
        factory,
        lock=lock,
        check_processes=check,
        watch_parent=SUPERVISOR_ENV in os.environ,
    )
    try:
        return runner.run(request)
    except KeyboardInterrupt:
        events.emit("process_stopped", reason="signal", signal="SIGINT")
        return 130
    except SystemExit as exc:  # SIGTERM/SIGHUP from owned_camera, after the camera closed
        events.emit("process_stopped", reason="signal", exit_code=_code(exc))
        raise


def _code(exc: SystemExit) -> int:
    return exc.code if isinstance(exc.code, int) else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    events = EventWriter(sys.stdout, source=f"iriskey-{args.command}")
    try:
        config = load_config(args.config)
        if args.command == "info":
            sys.stdout.write(json.dumps(_info(config)) + "\n")
            return 0
        if args.command == "supervise":
            child = list(args.child)
            if child and child[0] == "--":
                child = child[1:]
            if not child or child[0] not in CHILD_COMMANDS:
                raise UsageError(f"supervise needs -- {'|'.join(CHILD_COMMANDS)} [options]")
            prefix = ["--config", str(args.config)] if args.config else []
            command = [sys.executable, "-m", "iriskey", *prefix, *child]
            return supervise(
                command,
                events,
                max_restarts=args.max_restarts,
                window_s=args.window,
                backoff_s=args.backoff,
            )
        return _session(args, config, events)
    except (ConfigError, UsageError, ValueError) as exc:
        sys.stderr.write(f"iriskey: {exc}\n")
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
