"""Camera ownership: lock, foreign-process check, signals, atexit (P1-T3). Evidence: synthetic.

Runs on the laptop (Windows lock backend) and on the Pi (flock backend).
"""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from iriskey.camera import ownership
from iriskey.camera.ownership import (
    CameraLock,
    default_lock_path,
    foreign_camera_processes,
    owned_camera,
)
from iriskey.camera.source import CameraBusyError
from iriskey.camera.synthetic_source import SyntheticSource

POSIX = os.name == "posix"

HOLDER = """
import os
import sys
from pathlib import Path
from iriskey.camera.ownership import CameraLock
lock = CameraLock(Path(sys.argv[1]))
lock.acquire()
print("locked", os.getpid(), flush=True)
sys.stdin.read()
"""

# Hard kill: SIGKILL on POSIX; on Windows os.kill(SIGTERM) calls TerminateProcess.
HARD_KILL = getattr(signal, "SIGKILL", signal.SIGTERM)


@pytest.fixture
def lock_path(tmp_path: Path) -> Path:
    directory = tmp_path / "run"
    directory.mkdir(mode=0o700)
    if POSIX:
        directory.chmod(0o700)
    return directory / "camera.lock"


@pytest.fixture
def no_procs(tmp_path: Path) -> Path:
    root = tmp_path / "proc"
    root.mkdir()
    return root


def _source() -> SyntheticSource:
    return SyntheticSource(width=16, height=8, fps=120.0)


# --- lock ---------------------------------------------------------------------------


def test_second_lock_in_same_process_is_refused_then_free_after_release(lock_path: Path) -> None:
    first = CameraLock(lock_path)
    first.acquire()
    with pytest.raises(CameraBusyError, match=f"IrisKey process {os.getpid()}"):
        CameraLock(lock_path).acquire()
    first.release()
    first.release()  # idempotent
    second = CameraLock(lock_path)
    second.acquire()
    assert second.held
    second.release()


