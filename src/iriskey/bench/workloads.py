"""G1 workloads (Sprint 4, P3-T1): what runs on every frame in the Python benchmark.

- ``w1``: capture only (nothing per frame).
- ``w2``: W1 + crop of a fixed central ROI + CLAHE + Gaussian blur.
- ``w3``: W2 + dark-pupil segmentation + ellipse fit (a **baseline** detector to measure
  cost; the real ``PupilDetector`` with accuracy targets is Sprint 6, P5-T2).

``WorkloadTap`` runs a workload as the CaptureManager's ``on_frame`` hook, on the capture
thread, right after the ``TimingCollector``: a workload slower than the frame period
shows up as sensor-frame drops, as it would in a single-thread pipeline. It stores
numbers only (processing time, SensorTimestamp → end of processing, pupil found) in
preallocated arrays; never pixels or pupil positions (A15).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from iriskey.bench.collector import TimingCollector
from iriskey.bench.metrics import latency_stats
from iriskey.core.frame import Frame

ROI_SIZE = (640, 480)  # width, height: an eye (iris ~166 px at 12.5 cm) with head room
CLAHE_CLIP = 2.0
CLAHE_TILES = (8, 8)
BLUR = (5, 5)
MIN_CONTRAST = 20  # grey levels between the darkest pixels and the median
MIN_PUPIL_AREA = 50  # px
MAX_PUPIL_FRACTION = 0.25  # of the ROI area
MIN_CIRCULARITY = 0.6
DARK_PIXELS = 50  # the darkest level is the first with at least this many pixels
THRESHOLD_AT = 0.33  # between the darkest level and the median


@dataclass(frozen=True)
class Pupil:
    """Pupil ellipse in frame coordinates (px)."""

    cx: float
    cy: float
    major: float
    minor: float
    angle: float

    @property
    def diameter(self) -> float:
        return (self.major + self.minor) / 2


class Preprocess:
    """W2: central ROI, CLAHE, blur. ``offset`` is the ROI's top-left in the frame."""

    def __init__(self, roi: tuple[int, int] = ROI_SIZE) -> None:
        self.roi = roi
        self.offset = (0, 0)
        self._clahe = cv2.createCLAHE(clipLimit=CLAHE_CLIP, tileGridSize=CLAHE_TILES)

    def __call__(self, pixels: np.ndarray) -> np.ndarray:
        h, w = pixels.shape
        rw, rh = self.roi
        if w < rw or h < rh:
            raise ValueError(f"frame {w}x{h} is smaller than the ROI {rw}x{rh}")
        x0, y0 = (w - rw) // 2, (h - rh) // 2
        self.offset = (x0, y0)
        roi = pixels[y0 : y0 + rh, x0 : x0 + rw]
        return cv2.GaussianBlur(self._clahe.apply(roi), BLUR, 0)


def find_pupil(roi: np.ndarray, offset: tuple[int, int] = (0, 0)) -> Pupil | None:
    """Darkest compact blob → ellipse. ``None`` when there is no dark, round blob."""
    hist = cv2.calcHist([roi], [0], None, [256], [0, 256]).ravel()
    cum = np.cumsum(hist)
    darkest = int(np.searchsorted(cum, DARK_PIXELS))
    median = int(np.searchsorted(cum, cum[-1] / 2))
    if median - darkest < MIN_CONTRAST:
        return None
    level = darkest + THRESHOLD_AT * (median - darkest)
    _, mask = cv2.threshold(roi, level, 255, cv2.THRESH_BINARY_INV)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    max_area = MAX_PUPIL_FRACTION * roi.size
    best, best_area = None, 0.0
    for c in contours:
        area = cv2.contourArea(c)
        if not MIN_PUPIL_AREA <= area <= max_area or len(c) < 5 or area <= best_area:
            continue
        perimeter = cv2.arcLength(c, True)
        if perimeter and 4 * np.pi * area / perimeter**2 >= MIN_CIRCULARITY:
            best, best_area = c, area
    if best is None:
        return None
    (cx, cy), (a, b), angle = cv2.fitEllipse(best)
    # Contour points are the centres of the edge pixels: the true edge is half a pixel out.
    return Pupil(cx + offset[0], cy + offset[1], max(a, b) + 1.0, min(a, b) + 1.0, float(angle))


class PupilWorkload:
    """W3: W2 then ``find_pupil`` on the ROI."""

    def __init__(self) -> None:
        self.pre = Preprocess()

    def __call__(self, pixels: np.ndarray) -> Pupil | None:
        roi = self.pre(pixels)
        return find_pupil(roi, self.pre.offset)


def _nothing(_: np.ndarray) -> None:
    return None


def make_workload(name: str) -> Callable[[np.ndarray], Any]:
    if name == "w1":
        return _nothing
    if name == "w2":
        return Preprocess()
    if name == "w3":
        return PupilWorkload()
    raise ValueError(f"unknown workload {name!r} (w1, w2, w3)")


class WorkloadTap:
    """``on_frame`` hook: the collector first, then the workload on the frames it counted."""

    def __init__(
        self,
        collector: TimingCollector,
        workload: Callable[[np.ndarray], Any],
        *,
        capacity: int,
        clock: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self._collector = collector
        self._workload = workload
        self._clock = clock
        self._proc = np.zeros(capacity, dtype=np.int64)
        self._end = np.zeros(capacity, dtype=np.int64)
        self._found = np.zeros(capacity, dtype=bool)
        self._count = 0
        self.overflow = 0
        self.errors = 0

    def __call__(self, frame: Frame) -> None:
        before = self._collector.count
        self._collector(frame)
        if self._collector.count == before:
            return  # not armed, warm-up or collector full: not measured
        t0 = self._clock()
        result = None
        try:
            result = self._workload(frame.pixels)
        except Exception:  # noqa: BLE001 - counted; the capture thread must go on
            self.errors += 1
        t1 = self._clock()
        i = self._count
        if i >= len(self._proc):
            self.overflow += 1
            return
        self._proc[i] = t1 - t0
        self._end[i] = t1 - frame.sensor_ts_ns
        self._found[i] = isinstance(result, Pupil)
        self._count = i + 1

    def summary(self) -> dict[str, Any]:
        n = self._count
        out: dict[str, Any] = {
            "frames": n,
            "errors": self.errors,
            "overflow": self.overflow,
            "processing_ms": None,
            "end_latency_ms": None,
            "pupil_found_pct": None,
        }
        if n:
            out["processing_ms"] = vars(latency_stats(self._proc[:n].tolist()))
            out["end_latency_ms"] = vars(latency_stats(self._end[:n].tolist()))
            out["pupil_found_pct"] = round(100.0 * float(self._found[:n].mean()), 2)
        return out
