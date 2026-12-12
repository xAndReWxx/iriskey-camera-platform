"""Claude Code PreToolUse hook: deny destructive commands, ask before privileged ones.

Reads the hook JSON from stdin and prints a permission decision as JSON.
Rules come from docs/reference/plan-detailed.md section 12 and AGENTS.md rule 5.
"""

from __future__ import annotations

import json
import re
import sys

_BLOCK_DEV = r"/dev/(sd|hd|vd|mmcblk|nvme|loop|mapper/)"

DENY: tuple[tuple[str, str], ...] = (
    (r"\bmk(fs(\.\w+)?|e2fs|dosfs|ntfs|swap)\b", "formats a filesystem"),
    (r"\bdd\b[^;&|\n]*\bof=[\"']?/dev/", "writes raw to a block device"),
    (r"\b(wipefs|blkdiscard)\b", "wipes a block device"),
    (rf"\bshred\b[^;&|\n]*{_BLOCK_DEV}", "wipes a block device"),
    (rf">\s*[\"']?{_BLOCK_DEV}", "writes raw to a block device"),
    (rf"\btee\b[^;&|\n]*{_BLOCK_DEV}", "writes raw to a block device"),
    (r"\b(s|c)?fdisk\b", "edits a partition table"),
    (r"\b(s|c)?gdisk\b", "edits a partition table"),
    (r"\bparted\b", "edits a partition table"),
    (r"\brpi-eeprom-update\b", "updates the Pi firmware"),
    (
        r"\brm\s+((-\S+|--\S+)\s+)*(-\w*[rR]\w*|--recursive)\s+(-\S+\s+)*/+\*?(\s|$|['\"])",
        "removes the root filesystem",
    ),
    (r"--no-preserve-root", "removes the root filesystem"),
    # Windows (the laptop runs PowerShell)
    (r"(?i)\b(format-volume|clear-disk|initialize-disk|diskpart)\b", "formats or wipes a disk"),
    (r"(?i)\bformat(\.com)?\s+[a-z]:", "formats a disk"),
)

ASK: tuple[tuple[str, str], ...] = (
    (r"\bsudo\b", "uses sudo"),
    (r"\bapt(-get)?\s", "uses apt"),
    (r"\bsystemctl\b", "changes system services"),
    (r"config\.txt\b", "touches the Pi boot config"),
)

COMMAND_TOOLS = {"Bash", "PowerShell"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def decide_command(command: str) -> tuple[str | None, str]:
    """Return ("deny" | "ask" | None, reason) for a shell command."""
    for pattern, why in DENY:
        if re.search(pattern, command):
            return "deny", f"Blocked by project hook: command {why} (never allowed for agents)."
    for pattern, why in ASK:
        if re.search(pattern, command):
            return "ask", f"Project rule 5: command {why}; needs the user's explicit approval."
    return None, ""


def decide_edit(path: str) -> tuple[str | None, str]:
    """Return ("ask" | None, reason) for a file edit."""
    name = re.split(r"[\\/]", path)[-1].lower()
    if name == "config.txt":
        return (
            "ask",
            "Project rule 5: editing the Pi boot config needs the user's explicit approval.",
        )
    return None, ""


def _emit(decision: str, reason: str) -> None:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": decision,
                    "permissionDecisionReason": reason,
                }
            }
        )
    )


def _decide(event: dict) -> tuple[str | None, str]:
    tool = event.get("tool_name", "")
    if tool not in COMMAND_TOOLS | EDIT_TOOLS:
        return None, ""
    tool_input = event["tool_input"]
    if tool in COMMAND_TOOLS:
        command = tool_input["command"]
        if not isinstance(command, str):
            raise TypeError("command is not a string")
        return decide_command(command)
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if not isinstance(path, str):
        raise TypeError("path is not a string")
    return decide_edit(path)


def main() -> int:
    # Fail closed (ISSUE-013): any unexpected input or error asks the user.
    try:
        decision, reason = _decide(json.load(sys.stdin))
    except Exception as exc:  # noqa: BLE001 - deliberately broad: never allow on error
        decision = "ask"
        reason = f"Project guard hook could not check this call ({type(exc).__name__}); asking."
    if decision:
        _emit(decision, reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
