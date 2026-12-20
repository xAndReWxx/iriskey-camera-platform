# Sprint 6 gate report — Pupil and quality (non-human targets)

- Date: 2026-12-21
- Branch: `sprint6/p5` (stack: … → `sprint5/p4` → `sprint6/p5`; nothing merged into `main`)
- Gate command: `scripts/sprint_gate.sh --sprint 6`
- **Result: PASS on laptop and Pi.** Waiting for user approval.
- Evidence: **synthetic** eyes for accuracy (an **upper bound**, not real performance); **physical camera** for speed and false detections (no eye in view). No human eye was imaged (P5-T5 → Sprint 7, after consent and encryption).

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P5-T1 | Synthetic eye generator with ground truth | done (`tests/fixtures/synth_eye.py`) | seeded, parametric: pupil centre/axes/angle (sub-pixel, 4x supersampled), iris texture, sclera, glints, upper/lower lids, blur, noise; ground truth incl. visible pupil fraction and blink |
| P5-T2 | `PupilDetector` (sub-pixel ellipse) | done (`modules/eye/detector.py`) | synthetic: centre error < 0.3 px clean, < 0.5 px with glint + noise at any position, < 1.5 px with a lid over 1/4 of the pupil; diameter < 0.5–2 px; pupils 20–120 px; oval + angle; closed eye, no eye, flat, black, saturated → none. Replay on a printed target: **not done** (no printed target, D19) |
| P5-T3 | `PupilTracker`, mm scale, blink/occlusion flags | done (`tracker.py`, `calibration.py`) | synthetic replay of a PLR-like diameter curve with a 100 ms blink: diameter in mm within 0.08 mm, blink found (100 ± 20 ms), long closures `lost` not blink, partial lid `occluded`. mm scale **calculated** from 12.5 cm (14.19 px/mm, `p2-t3.md`); a measured px/mm can be configured |
| P5-T4 | `IrisQuality` | done (`quality.py`) | synthetic: good eye passes (iris 167 px for 166); each failure names its reason: `iris_small`, `blur`, `occluded`, `pupil_ratio`, `glints` (`no_pupil`, `no_iris`) |
| P5-T5 | First real-eye video | **Sprint 7** (PLAN.md): needs consent and the S7 security items first | — |

Plan deviation (A16): one composite module `eye` (`src/iriskey/modules/eye/`: detector → tracker → quality on one thread, one budget) instead of separate `modules/pupil/` and `modules/quality/` modules, which may not import each other.

## Speed (D20: processing p95 < 8 ms at eye-60)

| Case | Evidence | p50 | p95 | max |
|---|---|---|---|---|
| `eye` module, eye present (quality every 6th frame) | synthetic frames, timed on the Pi (final code) | 3.3 ms | 6.1 ms | 6.6 ms |
| lid over the pupil | synthetic, Pi | 3.3 ms | 6.0 ms | 6.5 ms |
| big pupil (100 px) | synthetic, Pi (before ISSUE-049 fixes) | 4.0 ms | 6.5 ms | 6.8 ms |
| fast 20 px jumps on every frame | synthetic, Pi | 6.7 ms | 7.7 ms | 8.1 ms |
| no eye, a dark distractor in view | synthetic, Pi | 3.4 ms | 5.1 ms | 5.3 ms |
| eye present, then gone | synthetic, Pi | 3.3 ms | 6.2 ms | 9.5 ms |
| platform `run` with `eye` on, 20 s, no eye in view | **physical camera** | — | 2.3 ms | — |

Physical camera run: 1194 frames, 0 overruns, 0 bus drops, exit 0, **0 % pupil found** (no false pupils). The scene was dark and flat: a weak false-positive test.

Speed work on the Pi (each step measured): full-frame 4x area reduction (3 ms) → strided view; region median → sparse sample; `np.gradient` → central difference; quality on OpenCV (6.3 → 2.9 ms); tracking hint from the last pupil skips the search (module p95 8.9 → 6.0 ms).

## Reviews
- Code review (Sprint 6): pass, no critical/high. Two medium findings fixed (ISSUE-049: pupil at the frame edge mismeasured; search cost while the eye is away), plus low items. One of my fixes (refit after any hinted move > 1 px) raised the Pi p95 to 8.8 ms; caught by the timing check and limited to fast movements. Open (low): a frame width other than 1536/2304/4608 without a context fails the module with a clear error.

## Gate results
| Check | Laptop (synthetic) | Pi (physical camera) |
|---|---|---|
| S1 ruff incl. S rules | PASS | PASS |
| S2 pip-audit | PASS | PASS |
| S3 detect-secrets | PASS (149 files) | PASS |
| S4 no biometric files tracked | PASS | PASS |
| S5 data permissions | N/A | PASS |
| S6 listening ports | N/A | PASS (22 only) |
| S7 config/profile input | PASS | PASS |
| S8 dangerous calls | PASS (106 files) | PASS |
| S9 no output outside events | PASS (47 runtime files) | PASS |
| Tests | **951 passed**, 41 skipped (final commit `520629b`) | **993 passed** incl. `hw` (commit `642fe6f`; the final commit changes one line in the detector, its 62 eye tests pass on the Pi) |

## Open
- Real eyes (Sprint 7): limits in `quality.py` are starting values; tune on the user's own eye (visible light, consent, encryption first).
- A measured px/mm (printed target) when printing is possible; until then mm values are estimates from the distance.
- User decisions still open from Sprint 3: `buffer_count` 3 (ISSUE-035), ISSUE-038.
