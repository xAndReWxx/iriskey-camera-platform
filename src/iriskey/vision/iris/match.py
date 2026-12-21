"""P7-T5: masked fractional Hamming distance with a rotation search.

    HD(A, B) = |(A xor B) and mA and mB| / |mA and mB|

over the bits both codes can use (n), for every circular shift of B by
``-MAX_SHIFT..MAX_SHIFT`` angular samples (a head or eye rotation of about ±11° at 256
samples). Fewer compared bits make an impostor's HD vary more, and the minimum over
shifts then falls lower, so each HD is **normalised** (Daugman):

    HD_norm = 0.5 - (0.5 - HD) * sqrt(n / N_REF)

and the smallest ``HD_norm`` and its shift are the result (raw ``hd`` is kept too).
Below ``MIN_BITS`` common bits there is no decision (None): a mostly hidden iris must not
"match"; an evaluation (P7-T7) counts None as failure-to-compare, not as reject.

``shift`` is the correction applied to B (its rotation relative to A, negated), in
angular samples in the strip's θ direction (θ grows from +x towards +y, i.e. clockwise
on screen). Properties (tests): HD(x, x) = 0 at shift 0; HD(a, b) = HD(b, a) with the
opposite shift (when no two shifts tie); a rotated copy is found at its shift;
unrelated irises give ~0.45-0.5. Codes of different formats are refused.
The threshold for "same eye" is **not** set here: it comes from the P7-T7 evaluation
(DET/EER with confidence intervals).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from iriskey.vision.iris.encode import IrisCode

MAX_SHIFT = 8
MIN_BITS = 2048  # of 14 336 raw bits (A24); neighbouring bits are strongly correlated
N_REF = 10_000  # typical common bits of two open eyes (normalisation reference)
# Names the matcher settings: a threshold is valid only for this matcher (A26).
MATCHER_VERSION = f"hdnorm-v1-s{MAX_SHIFT}-n{N_REF}-m{MIN_BITS}"


@dataclass(frozen=True)
class MatchResult:
    hd_norm: float  # normalised HD (the decision value), lower = more similar
    hd: float  # raw fractional HD at that shift, 0..1
    shift: int  # angular samples applied to B (see the module docstring)
    common_bits: int  # usable bits compared at that shift
    max_shift: int
    format: str
    matcher: str = MATCHER_VERSION


def hamming(a: IrisCode, b: IrisCode, max_shift: int = MAX_SHIFT) -> MatchResult | None:
    if not isinstance(a, IrisCode) or not isinstance(b, IrisCode):
        raise TypeError("hamming() compares two IrisCode objects")
    _check_shift(max_shift)
    if a.format != b.format:
        raise ValueError(f"iris code formats differ ({a.format} vs {b.format})")
    return Probe(b, max_shift).against(PackedCode(a))


class PackedCode:
    """A gallery template packed for fast matching (bits and mask as bytes)."""

    __slots__ = ("bits", "format", "mask")

    def __init__(self, code: IrisCode) -> None:
        if not isinstance(code, IrisCode):
            raise TypeError("PackedCode takes an IrisCode")
        self.format = code.format
        self.bits = np.packbits(code.bits)
        self.mask = np.packbits(code.mask)

    def __repr__(self) -> str:  # never bits (rule 6)
        return f"PackedCode(format={self.format!r})"


class Probe:
    """A probe rotated once for every shift (Sprint 10 review: rotate the probe, not
    each gallery template), packed; ``against()`` gives the same result as
    ``hamming(template, probe)``."""

    def __init__(self, code: IrisCode, max_shift: int = MAX_SHIFT) -> None:
        if not isinstance(code, IrisCode):
            raise TypeError("Probe takes an IrisCode")
        _check_shift(max_shift)
        self.format = code.format
        self.max_shift = max_shift
        self._rotations = [
            (
                shift,
                np.packbits(np.roll(code.bits, shift, axis=1)),
                np.packbits(np.roll(code.mask, shift, axis=1)),
            )
            for shift in _shifts(max_shift)
        ]

    def __repr__(self) -> str:
        return f"Probe(format={self.format!r}, max_shift={self.max_shift})"

    def against(self, template: PackedCode) -> MatchResult | None:
        if template.format != self.format:
            raise ValueError(f"iris code formats differ ({template.format} vs {self.format})")
        best: MatchResult | None = None
        for shift, bits, mask in self._rotations:
            common = template.mask & mask
            n = int(np.bitwise_count(common).sum())
            if n < MIN_BITS:
                continue
            diff = int(np.bitwise_count((template.bits ^ bits) & common).sum())
            hd = diff / n
            norm = 0.5 - (0.5 - hd) * math.sqrt(n / N_REF)
            if best is None or norm < best.hd_norm:
                best = MatchResult(
                    round(norm, 6), round(hd, 6), shift, n, self.max_shift, self.format
                )
        return best


def _check_shift(max_shift: object) -> None:
    if isinstance(max_shift, bool) or not isinstance(max_shift, int) or not 0 <= max_shift <= 64:
        raise ValueError("max_shift must be an int in 0..64")


def _shifts(max_shift: int) -> list[int]:
    """0 first, then ±1, ±2, ... so ties keep the smallest rotation."""
    out = [0]
    for k in range(1, max_shift + 1):
        out += [k, -k]
    return out
