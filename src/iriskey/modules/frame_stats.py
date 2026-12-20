"""``frame_stats``: a small reference module (P4-T1).

Every ``every_n`` frames it emits the mean and the spread of the Y plane, rounded:
numbers that describe exposure, never the image (rule 6). Useful to check the module
path end to end and to watch the lighting.
"""

from __future__ import annotations

from collections.abc import Iterator

from iriskey.core.frame import Frame
from iriskey.core.module import ModuleEvent, ModuleManifest, Setting, VisionModule


class FrameStats(VisionModule):
    manifest = ModuleManifest(
        name="frame_stats",
        version="1.0",
        emits={"frame_stats": frozenset({"frame_index", "mean", "std", "frames"})},
        budget_ms=4.0,
    )
    SETTINGS = {"every_n": Setting(60, 1, 100_000)}

    def __init__(self, settings: object = None) -> None:
        super().__init__(settings)  # type: ignore[arg-type]
        self._seen = 0

    def process(self, frame: Frame) -> Iterator[ModuleEvent]:
        self._seen += 1
        if (self._seen - 1) % int(self.settings["every_n"]):
            return  # emit on the 1st, (n+1)th, ... frame
        y = frame.pixels[::4, ::4]  # a sample is enough for a level
        yield ModuleEvent(
            "frame_stats",
            {
                "frame_index": frame.index,
                "mean": round(float(y.mean()), 1),
                "std": round(float(y.std()), 1),
                "frames": self._seen,
            },
        )
