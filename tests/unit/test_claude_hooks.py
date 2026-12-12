"""Tests for the Claude Code hooks in .claude/hooks (P0-T3). Evidence type: synthetic."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

HOOKS = Path(__file__).resolve().parents[2] / ".claude" / "hooks"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, HOOKS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load("guard")


@pytest.mark.parametrize(
    "command",
    [
        "mkfs.ext4 /dev/sda1",
        "sudo mkfs -t ext4 /dev/sda1",
        "dd if=img of=/dev/mmcblk0 bs=4M",
        "wipefs -a /dev/sda",
        "parted /dev/sda mklabel gpt",
        "fdisk /dev/sda",
        "sudo rpi-eeprom-update -a",
        "rm -rf /",
        "rm -rf / --no-preserve-root",
        "rm -fr /*",
        "ssh pi@host 'sudo wipefs -a /dev/sda'",
        # ISSUE-013 (Sprint 0 review): bypasses found by the code-reviewer
        "sgdisk -Z /dev/sda",
        "gdisk /dev/sda",
        "cfdisk /dev/sda",
        "mke2fs -t ext4 /dev/sda1",
        "mkdosfs /dev/sda1",
        "mkntfs /dev/sda1",
        "mkswap /dev/sda2",
        'dd if=img of="/dev/mmcblk0"',
        "dd if=img of='/dev/sda'",
        "blkdiscard /dev/mmcblk0",
        "shred -n1 /dev/sda",
        "cat img > /dev/mmcblk0",
        "cat img | tee /dev/sda",
        "rm --recursive --force /*",
        "rm -rf //",
        "Format-Volume -DriveLetter D",
        "Clear-Disk -Number 1 -RemoveData",
        "Initialize-Disk -Number 2",
        "diskpart /s script.txt",
        "format D: /q",
    ],
)
def test_destructive_commands_are_denied(command: str) -> None:
    decision, reason = guard.decide_command(command)
    assert decision == "deny", command
    assert reason


@pytest.mark.parametrize(
    "command",
    [
        "sudo apt install python3-scipy",
        "apt-get update",
        "apt upgrade",
        "systemctl restart ssh",
        "ssh pi 'sudo systemctl enable foo'",
        "sed -i 's/a/b/' /boot/firmware/config.txt",
    ],
)
def test_privileged_commands_ask_the_user(command: str) -> None:
    decision, _ = guard.decide_command(command)
    assert decision == "ask", command


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "apt-cache policy python3-opencv",
        "dpkg-query -W python3-numpy",
        "rm -rf build/",
        "rm -rf ./dist",
        "echo departed",
        "lsblk",
        "pytest -q",
        "ruff format --check .",
        "git log --format=%H",
        "python x.py > /dev/null",
        "echo hi | tee out.log",
    ],
)
def test_ordinary_commands_are_allowed(command: str) -> None:
    decision, _ = guard.decide_command(command)
    assert decision is None, command


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/boot/firmware/config.txt", "ask"),
        ("C:\\mnt\\boot\\config.txt", "ask"),
        ("src/iriskey/config.py", None),
        ("config/profiles.yaml", None),
    ],
)
def test_editing_boot_config_asks_the_user(path: str, expected: str | None) -> None:
    decision, _ = guard.decide_edit(path)
    assert decision == expected


def _run_hook(script: str, payload: dict) -> subprocess.CompletedProcess[str]:
    # Fixed interpreter and script path from this repo; input is test data.
    return subprocess.run(  # noqa: S603
        [sys.executable, str(HOOKS / script)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_guard_hook_end_to_end_emits_deny_json() -> None:
    result = _run_hook(
        "guard.py", {"tool_name": "Bash", "tool_input": {"command": "wipefs -a /dev/sda"}}
    )
    assert result.returncode == 0
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    "payload",
    [
        {"tool_name": "Bash", "tool_input": "not a dict"},
        {"tool_name": "Bash", "tool_input": {"command": 42}},
        ["not", "an", "object"],
    ],
)
def test_guard_hook_asks_on_unexpected_input(payload: object) -> None:
    # ISSUE-013: any internal error must ask, never silently allow.
    result = _run_hook("guard.py", payload)  # type: ignore[arg-type]
    assert result.returncode == 0
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] in {"ask", "deny"}


def test_guard_hook_end_to_end_is_silent_for_safe_command() -> None:
    result = _run_hook("guard.py", {"tool_name": "Bash", "tool_input": {"command": "git status"}})
    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_lint_hook_reports_security_finding(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("def f(x: str) -> None:\n    eval(x)\n", encoding="utf-8")
    result = _run_hook("lint.py", {"tool_name": "Write", "tool_input": {"file_path": str(bad)}})
    assert result.returncode == 2
    assert "S307" in result.stderr


def test_lint_hook_passes_clean_file_and_ignores_non_python(tmp_path: Path) -> None:
    good = tmp_path / "good.py"
    good.write_text('"""ok."""\n\nVALUE = 1\n', encoding="utf-8")
    assert _run_hook("lint.py", {"tool_input": {"file_path": str(good)}}).returncode == 0
    note = tmp_path / "note.md"
    note.write_text("eval(x)\n", encoding="utf-8")
    assert _run_hook("lint.py", {"tool_input": {"file_path": str(note)}}).returncode == 0


def test_settings_wire_both_hooks_to_existing_scripts() -> None:
    settings = json.loads((HOOKS.parent / "settings.json").read_text(encoding="utf-8"))
    commands = {
        event: [h["command"] for entry in entries for h in entry["hooks"]]
        for event, entries in settings["hooks"].items()
    }
    assert any("guard.py" in c for c in commands["PreToolUse"])
    assert any("lint.py" in c for c in commands["PostToolUse"])
    for event_commands in commands.values():
        for command in event_commands:
            script = command.split("/.claude/hooks/")[1].rstrip('"')
            assert (HOOKS / script).is_file(), command


def test_agents_are_read_only() -> None:
    agents = sorted((HOOKS.parent / "agents").glob("*.md"))
    assert {a.stem for a in agents} == {"code-reviewer", "architecture-reviewer"}
    for agent in agents:
        header = agent.read_text(encoding="utf-8").split("---")[1]
        tools_line = next(line for line in header.splitlines() if line.startswith("tools:"))
        tools = {t.strip() for t in tools_line.removeprefix("tools:").split(",")}
        assert tools <= {"Read", "Grep", "Glob"}, (agent.name, tools)
