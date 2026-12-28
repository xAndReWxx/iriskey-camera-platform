"""The live demo "who is it, and which eye?" (``scripts/who_is_it.py``, ``who_screen.py``).

Evidence: synthetic (drawn eyes, a drawn camera). The names here are invented."""

from __future__ import annotations

import importlib.util
import json
import math
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("cv2")

import numpy as np  # noqa: E402

from fixtures.live_eye import LiveEye, LiveEyeCamera, Scene, only  # noqa: E402
from iriskey.app.config import parse_config  # noqa: E402
from iriskey.app.exit_codes import EXIT_OK  # noqa: E402
from iriskey.app.runner import UsageError  # noqa: E402
from iriskey.camera.ownership import CameraLock  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402
from iriskey.modules.eye.quality import QualityResult  # noqa: E402
from iriskey.sinks.datadir import DataDir  # noqa: E402
from iriskey.sinks.templates import TemplateStore  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _load(name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


live_view = _load("live_view")
who = _load("who_is_it")
screen = _load("who_screen")
A, B = "s001", "s002"
LIMIT = 0.32


# --- the decision -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("near", "answer"),
    [
        ([(A, "right", 0.2), (A, "left", 0.46), (B, "none", 0.45)], ("known", A, "right")),
        ([(A, "right", 0.45), (A, "left", 0.2), (B, "none", 0.46)], ("known", A, "left")),
        ([(A, "right", 0.45), (A, "left", 0.46), (B, "none", 0.2)], ("known", B, "")),
        ([(A, "right", 0.44), (A, "left", 0.46), (B, "none", 0.45)], ("stranger", "", "")),
        # two codes of the same eye: the nearer one counts
        ([(A, "right", 0.36), (A, "right", 0.21), (B, "left", 0.45)], ("known", A, "right")),
        # an old code without a word and a new one of the same eye: the word is known
        ([(A, "none", 0.18), (A, "right", 0.22), (A, "left", 0.46)], ("known", A, "right")),
        # never a guess between two people or two eyes
        ([(A, "right", 0.25), (B, "right", 0.28)], ("unclear", "", "")),
        ([(A, "right", 0.31), (B, "right", 0.34)], ("unclear", "", "")),
        ([(A, "right", 0.25), (A, "left", 0.30)], ("unclear", "", "")),
        ([(A, "right", math.inf)], ("unclear", "", "")),
        ([], ("unclear", "", "")),
    ],
)
def test_never_a_guess(near, answer) -> None:  # type: ignore[no-untyped-def]
    found = who.decide(near, LIMIT)
    assert (found.state, found.who, found.eye) == answer
    assert who.decide(reversed(near), LIMIT) == found


# --- focus and memory ---------------------------------------------------------------------------


def test_the_focus_follows_the_size_of_the_iris_and_then_stays() -> None:
    focus = who.Focus(8.0)
    assert focus.next(0.0, 125.0, 5.0) == pytest.approx(125 / who.PX_PER_DIOPTRE, abs=0.01)
    assert focus.next(0.1, 125.0, 5.0) is None  # the lens is still moving
    second = focus.next(0.5, 125.0, 4.0)  # there, and not sharp: a step beside it
    assert second == pytest.approx(125 / who.PX_PER_DIOPTRE + 0.5, abs=0.01)
    for t in range(1, 50):
        assert focus.next(0.5 + t, 125.0 + t % 3, 1.5) is None  # sharp: never touched


def test_the_focus_searches_when_no_eye_is_there_and_never_leaves_the_range() -> None:
    focus = who.Focus(8.0)
    asked = {focus.next(t * 0.1, None, None) for t in range(60)} - {None}
    assert asked == set(who.SWEEP)
    assert focus.next(100.0, 1000.0, 9.0) == who.LENS[1]


