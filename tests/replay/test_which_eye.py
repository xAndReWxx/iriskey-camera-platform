"""Sprint 18: two saved eyes and a look to one side, through the whole ``verify`` path.

The question of every test here: does the platform know it, and can **nobody else** see it? Not in
the words, the hints, the fields, the length or the moment of the answer.
Evidence: synthetic (drawn eyes).
"""

from __future__ import annotations

import io
import json
import random
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from fixtures.approved_ir import drawn_light, let_the_watchdog_see  # noqa: E402
from fixtures.live_eye import METADATA, SCALE, LiveEye, Scene  # noqa: E402
from iriskey.app import attempt, live, verify_flow  # noqa: E402
from iriskey.app.biometrics import DemoThreshold, EnrollmentRefused, Gallery, enroll  # noqa: E402
from iriskey.app.live import IterFeed, LiveSession  # noqa: E402
from iriskey.app.tries import TryLimit  # noqa: E402
from iriskey.app.verify_flow import VerifyFlow, emit_outcome  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.core.eyes import BLIND, LEFT, LOOKS, NONE, RIGHT, UP, WORDS, Hidden  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.gpio.fake import FakeGpio  # noqa: E402
from iriskey.safety import ir as ir_module  # noqa: E402
from iriskey.sinks.datadir import DataDir  # noqa: E402
from iriskey.sinks.templates import TemplateStore  # noqa: E402
from iriskey.vision.gaze import WATCH_S  # noqa: E402
from iriskey.vision.iris import MATCHER_VERSION  # noqa: E402
from iriskey.vision.iris.encode import CODE_FORMAT  # noqa: E402
from iriskey.vision.liveness import Calibration  # noqa: E402

LIMIT = DemoThreshold(0.32, CODE_FORMAT, MATCHER_VERSION, "a test")
CAL = Calibration(0.08, 0.1, 0.6, 0.5, subjects=1, attempts=5, source="docs/reports/test.md")
EYE_KEY, ATTEMPT = bytes(range(32)), "attempt-1"
PERSON = {RIGHT: 7, LEFT: 9}  # seeds of the two drawn irises
STRANGER = 8
AFTER_FLASH_S = 4.8  # the measurement is over, the watching has begun


class Run:
    """One ``verify`` on a drawn eye, and everything that can be seen from outside."""

    def __init__(
        self, folder: Path, store: TemplateStore, person: int, look: Callable | None = None
    ) -> None:  # noqa: E501
        def script(t: float) -> Scene:
            since = -1.0 if eye.onset is None else t - (eye.onset - 7_000_000_000) / 1e9
            scene = look(since - AFTER_FLASH_S) if look and since > AFTER_FLASH_S else Scene()
            return replace(scene, person=person) if scene.person else scene

        eye = LiveEye(script)
        self.out = io.StringIO()
        self.words: list[str] = []
        writer = EventWriter(self.out, sign_key=bytes(32))
        session = LiveSession(
            IterFeed(eye),
            scale=SCALE,
            fps=eye.fps,
            settings={},
            emit=lambda n, f: writer.emit(n, **f) and None,
            tell=self.words.append,
            attempt_id=ATTEMPT,
            source="camera",
            rng=random.Random(3),  # noqa: S311 - a test
        )
        folder.mkdir()
        tries = TryLimit(folder / "tries.json", 5, 600.0)
        self.outcome = session.verify(Gallery([store]), "s001", LIMIT, CAL, eye.flash, tries)
        emit_outcome(
            lambda n, f: writer.emit(n, **f) and None, self.outcome, ATTEMPT, "camera", EYE_KEY
        )  # noqa: E501
        assert eye.onset is not None
        self.answer_after_ns = eye.now - eye.onset
        self.records = [json.loads(line) for line in self.out.getvalue().splitlines()]

    @property
    def hidden(self) -> tuple[str, str]:
        """What a door program with the key reads."""
        record = self.records[-1]
        assert record["event_type"] == "verify_result"
        for eye in WORDS:
            for look in LOOKS:
                hidden = Hidden(EYE_KEY, ATTEMPT, eye, look)
                if hidden.code(record["event_id"]) == record["payload"]["eye"]:
                    return eye, look
        raise AssertionError("no value fits")

    @property
    def visible(self) -> object:
        """Everything a person without the key can see: words, hints, fields, sizes, the moment."""
        rows = [
            (r["event_type"], {k: v for k, v in r["payload"].items() if k != "eye"}, len(str(r)))
            for r in self.records
        ]
        return self.words, rows, self.answer_after_ns


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> TemplateStore:
    """Both eyes of one person, saved through the live path."""
    root = tmp_path_factory.mktemp("data")
    root.chmod(0o700)
    data = DataDir(root, reserve_bytes=0, key=DataKey.generate())
    store = TemplateStore(data.for_subject("s001"))
    for n, eye in enumerate((RIGHT, LEFT), 1):
        out = _enrol(store, PERSON[eye], eye)
        assert (out.decision, out.templates) == ("stored", n), out
    return store


