"""Vision modules (P4-T1): the interface every processing module implements.

A module receives frames from the FrameBus (through a ``ModuleRunner``, P4-T2) and
returns events, never frames or images. It declares a manifest: its name, version,
the events it may emit **with their payload fields** (registered on the EventBus by
the runner, so core never changes for a new module), how it subscribes to the bus and
its per-frame time budget (D20: processing p95 < 8 ms at eye-60).

Before the first frame the runner calls ``open(ctx)`` with a ``ModuleContext``: the
stream's size, rate and profile, plus calibration numbers (never paths).

Modules are found **only by name** in the package's allow-list
(``iriskey.modules.AVAILABLE``); config can enable a listed module and set its
declared settings, never name an import path (P4 exit gate: no code injection through
config). A new module = one new file in ``iriskey/modules/`` + one entry in
``AVAILABLE`` + config; nothing in ``camera/`` changes (P4-T4).

Settings are declared per module (``SETTINGS``): name → ``Setting(default, low, high)``;
the type comes from the default. Unknown keys and wrong types are refused.
"""

from __future__ import annotations

import math
import re
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, ClassVar, get_args

from iriskey.core.bus import Policy
from iriskey.core.frame import Frame

NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
VERSION_RE = re.compile(r"[0-9]+(\.[0-9]+){0,2}")
EVENT_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
MAX_QUEUE = 240  # frames: 4 s at 60 fps
DEFAULT_BUDGET_MS = 8.0  # D20

Scalar = str | int | float | bool | None


class ModuleError(ValueError):
    """A module, manifest, setting or module name is not allowed."""


@dataclass(frozen=True)
class ModuleManifest:
    name: str
    version: str
    emits: Mapping[str, frozenset[str]]  # event type -> payload fields (not "module")
    policy: Policy = "latest"
    queue: int = 1
    budget_ms: float = DEFAULT_BUDGET_MS

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not NAME_RE.fullmatch(self.name):
            raise ModuleError(f"module name {self.name!r} is not allowed")
        if not isinstance(self.version, str) or not VERSION_RE.fullmatch(self.version):
            raise ModuleError(f"module version {self.version!r} is not allowed")
        if not isinstance(self.emits, Mapping):
            raise ModuleError("emits must map event names to frozensets of field names")
        for event, fields in self.emits.items():
            if not isinstance(event, str) or not EVENT_RE.fullmatch(event):
                raise ModuleError(f"event name {event!r} is not allowed")
            if not isinstance(fields, frozenset) or not all(
                isinstance(f, str) and EVENT_RE.fullmatch(f) and f != "module" for f in fields
            ):
                raise ModuleError(f"fields of {event} must be a frozenset of field names")
        object.__setattr__(self, "emits", MappingProxyType(dict(self.emits)))
        if self.policy not in get_args(Policy):
            raise ModuleError(f"policy must be one of {get_args(Policy)}")
        if isinstance(self.queue, bool) or not isinstance(self.queue, int):
            raise ModuleError("queue must be an int")
        if not 1 <= self.queue <= MAX_QUEUE:
            raise ModuleError(f"queue must be 1..{MAX_QUEUE}")
        budget = self.budget_ms
        if isinstance(budget, bool) or not isinstance(budget, int | float):
            raise ModuleError("budget_ms must be a number")
        if not (math.isfinite(budget) and 0 < budget <= 1000):
            raise ModuleError("budget_ms must be in (0, 1000]")


@dataclass(frozen=True)
class ModuleContext:
    """What a module knows about the stream before the first frame (from ``app/``)."""

    width: int
    height: int
    fps: float
    profile: str
    calibration: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class ModuleEvent:
    """What a module returns: an event type from its manifest and scalar fields.
    The EventBus checks both again (schema v1, P4-T3)."""

    event_type: str
    payload: Mapping[str, Scalar] = field(default_factory=dict)


@dataclass(frozen=True)
class Setting:
    default: Scalar
    low: float | None = None
    high: float | None = None

    def check(self, name: str, value: object) -> Scalar:
        kind = type(self.default)
        ok = type(value) is kind or (kind is float and type(value) is int)
        if not ok:
            raise ModuleError(f"setting {name} must be {kind.__name__}, got {value!r}")
        if isinstance(value, int | float) and not isinstance(value, bool):
            if not math.isfinite(value):
                raise ModuleError(f"setting {name} must be finite")
            if (self.low is not None and value < self.low) or (
                self.high is not None and value > self.high
            ):
                raise ModuleError(f"setting {name} must be in {self.low}..{self.high}")
            return float(value) if kind is float else value
        if isinstance(value, str) and (len(value) > 100 or not value.isprintable()):
            raise ModuleError(f"setting {name} must be short printable text")
        return value  # type: ignore[return-value]


def check_settings(
    declared: Mapping[str, Setting], given: Mapping[str, Any]
) -> Mapping[str, Scalar]:
    if not isinstance(given, Mapping):
        raise ModuleError("settings must be a mapping")
    unknown = sorted(map(str, set(given) - set(declared)))
    if unknown:
        raise ModuleError(f"unknown settings: {unknown}")
    out = {name: s.default for name, s in declared.items()}
    for name, value in given.items():
        out[name] = declared[name].check(name, value)
    return MappingProxyType(out)


class VisionModule(ABC):
    """Base class. Subclasses set ``manifest`` and ``SETTINGS`` and implement
    ``process()``. ``process()`` runs on the module's own thread (one at a time) and
    must return quickly (``manifest.budget_ms``); it must never keep or emit pixels."""

    manifest: ClassVar[ModuleManifest]
    SETTINGS: ClassVar[Mapping[str, Setting]] = {}

    def __init__(self, settings: Mapping[str, Any] | None = None) -> None:
        self.settings = check_settings(self.SETTINGS, settings or {})

    def open(self, ctx: ModuleContext) -> None:  # noqa: B027 - optional hook
        """Called once on the module's thread before the first frame."""

    @abstractmethod
    def process(self, frame: Frame) -> Iterable[ModuleEvent]: ...

    def close(self) -> None:  # noqa: B027 - optional hook
        """Release resources; called once when the runner stops."""
