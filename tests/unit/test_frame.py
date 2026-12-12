"""Unit tests for iriskey.core.frame.Frame (P1-T1). Evidence type: synthetic."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from iriskey.core.frame import Frame


def _pixels(h: int = 4, w: int = 6) -> np.ndarray:
    return np.arange(h * w, dtype=np.uint8).reshape(h, w)


def test_frame_exposes_fields_and_size() -> None:
    frame = Frame(index=3, sensor_ts_ns=1_000, pixels=_pixels(), metadata={"ExposureTime": 500})
    assert frame.index == 3
    assert frame.sensor_ts_ns == 1_000
    assert (frame.width, frame.height) == (6, 4)
    assert frame.metadata["ExposureTime"] == 500


def test_fields_cannot_be_reassigned() -> None:
    frame = Frame(index=0, sensor_ts_ns=0, pixels=_pixels())
    with pytest.raises(dataclasses.FrozenInstanceError):
        frame.index = 1  # type: ignore[misc]


def test_pixels_are_read_only() -> None:
    frame = Frame(index=0, sensor_ts_ns=0, pixels=_pixels())
    with pytest.raises(ValueError, match="read-only"):
        frame.pixels[0, 0] = 255


def test_pixels_cannot_be_made_writeable_again() -> None:
    # ISSUE-014: immutability must not be only a convention.
    frame = Frame(index=0, sensor_ts_ns=0, pixels=_pixels())
    with pytest.raises(ValueError):
        frame.pixels.setflags(write=True)


def test_owned_read_only_array_is_used_without_copy() -> None:
    # Zero-copy handover for adapters: an owned, read-only array is not copied.
    handed_over = _pixels().copy()
    handed_over.setflags(write=False)
    frame = Frame(index=0, sensor_ts_ns=0, pixels=handed_over)
    assert np.shares_memory(frame.pixels, handed_over)


def test_caller_array_cannot_change_the_frame() -> None:
    source = _pixels()
    frame = Frame(index=0, sensor_ts_ns=0, pixels=source)
    source[0, 0] = 200
    assert frame.pixels[0, 0] == 0


def test_metadata_is_read_only_and_copied() -> None:
    meta = {"a": 1}
    frame = Frame(index=0, sensor_ts_ns=0, pixels=_pixels(), metadata=meta)
    meta["a"] = 2
    assert frame.metadata["a"] == 1
    with pytest.raises(TypeError):
        frame.metadata["b"] = 3  # type: ignore[index]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"index": -1}, "index"),
        ({"index": 1.0}, "index"),
        ({"index": True}, "index"),
        ({"sensor_ts_ns": -5}, "sensor_ts_ns"),
        ({"sensor_ts_ns": 1.5}, "sensor_ts_ns"),
        ({"pixels": [[1, 2], [3, 4]]}, "numpy"),
        ({"pixels": np.zeros((4, 6), dtype=np.uint16)}, "uint8"),
        ({"pixels": np.zeros((4, 6, 3), dtype=np.uint8)}, "2-D"),
        ({"pixels": np.zeros((0, 6), dtype=np.uint8)}, "empty"),
        ({"metadata": [("a", 1)]}, "metadata"),
    ],
)
def test_invalid_input_is_rejected(kwargs: dict, message: str) -> None:
    args = {"index": 0, "sensor_ts_ns": 0, "pixels": _pixels(), "metadata": {}}
    args.update(kwargs)
    with pytest.raises(ValueError, match=message):
        Frame(**args)
