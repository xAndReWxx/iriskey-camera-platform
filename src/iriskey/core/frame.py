"""Frame: one immutable camera frame (Y plane + sensor timestamp + metadata)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

import numpy as np

GAP_FACTOR = 1.5  # an interval over 1.5 frame periods counts as a sensor gap (ISSUE-015)


def _freeze(value: Any) -> Any:
    """Deep read-only copy: lists/tuples -> tuples (namedtuples keep their type),
    dicts -> read-only mappings, numpy arrays -> read-only copies."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, tuple) and hasattr(value, "_fields"):
        return type(value)(*(_freeze(item) for item in value))
    if isinstance(value, list | tuple):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, np.ndarray):
        frozen = value.copy()
        frozen.setflags(write=False)
        return frozen
    if isinstance(value, set | frozenset):
        return frozenset(_freeze(item) for item in value)
    return value


def _is_int(value: object) -> bool:
    return isinstance(value, int | np.integer) and not isinstance(value, bool)


@dataclass(frozen=True, eq=False)
class Frame:
    """One camera frame.

    Attributes:
        index: delivery sequence number of this source, starting at 0. Dropped sensor
            frames do not use an index; detect drops from ``sensor_ts_ns`` gaps.
        sensor_ts_ns: sensor timestamp in nanoseconds (Picamera2 ``SensorTimestamp``);
            use it, not wall-clock time, for timing, drops and latency.
        pixels: luminance (Y) plane, 2-D ``uint8``, shape ``(height, width)``. Stored as
            a read-only array the caller cannot change afterwards.
        metadata: read-only per-frame metadata (applied controls etc.), deep-frozen:
            lists become tuples and nested dicts read-only mappings (as Picamera2 gives
            tuples, live and replayed metadata compare equal).

    Frames hold biometric image data: never log them or put ``pixels`` in events.
    """

    index: int
    sensor_ts_ns: int
    pixels: np.ndarray = field(repr=False)
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _is_int(self.index) or self.index < 0:
            raise ValueError(f"index must be an int >= 0, got {self.index!r}")
        if not _is_int(self.sensor_ts_ns) or self.sensor_ts_ns < 0:
            raise ValueError(f"sensor_ts_ns must be an int >= 0, got {self.sensor_ts_ns!r}")
        pixels = self.pixels
        if not isinstance(pixels, np.ndarray):
            raise ValueError("pixels must be a numpy array")
        if pixels.dtype != np.uint8:
            raise ValueError(f"pixels must be uint8, got {pixels.dtype}")
        if pixels.ndim != 2:
            raise ValueError(f"pixels must be a 2-D Y plane, got shape {pixels.shape}")
        if pixels.size == 0:
            raise ValueError("pixels must not be empty")
        if not isinstance(self.metadata, Mapping):
            raise ValueError("metadata must be a mapping")

        # Keep a read-only *view* of a read-only base: numpy refuses to make such a
        # view writeable again. Copy unless the caller hands over an owned, read-only
        # array (zero-copy handover for adapters; the caller must not re-enable
        # writing on its own reference afterwards).
        base = pixels if (pixels.flags.owndata and not pixels.flags.writeable) else pixels.copy()
        base.setflags(write=False)
        pixels = base.view()
        object.__setattr__(self, "index", int(self.index))
        object.__setattr__(self, "sensor_ts_ns", int(self.sensor_ts_ns))
        object.__setattr__(self, "pixels", pixels)
        # Deep-frozen: every subscriber of the FrameBus shares this object (ISSUE-021).
        object.__setattr__(self, "metadata", _freeze(self.metadata))

    @property
    def height(self) -> int:
        return int(self.pixels.shape[0])

    @property
    def width(self) -> int:
        return int(self.pixels.shape[1])
