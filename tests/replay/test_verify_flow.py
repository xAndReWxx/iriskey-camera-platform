"""Sprint 12, P9-T1: the verify flow end to end on replayed frames.

Evidence: **synthetic replay**: frames drawn by ``synth_eye`` (an iris "person" with a
pupil that follows the ``synth_plr`` light reflex model), written to a sealed
recording and read back with ``FileReplaySource`` exactly like a camera recording;
the stimulus onset is on the same clock. Upper bound only: no real eye, no IR.
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.eye_cache import drawn_eye, with_noise  # noqa: E402
from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from fixtures.synth_plr import PlrParams, model  # noqa: E402
from iriskey.app.biometrics import Gallery, ThresholdSpec, enroll  # noqa: E402
from iriskey.app.verify_flow import VerifyFlow, emit_outcome  # noqa: E402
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


# Reflections on the iris: the pupil is tracked well, but no picture passes the quality check.
GLINTS = ((50.0, 25.0, 11.0), (-52.0, 20.0, 11.0), (5.0, 58.0, 11.0))


def _eye(
    person: int, px_half_steps: int, blur: float = 0.8, glints: tuple | None = None
) -> np.ndarray:
    """The noise-free eye for a pupil size (0.5 px steps): drawing is slow, so frames
    reuse it and get their own sensor noise below."""
    px = px_half_steps / 2
    return drawn_eye(
        EyeParams(
            iris_pattern=person,
            iris_texture=14.0,
            noise_sigma=0.0,
            pupil_axes=(px, px),
            blur_sigma=blur,
            **({} if glints is None else {"glints": glints}),
        )
    )


def _frames(
    person: int,
    plr: PlrParams | None,
    start: float = -0.7,
    end: float = 4.3,
    blur: float = 0.8,
    glints: tuple | None = None,
):
    t = np.arange(start, end, 1.0 / FPS)
    d_mm = model(t, plr) if plr is not None else np.full(t.size, 5.0)
    rng = np.random.default_rng(person)
    for i, (ti, d) in enumerate(zip(t, d_mm, strict=True)):
        base = _eye(person, round(float(d) * SCALE.px_per_mm * 2), blur, glints)
        img = with_noise(base, rng)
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
    yield Gallery([store]), key, recordings
    shutil.rmtree(rec_dir)  # 570 MB, and /tmp of the Pi is in memory (ISSUE-089)


def _run(setup, name: str, calibration=CAL):  # type: ignore[no-untyped-def]
    gallery, key, recordings = setup
    events: list = []
    flow = VerifyFlow(gallery, SPEC, calibration, SCALE, FPS)
    with FileReplaySource(recordings[name], key=key) as source:
        out = flow.run(source, ONSET, "s001")
    emit_outcome(lambda n, f: events.append((n, dict(f))), out, "", "replay", bytes(32))
    return out, events


def test_a_live_genuine_attempt_matches(setup) -> None:  # type: ignore[no-untyped-def]
    out, events = _run(setup, "live")
    assert out.liveness.decision == "live"
    assert out.verify.decision == "match"
    assert out.pupil_found == out.frames
    assert [e[0] for e in events] == ["liveness_result", "verify_result"]
    assert repr(events[1][1].pop("eye")) == "Hidden()"  # which eye it was is never shown (A41)
    assert events[1][1] == {
        "decision": "match",
        "reason": "",
        "templates": 1,
        "demo": False,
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
    at -0.6 s (before the baseline) was refused before. The print is the sharper one, so
    it is the picture that is compared (Sprint 14: the sharpest of the baseline)."""
    live = _frames(8, LIVE, start=swap, blur=1.5)
    frames = _renumbered([*_frames(7, None, end=swap), *live])
    out = _flow(setup, frames)
    assert out.verify.decision == "no_decision" and out.verify.reason == "liveness"
    assert out.liveness.decision == "invalid" and out.liveness.reasons == ("eye_changed",)


@pytest.mark.parametrize("swap", [0.05, 0.1])
def test_a_reflex_that_only_bad_pictures_show_is_refused(setup, swap: float) -> None:  # type: ignore[no-untyped-def]
    """ISSUE-083: a print until just after the flash, then another living eye that never gives
    a picture good enough to compare. Its reflex must not count for the print."""
    live = _frames(8, LIVE, start=swap, glints=GLINTS)
    out = _flow(setup, _renumbered([*_frames(7, None, end=swap), *live]))
    assert out.pupil_found > 100  # the second eye was tracked: only the pictures are bad
    assert out.verify.decision == "no_decision" and out.verify.reason == "liveness"
    assert out.liveness.reasons == ("no_reflex_frame",)


