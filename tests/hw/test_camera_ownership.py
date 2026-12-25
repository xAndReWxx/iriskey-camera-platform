"""Camera ownership on the physical camera (P1-T3, ISSUE-001). Evidence: physical camera.

Non-human target. No frame is written anywhere. Helpers are started without a shell
and stopped with signals; every test checks that no camera process is left behind.
"""

from __future__ import annotations

import os
import selectors
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO

import pytest

from iriskey.camera.ownership import foreign_camera_processes, owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.camera.source import CameraBusyError

HOLDER = Path(__file__).with_name("camera_holder.py")
PROFILE = "eye-120"
READY_TIMEOUT_S = 20.0
BUSY_LIMIT_S = 1.0
EXIT_LIMIT_S = 2.0
EXIT_CODES = {signal.SIGINT: 130, signal.SIGTERM: 143}


def _readline(proc: subprocess.Popen[str], timeout: float) -> str:
    assert proc.stdout is not None
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        if not selector.select(timeout):
            return ""
    return proc.stdout.readline().strip()


def _start_holder(log: IO[str] | int = subprocess.DEVNULL) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 - fixed interpreter and test helper path
        [sys.executable, str(HOLDER), PROFILE],
        stdout=subprocess.PIPE,
        stderr=log,  # read only when the exit code is wrong; no frame data is printed
        text=True,
    )


def _stop(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)


@pytest.fixture
def started() -> Iterator[list[subprocess.Popen[str]]]:
    """Camera free before; every helper stopped and camera free after."""
    assert not foreign_camera_processes(), "camera busy: stop rpicam/libcamera programs first"
    procs: list[subprocess.Popen[str]] = []
    yield procs
    for proc in procs:
        _stop(proc)
    assert not foreign_camera_processes(), "test left a camera program running"


@pytest.mark.hw
def test_second_iriskey_owner_gets_a_clear_busy_error(
    started: list[subprocess.Popen[str]],
) -> None:
    holder = _start_holder()
    started.append(holder)
    assert _readline(holder, READY_TIMEOUT_S) == "ready"
    t0 = time.monotonic()
    with (
        pytest.raises(CameraBusyError, match=rf"IrisKey process {holder.pid}\b"),
        owned_camera(Picamera2Source(load_profile(PROFILE))),
    ):
        pytest.fail("must not open")
    elapsed = time.monotonic() - t0
    print(f"\n[physical camera] busy (IrisKey owner) reported in {elapsed * 1000:.0f} ms")
    assert elapsed < BUSY_LIMIT_S


@pytest.mark.hw
def test_rpicam_program_is_named_and_libcamera_busy_is_mapped(
    started: list[subprocess.Popen[str]],
) -> None:
    program = shutil.which("rpicam-hello")
    if program is None:
        pytest.skip("rpicam-hello not installed")
    rpicam = subprocess.Popen(  # noqa: S603 - resolved fixed program, no shell
        [program, "-t", "0", "-n"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    started.append(rpicam)  # type: ignore[arg-type]
    time.sleep(3.0)  # let it acquire the camera
    assert rpicam.poll() is None, "rpicam-hello exited early"

    t0 = time.monotonic()
    with (
        pytest.raises(CameraBusyError, match=rf"rpicam-hello \(pid {rpicam.pid}\)"),
        owned_camera(Picamera2Source(load_profile(PROFILE))),
    ):
        pytest.fail("must not open")
    by_check = time.monotonic() - t0

    # Without the process check, libcamera's own EBUSY must still give CameraBusyError.
    t0 = time.monotonic()
    with (
        pytest.raises(CameraBusyError, match="another process"),
        owned_camera(Picamera2Source(load_profile(PROFILE)), check_processes=False),
    ):
        pytest.fail("must not open")
    by_libcamera = time.monotonic() - t0
    print(
        f"\n[physical camera] busy (rpicam-hello) by process check {by_check * 1000:.0f} ms, "
        f"by libcamera {by_libcamera * 1000:.0f} ms"
    )
    assert by_check < BUSY_LIMIT_S
    assert by_libcamera < BUSY_LIMIT_S


@pytest.mark.hw
def test_same_process_gets_frames_after_a_libcamera_busy_error(
    started: list[subprocess.Popen[str]],
) -> None:
    """ISSUE-019: a libcamera EBUSY must not leave this process unable to use the camera."""
    program = shutil.which("rpicam-hello")
    if program is None:
        pytest.skip("rpicam-hello not installed")
    rpicam = subprocess.Popen(  # noqa: S603 - resolved fixed program, no shell
        [program, "-t", "0", "-n"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    started.append(rpicam)  # type: ignore[arg-type]
    time.sleep(3.0)  # let it acquire the camera
    with (
        pytest.raises(CameraBusyError, match="another process"),
        owned_camera(Picamera2Source(load_profile(PROFILE)), check_processes=False),
    ):
        pytest.fail("must not open")
    _stop(rpicam)  # type: ignore[arg-type]
    assert not foreign_camera_processes()

    t0 = time.monotonic()
    with owned_camera(Picamera2Source(load_profile(PROFILE))) as camera:
        for _ in range(10):
            camera.read(timeout=5)
    elapsed = time.monotonic() - t0
    print(f"\n[physical camera] after libcamera busy: 10 frames + close in {elapsed:.2f} s")
    assert elapsed < 10.0


@pytest.mark.hw
def test_ten_open_read_kill_cycles_never_report_busy(
    started: list[subprocess.Popen[str]],
    tmp_path: Path,
) -> None:
    # SIGKILL while streaming can wedge the Pi's ISP driver until reboot (ISSUE-048):
    # opt-in only (IRISKEY_HW_SIGKILL=1, right after a reboot), never in the routine gate.
    kill = [signal.SIGKILL] if os.environ.get("IRISKEY_HW_SIGKILL") == "1" else []
    plan = ([signal.SIGINT, signal.SIGTERM, *kill] * 3) + [signal.SIGINT]
    lines = []
    for cycle, sig in enumerate(plan, start=1):
        log = (tmp_path / f"holder-{cycle}.txt").open("w+", encoding="utf-8")
        holder = _start_holder(log)
        started.append(holder)
        t0 = time.monotonic()
        line = _readline(holder, READY_TIMEOUT_S)
        ready_s = time.monotonic() - t0
        assert line == "ready", f"cycle {cycle}: holder said {line!r}"
        t0 = time.monotonic()
        holder.send_signal(sig)
        code = holder.wait(10)
        exit_s = time.monotonic() - t0
        lines.append(
            f"{cycle:>2} {sig.name:<7} ready {ready_s:4.2f} s, exit {exit_s:4.2f} s, rc {code}"
        )
        if sig == signal.SIGKILL:
            assert code == -signal.SIGKILL
        else:
            log.seek(0)
            said = log.read()[-600:]  # ISSUE-105: the reason was not kept
            assert code == EXIT_CODES[sig], f"cycle {cycle}: exit code {code}, {said}"
            assert exit_s < EXIT_LIMIT_S, f"cycle {cycle}: exit took {exit_s:.2f} s"
    # Camera is free for a new owner straight after the last kill.
    with owned_camera(Picamera2Source(load_profile(PROFILE))) as camera:
        camera.read(timeout=5)
    print("\n[physical camera] cycles:\n" + "\n".join(lines))
