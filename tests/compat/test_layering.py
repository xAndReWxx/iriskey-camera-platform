"""Layering rules between packages (P1-T1; extended in P4-T4). Evidence type: synthetic.

core/   may import nothing else from iriskey.
camera/ may import only core/ (and itself); never modules/ or other layers.
sinks/  may import core/ and camera/ (the CaptureManager, A11) and itself.
modules/ vision modules (P4-T1): core/ and itself only (never camera/ or sinks/).
app/    may import core/, camera/, sinks/, modules/ and itself (the CLI's runner, P1-T8).
bench/  benchmark library, numbers only (no camera, no frame data): core/ and itself.
        Drivers that open the camera live in scripts/ (A15). No layer imports bench/.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parents[2] / "src" / "iriskey"

ALLOWED = {
    "core": {"core"},
    "camera": {"core", "camera"},
    "sinks": {"core", "camera", "sinks"},
    "modules": {"core", "modules", "vision"},  # P4-T1 + shared stage libraries (A25)
    "vision": {"core", "vision"},  # Sprint 9: stage libraries (iris), no hardware (A25)
    "app": {"core", "camera", "sinks", "modules", "app", "safety", "gpio", "vision", "stimulus"},
    "bench": {"core", "bench"},  # P2-T1: metrics, collector, sampler (A15)
    "gpio": {"gpio"},  # Sprint 8: output port + backends; knows nothing else
    "safety": {"gpio", "safety"},  # Sprint 8: IR interlock drives a gpio output only
    "stimulus": {"core", "gpio", "stimulus"},  # Sprint 11: PLR LED, onsets -> core.results
}


def _imports_from_source(source: str, package: tuple[str, ...]) -> set[str]:
    """Return the first iriskey sub-package of every import in ``source``.

    ``package`` is the importing module's package, e.g. ("iriskey", "camera").
    """
    modules: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative: resolve against the importing package
                base = ".".join(package[: len(package) - node.level + 1])
                module = f"{base}.{node.module}" if node.module else base
            else:
                module = node.module or ""
            # `from X import name` may import a sub-module `X.name`: check both.
            modules.append(module)
            modules += [f"{module}.{alias.name}" for alias in node.names]
    found = set()
    for name in modules:
        parts = name.split(".")
        if parts[0] == "iriskey" and len(parts) > 1:
            found.add(parts[1])
    return found


@pytest.mark.parametrize("layer", sorted(ALLOWED))
def test_layer_imports_only_allowed_packages(layer: str) -> None:
    files = sorted((PKG / layer).rglob("*.py"))
    assert files, f"no files in {layer}/"
    for path in files:
        package = path.parent.relative_to(PKG.parent).parts
        found = _imports_from_source(path.read_text(encoding="utf-8"), package)
        bad = found - ALLOWED[layer]
        assert not bad, f"{path.relative_to(PKG)} imports iriskey.{sorted(bad)}"


CAMERA = ("iriskey", "camera")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from ..modules import pupil\n", {"modules"}),
        ("from .. import modules\n", {"modules"}),
        ("from . import synthetic_source\n", {"camera"}),
        ("from iriskey import modules\n", {"modules"}),
        ("import iriskey.modules as m\n", {"modules"}),
        ("import iriskey.modules.pupil\n", {"modules"}),
        ("from iriskey.core.frame import Frame\n", {"core"}),
        ("import numpy as np\n", set()),
    ],
)
def test_checker_resolves_every_import_form(source: str, expected: set[str]) -> None:
    # Regression for ISSUE-014: `from iriskey import modules` was not detected.
    found = _imports_from_source(source, CAMERA)
    assert expected <= found
    if expected <= {"core", "camera"}:
        assert found <= {"core", "camera"}


def test_every_package_has_a_layer_rule() -> None:
    """ISSUE-024: a new package (cli/, modules/, events/) must get a rule here first."""
    packages = {p.name for p in PKG.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
    missing = packages - set(ALLOWED)
    assert not missing, f"no layer rule for iriskey.{sorted(missing)}"


def test_picamera2_is_imported_only_by_its_adapter() -> None:
    """A11: nothing but the adapter touches Picamera2 (the single owner)."""
    adapter = PKG / "camera" / "picamera2_source.py"
    for path in sorted(PKG.rglob("*.py")):
        if path == adapter:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            assert not any(n.split(".")[0] == "picamera2" for n in names), (
                f"{path.relative_to(PKG)} imports picamera2"
            )


def test_only_the_cli_imports_the_app_layer() -> None:
    """P1-T8 review: app/ (runner, supervisor) is the top layer; besides app/ itself
    only the command-line entry points may import it."""
    entry_points = {PKG / "cli.py", PKG / "__main__.py"}
    for path in sorted(PKG.rglob("*.py")):
        if path in entry_points or (PKG / "app") in path.parents:
            continue
        package = path.parent.relative_to(PKG.parent).parts
        found = _imports_from_source(path.read_text(encoding="utf-8"), package)
        assert "app" not in found, f"{path.relative_to(PKG)} imports iriskey.app"


def test_no_runtime_file_imports_bench() -> None:
    """A15: the benchmark library is never part of the runtime path (cli.py included)."""
    for path in sorted(PKG.rglob("*.py")):
        if (PKG / "bench") in path.parents:
            continue
        package = path.parent.relative_to(PKG.parent).parts
        found = _imports_from_source(path.read_text(encoding="utf-8"), package)
        assert "bench" not in found, f"{path.relative_to(PKG)} imports iriskey.bench"


def test_gpio_outputs_are_built_only_by_their_role_owners() -> None:
    """Sprint 8 reviews: a raw ``GpioOutput(..., 17).on()`` would skip the IR interlock.
    In src/, only ``safety/`` (IR) and, from Sprint 11, ``stimulus/`` (LED) build GPIO
    outputs; only ``app/`` builds the real backend; nobody else names ``ARM_PHRASE``
    (the operator types it at run time)."""
    rules = {
        "GpioOutput": {"safety", "stimulus", "gpio"},
        "LgpioBackend": {"app", "gpio"},
        "ARM_PHRASE": {"safety", "app"},
        "build_ir_interlock": {"safety", "app/light.py"},  # S15-P5: one door to the light
    }
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG)
        top = rel.parts[0] if len(rel.parts) > 1 else rel.stem
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = None
            if isinstance(node, ast.Name):
                name = node.id
            elif isinstance(node, ast.Attribute):
                name = node.attr
            elif isinstance(node, ast.alias):
                name = node.name
            if name in rules:
                assert {top, rel.as_posix()} & rules[name], f"{rel} uses {name}"


TESTS_ONLY = {  # builder -> keywords that switch a safety rule off (ISSUE-068)
    "build_ir_interlock": {"approved", "clock"},
    "IrInterlock": {"clock"},
    "build_stimulus": {"clock_ns"},
    "StimulusController": {"clock_ns"},
}


def _tests_only_uses(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            bad = TESTS_ONLY.get(name, set())
            for kw in node.keywords:
                if kw.arg is None and bad or kw.arg in bad:
                    passes_on = isinstance(kw.value, ast.Name) and kw.value.id == kw.arg
                    if not passes_on:  # the builder hands its own parameter on
                        found.append(f"{name}({kw.arg or '**'}=)")
    return found


def test_no_code_outside_the_tests_replaces_the_ir_approval_or_a_safety_clock() -> None:
    assert _tests_only_uses("build_ir_interlock(c, b, r, approved=x)") == [
        "build_ir_interlock(approved=)"
    ]
    assert _tests_only_uses("ir.build_ir_interlock(c, b, r, **options)")
    root = PKG.parents[1]
    files = [
        *PKG.rglob("*.py"),
        *(root / "scripts").glob("*.py"),
        *(root / "examples").rglob("*.py"),
    ]
    assert len(files) > 80
    for path in files:
        assert _tests_only_uses(path.read_text(encoding="utf-8")) == [], path.name
