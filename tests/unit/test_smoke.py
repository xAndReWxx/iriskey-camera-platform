"""Smoke tests for the package skeleton (P0-T1). Evidence type: synthetic."""

import re
import sys
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_package_imports_and_has_version() -> None:
    import iriskey

    assert re.fullmatch(r"\d+\.\d+\.\d+([.-]?\w+)?", iriskey.__version__)


def test_running_python_is_supported() -> None:
    # D13: laptop runs 3.11, Pi runs 3.13 (ISSUE-007).
    assert sys.version_info >= (3, 11)


def test_pyproject_declares_python_311_or_newer() -> None:
    # Regression for ISSUE-007: the declared range must keep both machines supported.
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    assert data["project"]["requires-python"] == ">=3.11"
    assert data["tool"]["ruff"]["target-version"] == "py311"


def test_ruff_enables_bandit_security_rules() -> None:
    # S1 of the baseline security test depends on the "S" rule set being on.
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    assert "S" in data["tool"]["ruff"]["lint"]["select"]
