"""P4-T4: a new module = a new file + a registry line + config, with zero changes to
``camera/``. Evidence: synthetic (source inspection and a synthetic camera).
"""

from __future__ import annotations

import ast
import time
from collections.abc import Iterator
from pathlib import Path

from iriskey.camera.capture import CaptureManager
from iriskey.camera.synthetic_source import SyntheticSource
from iriskey.core.bus import FrameBus
from iriskey.core.events import CallbackSink, EventBus
from iriskey.core.frame import Frame
from iriskey.core.module import ModuleEvent, ModuleManifest, VisionModule
from iriskey.core.module_runner import ModuleRunner
from iriskey.modules import AVAILABLE

FRAME_STATS = {"frame_stats": frozenset({"frame_index", "mean", "std", "frames"})}
PKG = Path(__file__).resolve().parents[2] / "src" / "iriskey"


def _imported_modules(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_camera_never_imports_modules() -> None:
    """The acceptance test of P4-T4: fails if camera/ imports anything from modules/."""
    for path in sorted((PKG / "camera").rglob("*.py")):
        bad = {n for n in _imported_modules(path) if n.startswith("iriskey.modules")}
        assert not bad, f"{path.name} imports {bad}"
        assert "iriskey.modules" not in path.read_text(encoding="utf-8")  # no lazy import


def test_modules_do_not_import_each_other() -> None:
    """Isolation: a module never shares code or state with another module (only the
    registry in modules/__init__.py imports them; shared helpers go to modules/_common/)."""
    for path in sorted((PKG / "modules").rglob("*.py")):
        if path.name == "__init__.py" and path.parent == PKG / "modules":
            continue  # the registry
        if "_common" in path.relative_to(PKG / "modules").parts:
            continue
        rel = path.relative_to(PKG / "modules").parts
        own = f"iriskey.modules.{rel[0].removesuffix('.py')}"  # a module's own package
        bad = {
            n
            for n in _imported_modules(path)
            if n.startswith("iriskey.modules")
            and not n.startswith("iriskey.modules._common")
            and n != own
            and not n.startswith(own + ".")
        }
        assert not bad, f"{path.name} imports {bad}"


def test_every_registered_module_is_a_file_in_the_modules_package() -> None:
    for name, cls in AVAILABLE.items():
        assert cls.__module__ == f"iriskey.modules.{name}"
        single = PKG / "modules" / f"{name}.py"
        package = PKG / "modules" / name / "__init__.py"
        assert single.is_file() or package.is_file()


class NewModule(VisionModule):
    """Stands for a module written later: only core/ interfaces, no camera access."""

    manifest = ModuleManifest(name="new_module", version="0.1", emits=FRAME_STATS)

    def process(self, frame: Frame) -> Iterator[ModuleEvent]:
        yield ModuleEvent(
            "frame_stats", {"frame_index": frame.index, "mean": 0.0, "std": 0.0, "frames": 1}
        )


def test_a_new_module_runs_on_the_unchanged_camera_stack() -> None:
    seen: list[dict] = []
    events = EventBus([CallbackSink(seen.append)], source="compat")
    source = SyntheticSource(32, 24, 200.0, realtime=True)
    source.start()
    manager = CaptureManager(source, FrameBus())
    manager.start()
    runner = ModuleRunner(NewModule(), manager.bus, events)
    runner.start()
    try:
        end = time.monotonic() + 3
        while runner.events_out < 3 and time.monotonic() < end:
            time.sleep(0.01)
    finally:
        runner.stop()
        manager.stop()
        source.stop()
        events.close()
    assert runner.events_out >= 3 and not runner.failed
    assert any(e["payload"].get("module") == "new_module" for e in seen)
