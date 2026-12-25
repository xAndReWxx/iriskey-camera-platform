"""Camera ownership: lock, foreign-process check, signals, atexit (P1-T3). Evidence: synthetic.

Runs on the laptop (Windows lock backend) and on the Pi (flock backend).
"""

from __future__ import annotations

import contextlib
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import pytest

from iriskey.camera import ownership
from iriskey.camera.ownership import (
    CameraLock,
    default_lock_path,
    foreign_camera_processes,
    owned_camera,
)
from iriskey.camera.source import CameraBusyError, CameraCloseError, SourceFailedError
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


def test_default_lock_path_does_not_depend_on_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # ISSUE-020: an SSH session and a service of the same user must lock the same file.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    with_env = default_lock_path()
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    monkeypatch.delenv("HOME")
    assert default_lock_path() == with_env
    if POSIX:
        import pwd

        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        assert with_env == home / ".local" / "state" / "iriskey" / "camera.lock"


@pytest.mark.skipif(not POSIX, reason="POSIX permissions")
def test_lock_dir_and_file_are_private(tmp_path: Path) -> None:
    lock = CameraLock(tmp_path / "state" / "iriskey" / "camera.lock")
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
    [(signal.SIGTERM, SystemExit), (signal.SIGINT, KeyboardInterrupt)]
    + ([(signal.SIGHUP, SystemExit)] if hasattr(signal, "SIGHUP") else []),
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


def wait_and_be_stopped(signum: int, lock: object = None) -> None:
    """A wait of the standard library that a signal interrupts at the one bad moment: just after
    the lock was given up. No simulation of the error: it comes from ``threading`` itself."""
    condition = threading.Condition(lock)  # type: ignore[arg-type]  # None: an RLock, as in Future
    give_up = condition._release_save  # type: ignore[attr-defined]

    def give_up_and_be_stopped() -> object:
        saved = give_up()
        signal.raise_signal(signum)
        return saved

    condition._release_save = give_up_and_be_stopped  # type: ignore[attr-defined]
    with condition:
        condition.wait(5)


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("make_lock", [threading.RLock, threading.Lock])
@pytest.mark.parametrize(
    ("signum", "expected"), [(signal.SIGTERM, SystemExit), (signal.SIGINT, KeyboardInterrupt)]
)
def test_a_stop_order_inside_a_lock_of_the_library_is_not_lost(
    lock_path: Path,
    no_procs: Path,
    signum: int,
    expected: type[BaseException],
    make_lock: Callable[[], object],
    wrapped: bool,
) -> None:
    """ISSUE-105: "cannot release un-acquired lock" took its place, and the program ended with
    "capture failed" and exit code 1 instead of 143 (once in 131 stops on the Pi)."""
    source, seen = _source(), []
    with (
        pytest.raises(expected) as info,
        owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs),
    ):
        try:
            wait_and_be_stopped(signum, make_lock())
        except RuntimeError as exc:
            seen.append(str(exc))  # what the program saw instead of the stop order
            if wrapped:  # as Picamera2Source.read() does
                raise SourceFailedError(f"capture failed: {exc}") from exc
            raise
    if expected is SystemExit:
        assert info.value.code == 128 + signum
    texts = {
        threading.RLock: "cannot release un-acquired lock",
        threading.Lock: "release unlocked lock",
    }
    assert seen == [texts[make_lock]]
    assert not source.is_running
    CameraLock(lock_path).acquire()


MANY_SIGNALS = """
import os, random, sys, time
target = int(sys.argv[1])
while os.getppid() == target:
    end = time.perf_counter() + random.uniform(2e-4, 9e-4)
    while time.perf_counter() < end:
        pass
    os.kill(target, 15)
"""


@pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="needs the alarm clock of POSIX")
def test_stop_orders_at_any_moment_end_as_stop_orders_and_keep_no_lock(
    lock_path: Path, no_procs: Path
) -> None:
    """ISSUE-105: a second program sends SIGTERM at random moments while the main thread waits in
    the standard library. On the Pi 1 % of the stops were lost and 2 % kept the lock for ever."""
    ends: Counter[str] = Counter()
    before = signal.signal(signal.SIGTERM, lambda *_: None)  # between two stops
    sender = subprocess.Popen([sys.executable, "-c", MANY_SIGNALS, str(os.getpid())])  # noqa: S603
    try:
        until = time.monotonic() + 4.0
        while time.monotonic() < until:
            future: Future[None] = Future()
            try:
                with owned_camera(_source(), lock=CameraLock(lock_path), proc_root=no_procs):
                    while True:
                        future = Future()
                        with contextlib.suppress(TimeoutError):
                            future.result(timeout=2e-5)
            except SystemExit as exc:
                ends["stopped" if exc.code == 143 else f"code {exc.code}"] += 1
            except BaseException as exc:  # noqa: BLE001 - every other end is the fault
                ends[repr(exc)] += 1
            with ThreadPoolExecutor(1) as other:  # the main thread could take its own lock again
                free = other.submit(future._condition.acquire, blocking=False)  # type: ignore[attr-defined]
                ends["lock kept"] += not free.result()
    finally:
        sender.kill()
        sender.wait(10)
        signal.signal(signal.SIGTERM, before)
    assert ends.pop("lock kept") == 0 and set(ends) == {"stopped"}
    assert ends["stopped"] > 300  # enough to meet the old faults many times


