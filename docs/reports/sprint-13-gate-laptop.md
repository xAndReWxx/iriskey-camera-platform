> Note 2026-12-22: made before the last change of the gate script; the lines added then are missing.
> The gate of the audited code is in [`full-audit.md`](full-audit.md), section 10.

| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 231 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 5 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 164 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 74 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X2-preview-off | PASS | preview stream off by default (code and shipped config): 3 passed in 0.56s |
| X2-preview-bind | PASS | preview binds only the configured address; wildcard/mapped/names refused; LAN needs allow_lan: 12 passed in 1.47s |
| X2-disk-full | PASS | disk full while recording: clean stop, exit 4, no restart loop: 6 passed in 2.02s |
| X2-data-path | PASS | recordings only inside the data root; ../ in config refused: 14 passed in 0.61s |
| X8-ir-limits | PASS | IR interlock: max on-time, duty, rest, deadline and watchdog force-off (code): 23 passed in 1.61s |
| X8-ir-forced-off | PASS | IR forced off on crash, exit, SIGTERM, GPIO error, close: 6 passed, 1 skipped in 1.90s |
| X8-ir-not-by-config | PASS | IR not enabled by config alone (approved exposure doc + hardware flag + run-time arm); the repo's exposure doc is not approved: 27 passed in 0.41s |
| X8-gpio-allow-list | PASS | GPIO pins outside the allow-list refused; outputs claimed and closed low: 14 passed in 0.16s |
| X9-malformed | PASS | malformed/adversarial images and inputs fail cleanly (no crash): 20 passed in 7.24s |
| X9-matcher | PASS | HD(x,x)=0, symmetry, rotation, determinism (synthetic): 7 passed in 9.23s |
| X10-templates | PASS | templates sealed (no plaintext), forged/moved/other-key refused, deleted with the subject: 9 passed in 4.61s |
| X10-no-score-list | PASS | results/events never expose the gallery score list: 1 passed in 1.79s |
| X10-enrol-quality | PASS | enrolment requires passing quality: 1 passed in 1.03s |
| X11-limits | PASS | stimulus limits in code, not configurable; < 3 Hz; LED on its own pin: 10 passed in 0.50s |
| X11-led-off | PASS | LED off at the end of a flash, on close, on crash and SIGTERM, on GPIO error: 4 passed, 1 skipped in 0.60s |
| X11-liveness-gate | PASS | match refused if liveness skipped/failed; liveness never passes uncalibrated: 6 passed in 1.83s |
| X11-timestamps | PASS | non-monotonic timestamps invalidate the attempt: 2 passed in 0.20s |
| X12-signed | PASS | events HMAC-signed; any change breaks the signature: 2 passed in 0.37s |
| X12-consumer | PASS | consumer refuses forged/unsigned/duplicate/stale events; imports nothing from core; no door logic: 4 passed in 0.11s |
| X12-abuse-replay | PASS | replay abuse: no light reflex (print/screen) refused, wrong person no match: 3 passed in 63.82s (0:01:03) |
| X13-service | PASS | systemd unit: A14 restarts, never SIGKILL, sandboxed, no real values: 4 passed in 0.06s |
| X8-docs | PASS | safety + consent documents tracked; shipped config: IR disabled, hardware not ready |
| X13-docs | PASS | service, log rotation, offline install and threat model tracked (systemd-analyze security and the 24 h soak need the user's install) |
| X1-kill | PASS | 74 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 1415 passed, 48 skipped in 290.30s (0:04:50) |

**Gate: PASS**
