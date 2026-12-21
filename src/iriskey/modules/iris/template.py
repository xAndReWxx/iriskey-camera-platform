"""IrisCode <-> template payload (Sprint 10, P7-T6), versioned.

``CODE_FORMAT`` names the A24 code (rows x angular x 2 bits + mask). A stored template
with another format is refused (``TemplateFormatError``), so a later code change (after
NIR images) can never be compared with old templates by mistake: re-enrol instead.
Payload: packed bits, then packed mask (``numpy.packbits``, big-endian bit order).
"""

from __future__ import annotations

import numpy as np

from iriskey.modules.iris.encode import ANGULAR, ROWS, IrisCode

CODE_FORMAT = "iris-a24-v1"
SHAPE = (ROWS, ANGULAR, 2)
PACKED = ROWS * ANGULAR * 2 // 8


class TemplateFormatError(ValueError):
    """The payload is not an A24 iris code."""


def to_payload(code: IrisCode) -> bytes:
    if not isinstance(code, IrisCode):
        raise TypeError("to_payload() takes an IrisCode")
    return np.packbits(code.bits).tobytes() + np.packbits(code.mask).tobytes()


def from_payload(code_format: str, payload: bytes) -> IrisCode:
    if code_format != CODE_FORMAT:
        raise TemplateFormatError(f"template format {code_format!r} is not {CODE_FORMAT}")
    if not isinstance(payload, bytes) or len(payload) != 2 * PACKED:
        raise TemplateFormatError(f"payload must be {2 * PACKED} bytes")
    raw = np.frombuffer(payload, dtype=np.uint8)
    bits = np.unpackbits(raw[:PACKED]).reshape(SHAPE)
    mask = np.unpackbits(raw[PACKED:]).reshape(SHAPE)
    if (bits & (1 - mask)).any():
        raise TemplateFormatError("masked bits must be zero")
    bits.setflags(write=False)
    mask.setflags(write=False)
    return IrisCode(bits, mask)
