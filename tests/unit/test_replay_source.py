"""FileReplaySource and ReplayWriter: record -> replay round trip, untrusted input (P1-T5).

Evidence: synthetic (recordings are written to pytest's tmp_path and deleted).
"""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from iriskey.camera.replay_source import (
    FRAMES_FILE,
    INDEX_FILE,
    FileReplaySource,
    ReplayFormatError,
    ReplayWriter,
    read_header,
)
from iriskey.camera.source import (
    CameraSource,
    EndOfStream,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.frame import Frame

POSIX = os.name == "posix"
W, H = 32, 16


def _record(directory: Path, frames: list[Frame], fps: float = 120.0) -> Path:
    with ReplayWriter(directory, width=W, height=H, fps=fps, source="test") as writer:
        for frame in frames:
            writer.write(frame)
    return directory


def _synthetic(n: int, **kwargs: object) -> list[Frame]:
    with SyntheticSource(W, H, 120.0, max_frames=n, **kwargs) as source:  # type: ignore[arg-type]
        return list(source)


def _frame(i: int, ts: int, **meta: object) -> Frame:
    return Frame(index=i, sensor_ts_ns=ts, pixels=np.full((H, W), i % 256, np.uint8), metadata=meta)


# --- round trip (the acceptance check) -------------------------------------------------


def test_record_then_replay_is_identical(tmp_path: Path) -> None:
    original = _synthetic(60, drop_every=7, start_ts_ns=5_000)  # timestamp gaps included
    rec = _record(tmp_path / "rec", original)
    with FileReplaySource(rec) as source:
        replayed = list(source)
    assert len(replayed) == len(original) == 60
    for a, b in zip(original, replayed, strict=True):
        assert (b.index, b.sensor_ts_ns) == (a.index, a.sensor_ts_ns)
        assert np.array_equal(a.pixels, b.pixels)
        assert dict(b.metadata) == dict(a.metadata)
        assert not b.pixels.flags.writeable


def test_replay_is_a_camera_source_with_recorded_info(tmp_path: Path) -> None:
    rec = _record(tmp_path / "rec", _synthetic(3), fps=56.03)
    source = FileReplaySource(rec)
    assert isinstance(source, CameraSource)
    assert (source.info.width, source.info.height, source.info.fps) == (W, H, 56.03)
    assert source.info.name == "replay:test"
    assert read_header(rec)["version"] == 1


def test_picamera2_style_metadata_comes_back_like_live_metadata(tmp_path: Path) -> None:
    meta = {
        "SensorTimestamp": np.int64(1_000),
        "ExposureTime": np.int32(3998),
        "AnalogueGain": np.float32(2.0),
        "AeLocked": np.bool_(True),
        "ColourGains": (1.5, 2.25),
        "ScalerCrop": (768, 432, 3072, 1728),
    }
    rec = _record(tmp_path / "rec", [_frame(0, 1_000, **meta)])
    with FileReplaySource(rec) as source:
        frame = source.read()
    assert dict(frame.metadata) == {
        "SensorTimestamp": 1_000,
        "ExposureTime": 3998,
        "AnalogueGain": 2.0,
        "AeLocked": True,
        "ColourGains": (1.5, 2.25),
        "ScalerCrop": (768, 432, 3072, 1728),
    }
    assert dict(frame.metadata) == {k: v for k, v in _frame(0, 1_000, **meta).metadata.items()}


def test_end_of_stream_and_single_use(tmp_path: Path) -> None:
    rec = _record(tmp_path / "rec", _synthetic(2))
    source = FileReplaySource(rec)
    with pytest.raises(SourceNotStartedError):
        source.read()
    source.start()
    source.read()
    source.read()
    with pytest.raises(EndOfStream):
        source.read()
    source.stop()
    source.stop()  # idempotent
    with pytest.raises(SourceNotStartedError):
        source.start()
    with pytest.raises(SourceNotStartedError):
        source.read()


def test_empty_recording_ends_at_once(tmp_path: Path) -> None:
    rec = _record(tmp_path / "rec", [])
    with FileReplaySource(rec) as source:
        assert list(source) == []


# --- writer ---------------------------------------------------------------------------


def test_writer_never_overwrites(tmp_path: Path) -> None:
    rec = _record(tmp_path / "rec", _synthetic(1))
    with pytest.raises(FileExistsError):
        _record(rec, _synthetic(1))


@pytest.mark.skipif(not POSIX, reason="POSIX permissions")
def test_recording_is_private(tmp_path: Path) -> None:
    rec = _record(tmp_path / "rec", _synthetic(1))
    assert stat.S_IMODE(rec.stat().st_mode) == 0o700
    for name in (FRAMES_FILE, INDEX_FILE):
        assert stat.S_IMODE((rec / name).stat().st_mode) == 0o600


def test_writer_rejects_bad_frames(tmp_path: Path) -> None:
    with ReplayWriter(tmp_path / "rec", width=W, height=H, fps=120.0) as writer:
        writer.write(_frame(0, 100))
        with pytest.raises(ValueError, match="strictly increase"):
            writer.write(_frame(0, 200))
        with pytest.raises(ValueError, match="strictly increase"):
            writer.write(_frame(1, 100))
        small = Frame(index=5, sensor_ts_ns=500, pixels=np.zeros((2, 2), np.uint8))
        with pytest.raises(ValueError, match="recording is"):
            writer.write(small)
        writer.write(_frame(2, 300, Thing=object(), Gain=2.0))  # skipped, not fatal
        writer.write(_frame(3, 400, Gain=float("nan")))
        writer.write(_frame(4, 500))
        assert (writer.count, writer.skipped) == (4, 2)
    with FileReplaySource(tmp_path / "rec") as source:
        frames = list(source)
    assert [f.index for f in frames] == [0, 2, 3, 4]  # refused frames left no trace
    assert dict(frames[1].metadata) == {"Gain": 2.0, "ReplaySkippedKeys": ("Thing",)}
    assert dict(frames[2].metadata) == {"ReplaySkippedKeys": ("Gain",)}
    assert "ReplaySkippedKeys" not in frames[3].metadata


@pytest.mark.parametrize(
    "kwargs",
    [
        {"width": 0, "height": H, "fps": 1.0},
        {"width": True, "height": H, "fps": 1.0},
        {"width": W, "height": 20_000, "fps": 1.0},
        {"width": W, "height": H, "fps": 0},
        {"width": W, "height": H, "fps": float("inf")},
    ],
)
def test_writer_validates_its_settings(tmp_path: Path, kwargs: dict) -> None:
    with pytest.raises(ValueError):
        ReplayWriter(tmp_path / "rec", **kwargs)


# --- the reader treats a recording as untrusted input ---------------------------------


def _raw(directory: Path, header: object, records: list[object], frames: int | None = None) -> Path:
    directory.mkdir()
    lines = [header if isinstance(header, str) else json.dumps(header)]
    lines += [r if isinstance(r, str) else json.dumps(r) for r in records]
    (directory / INDEX_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")
    count = len(records) if frames is None else frames
    (directory / FRAMES_FILE).write_bytes(bytes(W * H * count))
    return directory


GOOD = {
    "format": "iriskey-replay",
    "version": 1,
    "pixel_format": "Y8",
    "width": W,
    "height": H,
    "fps": 120.0,
}


def _rec(i: int, ts: int) -> dict:
    return {"index": i, "sensor_ts_ns": ts, "metadata": {}}


@pytest.mark.parametrize(
    "header",
    [
        "not json",
        "[1, 2]",
        {**GOOD, "format": "other"},
        {**GOOD, "version": 2},
        {**GOOD, "width": True},
        {**GOOD, "width": -4},
        {**GOOD, "height": 100_000},
        {**GOOD, "fps": 0},
        {**GOOD, "fps": "120"},
        {**GOOD, "source": 7},
        {**GOOD, "profile": ["x"]},
        {**GOOD, "pixel_format": "RGB888"},
        {k: v for k, v in GOOD.items() if k != "pixel_format"},
        '{"format": "iriskey-replay", "version": 1, "pixel_format": "Y8", "width": 32, '
        '"width": 32, "height": 16, "fps": 120.0}',
        '{"format": "iriskey-replay", "version": 1, "pixel_format": "Y8", "width": 32, '
        '"height": 16, "fps": NaN}',
        '{"format": "iriskey-replay", "version": 1, "pixel_format": "Y8", "width": 32, '
        '"height": 16, "fps": 1e999}',
    ],
)
def test_bad_header_is_rejected(tmp_path: Path, header: object) -> None:
    rec = _raw(tmp_path / "rec", header, [])
    with pytest.raises(ReplayFormatError):
        FileReplaySource(rec)


@pytest.mark.parametrize(
    "records",
    [
        [_rec(0, 10), _rec(0, 20)],  # index not increasing
        [_rec(0, 10), _rec(1, 10)],  # timestamp not increasing
        [{"index": 0, "sensor_ts_ns": 1}],  # metadata missing
        [{**_rec(0, 1), "pixels": "x"}],  # unknown key
        [{"index": "0", "sensor_ts_ns": 1, "metadata": {}}],
        [{"index": 0, "sensor_ts_ns": -1, "metadata": {}}],
        [{"index": 0, "sensor_ts_ns": 1, "metadata": []}],
        ['{"index": 0, "sensor_ts_ns": 1, "metadata": {"g": Infinity}}'],
        ['{"index": 0'],  # broken JSON
        [{"index": 2**63, "sensor_ts_ns": 1, "metadata": {}}],  # too big
        [{"index": 0, "sensor_ts_ns": 10**4000, "metadata": {}}],
        ['{"index": 0, "sensor_ts_ns": 1, "metadata": {"g": 1e999}}'],  # parses as inf
        [{**_rec(0, 1), "skipped": "Thing"}],
        [{**_rec(0, 1), "skipped": [1]}],
    ],
)
def test_bad_frame_record_is_rejected(tmp_path: Path, records: list[object]) -> None:
    rec = _raw(tmp_path / "rec", GOOD, records)
    with FileReplaySource(rec) as source, pytest.raises(ReplayFormatError):
        list(source)


def test_more_records_than_frames_is_rejected(tmp_path: Path) -> None:
    rec = _raw(tmp_path / "rec", GOOD, [_rec(0, 1), _rec(1, 2)], frames=1)
    with FileReplaySource(rec) as source:
        source.read()
        with pytest.raises(ReplayFormatError, match="ends before"):
            source.read()


def test_more_frames_than_records_is_rejected(tmp_path: Path) -> None:
    rec = _raw(tmp_path / "rec", GOOD, [_rec(0, 1)], frames=2)
    with FileReplaySource(rec) as source:
        source.read()
        with pytest.raises(ReplayFormatError, match="has 1 frames"):
            source.read()


def test_partial_frame_data_is_rejected(tmp_path: Path) -> None:
    rec = _raw(tmp_path / "rec", GOOD, [_rec(0, 1)])
    with (rec / FRAMES_FILE).open("ab") as f:
        f.write(b"\x00" * 5)
    with pytest.raises(ReplayFormatError, match="whole number"):
        FileReplaySource(rec).start()


def test_overlong_line_is_rejected(tmp_path: Path) -> None:
    big = {"index": 0, "sensor_ts_ns": 1, "metadata": {"x": "a" * 70_000}}
    rec = _raw(tmp_path / "rec", GOOD, [big])
    with FileReplaySource(rec) as source, pytest.raises(ReplayFormatError, match="too long"):
        source.read()


def test_missing_files_are_a_format_error(tmp_path: Path) -> None:
    (tmp_path / "rec").mkdir()
    with pytest.raises(ReplayFormatError, match="cannot open"):
        FileReplaySource(tmp_path / "rec")


@pytest.mark.skipif(not POSIX, reason="symlinks")
def test_symlinked_files_are_refused(tmp_path: Path) -> None:
    real = _record(tmp_path / "real", _synthetic(1))
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / INDEX_FILE).symlink_to(real / INDEX_FILE)
    (fake / FRAMES_FILE).symlink_to(real / FRAMES_FILE)
    with pytest.raises(ReplayFormatError):
        FileReplaySource(fake)


# --- realtime pacing ------------------------------------------------------------------


def _paced(directory: Path, gaps_ms: list[int]) -> Path:
    ts, frames = 1_000_000, []
    for i, gap in enumerate([0, *gaps_ms]):
        ts += gap * 1_000_000
        frames.append(_frame(i, ts))
    return _record(directory, frames)


def test_realtime_follows_recorded_gaps_and_speed(tmp_path: Path) -> None:
    rec = _paced(tmp_path / "rec", [100, 100, 200])  # 400 ms of recording
    t0 = time.monotonic()
    with FileReplaySource(rec, realtime=True, speed=2.0) as source:
        assert len(list(source)) == 4
    elapsed = time.monotonic() - t0
    assert 0.18 <= elapsed < 0.6  # 400 ms / 2


def test_realtime_timeout_keeps_the_frame(tmp_path: Path) -> None:
    rec = _paced(tmp_path / "rec", [300])
    with FileReplaySource(rec, realtime=True) as source:
        assert source.read().index == 0
        with pytest.raises(TimeoutError):
            source.read(timeout=0.01)
        assert source.read(timeout=1).index == 1  # not lost


def test_stop_interrupts_a_realtime_wait(tmp_path: Path) -> None:
    rec = _paced(tmp_path / "rec", [5_000])
    source = FileReplaySource(rec, realtime=True)
    source.start()
    source.read()
    errors: list[BaseException] = []

    def reader() -> None:
        try:
            source.read()
        except BaseException as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)

    thread = threading.Thread(target=reader)
    thread.start()
    time.sleep(0.05)
    source.stop()
    thread.join(5)
    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], SourceStoppedError)


