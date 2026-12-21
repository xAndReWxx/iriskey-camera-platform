# Sprint 7 gate report — First real eye (security first)

- Date: 2026-12-21
- Branch: `sprint7/p6` (stack: … → `sprint6/p5` → `sprint7/p6`; nothing merged into `main`)
- Gate command: `sh scripts/sprint_gate.sh --sprint 7`
- **Result: PASS on laptop and Pi.** Waiting for user approval.
- Evidence: **synthetic** for the security code; **physical camera** for the Pi hardware tests,
  network check and key/swap checks; **replay** of physical camera recordings for the real eye
  (user's own eye, visible light, consent; numbers only left the Pi).

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| S7-T1 | Encryption at rest + key handling | done (`core/sealed.py`, `core/secret_file.py`, `core/layout.py`; A17) | synthetic: every file the app writes (bursts incl. `.partial`, video, stills, metadata) starts sealed, a watcher saw only sealed files while writing; tamper, swapped/removed chunks, cut-off end, wrong key, file moved to another recording/subject, plain file in place of a sealed one → refused; crash salvage keeps every committed byte. Physical camera: sealed raw burst + sealed video on the Pi (0 recorder drops, video decodes through a pipe) |
| S7-T2 | Preview stream authentication | done (`sinks/preview_auth.py`, A18) | synthetic: wrong token, silent client, junk, replayed answer → no video, encoder never starts; the token never crosses the network; idle logins cannot block viewers. Physical camera: logged-in preview while recording |
| S7-T3 | Subject data deletion | done (`delete-subject`, A19) | synthetic: deletes one subject only (incl. `.partial`), never follows symlinks, refused while the camera is owned, incomplete deletion reported. Physical: dry run on the Pi finds the 8 files of `s001` (1.28 GB) |
| P5-T5 | Record and analyse the user's own eye | done: **honest failure report** `docs/reports/p5-t5.md` | replay: shipped detector finds the pupil in 0–2 % of frames (visible light: low pupil/iris contrast, global darkest spot = a shadow, under-exposure). Experiment (centre crop, lower threshold): up to 52 %. Fix path: IR (Sprint 8), eye-region search, auto exposure |

Plan deviations: the preview login needs a small laptop proxy for VLC
(`scripts/preview_proxy.py`); for aiming on the Pi screen `scripts/eye_capture.py` shows the
camera in a local window (no network). Recordings for people go into `subjects/<code>/`.

## Gate

| Check | Laptop | Pi |
|---|---|---|
| S1 ruff incl. S | PASS | PASS |
| S2 pip-audit | PASS (apt not covered, ISSUE-013) | PASS |
| S3 secrets (tree + history) | PASS | PASS |
| S4 no biometric files tracked | PASS | PASS |
| S5 data dir 0700 / files 0600 | N/A | PASS |
| S6 listening ports | N/A | PASS (22 only) |
| S7 hostile config | PASS | PASS |
| S8 no pickle/eval/exec/shell | PASS | PASS |
| S9 no images/names in logs | PASS | PASS |
| Tests | 1062 passed, 45 skipped (synthetic) | 1108 passed incl. camera (physical camera) |

Final Pi run on the final code (`d880c47`, code identical to the report commit): **GATE PASS**, S1–S9 PASS, 1109 tests passed incl. camera (physical camera).

**Gate extras (Sprint 7):**
- Network (physical camera, `scripts/network_check.py`): platform with preview listens only on
  `127.0.0.1:8090` and has no peer; without preview it has no socket at all. **PASS.**
- Keys: `~/.config/iriskey/data.key` and `preview.token` 0600 in a 0700 dir, outside the data
  dir and the repo (checked by the app); `*.key`/`*.token` gitignored; secret scan clean.
- Swap/core dumps (ISSUE-050): zram only, core size 0 on the Pi.

## Reviews

- Mid-sprint code + architecture review: PASS; 2 + 3 medium findings **fixed** (ISSUE-052:
  seals bound to subject/recording/file, no plain fallback, key required by `DataDir`, one
  keys-dir check).
- Final code + architecture review: PASS; 2 medium findings **fixed** (ISSUE-054: per-burst
  exposure labels, shared layout names). No open High/Critical.

## Open findings

| Issue | Severity | What |
|---|---|---|
| ISSUE-053 | high (eye tracking on humans) | pupil not found on the real eye in visible light; needs IR (Sprint 8) and a detector eye-region search |
| ISSUE-051 | low | stop a supervisor before `delete-subject` (procedure) |
| ISSUE-054 | low (accepted) | per-subject results file outside the data dir; login slots can be held for ~3 s |
| ISSUE-052 | low | `eye_analysis.py` repeats `EyePipeline.process` |
| ISSUE-035, ISSUE-038 | — | still open user decisions (unchanged) |

## Needs the user

1. Approve Sprint 7.
2. Keep or delete the eye recordings: `.venv/bin/python -m iriskey delete-subject s001 --yes`
   (on the Pi), plus `~/iriskey-eye-*-results.jsonl` by hand.
3. Back up `~/.config/iriskey/data.key` off the Pi (without it the recordings cannot be read).
4. Re-record with auto exposure and lens 7.74 once the follow-up tool is ready.
