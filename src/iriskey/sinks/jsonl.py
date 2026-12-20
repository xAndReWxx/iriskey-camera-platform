"""``JsonlSink`` (P4-T3): append events to a JSONL file that only the owner can read.

The file is opened with ``O_NOFOLLOW`` (a symlink is refused, so the path cannot be
redirected to another file) and its mode is set to 0600, also when it already existed
(P4 gate: JSONL files 0600). Events carry no biometric data (schema v1), but they
describe who used the system and when.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

from iriskey.core.events import Record, to_line


class JsonlSink:
    def __init__(self, path: Path | str) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        try:
            if os.name == "posix":
                os.fchmod(fd, 0o600)  # type: ignore[attr-defined]
            self._file = os.fdopen(fd, "a", encoding="utf-8", newline="\n")
        except BaseException:
            os.close(fd)
            raise
        self._lock = threading.Lock()

    def write(self, record: Record) -> None:
        with self._lock:
            self._file.write(to_line(record))
            self._file.flush()

    def close(self) -> None:
        with self._lock:
            if not self._file.closed:
                self._file.close()
