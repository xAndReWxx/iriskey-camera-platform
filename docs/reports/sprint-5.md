# Sprint 5 gate report — Vision-module framework

- Date: 2026-12-20
- Branch: `sprint5/p4` (stack: `sprint3/p2-t1` → `p2-t2` → `p2-t3` → `sprint4/p3-t1` → `sprint5/p4`; nothing merged into `main`)
- Gate command: `scripts/sprint_gate.sh --sprint 5`
- **Result: laptop PASS; Pi: S1–S9 PASS, tests blocked by a kernel camera-driver hang (ISSUE-048) — rerun after a reboot.**
- This gate also covers Sprints 3–4 (no separate Sprint 3 gate was run; D19). Reviews: Sprint 3–4 code review (PASS, 5 low fixed: ISSUE-043–046), Sprint 5 code review and architecture review (no critical/high bug; findings fixed: ISSUE-047).

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P4-T1 | `VisionModule` + manifest + registry + config | done | synthetic: a module is enabled/disabled through `config/iriskey.yaml` `modules:`; registry by **name only** (`iriskey.modules.AVAILABLE`), import paths refused |
| P4-T2 | `ModuleRunner` (thread, budgets, isolation) | done | synthetic fault injection (exception, hang, budget, forbidden event): `module_failed`, camera keeps running; **physical camera**: `frame_stats` on eye-60 for 10 s, 592 of 594 frames processed, 0 bus drops, exit 0 |
| P4-T3 | `EventBus`, schema v1, JSONL + callback sinks | done | synthetic: crafted payloads refused (unknown fields, image arrays, bytes, lists, dicts, NaN, long text, 2048-bit ints); JSONL 0600, symlink refused |
| P4-T4 | Compatibility test | done | `tests/compat/test_module_compat.py`: `camera/` never imports `modules/`; modules never import each other; a new module runs on the unchanged camera stack |

## Design (what Sprint 6 builds on)
- `core/module.py`: `VisionModule.open(ModuleContext)` (size, fps, profile, calibration numbers) → `process(frame)` → events; `close()`. The manifest declares name, version, **events with their fields**, bus policy (`latest`/`fifo`), queue, budget (default 8 ms, D20).
- `core/module_runner.py`: one thread + one FrameBus subscription per module; watchdog for hangs; fails a module after 120 budget overruns in a row; registers the module's events on the EventBus.
- `core/events.py`: schema v1 = v0 envelope + per-event field lists; module events registered at run time (core never changes for a new module). EventBus with two lanes (core lifecycle/error events first, never dropped behind module data), non-blocking publish and close.
- `modules/frame_stats.py`: reference module (Y-plane mean/std every N frames).
- A16 (provisional): per-frame results at 60 fps go through an in-process results channel (Sprint 6), not events; detector → tracker → quality as one composite pipeline module.

## Gate results

### Laptop (Windows 11, Python 3.13) — evidence: synthetic
| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 137 files + git history clean |
| S4 | PASS | no biometric files tracked |
| S5/S6 | N/A | Pi only |
| S7 | PASS | 4 profiles + config valid; hostile input rejected |
| S8 | PASS | 95 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 42 runtime files: no print/log; events only through core.events |
| Tests | PASS | 880 passed, 41 skipped |

### Pi (Python 3.13.5, physical camera)
| Check | Status | Detail |
|---|---|---|
| S1–S4, S6–S9 | PASS | as above; only TCP 22 listening |
| S5 | PASS (after fix) | first run FAIL: 17 manual IR-trial files in `~/iriskey-data/ir-test/` were 0664 (made with `rpicam-vid` on 2026-12-15); tightened to 0600 (dirs 0700), nothing deleted |
| Tests | **BLOCKED** | first run (before the review fixes): **910 passed**. Second run (final code): 9 failed / 6 errors, all "camera busy": a SIGKILLed camera holder of the hw ownership test hung in the ISP driver (ISSUE-048, kernel state D). SIGKILL cycles are now opt-in; **rerun after a reboot** |

## Open
- Pi: reboot, then rerun `scripts/sprint_gate.sh --sprint 5` (expected PASS).
- ISSUE-047 L2 and the architecture notes for Sprint 11 (fifo backlog events, LED stimulus port).
- User decisions still open from Sprint 3: `buffer_count` 3 (ISSUE-035), ISSUE-038 (Windows-only flaky timing tests).