def _enrol(store: TemplateStore, person: int, eye: str):  # type: ignore[no-untyped-def]
    session = LiveSession(
        IterFeed(LiveEye(lambda _t: Scene(person=person))),
        scale=SCALE,
        fps=30.0,
        settings={},
        emit=lambda _n, _f: None,
        tell=lambda _t: None,
        attempt_id=ATTEMPT,
        source="camera",
    )
    return session.enrol(store, eye)


def _aside(
    degrees: float, start: float = 0.4, seconds: float = 9.0, up: float = 0.0
) -> Callable[[float], Scene]:
    return lambda t: Scene(look=degrees, up=up) if start < t < start + seconds else Scene()


@pytest.fixture(scope="module")
def runs(store: TemplateStore, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Run]:
    base = tmp_path_factory.mktemp("runs")
    cases: dict[str, tuple[int, Callable | None]] = {
        "right": (PERSON[RIGHT], None),
        "left": (PERSON[LEFT], None),
        "right looks right": (PERSON[RIGHT], _aside(30)),
        "left looks right": (PERSON[LEFT], _aside(30)),
        "right looks left": (PERSON[RIGHT], _aside(-30)),
        "right looks up": (PERSON[RIGHT], _aside(0, up=30)),
        "a short look": (PERSON[RIGHT], _aside(30, seconds=1.2)),
        "the head moves": (PERSON[RIGHT], lambda t: Scene(dx=-70.0)),
        "goes away": (PERSON[RIGHT], lambda t: Scene(person=None)),
        "stranger": (STRANGER, None),
        "stranger looks right": (STRANGER, _aside(30)),
    }
    return {name: Run(base / str(n), store, *case) for n, (name, case) in enumerate(cases.items())}


@pytest.mark.parametrize(
    ("case", "decision", "hidden"),
    [
        ("right", "match", (RIGHT, NONE)),
        ("left", "match", (LEFT, NONE)),
        ("right looks right", "match", (RIGHT, RIGHT)),
        ("left looks right", "match", (LEFT, RIGHT)),
        ("right looks left", "match", (RIGHT, LEFT)),
        ("right looks up", "match", (RIGHT, UP)),
        ("a short look", "match", (RIGHT, NONE)),
        ("the head moves", "match", (RIGHT, NONE)),
        ("goes away", "match", (RIGHT, BLIND)),  # not the same as "looked nowhere"
        ("stranger", "no_match", (NONE, NONE)),
        ("stranger looks right", "no_match", (NONE, NONE)),  # only a match says something
    ],
)
def test_the_door_program_can_read_it(
    runs: dict[str, Run], case: str, decision: str, hidden: tuple[str, str]
) -> None:
    run = runs[case]
    assert run.outcome.verify.decision == decision, run.outcome
    assert run.records[-1]["payload"]["templates"] == 2  # always both eyes, whoever comes
    assert run.hidden == hidden


