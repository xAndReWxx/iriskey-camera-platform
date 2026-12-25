"""P1-T8: events v0, app config, runner (watchdog, exit codes), supervisor, CLI.

Evidence: synthetic (SyntheticSource and the fake encoder source of the preview tests;
the CLI end-to-end test runs ``python -m iriskey`` with the synthetic source).
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from test_preview_stream import StreamingSource  # tests/unit is on sys.path

from iriskey.app.config import AppConfig, ConfigError, VideoConfig, load_config, parse_config
from iriskey.app.exit_codes import (
    EXIT_CAMERA_ERROR,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_STORAGE,
    RESTART_CODES,
)
from iriskey.app.runner import Runner, RunRequest, UsageError
from iriskey.app.supervisor import ATTEMPT_ENV, SUPERVISOR_ENV, supervise
from iriskey.camera.ownership import CameraLock
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.events import EventError, EventWriter
from iriskey.core.secret_file import create_secret_file
from iriskey.sinks import datadir as datadir_module
from iriskey.sinks.preview_stream import PreviewSettings

ROOT = Path(__file__).resolve().parents[2]
POSIX = os.name == "posix"


def _flat(record: dict[str, object]) -> dict[str, object]:
    """Envelope + payload in one dict, for short assertions."""
    payload = record["payload"]
    assert isinstance(payload, dict)
    return {"event": record["event_type"], **payload}


def _events(stream: io.StringIO) -> list[dict[str, object]]:
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    return [_flat(r) for r in lines]


def _find(stream: io.StringIO, name: str) -> dict[str, object]:
    return next(e for e in _events(stream) if e["event"] == name)


def _names(stream: io.StringIO) -> list[object]:
    return [e["event"] for e in _events(stream)]


# --- events -----------------------------------------------------------------------------


def test_events_are_json_lines_with_version_and_scalars_only() -> None:
    out = io.StringIO()
    writer = EventWriter(out, source="test")
    writer.emit("camera_error", reason="failed", error="SourceFailedError: x\nnew line")
    writer.emit("camera_stopped", exit_code=3)
    first, second = (json.loads(x) for x in out.getvalue().splitlines())
    assert first["schema"] == "iriskey.event/v1" and first["event_type"] == "camera_error"
    assert first["source"] == "test" and first["attempt"] == 0
    assert first["payload"]["error"] == "SourceFailedError: xnew line"  # non-printable removed
    assert first["run_id"] == second["run_id"] and first["event_id"] != second["event_id"]
    assert str(first["ts_wall"]).endswith("Z") and isinstance(first["ts_mono_ns"], int)
    # v1: fields not declared for the event (e.g. envelope names) are refused.
    with pytest.raises(EventError):
        writer.emit("camera_error", schema="x", event_type="y")


@pytest.mark.parametrize(
    "value", [np.zeros(4, np.uint8), b"\x00\x01", [1, 2], {"a": 1}, float("nan")]
)
def test_events_refuse_arrays_bytes_and_containers(value: object) -> None:
    with pytest.raises(EventError):
        EventWriter(io.StringIO()).emit("camera_error", data=value)


def test_events_refuse_unknown_names_and_bad_field_names() -> None:
    writer = EventWriter(io.StringIO())
    with pytest.raises(EventError):
        writer.emit("door_open")
    with pytest.raises(EventError):
        writer.emit("camera_error", **{"Bad-Name": 1})


def test_a_closed_stream_never_raises() -> None:
    out = io.StringIO()
    out.close()
    writer = EventWriter(out)
    writer.emit("camera_error", reason="x")
    assert writer.failed_writes == 1


# --- config -----------------------------------------------------------------------------


def test_defaults_keep_the_preview_and_video_off(tmp_path: Path) -> None:
    config = parse_config({})
    assert config.preview.enabled is False and config.video.enabled is False
    assert load_config(None).preview.enabled is False  # the repo default (or no file)
    assert load_config(ROOT / "config" / "iriskey.yaml") == load_config(None)


@pytest.mark.parametrize(
    "data_dir", ["../data", "~/iriskey-data/../../etc", "data\\..\\..\\x", "", "a\x00b", 5]
)
def test_data_dir_traversal_and_junk_are_rejected(data_dir: object) -> None:
    with pytest.raises(ConfigError):
        parse_config({"data_dir": data_dir})


@pytest.mark.parametrize(
    "bad",
    [
        {"surprise": 1},
        {"profile": 3},
        {"reserve_mb": -1},
        {"reserve_mb": True},
        {"stall_timeout_s": 0},
        {"video": {"enabled": "yes"}},
        {"video": {"bitrate": 1}},
        {"video": {"x": 1}},
        {"video": []},
        {"preview": {"enabled": True, "host": "0.0.0.0"}},  # noqa: S104 - must be rejected
        {"preview": {"enabled": True, "host": "192.168.1.5"}},  # LAN needs allow_lan
        [1, 2],
    ],
)
def test_hostile_config_is_rejected(bad: object) -> None:
    with pytest.raises(ConfigError):
        parse_config(bad)


def test_config_file_must_be_safe_yaml(tmp_path: Path) -> None:
    evil = tmp_path / "evil.yaml"
    evil.write_text("profile: !!python/object/apply:os.system ['echo hi']\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML"):
        load_config(evil)
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.yaml")
    big = tmp_path / "big.yaml"
    big.write_text("#" * 70_000, encoding="utf-8")
    with pytest.raises(ConfigError, match="large"):
        load_config(big)


def test_config_is_read(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text(
        "profile: wide-56\ndata_dir: ~/x\nvideo: {enabled: true, frame_skip: 3}\n"
        "preview: {enabled: true, host: 127.0.0.1, port: 9000}\n",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.profile == "wide-56" and config.video.enabled
    assert config.video.encoder.frame_skip == 3 and config.preview.port == 9000


# --- runner -----------------------------------------------------------------------------


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    if POSIX:
        root.chmod(0o700)
    return root


def _runner(
    tmp_path: Path,
    out: io.StringIO,
    factory,  # type: ignore[no-untyped-def]
    data_root: Path | None = None,
    make_keys: bool = True,
    **config: object,
) -> Runner:
    config.setdefault("keys_dir", str(tmp_path / "keys"))
    key_file = Path(str(config["keys_dir"])) / "data.key"
    if make_keys and not key_file.exists():
        create_secret_file(key_file)  # S7-T1: the app records only with a data key
        create_secret_file(key_file.with_name("preview.token"))  # S7-T2
    cfg = AppConfig(
        data_dir=str(data_root or tmp_path / "missing"),
        reserve_mb=0,
        stall_timeout_s=0.5,
        **config,  # type: ignore[arg-type]
    )
    return Runner(
        cfg,
        EventWriter(out),
        factory,
        lock=CameraLock(tmp_path / "lock" / "camera.lock"),
        check_processes=False,
        poll_interval=0.05,
    )


def _synthetic(_config: AppConfig) -> SyntheticSource:
    return SyntheticSource(64, 32, 120.0, realtime=True)


def test_run_for_seconds_exits_zero(tmp_path: Path) -> None:
    out = io.StringIO()
    code = _runner(tmp_path, out, _synthetic).run(RunRequest(seconds=0.3))
    assert code == EXIT_OK
    assert _names(out) == ["camera_started", "camera_stopped"]
    assert _events(out)[-1]["exit_code"] == EXIT_OK


def test_enabled_modules_run_beside_the_camera(tmp_path: Path) -> None:
    """P4-T2: a module enabled in config starts after the camera and stops before it."""
    from iriskey.app.config import parse_config

    modules = parse_config(
        {"modules": {"frame_stats": {"enabled": True, "settings": {"every_n": 5}}}}
    ).modules
    out = io.StringIO()
    code = _runner(tmp_path, out, _synthetic, modules=modules).run(RunRequest(seconds=0.4))
    assert code == EXIT_OK
    # By time stamp: core events are delivered first and may overtake module events that are
    # still queued (docs/events.md, ISSUE-079).
    records = [json.loads(line) for line in out.getvalue().splitlines()]
    names = [r["event_type"] for r in sorted(records, key=lambda r: r["ts_mono_ns"])]
    assert names[0] == "camera_started" and names[-1] == "camera_stopped"
    assert names[1] == "module_started" and names[-2] == "module_stopped"
    assert "frame_stats" in names
    assert _find(out, "module_stopped")["frames"] > 5


def test_disabled_modules_do_not_run(tmp_path: Path) -> None:
    from iriskey.app.config import parse_config

    modules = parse_config({"modules": {"frame_stats": {"enabled": False}}}).modules
    out = io.StringIO()
    _runner(tmp_path, out, _synthetic, modules=modules).run(RunRequest(seconds=0.2))
    assert _names(out) == ["camera_started", "camera_stopped"]


def test_simulated_camera_loss_emits_camera_error_and_exit_3(tmp_path: Path) -> None:
    out = io.StringIO()
    code = _runner(tmp_path, out, _synthetic).run(RunRequest(seconds=5, simulate_loss_after=10))
    assert code == EXIT_CAMERA_ERROR
    event = _find(out, "camera_error")
    assert event["reason"] == "simulated"
    assert _events(out)[-1] == {**_events(out)[-1], "event": "camera_stopped", "exit_code": 3}
    assert "SimulatedCameraLoss" in str(event["error"])


class StallingSource(SyntheticSource):
    def __init__(self) -> None:
        super().__init__(64, 32, 120.0, realtime=True)
        self.left = 20

    def read(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
        if self.left <= 0:
            time.sleep(timeout or 0.1)
            raise TimeoutError("no frame")
        self.left -= 1
        return super().read(timeout)


def test_a_stalled_camera_is_detected_by_the_watchdog(tmp_path: Path) -> None:
    out = io.StringIO()
    t0 = time.monotonic()
    code = _runner(tmp_path, out, lambda _c: StallingSource()).run(RunRequest(seconds=10))
    assert code == EXIT_CAMERA_ERROR and time.monotonic() - t0 < 5
    assert "stalled" in str(_find(out, "camera_error")["error"])


def test_camera_busy_is_a_camera_error(tmp_path: Path) -> None:
    other = CameraLock(tmp_path / "lock" / "camera.lock")
    other.acquire()
    try:
        out = io.StringIO()
        code = _runner(tmp_path, out, _synthetic).run(RunRequest(seconds=0.2))
    finally:
        other.release()
    assert code == EXIT_CAMERA_ERROR
    assert _events(out)[-1]["reason"] == "busy"


def test_video_and_preview_together(tmp_path: Path, data_root: Path) -> None:
    out = io.StringIO()
    runner = _runner(
        tmp_path,
        out,
        lambda _c: StreamingSource(),
        data_root,
        preview=PreviewSettings(enabled=True, port=0),
    )
    code = runner.run(RunRequest(seconds=0.5, video=True, preview=True))
    assert code == EXIT_OK
    names = _names(out)
    assert names[:3] == ["camera_started", "preview_listening", "recording_started"]
    assert "recording_stopped" in names and names[-2:] == ["preview_stopped", "camera_stopped"]
    stopped = _find(out, "recording_stopped")
    assert stopped["stopped_by"] == "user" and stopped["error"] is None
    assert list(data_root.glob("*.ts"))
    listening = _find(out, "preview_listening")
    assert listening["authenticated"] is True  # S7-T2


def test_disk_full_during_recording_is_a_clean_storage_stop(
    tmp_path: Path, data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gate extra: disk-full ends in a clean stop, not corruption or a crash loop.
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root)
    calls = {"n": 0}

    def free_bytes(self) -> int:  # type: ignore[no-untyped-def]
        calls["n"] += 1
        return 10**12 if calls["n"] == 1 else 0  # the start check passes, then the card is full

    monkeypatch.setattr(datadir_module.DataDir, "free_bytes", free_bytes)
    code = runner.run(RunRequest(seconds=20, video=True))
    assert code == EXIT_STORAGE  # not a camera error: the supervisor does not restart
    stopped = _find(out, "recording_stopped")
    assert stopped["stopped_by"] == "disk_space"
    assert "camera_error" not in _names(out)
    files = list(data_root.glob("*.ts"))
    assert files and all(f.stat().st_size > 0 for f in files)  # closed, not corrupt


def test_missing_data_dir_is_a_storage_error(tmp_path: Path) -> None:
    out = io.StringIO()
    code = _runner(tmp_path, out, _synthetic).run(RunRequest(seconds=0.2, video=True))
    assert code == EXIT_STORAGE and _names(out) == ["storage_error"]


def test_video_on_a_source_without_encoder_is_a_usage_error(
    tmp_path: Path, data_root: Path
) -> None:
    out = io.StringIO()
    with pytest.raises(UsageError):
        _runner(tmp_path, out, _synthetic, data_root).run(RunRequest(seconds=0.2, video=True))


def test_a_still_with_the_video_running(tmp_path: Path, data_root: Path) -> None:
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root)
    code = runner.run(RunRequest(seconds=0.5, video=True, stills=1))
    assert code == EXIT_OK
    still = _find(out, "still_taken")
    assert (data_root / f"{still['name']}.pgm").exists()
    stopped = _find(out, "recording_stopped")
    assert stopped["segments"] == 2  # D17: the video continued in a new segment


def test_preview_bind_failure_does_not_stop_the_recording(tmp_path: Path, data_root: Path) -> None:
    import socket

    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen(1)
    port = taken.getsockname()[1]
    try:
        out = io.StringIO()
        runner = _runner(
            tmp_path,
            out,
            lambda _c: StreamingSource(),
            data_root,
            preview=PreviewSettings(enabled=True, port=port),
        )
        code = runner.run(RunRequest(seconds=0.3, video=True, preview=True))
    finally:
        taken.close()
    assert code == EXIT_OK
    failed = _find(out, "preview_stopped")
    assert failed["stopped_by"] == "bind_failed"
    assert "recording_started" in _names(out)


@pytest.mark.skipif(not POSIX, reason="Windows does not re-parent orphans")
def test_the_session_ends_when_the_supervisor_is_gone(tmp_path: Path) -> None:
    out = io.StringIO()
    runner = _runner(tmp_path, out, _synthetic)
    runner._supervisor_pid = os.getppid() + 999_999  # not our parent: supervisor gone
    t0 = time.monotonic()
    assert runner.run(RunRequest(seconds=30)) == EXIT_OK
    assert time.monotonic() - t0 < 5
    assert _events(out)[-1]["reason"] == "supervisor_gone"  # before the camera opened


def test_video_config_defaults() -> None:
    assert VideoConfig().encoder.frame_skip == 2  # D16


# --- supervisor -------------------------------------------------------------------------


class FakeProc:
    def __init__(self, code: int) -> None:
        self.code = code

    def wait(self) -> int:
        return self.code


def test_supervisor_restarts_only_after_a_camera_error() -> None:
    codes = iter([EXIT_CAMERA_ERROR, EXIT_CAMERA_ERROR, EXIT_OK])
    envs: list[dict[str, str]] = []
    delays: list[float] = []

    def popen(cmd, env):  # type: ignore[no-untyped-def]
        assert isinstance(cmd, list)
        envs.append(env)
        return FakeProc(next(codes))

    out = io.StringIO()
    code = supervise(["x"], EventWriter(out), popen=popen, sleep=delays.append, backoff_s=1.0)
    assert code == EXIT_OK
    assert [e[ATTEMPT_ENV] for e in envs] == ["0", "1", "2"]
    assert all(e[SUPERVISOR_ENV] == str(os.getpid()) for e in envs)
    assert delays == [1.0, 2.0]
    assert _names(out) == ["process_restarted", "process_restarted", "supervisor_stopped"]


@pytest.mark.parametrize("child_code", [EXIT_OK, 2, EXIT_STORAGE, 130, 143])
def test_supervisor_does_not_restart_other_exits(child_code: int) -> None:
    out = io.StringIO()
    calls = []

    def popen(cmd, env):  # type: ignore[no-untyped-def]
        calls.append(cmd)
        return FakeProc(child_code)

    assert supervise(["x"], EventWriter(out), popen=popen, sleep=lambda s: None) == child_code
    assert len(calls) == 1


def test_supervisor_gives_up_after_too_many_restarts() -> None:
    out = io.StringIO()
    clock = iter(range(0, 1000, 1))
    code = supervise(
        ["x"],
        EventWriter(out),
        max_restarts=3,
        window_s=60,
        popen=lambda cmd, env: FakeProc(EXIT_CAMERA_ERROR),
        sleep=lambda s: None,
        clock=lambda: float(next(clock)),
    )
    assert code == EXIT_CAMERA_ERROR
    last = _events(out)[-1]
    assert last["reason"] == "too_many_restarts" and last["restarts"] == 3


# --- CLI (end to end, subprocess) -------------------------------------------------------


def _cli(*args: str, timeout: float = 60, fault: bool = False) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("IRISKEY_")}
    if fault:
        env["IRISKEY_FAULT_INJECTION"] = "1"
    return subprocess.run(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "iriskey", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )


def _lines(stdout: str) -> list[dict[str, object]]:
    return [_flat(json.loads(line)) for line in stdout.splitlines() if line.startswith("{")]


def test_cli_info_prints_json() -> None:
    result = _cli("info")
    assert result.returncode == 0, result.stderr
    info = json.loads(result.stdout)
    assert info["preview_enabled"] is False and "eye-120" in info["profiles"]
    assert "camera_lock" in info


def test_cli_supervised_restart_after_a_simulated_camera_loss(tmp_path: Path) -> None:
    """P1-T8 acceptance (synthetic): camera loss → camera_error → exit 3 → the supervisor
    restarts the process → the camera opens again → the run ends normally."""
    result = _cli(
        "supervise",
        "--backoff",
        "0.1",
        "--",
        "run",
        "--source",
        "synthetic",
        "--lock-dir",
        str(tmp_path / "lock"),
        "--seconds",
        "1",
        "--simulate-camera-loss-after",
        "30",
        fault=True,
    )
    assert result.returncode == 0, result.stderr
    events = _lines(result.stdout)
    names = [e["event"] for e in events]
    assert names == [
        "camera_started",
        "camera_error",
        "camera_stopped",
        "process_restarted",
        "camera_started",
        "camera_stopped",
        "supervisor_stopped",
    ]
    attempts = [json.loads(x)["attempt"] for x in result.stdout.splitlines() if x[:1] == "{"]
    assert attempts[:3] == [0, 0, 0] and attempts[4:6] == [1, 1]


def test_cli_rejects_bad_usage(tmp_path: Path) -> None:
    assert _cli("run", "--source", "synthetic").returncode == 2  # needs --lock-dir
    assert _cli("run", "--lock-dir", str(tmp_path)).returncode == 2  # only synthetic
    assert _cli("supervise", "--", "info").returncode == 2
    assert _cli("record", "--source", "synthetic", "--lock-dir", str(tmp_path)).returncode == 2
    lock = ["--source", "synthetic", "--lock-dir", str(tmp_path)]
    assert _cli("still", "--count", "0", *lock).returncode == 2
    assert _cli("run", *lock, "--simulate-camera-loss-after", "5").returncode == 2  # no env
    assert _cli("record", *lock, "--seconds", "1", "--burst", "10").returncode == 2  # D16 5 s
    bad = tmp_path / "bad.yaml"
    bad.write_text("data_dir: ../x\n", encoding="utf-8")
    assert _cli("--config", str(bad), "info").returncode == 2


class NoStillSource(StreamingSource):
    def capture_still(self, timeout: float):  # type: ignore[no-untyped-def]
        raise TimeoutError("still did not complete")


def test_an_unresponsive_still_is_a_camera_error(tmp_path: Path, data_root: Path) -> None:
    out = io.StringIO()
    code = _runner(tmp_path, out, lambda _c: NoStillSource(), data_root).run(RunRequest(stills=1))
    assert code == EXIT_CAMERA_ERROR
    assert _find(out, "camera_error")["reason"] == "unresponsive"
    assert _events(out)[-1]["event"] == "camera_stopped"


def test_a_runtime_encoder_failure_is_a_camera_error_not_usage(
    tmp_path: Path, data_root: Path
) -> None:
    def factory(_c: AppConfig) -> StreamingSource:
        source = StreamingSource()
        source.fail_start = True  # the hardware encoder fails at run time
        return source

    out = io.StringIO()
    code = _runner(tmp_path, out, factory, data_root).run(RunRequest(seconds=1, video=True))
    assert code == EXIT_CAMERA_ERROR
    assert "encoder" in str(_find(out, "camera_error")["error"])


def test_a_bug_is_an_internal_error_and_not_restarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self, manager, data, request):  # type: ignore[no-untyped-def]
        raise RuntimeError("a bug")

    monkeypatch.setattr(Runner, "_work", broken)
    out = io.StringIO()
    code = _runner(tmp_path, out, _synthetic).run(RunRequest(seconds=1))
    assert code == EXIT_INTERNAL and EXIT_INTERNAL not in RESTART_CODES
    assert _find(out, "internal_error")["error"] == "RuntimeError: a bug"
    assert _events(out)[-1] == {**_events(out)[-1], "event": "camera_stopped", "exit_code": 1}


def test_unservable_requests_fail_before_the_camera_opens(tmp_path: Path) -> None:
    opened = []

    def factory(_c: AppConfig) -> SyntheticSource:
        source = SyntheticSource(64, 32, 120.0, realtime=True)
        opened.append(source)
        return source

    root = tmp_path / "d"
    root.mkdir(mode=0o700)
    with pytest.raises(UsageError, match="encoder"):
        _runner(tmp_path, io.StringIO(), factory, root).run(RunRequest(video=True))
    with pytest.raises(UsageError, match="still"):
        _runner(tmp_path, io.StringIO(), factory, root).run(RunRequest(stills=1))
    assert not any(s.is_running for s in opened)
    with pytest.raises(UsageError, match="5 s"):
        RunRequest(burst_seconds=10)


def test_a_stop_order_inside_a_lock_is_no_camera_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-105: the runner must end as stopped, not with an internal or a camera error."""
    import signal

    from iriskey.camera.capture import CaptureManager

    def wait(_self: object, timeout: float | None = None) -> None:
        condition = threading.Condition(threading.Lock())
        give_up = condition._release_save  # type: ignore[attr-defined]

        def give_up_and_be_stopped() -> object:
            saved = give_up()
            signal.raise_signal(signal.SIGTERM)
            return saved

        condition._release_save = give_up_and_be_stopped  # type: ignore[attr-defined]
        with condition:
            condition.wait(5)

    monkeypatch.setattr(CaptureManager, "wait", wait)
    out, made = io.StringIO(), []

    def factory(_config: AppConfig) -> SyntheticSource:
        made.append(SyntheticSource(64, 32, 120.0, realtime=True))
        return made[-1]

    with pytest.raises(SystemExit) as info:
        _runner(tmp_path, out, factory).run(RunRequest(seconds=5))
    assert info.value.code == 143 and not made[0].is_running
    events = _events(out)
    assert not any(e["event"] in ("internal_error", "camera_error") for e in events)
    assert events[-1]["exit_code"] == 143


