"""Sprint 6: the ``eye`` pipeline module (detector → tracker → quality, one budget).

Evidence: synthetic (P5-T1 eyes as frames, direct and through the ModuleRunner on a
running CaptureManager).
"""

from __future__ import annotations

import time

import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from iriskey.camera.capture import CaptureManager  # noqa: E402
from iriskey.camera.synthetic_source import SyntheticSource  # noqa: E402
from iriskey.core.bus import FrameBus  # noqa: E402
from iriskey.core.events import CallbackSink, EventBus  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.core.module import ModuleContext  # noqa: E402
from iriskey.core.module_runner import ModuleRunner  # noqa: E402
from iriskey.modules import AVAILABLE, load_module_class  # noqa: E402

CTX = ModuleContext(width=1536, height=864, fps=60.0, profile="eye-60")
PERIOD = 16_666_667


def _frames(n: int, blink: range = range(0), lid_from: int | None = None) -> list[Frame]:
    out = []
    for i in range(n):
        lid = 60.0 if i in blink else None
        if lid_from is not None and i >= lid_from:
            lid = 60.0
        img, _ = make_eye(EyeParams(upper_lid=lid, seed=i))
        out.append(Frame(i, (i + 1) * PERIOD, img, {}))
    return out


def _run(module: object, frames: list[Frame]) -> list[tuple[str, dict]]:
    events = []
    for f in frames:
        events += [(e.event_type, dict(e.payload)) for e in module.process(f)]  # type: ignore[attr-defined]
    return events


def _module(**settings: object):
    m = load_module_class("eye")(settings)
    m.open(CTX)
    return m


def test_the_eye_module_is_registered_with_its_events() -> None:
    cls = AVAILABLE["eye"]
    emits = cls.manifest.emits
    for name in (
        "pupil_found",
        "pupil_lost",
        "blink",
        "pupil_summary",
        "iris_quality_passed",
        "iris_quality_failed",
    ):
        assert name in emits
    for fields in emits.values():  # never positions or images
        assert not {"cx", "cy", "x", "y", "pixels", "image"} & set(fields)


def test_found_blink_and_summary_events() -> None:
    events = _run(_module(summary_every=30), _frames(60, blink=range(30, 36)))
    names = [n for n, _ in events]
    assert names[0] == "pupil_found"
    blink = [p for n, p in events if n == "blink"]
    assert len(blink) == 1 and blink[0]["duration_ms"] == pytest.approx(100.0, abs=20)
    summaries = [p for n, p in events if n == "pupil_summary"]
    assert len(summaries) == 2
    s = summaries[0]
    assert s["frames"] == 30 and s["found_pct"] == 100.0
    assert s["diameter_mm_median"] == pytest.approx(56 / 14.19, abs=0.1)  # calculated scale
    assert s["scale"] == "calculated"
    assert "pupil_lost" not in names  # a blink is not a loss


def test_lost_after_a_long_closure() -> None:
    events = _run(_module(max_blink_ms=200.0), _frames(40, lid_from=10))
    names = [n for n, _ in events]
    assert names.count("pupil_found") == 1 and names.count("pupil_lost") == 1
    assert "blink" not in names


def test_quality_is_reported_on_change_only() -> None:
    events = _run(_module(quality_every=1), _frames(20))
    quality = [n for n, _ in events if n.startswith("iris_quality")]
    assert quality == ["iris_quality_passed"]


def test_a_configured_scale_is_used_and_named() -> None:
    events = _run(_module(px_per_mm=20.0, summary_every=5), _frames(5))
    s = next(p for n, p in events if n == "pupil_summary")
    assert s["scale"] == "configured"
    assert s["diameter_mm_median"] == pytest.approx(56 / 20.0, abs=0.08)


class EyeSource(SyntheticSource):
    """A real-time synthetic camera that shows a drawn eye."""

    def __init__(self) -> None:
        super().__init__(1536, 864, 60.0, realtime=True)
        self._img, _ = make_eye(EyeParams())

    def read(self, timeout: float | None = None) -> Frame:
        f = super().read(timeout)
        return Frame(f.index, f.sensor_ts_ns, self._img, f.metadata)


def test_the_eye_module_runs_beside_the_camera_within_budget() -> None:
    seen: list[dict] = []
    events = EventBus([CallbackSink(seen.append)], source="test")
    source = EyeSource()
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    runner = ModuleRunner(_module(summary_every=20), manager.bus, events, context=CTX)
    runner.start()
    try:
        end = time.monotonic() + 5
        while runner.frames < 40 and time.monotonic() < end:
            time.sleep(0.05)
    finally:
        runner.stop()
        manager.stop()
        source.stop()
        events.close()
    assert not runner.failed
    types = [r["event_type"] for r in seen]
    assert "pupil_found" in types and "pupil_summary" in types
    assert all(
        r["payload"].get("module") == "eye" for r in seen if r["event_type"] != "events_dropped"
    )


# --- Sprint 7 follow-up reviews: ROI and detector settings ---------------------------------


@pytest.mark.parametrize(
    "roi",
    [
        {"roi_x0": 200, "roi_x1": 900},  # half set: y left at 0
        {"roi_x0": 100, "roi_y0": 100, "roi_x1": 110, "roi_y1": 600},  # too narrow
        {"roi_x0": 900, "roi_y0": 100, "roi_x1": 200, "roi_y1": 600},  # x1 < x0
    ],
)
def test_a_bad_roi_is_refused_when_the_settings_load(roi: dict) -> None:
    from iriskey.core.module import ModuleError
    from iriskey.modules.eye import EyePipeline

    with pytest.raises(ModuleError, match="ROI"):
        EyePipeline(roi)


def test_a_roi_outside_the_frame_is_refused_at_open() -> None:
    from iriskey.core.module import ModuleError
    from iriskey.modules.eye import EyePipeline

    module = EyePipeline({"roi_x0": 1000, "roi_y0": 0, "roi_x1": 2000, "roi_y1": 800})
    with pytest.raises(ModuleError, match="does not fit"):
        module.open(ModuleContext(width=1536, height=864, fps=60.0, profile="eye-60"))


def test_make_detector_checks_settings_like_the_module() -> None:
    from iriskey.core.module import ModuleError
    from iriskey.modules.eye import make_detector

    det = make_detector({"roi_x0": 100, "roi_y0": 50, "roi_x1": 700, "roi_y1": 500})
    assert det.roi == (100, 50, 700, 500) and det.min_contrast == 10.0
    assert make_detector({}).roi is None
    with pytest.raises(ModuleError):
        make_detector({"min_relative_contrast": 0.97})  # the module caps it at 0.95
    with pytest.raises(ModuleError):
        make_detector({"bogus": 1})
