"""S7-T1: recordings, videos and stills are sealed when the DataDir has a key; no
plaintext frame reaches the disk, temp (``.partial``) files included.

Evidence: synthetic (SyntheticSource, a fake encoder source; files in tmp_path).
"""

from __future__ import annotations

import io
import json
import os
import shutil
import threading
from pathlib import Path

import numpy as np
import pytest
from test_sinks import _capable, _capture  # tests/unit is on sys.path

from iriskey.camera.replay_source import FileReplaySource, ReplayFormatError, read_header
from iriskey.core.background_file import BackgroundFile
from iriskey.core.frame import Frame
from iriskey.core.recording import ReplayWriter, open_new_private
from iriskey.core.sealed import MAGIC, DataKey, SealedReader
from iriskey.sinks.burst import RawBurstRecorder
from iriskey.sinks.datadir import DataDir
from iriskey.sinks.stills import StillWriter, read_pgm, read_still_meta
from iriskey.sinks.video import VideoRecorder

W, H = 64, 32


@pytest.fixture
def key() -> DataKey:
    return DataKey.generate()


@pytest.fixture
def sealed_data(tmp_path: Path, key: DataKey) -> DataDir:
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    if os.name == "posix":
        root.chmod(0o700)
    return DataDir(root, reserve_bytes=0, key=key)


def _all_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


def _assert_all_sealed(root: Path, rows: list[bytes]) -> None:
    files = _all_files(root)
    assert files
    for path in files:
        blob = path.read_bytes()
        assert blob.startswith(MAGIC), path.name
        for row in rows:
            assert row not in blob, f"plaintext pixels in {path.name}"


def _frame(i: int) -> Frame:
    rng = np.random.default_rng(i)
    pixels = rng.integers(0, 256, (H, W), dtype=np.uint8)
    return Frame(index=i, sensor_ts_ns=1000 + i * 16_666_667, pixels=pixels, metadata={"n": i})


def test_data_dir_carries_the_key(sealed_data: DataDir, key: DataKey) -> None:
    assert sealed_data.key is key
    assert sealed_data.encrypted


