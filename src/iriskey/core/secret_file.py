"""Secret files (S7): the data key and the preview token. Standard library only, so
viewer tools on the laptop can read a token without the crypto library.

A secret file holds one line of 64 hex characters (32 random bytes). It is created 0600
in a 0700 directory and never overwritten; it is loaded only if it is a regular file of
this user with mode 0600 (POSIX), not a symlink.
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

SECRET_BYTES = 32
SECRET_FILE_MAX = 256  # bytes


class KeyFileError(ValueError):
    """A key or token file is missing, unsafe or malformed."""


def _private_parent(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        info = directory.lstat()
        if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid():
            raise KeyFileError("the key directory must be a real directory of this user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            directory.chmod(0o700)


def create_secret_file(path: Path) -> None:
    """Create a new secret file (32 random bytes as hex, 0600; parent 0700). Never
    overwrites: FileExistsError if it exists."""
    path = Path(path).expanduser()
    _private_parent(path.parent)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(secrets.token_bytes(SECRET_BYTES).hex().encode("ascii") + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def load_secret_file(path: Path) -> bytes:
    """Read a secret file; refuse it unless it is a regular file of this user with mode
    0600 (POSIX), not a symlink, holding exactly 64 hex characters."""
    path = Path(path).expanduser()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        raise KeyFileError(f"key file {path.name} not found") from None
    except OSError as exc:  # ELOOP: a symlink
        raise KeyFileError(f"cannot open key file {path.name}: {exc.strerror}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise KeyFileError(f"key file {path.name} is not a regular file")
        if os.name == "posix":
            if info.st_uid != os.getuid():
                raise KeyFileError(f"key file {path.name} must belong to this user")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise KeyFileError(f"key file {path.name} must be private (mode 0600)")
        data = os.read(fd, SECRET_FILE_MAX + 1)
    finally:
        os.close(fd)
    text = data.strip()
    if len(data) > SECRET_FILE_MAX or len(text) != 2 * SECRET_BYTES:
        raise KeyFileError(f"key file {path.name} must hold {2 * SECRET_BYTES} hex characters")
    try:
        return bytes.fromhex(text.decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise KeyFileError(f"key file {path.name} is not hex") from None