@pytest.mark.parametrize("speed", [0, -1, True, 1e-12, 1e9])
def test_speed_is_validated(tmp_path: Path, speed: object) -> None:
    rec = _record(tmp_path / "rec", _synthetic(1))
    with pytest.raises(ValueError):
        FileReplaySource(rec, speed=speed)  # type: ignore[arg-type]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs")
def test_fifo_in_place_of_a_file_is_refused_without_hanging(tmp_path: Path) -> None:
    rec = tmp_path / "rec"
    rec.mkdir()
    os.mkfifo(rec / INDEX_FILE)
    (rec / FRAMES_FILE).write_bytes(b"")
    with pytest.raises(ReplayFormatError, match="not a regular file"):
        FileReplaySource(rec)


def test_untrusted_source_name_is_cleaned(tmp_path: Path) -> None:
    rec = _raw(tmp_path / "rec", {**GOOD, "source": "cam\nFAKE LOG LINE" + "x" * 500}, [])
    name = FileReplaySource(rec).info.name
    assert "\n" not in name and len(name) <= len("replay:") + 64


def test_realtime_timeout_waits_the_timeout_first(tmp_path: Path) -> None:
    rec = _paced(tmp_path / "rec", [2_000])
    with FileReplaySource(rec, realtime=True) as source:
        source.read()
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            source.read(timeout=0.2)
        assert time.monotonic() - t0 >= 0.18  # waited, so a retry loop does not spin


