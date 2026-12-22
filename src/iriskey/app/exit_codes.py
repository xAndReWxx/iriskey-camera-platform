"""Exit codes of the IrisKey process (P1-T8, decision A14). No imports: the supervisor,
the CLI and later the systemd unit (P10-T1) share this contract.

| Code | Meaning | Restarted |
|---|---|---|
| 0 | done | no |
| 1 | internal error (a bug, not the camera) | no |
| 2 | usage or config error | no |
| 3 | camera error (`camera_error`) | **yes** (A12) |
| 4 | storage: disk full, write error, incomplete recording, data dir unsafe | no (no crash loop) |
| 128+n | ended by signal n | only native crashes: SIGABRT 134, SIGBUS 135, SIGSEGV 139 |

A native crash is most likely inside libcamera (C code), so it is treated like a camera
error. A signal sent by an operator (SIGINT 130, SIGTERM 143, SIGHUP 129) is not.
"""

EXIT_OK = 0
EXIT_INTERNAL = 1
EXIT_USAGE = 2
EXIT_CAMERA_ERROR = 3
EXIT_STORAGE = 4
EXIT_SIGINT = 130
NATIVE_CRASHES = frozenset({134, 135, 139})
RESTART_CODES = frozenset({EXIT_CAMERA_ERROR}) | NATIVE_CRASHES


def from_system_exit(exc: SystemExit) -> int:
    """The code of a ``SystemExit`` (128+n from the signal handlers); 1 if it has none."""
    return exc.code if isinstance(exc.code, int) else EXIT_INTERNAL


def from_wait_status(code: int) -> int:
    """``Popen.wait()`` returns -n for a child killed by signal n: report 128+n."""
    return 128 - code if code < 0 else code
