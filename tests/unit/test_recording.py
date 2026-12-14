"""Recording writer: data root, crash-safe ``.partial``, salvage reading (P1-T6).

Evidence: synthetic (recordings in pytest's tmp_path).
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from iriskey.camera.replay_source import FileReplaySource, ReplayFormatError
from iriskey.core.frame import Frame
from iriskey.core.recording import (
    FRAMES_FILE,
    INDEX_FILE,
    DataRootError,
    ReplayWriter,
    inside_data_root,
)

W, H = 16, 8


def _frame(i: int) -> Frame:
    return Frame(index=i, sensor_ts_ns=1000 + i * 10, pixels=np.full((H, W), i, np.uint8))


def _writer(path: Path, **kwargs: object) -> ReplayWriter:
    return ReplayWriter(path, width=W, height=H, fps=120.0, **kwargs)  # type: ignore[arg-type]


def test_recording_is_partial_until_closed(tmp_path: Path) -> None:
    writer = _writer(tmp_path / "rec")
    writer.open()
    writer.write(_frame(0))
    assert (tmp_path / "rec.partial").is_dir()
    assert not (tmp_path / "rec").exists()
    writer.close()
    assert (tmp_path / "rec").is_dir()
    assert not (tmp_path / "rec.partial").exists()
    writer.close()  # idempotent


def test_failed_close_keeps_the_partial_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _writer(tmp_path / "rec")
    writer.open()
    writer.write(_frame(0))

    def no_space(fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", no_space)
    with pytest.raises(OSError, match="No space"):
        writer.close()
    assert (tmp_path / "rec.partial").is_dir()
    assert not (tmp_path / "rec").exists()


def test_existing_final_or_partial_is_never_overwritten(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    with pytest.raises(FileExistsError):
        _writer(tmp_path / "a").open()
    (tmp_path / "b.partial").mkdir()
    with pytest.raises(FileExistsError):
        _writer(tmp_path / "b").open()


def test_partial_suffix_is_not_a_recording_name(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="partial"):
        _writer(tmp_path / "x.partial")


@pytest.mark.parametrize("name", ["../outside", "sub/../../outside", "."])
def test_writer_refuses_paths_outside_the_data_root(tmp_path: Path, name: str) -> None:
    root = tmp_path / "data"
    root.mkdir()
    with pytest.raises(DataRootError):
        _writer(root / name, data_root=root)


def test_writer_inside_the_data_root_is_allowed(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    with _writer(root / "rec", data_root=root) as writer:
        writer.write(_frame(0))
    assert (root / "rec" / FRAMES_FILE).is_file()


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_symlink_out_of_the_data_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside)
    with pytest.raises(DataRootError):
        inside_data_root(root / "link" / "rec", root)


def _crashed(tmp_path: Path, n: int) -> Path:
    """A writer that wrote ``n`` frames and then 'crashed' (files flushed, no close)."""
    writer = _writer(tmp_path / "rec")
    writer.open()
    for i in range(n):
        writer.write(_frame(i))
    assert writer._frames is not None and writer._index is not None
    writer._frames.flush()
    writer._index.flush()
    writer._frames.close()
    writer._index.close()
    return writer.partial_directory


def test_salvage_reads_a_partial_recording_with_a_torn_tail(tmp_path: Path) -> None:
    partial = _crashed(tmp_path, 5)
    with open(partial / FRAMES_FILE, "ab") as f:
        f.write(b"\x01" * 7)  # half a frame
    with open(partial / INDEX_FILE, "ab") as f:
        f.write(b'{"index":5,"sensor_t')  # torn line
    with pytest.raises(ReplayFormatError):
        with FileReplaySource(partial) as strict:
            list(strict)
    with FileReplaySource(partial, salvage=True) as source:
        frames = list(source)
    assert [f.index for f in frames] == [0, 1, 2, 3, 4]
    assert int(frames[4].pixels[0, 0]) == 4


def test_salvage_stops_where_pixels_are_missing(tmp_path: Path) -> None:
    partial = _crashed(tmp_path, 4)
    size = (partial / FRAMES_FILE).stat().st_size
    with open(partial / FRAMES_FILE, "r+b") as f:
        f.truncate(size - W * H - 3)  # index is ahead of the pixels
    with FileReplaySource(partial, salvage=True) as source:
        assert [f.index for f in source] == [0, 1]


def test_salvage_still_rejects_bad_records(tmp_path: Path) -> None:
    partial = _crashed(tmp_path, 2)
    with open(partial / INDEX_FILE, "ab") as f:
        f.write(b'{"index":0,"sensor_ts_ns":1,"metadata":{}}\n')  # goes backwards
    with FileReplaySource(partial, salvage=True) as source, pytest.raises(ReplayFormatError):
        list(source)


def test_error_inside_with_keeps_the_recording_partial(tmp_path: Path) -> None:
    """ISSUE-024: a failed body must not give a torn recording its final name."""
    with pytest.raises(RuntimeError), _writer(tmp_path / "rec") as writer:
        writer.write(_frame(0))
        raise RuntimeError("boom")
    assert (tmp_path / "rec.partial").is_dir()
    assert not (tmp_path / "rec").exists()


def test_error_text_never_contains_a_path(tmp_path: Path) -> None:
    from iriskey.core.recording import error_text

    exc = OSError(2, "No such file or directory", str(tmp_path / "secret"))
    assert error_text(exc) == "FileNotFoundError: [Errno 2] No such file or directory"
    assert error_text(ValueError("bad\nvalue")) == "ValueError: badvalue"
