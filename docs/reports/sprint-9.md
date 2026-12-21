# Sprint 9 gate report — Iris recognition core (synthetic)

- Date: 2026-12-21
- Branch: `sprint9/p7` (stack: … → `sprint8/p6-ir` → `sprint9/p7`; nothing merged into `main`)
- Gate command: `sh scripts/sprint_gate.sh --sprint 9`
- **Result: PASS on the laptop and the Pi.** Waiting for user approval.
- Evidence: **synthetic** irises only (`tests/fixtures/synth_eye.py` with `iris_pattern`:
  a seeded polar texture = one "person"). Results are an upper bound. No real eye, no IR.

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P7-T1 | `IrisSegmenter` (integro-differential operator, lid/glint/lash mask) | done in `src/iriskey/vision/iris/` (A24, A25); accuracy vs **manual annotations not done** (needs NIR images) | synthetic: iris circle within 3 px of the truth (pupil 0.18–0.67 of the iris, off-centre pupil, lid), malformed/adversarial images refused cleanly |
| P7-T2 | Evaluate open-iris | **not run**: package not installed (laptop or Pi); nothing installed (`docs/reports/p7-t2.md`) | baseline only (synthetic) |
| P7-T3 | Rubber-sheet normalisation | done: 32 x 256, mask | synthetic: strip correlation > 0.8 across pupil size/position |
| P7-T4 | 1-D Log-Gabor encoding + mask | done: 14 336 bits, format `iris-a24-v1` | synthetic: deterministic, balanced bits, fragile bits masked |
| P7-T5 | Masked fractional HD + rotation | done: normalised HD, ±8 samples | synthetic: HD(x,x)=0, symmetry, rotation found with sign, genuine ≤ 0.25 vs impostor ≥ 0.35 |

Timing (synthetic, pupil detect + segment + normalise + encode per image): laptop
12.7 ms, **Pi 52 ms** (median). Over the 8 ms per-frame budget: iris work runs only on
selected frames (A25).

## Gate

| Check | Laptop | Pi |
|---|---|---|
| S1–S4, S7–S9 | PASS | PASS |
| S5 data dir / S6 ports | N/A | PASS / PASS (22 only) |
| X9-malformed (malformed/adversarial images fail cleanly) | PASS | PASS |
| X9-matcher (HD(x,x)=0, symmetry, rotation, determinism) | PASS | PASS |
| X9-print-screen | INFO: not run (needs NIR images after the IR gate) | INFO |
| Tests | 1269 passed, 47 skipped (synthetic) | 1317 passed incl. camera (physical camera) |

## Reviews

- Code review: 0 critical/high, 3 medium, 9 low. Architecture review: 2 high (no code
  format version; `repr` printed template bits), 5 medium. **All high and medium fixed**
  (ISSUE-061): format version, safe `repr`, validated read-only codes, normalised HD,
  wider segmenter range, library moved to `src/iriskey/vision/iris` (A25).

## Open findings

| Issue | Severity | What |
|---|---|---|
| ISSUE-061 (open part) | low | pupil stages still in `modules/eye` (move to `vision/pupil` in Sprint 12, A25) |
| P7-T1 acceptance | — | accuracy vs manual annotations on NIR frames (needs IR + the user's eye) |

## Needs the user

`docs/todo-for-user.md` (Sprint 9): approve A24/A25; decide on open-iris (separate venv
on the laptop); after the IR gate, NIR images + annotations and the print/screen tests.
