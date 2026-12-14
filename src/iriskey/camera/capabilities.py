"""Optional camera capabilities beside the CameraSource frame port (A11, P1-T6).

``CameraSource`` stays the frame port (start/stop/read of Y frames). A source that can do
more also implements one of these ``Protocol``s. ``Picamera2Source`` implements both;
replay and synthetic sources implement neither.

**Only the CaptureManager calls them** (``camera.capture``): it is the single owner of
the source and runs every capability call on its capture thread, between two reads, so a
call never races ``read()``. Sinks ask the CaptureManager, never the source.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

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
    """

    bitrate: int = 8_000_000
    frame_skip: int = 2

    def __post_init__(self) -> None:
        for name, value, low, high in (
            ("bitrate", self.bitrate, MIN_BITRATE, MAX_BITRATE),
            ("frame_skip", self.frame_skip, 1, 30),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise ValueError(f"{name} must be an int in {low}..{high}, got {value!r}")


@runtime_checkable
class EncoderCapable(Protocol):
    """Hardware H.264 video of the source's own stream, written as MPEG-TS.

    MPEG-TS needs no index at the end, so a file cut by a crash or power loss still
    plays. The file is written by a background thread (``core.background_file``): the
    camera never waits for the SD card (ISSUE-023)."""

    @property
    def encoder_running(self) -> bool:
        """True between start_encoder() and stop_encoder()."""
        ...

    def start_encoder(self, path: Path, settings: EncoderSettings) -> None:
        """Create ``path`` (new file, 0600, never overwritten) and start encoding into it.
        The caller checks that ``path`` is inside the data root. Raises CapabilityError if
        already encoding, SourceFailedError if the encoder fails."""
        ...

    def stop_encoder(self) -> None:
        """Stop encoding, drain and close the file. No-op if not encoding. Raises
        CapabilityIOError if the file could not be written completely."""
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
