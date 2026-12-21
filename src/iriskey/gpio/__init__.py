"""GPIO outputs (Sprint 8): a port with a pin allow-list; backends: fake (tests), lgpio (Pi).

Nothing here decides *when* a pin is on: the IR interlock (``iriskey.safety.ir``) and
the PLR stimulus (Sprint 11) do that. Only ``app/`` builds real backends (A16).
"""

from iriskey.gpio.port import (
    ALLOWED_OUTPUT_PINS,
    IR_ENABLE_PINS,
    STIMULUS_PINS,
    GpioError,
    GpioOutput,
    OutputBackend,
    PinNotAllowedError,
)

__all__ = [
    "ALLOWED_OUTPUT_PINS",
    "IR_ENABLE_PINS",
    "STIMULUS_PINS",
    "GpioError",
    "GpioOutput",
    "OutputBackend",
    "PinNotAllowedError",
]
