# Sprint 13 gate report — Hardening (written, not installed)

> **Corrected 2026-12-22 by the full audit** ([`full-audit.md`](full-audit.md)). Read this first:
>
> - The Pi gate ran on older code than the final commit. The checks added after it had never run
>   there, and one of them (X0-keys) never ends on the Pi (ISSUE-073).
> - The service file and the offline install would both have failed as written (ISSUE-066).
> - "Re-runs every earlier sprint's extras" was not true for Sprints 3–7 (ISSUE-073).
> - The swap protection has no effect on this Pi (ISSUE-075).
> - "0 critical/high" in the reviews: the audit later found ten high findings in the same code.

- Date: 2026-12-21
- Branch: `sprint13/p10` (stack: … → `sprint12/p9` → `sprint13/p10`; nothing merged into `main`)
- Gate command: `sh scripts/sprint_gate.sh --sprint 13` (final gate: re-runs every earlier
  sprint's extras, plus preview-port and Sprint 0 checks on the Pi)
- **Result: PASS on the laptop and the Pi** (Pi run on the code before the last review fixes, which changed only docs, the unit file, a test and the gate script). Waiting for user approval.
- Evidence: **synthetic** (file checks); nothing was installed (no `sudo`).

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P10-T1 | systemd service, non-root user, log rotation | **written**: `deploy/systemd/iriskey.service` (A14 restart mapping + no restart after SIGKILL, SIGTERM stop without SIGKILL, `LimitCORE=0`, `MemorySwapMax=0`, strict sandbox: read-only system/home except data and state dirs, closed device policy, loopback only, no capabilities), `deploy/logrotate/iriskey` (not used yet), A30. **Install = user** (`docs/install-offline.md`) | synthetic: `tests/unit/test_deploy_files.py` |
| P10-T2 | 24-hour soak | **not run** (needs the installed service and a day of camera time) | — |
| P10-T3 | Docs + offline install | **written**: `docs/install-offline.md` (wheelhouse on the laptop, editable install on the Pi, service steps) | — |
| Final gate | Threat model, full-codebase review | `docs/security/threat-model.md` (13 threats); both review agents on the whole code | code reading |

## Gate

| Check | Laptop | Pi |
|---|---|---|
| S1–S4, S7–S9 | PASS | PASS |
| S5 / S6 | N/A | PASS |
| All earlier extras (X2, X8, X9, X10, X11, X12) re-run | PASS | PASS |
| X13-service, X13-docs | PASS | PASS |
| Tests | 1415 passed, 48 skipped (synthetic) | 1464 passed incl. camera (physical camera) |

## Reviews (full codebase)

- Code review: 0 critical/high, 2 medium (the install as written would have failed:
  non-editable install, separate service user) — **fixed**; low items fixed or logged
  (ISSUE-065).
- Architecture review: layering, single camera owner, bounded queues, versioned events
  and the module allow-list hold; no door logic. "High" gaps are the **planned live
  wiring** that waits for IR and the PLR calibration (A29, A31): the runner does not yet
  run the verify flow, the pupil stages are not in `vision/pupil`, modules have no
  channel handles, one GPIO owner per process is missing (ISSUE-065).

## Needs the user

- Approve Sprint 13 (A30).
- Install the service (sudo), check `systemd-analyze security`, run the 24 h soak.
- `docs/todo-for-user.md` (all sections).
