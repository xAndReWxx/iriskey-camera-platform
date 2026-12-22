| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 266 files + git history clean |
| S3-names | PASS | 266 files: no home path, no name of this machine |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S5-swap | N/A | swap: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 5 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 188 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 82 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X2-preview-off | PASS | preview stream off by default (code and shipped config): 3 passed in 0.63s |
| X2-preview-bind | PASS | preview binds only the configured address; wildcard/mapped/names refused; LAN needs allow_lan: 12 passed in 1.53s |
| X2-disk-full | PASS | disk full while recording: clean stop, exit 4, no restart loop: 6 passed in 1.68s |
| X2-data-path | PASS | recordings only inside the data root; ../ in config refused: 14 passed in 0.70s |
| X5-modules | PARTIAL | modules only by name from the allow-list; crafted payloads refused; event files 0600: 63 passed, 1 skipped in 1.24s |
| X7-encrypted | PARTIAL | recordings sealed; moved, changed or cut files refused: 52 passed, 2 skipped in 1.42s |
| X7-preview-login | PASS | preview viewers must log in: 13 passed in 5.07s |
| X7-delete | PARTIAL | one subject's data can be deleted: 19 passed, 2 skipped in 4.18s |
| X8-ir-limits | PASS | IR interlock: max on-time, duty, rest, deadline and watchdog force-off (code): 25 passed in 1.69s |
| X8-ir-forced-off | PARTIAL | IR forced off on crash, exit, SIGTERM, GPIO error, close: 6 passed, 1 skipped in 1.90s |
| X8-ir-not-by-config | PASS | IR not enabled by config alone (approved exposure doc + hardware flag + run-time arm); the repo's exposure doc is not approved: 27 passed in 0.51s |
| X8-gpio-allow-list | PASS | GPIO pins outside the allow-list refused; outputs claimed and closed low: 14 passed in 0.18s |
| X9-malformed | PASS | malformed/adversarial images and inputs fail cleanly (no crash): 20 passed in 4.03s |
| X9-matcher | PASS | HD(x,x)=0, symmetry, rotation, determinism (synthetic): 7 passed in 4.95s |
| X10-templates | PASS | templates sealed (no plaintext), forged/moved/other-key refused, deleted with the subject: 9 passed in 3.26s |
| X10-no-score-list | PASS | results/events never expose the gallery score list: 1 passed in 1.56s |
| X10-enrol-quality | PASS | enrolment requires passing quality: 1 passed in 0.94s |
| X11-limits | PASS | stimulus limits in code, not configurable; < 3 Hz; LED on its own pin: 10 passed in 0.71s |
| X11-led-off | PARTIAL | LED off at the end of a flash, on close, on crash and SIGTERM, on GPIO error: 4 passed, 1 skipped in 0.78s |
| X11-liveness-gate | PASS | match refused if liveness skipped/failed; liveness never passes uncalibrated: 6 passed in 1.15s |
| X11-timestamps | PASS | non-monotonic timestamps invalidate the attempt: 2 passed in 0.27s |
| X12-signed | PASS | events HMAC-signed; any change breaks the signature: 2 passed in 0.61s |
| X12-consumer | PASS | consumer refuses forged/unsigned/duplicate/stale events; imports nothing from core; no door logic: 4 passed in 0.16s |
| X12-abuse-replay | PASS | replay abuse: no light reflex, wrong person, print swapped for a live person, lost frames: 9 passed in 14.01s |
| X13-service | PASS | systemd unit: A14 restarts, never SIGKILL, sandboxed, no real values: 6 passed in 0.54s |
| X14-files | PASS | no match without the match limit and the liveness ranges; the demo limit is separate: 9 passed in 7.72s |
| X14-attacks | PASS | never a match: a swap that only bad pictures show, a print that moves, two photos: 9 passed in 14.48s |
| X14-tries | PASS | the limit on tries survives a restart, a clock jump and the match of somebody else: 18 passed in 13.24s |
| X14-words | PASS | words only: no size, distance or score for the person or in the events: 2 passed in 14.59s |
| X14-place | PASS | the pupil is found in the right place: brows, lashes and shadows are not a pupil: 23 passed in 15.87s |
| X14-led | PASS | the flash LED stays off until the wiring is confirmed; random flash time: 3 passed in 5.09s |
| X16-screen | PASS | the screen refuses forged, old, repeated and foreign answers; imports nothing from core: 11 passed in 1.69s |
| X16-demo | PASS | no MATCH from a demo or a recording without --demo; from frames to the screen: 12 passed in 20.87s |
| X0-ssh | N/A | Pi only |
| X0-keys | N/A | Pi only |
| X1-config | INFO | config path traversal: covered by S7 |
| X2-preview-port | N/A | live preview port check: Pi only |
| X7-network | N/A | sockets of the running platform: Pi only |
| X8-docs | PASS | safety + consent documents tracked; shipped config: IR disabled, hardware not ready |
| X9-print-screen | INFO | printed-iris and screen tests not run: need NIR images of a real eye and the IR gate (Sprint 8); listed in docs/todo-for-user.md |
| X12-abuse-hw | INFO | print, screen and covered-camera tests on hardware not run: need IR, the LED and a PLR calibration (docs/todo-for-user.md) |
| X13-docs | PASS | service, log rotation, offline install and threat model tracked (systemd-analyze security and the 24 h soak need the user's install) |
| X1-kill | PASS | 82 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 1740 passed, 50 skipped (6 processes) |

**Gate: PASS**
