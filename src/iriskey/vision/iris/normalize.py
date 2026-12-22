"""P7-T3: Daugman rubber-sheet normalisation and the noise mask.

Every point of the iris ring is mapped to a fixed ``RADIAL`` x ``ANGULAR`` strip:
row ρ (0 = pupil edge, 1 = iris edge), column θ (0..2π, starting at +x and turning
towards +y: clockwise on the screen, because y grows downwards). A point is
``(1 - ρ) P(θ) + ρ I(θ)`` with P and I on the pupil and iris circles (they need not share a centre), sampled bilinearly.

Dimensions (A24, provisional): ``ANGULAR = 256``: at the rig's iris of ~166 px (eye-60,
12.5 cm, P2-T3) the iris edge is ~520 px around, so 2 px per sample; the pupil edge is
smaller, so samples there overlap (the usual trade-off). ``RADIAL = 32``: the iris band
is ~40-60 px wide, ~1.5 px per row. ``SKIP_RADIAL``: the first and last rows are left
out of the code (pupil and limbus edges are blurred).

Mask (True = usable): samples outside the image; glints (``>= GLINT_LEVEL``); lids and
lashes: samples far from the robust iris level (median ± ``MASK_MAD`` x MAD of the lower
lateral quadrants, where lids rarely reach); whole columns of the upper sector where
most samples are skin-bright are taken as eyelid.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from iriskey.vision.iris.segment import IrisSegmentation, SegmentationError, check_image

RADIAL = 32
ANGULAR = 256
GLINT_LEVEL = 235.0
MASK_MAD = 3.5  # x MAD (scaled to sigma) from the iris median
MIN_MAD = 3.0  # grey levels: floor for a very flat (synthetic) iris


@dataclass(frozen=True, eq=False)
class NormalizedIris:
    """Iris pixels: ``repr`` shows only the usable share, never values (rule 6)."""

    strip: np.ndarray = field(repr=False)  # float32 [RADIAL, ANGULAR], read-only
    mask: np.ndarray = field(repr=False)  # bool [RADIAL, ANGULAR], True = usable

    @property
    def usable(self) -> float:
        return float(self.mask.mean())

    def __repr__(self) -> str:
        return f"NormalizedIris(usable={self.usable:.3f})"


def sample_grid(seg: IrisSegmentation) -> tuple[np.ndarray, np.ndarray]:
    """Frame coordinates (x, y) of every strip sample, each [RADIAL, ANGULAR]."""
    theta = np.linspace(0, 2 * np.pi, ANGULAR, endpoint=False, dtype=np.float64)
    rho = (np.arange(RADIAL, dtype=np.float64) + 0.5) / RADIAL
    p, i = seg.pupil, seg.iris
    px, py = p.cx + p.r * np.cos(theta), p.cy + p.r * np.sin(theta)
    ix, iy = i.cx + i.r * np.cos(theta), i.cy + i.r * np.sin(theta)
    x = (1 - rho)[:, None] * px[None, :] + rho[:, None] * ix[None, :]
    y = (1 - rho)[:, None] * py[None, :] + rho[:, None] * iy[None, :]
    return x.astype(np.float32), y.astype(np.float32)


def normalize(y: object, seg: IrisSegmentation) -> NormalizedIris:
    img = check_image(y)
    if not isinstance(seg, IrisSegmentation):
        raise SegmentationError("normalize() needs an IrisSegmentation")
    values = (seg.pupil.cx, seg.pupil.cy, seg.pupil.r, seg.iris.cx, seg.iris.cy, seg.iris.r)
    if not all(np.isfinite(values)) or not 0 < seg.pupil.r < seg.iris.r:
        raise SegmentationError("segmentation circles must be finite with pupil r < iris r")
    h, w = img.shape
    x, yy = sample_grid(seg)
    # Remap the uint8 image (no full-frame float copy), then work in float.
    strip = cv2.remap(img, x, yy, cv2.INTER_LINEAR).astype(np.float32)
    mask = (x >= 0) & (x <= w - 1) & (yy >= 0) & (yy <= h - 1)
    mask &= strip < GLINT_LEVEL
    # Robust iris level from the lower lateral quadrants (θ 0..60° and 120..180° below
    # the horizontal in image coordinates: y grows downwards, so θ in (0, π) is below).
    cols = np.arange(ANGULAR)
    deg = cols * 360.0 / ANGULAR
    reference = ((deg > 10) & (deg < 60)) | ((deg > 120) & (deg < 170))
    ref = strip[:, reference][mask[:, reference]]
    if ref.size < 16:
        ref = strip[mask]
    if ref.size == 0:
        return _frozen(strip, np.zeros_like(mask))
    median = float(np.median(ref))
    mad = max(MIN_MAD, 1.4826 * float(np.median(np.abs(ref - median))))
    mask &= np.abs(strip - median) <= MASK_MAD * mad
    # Upper sector (θ 200..340°): a column mostly masked is lid; mask it whole.
    upper = (deg > 200) & (deg < 340)
    lid_cols = upper & (mask.mean(axis=0) < 0.5)
    mask[:, lid_cols] = False
    return _frozen(strip, mask)


def _frozen(strip: np.ndarray, mask: np.ndarray) -> NormalizedIris:
    strip = np.ascontiguousarray(strip, dtype=np.float32)
    mask = np.ascontiguousarray(mask, dtype=bool)
    strip.setflags(write=False)
    mask.setflags(write=False)
    return NormalizedIris(strip, mask)
