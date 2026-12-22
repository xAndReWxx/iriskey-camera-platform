# Sprint 12 gate report — Integration (synthetic replay)

> **Corrected 2026-12-22 by the full audit** ([`full-audit.md`](full-audit.md)): "print spliced
> before the baseline → refused" was true, but a print swapped for another living person **after**
> the baseline gave a match (ISSUE-069, fixed). The random flash time of A29 is not built. All
> eyes in these tests are drawn by a program.

- Date: 2026-12-21
- Branch: `sprint12/p9` (stack: … → `sprint11/p8` → `sprint12/p9`; nothing merged into `main`)
- Gate command: `sh scripts/sprint_gate.sh --sprint 12`
- **Result: PASS on the laptop and the Pi.** Waiting for user approval.
- Evidence: **synthetic replay** (sealed recordings of synthetic eyes with a modelled
  light reflex, read back like camera recordings). No real eye, no IR, no LED.

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P9-T1 | Verify flow: capture → quality → liveness → segment → encode → match → events | done on **replay** (`app/verify_flow.py`); the live wiring waits for IR + PLR calibration (A29, A31) | synthetic replay: live genuine → match; no reflex (print/screen) → refused; live impostor → no match; no calibration → refused; print spliced before the baseline → refused; dropped frames → invalid |
| P9-T2 | Example external consumer (no door logic) | done: `examples/consumer/iriskey_consumer.py` (stdlib only) + HMAC-signed events (`events.key`) | synthetic: forged, unsigned, duplicate, stale, malformed refused; real bus output accepted; imports nothing from IrisKey |
| P9-T3 | MQTT/HTTP sink | not needed (no real consumer yet) | — |

## Gate

| Check | Laptop | Pi |
|---|---|---|
| S1–S4, S7–S9 | PASS | PASS |
| S5 / S6 | N/A | PASS / PASS (22 only) |
| X12-signed, X12-consumer, X12-abuse-replay | PASS | PASS |
| X12-abuse-hw (print, screen, covered camera on hardware) | INFO: not run (needs IR, LED, calibration) | INFO |
| X1-kill | PASS | PASS |
| Tests | 1411 passed, 48 skipped (synthetic) | first version 1456 passed incl. camera; final code checked by the Sprint 13 Pi gate (superset) |

## Reviews

Code review: 0 critical/high, 5 medium. Architecture review: 0 high, 8 medium. Fixed
(ISSUE-064): probe only from the liveness baseline (splice attack), dropped frames →
invalid, `attempt_id`/`input` in events, consumer ordering and crash fixes, signing only
for camera commands, optional-envelope-key rule. Open before the live wiring (A31):
`vision/pupil` move, per-frame part as a module, Ed25519 signatures, RFC 8785 JSON.

## Needs the user

`docs/todo-for-user.md` (Sprint 12): approve A29/A31; `init-keys` on the Pi creates
`events.key`; hardware abuse tests later.
