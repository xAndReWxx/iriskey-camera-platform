"""Supervisor: restart the camera process after a camera failure (A12, P1-T8).

A plain wrapper loop until systemd takes over (P10-T1). It starts the child command
(``python -m iriskey run ...``, an argument list, never a shell), waits, and:

- exit ``EXIT_CAMERA_ERROR`` (3): start it again after a back-off (1, 2, 4 ... s, at most
  ``max_backoff_s``); more than ``max_restarts`` in ``window_s`` seconds: give up, so a
  broken camera never becomes a tight crash loop;
- any other exit (0 done, 2 usage, 4 storage/disk full, 128+n signal): stop and return it.

The supervisor never signals or kills its child (Sprint 1 gate: ownership code stops no
process). On Ctrl+C the terminal sends SIGINT to both; the supervisor waits for the child
to close the camera. If the supervisor itself is stopped, the child sees its parent is
gone (``IRISKEY_SUPERVISOR_PID``) and ends its session cleanly.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any

from iriskey.app.runner import RESTART_CODES
from iriskey.core.events import EventWriter

ATTEMPT_ENV = "IRISKEY_ATTEMPT"
SUPERVISOR_ENV = "IRISKEY_SUPERVISOR_PID"
EXIT_INTERRUPTED = 130


def supervise(
    command: Sequence[str],
    events: EventWriter,
    *,
    max_restarts: int = 5,
    window_s: float = 300.0,
    backoff_s: float = 1.0,
    max_backoff_s: float = 30.0,
    popen: Callable[..., Any] = subprocess.Popen,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    if not command:
        raise ValueError("no command to supervise")
    if max_restarts < 0 or window_s <= 0 or backoff_s < 0 or max_backoff_s < backoff_s:
        raise ValueError("bad restart limits")
    restarts: deque[float] = deque()
    attempt = 0
    while True:
        env = dict(os.environ)
        env[ATTEMPT_ENV] = str(attempt)
        env[SUPERVISOR_ENV] = str(os.getpid())
        proc = popen(list(command), env=env)  # an argument list: no shell
        try:
            code = proc.wait()
        except KeyboardInterrupt:
            # The child got the same SIGINT: wait until it has closed the camera.
            code = _wait_through_interrupts(proc)
            events.emit("supervisor_stopped", reason="interrupted", exit_code=code)
            return EXIT_INTERRUPTED
        if code not in RESTART_CODES:
            events.emit("supervisor_stopped", reason="child_exited", exit_code=code)
            return code
        now = clock()
        restarts.append(now)
        while restarts and now - restarts[0] > window_s:
            restarts.popleft()
        if len(restarts) > max_restarts:
            events.emit(
                "supervisor_stopped",
                reason="too_many_restarts",
                exit_code=code,
                restarts=len(restarts) - 1,
                window_s=window_s,
            )
            return code
        delay = min(max_backoff_s, backoff_s * 2 ** (len(restarts) - 1))
        attempt += 1
        events.emit("process_restart", attempt=attempt, exit_code=code, delay_s=delay)
        sleep(delay)


def _wait_through_interrupts(proc: Any) -> int:
    while True:
        try:
            return int(proc.wait())
        except KeyboardInterrupt:
            continue
