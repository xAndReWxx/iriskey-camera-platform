#!/usr/bin/env bash
# P5-T5 (Sprint 7): record and analyse the user's OWN eye. Run it on the Pi desktop
# (screen, mouse, keyboard), from a terminal:
#
#     ~/iriskey-camera-platform/scripts/eye_session.sh [subject-code]   # default s001
#
# Visible light only: the IR boards must be unplugged. Nothing is recorded before you
# press Enter for a clip. Recordings are sealed (S7-T1) in ~/iriskey-data/subjects/<code>;
# the analysis runs here and writes numbers only (no images) next to the log in ~.
# Delete everything later with: .venv/bin/python -m iriskey delete-subject <code> --yes
set -u
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
SUBJECT="${1:-s001}"
STAMP="$(date +%Y%m%dT%H%M%S)"
LOG="$HOME/iriskey-eye-$STAMP.log"            # events only: names and numbers
RESULTS="$HOME/iriskey-eye-$STAMP-results.jsonl"
MARK="$(mktemp)"                              # bursts newer than this are this session's
trap 'rm -f "$MARK"' EXIT

ask() { read -r -p "$1 [y/N] " answer; [[ "$answer" == [yY] ]]; }

echo "IrisKey P5-T5: your own eye, visible light only (subject $SUBJECT)."
ask "Are the IR boards unplugged?" || { echo "Please unplug them first."; exit 1; }
ask "Do you consent to recording your own eye now?" || { echo "Stopped. Nothing recorded."; exit 1; }
pgrep -f "iriskey (run|record|still)" >/dev/null && { echo "IrisKey is already running: stop it first."; exit 1; }

# --- 1. aiming: preview only, nothing is saved ------------------------------------
echo
echo "AIMING: a preview window opens (it can take ~10 s). Move until your eye is"
echo "sharp and in the middle, about 12.5 cm from the lens. Nothing is saved now."
"$PY" -m iriskey run --preview --seconds 300 >>"$LOG" 2>&1 &
RUN=$!
sleep 4
"$PY" scripts/preview_proxy.py --connect 127.0.0.1:8090 --listen-port 8091 2>>"$LOG" &
PROXY=$!
sleep 1
vlc --no-audio --network-caching=300 tcp://127.0.0.1:8091 >/dev/null 2>&1 &
VLC=$!
read -r -p "Press Enter when your eye is sharp and centred (the preview then closes)... "
kill "$VLC" 2>/dev/null
kill -INT "$RUN" 2>/dev/null
wait "$RUN" 2>/dev/null
kill "$PROXY" 2>/dev/null
wait "$PROXY" 2>/dev/null
sleep 1

# --- 2. three clips: 7 s video + a 5 s raw burst each -----------------------------
clip() {
    echo
    echo "CLIP $1: $2"
    read -r -p "Keep your head still. Press Enter to record (or type s + Enter to skip): " answer
    if [[ "$answer" == [sS] ]]; then echo "skipped"; return; fi
    for i in 3 2 1; do echo "  $i"; sleep 1; done
    echo "  RECORDING (about 10 s)..."
    "$PY" -m iriskey record --seconds 7 --burst 5 --subject "$SUBJECT" >>"$LOG" 2>&1
    echo "  done (exit code $?)"
}
clip 1 "look straight at the lens, keep still, blink normally"
clip 2 "look straight, then blink slowly 3 times"
clip 3 "small slow eye moves: left, right, up, down, back to the lens"

# --- 3. analysis on the Pi (numbers only) ------------------------------------------
echo
echo "Analysing (this takes about a minute per clip)..."
find "$HOME/iriskey-data/subjects/$SUBJECT" -maxdepth 1 -name 'burst-*' ! -name '*.partial' \
    -newer "$MARK" | sort | while read -r rec; do
    report="$("$PY" scripts/eye_analysis.py --recording "$rec" 2>>"$LOG")"
    [[ -n "$report" ]] && echo "{\"recording\": \"$(basename "$rec")\", \"report\": $report}" >>"$RESULTS"
done
echo
echo "Finished. Results: $(basename "$RESULTS") ($(wc -l <"$RESULTS" 2>/dev/null || echo 0) clips)."
echo "Tell Claude in the chat that you are done."
