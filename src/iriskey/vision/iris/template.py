"""IrisCode <-> template payload (Sprint 10, P7-T6), versioned.

The record's ``code_format`` is the code's own ``format`` (``encode.CODE_FORMAT``). A
stored template with another format is refused (``TemplateFormatError``), so a later
code change (after NIR images) can never be compared with old templates: re-enrol.
Payload: packed bits, then packed mask (``numpy.packbits``, big-endian bit order).
"""

from __future__ import annotations

import numpy as np

from iriskey.vision.iris.encode import ANGULAR, CODE_FORMAT, ROWS, IrisCode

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
    try:
        return IrisCode(bits, mask, format=code_format)  # checks 0/1 and masked bits
    except ValueError as exc:
        raise TemplateFormatError(str(exc)) from None
