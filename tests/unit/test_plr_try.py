"""The tool that measures the reaction of the pupil (P8-T3), with a drawn eye, a drawn print and a
fake pin. Evidence: synthetic."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("cv2")

from fixtures.live_eye import REFLEX, LiveEyeCamera, Scene, only  # noqa: E402
from iriskey.app.config import parse_config  # noqa: E402
from iriskey.app.exit_codes import EXIT_OK  # noqa: E402
from iriskey.app.runner import UsageError  # noqa: E402
from iriskey.camera.ownership import CameraLock  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.gpio.fake import FakeGpio  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import plr_try as tool  # noqa: E402
import who_screen as screen  # noqa: E402

LED = 27


def _config(tmp_path: Path, **stimulus: object):  # type: ignore[no-untyped-def]
    return parse_config(
        {
            "profile": "eye-60",
            "still_profile": None,
            "reserve_mb": 0,
            "data_dir": str(tmp_path / "data"),
            "keys_dir": str(tmp_path / "keys"),
            "stimulus": {"wiring_confirmed": True, "flash_ms": 200, **stimulus},
        }
    )


def _measure(tmp_path: Path, scene: Scene, kind: str, count: int):  # type: ignore[no-untyped-def]
    pin = FakeGpio()
    tmp_path.mkdir()

    def lit() -> int | None:
        times = [ns for number, level, ns in pin.log if number == LED and level]
        return times[-1] if times else None

    said: list[dict[str, object]] = []
    rows: list[dict[str, object]] = []
    command = tool.PlrTry(
        _config(tmp_path),
        EventWriter((tmp_path / "events").open("w", encoding="ascii")),
        lambda _c: LiveEyeCamera(lit, only(**vars(scene))),
        lambda _t: None,
        gpio=lambda: pin,
        check_processes=False,
    )
    lock = CameraLock(tmp_path / "lock" / "camera.lock")
    code = command.measure(kind, count, said.append, write=rows.append, rest_s=2.0, lock=lock)
    assert code == EXIT_OK and pin.levels[LED] is False and not pin.claimed
    assert {number for number, _, _ in pin.log} == {LED}
    return [s for s in said if s["state"] == "reaction"], rows


def test_a_drawn_eye_reacts_and_a_print_does_not(tmp_path: Path) -> None:
    said, rows = _measure(tmp_path / "eye", Scene(), "eye", 2)
    want = 100 * REFLEX.ca / REFLEX.bpd
    assert [s["n"] for s in said] == [1, 2] and all(s["of"] == 2 for s in said)
    for one in said:
        assert one["percent"] == pytest.approx(want, abs=3)
        assert 100 < one["after_ms"] < 600  # type: ignore[operator]
    fake, more = _measure(tmp_path / "print", Scene(reflex=False), "photo", 1)
    assert fake[0]["percent"] <= 2  # type: ignore[operator]
    out = tool.summary([*rows, *more])
    assert out["eye"]["usable"] == 2 and out["photo"]["flashes"] == 1  # type: ignore[index]
    assert out["photo"]["ca_bpd"]["max"] < out["eye"]["ca_bpd"]["min"] / 3  # type: ignore[index]
    # the numbers can be judged again: times and sizes, no picture
    row = json.loads(json.dumps(rows[0]))
    assert len(row["ms"]) == len(row["mm"]) > 100 and min(row["ms"]) < -500 < 3900 < max(row["ms"])
    text = (tmp_path / "eye" / "events").read_text(encoding="ascii")
    assert "percent" not in text and "ca_bpd" not in text


def test_the_led_stays_dark_until_the_wiring_is_confirmed(tmp_path: Path) -> None:
    def never() -> FakeGpio:
        raise AssertionError("the pin was touched")

    command = tool.PlrTry(
        _config(tmp_path, wiring_confirmed=False),
        EventWriter((tmp_path / "events").open("w", encoding="ascii")),
        lambda _c: LiveEyeCamera(lambda: None),
        lambda _t: None,
        gpio=never,
        check_processes=False,
    )
    with pytest.raises(UsageError, match="wiring"):
        command.measure("eye", 1, lambda _s: None)


@pytest.mark.parametrize(
    ("line", "big", "words"),
    [
        (
            {"n": 3, "of": 10, "percent": 14, "after_ms": 260},
            "14 %",
            "Flash 3 of 10. The pupil got 14 percent smaller after 0.26 seconds.",
        ),
        (
            {"n": 1, "of": 2, "percent": 0, "after_ms": 40},
            "0 %",
            "Flash 1 of 2. The pupil got 0 percent smaller.",
        ),
        (
            {"n": 1, "of": 2, "why": "pictures were lost"},
            "Again",
            "Flash 1 of 2. Not usable: pictures were lost.",
        ),
    ],
)
def test_the_screen_says_what_the_pupil_did(line: dict, big: str, words: str) -> None:
    shown = screen.words(json.dumps({"state": "reaction", **line}), {})
    assert shown is not None and shown["big"] == big
    assert shown["small"] == words == screen.spoken(shown)
