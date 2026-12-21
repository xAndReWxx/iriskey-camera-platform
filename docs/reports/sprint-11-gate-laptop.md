| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 219 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 5 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 159 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 73 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X11-limits | PASS | stimulus limits in code, not configurable; < 3 Hz; LED on its own pin: 10 passed in 0.49s |
| X11-led-off | PASS | LED off at the end of a flash, on close, on crash and SIGTERM, on GPIO error: 4 passed, 1 skipped in 0.58s |
| X11-liveness-gate | PASS | match refused if liveness skipped/failed; liveness never passes uncalibrated: 6 passed in 2.18s |
| X11-timestamps | PASS | non-monotonic timestamps invalidate the attempt: 2 passed in 0.19s |
| X1-kill | PASS | 73 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 1394 passed, 48 skipped in 214.27s (0:03:34) |

**Gate: PASS**
