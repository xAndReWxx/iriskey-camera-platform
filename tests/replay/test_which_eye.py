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
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from fixtures.live_eye import SCALE, LiveEye, Scene  # noqa: E402
from iriskey.app import live  # noqa: E402
from iriskey.app.biometrics import DemoThreshold, EnrollmentRefused, Gallery, enroll  # noqa: E402
from iriskey.app.live import IterFeed, LiveSession  # noqa: E402
from iriskey.app.tries import TryLimit  # noqa: E402
from iriskey.app.verify_flow import VerifyFlow, emit_outcome  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.core.eyes import LEFT, NONE, RIGHT, WORDS, Hidden  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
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
AFTER_FLASH_S = 4.6  # the measurement is over, the watching has begun


class Run:
    """One ``verify`` on a drawn eye, and everything that can be seen from outside."""

    def __init__(
        self, folder: Path, store: TemplateStore, person: int, look: Callable | None = None
    ) -> None:  # noqa: E501
        def script(t: float) -> Scene:
            since = -1.0 if eye.onset is None else t - (eye.onset - 7_000_000_000) / 1e9
            scene = look(since - AFTER_FLASH_S) if look and since > AFTER_FLASH_S else Scene()
            return Scene(person=person, look=scene.look, dx=scene.dx) if scene.person else scene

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
            for look in WORDS:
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


def _aside(degrees: float, start: float = 0.4, seconds: float = 9.0) -> Callable[[float], Scene]:
    return lambda t: Scene(look=degrees if start < t < start + seconds else 0.0)


@pytest.fixture(scope="module")
def runs(store: TemplateStore, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Run]:
    base = tmp_path_factory.mktemp("runs")
    cases: dict[str, tuple[int, Callable | None]] = {
        "right": (PERSON[RIGHT], None),
        "left": (PERSON[LEFT], None),
        "right looks right": (PERSON[RIGHT], _aside(30)),
        "left looks right": (PERSON[LEFT], _aside(30)),
        "right looks left": (PERSON[RIGHT], _aside(-30)),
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
        ("a short look", "match", (RIGHT, NONE)),
        ("the head moves", "match", (RIGHT, NONE)),
        ("goes away", "match", (RIGHT, NONE)),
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
    for name in ("left", "right looks right", "left looks right", "right looks left", "goes away"):
        assert runs[name].visible == first, name
    assert runs["stranger looks right"].visible == runs["stranger"].visible
    assert runs["stranger"].answer_after_ns == runs["right"].answer_after_ns
    after = runs["right"].answer_after_ns / 1e9
    assert after == pytest.approx(4.0 + live.AFTER_WINDOW_S + WATCH_S + live.ANSWER_S, abs=0.15)
    text = " ".join(runs["left looks right"].words) + runs["left looks right"].out.getvalue()
    assert "left" not in text.lower() and "right" not in text.lower()
    assert "left" not in repr(runs["left"].outcome) and "right" not in repr(runs["right"].outcome)


def test_no_hint_is_given_while_it_watches(runs: dict[str, Run]) -> None:
    for name in ("right looks right", "goes away"):
        hints = [r["payload"]["hint"] for r in runs[name].records if r["event_type"] == "guide"]
        assert hints == ["ok", "wait", "done"], name


def test_a_recording_gives_the_same_answer_and_a_short_one_no_look(store: TemplateStore) -> None:
    eye = LiveEye(lambda t: Scene(person=9, look=30.0 if t > 2.0 + AFTER_FLASH_S + 0.3 else 0.0))
    eye.onset = 9_000_000_000
    flow = VerifyFlow(Gallery([store]), LIMIT, CAL, SCALE, eye.fps)
    out = flow.run(eye, eye.onset, "s001")
    assert (out.verify.decision, out.verify.eye, out.look) == ("match", LEFT, RIGHT)
    eye = LiveEye(lambda _t: Scene(person=9), seconds=6.5)
    eye.onset = 9_000_000_000
    out = flow.run(eye, eye.onset, "s001")
    assert (out.verify.decision, out.verify.eye, out.look) == ("match", LEFT, NONE)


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