def test_writer_close_closes_both_files_even_if_one_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = ReplayWriter(tmp_path / "rec", width=W, height=H, fps=120.0)
    writer.open()
    writer.write(_frame(0, 1))
    streams = (writer._frames, writer._index)
    calls = {"n": 0}
    real_fsync = os.fsync

    def failing_fsync(fd: int) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError(28, "No space left on device")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", failing_fsync)
    with pytest.raises(OSError, match="No space"):
        writer.close()
    assert all(stream is not None and stream.closed for stream in streams)


def test_nested_metadata_survives_the_round_trip(tmp_path: Path) -> None:
    """ISSUE-022: Frame deep-freezes nested dicts; the writer must still store them."""
    meta = {"Module": {"pupil": {"x": 1.5, "y": [2, 3]}}, "Flat": 1}
    rec = _record(tmp_path / "rec", [_frame(0, 1, **meta)])
    with ReplayWriter(tmp_path / "rec2", width=W, height=H, fps=120.0) as writer:
        writer.write(_frame(0, 1, **meta))
        assert writer.skipped == 0
    with FileReplaySource(rec) as source:
        frame = source.read()
    assert frame.metadata["Module"]["pupil"]["y"] == (2, 3)
    assert "ReplaySkippedKeys" not in frame.metadata


