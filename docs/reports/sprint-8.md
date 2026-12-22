# Sprint 8 gate report — IR gate (software only)

> **Corrected 2026-12-22 by the full audit** ([`full-audit.md`](full-audit.md)): the limits "≤ 25 %
> in 60 s, ≥ 1 s rest, ≤ 120 s" held only for one interlock object. A new one in the same program
> started from zero (ISSUE-068, fixed). The IR limits are placeholders until the calculation is approved.

- Date: 2026-12-21
- Branch: `sprint8/p6-ir` (stack: … → `sprint7/p6` → `sprint7/p6-followups` → `sprint8/p6-ir`;
  nothing merged into `main`)
- Gate command: `sh scripts/sprint_gate.sh --sprint 8`
- **Result: PASS on the laptop and the Pi** (see the table). **Waiting for user approval.**
- **No IR light was switched on and no GPIO output was driven on the real Pi.** Every
  interlock test uses a fake GPIO backend.
- Evidence: **synthetic** (fake GPIO) for all interlock code; **physical** (Pi, read-only)
  for one configuration check (`persist_gpio_outputs`).

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P6-T1 | 850 nm source + ICNIRP calculation | **template only** (`docs/safety/ir-exposure.md`, status TEMPLATE): formulas (cornea/lens 18 000·t^−0.75 / 100 W/m²; retinal thermal weak stimulus 6000/α with R(850) ≈ 0.5), 10× margin, fields for the datasheet, accumulated exposure, hardware checklist. **Needs the user + supervisor** | — |
| P6-T2 | Driver and filter | not started (hardware). Requirement added: **hardware time limit** (ISSUE-059) | — |
| P6-T3 | Focus/pixel density under IR | not started (needs IR) | — |
| P6-T4 | Consent + ethics | **template** `docs/ethics/consent-template.md` | — |
| Gate extra | Software IR interlock | done: `safety/ir.py` (A23), `gpio/` (A22) | synthetic |

Software interlock in short: IR only through `build_ir_interlock` (private token) with
`ir.enabled` + `ir.hardware_ready` + an exposure document whose hash is in the config
**and** in the code's approved list (empty) and whose status line is a dated approval;
then a typed run-time `arm()`. Hard limits in code (config can only tighten): pulse
≤ 5 s, ≤ 25 % in 60 s, ≥ 1 s rest, ≤ 120 s per session, heartbeat from the arming thread
every ≤ 0.5 s. Watchdog thread forces off at the deadline or a missed heartbeat; a GPIO
error trips the interlock, reports `ir_fault`, keeps retrying off and asks the app to
exit; atexit, crash, exit and SIGTERM force off (tested in a child process). The runner
refuses `ir.enabled: true` until Sprint 12 wires IR.

## Gate

| Check | Laptop | Pi |
|---|---|---|
| S1 ruff incl. S | PASS | PASS |
| S2 pip-audit | PASS (apt not covered, ISSUE-013) | PASS |
| S3 secrets (tree + history) | PASS (reviewed false-positive hashes, ISSUE-058) | PASS |
| S4 no biometric files tracked | PASS | PASS |
| S5 data dir 0700 / files 0600 | N/A | PASS |
| S6 listening ports | N/A | PASS (22 only) |
| S7 hostile config | PASS | PASS |
| S8 no pickle/eval/exec/shell | PASS | PASS |
| S9 no images/names in logs | PASS | PASS |
| X8-ir-limits / forced-off / not-by-config / gpio-allow-list | PASS | PASS |
| X8-docs (safety docs tracked and committed; shipped config IR off) | PASS | PASS |
| X1-kill | PASS | PASS |
| Tests | 1215 passed, 47 skipped (synthetic) | 1263 passed incl. camera (physical camera) |

Pi: first Sprint 8 version GATE PASS, 1245 tests incl. camera (physical camera). Final
version (after the review fixes): **GATE PASS, 1263 tests incl. camera** (physical camera).

## Reviews

- Code review: 0 critical; **2 high (safety)**, 7 medium, 9 low. Architecture review:
  **2 high**, 4 medium, 8 low. All high and medium **fixed** (ISSUE-060), except the
  hardware items below; the S3 issue is ISSUE-058.
- The most important finding: on this Pi a GPIO line keeps its last level after the
  program dies (`persist_gpio_outputs = Y`, **ISSUE-059**, checked read-only). Software
  cannot switch IR off after `kill -9` during a pulse, so the IR driver **must** have a
  hardware time limit.

## Open findings

| Issue | Severity | What |
|---|---|---|
| ISSUE-059 | high (IR safety) | GPIO stays at its last level after a kill: hardware time limit required (P6-T2); optional kernel option needs `sudo` |
| ISSUE-060 (open part) | low | IR events not in the versioned schema yet; one GPIO owner in `app/` (Sprint 11/12) |
| ISSUE-036 | high | the existing sensor-controlled IR boards must not be used |
| ISSUE-053/056 | high/medium | visible-light pupil detection; time on missed frames |

## Needs the user

See `docs/todo-for-user.md` (Sprint 8 section): approve A22/A23; LED choice and the
ICNIRP calculation with the supervisor; a driver with a hardware time limit; optional
kernel option (`sudo`, boot config); the visible-LED kill test; the ethics submission.
