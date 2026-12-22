"""BackgroundFile and ReplayWriter.sync_every_bytes (P1-T6, ISSUE-023). Evidence: synthetic."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from iriskey.core import background_file as bg
from iriskey.core.background_file import BackgroundFile, BackgroundFileError
from iriskey.core.frame import Frame
from iriskey.core.recording import ReplayWriter, open_new_private


def _file(path: Path, **kwargs: int) -> BackgroundFile:
    return BackgroundFile(open_new_private(path), **kwargs)


def test_writes_and_seeks_reach_the_disk_in_order(tmp_path: Path) -> None:
    path = tmp_path / "f"
    f = _file(path)
    assert f.write(b"hello ") == 6
    f.write(bytearray(b"world"))
    assert f.tell() == 11
    f.seek(0)
    f.write(b"J")  # a muxer patching a header
    f.seek(0, os.SEEK_CUR)
    f.close()
    assert path.read_bytes() == b"Jello world"
    assert f.closed and f.error is None
    f.close()  # idempotent


def test_write_never_waits_for_a_slow_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = threading.Event()
    real_write = os.write

    def blocked_write(fd: int, data: bytes) -> int:
        gate.wait(5)
        return real_write(fd, data)

    monkeypatch.setattr(bg.os, "write", blocked_write)
    path = tmp_path / "f"
    f = _file(path)
    t0 = time.monotonic()
    for _ in range(100):
        f.write(b"x" * 1000)
    assert time.monotonic() - t0 < 0.5  # the disk is 'stuck', write() is not
    gate.set()
    f.close()
    assert path.stat().st_size == 100_000


def test_overflow_drops_data_and_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    real_write = os.write
    monkeypatch.setattr(bg.os, "write", lambda fd, data: (gate.wait(5), real_write(fd, data))[1])
    f = _file(tmp_path / "f", max_queued_bytes=10)
    f.write(b"12345")
    f.write(b"12345678901")  # alone over the limit: dropped, file broken
    assert isinstance(f.error, BackgroundFileError)
    gate.set()
    with pytest.raises(BackgroundFileError, match="fell behind"):
        f.close()


def test_disk_error_is_raised_at_close(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(fd: int, data: bytes) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(bg.os, "write", full)
    f = _file(tmp_path / "f")
    f.write(b"abc")
    with pytest.raises(OSError, match="No space"):
        f.close()


def test_write_after_close_never_raises_into_the_encoder(tmp_path: Path) -> None:
    """ISSUE-024: a late encoder write is dropped and marked, never raised."""
    path = tmp_path / "f"
    f = _file(path)
    f.write(b"ok")
    f.close()
    assert f.write(b"late") == 4
    assert isinstance(f.error, BackgroundFileError)
    assert path.read_bytes() == b"ok"


def test_writer_syncs_every_n_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from iriskey.core import recording

    calls: list[int] = []
    monkeypatch.setattr(recording, "_datasync", lambda fd: calls.append(fd))
    w, h = 16, 8
    with ReplayWriter(
        tmp_path / "rec", width=w, height=h, fps=120.0, sync_every_bytes=3 * w * h
    ) as writer:
        for i in range(7):
            writer.write(Frame(index=i, sensor_ts_ns=i + 1, pixels=np.zeros((h, w), np.uint8)))
    # every 3 frames (pixels + index line >= 3 frames' pixels): 2 syncs x 2 files
    assert len(calls) == 4


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_sync_every_is_validated(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError):
        ReplayWriter(tmp_path / "r", width=4, height=4, fps=1.0, sync_every_bytes=value)  # type: ignore[arg-type]


def test_any_error_in_the_writer_thread_marks_the_file_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-078: only OSError was caught; the thread ended and the file looked complete."""

    def fail(*_a: object) -> int:
        raise ValueError("not an OSError")

    f = _file(tmp_path / "f")
    monkeypatch.setattr(bg.os, "write", fail)
    f.write(b"x")
    with pytest.raises(BackgroundFileError, match="ValueError"):
        f.close()