def test_lock_held_by_another_process_and_freed_when_it_dies(lock_path: Path) -> None:
    child = subprocess.Popen(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", HOLDER, str(lock_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    holder: int | None = None
    try:
        assert child.stdout is not None
        word, pid = child.stdout.readline().split()
        assert word == "locked"
        # A Windows venv python.exe is a launcher: the real interpreter (which holds the
        # lock) is its child, with another PID (ISSUE-018). So kill the PID it reports.
        holder = int(pid)
        if POSIX:
            assert holder == child.pid
        with pytest.raises(CameraBusyError, match=rf"IrisKey process {holder}\b"):
            CameraLock(lock_path).acquire()
        os.kill(holder, HARD_KILL)  # the OS frees the lock, no stale lock remains
        holder = None
        child.wait(10)  # the launcher (Windows) exits once the holder is gone
    finally:
        if holder is not None:  # test failed early: never leave the holder running
            try:
                os.kill(holder, HARD_KILL)
            except OSError:
                pass
        if child.poll() is None:
            child.kill()
        child.wait(10)
        for stream in (child.stdin, child.stdout):
            if stream is not None:
                stream.close()
    lock = CameraLock(lock_path)
    lock.acquire()
    lock.release()


def test_default_lock_path_uses_runtime_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert default_lock_path() == tmp_path / "iriskey" / "camera.lock"


@pytest.mark.skipif(not POSIX, reason="POSIX permissions")
def test_lock_dir_and_file_are_private(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    lock = CameraLock()
    lock.acquire()
    lock.release()
    assert stat.S_IMODE(lock.path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(lock.path.stat().st_mode) == 0o600


@pytest.mark.skipif(not POSIX, reason="POSIX permissions")
def test_unsafe_lock_dir_is_refused(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    with pytest.raises(PermissionError, match="unsafe"):
        CameraLock(shared / "camera.lock").acquire()


@pytest.mark.skipif(not POSIX, reason="symlinks")
def test_symlinked_lock_file_is_refused(lock_path: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.write_text("keep")
    lock_path.symlink_to(target)
    with pytest.raises(OSError):
        CameraLock(lock_path).acquire()
    assert target.read_text() == "keep"


# --- other camera programs -------------------------------------------------------------


def _fake_proc(root: Path, pid: int, comm: str) -> None:
    (root / str(pid)).mkdir()
    (root / str(pid) / "comm").write_text(comm + "\n")


def test_foreign_camera_processes_are_found(no_procs: Path) -> None:
    _fake_proc(no_procs, 123, "rpicam-vid")
    _fake_proc(no_procs, 124, "libcamera-hello")
    _fake_proc(no_procs, 125, "python3")
    _fake_proc(no_procs, os.getpid(), "rpicam-self")  # never report ourselves
    (no_procs / "self").mkdir()
    (no_procs / "126").mkdir()  # process vanished: no comm
    assert foreign_camera_processes(no_procs) == [(123, "rpicam-vid"), (124, "libcamera-hello")]


def test_no_proc_filesystem_means_no_foreign_processes(tmp_path: Path) -> None:
    assert foreign_camera_processes(tmp_path / "missing") == []


def test_foreign_process_makes_open_fail_fast_without_starting(
    lock_path: Path, no_procs: Path
) -> None:
    _fake_proc(no_procs, 4242, "rpicam-hello")
    source = _source()
    with (
        pytest.raises(CameraBusyError, match=r"rpicam-hello \(pid 4242\)"),
        owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs),
    ):
        pytest.fail("body must not run")
    assert not source.is_running
    CameraLock(lock_path).acquire()  # lock was released


# --- owned_camera lifecycle -----------------------------------------------------------------


def test_owned_camera_starts_and_always_releases(lock_path: Path, no_procs: Path) -> None:
    source = _source()
    with owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs) as cam:
        assert cam is source and cam.is_running
        cam.read()
        with pytest.raises(CameraBusyError):
            CameraLock(lock_path).acquire()
    assert not source.is_running
    CameraLock(lock_path).acquire()


def test_error_in_body_still_releases(lock_path: Path, no_procs: Path) -> None:
    source = _source()
    with (
        pytest.raises(ValueError, match="boom"),
        owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs),
    ):
        raise ValueError("boom")
    assert not source.is_running
    CameraLock(lock_path).acquire()


@pytest.mark.parametrize(
    ("signum", "expected"),
    [(signal.SIGTERM, SystemExit), (signal.SIGINT, KeyboardInterrupt)],
)
def test_signal_stops_camera_releases_lock_and_restores_handlers(
    lock_path: Path, no_procs: Path, signum: int, expected: type[BaseException]
) -> None:
    before = signal.getsignal(signum)
    source = _source()
    with (
        pytest.raises(expected) as info,
        owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs),
    ):
        source.read()
        signal.raise_signal(signum)
        pytest.fail("signal must interrupt the body")
    if expected is SystemExit:
        assert info.value.code == 128 + signum
    assert not source.is_running
    assert signal.getsignal(signum) == before
    CameraLock(lock_path).acquire()


def test_ignored_sigint_stays_ignored(lock_path: Path, no_procs: Path) -> None:
    # A background job started by a script ignores SIGINT (ISSUE-017): keep that.
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        with owned_camera(_source(), lock=CameraLock(lock_path), proc_root=no_procs):
            assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGINT, previous)


def test_outside_main_thread_no_handlers_are_installed(lock_path: Path, no_procs: Path) -> None:
    before = signal.getsignal(signal.SIGTERM)
    seen: list[object] = []

    def worker() -> None:
        with owned_camera(_source(), lock=CameraLock(lock_path), proc_root=no_procs) as cam:
            cam.read()
            seen.append(signal.getsignal(signal.SIGTERM))

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(10)
    assert seen == [before]


def test_atexit_cleanup_stops_live_sources(lock_path: Path, no_procs: Path) -> None:
    source = _source()
    manager = owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs)
    manager.__enter__()
    try:
        ownership._cleanup_at_exit()
        assert not source.is_running
        CameraLock(lock_path).acquire()
    finally:
        manager.__exit__(None, None, None)  # still safe after the atexit cleanup
