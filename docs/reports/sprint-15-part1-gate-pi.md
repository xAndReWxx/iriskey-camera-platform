| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 294 files + git history clean |
| S3-names | PASS | 294 files: no home path, no name of this machine |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | PASS | ~/iriskey-data + ~/.config/iriskey: dirs 0700, files 0600, owned by this user |
| S5-swap | PASS | no swap, or compressed RAM only: nothing reaches the card |
| S6 | PASS | only allowed TCP ports listening: [22]; UDP, not judged: [5353, 55456, 60472] |
| S7 | PASS | 6 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 211 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 91 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X2-preview-off | PASS | preview stream off by default (code and shipped config): 3 passed in 2.40s |
| X2-preview-bind | PASS | preview binds only the configured address; wildcard/mapped/names refused; LAN needs allow_lan: 12 passed in 0.52s |
| X2-disk-full | PASS | disk full while recording: clean stop, exit 4, no restart loop: 6 passed in 3.42s |
| X2-data-path | PASS | recordings only inside the data root; ../ in config refused: 14 passed in 2.40s |
| X5-modules | PASS | modules only by name from the allow-list; crafted payloads refused; event files 0600: 64 passed in 3.36s |
| X7-encrypted | PASS | recordings sealed; moved, changed or cut files refused: 54 passed in 1.31s |
| X7-preview-login | PASS | preview viewers must log in: 13 passed in 4.91s |
| X7-delete | PASS | one subject's data can be deleted: 21 passed in 13.50s |
| X8-ir-limits | PASS | IR interlock: max on-time, duty, rest, deadline and watchdog force-off (code): 25 passed in 1.61s |
| X8-ir-forced-off | PASS | IR forced off on crash, exit, SIGTERM, GPIO error, close: 7 passed in 2.27s |
| X8-ir-not-by-config | PASS | IR not enabled by config alone (approved exposure doc + hardware flag + run-time arm); the repo's exposure doc is not approved: 27 passed in 1.09s |
| X8-gpio-allow-list | PASS | GPIO pins outside the allow-list refused; outputs claimed and closed low: 14 passed in 0.15s |
| X9-malformed | PASS | malformed/adversarial images and inputs fail cleanly (no crash): 20 passed in 11.81s |
| X9-matcher | PASS | HD(x,x)=0, symmetry, rotation, determinism (synthetic): 7 passed in 14.33s |
| X10-templates | PASS | templates sealed (no plaintext), forged/moved/other-key refused, deleted with the subject: 9 passed in 8.02s |
| X10-no-score-list | PASS | results/events never expose the gallery score list: 1 passed in 4.23s |
| X10-enrol-quality | PASS | enrolment requires passing quality: 1 passed in 3.30s |
| X11-limits | PASS | stimulus limits in code, not configurable; < 3 Hz; LED on its own pin: 10 passed in 0.57s |
| X11-led-off | PASS | LED off at the end of a flash, on close, on crash and SIGTERM, on GPIO error: 5 passed in 0.87s |
| X11-liveness-gate | PASS | match refused if liveness skipped/failed; liveness never passes uncalibrated: 6 passed in 4.37s |
| X11-timestamps | PASS | non-monotonic timestamps invalidate the attempt: 2 passed in 0.31s |
| X12-signed | PASS | events HMAC-signed; any change breaks the signature: 2 passed in 2.35s |
| X12-consumer | PASS | consumer refuses forged/unsigned/duplicate/stale events; imports nothing from core; no door logic: 4 passed in 0.10s |
| X12-abuse-replay | PASS | replay abuse: no light reflex, wrong person, print swapped for a live person, lost frames: 9 passed in 32.11s |
| X13-service | PASS | systemd unit: A14 restarts, never SIGKILL, sandboxed, no real values: 6 passed in 2.35s |
| X0-ssh | INFO | password login ENABLED (server offers: publickey,password); change needs approval |
| X0-keys | PASS | no private key files in the user's home directory |
| X1-config | INFO | config path traversal: covered by S7 |
| X2-preview-port | PASS | preview listened only on 127.0.0.1:8090 (shipped config); process exit 0 |
| X7-network | PASS | {"evidence": "physical camera", "samples": 12, "exit_code": 0, "listening": ["127.0.0.1:8090"], "peers": [], "preview": "127.0.0.1:8090", "problems": [], "pass": true} |
| X8-docs | PASS | safety + consent documents tracked; shipped config: IR disabled, hardware not ready |
| X9-print-screen | INFO | printed-iris and screen tests not run: need NIR images of a real eye and the IR gate (Sprint 8); listed in docs/todo-for-user.md |
| X12-abuse-hw | INFO | print, screen and covered-camera tests on hardware not run: need IR, the LED and a PLR calibration (docs/todo-for-user.md) |
| X13-docs | PASS | service, log rotation, offline install and threat model tracked (systemd-analyze security and the 24 h soak need the user's install) |
| X1-kill | PASS | 91 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 2062 passed, 1 skipped, 21 warnings in 1475.79s (0:24:35) |

**Gate: PASS** (commit 24f4b60, 2026-12-25)
