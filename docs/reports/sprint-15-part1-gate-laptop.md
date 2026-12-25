| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 294 files + git history clean |
| S3-names | PASS | 294 files: no home path, no name of this machine |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S5-swap | N/A | swap: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 6 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 211 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 91 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X2-preview-off | PASS | preview stream off by default (code and shipped config): 3 passed in 0.63s |
| X2-preview-bind | PASS | preview binds only the configured address; wildcard/mapped/names refused; LAN needs allow_lan: 12 passed in 1.53s |
| X2-disk-full | PASS | disk full while recording: clean stop, exit 4, no restart loop: 6 passed in 1.68s |
| X2-data-path | PASS | recordings only inside the data root; ../ in config refused: 14 passed in 0.72s |
| X5-modules | PARTIAL | modules only by name from the allow-list; crafted payloads refused; event files 0600: 63 passed, 1 skipped in 1.31s |
| X7-encrypted | PARTIAL | recordings sealed; moved, changed or cut files refused: 52 passed, 2 skipped in 1.43s |
| X7-preview-login | PASS | preview viewers must log in: 13 passed in 5.03s |
| X7-delete | PARTIAL | one subject's data can be deleted: 19 passed, 2 skipped in 3.99s |
| X8-ir-limits | PASS | IR interlock: max on-time, duty, rest, deadline and watchdog force-off (code): 25 passed in 1.69s |
| X8-ir-forced-off | PARTIAL | IR forced off on crash, exit, SIGTERM, GPIO error, close: 6 passed, 1 skipped in 2.01s |
| X8-ir-not-by-config | PASS | IR not enabled by config alone (approved exposure doc + hardware flag + run-time arm); the repo's exposure doc is not approved: 27 passed in 0.61s |
| X8-gpio-allow-list | PASS | GPIO pins outside the allow-list refused; outputs claimed and closed low: 14 passed in 0.21s |
| X9-malformed | PASS | malformed/adversarial images and inputs fail cleanly (no crash): 20 passed in 3.80s |
| X9-matcher | PASS | HD(x,x)=0, symmetry, rotation, determinism (synthetic): 7 passed in 4.84s |
| X10-templates | PASS | templates sealed (no plaintext), forged/moved/other-key refused, deleted with the subject: 9 passed in 2.66s |
| X10-no-score-list | PASS | results/events never expose the gallery score list: 1 passed in 1.21s |
| X10-enrol-quality | PASS | enrolment requires passing quality: 1 passed in 0.80s |
| X11-limits | PASS | stimulus limits in code, not configurable; < 3 Hz; LED on its own pin: 10 passed in 0.59s |
| X11-led-off | PARTIAL | LED off at the end of a flash, on close, on crash and SIGTERM, on GPIO error: 4 passed, 1 skipped in 0.66s |
| X11-liveness-gate | PASS | match refused if liveness skipped/failed; liveness never passes uncalibrated: 6 passed in 1.19s |
| X11-timestamps | PASS | non-monotonic timestamps invalidate the attempt: 2 passed in 0.25s |
| X12-signed | PASS | events HMAC-signed; any change breaks the signature: 2 passed in 0.62s |
| X12-consumer | PASS | consumer refuses forged/unsigned/duplicate/stale events; imports nothing from core; no door logic: 4 passed in 0.15s |
| X12-abuse-replay | PASS | replay abuse: no light reflex, wrong person, print swapped for a live person, lost frames: 9 passed in 10.17s |
| X13-service | PASS | systemd unit: A14 restarts, never SIGKILL, sandboxed, no real values: 6 passed in 0.59s |
| X0-ssh | N/A | Pi only |
| X0-keys | N/A | Pi only |
| X1-config | INFO | config path traversal: covered by S7 |
| X2-preview-port | N/A | live preview port check: Pi only |
| X7-network | N/A | sockets of the running platform: Pi only |
| X8-docs | PASS | safety + consent documents tracked; shipped config: IR disabled, hardware not ready |
| X9-print-screen | INFO | printed-iris and screen tests not run: need NIR images of a real eye and the IR gate (Sprint 8); listed in docs/todo-for-user.md |
| X12-abuse-hw | INFO | print, screen and covered-camera tests on hardware not run: need IR, the LED and a PLR calibration (docs/todo-for-user.md) |
| X13-docs | PASS | service, log rotation, offline install and threat model tracked (systemd-analyze security and the 24 h soak need the user's install) |
| X1-kill | PASS | 91 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 2009 passed, 53 skipped (2 processes) |

**Gate: PASS** (commit 24f4b60, 2026-12-25)
