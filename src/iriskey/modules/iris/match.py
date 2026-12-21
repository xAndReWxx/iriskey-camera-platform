"""P7-T5: masked fractional Hamming distance with a rotation search.

    HD(A, B) = |(A xor B) and mA and mB| / |mA and mB|

over the bits both codes can use, for every circular shift of B by
``-MAX_SHIFT..MAX_SHIFT`` angular samples (a head or eye rotation of about ±11° at 256
samples); the result is the smallest HD and its shift. Below ``MIN_BITS`` common usable
bits there is no decision (None): a mostly hidden iris must not "match".

Properties (tests): HD(x, x) = 0 at shift 0; HD(a, b) = HD(b, a) with the opposite
shift; a rotated copy matches at the rotation's shift; unrelated irises give ~0.45-0.5.
The threshold for "same eye" is **not** set here: it comes from the P7-T7 evaluation
(DET/EER with confidence intervals).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from iriskey.modules.iris.encode import IrisCode

MAX_SHIFT = 8
MIN_BITS = 2048  # of 14 336 (A24)


@dataclass(frozen=True)
class MatchResult:
    hd: float  # 0..1
    shift: int  # angular samples B was shifted by (positive = counter-clockwise)
    bits: int  # usable bits compared at that shift


def hamming(a: IrisCode, b: IrisCode, max_shift: int = MAX_SHIFT) -> MatchResult | None:
    if not isinstance(a, IrisCode) or not isinstance(b, IrisCode):
        raise TypeError("hamming() compares two IrisCode objects")
    if isinstance(max_shift, bool) or not isinstance(max_shift, int) or not 0 <= max_shift <= 64:
        raise ValueError("max_shift must be an int in 0..64")
    best: MatchResult | None = None
    for shift in _shifts(max_shift):
        bb = np.roll(b.bits, shift, axis=1)
        bm = np.roll(b.mask, shift, axis=1)
        common = a.mask & bm
        n = int(common.sum())
        if n < MIN_BITS:
            continue
        diff = int(((a.bits ^ bb) & common).sum())
        hd = diff / n
        if best is None or hd < best.hd:
            best = MatchResult(round(hd, 6), shift, n)
    return best


def _shifts(max_shift: int) -> list[int]:
    """0 first, then ±1, ±2, ... so ties keep the smallest rotation."""
    out = [0]
    for k in range(1, max_shift + 1):
        out += [k, -k]
    return out
