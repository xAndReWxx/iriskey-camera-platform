| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 226 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 5 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 163 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 74 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X12-signed | PASS | events HMAC-signed; any change breaks the signature: 2 passed in 0.81s |
| X12-consumer | PASS | consumer refuses forged/unsigned/duplicate/stale events; imports nothing from core; no door logic: 4 passed in 0.11s |
| X12-abuse-replay | PASS | replay abuse: no light reflex (print/screen) refused, wrong person no match: 3 passed in 62.59s (0:01:02) |
| X12-abuse-hw | INFO | print, screen and covered-camera tests on hardware not run: need IR, the LED and a PLR calibration (docs/todo-for-user.md) |
| X1-kill | PASS | 74 runtime files never signal or kill a process (ownership only reports) |
| Tests | FAIL | 1 failed, 1410 passed, 48 skipped in 289.43s (0:04:49) |

**Gate: FAIL**
