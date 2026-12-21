| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 198 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 5 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 143 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 64 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X9-malformed | PASS | malformed/adversarial images and inputs fail cleanly (no crash): 20 passed in 7.18s |
| X9-matcher | PASS | HD(x,x)=0, symmetry, rotation, determinism (synthetic): 7 passed in 9.09s |
| X9-print-screen | INFO | printed-iris and screen tests not run: need NIR images of a real eye and the IR gate (Sprint 8); listed in docs/todo-for-user.md |
| Tests | PASS | 1269 passed, 47 skipped in 183.04s (0:03:03) |

**Gate: PASS**
