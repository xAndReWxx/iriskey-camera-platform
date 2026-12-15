"""Control latency (P2-T2): how many sensor frames until a control change shows.

Two views of the same step, both counted in **sensor frames** after the last frame read
before the change (1 = the very next frame), from ``SensorTimestamp`` (drops counted):
- **metadata**: the first frame whose metadata reports the new value (what libcamera
  says it applied; with no sensor-delay data for imx708_noir this may be wrong,
  ISSUE-006);
- **image**: the first frame whose picture moved past the midpoint between the level
  before and after the step (brightness for ExposureTime/AnalogueGain, a sharpness
  measure for LensPosition). Not measurable when the change is too small (e.g. a dark
  or flat target): reported as None.

``ControlCollector`` keeps per frame only numbers (two image statistics, no pixels) in
fixed-size arrays.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from iriskey.core.frame import Frame

KEYS = ("ExposureTime", "AnalogueGain", "LensPosition")
# Metadata readback tolerance per control: (relative, absolute).
TOLERANCE = {"ExposureTime": (0.02, 50.0), "AnalogueGain": (0.05, 0.0), "LensPosition": (0.0, 0.25)}
MIN_IMAGE_CHANGE = {"mean": 3.0, "sharp": 0.2}  # smaller level changes are not measurable
LEVEL_FRAMES = 3  # frames averaged (median) for the level before and after a step
SUBSAMPLE = 4  # brightness: every 4th row and column, cheap on the capture thread
BIN = 4  # sharpness: 4x4 block means average out sensor noise (sigma / 4), keep edges


def frame_levels(pixels: np.ndarray) -> tuple[float, float]:
    """(mean brightness, sharpness) of a Y plane. Sharpness: in the central half of the
    picture, mean absolute difference between neighbouring 4x4 block means (horizontal +
    vertical). Pixel-to-pixel differences are mostly sensor noise at high gain and hardly
    change with focus (ISSUE-041)."""
    mean = float(pixels[::SUBSAMPLE, ::SUBSAMPLE].mean())
    h, w = pixels.shape
    roi = pixels[h // 4 : h - h // 4, w // 4 : w - w // 4]
    bh, bw = roi.shape[0] // BIN, roi.shape[1] // BIN
    if bh < 2 or bw < 2:
        return mean, 0.0
    blocks = roi[: bh * BIN, : bw * BIN].reshape(bh, BIN, bw, BIN).mean(axis=(1, 3))
    sharp = float(np.abs(np.diff(blocks, axis=1)).mean() + np.abs(np.diff(blocks, axis=0)).mean())
    return mean, sharp


class ControlCollector:
    """``on_frame`` hook: per frame index, timestamp, the three controls and two levels."""

    def __init__(self, capacity: int) -> None:
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 2:
            raise ValueError("capacity must be an int >= 2")
        self._cols = {
            "index": np.zeros(capacity, dtype=np.int64),
            "ts": np.zeros(capacity, dtype=np.int64),
            **{key: np.full(capacity, np.nan) for key in KEYS},
            "mean": np.zeros(capacity),
            "sharp": np.zeros(capacity),
        }
        self._count = 0
        self.overflow = 0

    def __call__(self, frame: Frame) -> None:
        i = self._count
        if i >= len(self._cols["index"]):
            self.overflow += 1
            return
        c = self._cols
        c["index"][i] = frame.index
        c["ts"][i] = frame.sensor_ts_ns
        for key in KEYS:
            value = frame.metadata.get(key)
            if value is not None:
                c[key][i] = float(value)
        c["mean"][i], c["sharp"][i] = frame_levels(frame.pixels)
        self._count = i + 1

    def records(self) -> dict[str, np.ndarray]:
        """Copies of the filled columns; read after the capture thread stopped."""
        return {name: col[: self._count].copy() for name, col in self._cols.items()}


@dataclass(frozen=True)
class StepResult:
    key: str
    value: float
    metadata_frames: int | None
    image_frames: int | None
    image_change: float | None  # level after - level before (None: no image view)


def _frames(ts: int, after_ts: int, period_ns: float) -> int:
    return int(np.floor((ts - after_ts) / period_ns + 0.5))


def analyse_step(
    rec: dict[str, np.ndarray],
    *,
    after_index: int,
    after_ts: int,
    key: str,
    value: float,
    end_index: int,
    period_ns: float,
    image: str | None,
) -> StepResult:
    """One step: the change to ``key = value`` was made after frame ``after_index``; the
    next step (or the end) comes after ``end_index``. ``image``: "mean", "sharp" or None."""
    index = rec["index"]
    window = (index > after_index) & (index <= end_index)
    ts_w = rec["ts"][window]
    rel, absolute = TOLERANCE[key]
    tol = max(rel * abs(value), absolute)
    meta = rec[key][window]
    hits = np.flatnonzero(np.abs(meta - value) <= tol)
    metadata_frames = _frames(int(ts_w[hits[0]]), after_ts, period_ns) if hits.size else None

    image_frames = None
    change = None
    if image is not None:
        before = rec[image][index <= after_index][-LEVEL_FRAMES:]
        after_vals = rec[image][window]
        if before.size and after_vals.size >= LEVEL_FRAMES:
            level0 = float(np.median(before))
            level1 = float(np.median(after_vals[-LEVEL_FRAMES:]))
            change = level1 - level0
            if abs(change) >= MIN_IMAGE_CHANGE[image]:
                mid = (level0 + level1) / 2
                past = (after_vals - mid) * np.sign(change) > 0
                hit = np.flatnonzero(past)
                if hit.size:
                    image_frames = _frames(int(ts_w[hit[0]]), after_ts, period_ns)
    return StepResult(key, value, metadata_frames, image_frames, change)


def summarise_delays(delays: Sequence[int | None]) -> dict[str, object]:
    """Distribution of per-step delays (frames); None = not seen / not measurable."""
    seen = [d for d in delays if d is not None]
    out: dict[str, object] = {"steps": len(delays), "measured": len(seen)}
    if seen:
        values, counts = np.unique(np.asarray(seen), return_counts=True)
        out.update(
            min=int(min(seen)),
            max=int(max(seen)),
            p50=float(np.percentile(seen, 50)),
            counts={str(int(v)): int(n) for v, n in zip(values, counts, strict=True)},
        )
    return out
