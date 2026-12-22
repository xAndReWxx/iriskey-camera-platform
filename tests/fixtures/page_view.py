"""What a camera would see of the printed test eye (S15-P2, S15-P3).

Evidence: **synthetic**: the dots of the page, blurred by paper and lens, under a light
that may be uneven, with sensor noise. A real print has toner that spreads and shines.
"""

from __future__ import annotations

import functools
import math
from dataclasses import dataclass

import cv2
import numpy as np

from iriskey.bench import printed_eye

W, H = 1536, 864
PAPER, TONER = 0.90, 0.05  # reflected share


@dataclass(frozen=True)
class Look:
    px_per_mm: float = 14.19  # about 12.5 cm
    blur: float = 0.8
    level: float = 200.0  # grey level of a perfectly white place
    tilt: float = 0.0  # degrees, around the vertical axis
    turned: float = 0.0  # degrees, in the plane of the page
    dx: float = 0.0
    dy: float = 0.0
    slope: float = 0.0  # light: 1 + slope * x, x from -0.5 to 0.5
    noise: float = 2.0
    ink: float = TONER  # 0.8: ink that is nearly invisible in infrared


@functools.lru_cache(maxsize=1)
def _figure() -> np.ndarray:
    return printed_eye.draw()


@functools.lru_cache(maxsize=8)
def _page(px_per_mm: float, ink: float) -> np.ndarray:
    white = _figure()
    page = np.where(white, PAPER, ink).astype(np.float32)
    page = cv2.copyMakeBorder(page, 700, 700, 900, 900, cv2.BORDER_CONSTANT, value=PAPER)
    dots_per_px = printed_eye.DPI / 25.4 / px_per_mm
    return cv2.GaussianBlur(page, (0, 0), max(1.0, 0.45 * dots_per_px))


def page_view(look: Look = Look(), seed: int = 1) -> np.ndarray:  # noqa: B008 - frozen
    page = _page(look.px_per_mm, look.ink)
    scale = look.px_per_mm * 25.4 / printed_eye.DPI
    a, squeeze = math.radians(look.turned), math.cos(math.radians(look.tilt))
    turn = scale * np.array(
        [[math.cos(a) * squeeze, -math.sin(a) * squeeze], [math.sin(a), math.cos(a)]]
    )
    centre = np.array([page.shape[1] / 2, page.shape[0] / 2])
    shift = np.array([W / 2 + look.dx, H / 2 + look.dy]) - turn @ centre
    seen = cv2.warpAffine(page, np.hstack([turn, shift[:, None]]), (W, H), borderValue=PAPER)
    seen = seen * look.level * (1 + look.slope * (np.arange(W) / W - 0.5)).astype(np.float32)
    if look.blur > 0:
        seen = cv2.GaussianBlur(seen, (0, 0), look.blur)
    seen = seen + np.random.default_rng(seed).normal(0, look.noise, seen.shape)
    return np.clip(np.rint(seen), 0, 255).astype(np.uint8)