@pytest.mark.parametrize("sizes", [(4.2,), (4.6, 4.2)])
@pytest.mark.parametrize("hidden_s", [0.0, 0.05])
def test_photos_with_a_smaller_pupil_are_refused(setup, sizes, hidden_s: float) -> None:  # type: ignore[no-untyped-def]
    """ISSUE-087: photos of the enrolled eye, edited to a smaller pupil and swapped after the
    flash (with or without a moment in between). Right iris, right size, right time: only
    the jump gives them away. A pupil gets smaller over many frames."""
    parts, start = [*_frames(7, None, end=0.3)], 0.3
    for i, size in enumerate(sizes):
        end = 0.6 if i + 1 < len(sizes) else 4.3
        blank = np.full((864, 1536), 128, np.uint8)
        for f in _frames(7, PlrParams(bpd=size, ca=0.0), start=start, end=end):
            hidden = f.sensor_ts_ns < ONSET + int((start + hidden_s) * 1e9)
            parts.append(dataclasses.replace(f, pixels=blank) if hidden else f)
        start = end
    out = _flow(setup, _renumbered(parts))
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "liveness")
    assert "jump" in out.liveness.reasons


@pytest.mark.parametrize("at_s", [0.4, 0.82, 1.2])
def test_one_bad_picture_does_not_spoil_a_living_eye(setup, at_s: float) -> None:  # type: ignore[no-untyped-def]
    """One frame with a pupil that is measured too small and fails quality."""
    frames = list(_frames(7, LIVE))
    i = next(i for i, f in enumerate(frames) if f.sensor_ts_ns > ONSET + int(at_s * 1e9))
    bad = next(iter(_frames(7, PlrParams(bpd=3.4, ca=0.0), glints=GLINTS)))
    frames[i] = dataclasses.replace(frames[i], pixels=bad.pixels)
    out = _flow(setup, frames)
    assert out.verify.decision == "match", out.liveness


@pytest.mark.parametrize("swap", [-0.3, -0.1])
def test_a_blurred_print_before_a_sharp_live_eye_never_matches(setup, swap: float) -> None:  # type: ignore[no-untyped-def]
    """The same swap, but now the living impostor is sharper and is compared itself."""
    print_frames = _frames(7, None, end=swap, blur=1.5)
    out = _flow(setup, _renumbered([*print_frames, *_frames(8, LIVE, start=swap)]))
    assert out.verify.decision == "no_match"


def test_the_sharpest_picture_of_the_baseline_is_compared(setup, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from iriskey.app import attempt

    seen = []
    real = attempt.read_iris
    monkeypatch.setattr(attempt, "read_iris", lambda s, shot: seen.append(shot) or real(s, shot))
    frames = [*_frames(7, LIVE, end=-0.2, blur=1.5), *_frames(7, LIVE, start=-0.2, end=-0.1)]
    frames += _frames(7, LIVE, start=-0.1, blur=1.5)
    out = _flow(setup, _renumbered(frames))
    assert out.verify.decision == "match"
    assert -0.2 <= (seen[0].ts_ns - ONSET) / 1e9 < -0.1


def test_without_a_match_limit_there_is_no_decision(setup) -> None:  # type: ignore[no-untyped-def]
    flow = VerifyFlow(setup[0], None, CAL, SCALE, FPS)
    out = flow.run(_frames(7, LIVE), ONSET, "s001")
    assert (out.verify.decision, out.verify.reason) == ("no_decision", "no_threshold")
    assert not out.liveness.passed


def test_liveness_ranges_made_with_another_scale_do_not_count(setup) -> None:  # type: ignore[no-untyped-def]
    other = dataclasses.replace(CAL, scale_source="configured")
    out = VerifyFlow(setup[0], SPEC, other, SCALE, FPS).run(_frames(7, LIVE), ONSET, "s001")
    assert out.liveness.decision == "not_calibrated" and out.verify.decision == "no_decision"


def test_a_demo_limit_marks_every_result(setup) -> None:  # type: ignore[no-untyped-def]
    from iriskey.app.biometrics import DemoThreshold

    demo = DemoThreshold(0.32, CODE_FORMAT, MATCHER_VERSION, "a test")
    good = VerifyFlow(setup[0], demo, CAL, SCALE, FPS).run(_frames(7, LIVE), ONSET, "s001")
    assert good.verify.decision == "match" and good.verify.event_fields()["demo"] is True
    bad = VerifyFlow(setup[0], demo, None, SCALE, FPS).run(_frames(7, LIVE), ONSET, "s001")
    assert bad.verify.decision == "no_decision" and bad.verify.event_fields()["demo"] is True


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
