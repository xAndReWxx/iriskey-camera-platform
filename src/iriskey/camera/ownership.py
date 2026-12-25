"""Camera ownership: one owner process, a clear busy error, guaranteed cleanup.

``owned_camera(source)`` is the one way the runtime opens the camera:

1. takes an exclusive lock file (another IrisKey process gets CameraBusyError naming
   its PID; the OS frees the lock when the owner dies, even on SIGKILL);
2. refuses to open while an ``rpicam-*``/``libcamera-*`` program runs (names it);
3. starts the source; on SIGINT/SIGTERM/SIGHUP the main thread unwinds
   (KeyboardInterrupt / SystemExit(128+n)), which stops the source and frees the lock.
   Once cleanup has begun, a signal is deferred until the camera is closed (ISSUE-020);
4. an ``atexit`` hook stops any source still open when the interpreter exits.

If the camera does not close (CameraCloseError), the lock is **kept** until the process
exits: a lock that is free always means a camera that is free. The process should then
exit; recovery is a process restart (A8).

The real Pi camera can be started only inside ``owned_camera`` (Picamera2Source checks
the owner lock; AGENTS rule 7). Other Picamera2 programs (not ``rpicam-*``) are not in
the process check; libcamera's own busy error covers them (mapped by the adapter).

Signal handlers are process-wide: by default they are installed only when this runs on
the main thread. The service entrypoint will own the signal policy (A7).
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
from types import FrameType

from iriskey.camera.source import CameraBusyError, CameraCloseError, CameraSource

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
    """``<home of this uid>/.local/state/iriskey/camera.lock`` (A6).

    The home directory comes from the user database, not from the environment, so an
    SSH session, a CLI tool and a service of the same user always lock the same file
    (ISSUE-020). Not in a shared directory such as /tmp, so other users cannot block it.
    Windows (laptop unit tests only): a private temp directory.
    """
    if os.name == "posix":
        import pwd

        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        return home / ".local" / "state" / "iriskey" / "camera.lock"
    return Path(tempfile.gettempdir()) / "iriskey" / "camera.lock"


def _private_dir(directory: Path) -> None:
    directory.parent.mkdir(parents=True, exist_ok=True)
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


class _SignalGuard:
    """State shared by the signal handler and owned_camera()."""

    def __init__(self) -> None:
        self.fired = False  # a signal was handled (only the first one counts)
        self.deferring = False  # cleanup has begun: hold the signal until it is done
        self.pending: int | None = None


def _signal_exit(signum: int) -> BaseException:
    order = KeyboardInterrupt() if signum == signal.SIGINT else SystemExit(128 + signum)
    order.iriskey_signal = signum  # type: ignore[union-attr]  # see ``stop_order_behind``
    return order


def _is_lock_error(exc: BaseException) -> bool:
    """The two texts of ``threading`` for giving back a lock that is not held."""
    text = str(exc)
    return type(exc) is RuntimeError and ("un-acquired lock" in text or "unlocked lock" in text)


def stop_order_behind(exc: BaseException) -> BaseException | None:
    """The stop order (a signal) that a broken lock has covered, as a new exception, or None.

    The handler raises in the main thread wherever it is. If that is inside a lock of the
    standard library, just after the lock was given up, the ``with`` around it fails with
    ``RuntimeError: cannot release un-acquired lock``, and that error takes the place of the
    order (seen on the Pi in ``Future.result``, ISSUE-105). Python keeps the order as the
    context of the new error, also when somebody wraps it again.

    Only this error counts, alone or as the declared cause of another one (``raise ... from``).
    An error that came up later, while the program was ending, is news of its own and must stay
    what it is, above all a lamp that does not go off (``LightFault``)."""
    error: BaseException | None = exc
    for _ in range(20):  # no chain is this long; a ring must not hold the program
        if error is None:
            return None
        if _is_lock_error(error):
            signum = getattr(error.__context__, "iriskey_signal", None)
            return None if signum is None else _signal_exit(signum)
        error = error.__cause__
    return None


@contextlib.contextmanager
def keep_stop_order() -> Iterator[None]:
    """A signal that breaks a lock in the block ends it as a signal, never as that error. Put it
    inside every ``except Exception`` that would take the error for a fault of the camera."""
    try:
        yield
    except CameraCloseError:
        raise  # the camera is not free: the caller must know, and finds the order in it
    except Exception as exc:
        order = stop_order_behind(exc)
        if order is None:
            raise
        raise order  # noqa: B904 - the covering error stays as its context


RETRY_S = 0.0005  # a stop order inside a lock is raised this much later ...
MAX_RETRIES = 200  # ... but at the latest after 0.1 s: a lock that nobody gives back
_LOCK_STEPS = frozenset({"__enter__", "__exit__", "_release_save", "_acquire_restore"})


def _taking_a_lock(frame: FrameType | None) -> bool:
    """The main thread is inside ``threading.Condition``, between taking (or giving up) a lock
    and the ``try`` that gives it back. An exception raised there keeps the lock for ever, and the
    thread that closes the camera then waits for it (ISSUE-105)."""
    if frame is None or frame.f_code.co_filename != threading.__file__:
        return False
    if frame.f_code.co_name == "wait":  # safe from the moment when its ``try`` has begun
        return "saved_state" in frame.f_code.co_varnames and "gotit" not in frame.f_locals
    return frame.f_code.co_name in _LOCK_STEPS


@contextlib.contextmanager
def _signals_unwind() -> Iterator[_SignalGuard]:
    """Turn SIGINT/SIGTERM/SIGHUP into exceptions in the main thread, so ``with`` cleanup runs.

    Only the first signal counts; repeats are ignored. A signal that arrives after
    ``guard.deferring`` is set is held and raised once the block has exited (also when
    the block failed), so it cannot cut the camera close short and is never lost.
    Signals that were ignored (SIG_IGN, e.g. SIGINT in a background job) stay ignored.
    A signal that arrives while the main thread takes a lock is raised a moment later
    (``_taking_a_lock``; POSIX only: it needs the alarm clock of the process).
    Main thread only.
    """
    guard = _SignalGuard()
    waiting: list[int] = []  # the signal that is raised a moment later
    retries = 0

    def handler(signum: int, frame: FrameType | None) -> None:
        if guard.fired:
            return
        guard.fired = True
        arrive(signum, frame)

    def arrive(signum: int, frame: FrameType | None) -> None:
        nonlocal retries
        if guard.deferring:
            guard.pending = signum
            return
        if alarm is not None and retries < MAX_RETRIES and _taking_a_lock(frame):
            retries += 1
            waiting[:] = [signum]
            signal.setitimer(signal.ITIMER_REAL, RETRY_S)
            return
        raise _signal_exit(signum)

    def again(_alarm: int, frame: FrameType | None) -> None:
        if waiting:
            arrive(waiting.pop(), frame)

    previous = {}
    alarm = getattr(signal, "SIGALRM", None)  # not on Windows
    if alarm is not None and signal.getsignal(alarm) not in (signal.SIG_DFL, None):
        alarm = None  # somebody else uses the alarm clock: raise at once, as before
    try:  # a signal may come as soon as the first handler is there
        if alarm is not None:
            previous[alarm] = signal.SIG_DFL
            signal.signal(alarm, again)
        for sig in _SIGNALS:
            current = signal.getsignal(sig)
            if current == signal.SIG_IGN:
                continue
            previous[sig] = current
            signal.signal(sig, handler)
        with keep_stop_order():
            yield guard
    finally:
        if alarm is not None:
            signal.setitimer(signal.ITIMER_REAL, 0)
            if waiting:  # the block ended in the meantime
                guard.pending = waiting.pop()
        for sig, old in previous.items():
            signal.signal(sig, old if old is not None else signal.SIG_DFL)
        if guard.pending is not None:
            # Never lose a deferred signal (ISSUE-021): if the block failed, that error
            # becomes the context of the exit.
            raise _signal_exit(guard.pending)  # noqa: B012


_guards: list[tuple[int, _SignalGuard]] = []  # (thread id, guard) of open blocks


def begin_cleanup() -> None:
    """Call when the owner starts its own cleanup inside ``owned_camera()`` (stopping
    sinks, closing files): from now on a SIGINT/SIGTERM/SIGHUP is held until the camera
    is closed, then raised (ISSUE-029), so it cannot cut a file close short. No-op
    outside ``owned_camera()`` or when it handles no signals. Only the calling thread's
    blocks are marked (another owner thread keeps its own state)."""
    me = threading.get_ident()
    for thread_id, guard in list(_guards):
        if thread_id == me:
            guard.deferring = True


_live: list[tuple[CameraSource, CameraLock]] = []
_live_guard = threading.Lock()
_atexit_registered = False
_kept_locks: list[CameraLock] = []  # camera did not close: held until the process exits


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
        try:
            source.stop()
        except CameraCloseError:
            continue  # keep the lock: the OS frees it when the process ends
        except Exception:  # noqa: BLE001, S110 - best effort at exit
            pass
        with contextlib.suppress(Exception):
            lock.release()


@contextlib.contextmanager
def owned_camera(
    source: CameraSource,
    *,
    lock: CameraLock | None = None,
    check_processes: bool = True,
    handle_signals: bool | None = None,
    proc_root: Path = PROC_ROOT,
) -> Iterator[CameraSource]:
    """Own the camera for the ``with`` block: lock, check, start; always stop and unlock.

    ``handle_signals``: None (default) installs the signal handlers only on the main
    thread; True requires the main thread (RuntimeError otherwise); False never does.
    Raises CameraCloseError, and keeps the lock, if the camera did not close.
    """
    on_main = threading.current_thread() is threading.main_thread()
    if handle_signals and not on_main:
        raise RuntimeError("handle_signals=True needs the main thread")
    use_signals = on_main if handle_signals is None else handle_signals
    lock = lock if lock is not None else CameraLock()
    lock.acquire()
    entry = (source, lock)
    keep_lock = False
    try:
        if check_processes:
            others = foreign_camera_processes(proc_root)
            if others:
                names = ", ".join(f"{name} (pid {pid})" for pid, name in others)
                raise CameraBusyError(
                    f"camera is in use by {names}; stop it with: kill -TERM <pid>"
                )
        bind = getattr(source, "_bind_owner_lock", None)
        if bind is not None:
            bind(lock)  # Picamera2Source starts only while this lock is held
        _register(entry)
        signals = _signals_unwind() if use_signals else contextlib.nullcontext(_SignalGuard())
        with signals as guard:
            entry_guard = (threading.get_ident(), guard)
            _guards.append(entry_guard)
            try:
                with source:
                    try:
                        yield source
                    finally:
                        guard.deferring = True  # from here a signal waits for the close
                        left = getattr(source, "_reader_left", None)
                        if left is not None:
                            left()
            except CameraCloseError:
                keep_lock = True
                raise
            finally:
                _guards.remove(entry_guard)
    finally:
        _unregister(entry)
        if keep_lock:
            _kept_locks.append(lock)
        else:
            lock.release()
