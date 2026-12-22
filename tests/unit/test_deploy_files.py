"""Sprint 13 (P10-T1): the written systemd unit follows the A14 restart contract, stops
the camera cleanly (ISSUE-048) and is sandboxed; nothing is installed by tests.
Evidence: synthetic (file contents)."""

from __future__ import annotations

import re
import shlex
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UNIT = ROOT / "deploy" / "systemd" / "iriskey.service"


def _settings() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in UNIT.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "[")):
            continue
        key, _, value = line.partition("=")
        out.setdefault(key, []).append(value)
    return out


def test_restart_policy_is_the_a14_contract() -> None:
    from iriskey.app.exit_codes import EXIT_INTERNAL, EXIT_STORAGE, EXIT_USAGE

    s = _settings()
    assert s["Restart"] == ["on-failure"]
    prevent = s["RestartPreventExitStatus"][0].split()
    assert {str(EXIT_INTERNAL), str(EXIT_USAGE), str(EXIT_STORAGE)} <= set(prevent)
    assert "SIGKILL" in prevent  # A30
    assert s["StartLimitBurst"] == ["5"] and s["StartLimitIntervalSec"] == ["300"]
    assert s["SuccessExitStatus"] == ["129 130 143"]
    from iriskey.app.exit_codes import RESTART_CODES

    assert not {str(c) for c in RESTART_CODES} & set(prevent)  # camera errors restart


def test_the_camera_is_never_stopped_with_sigkill() -> None:
    s = _settings()
    assert s["KillSignal"] == ["SIGTERM"] and s["SendSIGKILL"] == ["no"]
    assert int(s["TimeoutStopSec"][0]) >= 10


def test_the_service_is_sandboxed_and_private() -> None:
    s = _settings()
    for key, value in {
        "NoNewPrivileges": "yes",
        "ProtectSystem": "strict",
        "PrivateTmp": "yes",
        "LimitCORE": "0",
        "MemorySwapMax": "0",
        "UMask": "0077",
        "DevicePolicy": "closed",
        "CapabilityBoundingSet": "",
        "IPAddressDeny": "any",
    }.items():
        assert s[key] == [value], key
    assert s["User"][0] not in ("root", "0")


def test_no_real_hosts_users_or_paths_in_deploy_files() -> None:
    for path in (ROOT / "deploy").rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"/home/\w+|\b\w+\.local\b|\b\d+\.\d+\.\d+\.\d+\b", text), path


def test_the_service_command_is_accepted_by_the_real_command_line() -> None:
    """ISSUE-066: the unit had ``run --config FILE``; the parser takes ``--config`` only
    before the subcommand, so every start ended with exit 2 and was never retried."""
    from iriskey.cli import _parser

    argv = shlex.split(_settings()["ExecStart"][0])
    at = argv.index("-m")
    assert argv[at + 1] == "iriskey"
    args = _parser().parse_args(argv[at + 2 :])  # SystemExit(2) if it is wrong
    assert args.command == "run"
    assert str(args.config).replace("\\", "/").endswith("config/iriskey.yaml")


def test_the_offline_install_never_needs_an_isolated_build() -> None:
    """ISSUE-066: with ``--no-index`` pip cannot fetch the build tool into an isolated
    build, so an editable install needs ``--no-build-isolation``."""
    text = (ROOT / "docs" / "install-offline.md").read_text(encoding="utf-8")
    installs = [x for x in text.splitlines() if "pip install" in x and " -e ." in x]
    assert installs
    for line in installs:
        assert "--no-index" in line and "--no-build-isolation" in line, line
    build = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["build-system"]
    assert all(r.startswith("setuptools") for r in build["requires"])  # apt has it on the Pi