def test_a_signal_just_before_the_cleanup_does_not_lose_the_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by the review of ISSUE-105: the signal skipped the step that closes the files."""
    import signal

    from iriskey.app import runner as runner_module

    real, calls = runner_module.begin_cleanup, []

    def stopped_in_its_first_line() -> None:
        calls.append(1)
        if len(calls) == 1:
            signal.raise_signal(signal.SIGTERM)
        real()

    monkeypatch.setattr(runner_module, "begin_cleanup", stopped_in_its_first_line)
    out = io.StringIO()
    root = tmp_path / "d"
    root.mkdir(mode=0o700)
    with pytest.raises(SystemExit) as info:
        _runner(tmp_path, out, _synthetic, root).run(RunRequest(seconds=0.5, burst_seconds=0.3))
    assert info.value.code == 143
    names = [e["event"] for e in _events(out)]
    assert "burst_written" in names and names[-1] == "camera_stopped"
    assert not list(root.rglob("*.partial"))


def test_a_signal_during_cleanup_waits_for_the_camera_close(tmp_path: Path) -> None:
    import signal

    from iriskey.camera.ownership import begin_cleanup, owned_camera

    steps: list[str] = []
    source = SyntheticSource(64, 32, 120.0, realtime=True)
    with pytest.raises(KeyboardInterrupt):
        with owned_camera(
            source,
            lock=CameraLock(tmp_path / "lock" / "camera.lock"),
            check_processes=False,
            handle_signals=True,
        ):
            begin_cleanup()
            signal.raise_signal(signal.SIGINT)  # held, not raised here
            steps.append("files closed")
    assert steps == ["files closed"] and not source.is_running


class InterruptOnce:
    def __init__(self, code: int) -> None:
        self.code = code
        self.calls = 0

    def wait(self) -> int:
        self.calls += 1
        if self.calls == 1:
            raise KeyboardInterrupt
        return self.code


def test_supervisor_waits_for_the_child_after_ctrl_c() -> None:
    out = io.StringIO()
    proc = InterruptOnce(130)
    code = supervise(["x"], EventWriter(out), popen=lambda cmd, env: proc, sleep=lambda s: None)
    assert code == 130 and proc.calls == 2  # it waited for the child to close the camera
    assert _events(out)[-1] == {**_events(out)[-1], "reason": "interrupted", "exit_code": 130}


def test_supervisor_ctrl_c_during_the_back_off() -> None:
    out = io.StringIO()

    def sleep(_s: float) -> None:
        raise KeyboardInterrupt

    code = supervise(
        ["x"], EventWriter(out), popen=lambda cmd, env: FakeProc(EXIT_CAMERA_ERROR), sleep=sleep
    )
    assert code == 130
    assert _events(out)[-1]["reason"] == "interrupted" and _events(out)[-1]["exit_code"] is None


def test_a_child_killed_by_a_signal_reports_128_plus_n() -> None:
    out = io.StringIO()
    codes = iter([-11, -15])  # SIGSEGV (native crash: restart), then SIGTERM (stop)
    code = supervise(
        ["x"], EventWriter(out), popen=lambda cmd, env: FakeProc(next(codes)), sleep=lambda s: None
    )
    assert code == 143
    assert _events(out)[0]["exit_code"] == 139 and _events(out)[0]["event"] == "process_restarted"


@pytest.mark.skipif(not POSIX, reason="POSIX signals to a child process")
@pytest.mark.parametrize(("sig_name", "expected"), [("SIGINT", 130), ("SIGTERM", 143)])
def test_cli_stops_cleanly_on_a_signal(tmp_path: Path, sig_name: str, expected: int) -> None:
    import signal

    env = {k: v for k, v in os.environ.items() if not k.startswith("IRISKEY_")}
    proc = subprocess.Popen(  # noqa: S603 - our own module, fixed arguments
        [
            sys.executable,
            "-m",
            "iriskey",
            "run",
            "--source",
            "synthetic",
            "--lock-dir",
            str(tmp_path / "lock"),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    try:
        first = proc.stdout.readline()  # camera_started
        assert json.loads(first)["event_type"] == "camera_started"
        proc.send_signal(getattr(signal, sig_name))
        rest, _err = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:  # a failing test never leaves its child running
            proc.kill()
            proc.wait(10)
    assert proc.returncode == expected
    names = [e["event"] for e in _lines(rest)]
    assert names == ["camera_stopped", "process_stopped"]


def test_a_close_failure_replaced_by_a_signal_is_still_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Sprint 1 deferred item (ISSUE-022): the deferred SIGTERM must not hide the failure.
    from iriskey import cli
    from iriskey.camera.ownership import CameraCloseError

    def run(self, request):  # type: ignore[no-untyped-def]
        try:
            raise CameraCloseError("camera did not close within 5 s")
        except CameraCloseError:
            raise SystemExit(143)  # noqa: B904 - like owned_camera's deferred signal

    monkeypatch.setattr(cli.Runner, "run", run)
    with pytest.raises(SystemExit):
        cli.main(["run", "--source", "synthetic", "--lock-dir", str(tmp_path)])
    events = _lines(capsys.readouterr().out)
    assert [e["event"] for e in events] == ["camera_error", "process_stopped"]
    assert events[0]["reason"] == "close_failed" and events[1]["exit_code"] == 143


def test_a_signal_while_the_runner_closes_the_video_waits_for_the_close(
    tmp_path: Path, data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ISSUE-030: the Runner itself must call begin_cleanup() before its cleanup.
    import signal

    from iriskey.sinks import video as video_module

    original = video_module.VideoRecorder.stop
    finished = []

    def stop_with_signal(self):  # type: ignore[no-untyped-def]
        signal.raise_signal(signal.SIGINT)  # arrives during the cleanup
        result = original(self)
        finished.append(result)
        return result

    monkeypatch.setattr(video_module.VideoRecorder, "stop", stop_with_signal)
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root)
    with pytest.raises(KeyboardInterrupt):
        runner.run(RunRequest(seconds=0.3, video=True))
    assert finished and finished[0].error is None  # the video file was closed first
    names = _names(out)
    assert names[-2:] == ["recording_stopped", "camera_stopped"]
    # The held signal is raised after the close: camera_stopped has the session's result;
    # the CLI then reports the signal (process_stopped, exit 130).
    assert _events(out)[-1]["exit_code"] == 0


@pytest.mark.skipif(not POSIX, reason="Windows does not re-parent orphans")
def test_the_session_ends_when_the_supervisor_vanishes_mid_run(tmp_path: Path) -> None:
    import threading

    out = io.StringIO()
    runner = _runner(tmp_path, out, _synthetic)
    runner._supervisor_pid = os.getppid()  # the "supervisor" is our real parent

    def vanish() -> None:
        time.sleep(0.5)
        runner._supervisor_pid = os.getppid() + 999_999  # now it is gone

    threading.Thread(target=vanish, daemon=True).start()
    t0 = time.monotonic()
    assert runner.run(RunRequest(seconds=30)) == EXIT_OK
    assert time.monotonic() - t0 < 5
    assert "camera_started" in _names(out)
    assert _find(out, "process_stopped")["reason"] == "supervisor_gone"


def test_a_second_ctrl_c_stops_the_supervisor_waiting() -> None:
    class AlwaysInterrupted:
        def wait(self) -> int:
            raise KeyboardInterrupt

    out = io.StringIO()
    code = supervise(
        ["x"], EventWriter(out), popen=lambda cmd, env: AlwaysInterrupted(), sleep=lambda s: None
    )
    assert code == 130 and _events(out)[-1]["exit_code"] is None


def test_bad_profile_and_supervisor_limits_are_usage_errors(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("profile: eye-999\n", encoding="utf-8")
    lock = ["--source", "synthetic", "--lock-dir", str(tmp_path / "lock")]
    result = _cli("--config", str(bad), "run", *lock, "--seconds", "1")
    assert result.returncode == 2 and "internal_error" not in result.stdout
    for args in (["--backoff", "60"], ["--max-restarts", "-1"], ["--window", "0"]):
        assert _cli("supervise", *args, "--", "run", *lock).returncode == 2


def test_the_default_profile_is_eye_60() -> None:
    """D18: the app runs eye tracking at 60 fps by default; the shipped file agrees."""
    from iriskey.app.config import AppConfig

    shipped = Path(__file__).resolve().parents[2] / "config" / "iriskey.yaml"
    assert AppConfig().profile == "eye-60"
    assert "profile: eye-60" in shipped.read_text(encoding="utf-8")


def test_ir_enabled_in_the_config_is_refused_until_the_runner_drives_it(tmp_path: Path) -> None:
    """Sprint 8 review: ir.enabled was accepted and silently did nothing."""
    from iriskey.safety.ir import IrConfig

    out = io.StringIO()
    runner = _runner(tmp_path, out, _synthetic, ir=IrConfig(enabled=True))
    with pytest.raises(UsageError, match="ir.enabled"):
        runner.run(RunRequest(seconds=0.2))


# --- ISSUE-067: what a stuck or dead reader of the events does to the process -----------


def _cli_child(tmp_path: Path, *options: str) -> subprocess.Popen[bytes]:
    config = tmp_path / "stats.yaml"
    config.write_text(
        "modules:\n  frame_stats:\n    enabled: true\n    settings: {every_n: 1}\n",
        encoding="utf-8",
    )
    command = [
        sys.executable, "-m", "iriskey", "--config", str(config), "run",
        "--source", "synthetic", "--lock-dir", str(tmp_path), *options,
    ]  # fmt: skip
    env = {**os.environ, "IRISKEY_FAULT_INJECTION": "1"}
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)  # noqa: S603


def test_a_session_ends_although_nobody_reads_its_events(tmp_path: Path) -> None:
    child = _cli_child(tmp_path, "--seconds", "4")
    try:
        assert child.wait(timeout=40) == 0  # before the fix: never (only a kill helped)
    finally:
        child.terminate()
        child.communicate(timeout=20)


def test_a_camera_error_keeps_its_exit_code_when_the_reader_is_gone(tmp_path: Path) -> None:
    child = _cli_child(tmp_path, "--simulate-camera-loss-after", "60")
    try:
        assert child.stdout is not None
        child.stdout.readline()
        child.stdout.close()  # the reader dies
        assert child.wait(timeout=40) == 3  # before the fix: 120, so never restarted
    finally:
        child.terminate()
        child.wait(timeout=20)


# --- ISSUE-076: a lost recording is never reported as success ---------------------------


def _full_after(monkeypatch: pytest.MonkeyPatch, module: object, name: str) -> None:
    """The card is full when the recording ``name`` writes its data."""

    def fail(*_a: object, **_k: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(module, name, fail)


def test_a_raw_burst_that_could_not_be_written_is_a_storage_exit(
    tmp_path: Path, data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iriskey.sinks import burst as burst_module

    _full_after(monkeypatch, burst_module.ReplayWriter, "write")
    for seconds in (1.0, 0.1):  # the burst ends during the session, or in the cleanup
        out = io.StringIO()
        runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root)
        code = runner.run(RunRequest(seconds=seconds, burst_seconds=0.3))
        assert _find(out, "burst_written")["complete"] is False
        assert code == EXIT_STORAGE and _events(out)[-1]["exit_code"] == EXIT_STORAGE


def test_a_video_write_error_found_at_the_end_is_a_storage_exit(
    tmp_path: Path, data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iriskey.core import background_file

    _full_after(monkeypatch, background_file.SealedWriter, "write")
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root)
    code = runner.run(RunRequest(seconds=0.3, video=True))  # shorter than the video watcher
    assert _find(out, "recording_stopped")["error"]
    assert code == EXIT_STORAGE


def test_a_video_longer_than_the_limit_is_refused_before_the_camera_opens(
    tmp_path: Path, data_root: Path
) -> None:
    """It used to stop at ``max_minutes`` and still end with exit 0."""
    config = {"video": VideoConfig(max_minutes=1.0)}
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root, **config)
    with pytest.raises(UsageError, match="max_minutes"):
        runner.run(RunRequest(seconds=61, video=True))
    assert _names(out) == []


# --- ISSUE-077: the camera did not close, or the camera library is stuck -----------------


class CloseFails(SyntheticSource):
    def __init__(self) -> None:
        super().__init__(64, 32, 120.0, realtime=True)

    def stop(self) -> None:
        from iriskey.camera.ownership import CameraCloseError

        super().stop()
        raise CameraCloseError("camera did not close")


def test_a_finished_session_is_not_repeated_because_the_close_failed(tmp_path: Path) -> None:
    """Exit 3 made the supervisor record the same person again."""
    out = io.StringIO()
    code = _runner(tmp_path, out, lambda _c: CloseFails()).run(RunRequest(seconds=0.2))
    assert _names(out) == ["camera_started", "camera_stopped", "camera_error"]
    assert _events(out)[-1]["reason"] == "close_failed" and code == EXIT_OK
    out = io.StringIO()
    request = RunRequest(seconds=5, simulate_loss_after=5)
    assert _runner(tmp_path, out, lambda _c: CloseFails()).run(request) == EXIT_CAMERA_ERROR


class HangingSource(SyntheticSource):
    """The camera library never comes back from a read (it ignores the timeout)."""

    def __init__(self) -> None:
        super().__init__(64, 32, 120.0, realtime=True)
        self.left = 10
        self.release = threading.Event()

    def read(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
        self.left -= 1
        if self.left <= 0:
            self.release.wait(20)
        return super().read(timeout)

    def stop(self) -> None:
        self.release.set()
        super().stop()


def test_a_capture_thread_stuck_in_the_camera_library_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stall watchdog runs on that same thread, so it can not see this."""
    from iriskey.app import runner as runner_module

    monkeypatch.setattr(runner_module, "HANG_ALLOWANCE_S", 0.5, raising=False)
    out = io.StringIO()
    code = _runner(tmp_path, out, lambda _c: HangingSource()).run(RunRequest(seconds=4))
    assert code == EXIT_CAMERA_ERROR
    assert _find(out, "camera_error")["reason"] == "unresponsive"


