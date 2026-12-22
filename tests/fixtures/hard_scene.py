"""Drawn scenes that are hard for a pupil detector (Sprint 14, S14-T2).

``synth_eye`` draws a clean eye on even skin. Real pictures also show eyebrows, lashes,
shadows, dark corners, hair and reflections; on the real eye most "found" pupils were such
things (ISSUE-053). ``hard_scene`` puts them around a drawn eye, with known truth, so a
find can be judged **right or wrong**, not only "found". ``kind``:

- ``infrared``: dark pupil, clearly brighter iris (what an 850 nm light should give);
- ``visible``: a dark brown iris, only 12 to 25 grey levels brighter than the pupil;
- ``no_eye``: the same surroundings without an eye. Every find is wrong.

Evidence: **synthetic**. The scenes are a guess at what is hard; a good result here is
needed, but it does not show that a real eye works.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from fixtures.synth_eye import EyeParams, _lid_mask, make_eye

KINDS = ("infrared", "visible", "no_eye")
W, H = 1536, 864


@dataclass(frozen=True)
class Truth:
    """The pupil and the iris (px), or None for ``no_eye``."""

    cx: float
    cy: float
    diameter: float
    iris_cx: float
    iris_cy: float
    iris_diameter: float
    covered: np.ndarray = field(repr=False, compare=False)  # bool, frame size: lid, lash, glint


def hard_scene(kind: str, seed: int, person: int | None = None) -> tuple[np.ndarray, Truth | None]:
    """The picture and its truth. ``person``: draw this person's iris pattern, so that two
    seeds of one person are two pictures of the same eye."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    rng = np.random.default_rng([KINDS.index(kind), seed])
    iris_d = float(rng.uniform(140, 195))
    cx, cy = float(rng.uniform(450, W - 450)), float(rng.uniform(330, H - 250))
    skin = float(rng.uniform(120, 190))
    truth = None
    if kind == "no_eye":
        img = np.full((H, W), skin, np.uint8)
    else:
        img, truth = _eye(kind, rng, cx, cy, iris_d, skin, person)
    out = img.astype(np.float32)
    out = _skin_folds(out, rng, skin)
    r = iris_d / 2
    _brow(out, rng, cx, cy - rng.uniform(2.0, 2.9) * r, r)
    if truth is not None:
        lashes = np.zeros((H, W), np.uint8)
        _lashes(out, rng, cx, cy, r, lashes)
        truth.covered[lashes > 0] = True
    for _ in range(int(rng.integers(0, 3))):
        _dark_spot(out, rng, cx, cy, r)
    out = _shadow(out, rng)
    out = cv2.GaussianBlur(out, (0, 0), float(rng.uniform(0.8, 2.0)))
    out += rng.normal(0, rng.uniform(1.5, 5.0), out.shape).astype(np.float32)
    return np.clip(np.rint(out), 0, 255).astype(np.uint8), truth


def _eye(
    kind: str,
    rng: np.random.Generator,
    cx: float,
    cy: float,
    iris_d: float,
    skin: float,
    person: int | None,
) -> tuple[np.ndarray, Truth]:
    pupil = float(rng.uniform(12, 30)) if kind == "infrared" else float(rng.uniform(18, 35))
    step = float(rng.uniform(45, 90)) if kind == "infrared" else float(rng.uniform(12, 25))
    d = iris_d * float(rng.uniform(0.25, 0.65))
    off = 0.04 * iris_d
    icx, icy = cx + float(rng.uniform(-off, off)), cy + float(rng.uniform(-off, off))
    glints = []
    for _ in range(int(rng.integers(1, 3))):
        a, rho = rng.uniform(0, 2 * math.pi), rng.uniform(0, 0.75) * d
        glints.append((rho * math.cos(a), rho * math.sin(a), float(rng.uniform(3, 7))))
    params = EyeParams(
        width=W,
        height=H,
        pupil_center=(cx, cy),
        pupil_axes=(d, d * float(rng.uniform(0.93, 1.0))),
        pupil_angle=float(rng.uniform(0, 180)),
        iris_center=(icx, icy),
        iris_diameter=iris_d,
        pupil_level=pupil,
        iris_level=pupil + step,
        sclera_level=min(235.0, skin + float(rng.uniform(5, 45))),
        skin_level=skin,
        iris_texture=8.0 if kind == "infrared" else 3.0,
        glints=tuple(glints),
        upper_lid=-iris_d / 2 * float(rng.uniform(0.55, 1.1)),
        lower_lid=iris_d / 2 * float(rng.uniform(0.75, 1.2)),
        blur_sigma=0.0,
        noise_sigma=0.0,
        seed=int(rng.integers(1 << 30)),
        iris_pattern=person,
    )
    img, t = make_eye(params)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    covered = _lid_mask(xx, yy, icx, icy, iris_d / 2, params)
    for gx, gy, gr in t.glints:
        covered |= np.hypot(xx - gx, yy - gy) <= gr + 1
    return img, Truth(cx, cy, sum(t.pupil_axes) / 2, icx, icy, iris_d, covered)


