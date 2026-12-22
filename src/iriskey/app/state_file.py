"""Small private files that must survive a restart: the tries (``app.tries``) and the light of
the day (``app.day_light``). One JSON object each, written whole or not at all."""

from __future__ import annotations

import json
import os
from pathlib import Path

BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def boot_id() -> str:
    """Names this start of the computer; "" where there is no such name (the laptop)."""
    try:
        return BOOT_ID.read_text(encoding="ascii").strip()
    except OSError:
        return ""


def load_state(path: Path, max_bytes: int) -> object:
    """The saved object; None if there is no file. ValueError: the file is damaged."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
    except FileNotFoundError:
        return None
    if len(raw) > max_bytes:
        raise ValueError("the state file is too large")
    try:
        data = json.loads(raw)
    except RecursionError:
        raise ValueError("the state file is damaged") from None
    if data is None:
        raise ValueError("the state file is empty")
    return data


def save_state(path: Path, data: object) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)
    if os.name == "posix":  # the new name must survive a power cut too
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