def test_burst_is_sealed_and_replays_with_the_key(sealed_data: DataDir, key: DataKey) -> None:
    source, bus, manager = _capture()
    check = bus.subscribe("check", "fifo", maxsize=1000)
    seen_files: set[str] = set()
    stop = threading.Event()

    def watch() -> None:  # every file that exists while writing, .partial included
        while not stop.is_set():
            for path in _all_files(sealed_data.root):
                head = path.read_bytes()[: len(MAGIC)]
                if len(head) == len(MAGIC):
                    seen_files.add(f"{path.parent.name}/{path.name}:{head == MAGIC}")

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        burst = RawBurstRecorder(bus, sealed_data, source.info).start(0.5, name="b1")
        result = burst.wait(10)
    finally:
        stop.set()
        watcher.join(5)
        manager.stop()
        source.stop()
    assert result.complete and result.frames_written > 20
    assert any(name.startswith("b1.partial/") for name in seen_files)  # watched while writing
    assert all(name.endswith(":True") for name in seen_files), seen_files
    seen = {f.index: f for f in check}
    rows = [seen[i].pixels[H // 2].tobytes() for i in list(seen)[:20]]
    _assert_all_sealed(sealed_data.root, rows)
    assert read_header(result.path, key=key)["width"] == W
    with FileReplaySource(result.path, key=key) as replay:
        frames = list(replay)
    assert len(frames) == result.frames_written
    for frame in frames:
        assert np.array_equal(frame.pixels, seen[frame.index].pixels)


def test_a_sealed_recording_needs_the_right_key(tmp_path: Path, key: DataKey) -> None:
    rec = tmp_path / "r"
    with ReplayWriter(rec, width=W, height=H, fps=60, key=key) as writer:
        for i in range(3):
            writer.write(_frame(i))
    with pytest.raises(ReplayFormatError, match="encrypted"):
        FileReplaySource(rec)
    with pytest.raises(ReplayFormatError, match="different key"):
        FileReplaySource(rec, key=DataKey.generate())


def test_plain_recordings_still_replay_with_a_key(tmp_path: Path, key: DataKey) -> None:
    rec = tmp_path / "plain"
    with ReplayWriter(rec, width=W, height=H, fps=60) as writer:
        writer.write(_frame(0))
    with FileReplaySource(rec, key=key) as replay:
        assert len(list(replay)) == 1


def test_a_changed_sealed_frame_is_refused(tmp_path: Path, key: DataKey) -> None:
    rec = tmp_path / "r"
    with ReplayWriter(rec, width=W, height=H, fps=60, key=key) as writer:
        for i in range(40):
            writer.write(_frame(i))
    frames_file = rec / "frames.y"
    blob = bytearray(frames_file.read_bytes())
    blob[100] ^= 0x10
    frames_file.write_bytes(bytes(blob))
    with FileReplaySource(rec, key=key) as replay, pytest.raises(ReplayFormatError):
        list(replay)


def test_a_crashed_sealed_recording_is_salvaged(tmp_path: Path, key: DataKey) -> None:
    """Copy the ``.partial`` directory after a sync() (as a crash would leave it): every
    frame up to the sync is readable with salvage=True; the copy is sealed too."""
    rec = tmp_path / "r"
    crashed = tmp_path / "crashed.partial"
    frames = [_frame(i) for i in range(100)]  # 100 x 2048 B = 3 full chunks + rest
    with ReplayWriter(rec, width=W, height=H, fps=60, key=key) as writer:
        for frame in frames:
            writer.write(frame)
        writer.sync()
        shutil.copytree(writer.partial_directory, crashed)
    _assert_all_sealed(crashed, [frames[5].pixels[1].tobytes()])
    with FileReplaySource(crashed, key=key) as replay, pytest.raises(ReplayFormatError):
        list(replay)  # no final record: truncated
    with FileReplaySource(crashed, key=key, salvage=True) as replay:
        got = list(replay)
    assert len(got) == 100  # sync() sealed every pending byte (commit)
    for frame in got:
        assert np.array_equal(frame.pixels, frames[frame.index].pixels)


def test_sealed_background_file_round_trip(tmp_path: Path, key: DataKey) -> None:
    path = tmp_path / "v.ts"
    stream = BackgroundFile(open_new_private(path), key=key)
    assert not stream.seekable()
    data = os.urandom(300_000)
    for i in range(0, len(data), 1880):
        stream.write(data[i : i + 1880])
    stream.close()
    assert stream.error is None
    blob = path.read_bytes()
    assert blob.startswith(MAGIC) and data[:64] not in blob
    assert SealedReader(io.BytesIO(blob), key).read() == data


def test_sealed_background_file_refuses_a_seek_back(tmp_path: Path, key: DataKey) -> None:
    """A muxer that patches a header would need a seek back: never raise into the
    encoder thread, mark the file broken instead (it was written sequentially)."""
    stream = BackgroundFile(open_new_private(tmp_path / "v.ts"), key=key)
    stream.write(b"a" * 100)
    stream.seek(0)
    assert stream.write(b"b") == 1  # no exception
    with pytest.raises(OSError, match="sequential"):
        stream.close()


def test_sealed_video_file(sealed_data: DataDir, key: DataKey) -> None:
    source, manager = _capable()
    try:
        video = VideoRecorder(manager, sealed_data, check_interval=0.05)
        path = video.start(name="v1")
        video.stop()
    finally:
        manager.stop()
        source.stop()
    blob = path.read_bytes()
    assert blob.startswith(MAGIC)
    assert SealedReader(io.BytesIO(blob), key).read() == b"video"


def test_sealed_still(sealed_data: DataDir, key: DataKey) -> None:
    source, manager = _capable()
    try:
        result = StillWriter(manager, sealed_data).capture(name="s1")
    finally:
        manager.stop()
        source.stop()
    for path in (result.image, result.meta):
        assert path.read_bytes().startswith(MAGIC)
    assert read_pgm(result.image, key=key).shape == (4, 6)
    assert read_still_meta(result.meta, key=key)["format"] == "iriskey-still"
    with pytest.raises(ValueError, match="encrypted"):
        read_pgm(result.image)
    # The metadata JSON holds no pixels, but it is sealed too: one rule for the data dir.
    with pytest.raises(json.JSONDecodeError):
        json.loads(result.meta.read_bytes().decode("latin-1"))
