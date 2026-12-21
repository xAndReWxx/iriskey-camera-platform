"""P5-T3: ``PupilTracker``: the pupil frame by frame, in px and mm, with flags.

- Search window: after a found pupil the next search is a window around it (faster,
  and not distracted by other dark spots). A miss falls back to
  the whole frame; during a short miss run (a blink) only every
  ``full_search_every``-th missed frame searches the whole frame, so a blink costs
  little time (Sprint 7 follow-up: on the real eye a missed frame took ~35-60 ms on
  the Pi when every miss searched everything). Once ``lost``, every frame is a full
  search.
- Flags per frame: ``occluded`` (found, but fewer than ``occluded_below`` of the edge
  rays were usable: a lid, lashes or glints over the edge), ``blink`` (not found for
  at most ``max_blink_ms`` after a found pupil), ``lost`` (not found for longer, or not
  found yet).
- Blinks: a miss run that ends with the pupil found again within ``max_blink_ms`` is
  one ``Blink``; its duration comes from ``SensorTimestamp`` (first missing frame →
  first frame found again). ``take_blinks()`` hands them out once.

``SensorTimestamp`` must increase from frame to frame (as from the camera and a
recording); a stalled timestamp would keep a miss run "short" (a blink) for ever.

Numbers only: positions and sizes, never pixels.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from iriskey.modules.eye.calibration import Scale
from iriskey.modules.eye.detector import PupilDetector, PupilResult


@dataclass(frozen=True)
class TrackResult:
    frame_index: int
    sensor_ts_ns: int
    found: bool
    cx: float | None
    cy: float | None
    diameter_px: float | None
    diameter_mm: float | None
    coverage: float | None
    edge_blur_px: float | None
    flags: frozenset[str]


@dataclass(frozen=True)
class Blink:
    start_index: int
    end_index: int  # first frame with the pupil again
    duration_ms: float


class PupilTracker:
    def __init__(
        self,
        detector: PupilDetector,
        scale: Scale,
        *,
        fps: float,
        max_blink_ms: float = 500.0,
        occluded_below: float = 0.85,
        full_search_every: int = 2,
        window_candidates: int = 3,
    ) -> None:
        if fps <= 0 or max_blink_ms <= 0:
            raise ValueError("fps and max_blink_ms must be > 0")
        for name, value in (
            ("full_search_every", full_search_every),
            ("window_candidates", window_candidates),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be an int >= 1")
        self.full_search_every = full_search_every
        self.window_candidates = window_candidates
        self._misses = 0  # frames in the current miss run
        self.detector = detector
        self.scale = scale
        self.fps = fps
        self.max_blink_ns = int(max_blink_ms * 1e6)
        self.occluded_below = occluded_below
        self._last: tuple[float, float, float] | None = None  # cx, cy, diameter
        self._miss_start: tuple[int, int] | None = None  # (index, ts) of the first miss
        self._blinks: list[Blink] = []
        self.last_pupil: PupilResult | None = None  # of the last update() (for quality)
        self.window_hits = 0
        self.full_searches = 0

    def _window(self) -> tuple[int, int, int, int] | None:
        if self._last is None:
            return None
        cx, cy, d = self._last
        half = 1.5 * d + 40
        return int(cx - half), int(cy - half), int(cx + half) + 1, int(cy + half) + 1

    def update(self, index: int, sensor_ts_ns: int, y: np.ndarray) -> TrackResult:
        pupil = None
        window = self._window()
        if window is not None and self._last is not None:
            cx, cy, d = self._last
            pupil = self.detector.detect(
                y, region=window, hint=(cx, cy, d / 2), max_candidates=self.window_candidates
            )
            if pupil is not None:
                self.window_hits += 1
        if pupil is None and (window is None or self._misses % self.full_search_every == 0):
            self.full_searches += 1
            pupil = self.detector.detect(y)
        self.last_pupil = pupil
        if pupil is None:
            self._misses += 1
            return self._missed(index, sensor_ts_ns)
        self._misses = 0
        if self._miss_start is not None:
            start_index, start_ts = self._miss_start
            if self._last is not None and sensor_ts_ns - start_ts <= self.max_blink_ns:
                duration = (sensor_ts_ns - start_ts) / 1e6
                self._blinks.append(Blink(start_index, index, round(duration, 1)))
            self._miss_start = None
        self._last = (pupil.cx, pupil.cy, pupil.diameter)
        flags = frozenset({"occluded"}) if pupil.coverage < self.occluded_below else frozenset()
        return TrackResult(
            frame_index=index,
            sensor_ts_ns=sensor_ts_ns,
            found=True,
            cx=pupil.cx,
            cy=pupil.cy,
            diameter_px=pupil.diameter,
            diameter_mm=pupil.diameter / self.scale.px_per_mm,
            coverage=pupil.coverage,
            edge_blur_px=pupil.edge_blur_px,
            flags=flags,
        )

    def _missed(self, index: int, ts: int) -> TrackResult:
        if self._miss_start is None:
            self._miss_start = (index, ts)
        start_ts = self._miss_start[1]
        short = self._last is not None and ts - start_ts <= self.max_blink_ns
        if not short:
            self._last = None  # lost: forget the window, one full search per frame
        flag = "blink" if short else "lost"
        return TrackResult(index, ts, False, None, None, None, None, None, None, frozenset({flag}))

    def take_blinks(self) -> list[Blink]:
        out, self._blinks = self._blinks, []
        return out
