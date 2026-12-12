"""Environment check: report Python, platform and module versions as JSON.

Run with ``python -m iriskey.envcheck``. Used in P0-T2 to record the Pi
environment; it only imports a fixed list of module names.
"""

from __future__ import annotations

import importlib
import json
import platform
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

DEFAULT_MODULES: tuple[str, ...] = (
    "picamera2",
    "libcamera",
    "numpy",
    "cv2",
    "scipy",
    "pytest",
    "ruff",
    "pip_audit",
    "detect_secrets",
)


def redact_home(path: str) -> str:
    """Replace the home directory prefix with ``~`` (reports go into a public repo)."""
    home = str(Path.home())
    if home and path.startswith(home):
        return "~" + path[len(home) :]
    return path


def _version(module: Any, name: str) -> str:
    version = getattr(module, "__version__", None)
    if isinstance(version, str) and version:
        return version
    for dist in metadata.packages_distributions().get(name, []):
        try:
            return metadata.version(dist)
        except metadata.PackageNotFoundError:
            continue
    return "unknown"


def _module_info(name: str) -> dict[str, str] | None:
    try:
        module = importlib.import_module(name)
    except ImportError:
        return None
    origin = getattr(module, "__file__", None) or "built-in"
    return {"version": _version(module, name), "origin": redact_home(origin)}


def collect(modules: tuple[str, ...] = DEFAULT_MODULES) -> dict[str, Any]:
    """Return a JSON-serialisable report of the running environment."""
    return {
        "python": ".".join(map(str, sys.version_info[:3])),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "modules": {name: _module_info(name) for name in modules},
    }


def main() -> int:
    print(json.dumps(collect(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
