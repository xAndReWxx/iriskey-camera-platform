"""DataDir: the one place sinks may write biometric data (P1-T6, gate S5).

The root is ``data/`` on the laptop and ``~/iriskey-data`` on the Pi (SD card, D15). It
must exist, must not be a symlink and, on POSIX, must be a 0700 directory owned by this
user. Names are generated (``<kind>-<UTC time>-<n>``) or checked against a strict
pattern, and every path is checked to be inside the root (gate: no ``../`` traversal).

**Encryption at rest (S7-T1):** a DataDir made with ``key`` makes every sink seal what it
writes (``core.sealed``). The app always passes the key; only tests and scripts that
delete their own non-human data run without one.

Free space is checked before a write starts: the planned size plus a reserve must fit,
so the SD card is never filled to the last byte.
"""

from __future__ import annotations

import itertools
import os
import re
import secrets
import shutil
import stat
import threading
import time
from pathlib import Path

from iriskey.core.recording import inside_data_root
from iriskey.core.sealed import DataKey

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
DEFAULT_RESERVE = 1024**3  # bytes always left free on the card


class DataDirError(Exception):
    """The data root is unsafe or a name/path is not allowed."""


class DiskSpaceError(DataDirError):
    """Not enough free space for the planned write (reserve included)."""


class DataDir:
    def __init__(
        self, root: Path, *, reserve_bytes: int = DEFAULT_RESERVE, key: DataKey | None = None
    ) -> None:
        root = Path(root).expanduser()
        if root.is_symlink():
            raise DataDirError("the data root must not be a symlink")
        try:
            info = root.stat()
        except FileNotFoundError:
            raise DataDirError("the data root does not exist") from None
        if not stat.S_ISDIR(info.st_mode):
            raise DataDirError("the data root is not a directory")
        if os.name == "posix":
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise DataDirError("the data root must be private (mode 0700)")
            if info.st_uid != os.getuid():
                raise DataDirError("the data root must belong to this user")
        if (
            isinstance(reserve_bytes, bool)
            or not isinstance(reserve_bytes, int)
            or reserve_bytes < 0
        ):
            raise ValueError("reserve_bytes must be an int >= 0")
        self.root = root.resolve(strict=True)
        self.reserve_bytes = reserve_bytes
        if key is not None and not isinstance(key, DataKey):
            raise TypeError("key must be a DataKey")
        self.key = key
        self._counter = itertools.count()
        self._lock = threading.Lock()

    @property
    def encrypted(self) -> bool:
        return self.key is not None

    def path(self, name: str, suffix: str = "") -> Path:
        """``<root>/<name><suffix>`` after checking the name; never outside the root."""
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise DataDirError("names may use only letters, digits, '_' and '-' (max 80)")
        if suffix and not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
            raise DataDirError(f"bad suffix {suffix!r}")
        candidate = self.root / f"{name}{suffix}"
        inside_data_root(candidate, self.root)
        return candidate

    def new_name(self, kind: str) -> str:
        """A unique, sortable name: ``<kind>-YYYYmmddTHHMMSSZ-<n>-<random>`` (no host or
        user). The random part keeps names unique across DataDir objects and restarts
        within the same second (ISSUE-024)."""
        if not NAME_RE.fullmatch(kind):
            raise DataDirError(f"bad kind {kind!r}")
        with self._lock:
            n = next(self._counter)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        return f"{kind}-{stamp}-{n}-{secrets.token_hex(3)}"

    def free_bytes(self) -> int:
        return shutil.disk_usage(self.root).free

    def require_free(self, planned_bytes: int) -> None:
        """Raise DiskSpaceError unless ``planned_bytes`` fit and the reserve stays free."""
        free = self.free_bytes()
        if free - planned_bytes < self.reserve_bytes:
            raise DiskSpaceError(
                f"not enough free space: need {planned_bytes / 1e6:.0f} MB + "
                f"{self.reserve_bytes / 1e6:.0f} MB reserve, free {free / 1e6:.0f} MB"
            )
