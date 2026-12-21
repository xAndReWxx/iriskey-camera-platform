| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 208 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 5 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 151 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 68 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X10-templates | PASS | templates sealed (no plaintext), forged/moved/other-key refused, deleted with the subject: 9 passed in 4.62s |
| X10-no-score-list | PASS | results/events never expose the gallery score list: 1 passed in 2.03s |
| X10-enrol-quality | PASS | enrolment requires passing quality: 1 passed in 1.03s |
| Tests | PASS | 1328 passed, 47 skipped in 210.11s (0:03:30) |

**Gate: PASS**
