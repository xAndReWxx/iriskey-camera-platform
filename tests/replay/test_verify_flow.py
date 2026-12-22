"""Sprint 12, P9-T1: the verify flow end to end on replayed frames.

Evidence: **synthetic replay**: frames drawn by ``synth_eye`` (an iris "person" with a
pupil that follows the ``synth_plr`` light reflex model), written to a sealed
recording and read back with ``FileReplaySource`` exactly like a camera recording;
the stimulus onset is on the same clock. Upper bound only: no real eye, no IR.
"""

from __future__ import annotations

import dataclasses
import functools
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from fixtures.synth_plr import PlrParams, model  # noqa: E402
from iriskey.app.biometrics import Gallery, ThresholdSpec, enroll  # noqa: E402
from iriskey.app.verify_flow import VerifyFlow  # noqa: E402
from iriskey.camera.replay_source import FileReplaySource  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.core.recording import ReplayWriter  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.modules.eye.calibration import scale_for  # noqa: E402
from iriskey.modules.eye.detector import PupilDetector  # noqa: E402
from iriskey.sinks.datadir import DataDir  # noqa: E402
from iriskey.sinks.templates import TemplateStore  # noqa: E402
from iriskey.vision.iris import (  # noqa: E402
    MATCHER_VERSION,
    Circle,
    IrisSegmenter,
    encode,
    normalize,
)
from iriskey.vision.iris.encode import CODE_FORMAT  # noqa: E402
from iriskey.vision.liveness import Calibration  # noqa: E402

FPS = 30.0
ONSET = 50_000_000_000
SCALE = scale_for(1536, 125.0)
SPEC = ThresholdSpec(0.32, CODE_FORMAT, MATCHER_VERSION, 0.05, 20, 60, 1710, "docs/reports/t.md")
CAL = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/test.md")


@functools.lru_cache(maxsize=256)
def _eye(person: int, px_half_steps: int) -> np.ndarray:
    """The noise-free eye for a pupil size (0.5 px steps): drawing is slow, so frames
    reuse it and get their own sensor noise below."""
    px = px_half_steps / 2
    img, _ = make_eye(
        EyeParams(iris_pattern=person, iris_texture=14.0, noise_sigma=0.0, pupil_axes=(px, px))
    )
    img.setflags(write=False)
    return img


def _frames(person: int, plr: PlrParams | None, start: float = -0.7, end: float = 4.3):
    t = np.arange(start, end, 1.0 / FPS)
    d_mm = model(t, plr) if plr is not None else np.full(t.size, 5.0)
    rng = np.random.default_rng(person)
    for i, (ti, d) in enumerate(zip(t, d_mm, strict=True)):
        base = _eye(person, round(float(d) * SCALE.px_per_mm * 2))
        noisy = base.astype(np.float32) + rng.normal(0, 2.0, base.shape).astype(np.float32)
        img = np.clip(np.rint(noisy), 0, 255).astype(np.uint8)
        yield Frame(index=i, sensor_ts_ns=ONSET + int(round(ti * 1e9)), pixels=img)


def _record(path: Path, key: DataKey, frames) -> None:  # type: ignore[no-untyped-def]
    with ReplayWriter(path, width=1536, height=864, fps=FPS, key=key) as writer:
        for f in frames:
            writer.write(f)


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    root = tmp_path_factory.mktemp("data")
    root.chmod(0o700)
    key = DataKey.generate()
    data = DataDir(root, reserve_bytes=0, key=key)
    store = TemplateStore(data.for_subject("s001"))
    img, _ = make_eye(EyeParams(iris_pattern=7, iris_texture=14.0, seed=999))
    p = PupilDetector().detect(img)
    assert p is not None
    seg = IrisSegmenter().segment(img, Circle(p.cx, p.cy, p.diameter / 2))
    assert seg is not None
    enroll(store, encode(normalize(img, seg)), quality_passed=True)
    rec_dir = tmp_path_factory.mktemp("recordings")
    recordings = {}
    for name, person, plr in [
        ("live", 7, PlrParams(bpd=5.0, ca=1.2)),
        ("no_reflex", 7, None),  # a print or screen: the pupil does not react
        ("impostor", 8, PlrParams(bpd=5.0, ca=1.2)),
    ]:
        path = rec_dir / name
        _record(path, key, _frames(person, plr))
        recordings[name] = path
    return Gallery([store]), key, recordings


def _run(setup, name: str, calibration=CAL):  # type: ignore[no-untyped-def]
    gallery, key, recordings = setup
    events: list = []
    flow = VerifyFlow(gallery, SPEC, calibration, SCALE, FPS)
    with FileReplaySource(recordings[name], key=key) as source:
        out = flow.run(source, ONSET, "s001", emit=lambda n, f: events.append((n, dict(f))))
    return out, events


def test_a_live_genuine_attempt_matches(setup) -> None:  # type: ignore[no-untyped-def]
    out, events = _run(setup, "live")
    assert out.liveness.decision == "live"
    assert out.verify.decision == "match"
    assert out.pupil_found == out.frames
    assert [e[0] for e in events] == ["liveness_result", "verify_result"]
    assert events[1][1] == {
        "decision": "match",
        "reason": "",
        "templates": 1,
        "attempt_id": "",
        "input": "replay",
    }


def test_no_light_reflex_is_refused_even_for_the_right_iris(setup) -> None:  # type: ignore[no-untyped-def]
    out, _ = _run(setup, "no_reflex")
    assert out.liveness.decision == "not_live" and "no_constriction" in out.liveness.reasons
    assert out.verify.decision == "no_decision" and out.verify.reason == "liveness"


