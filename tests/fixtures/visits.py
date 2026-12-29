"""Whole visits of drawn persons for the look after a match (S18-T6): pictures of a face that moves,
through the real search for the pupil, to ``vision.gaze``.

The camera is a pinhole with a fixed lens: who leans back gets smaller **and** out of focus. The
head always drifts a little, as on the real eye. ``KINDS`` names what the person does and which
answers are right. Evidence: **synthetic**.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache

import cv2
import numpy as np

from fixtures.hard_scene import hard_scene
from fixtures.turned_eye import PX_PER_MM, Face, H, W
from iriskey.app.attempt import place_of
from iriskey.core.eyes import BLIND, LEFT, NONE, RIGHT, UP
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.calibration import scale_for
from iriskey.vision.gaze import WATCH_S, PupilPlace

FOCAL_PX = 1693.0  # 4.74 mm at 2.8 um: 13.5 px per mm at 125 mm
APERTURE_MM = 4.74 / 1.8
HZ = 12
NOTHING = {NONE, BLIND}  # no alarm
Eye = tuple[float, float, float | None]  # degrees right, degrees up, share under the lid
STRAIGHT: Eye = (0.0, 0.0, None)


@dataclass
class Visit:
    """``eye``, ``away_mm`` (distance to the camera) and ``head_mm`` (right, up) over the time in s;
    the watching begins at 0."""

    right_answers: set[str]
    eye: Callable[[float], Eye] = lambda _t: STRAIGHT
    away_mm: Callable[[float], float] = lambda _t: 125.0
    head_mm: Callable[[float], tuple[float, float]] = lambda _t: (0.0, 0.0)
    there: Callable[[float], bool] = lambda _t: True
    before: Eye = field(default=STRAIGHT)


def _grows(t: float, start: float, seconds: float) -> float:
    return min(1.0, max(0.0, (t - start) / seconds))


def _look(right: float, up: float, lid: float | None, start: float) -> Callable[[float], Eye]:
    return lambda t: (right, up, lid) if t > start else STRAIGHT


def make_visit(kind: str, seed: int) -> Visit:
    rng = np.random.default_rng([18, seed])
    near = float(rng.uniform(115, 150))
    start = float(rng.uniform(0.6, 1.8))  # hears the words, then reacts
    drift = rng.normal(0, (1.5, 1.0))  # mm/s
    lid = float(rng.uniform(0.12, 0.4))
    base: dict[str, object] = {"away_mm": lambda _t: near}
    head = lambda t: (drift[0] * max(t, -1.0), drift[1] * max(t, -1.0))  # noqa: E731
    looks = {
        "looks up 28": (0, 28, None, {UP}),
        "looks up 35": (0, 35, None, {UP}),
        "looks right 32": (32, 0, None, {RIGHT}),
        "looks right 50": (50, 0, None, {RIGHT}),
        "looks right 55, lid": (55, 0, 0.45, {RIGHT}),
        "looks left 45": (-45, 0, None, {LEFT}),
        "looks up and right 35": (25, 25, None, {UP, RIGHT}),
    }
    if kind in looks:
        right, up, over, answers = looks[kind]
        return Visit(answers, _look(right, up, over, start), head_mm=head, **base)
    if kind == "head back, then up 32":
        back = lambda t: near + 25 * _grows(t, 0.0, start)  # noqa: E731
        return Visit({UP}, _look(0, 32, None, start), back, head)
    if kind == "lid before, then up 28":
        eye = lambda t: (0.0, 28.0, None) if t > start else (0.0, 0.0, 0.15)  # noqa: E731
        return Visit({UP}, eye, head_mm=head, before=(0.0, 0.0, 0.15), **base)
    if kind == "straight":
        return Visit(NOTHING, head_mm=head, **base)
    if kind == "head moves 8 mm":
        way = float(rng.uniform(0, 2 * math.pi))
        far = lambda t: 8 * _grows(t, 0.3, 1.5)  # noqa: E731
        return Visit(
            NOTHING, head_mm=lambda t: (far(t) * math.cos(way), far(t) * math.sin(way)), **base
        )
    if kind == "head goes up, lid hangs":
        eye = lambda t: (0.0, 0.0, lid) if t > 0 else STRAIGHT  # noqa: E731
        return Visit(NOTHING, eye, head_mm=lambda t: (0.0, 6 * _grows(t, 0.0, 1.0)), **base)
    if kind == "head goes right, lid hangs":
        eye = lambda t: (0.0, 0.0, lid) if t > 0 else STRAIGHT  # noqa: E731
        return Visit(NOTHING, eye, head_mm=lambda t: (7 * _grows(t, 0.0, 1.0), 0.0), **base)
    if kind == "lid opens":
        return Visit(NOTHING, head_mm=lambda t: (3 * max(t, 0.0), 0.0), before=(0, 0, 0.15), **base)
    if kind == "leans back":
        size = float(rng.uniform(0.5, 0.75))
        away = lambda t: near * (1 + (1 / size - 1) * _grows(t, start, 0.7))  # noqa: E731
        return Visit(NOTHING, away_mm=away, head_mm=head)
    if kind == "backs away":
        speed = float(rng.uniform(30, 110))
        return Visit(NOTHING, away_mm=lambda t: near + speed * max(0.0, t - start), head_mm=head)
    if kind == "closes the eye":
        eye = lambda t: (0.0, 0.0, 1.0) if t > start else STRAIGHT  # noqa: E731
        return Visit(NOTHING, eye, head_mm=lambda t: (4 * max(t, 0.0), 3 * max(t, 0.0)), **base)
    if kind == "goes away":
        return Visit(NOTHING, there=lambda t: t < start, head_mm=head, **base)
    raise ValueError(f"unknown kind of visit: {kind}")


LOOKS = (
    "looks up 28",
    "looks up 35",
    "looks right 32",
    "looks right 50",
    "looks right 55, lid",
    "looks left 45",
    "looks up and right 35",
    "head back, then up 32",
    "lid before, then up 28",
)
NO_LOOKS = (
    "straight",
    "head moves 8 mm",
    "head goes up, lid hangs",
    "head goes right, lid hangs",
    "lid opens",
    "leans back",
    "backs away",
    "closes the eye",
    "goes away",
)
KINDS = (*LOOKS, *NO_LOOKS)


@lru_cache(maxsize=32)
def _face(kind: str, seed: int, eye: Eye) -> np.ndarray:
    right, up, lid = eye
    return Face(seed, kind).picture(right, up, lid=lid)[0].astype(np.float32)


def _out_of_focus(img: np.ndarray, px: float) -> np.ndarray:
    if px < 1.2:
        return img
    n = (math.ceil(px) | 1) + 2
    fine = 8
    yy, xx = np.mgrid[0 : n * fine, 0 : n * fine] - (n * fine - 1) / 2
    disc = (np.hypot(xx, yy) <= px / 2 * fine).astype(np.float32)
    disc = cv2.resize(disc, (n, n), interpolation=cv2.INTER_AREA)
    return cv2.filter2D(img, -1, disc / disc.sum(), borderType=cv2.BORDER_REFLECT_101)


def pupils(kind: str, seed: int, **detector: object) -> tuple[Visit, float, list]:
    """The visit, px per mm, and what the search found: (time in s, place or None)."""
    visit = make_visit(kind, seed)
    face = ("visible", "infrared")[seed % 2], seed // 2
    first_mm = visit.away_mm(-1.0)
    scale = scale_for(1536, 125.0)
    before = make_tracker(make_detector({}), scale, HZ, 500.0)
    after = make_tracker(make_detector({}, turned=True), scale, HZ, 500.0)
    for name, value in detector.items():
        setattr(after.detector, name, value)
    rng = np.random.default_rng([19, seed])
    noise = rng.normal(0, 1.5, (H, W)).astype(np.float32)
    nobody = hard_scene("no_eye", 5000 + seed)[0][100 : 100 + H, 300 : 300 + W].astype(np.float32)
    found: list[tuple[float, PupilPlace | None]] = []
    for i in range(-HZ, round(WATCH_S * HZ) + 1):
        t = i / HZ
        away = visit.away_mm(t)
        img = nobody
        if visit.there(t):
            size, (right, up) = FOCAL_PX / away / PX_PER_MM, visit.head_mm(t)
            x, y = W / 2 - right * FOCAL_PX / away, H / 2 - up * FOCAL_PX / away
            m = np.array([[size, 0, x - size * W / 2], [0, size, y - size * H / 2]])
            img = cv2.warpAffine(
                _face(*face, visit.eye(t) if t >= 0 else visit.before),
                m,
                (W, H),
                flags=cv2.INTER_AREA if size < 1 else cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REFLECT_101,
            )
            blur = APERTURE_MM * abs(1000 / first_mm - 1000 / away) * FOCAL_PX / 1000
            img = _out_of_focus(img, blur)
        img = img + np.roll(noise, rng.integers(0, H, 2), (0, 1))
        frame = np.clip(np.rint(img), 0, 255).astype(np.uint8)
        search = before if t < 0 else after
        search.update(i, (i + 5 * HZ) * 10**9 // HZ, frame)
        found.append((t, place_of(search.last_pupil)))
    return visit, FOCAL_PX / first_mm, found