def test_an_error_that_comes_after_a_stop_order_is_not_hidden(
    lock_path: Path, no_procs: Path
) -> None:
    """Found by the review of ISSUE-105: "the lamp did not go off" became a normal stop."""
    for broken_lock in (False, True):
        with (
            pytest.raises(LookupError, match="the lamp"),
            owned_camera(_source(), lock=CameraLock(lock_path), proc_root=no_procs),
        ):
            try:
                if broken_lock:
                    wait_and_be_stopped(signal.SIGTERM)
                signal.raise_signal(signal.SIGTERM)
            finally:
                raise LookupError("the lamp")  # noqa: B012 - as a failed light.off() does


def test_an_error_without_a_stop_order_stays_what_it_is(lock_path: Path, no_procs: Path) -> None:
    with (
        pytest.raises(SourceFailedError, match="really broken"),
        owned_camera(_source(), lock=CameraLock(lock_path), proc_root=no_procs),
    ):
        raise SourceFailedError("really broken") from RuntimeError("cable")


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


# --- ISSUE-020: the lock is free only when the camera is closed ----------------------


class _SignalDuringStop(SyntheticSource):
    def __init__(self, signum: int) -> None:
        super().__init__(width=16, height=8, fps=120.0)
        self.signum = signum
        self.stops = 0

    def stop(self) -> None:
        self.stops += 1
        if self.stops == 1:
            signal.raise_signal(self.signum)  # arrives in the middle of the close
        super().stop()


def test_signal_during_cleanup_waits_until_the_camera_is_closed(
    lock_path: Path, no_procs: Path
) -> None:
    source = _SignalDuringStop(signal.SIGTERM)
    with (
        pytest.raises(SystemExit) as info,
        owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs),
    ):
        source.read()
    assert info.value.code == 128 + signal.SIGTERM
    assert not source.is_running  # the close finished before the exit
    CameraLock(lock_path).acquire()


class _CameraThatDoesNotClose(SyntheticSource):
    def stop(self) -> None:
        super().stop()
        raise CameraCloseError("camera did not close within 5.0 s")


def test_camera_that_does_not_close_keeps_the_lock(lock_path: Path, no_procs: Path) -> None:
    source = _CameraThatDoesNotClose(width=16, height=8, fps=120.0)
    try:
        with (
            pytest.raises(CameraCloseError),
            owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs),
        ):
            source.read()
        with pytest.raises(CameraBusyError, match=f"IrisKey process {os.getpid()}"):
            CameraLock(lock_path).acquire()
    finally:
        while ownership._kept_locks:
            ownership._kept_locks.pop().release()


def test_signal_handling_on_request_needs_the_main_thread(lock_path: Path, no_procs: Path) -> None:
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            with owned_camera(
                _source(), lock=CameraLock(lock_path), proc_root=no_procs, handle_signals=True
            ):
                pass
        except BaseException as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(10)
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)
    CameraLock(lock_path).acquire()  # nothing was locked


def test_owned_camera_binds_its_lock_to_the_source(lock_path: Path, no_procs: Path) -> None:
    bound: list[CameraLock] = []

    class Binding(SyntheticSource):
        def _bind_owner_lock(self, lock: CameraLock) -> None:
            bound.append(lock)
            assert lock.held

    lock = CameraLock(lock_path)
    with owned_camera(Binding(width=16, height=8, fps=120.0), lock=lock, proc_root=no_procs):
        assert bound == [lock]


def test_signal_deferred_during_cleanup_is_kept_when_the_body_failed(
    lock_path: Path, no_procs: Path
) -> None:
    """ISSUE-021: the deferred SIGTERM must not be dropped because the body raised."""
    source = _SignalDuringStop(signal.SIGTERM)
    with (
        pytest.raises(SystemExit) as info,
        owned_camera(source, lock=CameraLock(lock_path), proc_root=no_procs),
    ):
        source.read()
        raise ValueError("body failed")
    assert info.value.code == 128 + signal.SIGTERM
    assert isinstance(info.value.__context__, ValueError)
    assert not source.is_running
    CameraLock(lock_path).acquire()
