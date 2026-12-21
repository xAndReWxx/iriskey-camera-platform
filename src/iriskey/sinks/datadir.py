"""DataDir: the one place sinks may write biometric data (P1-T6, gate S5).

The root is ``data/`` on the laptop and ``~/iriskey-data`` on the Pi (SD card, D15). It
must exist, must not be a symlink and, on POSIX, must be a 0700 directory owned by this
user. Names are generated (``<kind>-<UTC time>-<n>``) or checked against a strict
pattern, and every path is checked to be inside the root (gate: no ``../`` traversal).

**Encryption at rest (S7-T1):** a DataDir made with ``key`` makes every sink seal what it
writes (``core.sealed``). A DataDir **needs** a key: only ``allow_plaintext=True`` (tests
with synthetic data, and the delete command, which writes nothing) makes one without.

**Subjects (S7-T3):** a person's data goes into ``<root>/subjects/<code>/`` (``for_subject``;
the code is a pseudonym such as ``s001``, never a name). ``delete_subject`` removes that
folder completely (``.partial`` recordings included), never following a symlink, and
checks that it is gone. On an SD card deleted blocks may stay on the flash until they
are reused; they hold only sealed (encrypted) data, readable only with the data key.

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
from dataclasses import dataclass
from pathlib import Path

from iriskey.core.layout import SUBJECTS_DIR
from iriskey.core.recording import error_text, inside_data_root
from iriskey.core.sealed import DataKey

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
SUBJECT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
DEFAULT_RESERVE = 1024**3  # bytes always left free on the card


class DataDirError(Exception):
    """The data root is unsafe or a name/path is not allowed."""


class DiskSpaceError(DataDirError):
    """Not enough free space for the planned write (reserve included)."""


def subject_code(value: object) -> str:
    """A subject pseudonym: lowercase letters, digits, ``_``, ``-``; at most 32; never
    a real name (gate S9)."""
    if not isinstance(value, str) or not SUBJECT_RE.fullmatch(value):
        raise DataDirError(
            "a subject code uses lowercase letters, digits, '_' and '-' (max 32), e.g. s001"
        )
    return value


@dataclass(frozen=True)
class DeletionResult:
    subject: str
    found: bool
    files: int  # files (and symlinks) removed, or that would be removed
    bytes: int
    dry_run: bool
    verified: bool  # the subject's folder no longer exists


class DataDir:
    def __init__(
        self,
        root: Path,
        *,
        reserve_bytes: int = DEFAULT_RESERVE,
        key: DataKey | None = None,
        allow_plaintext: bool = False,
    ) -> None:
        if key is None and not allow_plaintext:
            raise DataDirError("the data dir needs a data key (encryption at rest, S7-T1)")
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

    def for_subject(self, subject: str) -> DataDir:
        """The DataDir of one subject (``subjects/<code>``, 0700, created if missing);
        same reserve and key."""
        code = subject_code(subject)
        for directory in (self.root / SUBJECTS_DIR, self.root / SUBJECTS_DIR / code):
            if directory.is_symlink():
                raise DataDirError("a subject directory must not be a symlink")
            directory.mkdir(mode=0o700, exist_ok=True)
            if os.name == "posix":
                directory.chmod(0o700)
        return DataDir(
            self.root / SUBJECTS_DIR / code,
            reserve_bytes=self.reserve_bytes,
            key=self.key,
            allow_plaintext=self.key is None,
        )

    def existing_subject(self, subject: str) -> DataDir | None:
        """The DataDir of an existing subject, or None; **creates nothing** (verify and
        identify must not leave empty folders behind)."""
        code = subject_code(subject)
        folder = self.root / SUBJECTS_DIR / code
        if folder.is_symlink() or not folder.is_dir():
            return None
        return DataDir(
            folder,
            reserve_bytes=self.reserve_bytes,
            key=self.key,
            allow_plaintext=self.key is None,
        )

    def existing_subjects(self) -> list[str]:
        """Codes of the subject folders that exist (sorted); creates nothing."""
        base = self.root / SUBJECTS_DIR
        if base.is_symlink() or not base.is_dir():
            return []
        out = []
        for entry in os.scandir(base):
            if entry.is_dir(follow_symlinks=False):
                try:
                    out.append(subject_code(entry.name))
                except DataDirError:
                    continue
        return sorted(out)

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


def delete_subject(data: DataDir, subject: str, *, dry_run: bool = False) -> DeletionResult:
    """Delete everything in ``subjects/<code>`` (S7-T3). Symlinks are removed, never
        followed; the subject folder itself must not be a symlink. Only call it while no
        process records (the CLI holds the camera lock; stop a supervisor first, because the
    lock is free while it waits to restart its child, ISSUE-051). A failure part-way raises
    DataDirError naming how many files remain."""
    code = subject_code(subject)
    target = data.root / SUBJECTS_DIR / code
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        return DeletionResult(code, False, 0, 0, dry_run, verified=True)
    if stat.S_ISLNK(info.st_mode):
        raise DataDirError("the subject directory is a symlink: refused")
    if not stat.S_ISDIR(info.st_mode):
        raise DataDirError("the subject entry is not a directory")
    inside_data_root(target, data.root)
    try:
        walk = _walk(target)
    except OSError as exc:
        raise DataDirError(f"cannot read the subject folder: {error_text(exc)}") from None
    files, size = _count(walk)
    if dry_run:
        return DeletionResult(code, True, files, size, True, verified=False)
    try:
        for parent, dirs, names in walk:  # bottom-up: a folder is empty when reached
            for name in names:
                os.unlink(os.path.join(parent, name))
            for name in dirs:
                path = os.path.join(parent, name)
                if os.path.islink(path):
                    os.unlink(path)
                else:
                    os.rmdir(path)
        os.rmdir(target)
    except OSError as exc:
        left = _count(list(os.walk(target, topdown=False)))[0] if target.exists() else 0
        raise DataDirError(
            f"deletion incomplete: {left} files remain ({error_text(exc)}); run it again"
        ) from None
    return DeletionResult(code, True, files, size, False, verified=not os.path.lexists(target))


def _walk(top: Path) -> list[tuple[str, list[str], list[str]]]:
    def fail(exc: OSError) -> None:
        raise exc

    return list(os.walk(top, topdown=False, followlinks=False, onerror=fail))


def _count(walk: list[tuple[str, list[str], list[str]]]) -> tuple[int, int]:
    files = size = 0
    for parent, dirs, names in walk:
        for name in names + [d for d in dirs if os.path.islink(os.path.join(parent, d))]:
            entry = os.lstat(os.path.join(parent, name))
            files += 1
            size += entry.st_size if stat.S_ISREG(entry.st_mode) else 0
    return files, size
