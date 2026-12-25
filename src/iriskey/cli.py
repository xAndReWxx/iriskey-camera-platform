"""``iriskey`` command line (P1-T8, S7): ``info``, ``run``, ``record``, ``still``,
``supervise``, ``init-keys``, ``cat``.

    python -m iriskey init-keys                       # data key + preview token (S7)
    python -m iriskey cat <sealed file> | vlc -       # decrypt into a pipe (S7-T1)
    python -m iriskey delete-subject s001 [--yes]     # S7-T3 (dry run without --yes)
    python -m iriskey info
    python -m iriskey run [--video] [--preview] [--seconds S]
    python -m iriskey record --seconds 60 [--burst 5] [--preview]
    python -m iriskey still [--count 1]
    python -m iriskey supervise -- run --video        # restart after camera_error (A12)
    python -m iriskey enrol --subject s001 --eye right   # save an iris code (Sprint 14)
    python -m iriskey verify --subject s001           # compare; the answer is a signed event
    python -m iriskey record-eye --subject s001 --eye right --day 1   # infrared (Sprint 15)

Events (``core.events``, one JSON line each, ``docs/events.md``) go to stdout; ``info``
prints one JSON object. Output holds names and numbers only, never frame data (gate S9).
Exit codes: ``app.exit_codes`` (A14): 0 done, 1 internal, 2 usage, 3 camera error (the
supervisor restarts), 4 storage (no restart), 128+n stopped by signal n.

``enrol`` and ``verify`` (``docs/verify.md``) write words for the person to stderr. The exit
code of ``verify`` never says whether the eye matched: read the signed ``verify_result``.

Recordings are always sealed with the data key in ``keys_dir`` (S7-T1); ``cat`` writes
the plaintext of one sealed file to stdout (never to a file of its own; it refuses a
terminal), e.g. ``python -m iriskey cat ~/iriskey-data/video-....ts | vlc -``.

Config: ``--config FILE``, else ``$IRISKEY_CONFIG``, else ``config/iriskey.yaml`` of the
checkout (defaults if that file is missing). ``info`` shows which one was used.

``--source synthetic`` runs without a camera (tests, laptop); it needs ``--lock-dir``
and has no encoder or stills. ``--simulate-camera-loss-after N`` is fault injection for
tests: it needs ``IRISKEY_FAULT_INJECTION=1`` and applies only to the first attempt
under the supervisor (never in a service). ``info`` briefly takes the camera lock to see
whether it is free; do not run it while a supervised restart is due.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import queue
import stat
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict
from importlib import metadata
from pathlib import Path
from typing import Any

from iriskey import __version__
from iriskey.app.config import DEFAULT_CONFIG, AppConfig, ConfigError, load_config
from iriskey.app.exit_codes import (
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_SIGINT,
    EXIT_USAGE,
    from_system_exit,
)
from iriskey.app.light import QUESTION
from iriskey.app.recognise import Recogniser, RecogniseRequest
from iriskey.app.record_eye import (
    DEFAULT_COUNT,
    EYES,
    MAX_COUNT,
    MAX_LIGHT_S,
    EyeRecorder,
    RecordRequest,
)
from iriskey.app.runner import Runner, RunRequest, UsageError
from iriskey.app.supervisor import ATTEMPT_ENV, SUPERVISOR_ENV, supervise
from iriskey.camera.ownership import (
    CameraBusyError,
    CameraCloseError,
    CameraLock,
    default_lock_path,
    foreign_camera_processes,
)
from iriskey.camera.profiles import DEFAULT_PROFILES_DIR, ProfileError, load_profile
from iriskey.camera.source import CameraSource
from iriskey.core.events import EventWriter
from iriskey.core.recording import error_text
from iriskey.core.sealed import DataKey, SealedFormatError, copy_plain
from iriskey.core.secret_file import KeyFileError, create_secret_file, load_secret_file
from iriskey.sinks.datadir import DataDir, DataDirError, delete_subject, subject_code

CHILD_COMMANDS = ("run", "record", "still")
RECOGNISE_COMMANDS = ("enrol", "verify")  # never supervised: a restart would be another try
CONFIG_ENV = "IRISKEY_CONFIG"
FAULT_ENV = "IRISKEY_FAULT_INJECTION"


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
    sub.add_parser("init-keys", help="create the data key and preview token (never overwrites)")
    cat = sub.add_parser("cat", help="decrypt one sealed file to stdout")
    cat.add_argument("file", type=Path)
    cat.add_argument("--salvage", action="store_true", help="read a file cut off by a crash")
    delete = sub.add_parser("delete-subject", help="delete all data of one subject (S7-T3)")
    delete.add_argument("subject", help="the subject code, e.g. s001")
    delete.add_argument("--yes", action="store_true", help="really delete (default: dry run)")

    def session(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--source", choices=("camera", "synthetic"), default="camera")
        p.add_argument("--lock-dir", type=Path, help="lock directory (synthetic source only)")
        p.add_argument("--seconds", type=float)
        p.add_argument("--preview", action="store_true", help="serve the preview stream")
        p.add_argument("--simulate-camera-loss-after", type=int, metavar="FRAMES")
        p.add_argument("--subject", help="record into subjects/<code> (a pseudonym, S7-T3)")
        return p

    run = session("run", "capture until stopped (optional video and preview)")
    run.add_argument("--video", action="store_true", help="record H.264 video (D16)")
    record = session("record", "record H.264 video for --seconds (optional raw burst)")
    record.add_argument("--burst", type=float, metavar="SECONDS", help="one raw Y burst")
    still = session("still", "take full-resolution stills")
    still.add_argument("--count", type=int, default=1)

    def recognise(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--subject", required=True, help="the subject code, e.g. s001")
        p.add_argument("--attempt-id", default="", help="echoed in the events (8-64 characters)")
        p.add_argument("--source", choices=("camera", "replay"), default="camera")
        p.add_argument("--recording", type=Path, help="recording folder (replay only)")
        p.add_argument("--lock-dir", type=Path, help="lock and state directory (replay only)")
        return p

    enrol = recognise("enrol", "save the iris code of one eye of one person")
    enrol.add_argument("--eye", required=True, choices=EYES, help="of the person")
    verify = recognise("verify", "compare the eye with the saved code of one person")
    verify.add_argument("--onset-ns", type=int, help="when the flash was (replay only)")
    verify.add_argument(
        "--demo", action="store_true", help="use the untested demo limit; the result says demo"
    )

    eye = sub.add_parser("record-eye", help="guided infrared recordings of one eye (S15-P6)")
    eye.add_argument("--subject", required=True, help="the subject code, e.g. s001")
    eye.add_argument("--eye", required=True, choices=EYES)
    eye.add_argument("--day", required=True, type=int, choices=(1, 2))
    eye.add_argument("--count", type=int, default=DEFAULT_COUNT, help=f"1 to {MAX_COUNT}")
    eye.add_argument("--seconds", type=float, default=MAX_LIGHT_S, help="light of one recording")
    eye.add_argument("--flash", action="store_true", help="one flash of the visible LED in each")

    sup = sub.add_parser("supervise", help="run a command and restart it after camera_error")
    sup.add_argument("--max-restarts", type=int, default=5)
    sup.add_argument("--window", type=float, default=300.0, help="seconds")
    sup.add_argument("--backoff", type=float, default=1.0, help="first delay, seconds")
    sup.add_argument("child", nargs=argparse.REMAINDER, help="-- run|record|still [options]")
    return parser


def _config_path(arg: Path | None) -> Path | None:
    if arg is not None:
        return arg
    env = os.environ.get(CONFIG_ENV)
    return Path(env) if env else None


def _info(config: AppConfig, path: Path | None) -> dict[str, Any]:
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
        "config_file": (path or DEFAULT_CONFIG).name
        if (path or DEFAULT_CONFIG).is_file()
        else "defaults",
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


def _init_keys(config: AppConfig) -> dict[str, Any]:
    config.check_keys_dir()  # never inside the data dir or a repository (A17)
    result: dict[str, Any] = {}
    for label, path in (
        ("data_key", config.data_key_path),
        ("preview_token", config.preview_token_path),
        ("events_key", config.events_key_path),
        ("eye_key", config.eye_key_path),
    ):
        try:
            create_secret_file(path)
            result[label] = "created"
        except FileExistsError:
            result[label] = "exists"
        except KeyFileError as exc:
            raise UsageError(str(exc)) from None
    result["key_id"] = DataKey.load(config.data_key_path).key_id.hex()
    result["note"] = (
        "back up data.key: without it the recordings cannot be read; copy only "
        "events.key to an event consumer (and eye.key to the door program, to nobody else), "
        "never data.key or preview.token"
    )
    return result


def _cat(config: AppConfig, path: Path, salvage: bool) -> int:
    out = sys.stdout.buffer
    if sys.stdout.isatty():
        raise UsageError("cat writes binary data: pipe it (e.g. | vlc -)")
    if stat.S_ISREG(os.fstat(sys.stdout.fileno()).st_mode):
        raise UsageError("cat never writes plaintext into a file (A17): pipe it instead")
    config.check_keys_dir()
    try:
        copy_plain(path, DataKey.load(config.data_key_path), out, salvage=salvage)
    except (SealedFormatError, KeyFileError) as exc:
        raise UsageError(f"{path.name}: {exc}") from None
    except FileNotFoundError:
        raise UsageError(f"{path.name}: not found") from None
    except BrokenPipeError:  # the viewer closed: not an error
        return EXIT_OK
    return EXIT_OK


def _delete_subject(config: AppConfig, subject: str, yes: bool) -> dict[str, Any]:
    """S7-T3. Holds the camera lock: the camera owner is the only writer of data, so
    nothing records into the folder while it is deleted."""
    try:
        code = subject_code(subject)
    except DataDirError as exc:
        raise UsageError(str(exc)) from None
    lock = CameraLock()
    try:
        lock.acquire()
    except CameraBusyError:
        raise UsageError(
            "the camera is owned by a running IrisKey process: stop it first"
        ) from None
    try:
        data = DataDir(config.data_path, reserve_bytes=0, allow_plaintext=True)  # writes nothing
        result = delete_subject(data, code, dry_run=not yes)
    except DataDirError as exc:
        raise UsageError(str(exc)) from None
    finally:
        lock.release()
    return asdict(result)


def _request(args: argparse.Namespace, config: AppConfig) -> RunRequest:
    fault = args.simulate_camera_loss_after
    if fault is not None:
        if os.environ.get(FAULT_ENV) != "1":
            raise UsageError(f"--simulate-camera-loss-after needs {FAULT_ENV}=1 (tests only)")
        if args.command == "still":
            raise UsageError("--simulate-camera-loss-after is not for still")
        if os.environ.get(ATTEMPT_ENV, "0") != "0":
            fault = None  # only the first attempt fails: the restart must succeed
    if args.command == "run":
        return RunRequest(
            seconds=args.seconds,
            video=args.video or config.video.enabled,
            preview=args.preview or config.preview.enabled,
            simulate_loss_after=fault,
            subject=args.subject,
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
            subject=args.subject,
        )
    if not 1 <= args.count <= 100:
        raise UsageError("still --count must be in 1..100")
    return RunRequest(
        seconds=args.seconds, stills=args.count, preview=args.preview, subject=args.subject
    )


def _session(args: argparse.Namespace, config: AppConfig, events: EventWriter) -> int:
    request = _request(args, config)
    for name in (config.profile, config.still_profile):
        if name is not None:
            try:
                load_profile(name)  # a bad name is a config error, before the camera opens
            except ProfileError as exc:
                raise UsageError(str(exc)) from None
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
    parent = os.environ.get(SUPERVISOR_ENV, "")
    runner = Runner(
        config,
        events,
        factory,
        lock=lock,
        check_processes=check,
        supervisor_pid=int(parent) if parent.isdigit() else None,
    )
    return _until_stopped(lambda: runner.run(request), events)


def _recognise(args: argparse.Namespace, config: AppConfig, events: EventWriter) -> int:
    replay = args.source == "replay"
    if replay != (args.recording is not None):
        raise UsageError("--recording and --source replay belong together")
    if not replay and args.lock_dir is not None:
        raise UsageError("--lock-dir is only for --source replay (A6: one lock path)")
    request = RecogniseRequest(
        subject=args.subject,
        attempt_id=args.attempt_id,
        recording=args.recording,
        lock_dir=args.lock_dir,
        demo=getattr(args, "demo", False),
        onset_ns=getattr(args, "onset_ns", None),
        eye=getattr(args, "eye", ""),
    )
    words = Words()
    app = Recogniser(config, events, camera_source, words, ask=ask_phrase)
    work = app.verify if args.command == "verify" else app.enrol
    try:
        return _until_stopped(lambda: work(request), events)
    finally:
        words.close()


def ask_phrase() -> str:
    """The infrared safety phrase, typed by a person in this run. Without a terminal (a pipe, a
    service) the answer is always empty. This stops accidents, not a program that makes a
    terminal of its own on purpose; the approved document is needed in any case."""
    if sys.stdin is None or not sys.stdin.isatty():
        return ""
    sys.stderr.write(QUESTION)
    sys.stderr.flush()
    return sys.stdin.readline().strip()


def _record_eye(args: argparse.Namespace, config: AppConfig, events: EventWriter) -> int:
    request = RecordRequest(args.subject, args.eye, args.day, args.count, args.seconds, args.flash)
    words = Words()
    recorder = EyeRecorder(config, events, camera_source, words, ask=ask_phrase)
    try:
        return _until_stopped(lambda: recorder.record(request), events)
    finally:
        words.close()


class Words:
    """Words for the person at the camera, on stderr, because stdout holds the events. Written
    by a thread: a terminal that nobody reads must never keep the camera (ISSUE-067, 086).
    Words that do not fit are left out."""

    def __init__(self) -> None:
        self._queue: queue.Queue[str | None] = queue.Queue(maxsize=100)
        self._thread = threading.Thread(target=self._write, name="words", daemon=True)
        self._thread.start()

    def __call__(self, text: str) -> None:
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(text)

    def close(self) -> None:
        """Wait at most one second for the last words."""
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait(None)
        self._thread.join(1.0)

    def _write(self) -> None:
        while (text := self._queue.get()) is not None:
            line = f"{text}\n"
            try:
                fd = sys.stderr.fileno()
            except (OSError, ValueError, AttributeError):  # not a real file (tests)
                fd = -1
            with contextlib.suppress(OSError, ValueError, AttributeError):
                if fd >= 0:  # no buffer: nothing can block the end of the program
                    os.write(fd, line.encode("utf-8", "replace"))
                else:
                    sys.stderr.write(line)


def _until_stopped(work: Callable[[], int], events: EventWriter) -> int:
    try:
        return work()
    except KeyboardInterrupt as exc:  # SIGINT, raised by owned_camera after the close
        _close_failure(exc, events)
        events.emit("process_stopped", reason="signal", exit_code=EXIT_SIGINT)
        return EXIT_SIGINT
    except SystemExit as exc:  # SIGTERM/SIGHUP from owned_camera, after the camera closed
        _close_failure(exc, events)
        events.emit("process_stopped", reason="signal", exit_code=from_system_exit(exc))
        raise


def _close_failure(exc: BaseException, events: EventWriter) -> None:
    """A deferred signal may have replaced a failed close (ISSUE-022): never lose it."""
    cause = exc.__context__
    if isinstance(cause, CameraCloseError):
        events.emit("camera_error", reason="close_failed", error=error_text(cause))


def _signed_writer(
    events: EventWriter, config: AppConfig, *, required: bool = False
) -> EventWriter:
    """Sign every event when ``events.key`` exists in the keys dir (A29). ``required``
    (verify): an answer nobody can check is useless, so without a key nothing starts."""
    path = config.events_key_path
    if not (path.exists() or path.is_symlink()):  # a dangling link is an error below
        if required:
            raise UsageError("verify needs events.key: run 'python -m iriskey init-keys'")
        return events
    config.check_keys_dir()
    try:
        key = load_secret_file(path)
    except KeyFileError as exc:
        raise UsageError(f"events key: {exc}") from None
    return EventWriter(sys.stdout, source=events.source, attempt=events.attempt, sign_key=key)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    attempt = os.environ.get(ATTEMPT_ENV, "0")
    events = EventWriter(
        sys.stdout,
        source=f"iriskey-{args.command}",
        attempt=int(attempt) if attempt.isdigit() else 0,
    )
    path = _config_path(args.config)
    try:
        config = load_config(path)
        if args.command in CHILD_COMMANDS or args.command == "supervise":
            events = _signed_writer(events, config)  # a bad key never blocks info/cat
        if args.command in RECOGNISE_COMMANDS:
            events = _signed_writer(events, config, required=args.command == "verify")
            return _recognise(args, config, events)
        if args.command == "record-eye":
            return _record_eye(args, config, _signed_writer(events, config))
        if args.command == "info":
            sys.stdout.write(json.dumps(_info(config, path)) + "\n")
            return EXIT_OK
        if args.command == "init-keys":
            sys.stdout.write(json.dumps(_init_keys(config)) + "\n")
            return EXIT_OK
        if args.command == "cat":
            return _cat(config, args.file, args.salvage)
        if args.command == "delete-subject":
            sys.stdout.write(json.dumps(_delete_subject(config, args.subject, args.yes)) + "\n")
            return EXIT_OK
        if args.command == "supervise":
            child = list(args.child)
            if child and child[0] == "--":
                child = child[1:]
            if not child or child[0] not in CHILD_COMMANDS:
                raise UsageError(f"supervise needs -- {'|'.join(CHILD_COMMANDS)} [options]")
            if not 0 <= args.max_restarts <= 1000 or args.window <= 0:
                raise UsageError("--max-restarts must be 0..1000 and --window > 0")
            if not 0 <= args.backoff <= 30:
                raise UsageError("--backoff must be 0..30 s")
            prefix = ["--config", str(path)] if path else []
            command = [sys.executable, "-m", "iriskey", *prefix, *child]
            return supervise(
                command,
                events,
                max_restarts=args.max_restarts,
                window_s=args.window,
                backoff_s=args.backoff,
            )
        return _session(args, config, events)
    except (ConfigError, UsageError) as exc:
        sys.stderr.write(f"iriskey: {exc}\n")
        return EXIT_USAGE
    except Exception as exc:  # noqa: BLE001 - a bug: one event, exit 1, no restart (A14)
        events.emit("internal_error", error=error_text(exc))
        return EXIT_INTERNAL
    finally:
        events.flush()  # only waits (briefly) if the reader of the events was stuck


if __name__ == "__main__":
    sys.exit(main())
