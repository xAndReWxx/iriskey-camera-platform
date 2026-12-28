"""``eye``: the Sprint 6 pipeline module: pupil detector → tracker → iris quality.

One module, one thread, one budget (A16): the stages are plain classes in this package
(``detector``, ``tracker``, ``calibration``, ``quality``), not separate modules.

Events (rate-limited; per-frame positions never leave as events, A16):

- ``pupil_found`` (the first pupil, or again after ``pupil_lost``) and ``pupil_lost``
  (not found for longer than ``max_blink_ms``);
- ``blink``: a short loss that ended, with its duration (from ``SensorTimestamp``);
- ``iris_quality_passed`` / ``iris_quality_failed`` when the result or its reasons
  change (quality runs every ``quality_every`` frames with a pupil);
- ``pupil_summary`` every ``summary_every`` frames: found %, diameter in mm (median,
  min, max; occluded frames left out), occluded %, blinks, quality pass %, and
  ``scale``: ``calculated`` (from the distance, D19) or ``configured`` (a measured
  px/mm). Blink durations run from the first missed to the first found frame (so they
  can be up to one frame long).

Evidence so far: synthetic eyes only (an upper bound). Real eyes: Sprint 7 (consent,
visible light, encryption first).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping

import numpy as np

from iriskey.core.frame import Frame
from iriskey.core.module import (
    ModuleContext,
    ModuleError,
    ModuleEvent,
    ModuleManifest,
    Setting,
    VisionModule,
    check_settings,
)
from iriskey.modules.eye.calibration import Scale, scale_for
from iriskey.modules.eye.detector import MIN_CONTRAST, MIN_RELATIVE_CONTRAST, PupilDetector
from iriskey.modules.eye.quality import IrisQuality
from iriskey.modules.eye.tracker import PupilTracker

QUALITY_FIELDS = frozenset({"frame_index", "iris_px", "edge_blur_px", "occlusion"})
ROI_KEYS = ("roi_x0", "roi_y0", "roi_x1", "roi_y1")


MIN_ROI_PX = 24  # 2 x the detector's smallest pupil (12 px)


def roi_from(settings: Mapping[str, object]) -> tuple[int, int, int, int] | None:
    """The eye region: all four 0 = whole frame (None); otherwise a full box at least
    ``MIN_ROI_PX`` wide and high. A half-set box is refused (ModuleError)."""
    x0, y0, x1, y1 = (int(settings[k]) for k in ROI_KEYS)  # type: ignore[call-overload]
    if (x0, y0, x1, y1) == (0, 0, 0, 0):
        return None
    if x1 - x0 < MIN_ROI_PX or y1 - y0 < MIN_ROI_PX:
        raise ModuleError(
            f"eye ROI must be all 0 (whole frame) or a box at least {MIN_ROI_PX} px "
            f"wide and high (x1 > x0, y1 > y0); got {(x0, y0, x1, y1)}"
        )
    return x0, y0, x1, y1


def make_detector(settings: Mapping[str, object], *, turned: bool = False) -> PupilDetector:
    """The detector for these ``eye`` settings, checked like the module's own (also
    used by ``scripts/eye_analysis.py`` and ``eye_diagnose.py``, so replays use the
    same detector as the module). Missing keys get the defaults. ``turned``: for the moment in
    which the eye may look to the side (see ``PupilDetector``)."""
    full = check_settings(EyePipeline.SETTINGS, dict(settings))
    return PupilDetector(
        min_contrast=float(full["min_contrast"]),
        min_relative_contrast=float(full["min_relative_contrast"]),
        roi=roi_from(full),
        turned=turned,
    )


def make_tracker(
    detector: PupilDetector, scale: Scale, fps: float, max_blink_ms: float
) -> PupilTracker:
    """The tracker as the module builds it (one place for its parameters, A21)."""
    return PupilTracker(detector, scale, fps=fps, max_blink_ms=max_blink_ms)


class EyePipeline(VisionModule):
    manifest = ModuleManifest(
        name="eye",
        version="0.3",  # Sprint 14: a pupil needs an iris around it (A37)
        emits={
            "pupil_found": frozenset({"frame_index", "diameter_mm"}),
            "pupil_lost": frozenset({"frame_index"}),
            "blink": frozenset({"frame_index", "duration_ms"}),
            "pupil_summary": frozenset(
                {
                    "frame_index",
                    "frames",
                    "found_pct",
                    "diameter_mm_median",
                    "diameter_mm_min",
                    "diameter_mm_max",
                    "occluded_pct",
                    "blinks",
                    "quality_pass_pct",
                    "scale",
                }
            ),
            "iris_quality_passed": QUALITY_FIELDS,
            "iris_quality_failed": QUALITY_FIELDS | {"reasons"},
        },
        budget_ms=8.0,  # D20
    )
    SETTINGS = {
        "distance_mm": Setting(125.0, 50.0, 400.0),  # rig distance (P2-T3)
        "px_per_mm": Setting(0.0, 0.0, 200.0),  # 0 = calculate from distance
        "summary_every": Setting(60, 1, 100_000),
        "quality_every": Setting(6, 1, 1000),
        "max_blink_ms": Setting(500.0, 50.0, 2000.0),
        # Detector (Sprint 7 follow-up, ISSUE-053): contrast against the local surround,
        # and an optional eye region in frame pixels (all 0 = whole frame).
        "min_contrast": Setting(MIN_CONTRAST, 1.0, 128.0),
        "min_relative_contrast": Setting(MIN_RELATIVE_CONTRAST, 0.0, 0.95),
        "roi_x0": Setting(0, 0, 4608),
        "roi_y0": Setting(0, 0, 2592),
        "roi_x1": Setting(0, 0, 4608),
        "roi_y1": Setting(0, 0, 2592),
    }

    def __init__(self, settings: object = None) -> None:
        super().__init__(settings)  # type: ignore[arg-type]
        self._roi = roi_from(self.settings)  # refused at config load, not at open()
        self._tracker: PupilTracker | None = None
        self._quality = IrisQuality()
        self._state = "searching"  # searching | tracking | lost
        self._last_quality: tuple[bool, tuple[str, ...]] | None = None
        self._reset_window()

    def open(self, ctx: ModuleContext) -> None:
        if self._roi is not None and (self._roi[2] > ctx.width or self._roi[3] > ctx.height):
            raise ModuleError(
                f"eye ROI {self._roi} does not fit the {ctx.width}x{ctx.height} frame"
            )
        self._setup(ctx.width, ctx.fps, ctx.calibration.get("px_per_mm", 0.0))

    def _setup(self, width: int, fps: float, calibrated: float) -> None:
        configured = float(self.settings["px_per_mm"]) or float(calibrated)
        scale = scale_for(width, float(self.settings["distance_mm"]), configured)
        self._tracker = make_tracker(
            make_detector(self.settings), scale, fps, float(self.settings["max_blink_ms"])
        )

    def _reset_window(self) -> None:
        self._n = 0
        self._found = 0
        self._occluded = 0
        self._diam: list[float] = []
        self._blinks = 0
        self._q_runs = 0
        self._q_pass = 0

    def process(self, frame: Frame) -> Iterator[ModuleEvent]:
        if self._tracker is None:  # no context: assume the frame's mode at 60 fps
            self._setup(frame.pixels.shape[1], 60.0, 0.0)
        tracker = self._tracker
        assert tracker is not None  # noqa: S101
        r = tracker.update(frame.index, frame.sensor_ts_ns, frame.pixels)
        self._n += 1
        if r.found:
            self._found += 1
            if "occluded" in r.flags:
                self._occluded += 1
            else:  # a partly hidden pupil gives the least reliable size
                self._diam.append(float(r.diameter_mm or 0.0))
            if self._state != "tracking":
                self._state = "tracking"
                yield ModuleEvent(
                    "pupil_found",
                    {"frame_index": frame.index, "diameter_mm": round(r.diameter_mm or 0.0, 3)},
                )
        elif "lost" in r.flags and self._state == "tracking":
            self._state = "lost"
            self._last_quality = None  # a new session reports its quality again
            yield ModuleEvent("pupil_lost", {"frame_index": frame.index})
        for b in tracker.take_blinks():
            self._blinks += 1
            yield ModuleEvent("blink", {"frame_index": b.end_index, "duration_ms": b.duration_ms})
        if r.found and (self._found - 1) % int(self.settings["quality_every"]) == 0:
            yield from self._quality_events(frame, tracker)
        if self._n >= int(self.settings["summary_every"]):
            yield self._summary(frame.index, tracker.scale.source)

    def _quality_events(self, frame: Frame, tracker: PupilTracker) -> Iterator[ModuleEvent]:
        q = self._quality.assess(frame.pixels, tracker.last_pupil)
        self._q_runs += 1
        self._q_pass += int(q.passed)
        key = (q.passed, q.reasons)
        if key == self._last_quality:
            return
        self._last_quality = key
        payload: dict[str, object] = {
            "frame_index": frame.index,
            "iris_px": q.iris_px,
            "edge_blur_px": q.edge_blur_px,
            "occlusion": q.occlusion,
        }
        if q.passed:
            yield ModuleEvent("iris_quality_passed", payload)  # type: ignore[arg-type]
        else:
            payload["reasons"] = ",".join(q.reasons)
            yield ModuleEvent("iris_quality_failed", payload)  # type: ignore[arg-type]

    def _summary(self, index: int, scale_source: str) -> ModuleEvent:
        d = np.asarray(self._diam) if self._diam else None
        payload = {
            "frame_index": index,
            "frames": self._n,
            "found_pct": round(100.0 * self._found / self._n, 1),
            "diameter_mm_median": None if d is None else round(float(np.median(d)), 3),
            "diameter_mm_min": None if d is None else round(float(d.min()), 3),
            "diameter_mm_max": None if d is None else round(float(d.max()), 3),
            "occluded_pct": round(100.0 * self._occluded / self._n, 1),
            "blinks": self._blinks,
            "quality_pass_pct": None
            if not self._q_runs
            else round(100.0 * self._q_pass / self._q_runs, 1),
            "scale": scale_source,
        }
        self._reset_window()
        return ModuleEvent("pupil_summary", payload)
