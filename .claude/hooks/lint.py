"""Claude Code PostToolUse hook: ruff check (incl. S rules) + format check on edited .py files.

Exit 2 sends the findings back to Claude so it fixes them. Uses the project's
pyproject.toml explicitly, so the S rules apply wherever the file lives.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "pyproject.toml"


def _find_ruff() -> str | None:
    for candidate in (ROOT / ".venv" / "Scripts" / "ruff.exe", ROOT / ".venv" / "bin" / "ruff"):
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ruff")


def main() -> int:
    try:
        event = json.load(sys.stdin)
        path = str((event.get("tool_input") or {}).get("file_path", ""))
    except (ValueError, AttributeError):
        return 0
    if not path.endswith(".py") or not Path(path).is_file():
        return 0
    ruff = _find_ruff()
    if ruff is None:
        print("lint hook: ruff not found; run: pip install -e .[dev]", file=sys.stderr)
        return 1
    problems = []
    for args in (["check", "--no-cache"], ["format", "--check", "--no-cache"]):
        # Fixed executable and arguments; the path is the file Claude just edited.
        result = subprocess.run(  # noqa: S603
            [ruff, *args, "--config", str(CONFIG), path],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            problems.append(f"$ ruff {' '.join(args)} {path}\n{result.stdout}{result.stderr}")
    if problems:
        print("ruff found problems in the edited file:\n" + "\n".join(problems), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