def test_pictures_of_the_person_before_do_not_count() -> None:
    memory = who.Memory()
    memory.seen(0.0)
    memory._codes.append((0.0, None))
    assert not memory.wants(0.1) and memory.wants(0.2)
    assert not memory.lost(0.9) and len(memory._codes) == 1  # a blink
    assert memory.lost(1.1) and len(memory._codes) == 0


def test_the_hint_does_not_jump_with_every_picture() -> None:
    steady = who.Steady()
    assert steady.update(0.0, "no_eye") == "no_eye"
    jumping = [steady.update(0.1 * n, ("closer", "no_eye")[n % 2]) for n in range(1, 30)]
    assert set(jumping) == {"no_eye"}
    assert steady.update(3.0, "closer") == "no_eye" and steady.update(3.7, "closer") == "closer"


@pytest.mark.parametrize(
    ("reasons", "iris", "hint"),
    [
        (("no_pupil",), None, "no_eye"),
        (("weak_pupil",), 150.0, "no_eye"),
        (("iris_small", "blur"), 100.0, "closer"),
        ((), 250.0, "further"),
        (("occluded",), 160.0, "open_eye"),
        (("blur",), 160.0, "hold_still"),
        ((), 160.0, "ok"),
    ],
)
def test_the_hints(reasons: tuple[str, ...], iris: float | None, hint: str) -> None:
    assert who.hint_for(QualityResult(not reasons, reasons, iris_px=iris)) == hint
    assert hint in screen.HINTS


# --- the whole tool on a drawn camera -----------------------------------------------------------


class Desk:
    def __init__(self, tmp: Path) -> None:
        for name in ("keys", "data", "lock"):
            (tmp / name).mkdir(mode=0o700)
        create_secret_file(tmp / "keys" / "data.key")
        raw = {"data_dir": str(tmp / "data"), "keys_dir": str(tmp / "keys"), "reserve_mb": 0}
        self.config = parse_config({"profile": "eye-60", "still_profile": None, **raw})
        self.tmp, self.events = tmp, (tmp / "events.txt").open("w+", encoding="utf-8")

    def run(self, script, subjects=(), **kw):  # type: ignore[no-untyped-def]
        lines: list[dict[str, object]] = []
        tool = who.WhoIsIt(
            self.config,
            EventWriter(self.events),
            lambda _c: LiveEyeCamera(lambda: None, script),
            lambda _t: None,
            check_processes=False,
        )
        lock = CameraLock(self.tmp / "lock" / "camera.lock")
        assert tool.run(subjects, lines.append, lock=lock, **kw) == EXIT_OK
        assert lines[0] == {"state": "started"}
        return [line for line in lines[1:] if line != {"state": "alive"}]

    def store(self, subject: str) -> TemplateStore:
        key = DataKey.load(self.tmp / "keys" / "data.key")
        return TemplateStore(
            DataDir(self.tmp / "data", reserve_bytes=0, key=key).for_subject(subject)
        )


def _comes_back(person: int):  # type: ignore[no-untyped-def]
    return lambda t: Scene(person=None if 4.5 < t < 6.0 else person)


@pytest.fixture(scope="module")
def desk(tmp_path_factory: pytest.TempPathFactory) -> Desk:
    """Three saved eyes: both of one person, one of another. Saved with the tool itself."""
    desk = Desk(tmp_path_factory.mktemp("desk"))
    for subject, eye, person in ((A, "right", 7), (A, "left", 9), (B, "right", 8)):
        lines = desk.run(_comes_back(person), save=(subject, eye), seconds=12)
        saved = [line for line in lines if line["state"] == "saved"]
        assert [line["count"] for line in saved] == [1, 2], lines
        assert {(line["who"], line["eye"]) for line in saved} == {(subject, eye)}
        asked = {"state": "looking", "who": subject, "eye": eye}
        assert lines[0] == {**asked, "hint": "show"}
        assert {**asked, "hint": "no_eye"} in lines  # it went away in between
    return desk


