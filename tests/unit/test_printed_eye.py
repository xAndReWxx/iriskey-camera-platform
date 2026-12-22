"""S15-P2: the printed test eye: true size on the page, and right numbers from a picture of it.

Evidence: **synthetic** (``fixtures.page_view``). That a real print is dark in infrared is
measured on the rig (S15-P3).
"""

from __future__ import annotations

import importlib.util
import math
import re
import zlib
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("cv2")

from fixtures.page_view import H, Look, W, page_view  # noqa: E402
from iriskey.bench import printed_eye  # noqa: E402
from iriskey.bench.printed_eye import DPI, MARKS, draw, measure, reflection_mm  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("eye_page", REPO / "scripts" / "eye_page.py")
assert _spec is not None and _spec.loader is not None
eye_page = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(eye_page)

DOT = 25.4 / DPI  # mm


@pytest.fixture(scope="module")
def white() -> np.ndarray:
    return draw()


def _black_run_mm(line: np.ndarray, at: int) -> float:
    """Length of the black run through ``at``."""
    a = b = at
    while not line[a - 1]:
        a -= 1
    while not line[b + 1]:
        b += 1
    return (b - a + 1) * DOT


def test_the_eye_and_the_marks_have_their_true_size(white: np.ndarray) -> None:
    cy, cx = white.shape[0] // 2, white.shape[1] // 2
    assert _black_run_mm(white[cy], cx) == pytest.approx(4.0, abs=0.2)  # the pupil
    r = np.hypot(*np.meshgrid(*(((np.arange(n) + 0.5 - n / 2) * DOT) for n in white.shape[::-1])))
    ring = (r > 5.0) & (r < 9.0)
    assert float(r[ring & ~white].max()) == pytest.approx(11.7 / 2, abs=0.1)  # the iris
    x, y = MARKS[1]
    row, col = cy + round(y / DOT), cx + round(x / DOT)
    assert _black_run_mm(white[row], col) == pytest.approx(5.0, abs=0.1)


