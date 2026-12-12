#!/usr/bin/env sh
# IrisKey sprint gate: runs scripts/sprint_gate.py with the project venv.
# Works on the Pi (sh) and on the laptop (Git Bash). Arguments are passed through,
# e.g.  scripts/sprint_gate.sh --sprint 0 --markdown docs/reports/sprint-0-gate.md
set -eu
cd "$(dirname "$0")/.."
if [ -x .venv/bin/python ]; then
    PY=.venv/bin/python
elif [ -x .venv/Scripts/python.exe ]; then
    PY=.venv/Scripts/python.exe
else
    echo "sprint_gate: no .venv found; see docs/setup-pi.md" >&2
    exit 2
fi
exec "$PY" scripts/sprint_gate.py "$@"
