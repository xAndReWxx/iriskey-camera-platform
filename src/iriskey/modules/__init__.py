"""Built-in vision modules and the registry allow-list (P4-T1).

``AVAILABLE`` is the **only** way a module is found: config names a key of this
mapping, never an import path. To add a module: a new file here, one line below, and
an entry in the config (P4-T4: nothing in ``camera/`` changes).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from iriskey.core.module import ModuleError, VisionModule
from iriskey.modules.eye import EyePipeline
from iriskey.modules.frame_stats import FrameStats

AVAILABLE: Mapping[str, type[VisionModule]] = MappingProxyType(
    {
        FrameStats.manifest.name: FrameStats,
        EyePipeline.manifest.name: EyePipeline,
    }
)


def load_module_class(name: str) -> type[VisionModule]:
    if not isinstance(name, str) or name not in AVAILABLE:
        raise ModuleError(f"unknown module {name!r}; known: {sorted(AVAILABLE)}")
    return AVAILABLE[name]