def test_the_ruler_has_a_line_every_millimetre(white: np.ndarray) -> None:
    row = white[white.shape[0] // 2 + round((printed_eye.RULER_Y + 1.0) / DOT)]
    black = np.flatnonzero(~row)
    starts = black[np.insert(np.diff(black) > 1, 0, True)]
    assert len(starts) == 51
    assert np.allclose(np.diff(starts) * DOT, 1.0, atol=0.06)
    assert (starts[-1] - starts[0]) * DOT == pytest.approx(50.0, abs=0.06)


def test_the_page_prints_in_true_size(white: np.ndarray) -> None:
    pdf = eye_page.make_pdf(white)
    box = re.search(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", pdf)
    assert box is not None
    assert [float(v) * 25.4 / 72 for v in box.groups()] == pytest.approx([210, 297], abs=0.01)
    assert b"/PrintScaling /None" in pdf  # no "fit to page"
    place = re.search(rb"q ([\d.]+) 0 0 ([\d.]+) ([\d.]+) ([\d.]+) cm /Eye Do Q", pdf)
    assert place is not None
    width, height, left, bottom = (float(v) * 25.4 / 72 for v in place.groups())
    assert (width, height) == pytest.approx((white.shape[1] * DOT, white.shape[0] * DOT), abs=0.001)
    assert left > 10 and bottom > 10 and left + width < 200  # inside what a printer reaches
    line = re.search(rb"([\d.]+) ([\d.]+) m ([\d.]+) \2 l S", pdf)
    assert line is not None
    assert (float(line[3]) - float(line[1])) * 25.4 / 72 == pytest.approx(100.0, abs=0.001)


def _image(pdf: bytes, shape: tuple[int, int]) -> np.ndarray:
    head = re.search(rb"/Subtype /Image.*?/Length (\d+) >>\nstream\n", pdf, re.DOTALL)
    assert head is not None
    raw = zlib.decompress(pdf[head.end() : head.end() + int(head[1])])
    rows = np.frombuffer(raw, np.uint8).reshape(shape[0], -1)
    return np.unpackbits(rows, axis=1)[:, : shape[1]].astype(bool)


def test_the_page_in_the_repo_is_the_one_the_script_makes(white: np.ndarray) -> None:
    saved = (REPO / "docs" / "targets" / "eye-page.pdf").read_bytes()
    assert np.array_equal(_image(saved, white.shape), white)
    assert eye_page.page_content(printed_eye.figure_size_mm(white)) in saved


def test_the_script_writes_only_pdf_files(tmp_path: Path) -> None:
    assert eye_page.main(["--out", str(tmp_path / "page.pdf")]) == 0
    assert (tmp_path / "page.pdf").read_bytes().startswith(b"%PDF-1.6")
    with pytest.raises(SystemExit):
        eye_page.main(["--out", str(tmp_path / "page.png")])


# --- measuring a picture of the page ------------------------------------------------------------


@pytest.mark.parametrize(
    "look",
    [
        Look(),
        Look(px_per_mm=16.12),  # about 11 cm
        Look(turned=8, dx=60, dy=-40),
        Look(turned=180),
        Look(slope=0.6),
        Look(noise=8),
    ],
)
def test_scale_contrast_and_sharpness_are_measured(look: Look) -> None:
    seen = measure(page_view(look))
    assert seen is not None
    assert seen.px_per_mm == pytest.approx(look.px_per_mm, rel=0.003)
    assert seen.tilt_deg < 2.0
    assert seen.toner_dark > 0.9
    assert seen.iris_contrast == pytest.approx(0.19, abs=0.02)  # not raised by noise
    assert seen.edge_px == pytest.approx(1.1, abs=0.2)
    assert seen.overexposed < 0.01


def test_the_numbers_get_worse_when_the_picture_does() -> None:
    sharp, soft, very_soft = (measure(page_view(Look(blur=b))) for b in (0.8, 2.0, 4.0))
    assert sharp and soft and very_soft
    assert sharp.edge_px < soft.edge_px < very_soft.edge_px  # type: ignore[operator]
    assert soft.edge_px == pytest.approx(2.1, abs=0.2)
    assert sharp.iris_contrast > soft.iris_contrast > very_soft.iris_contrast
    near = measure(page_view(Look(px_per_mm=16.12)))
    assert near is not None and near.edge_mm < sharp.edge_mm  # type: ignore[operator]


def test_uneven_light_tilt_and_too_much_light_are_seen() -> None:
    uneven = measure(page_view(Look(slope=0.6)))
    assert uneven is not None
    assert uneven.evenness < 0.8 and uneven.side_ratio < 0.8  # darker on the left
    even = measure(page_view())
    assert even is not None and even.evenness > 0.97
    tilted = measure(page_view(Look(tilt=12)))
    assert tilted is not None and tilted.tilt_deg == pytest.approx(12, abs=1.5)
    burnt = measure(page_view(Look(level=330)))
    assert burnt is not None and burnt.overexposed > 0.8


def test_the_place_of_the_page_is_known() -> None:
    seen = measure(page_view(Look(dx=71, dy=-28.4)))  # the eye 5 mm to the right, 2 mm up
    assert seen is not None
    assert seen.offset_mm == pytest.approx((-5.0, 2.0), abs=0.1)


@pytest.mark.parametrize(
    "picture",
    [
        np.zeros((H, W), np.uint8),
        np.full((H, W), 180, np.uint8),
        np.random.default_rng(3).integers(0, 255, (H, W)).astype(np.uint8),
        page_view(Look(level=8)),  # too dark
        page_view(Look(ink=0.8)),  # ink that infrared does not see
        page_view(Look(dx=500)),  # two marks outside the picture
    ],
)
def test_without_the_whole_page_there_are_no_numbers(picture: np.ndarray) -> None:
    assert measure(picture) is None


def test_the_program_finds_the_printed_pupil_too() -> None:
    from iriskey.modules.eye import make_detector

    found = make_detector({}).detect(page_view())
    assert found is not None
    assert math.hypot(found.cx - W / 2, found.cy - H / 2) < 3
    assert found.diameter / 14.19 == pytest.approx(4.0, abs=0.25)


def test_a_lamp_close_to_the_camera_is_reflected_inside_the_pupil() -> None:
    assert reflection_mm(0) == 0
    assert reflection_mm(20) < 1.5 < 2.0 < reflection_mm(35) < 11.7 / 2
    with pytest.raises(ValueError, match="angle"):
        reflection_mm(95)
