"""Count the video packets of a sealed MPEG-TS file with ffprobe (bench helper, A15).

The file is decrypted into ffprobe's stdin (``core.sealed.copy_plain``): no plaintext
ever reaches the card. Returns None when ffprobe is missing or prints no count.
Used by the recorder hardware test and ``scripts/recorder_acceptance.py``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from iriskey.core.sealed import DataKey, copy_plain

_ARGS = (
    "-v error -select_streams v:0 -count_packets -show_entries stream=nb_read_packets"
    " -of csv=p=0 -f mpegts -i pipe:0"
).split()


def count_video_packets(path: Path, key: DataKey, timeout: float = 600.0) -> int | None:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    proc = subprocess.Popen(  # noqa: S603 - fixed tool, our own data on stdin
        [ffprobe, *_ARGS],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert proc.stdin is not None and proc.stdout is not None  # noqa: S101
    try:
        try:
            copy_plain(path, key, proc.stdin)
        except BrokenPipeError:
            pass  # ffprobe stopped reading early
        finally:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
        out = proc.stdout.read().decode(errors="replace")
        proc.wait(timeout)
    except BaseException:
        # stdin is closed on every path, so ffprobe reaches the end of its input and
        # exits by itself: wait for it, never leave a zombie (runtime code kills nothing).
        proc.wait(timeout)
        raise
    finally:
        proc.stdout.close()
    first = next((line for line in out.splitlines() if line.strip()), "")
    return int(first) if first.strip().isdigit() else None  # MPEG-TS: printed per program
