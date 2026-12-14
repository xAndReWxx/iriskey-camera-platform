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
import time
from pathlib import Path

import numpy as np
import pytest
from test_preview_stream import StreamingSource  # tests/unit is on sys.path

from iriskey.app.config import AppConfig, ConfigError, VideoConfig, load_config, parse_config
from iriskey.app.runner import (
    EXIT_CAMERA_ERROR,
    EXIT_OK,
    EXIT_STORAGE,
    Runner,
    RunRequest,
    UsageError,
)
from iriskey.app.supervisor import ATTEMPT_ENV, SUPERVISOR_ENV, supervise
from iriskey.camera.ownership import CameraLock
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.events import EventError, EventWriter
from iriskey.sinks import datadir as datadir_module
from iriskey.sinks.preview_stream import PreviewSettings

ROOT = Path(__file__).resolve().parents[2]
POSIX = os.name == "posix"


def _events(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def _names(stream: io.StringIO) -> list[object]:
    return [e["event"] for e in _events(stream)]


# --- events -----------------------------------------------------------------------------


def test_events_are_json_lines_with_version_and_scalars_only() -> None:
    out = io.StringIO()
    writer = EventWriter(out, source="test")
    writer.emit("camera_error", reason="failed", error="SourceFailedError: x\nnew line", n=3)
    (event,) = _events(out)
    assert event["v"] == 0 and event["event"] == "camera_error" and event["source"] == "test"
    assert event["error"] == "SourceFailedError: xnew line"  # non-printable removed
    assert isinstance(event["mono_ns"], int)


@pytest.mark.parametrize(
    "value", [np.zeros(4, np.uint8), b"\x00\x01", [1, 2], {"a": 1}, float("nan")]
)
def test_events_refuse_arrays_bytes_and_containers(value: object) -> None:
    with pytest.raises(EventError):
        EventWriter(io.StringIO()).emit("camera_error", data=value)


def test_events_refuse_unknown_names_and_reserved_fields() -> None:
    writer = EventWriter(io.StringIO())
    with pytest.raises(EventError):
        writer.emit("door_open")
    with pytest.raises(EventError):
        writer.emit("camera_error", event="x")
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
    **config: object,
) -> Runner:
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
    assert _names(out) == ["camera_started"]


def test_simulated_camera_loss_emits_camera_error_and_exit_3(tmp_path: Path) -> None:
    out = io.StringIO()
    code = _runner(tmp_path, out, _synthetic).run(RunRequest(seconds=5, simulate_loss_after=10))
    assert code == EXIT_CAMERA_ERROR
    event = _events(out)[-1]
    assert event["event"] == "camera_error" and event["reason"] == "simulated"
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
    assert "stalled" in str(_events(out)[-1]["error"])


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
    assert "recording_stopped" in names and names[-1] == "preview_stopped"
    stopped = next(e for e in _events(out) if e["event"] == "recording_stopped")
    assert stopped["stopped_by"] == "user" and stopped["error"] is None
    assert list(data_root.glob("*.ts"))
    listening = next(e for e in _events(out) if e["event"] == "preview_listening")
    assert listening["authenticated"] is False


def test_disk_full_during_recording_is_a_clean_storage_stop(
    tmp_path: Path, data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gate extra: disk-full ends in a clean stop, not corruption or a crash loop.
    out = io.StringIO()
    runner = _runner(tmp_path, out, lambda _c: StreamingSource(), data_root)
    free = {"bytes": 10**12}
    monkeypatch.setattr(datadir_module.DataDir, "free_bytes", lambda self: free["bytes"])
    monkeypatch.setattr(datadir_module, "DEFAULT_RESERVE", 0)

    def fill_card() -> None:
        time.sleep(0.3)
        free["bytes"] = 0

    import threading

    threading.Thread(target=fill_card, daemon=True).start()
    code = runner.run(RunRequest(seconds=20, video=True))
    assert code == EXIT_STORAGE  # not a camera error: the supervisor does not restart
    stopped = next(e for e in _events(out) if e["event"] == "recording_stopped")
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
    still = next(e for e in _events(out) if e["event"] == "still_taken")
    assert (data_root / f"{still['name']}.pgm").exists()
    stopped = next(e for e in _events(out) if e["event"] == "recording_stopped")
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
    failed = next(e for e in _events(out) if e["event"] == "preview_stopped")
    assert failed["stopped_by"] == "bind_failed"
    assert "recording_started" in _names(out)


def test_the_session_ends_when_the_supervisor_is_gone(tmp_path: Path) -> None:
    out = io.StringIO()
    runner = _runner(tmp_path, out, _synthetic)
    runner._parent_pid = os.getppid() + 999_999  # not our parent: the supervisor is gone
    t0 = time.monotonic()
    assert runner.run(RunRequest(seconds=30)) == EXIT_OK
    assert time.monotonic() - t0 < 5
    assert _events(out)[-1]["reason"] == "supervisor_gone"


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
    assert _names(out) == ["process_restart", "process_restart", "supervisor_stopped"]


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


def _cli(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop(ATTEMPT_ENV, None)
    env.pop(SUPERVISOR_ENV, None)
    return subprocess.run(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "iriskey", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )


def _lines(stdout: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in stdout.splitlines() if line.startswith("{")]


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
    )
    assert result.returncode == 0, result.stderr
    names = [e["event"] for e in _lines(result.stdout)]
    assert names == [
        "camera_started",
        "camera_error",
        "process_restart",
        "camera_started",
        "supervisor_stopped",
    ]


def test_cli_rejects_bad_usage(tmp_path: Path) -> None:
    assert _cli("run", "--source", "synthetic").returncode == 2  # needs --lock-dir
    assert _cli("run", "--lock-dir", str(tmp_path)).returncode == 2  # only synthetic
    assert _cli("supervise", "--", "info").returncode == 2
    assert _cli("record", "--source", "synthetic", "--lock-dir", str(tmp_path)).returncode == 2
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
    assert _events(out)[-1]["reason"] == "unresponsive"


def test_missing_camera_library_is_a_usage_error(tmp_path: Path) -> None:
    def factory(_config: AppConfig) -> SyntheticSource:
        raise ModuleNotFoundError("No module named 'picamera2'", name="picamera2")

    with pytest.raises(UsageError, match="synthetic"):
        _runner(tmp_path, io.StringIO(), factory).run(RunRequest(seconds=0.1))
