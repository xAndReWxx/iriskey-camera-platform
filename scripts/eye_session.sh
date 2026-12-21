#!/usr/bin/env bash
# P5-T5 (Sprint 7): record and analyse the user's OWN eye. Run it on the Pi desktop
# (screen, mouse, keyboard), from a terminal:
#
#     ~/iriskey-camera-platform/scripts/eye_session.sh [subject-code]   # default s001
#
# Visible light only: the IR boards must be unplugged. A window shows the camera on
# this screen (no network). Nothing is recorded until you press R in the window.
# Recordings are sealed (S7-T1) in ~/iriskey-data/subjects/<code>; the analysis runs here
# and writes numbers only (no images) to ~/iriskey-eye-<time>-results.jsonl.
# Delete everything later with: .venv/bin/python -m iriskey delete-subject <code> --yes
set -u
cd "$(dirname "$0")/.." || exit 1
SUBJECT="${1:-s001}"

ask() { read -r -p "$1 [y/N] " answer; [[ "$answer" == [yY] ]]; }

echo "IrisKey P5-T5: your own eye, visible light only (subject $SUBJECT)."
ask "Are the IR boards unplugged?" || { echo "Please unplug them first."; exit 1; }
ask "Do you consent to recording your own eye now?" || { echo "Stopped. Nothing recorded."; exit 1; }
if pgrep -f "iriskey (run|record|still)|eye_capture.py|preview_proxy.py" >/dev/null; then
    echo "An earlier IrisKey session is still running. Press Ctrl+C in its terminal first."
    exit 1
fi

cat <<'EOF'

A window opens (a few seconds). Sit about 12.5 cm from the lens, eye on the green cross.
  E / e  brighter / darker (exposure)     G / g  more / less gain (both switch AE off)
  R      record 5 s (try: 1. look straight  2. blink slowly 3 times  3. small eye moves)
  Q      quit; the analysis then runs here
  A      auto exposure on/off (starts ON; the status line shows what the camera chose)
Aim for "level" about 80-150 and a sharp eye before you press R.
EOF
.venv/bin/python scripts/eye_capture.py --subject "$SUBJECT"
