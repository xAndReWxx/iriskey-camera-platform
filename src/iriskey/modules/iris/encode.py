"""P7-T4: 1-D Log-Gabor encoding with a mask (Masek / Daugman style).

Each row of the normalised strip (one ring of the iris, periodic in θ) is filtered in
the frequency domain with a 1-D Log-Gabor filter

    G(f) = exp(-(ln(f / f0))^2 / (2 ln(σ_on_f)^2)),   G(0) = 0, only f > 0,

which gives a complex (analytic) response. Each sample gives **2 bits**: the signs of
the real and the imaginary part (phase quadrant). Bits of masked samples, and bits
whose response is too weak to have a stable sign (``FRAGILE`` x the row's median
magnitude), are masked.

Bit count (A24): rows ``SKIP_RADIAL``..``RADIAL - SKIP_RADIAL`` (28 of 32) x 256
columns x 2 = **14 336 bits**, stored as ``uint8`` 0/1 arrays of shape [28, 256, 2]
(code and mask). Wavelength ``WAVELENGTH`` = 18 samples (Masek's value), σ/f0 = 0.5.
Deterministic: no randomness, float64 FFT.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from iriskey.modules.iris.normalize import ANGULAR, RADIAL, NormalizedIris

WAVELENGTH = 18.0  # samples per cycle along θ
SIGMA_ON_F = 0.5
SKIP_RADIAL = 2  # rows left out at each edge
FRAGILE = 0.1  # x median |response| of the row: weaker bits are masked
ROWS = RADIAL - 2 * SKIP_RADIAL
BITS = ROWS * ANGULAR * 2


@dataclass(frozen=True)
class IrisCode:
    bits: np.ndarray  # uint8 0/1 [ROWS, ANGULAR, 2], read-only
    mask: np.ndarray  # uint8 0/1, same shape, 1 = usable

    @property
    def usable_bits(self) -> int:
        return int(self.mask.sum())

    def __post_init__(self) -> None:
        for name in ("bits", "mask"):
            a = getattr(self, name)
            if a.shape != (ROWS, ANGULAR, 2) or a.dtype != np.uint8:
                raise ValueError(f"IrisCode.{name} must be uint8 {(ROWS, ANGULAR, 2)}")


def log_gabor(n: int = ANGULAR, wavelength: float = WAVELENGTH) -> np.ndarray:
    """The filter for an n-point FFT (positive frequencies only)."""
    f = np.fft.fftfreq(n)
    f0 = 1.0 / wavelength
    g = np.zeros(n, dtype=np.float64)
    pos = f > 0
    g[pos] = np.exp(-(np.log(f[pos] / f0) ** 2) / (2 * np.log(SIGMA_ON_F) ** 2))
    return g


_FILTER = log_gabor()


def encode(norm: NormalizedIris) -> IrisCode:
    strip = np.asarray(norm.strip, dtype=np.float64)
    mask = np.asarray(norm.mask, dtype=bool)
    if strip.shape != (RADIAL, ANGULAR) or mask.shape != (RADIAL, ANGULAR):
        raise ValueError(f"expected a {RADIAL}x{ANGULAR} strip")
    if not np.isfinite(strip).all():
        raise ValueError("strip has non-finite values")
    rows = slice(SKIP_RADIAL, RADIAL - SKIP_RADIAL)
    s, m = strip[rows], mask[rows]
    # Masked samples are set to the row's usable mean so they do not ring into others.
    fill = np.where(m.any(axis=1), (s * m).sum(axis=1) / np.maximum(m.sum(axis=1), 1), 0.0)
    s = np.where(m, s, fill[:, None])
    s = s - s.mean(axis=1, keepdims=True)
    response = np.fft.ifft(np.fft.fft(s, axis=1) * _FILTER[None, :], axis=1)
    mag = np.abs(response)
    floor = FRAGILE * np.median(mag, axis=1, keepdims=True)
    bits = np.stack([response.real > 0, response.imag > 0], axis=-1).astype(np.uint8)
    usable = (m & (mag > floor))[..., None].repeat(2, axis=-1).astype(np.uint8)
    bits = bits & usable  # masked bits are always 0 (no information leaks into them)
    bits.setflags(write=False)
    usable.setflags(write=False)
    return IrisCode(bits, usable)
