"""P5-T1: synthetic eye images with known ground truth (seeded, parametric).

Evidence: **synthetic**. Results measured on these images are an **upper bound**, not
real performance (P5-T2 acceptance): a real eye has lashes, reflections, a textured
iris, motion and varying light that this generator only roughly imitates.

The eye is drawn at 4x resolution in a box around the iris (anti-aliased, sub-pixel
exact), then reduced and pasted into a skin-level frame: skin, an almond of sclera, a
textured iris disc, an elliptical pupil (any centre, axes and angle), bright glints
(corneal reflections), optional upper/lower eyelids (skin over the eye), Gaussian blur
and sensor noise. Default geometry = the rig at 12.5 cm in eye-60 (1536x864, iris
about 166 px, ``docs/reports/p2-t3.md``).

Ground truth: pupil centre/axes/angle, iris centre/diameter, glint positions, the
visible fraction of the pupil (after the lids) and ``blink`` (lid over the pupil
centre).

Sprint 9 (iris recognition): ``iris_pattern`` (a seed) replaces the random texture by a
**polar** pattern: a sum of seeded sinusoids in (normalised radius ρ, angle θ), with ρ
running from the pupil edge (0) to the iris edge (1). The same seed gives the same iris
for any pupil size (dilation), position and ``iris_rotation`` (degrees, the eye or head
turned), so a rubber-sheet normalisation of two images of one "person" must match.
Different seeds are different people. ``iris_texture`` is the pattern's std.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

SS = 4  # supersampling factor


@dataclass(frozen=True)
class EyeParams:
    width: int = 1536
    height: int = 864
    pupil_center: tuple[float, float] = (768.0, 432.0)
    pupil_axes: tuple[float, float] = (56.0, 56.0)  # full diameters (px): major, minor
    pupil_angle: float = 0.0  # degrees
    iris_center: tuple[float, float] | None = None  # default: the pupil centre
    iris_diameter: float = 166.0
    pupil_level: float = 20.0
    iris_level: float = 90.0
    sclera_level: float = 200.0
    skin_level: float = 150.0
    iris_texture: float = 10.0  # std of the iris pattern (grey levels)
    # (dx, dy, radius) relative to the pupil centre
    glints: tuple[tuple[float, float, float], ...] = ((12.0, -10.0, 4.0),)
    glint_level: float = 255.0
    upper_lid: float | None = None  # lid edge apex: px below the iris centre (neg = above)
    lower_lid: float | None = None  # lid edge apex: px below the iris centre
    blur_sigma: float = 0.8
    noise_sigma: float = 2.0
    seed: int = 0
    iris_pattern: int | None = None  # Sprint 9: seed of a polar iris pattern (a "person")
    iris_rotation: float = 0.0  # degrees; rotates the polar pattern


@dataclass(frozen=True)
class EyeTruth:
    pupil_center: tuple[float, float]
    pupil_axes: tuple[float, float]
    pupil_angle: float
    iris_center: tuple[float, float]
    iris_diameter: float
    glints: tuple[tuple[float, float, float], ...]  # absolute (x, y, radius)
    pupil_visible: float  # 0..1 of the pupil area not covered by a lid
    blink: bool = field(default=False)


def _check(p: EyeParams) -> None:
    if p.width < 64 or p.height < 64:
        raise ValueError("image must be at least 64x64")
    a, b = p.pupil_axes
    if not (0 < b <= a or 0 < a <= b):
        raise ValueError("pupil axes must be > 0")
    if max(a, b) >= p.iris_diameter:
        raise ValueError("the pupil must be smaller than the iris")
    if p.noise_sigma < 0 or p.blur_sigma < 0 or p.iris_texture < 0:
        raise ValueError("noise, blur and texture must be >= 0")


def _lid_mask(
    xx: np.ndarray, yy: np.ndarray, cx: float, cy: float, r: float, p: EyeParams
) -> np.ndarray:
    """True where a lid (skin) covers the eye. Lid edges are parabolas, flatter than the
    iris, with their apex at ``cy + upper_lid`` (or ``cy + lower_lid``)."""
    covered = np.zeros(xx.shape, dtype=bool)
    k = 0.6 / (2.2 * r)  # curvature: the edge rises ~0.6 r at the eye corners
    if p.upper_lid is not None:
        covered |= yy < cy + p.upper_lid + k * (xx - cx) ** 2
    if p.lower_lid is not None:
        covered |= yy > cy + p.lower_lid - k * (xx - cx) ** 2
    return covered


PATTERN_TERMS = 40


def polar_pattern(seed: int, rho: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """Seeded iris texture with std ~1 as a function of (ρ, θ): a sum of sinusoids with
    whole angular frequencies (so it is continuous around the eye) and radial
    frequencies up to ~4 cycles across the iris, plus radial "crypt" lines."""
    rng = np.random.default_rng(10_000 + int(seed))
    out = np.zeros(rho.shape, dtype=np.float32)
    for _ in range(PATTERN_TERMS):
        m = int(rng.integers(3, 48))  # angular cycles around the iris
        f = float(rng.uniform(0.3, 4.0))  # radial cycles across the iris
        phase = float(rng.uniform(0, 2 * math.pi))
        out += np.cos(m * theta + 2 * math.pi * f * rho + phase).astype(np.float32)
    return out / math.sqrt(PATTERN_TERMS / 2)


def make_eye(p: EyeParams) -> tuple[np.ndarray, EyeTruth]:
    _check(p)
    rng = np.random.default_rng(p.seed)
    icx, icy = p.iris_center if p.iris_center is not None else p.pupil_center
    pcx, pcy = p.pupil_center
    r = p.iris_diameter / 2
    # Box around the eye (sclera almond 2.6 r wide), clipped to the frame.
    half_w, half_h = 2.8 * r, 1.6 * r
    x0, x1 = max(0, math.floor(icx - half_w)), min(p.width, math.ceil(icx + half_w))
    y0, y1 = max(0, math.floor(icy - half_h)), min(p.height, math.ceil(icy + half_h))
    img = np.full((p.height, p.width), p.skin_level, dtype=np.float32)
    if x1 > x0 and y1 > y0:
        bw, bh = x1 - x0, y1 - y0
        # Pixel centres of the supersampled grid, in frame coordinates.
        xs = x0 + (np.arange(bw * SS) + 0.5) / SS - 0.5
        ys = y0 + (np.arange(bh * SS) + 0.5) / SS - 0.5
        xx, yy = np.meshgrid(xs.astype(np.float32), ys.astype(np.float32))
        box = np.full(xx.shape, p.skin_level, dtype=np.float32)
        sclera = ((xx - icx) / (2.6 * r)) ** 2 + ((yy - icy) / (1.25 * r)) ** 2 <= 1
        box[sclera] = p.sclera_level
        dist = np.hypot(xx - icx, yy - icy)
        iris = dist <= r
        if p.iris_pattern is None:
            texture = rng.normal(0, 1, (bh * SS // 8 + 2, bw * SS // 8 + 2)).astype(np.float32)
            texture = cv2.resize(texture, (bw * SS, bh * SS), interpolation=cv2.INTER_CUBIC)[iris]
        else:
            pr = (p.pupil_axes[0] + p.pupil_axes[1]) / 4
            dx, dy = xx[iris] - pcx, yy[iris] - pcy  # only the iris: the rest is not used
            rho = (np.hypot(dx, dy) - pr) / max(1e-6, r - pr)
            theta = np.arctan2(dy, dx) - math.radians(p.iris_rotation)
            texture = polar_pattern(p.iris_pattern, rho, theta)
        box[iris] = p.iris_level + p.iris_texture * texture
        t = math.radians(p.pupil_angle)
        u = (xx - pcx) * math.cos(t) + (yy - pcy) * math.sin(t)
        v = -(xx - pcx) * math.sin(t) + (yy - pcy) * math.cos(t)
        pupil = (u / (p.pupil_axes[0] / 2)) ** 2 + (v / (p.pupil_axes[1] / 2)) ** 2 <= 1
        box[pupil] = p.pupil_level
        glints = []
        for dx, dy, gr in p.glints:
            gx, gy = pcx + dx, pcy + dy
            box[np.hypot(xx - gx, yy - gy) <= gr] = p.glint_level
            glints.append((gx, gy, gr))
        lids = _lid_mask(xx, yy, icx, icy, r, p)
        box[lids] = p.skin_level
        visible = float((pupil & ~lids).sum() / max(1, pupil.sum()))
        img[y0:y1, x0:x1] = cv2.resize(box, (bw, bh), interpolation=cv2.INTER_AREA)
    else:
        glints, visible = [], 0.0
    if p.blur_sigma > 0:
        img = cv2.GaussianBlur(img, (0, 0), p.blur_sigma)
    if p.noise_sigma > 0:
        img = img + rng.normal(0, p.noise_sigma, img.shape).astype(np.float32)
    out = np.clip(np.rint(img), 0, 255).astype(np.uint8)
    blink = p.upper_lid is not None and pcy < icy + p.upper_lid
    blink = blink or (p.lower_lid is not None and pcy > icy + p.lower_lid)
    truth = EyeTruth(
        pupil_center=(pcx, pcy),
        pupil_axes=p.pupil_axes,
        pupil_angle=p.pupil_angle,
        iris_center=(icx, icy),
        iris_diameter=p.iris_diameter,
        glints=tuple(glints),
        pupil_visible=visible,
        blink=bool(blink or visible == 0.0),
    )
    return out, truth
