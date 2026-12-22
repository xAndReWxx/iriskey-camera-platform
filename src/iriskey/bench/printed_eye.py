"""A drawn eye for a printed page, and what a picture of that page says about the set-up
(S15-P2 and S15-P3). Numbers only (A15): no frames are stored.

The eye is **drawn by this file** (iris 11.7 mm, pupil 4 mm); it is nobody's eye. Around it
are four round marks at known places, a ruler and white paper. Everything is given in
millimetres from the centre of the eye, x to the right and y down.

``draw`` makes the picture for the printer: pure black and white dots, because a printer
driver turns grey into its own coarse pattern. The dots of the iris are ``DOT_MM`` large, about
one camera pixel at 12.5 cm, so the camera sees grey.

``measure`` finds the marks in a camera picture. From them it knows where every point of
the page is, also when the page is a little tilted, and measures:

- ``px_per_mm`` at the eye, and the ``tilt_deg`` of the page;
- ``edge_px``: blur of the pupil edge as the sigma of a Gaussian. ``edge_mm`` is the same on
  the page: use this one to compare two distances, because it says how fine a detail can be;
- ``iris_contrast``: how strongly the drawn iris pattern arrives, compared with the
  brightness of the iris. Noise does not raise it, because only the known pattern counts;
- ``evenness``: darkest / brightest of six places on white paper around the eye;
- ``overexposed``: share of the pixels between the marks that are (nearly) white;
- ``toner_dark``: 1 - black / paper. Near 0 means the ink is invisible in this light.

**Limits.** Paper is flat and matt. It shows no reflection on the cornea and no shadow of
lashes or nose, so these numbers compare lamp places; they do not promise a good iris
picture of a real eye. ``reflection_mm`` calculates where a lamp is reflected on a cornea.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import cv2
import numpy as np

from iriskey.bench.focus import IRIS_MM

PUPIL_MM = 4.0
MARK_MM = 5.0
HOLE_MM = 2.0  # the mark at the top left has a white hole: it shows which way is up
MARKS = ((-30.0, -18.0), (30.0, -18.0), (30.0, 18.0), (-30.0, 18.0))  # from top left, clockwise
PAPER = ((-24.0, -10.0), (0.0, -14.0), (24.0, -10.0), (-24.0, 6.0), (24.0, 6.0), (0.0, 21.0))
PAPER_HALF_MM = 1.5
RULER_MM = 25  # the ruler goes from -25 to +25 mm
RULER_Y = 11.0
FIGURE_MM = (76.0, 52.0)  # width, height of the drawn picture

DPI = 600
DOT_MM = 25.4 / 300  # the smallest dot: 2 x 2 printer dots, a laser prints it reliably
IRIS_GREY = 0.55  # share of white in the iris
IRIS_SWING = 0.13  # standard deviation of the pattern around it
PATTERN_SEED = 15

WHITE_LEVEL = 250  # this bright or brighter: no detail left
MIN_PAPER_LEVEL = 12.0  # darker: nothing to measure
PX_PER_MM = (7.0, 26.0)  # what the marks may look like (about 7 to 25 cm)
SMALL = 4  # the marks are searched in a picture 1/4 of the size

CORNEA_MM = 7.8  # radius of a normal cornea


# --- drawing ---------------------------------------------------------------------------------


def iris_pattern(r_mm: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """The drawn pattern: waves around and across the iris, mean about 0, deviation about 1."""
    rng = np.random.default_rng(PATTERN_SEED)
    rho = (r_mm - PUPIL_MM / 2) / (IRIS_MM / 2 - PUPIL_MM / 2)
    out = np.zeros(np.broadcast(r_mm, theta).shape, dtype=np.float32)
    waves = 24
    for _ in range(waves):
        around = int(rng.integers(3, 36))
        across = float(rng.uniform(0.3, 2.5))
        phase = float(rng.uniform(0, 2 * math.pi))
        out += np.cos(around * theta + 2 * math.pi * across * rho + phase).astype(np.float32)
    return out / math.sqrt(waves / 2)


def _dots(share_of_white: np.ndarray) -> np.ndarray:
    """Black and white dots that look like this grey (Floyd-Steinberg)."""
    img = share_of_white.astype(np.float64).copy()
    h, w = img.shape
    out = np.zeros((h, w), dtype=bool)
    for y in range(h):
        row = img[y]
        for x in range(w):
            white = row[x] >= 0.5
            out[y, x] = white
            error = row[x] - (1.0 if white else 0.0)
            if x + 1 < w:
                row[x + 1] += error * 7 / 16
            if y + 1 < h:
                below = img[y + 1]
                if x > 0:
                    below[x - 1] += error * 3 / 16
                below[x] += error * 5 / 16
                if x + 1 < w:
                    below[x + 1] += error * 1 / 16
    return out


def _grid(shape: tuple[int, int], step_mm: float) -> tuple[np.ndarray, np.ndarray]:
    """x and y (mm from the middle) of every dot of a picture of this shape."""
    rows, cols = shape
    xs = (np.arange(cols) + 0.5 - cols / 2) * step_mm
    ys = (np.arange(rows) + 0.5 - rows / 2) * step_mm
    x, y = np.meshgrid(xs, ys)
    return x, y


def draw() -> np.ndarray:
    """The figure as printer dots (``DPI``): True = white paper, False = black. The eye is
    in the middle; the size is ``FIGURE_MM`` (rounded to whole dots)."""
    x, y = _grid((round(FIGURE_MM[1] / DOT_MM), round(FIGURE_MM[0] / DOT_MM)), DOT_MM)
    r = np.hypot(x, y)
    white = np.ones(x.shape, dtype=bool)
    iris = r <= IRIS_MM / 2
    tone = IRIS_GREY + IRIS_SWING * iris_pattern(r, np.arctan2(y, x))
    box = np.argwhere(iris)
    (y0, x0), (y1, x1) = box.min(axis=0), box.max(axis=0) + 1
    part = (slice(y0, y1), slice(x0, x1))
    white[part] = np.where(iris[part], _dots(np.clip(tone[part], 0.0, 1.0)), True)

    scale = round(DOT_MM * DPI / 25.4)
    white = np.repeat(np.repeat(white, scale, axis=0), scale, axis=1)
    x, y = _grid(white.shape, DOT_MM / scale)  # the edges use the full resolution
    white &= np.hypot(x, y) > PUPIL_MM / 2
    for i, (mx, my) in enumerate(MARKS):
        distance = np.hypot(x - mx, y - my)
        black = distance <= MARK_MM / 2
        if i == 0:
            black &= distance > HOLE_MM / 2
        white &= ~black
    for mm in range(-RULER_MM, RULER_MM + 1):
        length = 3.0 if mm % 10 == 0 else 2.2 if mm % 5 == 0 else 1.4
        white &= ~((np.abs(x - mm) <= 0.09) & (y >= RULER_Y) & (y <= RULER_Y + length))
    white &= ~((np.abs(x) <= RULER_MM + 0.09) & (np.abs(y - RULER_Y) <= 0.09))
    return white


def figure_size_mm(white: np.ndarray) -> tuple[float, float]:
    h, w = white.shape
    return w * 25.4 / DPI, h * 25.4 / DPI


# --- measuring -------------------------------------------------------------------------------


@dataclass(frozen=True)
class PageView:
    """One camera picture of the page, in numbers."""

    px_per_mm: float
    tilt_deg: float
    offset_mm: tuple[float, float]  # the middle of the picture, seen from the eye
    paper: float  # grey level of white paper
    evenness: float  # darkest / brightest place on the paper, 1 = even
    side_ratio: float  # left / right paper
    toner_dark: float
    iris_level: float
    iris_contrast: float
    edge_px: float | None
    edge_mm: float | None
    overexposed: float  # 0..1

    def report(self) -> dict[str, object]:
        def short(value: object) -> object:
            if isinstance(value, tuple):
                return [short(v) for v in value]
            return round(value, 4) if isinstance(value, float) else value

        return {key: short(value) for key, value in asdict(self).items()}


def reflection_mm(lamp_angle_deg: float) -> float:
    """Where a far lamp is reflected on the cornea, in mm from the middle of the pupil, when
    the eye looks into the camera (**calculated** for a round cornea of 7.8 mm). Below about
    2 mm the reflection is inside the pupil and hides nothing of the iris."""
    if not 0 <= lamp_angle_deg < 90:
        raise ValueError("the lamp angle must be 0..90 degrees")
    return CORNEA_MM * math.sin(math.radians(lamp_angle_deg / 2))


def find_marks(y: np.ndarray) -> np.ndarray | None:
    """The centres of the four marks (4 x 2, pixels, order of ``MARKS``), or None."""
    h, w = y.shape
    small = cv2.resize(y, (w // SMALL, h // SMALL), interpolation=cv2.INTER_AREA)
    reach = int(1.3 * MARK_MM * PX_PER_MM[1] / SMALL) | 1
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (reach, reach))
    paper = cv2.morphologyEx(small, cv2.MORPH_CLOSE, disc).astype(np.float32)
    dark = (small < 0.5 * paper) & (paper >= MIN_PAPER_LEVEL)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(dark.astype(np.uint8))
    low, high = (MARK_MM * v / SMALL for v in PX_PER_MM)
    spots: list[tuple[float, float, float, bool]] = []  # x, y, diameter, has a hole
    for i in range(1, count):
        left, top, bw, bh, area = (int(v) for v in stats[i])
        size = max(bw, bh)
        if not 0.8 * low <= size <= 1.2 * high or min(bw, bh) < 0.6 * size:
            continue
        shape = (labels[top : top + bh, left : left + bw] == i).astype(np.uint8)
        outlines, _ = cv2.findContours(shape, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        whole = np.zeros_like(shape)
        cv2.drawContours(whole, outlines, -1, 1, -1)
        filled = int(whole.sum())
        if filled < 0.65 * math.pi / 4 * bw * bh or left == 0 or top == 0:
            continue
        place = _centre(y, (left + bw / 2) * SMALL, (top + bh / 2) * SMALL, size * SMALL)
        if place is not None:
            spots.append((*place, size * SMALL, area < 0.96 * filled))
    return _corners(spots)


def _centre(y: np.ndarray, cx: float, cy: float, size: float) -> tuple[float, float] | None:
    """The middle of a dark spot in the full picture."""
    half = int(0.75 * size) + 2
    x0, y0 = max(0, int(cx) - half), max(0, int(cy) - half)
    part = y[y0 : int(cy) + half + 1, x0 : int(cx) + half + 1].astype(np.float32)
    dark, bright = np.percentile(part, [10, 90])
    if bright - dark < 4:
        return None
    spot = (part < (dark + bright) / 2).astype(np.uint8)
    m = cv2.moments(spot, binaryImage=True)
    if m["m00"] <= 0:
        return None
    return x0 + m["m10"] / m["m00"], y0 + m["m01"] / m["m00"]


def _corners(spots: list[tuple[float, float, float, bool]]) -> np.ndarray | None:
    """Four spots that lie like ``MARKS``, starting at the one with the hole."""
    wide, high = MARKS[1][0] - MARKS[0][0], MARKS[3][1] - MARKS[0][1]
    best: tuple[float, np.ndarray] | None = None
    for a, first in enumerate(spots):
        if not first[3]:
            continue
        p = np.array(first[:2])
        others = [s for i, s in enumerate(spots) if i != a]
        for right in others:
            across = np.array(right[:2]) - p
            unit = float(np.hypot(*across)) / wide  # px per mm
            if not PX_PER_MM[0] <= unit <= PX_PER_MM[1]:
                continue
            for below in others:
                down = np.array(below[:2]) - p
                turned = float(across[0] * down[1] - across[1] * down[0])
                length = float(np.hypot(*down))
                if below is right or not 0.8 <= length / high / unit <= 1.25:
                    continue
                if turned < 0.9 * unit * wide * length:  # not a right angle, or a mirror image
                    continue
                want = p + across + down
                for last in others:
                    if last is right or last is below:
                        continue
                    miss = float(np.hypot(*(np.array(last[:2]) - want))) / unit
                    sizes = [s[2] for s in (first, right, below, last)]
                    if miss > 5.0 or max(sizes) > 1.4 * min(sizes):
                        continue
                    if best is None or miss < best[0]:
                        corners = np.array([first[:2], right[:2], last[:2], below[:2]])
                        best = miss, corners
    return None if best is None else best[1]


def _sample(y: np.ndarray, page: np.ndarray, x_mm: np.ndarray, y_mm: np.ndarray) -> np.ndarray:
    """Grey levels at places on the page (``page``: millimetres to pixels)."""
    w = page[2, 0] * x_mm + page[2, 1] * y_mm + page[2, 2]
    u = (page[0, 0] * x_mm + page[0, 1] * y_mm + page[0, 2]) / w
    v = (page[1, 0] * x_mm + page[1, 1] * y_mm + page[1, 2]) / w
    grey = cv2.remap(y, u.astype(np.float32), v.astype(np.float32), cv2.INTER_LINEAR, borderValue=0)
    return grey.astype(np.float32)


def measure(y: np.ndarray) -> PageView | None:
    """What this picture (8 bit grey) says about the set-up; None: the page was not found."""
    corners = find_marks(y)
    if corners is None:
        return None
    page = cv2.getPerspectiveTransform(
        np.array(MARKS, dtype=np.float32), corners.astype(np.float32)
    )
    # Scale and tilt at the eye: how a tiny step on the page moves in the picture.
    cx, cy, w = page[0, 2] / page[2, 2], page[1, 2] / page[2, 2], page[2, 2]
    step = np.array(
        [
            [page[0, 0] - cx * page[2, 0], page[0, 1] - cx * page[2, 1]],
            [page[1, 0] - cy * page[2, 0], page[1, 1] - cy * page[2, 1]],
        ]
    )
    long, short = np.linalg.svd(step / w, compute_uv=False)
    px_per_mm = float(math.sqrt(long * short))
    middle = np.linalg.inv(page) @ np.array([y.shape[1] / 2, y.shape[0] / 2, 1.0])

    side = np.arange(-PAPER_HALF_MM, PAPER_HALF_MM + 0.01, 0.25)
    gx, gy = np.meshgrid(side, side)
    paper = [float(np.median(_sample(y, page, gx + px, gy + py))) for px, py in PAPER]
    level = float(np.median(paper))
    if level < MIN_PAPER_LEVEL:
        return None
    left, right = (paper[0] + paper[3]) / 2, (paper[2] + paper[4]) / 2

    theta = np.linspace(0, 2 * math.pi, 720, endpoint=False)
    radius = np.arange(0.1, 1.2, 0.1)
    t, r = np.meshgrid(theta, radius)
    black = float(np.median(_sample(y, page, r * np.cos(t), r * np.sin(t))))
    iris_level, contrast = _iris(y, page, theta)
    edge_px = _edge(y, page, theta[::4], px_per_mm)

    area = np.zeros(y.shape, np.uint8)
    cv2.fillConvexPoly(area, np.rint(corners).astype(np.int32), 1)
    white = int(np.count_nonzero(y[area > 0] >= WHITE_LEVEL))
    return PageView(
        px_per_mm=px_per_mm,
        tilt_deg=math.degrees(math.acos(min(1.0, float(short / long)))),
        offset_mm=(float(middle[0] / middle[2]), float(middle[1] / middle[2])),
        paper=level,
        evenness=min(paper) / max(paper),
        side_ratio=left / max(right, 1e-6),
        toner_dark=1.0 - black / level,
        iris_level=iris_level,
        iris_contrast=contrast,
        edge_px=edge_px,
        edge_mm=None if edge_px is None else edge_px / px_per_mm,
        overexposed=white / max(1, int(area.sum())),
    )


def _iris(y: np.ndarray, page: np.ndarray, theta: np.ndarray) -> tuple[float, float]:
    """(brightness, contrast of the drawn pattern) of the iris."""
    radius = np.arange(PUPIL_MM / 2 + 0.6, IRIS_MM / 2 - 0.5, 0.1)
    t, r = np.meshgrid(theta, radius)
    seen = _sample(y, page, r * np.cos(t), r * np.sin(t))
    level = float(seen.mean())
    known = iris_pattern(r, t)
    known = known - known.mean()
    # Uneven light changes slowly around the eye: take it out before comparing.
    flat = np.stack([np.ones_like(t), np.cos(t), np.sin(t), r], axis=-1).reshape(-1, 4)
    fit, *_ = np.linalg.lstsq(flat, seen.reshape(-1), rcond=None)
    rest = seen - (flat @ fit).reshape(seen.shape)
    swing = float((rest * known).sum() / (known * known).sum())
    return level, swing / max(level, 1e-6)


def _edge(y: np.ndarray, page: np.ndarray, theta: np.ndarray, px_per_mm: float) -> float | None:
    """Blur of the pupil edge (sigma, pixels): the edge in every direction, moved to the same
    place and averaged, so the dots of the print and the noise cancel out."""
    step = 0.02
    radius = np.arange(0.8, PUPIL_MM / 2 + 1.2, step)
    r, t = np.meshgrid(radius, theta)
    rays = _sample(y, page, r * np.cos(t), r * np.sin(t))
    smooth = cv2.blur(rays, (max(3, round(0.3 / step)), 1))
    inside = float(np.median(rays[:, radius < 1.2]))
    outside = float(np.median(rays[:, radius > PUPIL_MM / 2 + 0.7]))
    if outside - inside < 6:
        return None
    middle = (inside + outside) / 2
    place = radius[np.argmax(smooth >= middle, axis=1)]
    around = np.stack([f(k * theta) for k in (1, 2) for f in (np.cos, np.sin)], axis=-1)
    design = np.column_stack([np.ones_like(theta), around])
    good = np.abs(place - np.median(place)) < 0.4
    if good.sum() < len(theta) / 2:
        return None
    fit, *_ = np.linalg.lstsq(design[good], place[good], rcond=None)
    where = design @ fit
    offset = np.arange(-0.8, 0.81, step)
    moved = np.array(
        [np.interp(offset + p, radius, ray) for p, ray in zip(where, rays, strict=True)]
    )
    profile = moved.mean(axis=0)
    low, high = float(profile[:10].mean()), float(profile[-10:].mean())
    if high - low < 6:
        return None
    share = np.maximum.accumulate((profile - low) / (high - low))
    first, last = (float(offset[np.argmax(share >= v)]) for v in (0.16, 0.84))
    return (last - first) / 2 * px_per_mm