def test_nobody_else_can_see_or_time_it(runs: dict[str, Run]) -> None:
    first = runs["right"].visible
    looks = ("right looks right", "left looks right", "right looks left", "right looks up")
    for name in ("left", *looks, "goes away"):
        assert runs[name].visible == first, name
    assert runs["stranger looks right"].visible == runs["stranger"].visible
    assert runs["stranger"].answer_after_ns == runs["right"].answer_after_ns
    after = runs["right"].answer_after_ns / 1e9
    measured = 4.0 + live.AFTER_WINDOW_S + live.MEASURED_S
    assert after == pytest.approx(measured + WATCH_S + live.ANSWER_S, abs=0.15)
    text = " ".join(runs["left looks right"].words) + runs["left looks right"].out.getvalue()
    assert "left" not in text.lower() and "right" not in text.lower()
    assert "left" not in repr(runs["left"].outcome) and "right" not in repr(runs["right"].outcome)


def test_no_hint_is_given_while_it_watches(runs: dict[str, Run]) -> None:
    for name in ("right looks right", "goes away"):
        hints = [r["payload"]["hint"] for r in runs[name].records if r["event_type"] == "guide"]
        assert hints == ["ok", "wait", "done"], name


# --- on a clock that goes on while the program works (review of Sprint 18) ----------------------


class CameraClock:
    """A camera that does not wait: while the program searches a picture, time goes by and newer
    pictures come. A pupil that is not found costs three times as much, as on the Pi (ISSUE-056)."""

    FOUND_NS, MISSED_NS = 20_000_000, 65_000_000

    def __init__(self, eye: LiveEye) -> None:
        self.eye, self.i, self.now = eye, 0, eye.now
        self.after = lambda: None

    def _due(self, i: int) -> int:
        return 7_000_000_000 + round(i * 1e9 / self.eye.fps)

    def next(self, *, newest: bool = False) -> Frame | None:
        while newest and self._due(self.i + 1) <= self.now:
            self.i += 1
        ts = self._due(self.i)
        self.now = max(self.now, ts)
        self.eye.now = ts
        frame = Frame(self.i, ts, self.eye.picture(ts), METADATA)
        self.i += 1
        self.after()
        return frame


def _moments(  # type: ignore[no-untyped-def]
    folder: Path,
    store: TemplateStore,
    look: Callable,
    infrared: bool = False,
    from_the_word: bool = False,
):
    """[(event, its fields, ns after the flash)] of everything after the measurement."""

    def script(t: float) -> Scene:
        if from_the_word:
            word = next((ns for n, fields, ns in seen if "wait" in fields), None)
            return look(-1.0 if word is None else t - (word - 7_000_000_000) / 1e9)
        since = -1.0 if eye.onset is None else t - (eye.onset - 7_000_000_000) / 1e9
        return look(since - (3.2 if infrared else AFTER_FLASH_S))  # after the dark rest

    eye = LiveEye(script)
    clock = CameraClock(eye)
    seen: list[tuple[str, str, int]] = []

    def emit(name: str, fields) -> None:  # type: ignore[no-untyped-def]
        seen.append((name, str(dict(fields)), clock.now))

    folder.mkdir()
    light = None
    if infrared:
        gpio = FakeGpio()
        eye.lamp = lambda: gpio.levels.get(17, False)
        light = drawn_light(folder, gpio, lambda: clock.now / 1e9, on_event=emit)

        clock.after = lambda: let_the_watchdog_see(light, gpio)
    session = LiveSession(
        clock,
        scale=SCALE,
        fps=eye.fps,
        settings={},
        emit=emit,
        tell=lambda _t: None,
        attempt_id=ATTEMPT,
        source="camera",
        rng=random.Random(3),  # noqa: S311 - a test
        light=light,
    )

    def slowly(tracker):  # type: ignore[no-untyped-def]
        update = tracker.update

        def slow(*args):  # type: ignore[no-untyped-def]
            result = update(*args)
            clock.now += clock.MISSED_NS if tracker.last_pupil is None else clock.FOUND_NS
            return result

        tracker.update = slow
        return tracker

    slowly(session._tracker)
    sideways = session._sideways  # the search while it watches
    session._sideways = lambda frame: slowly(sideways(frame))  # type: ignore[method-assign]
    tries = TryLimit(folder / "tries.json", 5, 600.0)
    try:
        out = session.verify(Gallery([store]), "s001", LIMIT, CAL, eye.flash, tries)
    finally:
        if light is not None:
            light.close()
    emit("answer", {})
    assert out.verify.decision == "match", out
    assert eye.onset is not None
    return out.look, [(n, f, ns - eye.onset) for n, f, ns in seen if ns > eye.onset]