def test_it_says_who_and_which_eye_and_forgets_the_one_before(desk: Desk) -> None:
    people = {0: 7, 1: 9, 2: 8, 3: 10}  # the last one is nobody we know

    def script(t: float) -> Scene:
        turn, moment = divmod(t, 3.0)
        return Scene(person=None if moment > 1.6 else people.get(int(turn)))

    lines = desk.run(script, (A, B), seconds=11.5)
    answers = [line for line in lines if line["state"] != "looking"]
    assert answers == [
        {"state": "known", "who": A, "eye": "right"},
        {"state": "known", "who": A, "eye": "left"},
        {"state": "known", "who": B, "eye": "right"},
        {"state": "stranger", "who": "", "eye": ""},
    ]
    assert set().union(*(line.keys() for line in lines)) == {"state", "who", "eye", "hint"}
    desk.events.seek(0)
    text = desk.events.read()
    assert "s001" not in text and "known" not in text and "verify_result" not in text


def test_the_wrong_eye_is_refused_and_the_right_one_is_still_taken(desk: Desk) -> None:
    """The first real person showed the same eye twice, and nobody noticed."""
    people = lambda t: Scene(person=9 if t < 5 else None if t < 6.5 else 7)  # noqa: E731
    lines = desk.run(people, save=(A, "right"), seconds=9.5)
    states = [(line["state"], line.get("reason", "")) for line in lines]
    refused = states.index(("refused", "saved_as_other_eye"))
    assert ("saved", "") in states[refused:]
    assert len(desk.store(A).names()) == 5


def test_nobody_is_filmed_without_a_saved_eye(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="saved eye"):
        Desk(tmp_path).run(only(), (A,))


def test_it_ends_when_nobody_reads_any_more(desk: Desk) -> None:
    def gone(_line: dict[str, object]) -> None:
        raise who.NobodyReads

    tool = who.WhoIsIt(
        desk.config,
        EventWriter(desk.events),
        lambda _c: LiveEyeCamera(lambda: None, only()),
        lambda _t: None,
        check_processes=False,
    )
    lock = CameraLock(desk.tmp / "lock" / "camera.lock")
    assert tool.run((A,), gone, lock=lock) == EXIT_OK  # no time limit was given


@pytest.mark.parametrize(
    "argv", [[], ["--subjects", "s001", "--save", "s001:left"], ["--save", "s001:middle"],
             ["--save", "Real Name:left"], ["--subjects", "s001", "--live-token", "short"]]
)  # fmt: skip
def test_wrong_arguments(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        who.main(argv)
    assert stop.value.code == 2


# --- the picture --------------------------------------------------------------------------------


def test_the_live_picture_needs_the_address_with_the_token(desk: Desk) -> None:
    from iriskey.camera.capture import CaptureManager
    from iriskey.camera.ownership import owned_camera
    from iriskey.core.bus import FrameBus

    camera = LiveEyeCamera(lambda: None, only())
    lock = CameraLock(desk.tmp / "lock" / "camera.lock")
    with owned_camera(camera, lock=lock, check_processes=False):
        manager = CaptureManager(camera, FrameBus())
        manager.start()
        view = live_view.LiveView(manager, "t" * 20, port=0)
        try:
            base = f"http://127.0.0.1:{view.port}/"
            with pytest.raises(urllib.error.HTTPError, match="404"):
                urllib.request.urlopen(base, timeout=5)  # noqa: S310 - our own address
            with urllib.request.urlopen(base + "t" * 20, timeout=5) as page:  # noqa: S310
                assert page.headers["Cache-Control"] == "no-store"
                assert b"--picture" in page.read(40) and b"\xff\xd8" in page.read(200)
            view.cover(True)  # alarm_live.py: nobody may see where the eye looks
            time.sleep(0.3)
            assert view.wait(-1) == (view._count, live_view.COVER)
            view.cover(False)
            time.sleep(0.3)
            assert view.wait(-1)[1] != live_view.COVER
        finally:
            view.close()
            manager.stop()
    with pytest.raises(ValueError, match="16"):
        live_view.LiveView(manager, "short")


def test_the_circle_is_drawn_on_the_eye() -> None:
    import cv2

    pixels = next(iter(LiveEye())).pixels
    jpeg = live_view.picture(pixels, (768.0, 432.0, 166.0, True))
    out = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR).astype(int)
    green = (out[..., 1] - out[..., 2] > 60) & (out[..., 1] - out[..., 0] > 60)
    ys, xs = np.nonzero(green)
    assert abs(xs.mean() - 384) < 6 and abs(ys.mean() - 216) < 6
    assert (xs.max() - xs.min()) == pytest.approx(166 * 768 / 1536, abs=8)


