"""Unit tests for the environment-check helper (P0-T2). Evidence type: synthetic."""

import sys
from pathlib import Path

from iriskey import envcheck


def test_reports_running_python_version() -> None:
    report = envcheck.collect()
    assert report["python"] == ".".join(map(str, sys.version_info[:3]))


def test_missing_module_is_reported_as_none() -> None:
    report = envcheck.collect(modules=("iriskey_no_such_module_xyz",))
    assert report["modules"] == {"iriskey_no_such_module_xyz": None}


def test_present_module_reports_version_and_origin() -> None:
    report = envcheck.collect(modules=("pytest",))
    entry = report["modules"]["pytest"]
    assert entry is not None
    assert entry["version"]
    assert entry["origin"]


def test_security_tools_are_installed_in_dev_env() -> None:
    # Needed by the sprint gate: S2 (pip-audit) and S3 (detect-secrets).
    report = envcheck.collect(modules=("pip_audit", "detect_secrets"))
    assert all(report["modules"].values()), report["modules"]


def test_origin_paths_hide_the_home_directory() -> None:
    # Public repo rule: reports must not leak usernames through home paths.
    home = str(Path.home())
    report = envcheck.collect(modules=("pytest",))
    origin = report["modules"]["pytest"]["origin"]
    assert home not in origin
    assert envcheck.redact_home(home + "/x/y.py") == "~/x/y.py"
