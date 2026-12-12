@AGENTS.md

## Claude Code specifics
- Hooks (`.claude/settings.json`, scripts in `.claude/hooks/`, need `python` on PATH and the dev venv):
  - `guard.py` (PreToolUse) **denies** disk/firmware commands (`mkfs`, `dd of=/dev/`, `wipefs`,
    `fdisk`, `parted`, `rpi-eeprom-update`, `rm -rf /`) and **asks** before `sudo`, `apt`,
    `systemctl` or touching `config.txt`. It matches words anywhere in a shell command, so write
    docs that mention them with the Edit/Write tools, not shell heredocs (ISSUE-010).
  - `lint.py` (PostToolUse) runs ruff (incl. `S`) and a format check on every edited `.py` file.
- Skills: `pi-camera-engineering` (before touching the camera), `camera-benchmarking` (any
  performance measurement).
- Agents (read-only): `code-reviewer`, `architecture-reviewer` (from Sprint 1).
- The runtime must work offline on the Pi; no cloud services in the runtime path.
- Use the read-only `code-reviewer` agent at every sprint gate. Only the main session edits files.
