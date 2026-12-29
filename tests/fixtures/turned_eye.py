"""A drawn eye that turns inside a face that stays where it is (S18-T6, ISSUE-115).

``live_eye.turned`` squeezes the whole picture, so the lids and the white of the eye turn along:
an easy picture. In a real one the opening of the eye stays, and the iris goes towards its corner:

- the pupil becomes a **flat, upright** ellipse (cos of the angle) and moves by 9.8 mm x sin;
- the white between the iris and the corner of the eye gets small, or is gone;
- lid and lashes cover other parts of the edge; the reflection of the lamp moves only about half as
  far as the pupil, because it comes from the ball of the cornea.

Evidence: **synthetic**, a guess at what a real eye looks like. Levels as ``hard_scene``:
``visible`` (a dark iris, 12 to 25 grey levels brighter than the pupil) or ``infrared``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from fixtures.hard_scene import _lashes, _skin_folds
from fixtures.live_eye import PUPIL_FROM_CENTRE_MM

W, H = 640, 640  # what is searched while the eye is watched
PX_PER_MM = 14.0
GLINT_FROM_CENTRE_MM = 5.5  # the centre of the ball of the cornea
IRIS_R_MM = 5.9
SS = 2  # drawn larger, then reduced


@dataclass(frozen=True)
class Truth:
    cx: float  # of the pupil, px
    cy: float
    height: float
    width: float
    visible: float  # 0..1 of the pupil that nothing covers


@dataclass(frozen=True)
class Face:
    """Everything that stays the same while one person looks around."""

    seed: int
    kind: str = "visible"

    def _numbers(self) -> dict[str, float]:
        rng = np.random.default_rng([91, self.seed])
        infrared = self.kind == "infrared"
        skin = float(rng.uniform(120, 190))
        pupil = float(rng.uniform(12, 30) if infrared else rng.uniform(18, 35))
        return {
            "skin": skin,
            "white": min(235.0, skin + float(rng.uniform(5, 45))),
            "pupil": pupil,
            "iris": pupil + float(rng.uniform(45, 90) if infrared else rng.uniform(12, 25)),
            "pupil_mm": float(rng.uniform(3.4, 5.0)),
            "corner": float(rng.uniform(11.5, 14.5)),  # mm, half the width of the opening
            "upper": float(rng.uniform(3.6, 6.0)),  # mm above the middle
            "lower": float(rng.uniform(4.6, 6.4)),
            "glint_x": float(rng.uniform(-1.5, 1.5)),
            "glint_y": float(rng.uniform(-1.8, 0.5)),
            "glint_r": float(rng.uniform(0.2, 0.5)),
            "blur": float(rng.uniform(0.8, 1.8)),
            "noise": float(rng.uniform(1.5, 4.0)),
        }

    def picture(
        self,
        degrees: float,
        up: float = 0.0,
        *,
        dx_mm: float = 0.0,
        dy_mm: float = 0.0,
        lashes: bool = True,
        lid: float | None = None,
    ) -> tuple[np.ndarray, Truth]:
        """``degrees``: to the right of the person (left in the picture). ``up``: degrees up; the
        upper lid follows. ``dx_mm``: the head. ``lid``: the upper lid covers this share of the
        height of the pupil (1.0: closed)."""
        n = self._numbers()
        a, b = math.radians(degrees), math.radians(up)
        head_x, head_y = W / 2 + dx_mm * PX_PER_MM, H / 2 + dy_mm * PX_PER_MM
        px = PX_PER_MM * SS
        yy, xx = np.mgrid[0 : H * SS, 0 : W * SS].astype(np.float32)
        # mm from the middle of the opening; the eye turns, the opening does not
        x = (xx + 0.5) / px - head_x / PX_PER_MM
        y = (yy + 0.5) / px - head_y / PX_PER_MM
        # Where the eye looks, seen from the camera: it gets narrower only in this direction.
        side, over = math.sin(a) * math.cos(b), math.sin(b)
        turn = math.hypot(side, over)
        ux, uy = (side / turn, over / turn) if turn > 0 else (1.0, 0.0)
        narrow = math.sqrt(1 - turn**2)
        shift, rise = -PUPIL_FROM_CENTRE_MM * side, -PUPIL_FROM_CENTRE_MM * over
        y0, y = y, y - rise  # y0: from the middle of the opening; y: from the middle of the iris
        along, across = (x - shift) * ux + y * uy, y * ux - (x - shift) * uy
        r = n["pupil_mm"] / 2
        high = r * math.hypot(narrow * uy, ux)  # half the height of the pupil
        upper = n["upper"] - 0.8 * rise if lid is None else high * (1 - 2 * lid) - rise
        img = np.full(x.shape, n["skin"], np.float32)
        side = np.clip(1.0 - (x / n["corner"]) ** 2, 0.0, 1.0)
        opening = (y0 > -upper * side) & (y0 < n["lower"] * side)
        img[opening] = n["white"]
        iris = (along / (IRIS_R_MM * narrow)) ** 2 + (across / IRIS_R_MM) ** 2 <= 1
        rng = np.random.default_rng([92, self.seed])
        texture = cv2.resize(
            rng.normal(0, 3.0, (H // 6, W // 6)).astype(np.float32), (W * SS, H * SS)
        )
        img[iris & opening] = (n["iris"] + texture)[iris & opening]
        pupil = (along / (r * narrow)) ** 2 + (across / r) ** 2 <= 1
        img[pupil & opening] = n["pupil"]
        glint_x = -GLINT_FROM_CENTRE_MM * math.sin(a) + n["glint_x"]
        glint_y = -GLINT_FROM_CENTRE_MM * math.sin(b) + n["glint_y"]
        glint = np.hypot(x - glint_x, y0 - glint_y) <= n["glint_r"]
        img[glint & opening] = 250.0
        out = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
        covered = np.zeros((H, W), np.uint8)
        cx, cy = head_x + shift * PX_PER_MM, head_y + rise * PX_PER_MM
        if lashes:
            lash_y = head_y + (n["upper"] - upper) * PX_PER_MM  # they move with the lid
            _lashes(out, rng, head_x, lash_y, IRIS_R_MM * PX_PER_MM, covered)
        out = _skin_folds_like(out, rng, n["skin"])
        out = cv2.GaussianBlur(out, (0, 0), n["blur"])
        noise = np.random.default_rng([93, self.seed, round(abs(degrees) * 10)])
        out += noise.normal(0, n["noise"], out.shape).astype(np.float32)
        seen = pupil & opening & ~glint
        small = cv2.resize(seen.astype(np.float32), (W, H), interpolation=cv2.INTER_AREA)
        small[covered > 0] = 0
        whole = math.pi * (r * PX_PER_MM) ** 2 * narrow
        wide = r * math.hypot(narrow * ux, uy)
        size = 2 * PX_PER_MM
        truth = Truth(cx, cy, size * high, size * wide, float(small.sum()) / whole)
        return np.clip(np.rint(out), 0, 255).astype(np.uint8), truth


def _skin_folds_like(img: np.ndarray, rng: np.random.Generator, skin: float) -> np.ndarray:
    """``hard_scene`` makes this for its own size of picture."""
    whole = _skin_folds(np.ones((864, 1536), np.float32), rng, skin)
    return img * whole[: img.shape[0], : img.shape[1]]