def test_a_signal_with_a_failed_close_reports_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from iriskey import cli

    class Interrupted(CloseFails):
        def read(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
            return super().read(timeout)

    monkeypatch.setattr(cli, "synthetic_source", lambda _c: Interrupted())
    monkeypatch.setattr(cli.Runner, "_work", lambda *_a: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert cli.main(["run", "--source", "synthetic", "--lock-dir", str(tmp_path)]) == 130
    names = [e["event"] for e in _lines(capsys.readouterr().out)]
    assert names == ["camera_started", "camera_stopped", "camera_error", "process_stopped"]


# --- small ones (ISSUE-078) ---------------------------------------------------------------


def test_a_config_that_can_not_be_read_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot be read"):
        load_config(tmp_path)  # a folder: PermissionError or IsADirectoryError


def test_a_preview_that_ends_by_itself_is_reported_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iriskey.sinks import preview_stream

    def die(self) -> None:  # type: ignore[no-untyped-def]
        self._stopped_by = "encoder_failed"
        self._stop.set()

    monkeypatch.setattr(preview_stream.PreviewStream, "_reconcile", die)
    out = io.StringIO()
    settings = PreviewSettings(enabled=True, host="127.0.0.1", port=0)
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), preview=settings)
    seen: list[list[object]] = []
    threading.Timer(1.0, lambda: seen.append(_names(out))).start()
    assert runner.run(RunRequest(seconds=1.6, preview=True)) == EXIT_OK
    assert "preview_stopped" in seen[0] and _names(out).count("preview_stopped") == 1
    assert _find(out, "preview_stopped")["stopped_by"] == "encoder_failed"


def test_frames_the_sensor_lost_are_reported(tmp_path: Path) -> None:
    out = io.StringIO()
    _runner(tmp_path, out, _synthetic).run(RunRequest(seconds=0.2))
    assert isinstance(_events(out)[-1]["sensor_gaps"], int)
