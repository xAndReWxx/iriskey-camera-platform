"""CLI and supervised restart on the physical camera (P1-T8). Evidence: physical camera.

Acceptance (A12): a camera loss simulated in software (no cable pulling) makes the
process emit ``camera_error`` and exit 3; the supervisor starts it again and the new
process opens the camera. Non-human target; no recording is written by the restart test.
Only events (names and numbers) are printed (run with ``-s``).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

DATA_DIR = Path.home() / "iriskey-data"


def _cli(
    *args: str, timeout: float = 180, fault: bool = False
) -> tuple[int, list[dict[str, object]]]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("IRISKEY_")}
    if fault:
        env["IRISKEY_FAULT_INJECTION"] = "1"
    out = subprocess.run(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "iriskey", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )
    records = [json.loads(x) for x in out.stdout.splitlines() if x.startswith("{")]
    events = [{"event": r["event_type"], "attempt": r["attempt"], **r["payload"]} for r in records]
    return out.returncode, events


@pytest.mark.hw
def test_supervised_restart_reopens_the_camera() -> None:
    code, events = _cli(
        "supervise",
        "--backoff",
        "1",
        "--",
        "run",
        "--seconds",
        "5",
        "--simulate-camera-loss-after",
        "240",
        fault=True,
    )
    names = [e["event"] for e in events]
    print("\n" + "\n".join(json.dumps(e) for e in events))
    assert code == 0, names
    assert names == [
        "camera_started",
        "camera_error",
        "camera_stopped",
        "process_restarted",
        "camera_started",
        "camera_stopped",
        "supervisor_stopped",
    ]
    assert events[1]["reason"] == "simulated" and events[2]["exit_code"] == 3
    assert events[4]["attempt"] == 1 and events[5]["exit_code"] == 0
    assert events[6]["exit_code"] == 0
    starts = [e for e in events if e["event"] == "camera_started"]
    assert all(e["camera"] and e["width"] == 1536 for e in starts)


@pytest.mark.hw
def test_info_on_the_pi() -> None:
    out = subprocess.run(  # noqa: S603 - our own module
        [sys.executable, "-m", "iriskey", "info"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    info = json.loads(out.stdout)
    assert info["picamera2"] is not None and info["camera_lock"] == "free"
    assert info["preview_enabled"] is False


@pytest.mark.hw
def test_record_with_burst_and_still_via_the_cli() -> None:
    if not DATA_DIR.is_dir():
        pytest.skip("~/iriskey-data missing (D15)")
    work = Path(tempfile.mkdtemp(prefix="cli-test-", dir=DATA_DIR))
    config = work / "config.yaml"
    config.write_text(f"data_dir: {work}\nreserve_mb: 512\n", encoding="utf-8")
    try:
        code, events = _cli("--config", str(config), "record", "--seconds", "4", "--burst", "1")
        names = [e["event"] for e in events]
        assert code == 0, names
        burst = next(e for e in events if e["event"] == "burst_written")
        assert burst["complete"] is True and burst["recorder_drops"] == 0
        video = next(e for e in events if e["event"] == "recording_stopped")
        assert video["error"] is None and video["stopped_by"] == "user"
        code, events = _cli("--config", str(config), "still")
        assert code == 0
        still = next(e for e in events if e["event"] == "still_taken")
        assert (still["width"], still["height"]) == (4608, 2592)
        print(f"\nburst {burst}\nvideo {video}\nstill {still}")
    finally:
        shutil.rmtree(work)