def test_a_live_impostor_does_not_match(setup) -> None:  # type: ignore[no-untyped-def]
    out, _ = _run(setup, "impostor")
    assert out.liveness.decision == "live"
    assert out.verify.decision == "no_match"


def test_without_a_calibration_nothing_matches(setup) -> None:  # type: ignore[no-untyped-def]
    out, events = _run(setup, "live", calibration=None)
    assert out.liveness.decision == "not_calibrated"
    assert out.verify.reason == "liveness"
    assert events[0][1]["decision"] == "not_calibrated"


def test_events_of_the_flow_pass_the_schema(setup) -> None:  # type: ignore[no-untyped-def]
    from iriskey.core.events import check_payload

    _, events = _run(setup, "live")
    for name, fields in events:
        assert check_payload(name, fields) == fields  # scalars only, known fields


def test_a_print_shown_before_the_baseline_can_not_become_the_probe(setup) -> None:  # type: ignore[no-untyped-def]
    """Code review: a print of the enrolled iris early, then a live impostor eye with a
    real reflex: the probe must come from the baseline, tracked up to the flash."""
    gallery, _key, _ = setup
    early = [f for f in _frames(7, None, start=-2.0, end=-0.6)]  # the print (no reflex)
    live = [f for f in _frames(8, PlrParams(bpd=5.0, ca=1.2), start=-0.6, end=4.3)]
    frames = [
        Frame(index=i, sensor_ts_ns=f.sensor_ts_ns, pixels=f.pixels)
        for i, f in enumerate([*early, *live])
    ]
    out = VerifyFlow(gallery, SPEC, CAL, SCALE, FPS).run(iter(frames), ONSET, "s001")
    assert out.verify.decision != "match"


def test_dropped_frames_invalidate_the_attempt(setup) -> None:  # type: ignore[no-untyped-def]
    gallery, key, recordings = setup
    flow = VerifyFlow(gallery, SPEC, CAL, SCALE, FPS)
    with FileReplaySource(recordings["live"], key=key) as source:
        out = flow.run(source, ONSET, "s001", dropped_frames=2)
    assert out.liveness.decision == "invalid" and out.verify.reason == "liveness"
    with FileReplaySource(recordings["live"], key=key) as source:
        frames = [f for f in source if f.index != 40]  # a hole in the indices
    out = flow.run(iter(frames), ONSET, "s001")
    assert out.liveness.decision == "invalid"


# --- ISSUE-069: the eye that is matched must be the eye that shows the reflex -----------

LIVE = PlrParams(bpd=5.0, ca=1.2)


def _renumbered(frames) -> list[Frame]:  # type: ignore[no-untyped-def]
    """As ``Picamera2Source`` numbers them: delivered frames, so a lost one leaves no gap."""
    return [Frame(i, f.sensor_ts_ns, f.pixels) for i, f in enumerate(frames)]


def _flow(setup, frames):  # type: ignore[no-untyped-def]
    return VerifyFlow(setup[0], SPEC, CAL, SCALE, FPS).run(iter(frames), ONSET, "s001")


@pytest.mark.parametrize("swap", [-0.3, -0.1, 0.05, 0.2])
def test_a_print_followed_by_another_live_eye_never_matches(setup, swap: float) -> None:  # type: ignore[no-untyped-def]
    """A print of the enrolled eye until ``swap`` s, then a live impostor. Only the swap
    at -0.6 s (before the baseline) was refused before."""
    frames = _renumbered([*_frames(7, None, end=swap), *_frames(8, LIVE, start=swap)])
    out = _flow(setup, frames)
    assert out.verify.decision == "no_decision" and out.verify.reason == "liveness"
    assert out.liveness.decision == "invalid" and out.liveness.reasons == ("eye_changed",)


@pytest.mark.parametrize("hole", [(-0.35, -0.05), (0.5, 0.75)])
def test_frames_lost_by_the_sensor_invalidate_the_attempt(setup, hole) -> None:  # type: ignore[no-untyped-def]
    a, b = (ONSET + int(x * 1e9) for x in hole)
    frames = _renumbered(f for f in _frames(7, LIVE) if not a <= f.sensor_ts_ns < b)
    out = _flow(setup, frames)
    assert out.liveness.decision == "invalid"
    assert out.verify.reason == "liveness"


def test_the_pupil_must_be_tracked_from_the_matched_frame_to_the_flash(setup) -> None:  # type: ignore[no-untyped-def]
    """One frame without the eye between them (the moment of a swap): refused, although
    the same eye comes back."""
    frames = list(_frames(7, LIVE))
    at = next(i for i, f in enumerate(frames) if f.sensor_ts_ns > ONSET - 200_000_000)
    blank = np.full_like(frames[at].pixels, 128)
    frames[at] = Frame(at, frames[at].sensor_ts_ns, blank)
    out = _flow(setup, frames)
    assert out.liveness.decision == "invalid" and out.verify.reason == "liveness"


def test_the_reflex_needs_a_frame_good_enough_to_compare(setup, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """No usable iris picture during the reflex: nothing proves whose reflex it was."""
    from iriskey.modules.eye.quality import IrisQuality

    real = IrisQuality.assess
    calls = []

    def once(self, y, pupil):  # type: ignore[no-untyped-def]
        calls.append(1)
        result = real(self, y, pupil)
        return result if len(calls) == 1 else dataclasses.replace(result, passed=False)

    monkeypatch.setattr(IrisQuality, "assess", once)
    out = _flow(setup, _frames(7, LIVE))
    assert len(calls) > 1
    assert out.liveness.reasons == ("no_reflex_frame",) and out.verify.decision == "no_decision"
