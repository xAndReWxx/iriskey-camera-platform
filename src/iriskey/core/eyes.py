"""Which eye was it, and where did it look? Names, rule and hidden code (Sprint 18, A41, A42).

One of the two eyes, or a look to one side or up after the match, can mean "send a silent alarm". So
**nobody who sees an event, a log or the network may read which one it was**. The platform does not
know either what raises an alarm: that is a private setting of the door program (D5).

``Hidden`` is the only form in which the two words leave the platform::

    HMAC-SHA256(eye.key, "iriskey.eye/v2" 0 event_id 0 attempt_id 0 value)

``value`` always has the same length. The code is new in every event, because ``event_id`` is.
Without ``eye.key`` it looks random; with the key the door program tries the few possible values.

The look ``blind``: the eye could not be seen long enough to say where it looked. A new word needs a
new number in the label: then a platform and a door program that do not fit together give "trouble"
at the first match, and not silence at the first real alarm.

``closer_entry`` is the rule for two saved eyes (``docs/which-eye-proposal.md``, section 2): never a
guess, because a wrong guess is a false alarm or a missed one.

Standard library only; imported by ``sinks``, ``app`` and ``bench``.
"""

from __future__ import annotations

import hashlib
import hmac
import math

RIGHT, LEFT, UP, BLIND, NONE = "right", "left", "up", "blind", "none"
EYES = (RIGHT, LEFT)  # of the person, not of the picture
WORDS = (NONE, *EYES)  # first part of the hidden value: the eye
LOOKS = (*WORDS, UP, BLIND)  # second part: where it looked
UNCLEAR = "unclear"
EYE_MARGIN = 0.05  # normalised HD: the two saved eyes must differ by at least this much
LABEL = b"iriskey.eye/v2"
KEY_BYTES = 32
_WIDTH = 5  # the longest word


class Hidden:
    """The eye and the look of one attempt, for one event. ``repr`` never shows them."""

    __slots__ = ("_attempt_id", "_key", "_value")

    def __init__(self, key: bytes, attempt_id: str, eye: str, look: str) -> None:
        if not isinstance(key, bytes) or len(key) < KEY_BYTES:
            raise ValueError(f"the eye key must be at least {KEY_BYTES} bytes")
        if eye not in WORDS or look not in LOOKS:  # the message never shows the value
            raise ValueError(f"the eye must be one of {WORDS}, the look one of {LOOKS}")
        self._key = key
        self._attempt_id = attempt_id.encode()
        self._value = f"{eye:<{_WIDTH}}/{look:<{_WIDTH}}".encode()

    def __repr__(self) -> str:
        return "Hidden()"

    def code(self, event_id: str) -> str:
        text = b"\0".join((LABEL, event_id.encode(), self._attempt_id, self._value))
        return hmac.new(self._key, text, hashlib.sha256).hexdigest()


def closer_entry(right: float, left: float, limit: float, margin: float = EYE_MARGIN) -> str:
    """``right`` or ``left``: that saved eye is inside the limit, and the other one is outside it
    and clearly farther away. ``none``: both are outside. ``unclear``: everything else, also when
    one of them could not be compared (``inf`` or ``nan``)."""
    if not (math.isfinite(right) and math.isfinite(left)):
        return UNCLEAR
    if min(right, left) > limit:
        return NONE
    if max(right, left) <= limit or abs(right - left) < margin:
        return UNCLEAR
    return RIGHT if right < left else LEFT
