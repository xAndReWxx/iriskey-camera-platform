"""S15-T3, S15-T4: the script that asks "which eye?" on sealed recordings. Evidence: synthetic
(drawn eyes, two in one picture)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.synth_eye import EyeParams, make_eye  # noqa: E402
from iriskey.bench.two_eyes import LEFT, RIGHT  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.core.recording import ReplayWriter  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402
from iriskey.sinks.datadir import DataDir  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "two_eyes.py"
W, H = 1400, 480
PERSON_LEFT, PERSON_RIGHT = 11, 12  # seeds of the two irises
BLANK = None


def _load():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("two_eyes_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["two_eyes_script"] = module
    spec.loader.exec_module(module)
    return module


def _half(iris: int | None, take: int) -> np.ndarray:
    if iris is None:
        return np.full((H, W // 2), 150, np.uint8)
    y, _ = make_eye(
        EyeParams(
            width=W // 2,
            height=H,
            pupil_center=(350.0 + take % 5, 240.0),
            pupil_axes=(56.0 + take % 3, 56.0 + take % 3),
            iris_pattern=iris,
            iris_texture=14.0,
            seed=1000 * iris + take,
            iris_rotation=0.5 * (take % 3),
        )
    )
    return y


def _record(
    root: Path, key: DataKey, name: str, pictures: list[tuple[int | None, int | None]], first: int
) -> None:  # noqa: E501
    with ReplayWriter(root / name, width=W, height=H, fps=30.0, data_root=root, key=key) as writer:
        for n, (left, right) in enumerate(pictures):
            y = np.hstack([_half(left, first + n), _half(right, first + n)])
            writer.write(Frame(index=n, sensor_ts_ns=1_000 + n * 33_333_333, pixels=y))


@pytest.fixture(scope="module")
def world(tmp_path_factory):  # type: ignore[no-untyped-def]
    base = tmp_path_factory.mktemp("two-eyes")
    create_secret_file(base / "keys" / "data.key")
    key = DataKey.load(base / "keys" / "data.key")
    (base / "data").mkdir(mode=0o700)
    subject = DataDir(base / "data", reserve_bytes=0, key=key).for_subject("s001")
    pair = (PERSON_LEFT, PERSON_RIGHT)
    for r in range(2):  # the last picture shows one eye only, at its usual place
        _record(subject.root, key, f"burst-both-{r}", [pair] * 4 + [(PERSON_LEFT, BLANK)], 10 * r)
    _record(subject.root, key, "burst-one-0", [(BLANK, PERSON_RIGHT)] * 3, 50)
    config = base / "iriskey.yaml"
    text = {"data_dir": str(base / "data"), "keys_dir": str(base / "keys"), "reserve_mb": 0}
    config.write_text(json.dumps(text), encoding="utf-8")
    return config, base


def _run(world, capsys, *extra: str) -> tuple[int, str, str]:  # type: ignore[no-untyped-def]
    config, _ = world
    argv = ["--config", str(config), "--subject", "s001", "--jobs", "1", *extra]
    code = _load().main(argv)
    out, err = capsys.readouterr()
    return code, out, err


def test_two_drawn_eyes_are_told_apart(world, capsys) -> None:  # type: ignore[no-untyped-def]
    code, out, err = _run(world, capsys, "--recordings", "burst-both", "burst-one")
    assert (code, err) == (0, "")
    report = json.loads(out)
    assert report["evidence"] == "replay"
    assert [r["pictures"] for r in report["recordings"]] == [5, 5, 3]
    assert [r["both_eyes"] for r in report["recordings"]] == [4, 4, 0]
    assert report["takes"] == {LEFT: 2, RIGHT: 2, "eye_not_noted": 1}
    assert report["place_unknown"] == 0
    assert report["no_take"] == {}
    one_code, two_codes = report["two_entries"]  # three stored codes need three recordings
    assert LEFT not in two_codes and "eye_not_noted" in two_codes  # nothing left to test them on
    assert one_code[LEFT]["accepted"] == one_code[RIGHT]["accepted"] == 1.0
    assert one_code[LEFT]["wrong_eye"]["takes"] == one_code[RIGHT]["wrong_eye"]["takes"] == 0
    assert one_code["eye_not_noted"]["answers"][RIGHT] == 1.0
    assert "saved_eye" not in report  # nobody is enrolled here
    text = out + err
    assert "burst" not in text and "s001" not in text and str(world[1]) not in text


def test_a_name_that_fits_nothing_or_twice_is_refused(world, capsys) -> None:  # type: ignore[no-untyped-def]
    code, out, err = _run(world, capsys, "--recordings", "burst-2")
    assert (code, out) == (2, "") and "no (new) recording" in err
    code, out, err = _run(world, capsys, "--recordings", "burst-both", "burst-both-1")
    assert (code, out) == (2, "") and "no (new) recording" in err
    code, out, err = _run(world, capsys, "--recordings", "../s001/burst-both")
    assert (code, out) == (2, "")


def test_the_place_says_which_eye_never_the_comparison() -> None:
    m = _load()
    look = lambda n, x: m.Look(n, x, None)  # noqa: E731
    pictures = [
        [look(0, 400.0), look(0, 1100.0)],
        [look(1, 430.0)],  # close to the left place
        [look(2, 1000.0)],  # close to the right place
        [look(3, 750.0)],  # in the middle: nobody knows
        [look(8, 1000.0)],  # the person moved: now this is the left place
        [],
    ]
    seen = m.Seen({}, [(0, 400.0, 1100.0), (7, 980.0, 1680.0)], pictures)
    groups, skipped = m.by_place(seen)
    assert [x.n for x in groups[LEFT]] == [0, 1, 8]
    assert [x.n for x in groups[RIGHT]] == [0, 2]
    assert skipped == 1
    groups, skipped = m.by_place(m.Seen({}, [], pictures))  # never both eyes: nobody knows
    assert [x.n for x in groups[None]] == [1, 2, 3, 8] and skipped == 1


def test_an_eye_without_a_good_picture_is_counted() -> None:
    """Review 2026-12-25: the worst failure of all left no trace in the result."""
    m = _load()
    seen = m.Seen({}, [(0, 400.0, 1100.0)], [[], []])  # both eyes were there, none was good
    out, takes, codes = m.report([seen], 0.32)
    assert (takes, codes) == ([], [])
    assert out["no_take"] == {LEFT: {"no_good_picture": 1}, RIGHT: {"no_good_picture": 1}}
    out, _, _ = m.report([m.Seen({}, [], [])], 0.32)  # no eye at all
    assert out["no_take"] == {"eye_not_noted": {"no_good_picture": 1}}


@pytest.mark.parametrize(
    ("good", "expected"),
    [
        (1, ["too_few_pictures"]),
        (5, ["code"]),
        (7, ["code"]),  # two pictures left over are not a failed try
        (8, ["code", "code"]),
        (11, ["code", "code"]),
    ],
)
def test_pictures_left_over_are_no_failed_try(good, expected, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    m = _load()
    looks = [m.Look(n, 0.0, None) for n in range(good)]
    monkeypatch.setattr(m, "most_typical", lambda group: ("code", None))
    assert list(m.takes_of(looks)) == expected
    monkeypatch.setattr(m, "most_typical", lambda group: None)
    assert "code" not in list(m.takes_of(looks))


def test_only_two_eyes_of_one_face_are_a_pair() -> None:
    m = _load()
    eye = (400.0, 500.0, 150.0)
    assert m.are_pair([eye, (1070.0, 520.0, 145.0)])
    assert not m.are_pair([eye])
    assert not m.are_pair([eye, (1070.0, 520.0, 80.0)])  # half the size: a false spot
    assert not m.are_pair([eye, (1500.0, 520.0, 145.0)])  # 7 iris widths away
    assert not m.are_pair([eye, (1070.0, 900.0, 145.0)])  # far too low


def test_three_dark_spots_are_no_pair_of_eyes() -> None:
    m = _load()

    class Spots:
        def detect(self, y, region=None):  # type: ignore[no-untyped-def]
            x = 1000 if region is None else region[0] + 100
            return type("P", (), {"cx": float(x)})()

    assert m.eyes_in(np.zeros((480, 2304), np.uint8), Spots()) == []