# --- the screen on the laptop -------------------------------------------------------------------

NAMES = {"s001": "First Person", "s002": "Second Person"}


@pytest.mark.parametrize(
    ("line", "big", "small"),
    [
        ({"state": "known", "who": A, "eye": "right"}, "First Person", "right eye"),
        ({"state": "known", "who": B, "eye": "left"}, "Second Person", "left eye"),
        ({"state": "known", "who": B, "eye": ""}, "Second Person", "which eye: not noted"),
        ({"state": "known", "who": "s009", "eye": "left"}, "s009", "left eye"),
        ({"state": "stranger"}, "Unknown", "I do not know this eye."),
        ({"state": "looking", "hint": "closer"}, "...", "Come closer."),
        (
            {"state": "looking", "hint": "show", "who": B, "eye": "left"},
            "Second Person, left eye",
            "Show your left eye now.",
        ),
        ({"state": "looking", "hint": "<b>"}, "...", ""),
    ],
)
def test_the_words_on_the_screen(line: dict[str, str], big: str, small: str) -> None:
    shown = screen.words(json.dumps(line), NAMES)
    assert (shown["big"], shown["small"]) == (big, small)


@pytest.mark.parametrize("junk", ["", "x", "[]", "3", '{"state": "alive"}', '{"a": 1}', "{" * 9000])
def test_other_lines_change_nothing(junk: str) -> None:
    assert screen.words(junk, NAMES) is None


def test_the_page_shows_the_newest_answer_only_at_its_secret_address() -> None:
    page = screen.Screen(NAMES, "http://127.0.0.1:1/x")
    said: list[str] = []
    try:
        line = json.dumps({"state": "known", "who": A, "eye": "right"})
        page.feed(line, said.append)
        page.feed(line, said.append)  # said once
        assert said == ["First Person, right eye"]
        page.feed('{"state": "started"}\n', said.append)
        with urllib.request.urlopen(page.url + "/state", timeout=5) as answer:  # noqa: S310
            state = json.load(answer)
        assert (state["big"], state["live"]) == ("First Person", 1)  # 1: load the picture now
        with urllib.request.urlopen(page.url, timeout=5) as answer:  # noqa: S310
            text = answer.read().decode()
        assert "http://127.0.0.1:1/x" in text and "First Person" not in text and "@" not in text
        with pytest.raises(urllib.error.HTTPError, match="404"):
            urllib.request.urlopen(page.url.rsplit("/", 1)[0] + "/", timeout=5)  # noqa: S310
    finally:
        page.close()


def test_the_screen_from_the_command_to_the_words(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    names = tmp_path / "names.json"
    names.write_text(json.dumps(NAMES), encoding="utf-8")
    pi = tmp_path / "pi.py"
    pi.write_text(
        "import json, sys\nassert len(sys.argv[1]) == 32\n"
        "print('noise')\nprint(json.dumps({'state': 'known', 'who': 's002', 'eye': 'left'}))\n",
        encoding="utf-8",
    )
    base = ["--names", str(names), "--no-browser", "--"]
    assert screen.main([*base, sys.executable, str(pi), "{token}"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Second Person, left eye"]
    for bad in ([*base, "ssh", "x"], ["--names", str(pi), "--", "{token}"]):
        with pytest.raises(SystemExit) as stop:
            screen.main(bad)
        assert stop.value.code == 2
