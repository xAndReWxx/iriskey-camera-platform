# Sprint 10 gate report — Enrolment and evaluation (synthetic)

- Date: 2026-12-21
- Branch: `sprint10/p7-eval` (stack: … → `sprint9/p7` → `sprint10/p7-eval`; nothing merged into `main`)
- Gate command: `sh scripts/sprint_gate.sh --sprint 10`
- **Result: PASS on the laptop and the Pi.** Waiting for user approval.
- Evidence: **synthetic** (synthetic irises and score distributions, temporary data dirs).

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P7-T6 | Encrypted template store | done: `sinks/templates.py` (sealed per subject, bound to subject + name, temp file + link + folder sync), `vision/iris/template.py` (format `iris-a24-v1`), `app/biometrics.py` (`Gallery`, `ThresholdSpec`, enrol needs passing quality) | synthetic: no plaintext on disk; forged, truncated, moved, renamed, other-key and plain templates refused; crash leaves only an ignored temp file; deleted with `delete-subject` |
| P7-T7 | DET / EER, subject-level bootstrap CI, permutation test | done: `bench/biometric_eval.py`, `scripts/iris_eval.py`. **No operating threshold**: synthetic classes do not overlap (EER 0, CI [0, 0]); the script refuses a threshold below 3/n impostor comparisons | synthetic: EER of two unit normals 2σ apart within 0.006 of theory; 20 people x 3 takes: 60 genuine / 1710 impostor, genuine ≤ −0.05, impostor ≥ 0.37 (normalised HD) |

## Gate

| Check | Laptop | Pi |
|---|---|---|
| S1–S4, S7–S9 | PASS | PASS |
| S5 / S6 | N/A | PASS / PASS (22 only) |
| X10-templates (sealed, forged/moved/other-key refused, deleted with the subject) | PASS | PASS |
| X10-no-score-list (results/events never carry the score list) | PASS | PASS |
| X10-enrol-quality (enrolment needs passing quality) | PASS | PASS |
| Tests | 1328 passed, 47 skipped (synthetic) | 1376 passed incl. camera (physical camera) |

## Reviews

- Code review: 0 critical/high, 4 medium. Architecture review: 0 high, 6 medium. **All
  medium fixed** (ISSUE-062): FMR targets must be shown by the data (≥ 3/n), bootstrap
  robust, gallery loaded once, probe rotated once (packed popcount), `ThresholdSpec`
  with code format + matcher version, events carry decisions and counts only (no
  distance, no list), per-subject `gallery_error`, crash-safe writes.

## Open findings

| Issue | Severity | What |
|---|---|---|
| P7-T7 threshold | — | needs real NIR data from several people (after the IR gate and ethics approval) |
| ISSUE-062 (open part) | low | identify time at 30 x 64 templates on the Pi not measured |

## Needs the user

`docs/todo-for-user.md` (Sprint 10): approve A26/A27; NIR recordings of enough people
for the operating threshold.
