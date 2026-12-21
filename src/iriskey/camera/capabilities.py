"""Optional camera capabilities beside the CameraSource frame port (A11, P1-T6).

``CameraSource`` stays the frame port (start/stop/read of Y frames). A source that can do
more also implements one of these ``Protocol``s. ``Picamera2Source`` implements both;
replay and synthetic sources implement neither.

**Only the CaptureManager calls them** (``camera.capture``): it is the single owner of
the source and runs every capability call on its capture thread, between two reads, so a
call never races ``read()``. Sinks ask the CaptureManager, never the source.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import BinaryIO, Protocol, runtime_checkable

from iriskey.camera.source import SourceError
from iriskey.core.frame import Frame

MIN_BITRATE = 100_000  # bit/s
MAX_BITRATE = 25_000_000  # bit/s; Pi 4 hardware H.264 level 4.2


class CapabilityError(SourceError):
    """The source lacks the capability, or it cannot be used now (e.g. a still while
    video is recording). The camera itself is fine."""


class CapabilityIOError(CapabilityError):
    """A capability's output file failed (e.g. disk full, writer fell behind). The camera
    itself is fine; the file may be incomplete."""


@dataclass(frozen=True)
class EncoderSettings:
    """Hardware H.264 settings.

    ``frame_skip``: encode every n-th frame (1 = all). Default 2: on the Pi 4 encoding
    every 1536x864 frame cut capture by ~13 fps; every 2nd frame cost nothing (D16).
    ``iperiod``: **encoded** frames between I-frames (with SPS/PPS headers), so with
    ``frame_skip`` 6 and ``iperiod`` 20 an I-frame comes every 120 sensor frames (measured
    on the Pi: 6 keyframes in 106 frames); None = encoder default.
    A live viewer that joins late can start decoding only at an I-frame (P1-T7).
    """

    bitrate: int = 8_000_000
    frame_skip: int = 2
    iperiod: int | None = None

    def __post_init__(self) -> None:
        checks: list[tuple[str, object, int, int]] = [
            ("bitrate", self.bitrate, MIN_BITRATE, MAX_BITRATE),
            ("frame_skip", self.frame_skip, 1, 30),
        ]
        if self.iperiod is not None:
            checks.append(("iperiod", self.iperiod, 1, 600))
        for name, value, low, high in checks:
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{name} must be an int in {low}..{high}, got {value!r}")


@runtime_checkable
class EncoderCapable(Protocol):
    """Hardware H.264 of the source's own stream into a caller-owned output stream.

    The caller (a sink) opens the output: a file inside the data root (recorder video,
    via ``core.background_file`` so the camera never waits for the SD card, ISSUE-023)
    or later a network stream (P1-T7 preview). The camera layer never chooses a path.
    The container is MPEG-TS: no index at the end, so a file cut by a crash still plays.
    Each start returns a handle; several encoders may run if the source allows it.
    """

    @property
    def encoders_running(self) -> int:
        """How many encoders run now."""
        ...

    def start_encoder(self, settings: EncoderSettings, output: BinaryIO) -> int:
        """Start encoding into ``output``; return a handle for stop_encoder(). Raises
        CapabilityError if no encoder is free or it fails to start (the camera is fine)."""
        ...

    def stop_encoder(self, handle: int) -> None:
        """Stop that encoder. Does **not** close ``output``: the caller closes it, off the
        capture thread (closing drains the queue to the card, ISSUE-024). No-op for an
        unknown handle or a closed camera (its close stopped every encoder)."""
        ...


@runtime_checkable
class StillCapable(Protocol):
    """A full-resolution still: switch mode, capture one frame, switch back."""

    def capture_still(self, timeout: float) -> Frame:
        """The still's Y plane, sensor timestamp and metadata. ``index`` counts stills
        from 0 (it is not part of the video frame sequence). Video frames pause during
        the switch (~0.7-1 s on the Pi). Raises CapabilityError while encoding,
        SourceFailedError if the camera fails (the process should then exit, A12)."""
        ...


@runtime_checkable
class ControlCapable(Protocol):
    """Change ``ExposureTime``, ``AnalogueGain``, ``LensPosition`` or ``AeEnable`` (a
    bool, A20) while capturing (P2-T2). Names and ranges:
    ``camera.controls.validate_controls``; with AE on, manual exposure/gain must come
    with ``AeEnable=False``. The change shows in
    a later frame (``camera.controls.CONTROL_DELAY_FRAMES``); read the applied value from
    the frame's metadata (ISSUE-006)."""

    def set_controls(self, controls: Mapping[str, float | bool]) -> None:
        """Raises ValueError for a control that is not allowed or out of range,
        CapabilityError if the camera refused it (the camera itself is fine)."""
        ...