class _FailingStream:
    def __init__(self) -> None:
        self.closed = False

    def write(self, data: bytes) -> int:
        return len(data)

    def flush(self) -> None:
        raise OSError(28, "No space left on device")

    def fileno(self) -> int:
        raise OSError(9, "bad file descriptor")

    def close(self) -> None:
        self.closed = True
        raise OSError(28, "No space left on device")


def test_writer_close_survives_a_failing_flush_and_close(tmp_path: Path) -> None:
    writer = ReplayWriter(tmp_path / "rec", width=W, height=H, fps=120.0)
    writer.open()
    real_frames = writer._frames
    failing = _FailingStream()
    writer._frames = failing  # type: ignore[assignment]
    index = writer._index
    try:
        with pytest.raises(OSError, match="No space"):
            writer.close()
        assert failing.closed
        assert index is not None and index.closed  # the other file was still closed
    finally:
        assert real_frames is not None
        real_frames.close()


def test_infinite_timeout_is_no_limit(tmp_path: Path) -> None:
    rec = _paced(tmp_path / "rec", [50])
    with FileReplaySource(rec, realtime=True) as source:
        source.read()
        assert source.read(timeout=float("inf")).index == 1


def test_negative_timeout_gives_up_at_once(tmp_path: Path) -> None:
    rec = _paced(tmp_path / "rec", [2_000])
    with FileReplaySource(rec, realtime=True) as source:
        source.read()
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            source.read(timeout=float("-inf"))
        assert time.monotonic() - t0 < 0.5
