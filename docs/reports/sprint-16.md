# Sprint 16: the signal on the screen

Date: 2026-12-23 · Branch `sprint14/live-path` · Evidence: **synthetic** and **replay**.

`examples/consumer/iriskey_screen.py` is a separate program (Python standard library only, nothing
from IrisKey). It starts the verify command with its own random `attempt_id`, checks signature, age,
repeats and the id, and shows MATCH, NO MATCH or NO DECISION in large letters.

Checked from replayed frames to the word on the screen (`scripts/screen_demo.py`):

| Drawn recording | Screen |
|---|---|
| the enrolled eye, `--demo` | MATCH, with DEMO |
| another eye, `--demo` | NO MATCH, with DEMO |
| a print (no reaction to the flash), `--demo` | NO DECISION, with DEMO |
| the enrolled eye, without `--demo` | NO DECISION |

Refused in the tests: another key, no signature, a changed event, an old one, a repeated one, an answer
to another attempt, a program that stops, floods or says nothing.

**Not done:** a run with the real camera, and the door relay (S16-T3, only after the screen version is
approved). The clocks of the Pi and the computer must agree within 5 to 10 seconds.

## Sprint gate (one gate for Sprints 8 part 2, 14 and 16, commit `f2bd807`)

| Machine | Result | Tests |
|---|---|---|
| Laptop | PASS | 1740 passed, 50 skipped (they need the Pi) |
| Pi, with the camera tests | PASS | 1790 passed, 1 skipped (needs a display) |

On the Pi: at most 71 °C, not slowed down, at least 1.5 GB of memory free. The camera tests used no
infrared, no GPIO output, and nobody was in front of the camera. Two runs before failed because of the
tests, not the platform (ISSUE-088, ISSUE-089). Tables: `sprint-16-gate-laptop.md`, `sprint-16-gate-pi.md`.
