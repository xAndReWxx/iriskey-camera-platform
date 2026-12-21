# Sprint 11 gate report — PLR liveness (synthetic)

- Date: 2026-12-21
- Branch: `sprint11/p8` (stack: … → `sprint10/p7-eval` → `sprint11/p8`; nothing merged into `main`)
- Gate command: `sh scripts/sprint_gate.sh --sprint 11`
- **Result: PASS on the laptop and the Pi.** Waiting for user approval.
- Evidence: **synthetic** (fake GPIO, synthetic PLR curves with exact ground truth).
  **No LED was flashed on the real Pi and no eye was recorded.**

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P8-T1 | Stimulus controller (visible LED, < 3 Hz hard limit) | done: `stimulus/controller.py` (BCM 27 only; limits are constants, per pin for the process; watchdog off; events on a delivery thread; onsets to the results channel). LED-to-frame sync (P2-T5) **not measured** (needs the LED wired) | synthetic: 3 Hz refused (also across rebuilt controllers), length/on-fraction/session caps, off at end/close/crash/SIGTERM/GPIO error, blocking sink cannot keep it on |
| P8-T2 | PLR curve + features | done: `vision/plr.py` (BPD, CA, CA/BPD, LAT, CV, t63) | synthetic: features within tolerance (CA 6 %, LAT 30 ms, CV 15 %, t63 10 %) at 60/120 fps with blinks; glitches and gaps refused or removed |
| P8-T3 | Liveness rules | skeleton: `vision/liveness.py` never passes without a data calibration; plan + report template `docs/reports/p8-t3-plan.md` (**not ISO/IEC 30107-3**) | synthetic |
| A16 | Results channel | built: `core/results.py` | synthetic |

## Gate

| Check | Laptop | Pi |
|---|---|---|
| S1–S4, S7–S9 | PASS | PASS |
| S5 / S6 | N/A | PASS / PASS (22 only) |
| X11-limits (not configurable, < 3 Hz, own pin) | PASS | PASS |
| X11-led-off | PASS | PASS |
| X11-liveness-gate (match refused if liveness skipped/failed) | PASS | PASS |
| X11-timestamps (non-monotonic invalidates) | PASS | PASS |
| X1-kill | PASS | PASS |
| Tests | 1394 passed, 48 skipped (synthetic) | 1443 passed incl. camera (physical camera) |

## Reviews

Code review: 0 critical/high, 5 medium. Architecture review: 1 high (A16 results
channel missing), 8 medium. High and medium fixed (ISSUE-063).

## Open findings

| Issue | Severity | What |
|---|---|---|
| ISSUE-063 (open) | low | onsets stored with a raw burst; 5 s burst limit vs 6.5 s PLR protocol (decision); one GPIO backend in `app/` |
| ISSUE-059 | high | LED (like IR) stays on after `kill -9`: hardware time limit |
| P8-T3 calibration | — | needs PLR recordings (`docs/reports/p8-t3-plan.md`) |

## Needs the user

`docs/todo-for-user.md` (Sprint 11): approve A28/A29; wire the LED; P2-T5; PLR recordings.
