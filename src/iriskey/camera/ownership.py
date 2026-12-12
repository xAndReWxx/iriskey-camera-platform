"""Camera ownership: one owner process, a clear busy error, guaranteed cleanup.

``owned_camera(source)`` is the one way the runtime opens the camera:

1. takes an exclusive lock file (another IrisKey process gets CameraBusyError naming
   its PID; the OS frees the lock when the owner dies, even on SIGKILL);
2. refuses to open while an ``rpicam-*``/``libcamera-*`` program runs (names it);
3. starts the source; on SIGINT/SIGTERM/SIGHUP the main thread unwinds
   (KeyboardInterrupt / SystemExit(128+n)), which stops the source and frees the lock;
4. an ``atexit`` hook stops any source still open when the interpreter exits.

A busy camera reported by libcamera itself (race with a program started after the
check) is mapped to CameraBusyError by the adapter.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import signal
import stat
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

from iriskey.camera.source import CameraBusyError, CameraSource

CAMERA_PROGRAMS = ("rpicam-", "libcamera-")
PROC_ROOT = Path("/proc")
_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name)
)

if sys.platform == "win32":  # laptop: unit tests only, no camera
    import msvcrt

    _LOCK_OFFSET = 4096  # lock one byte past the PID text, so others can still read it

    def _try_lock(fd: int) -> bool:
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(fd: int) -> None:
        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


def default_lock_path() -> Path:
    """``$XDG_RUNTIME_DIR/iriskey/camera.lock`` (per user, tmpfs), else a private temp dir."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "iriskey" / "camera.lock"
    user = str(os.getuid()) if hasattr(os, "getuid") else "user"
    return Path(tempfile.gettempdir()) / f"iriskey-{user}" / "camera.lock"


def _private_dir(directory: Path) -> None:
    directory.mkdir(mode=0o700, exist_ok=True)
    if os.name != "posix":
        return
    st = os.lstat(directory)
    unsafe = (
        not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077
    )
    if unsafe:
        raise PermissionError(f"unsafe lock directory {directory.name!r}: must be ours, mode 0700")


class CameraLock:
    """Exclusive, non-blocking, process-wide camera lock (flock on the Pi)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path if path is not None else default_lock_path()
        self._fd: int | None = None
        self._guard = threading.Lock()

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> None:
        with self._guard:
            if self._fd is not None:
                raise RuntimeError("CameraLock is already held by this object")
            _private_dir(self.path.parent)
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_BINARY", 0)
            fd = os.open(self.path, flags, 0o600)
            try:
                if not _try_lock(fd):
                    holder = _read_pid(fd)
                    raise CameraBusyError(
                        f"camera is held by IrisKey process {holder or '?'} (lock {self.path.name})"
                    )
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, f"{os.getpid():<16}\n".encode())
            except BaseException:
                os.close(fd)
                raise
            self._fd = fd

    def release(self) -> None:
        with self._guard:
            fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _unlock(fd)
        finally:
            os.close(fd)


def _read_pid(fd: int) -> int | None:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        text = os.read(fd, 32).decode("ascii", "replace").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def foreign_camera_processes(proc_root: Path = PROC_ROOT) -> list[tuple[int, str]]:
    """``(pid, name)`` of running rpicam-*/libcamera-* programs (Linux /proc; else [])."""
    if not proc_root.is_dir():
        return []
    found = []
    own = os.getpid()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit() or int(entry.name) == own:
            continue
        try:
            name = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue  # process ended or not readable
        if name.startswith(CAMERA_PROGRAMS):
            found.append((int(entry.name), name))
    return sorted(found)


@contextlib.contextmanager
def _signals_unwind() -> Iterator[None]:
    """Turn SIGINT/SIGTERM/SIGHUP into exceptions in the main thread, so ``with`` cleanup runs.

    Only the first signal raises; repeats are ignored so cleanup is not interrupted.
    Signals that were ignored (SIG_IGN, e.g. SIGINT in a background job) stay ignored.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    fired = False

    def handler(signum: int, frame: object) -> None:
        nonlocal fired
        if fired:
            return
        fired = True
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + signum)

    previous = {}
    for sig in _SIGNALS:
        current = signal.getsignal(sig)
        if current == signal.SIG_IGN:
            continue
        previous[sig] = current
        signal.signal(sig, handler)
    try:
        yield
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old if old is not None else signal.SIG_DFL)


_live: list[tuple[CameraSource, CameraLock]] = []
_live_guard = threading.Lock()
_atexit_registered = False


def _register(entry: tuple[CameraSource, CameraLock]) -> None:
    global _atexit_registered
    with _live_guard:
        _live.append(entry)
        if not _atexit_registered:
            atexit.register(_cleanup_at_exit)
            _atexit_registered = True


def _unregister(entry: tuple[CameraSource, CameraLock]) -> None:
    with _live_guard, contextlib.suppress(ValueError):
        _live.remove(entry)


def _cleanup_at_exit() -> None:
    with _live_guard:
        entries = list(_live)
        _live.clear()
    for source, lock in entries:
        with contextlib.suppress(Exception):
            source.stop()
        with contextlib.suppress(Exception):
            lock.release()


@contextlib.contextmanager
def owned_camera(
    source: CameraSource,
    *,
    lock: CameraLock | None = None,
    check_processes: bool = True,
    handle_signals: bool = True,
    proc_root: Path = PROC_ROOT,
) -> Iterator[CameraSource]:
    """Own the camera for the ``with`` block: lock, check, start; always stop and unlock."""
    lock = lock if lock is not None else CameraLock()
    lock.acquire()
    entry = (source, lock)
    try:
        if check_processes:
            others = foreign_camera_processes(proc_root)
            if others:
                names = ", ".join(f"{name} (pid {pid})" for pid, name in others)
                raise CameraBusyError(
                    f"camera is in use by {names}; stop it with: kill -TERM <pid>"
                )
        _register(entry)
        signals = _signals_unwind() if handle_signals else contextlib.nullcontext()
        with signals, source:
            yield source
    finally:
        _unregister(entry)
        lock.release()