def _far(t: float) -> Scene:
    """Looks right for long enough, and then so far that the pupil is not found any more."""
    return Scene(look=30.0 if 0.2 < t < 2.5 else 70.0 if t >= 2.5 else 0.0)


def _gone(t: float) -> Scene:
    return Scene(person=None if t > 0.2 else 7)


def test_a_slow_search_changes_no_moment(store: TemplateStore, tmp_path: Path) -> None:
    """Review: "done" came up to 0.1 s later when the pupil was lost at the end."""
    none, straight = _moments(tmp_path / "a", store, lambda _t: Scene())
    right, far = _moments(tmp_path / "b", store, _far)
    _, gone = _moments(tmp_path / "c", store, _gone)
    # ... and an eye that looks away a little too early, at the end of the measurement
    right_too, early = _moments(
        tmp_path / "d",
        store,
        lambda t: Scene(look=70.0 if -0.9 < t < -0.5 else 30.0 if t > 0 else 0.0),
    )  # noqa: E501
    assert (none, right, right_too) == (NONE, RIGHT, RIGHT)
    assert [n for n, _, _ in straight] == ["guide", "guide", "answer"]  # wait, done, answer
    assert straight == far == gone == early


def test_the_infrared_light_ends_the_same_way(
    store: TemplateStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review: ``ir_off`` said "requested" or "deadline", depending on where the eye looked."""
    runs = []
    for n, look in enumerate((lambda _t: Scene(), _far, _gone)):
        monkeypatch.setattr(ir_module, "_HISTORY", {})
        runs.append(_moments(tmp_path / str(n), store, look, infrared=True))
    lamp = [[(n, f) for n, f, _ in seen if n.startswith("ir_")] for _, seen in runs]
    rest = [[(n, f) for n, f, _ in seen if not n.startswith("ir_")] for _, seen in runs]
    assert lamp[0] == lamp[1] == lamp[2] and rest[0] == rest[1] == rest[2]
    ends = [fields for name, fields in lamp[0] if name == "ir_off"]
    assert "deadline" in ends[-1]  # the watching: always over by itself
    for name in ("guide", "answer"):
        moments = [[ns for n, _, ns in seen if n == name] for _, seen in runs]
        assert moments[0] == moments[1] == moments[2], name
    assert [look for look, _ in runs] == [NONE, RIGHT, BLIND]


@pytest.mark.parametrize("infrared", [False, True])
def test_a_look_that_starts_at_the_word_is_seen(
    store: TemplateStore, tmp_path: Path, infrared: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review: with infrared the word came before the dark second, so a look of two seconds
    was not seen, and nobody was told."""
    monkeypatch.setattr(ir_module, "_HISTORY", {})
    at_the_word = _aside(30, start=0.25, seconds=2.1)  # the person needs a moment to react
    seen, _ = _moments(tmp_path / "a", store, at_the_word, infrared, from_the_word=True)
    assert seen == RIGHT


def test_a_recording_gives_the_same_answer_and_a_short_one_is_blind(store: TemplateStore) -> None:
    eye = LiveEye(lambda t: Scene(person=9, look=30.0 if t > 2.0 + AFTER_FLASH_S + 0.3 else 0.0))
    eye.onset = 9_000_000_000
    flow = VerifyFlow(Gallery([store]), LIMIT, CAL, SCALE, eye.fps)
    out = flow.run(eye, eye.onset, "s001")
    assert (out.verify.decision, out.verify.eye, out.look) == ("match", LEFT, RIGHT)
    eye = LiveEye(lambda _t: Scene(person=9), seconds=6.5)
    eye.onset = 9_000_000_000
    out = flow.run(eye, eye.onset, "s001")
    assert (out.verify.decision, out.verify.eye, out.look) == ("match", LEFT, BLIND)


@pytest.mark.parametrize("live_path", [True, False])
def test_only_the_watching_uses_the_search_for_turned_eyes(
    store: TemplateStore, tmp_path: Path, live_path: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-115, cause 2: real looks to the right are lost without it. The rest keeps its own. And
    it searches around the eye: at 45 degrees a pupil near the border leaves a fixed region."""
    made: list[tuple[bool, object]] = []
    for module in (live, verify_flow, attempt):
        make = module.make_detector

        def spy(settings, turned=False, make=make):  # type: ignore[no-untyped-def]
            detector = make(settings, turned=turned)
            made.append((turned, detector.roi))
            return detector

        monkeypatch.setattr(module, "make_detector", spy)
    if live_path:
        assert Run(tmp_path / "run", store, PERSON[RIGHT], _aside(45, up=0)).hidden == (
            RIGHT,
            RIGHT,
        )
    else:
        eye = LiveEye(lambda _t: Scene(person=9), seconds=6.5)
        VerifyFlow(Gallery([store]), LIMIT, CAL, SCALE, eye.fps).run(eye, 9_000_000_000, "s001")
    assert [turned for turned, _ in made] == [False, True]
    x0, y0, x1, y1 = made[1][1]  # type: ignore[misc]
    assert (x1 - x0, y1 - y0) == (640, 640) and abs((x0 + x1) / 2 - 768) < 5


def test_the_time_a_look_needs_comes_from_the_settings() -> None:
    session = LiveSession(
        IterFeed(LiveEye()),
        scale=SCALE,
        fps=30.0,
        settings={},
        emit=lambda _n, _f: None,
        tell=lambda _t: None,
        attempt_id=ATTEMPT,
        source="camera",
        look_hold_s=2.2,
    )
    assert session._gaze._hold_s == 2.2


# --- saving the eyes --------------------------------------------------------------------------


def test_the_files_of_both_eyes_look_the_same(store: TemplateStore) -> None:
    records = [store.load(name) for name in store.names()]
    assert [r.eye for r in records] == [RIGHT, LEFT]
    assert "left" not in repr(records[1]) and "right" not in repr(records[0])


def test_the_wrong_word_is_refused(store: TemplateStore) -> None:
    """One code under the wrong word would be a false alarm, or an alarm that never comes."""
    assert _enrol(store, PERSON[LEFT], RIGHT).reason == "saved_as_other_eye"
    assert _enrol(store, PERSON[RIGHT], LEFT).reason == "saved_as_other_eye"
    assert _enrol(store, STRANGER, RIGHT).reason == "not_the_saved_eye"
    assert len(store.names()) == 2


def test_a_code_from_before_matches_but_names_no_eye(tmp_path: Path, store: TemplateStore) -> None:
    root = tmp_path / "old"
    root.mkdir(mode=0o700)
    old = TemplateStore(DataDir(root, reserve_bytes=0, key=DataKey.generate()).for_subject("s001"))
    assert _enrol(old, PERSON[RIGHT], NONE).decision == "stored"
    probe = _code(store, 0)
    assert _asked(old, probe) == ("match", NONE)
    assert _enrol(old, PERSON[RIGHT], RIGHT).decision == "stored"  # now it is known
    assert _asked(old, probe) == ("match", RIGHT)
    assert _asked(old, _code(store, 1)) == ("no_match", NONE)


def test_the_same_eye_under_both_words_never_matches(tmp_path: Path, store: TemplateStore) -> None:
    """It cannot be saved like that any more, but a match must not depend on it."""
    root = tmp_path / "both"
    root.mkdir(mode=0o700)
    both = TemplateStore(DataDir(root, reserve_bytes=0, key=DataKey.generate()).for_subject("s001"))
    code = _code(store, 0)
    for eye in (RIGHT, LEFT):
        enroll(both, code, quality_passed=True, eye=eye)
    result = Gallery([both]).verify("s001", code, LIMIT)
    assert (result.decision, result.reason, result.eye) == ("no_decision", "unclear", NONE)
    with pytest.raises(EnrollmentRefused):
        enroll(both, code, quality_passed=False, eye=LEFT)


def _code(store: TemplateStore, n: int):  # type: ignore[no-untyped-def]
    from iriskey.vision.iris.template import from_payload

    record = store.load(store.names()[n])
    return from_payload(record.code_format, record.payload)


def _asked(store: TemplateStore, probe) -> tuple[str, str]:  # type: ignore[no-untyped-def]
    result = Gallery([store]).verify("s001", probe, LIMIT)
    return result.decision, result.eye
