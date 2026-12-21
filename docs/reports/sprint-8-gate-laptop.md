| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | FAIL | allowlist pragma outside pyproject.toml: docs/ISSUES.md |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 5 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 134 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 58 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X8-ir-limits | PASS | IR interlock: max on-time, duty, rest, deadline and watchdog force-off (code): 23 passed in 1.54s |
| X8-ir-forced-off | PASS | IR forced off on crash, exit, SIGTERM, GPIO error, close: 6 passed, 1 skipped in 2.19s |
| X8-ir-not-by-config | PASS | IR not enabled by config alone (approved exposure doc + hardware flag + run-time arm); the repo's exposure doc is not approved: 27 passed in 0.39s |
| X8-gpio-allow-list | PASS | GPIO pins outside the allow-list refused; outputs claimed and closed low: 14 passed in 0.14s |
| X8-docs | PASS | safety + consent documents tracked; shipped config: IR disabled, hardware not ready |
| X1-kill | PASS | 58 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 1215 passed, 47 skipped in 140.89s (0:02:20) |

**Gate: FAIL**