def _skin_folds(img: np.ndarray, rng: np.random.Generator, skin: float) -> np.ndarray:
    """Slow brightness changes over the whole picture (+-15 %)."""
    low = rng.uniform(0.85, 1.15, (4, 6)).astype(np.float32)
    return img * cv2.resize(low, (W, H), interpolation=cv2.INTER_CUBIC)


def _brow(img: np.ndarray, rng: np.random.Generator, cx: float, cy: float, r: float) -> None:
    level = float(rng.uniform(15, 60))
    for _ in range(int(rng.integers(80, 180))):
        x = cx + rng.normal(0, 1.4) * r
        y = cy + 0.12 * (x - cx) ** 2 / r + rng.normal(0, 0.16) * r
        a = rng.normal(-0.35, 0.25) + (0.0 if x < cx else 0.7)
        _hair(img, rng, x, y, a, rng.uniform(0.3, 0.8) * r, level, 2, 5)


def _lashes(
    img: np.ndarray, rng: np.random.Generator, cx: float, cy: float, r: float, cover: np.ndarray
) -> None:
    level = float(rng.uniform(10, 45))
    top = cy - rng.uniform(0.6, 1.1) * r
    for _ in range(int(rng.integers(15, 40))):
        x = cx + rng.uniform(-1.5, 1.5) * r
        y = top + 0.25 * (x - cx) ** 2 / r
        a = math.pi / 2 + rng.normal(0, 0.35)  # mostly down over the iris, some up
        if rng.random() < 0.5:
            a -= math.pi
        _hair(img, rng, x, y, a, rng.uniform(0.2, 0.6) * r, level, 1, 3, cover)


def _hair(
    img: np.ndarray,
    rng: np.random.Generator,
    x: float,
    y: float,
    angle: float,
    length: float,
    level: float,
    low: int,
    high: int,
    cover: np.ndarray | None = None,
) -> None:
    bend = rng.normal(0, 0.4)
    points = []
    for t in np.linspace(0, 1, 6):
        a = angle + bend * t
        points.append((x + length * t * math.cos(a), y + length * t * math.sin(a)))
    line = np.round(np.array(points) * 16).astype(np.int32).reshape(-1, 1, 2)
    width = int(rng.integers(low, high + 1))
    cv2.polylines(img, [line], False, level + rng.normal(0, 6), width, cv2.LINE_AA, 4)
    if cover is not None:
        cv2.polylines(cover, [line], False, 1, width, cv2.LINE_8, 4)


def _dark_spot(img: np.ndarray, rng: np.random.Generator, cx: float, cy: float, r: float) -> None:
    """A nostril, a mole, a gap between hair and skin: round, dark, **no iris around it**."""
    for _ in range(20):
        x, y = rng.uniform(60, W - 60), rng.uniform(60, H - 60)
        if math.hypot(x - cx, y - cy) > 2.2 * r:
            break
    else:
        return
    a, b = rng.uniform(12, 45), rng.uniform(0.6, 1.0)
    mask = np.zeros(img.shape, np.float32)
    centre = (round(x), round(y))
    axes = (round(a), max(6, round(a * b)))
    cv2.ellipse(mask, centre, axes, rng.uniform(0, 180), 0, 360, 1.0, -1, cv2.LINE_AA)
    mask = cv2.GaussianBlur(mask, (0, 0), float(rng.uniform(1.0, 5.0)))
    level = float(rng.uniform(10, 45))
    img += mask * (level - img)


def _shadow(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """One side darker (nose, brow, hand), sometimes nearly black at the border."""
    a = rng.uniform(0, 2 * math.pi)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    d = (xx - W / 2) / W * math.cos(a) + (yy - H / 2) / H * math.sin(a)
    start, depth = rng.uniform(0.15, 0.45), rng.uniform(0.2, 0.95)
    ramp = np.clip((d - start) / 0.2, 0, 1).astype(np.float32)
    return img * (1 - depth * ramp)
