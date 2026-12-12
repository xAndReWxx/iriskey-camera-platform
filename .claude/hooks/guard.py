"""Claude Code PreToolUse hook: deny destructive commands, ask before privileged ones.

Reads the hook JSON from stdin and prints a permission decision as JSON.
Rules come from docs/reference/plan-detailed.md section 12 and AGENTS.md rule 5.
"""

from __future__ import annotations

import json
import re
import sys

DENY: tuple[tuple[str, str], ...] = (
    (r"\bmkfs(\.\w+)?\b", "formats a filesystem"),
    (r"\bdd\b[^;&|\n]*\bof=/dev/", "writes raw to a block device"),
    (r"\bwipefs\b", "wipes filesystem signatures"),
    (r"\b(s|g)?fdisk\b", "edits a partition table"),
    (r"\bparted\b", "edits a partition table"),
    (r"\brpi-eeprom-update\b", "updates the Pi firmware"),
    (r"\brm\s+(-\S+\s+)*-\w*[rR]\w*\s+(-\S+\s+)*/\*?(\s|$|['\"])", "removes the root filesystem"),
    (r"--no-preserve-root", "removes the root filesystem"),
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


def main() -> int:
    try:
        event = json.load(sys.stdin)
        tool = event.get("tool_name", "")
        tool_input = event.get("tool_input") or {}
    except (ValueError, AttributeError):
        _emit("ask", "Project guard hook could not read its input; asking to be safe.")
        return 0
    decision, reason = None, ""
    if tool in COMMAND_TOOLS:
        decision, reason = decide_command(str(tool_input.get("command", "")))
    elif tool in EDIT_TOOLS:
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        decision, reason = decide_edit(str(path))
    if decision:
        _emit(decision, reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
