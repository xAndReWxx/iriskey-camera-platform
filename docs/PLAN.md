# IrisKey Camera Platform — Sprint Plan (v0.4)

Compact working plan. Full per-task detail (goal, files, tests, risks) lives in
[`reference/plan-detailed.md`](reference/plan-detailed.md); look up a task by its ID.

## Rules for every sprint

1. **One task at a time.** Tests first → smallest change → run tests → report evidence → stop for approval.
2. **Problems and bugs go to [`ISSUES.md`](ISSUES.md)** when they are found, before the fix. When fixed: root cause, fix, and the regression test that now covers it.
3. **Sprint gate** (end of every sprint; next sprint does not start until it passes and the user approves):
   - full test suite, including every earlier sprint (regression);
   - baseline security test S1–S9 (below) + the sprint's extra security checks;
   - read-only `code-reviewer` agent pass;
   - report at `docs/reports/sprint-<n>.md`: what ran, pass/fail, evidence type (**synthetic / replay / physical camera**), open findings with severity.
   - from Sprint 14 on: run the full gate once at the end of the sprint; merge into `main` only when it passes on the laptop **and** the Pi;
   - every result is labelled **synthetic / public data / replay / physical camera**.
   - Gate **fails** on: any failing test, any open High/Critical finding, any biometric data outside `data/`.
4. **Never without explicit approval:** `sudo`/`apt`/system changes, disk formatting, IR on a human eye, biometric data leaving the Pi.
5. **Decisions** are recorded in [`DECISIONS.md`](DECISIONS.md). Ask the user when a requirement is unclear; do not guess.

### Baseline security test (every sprint gate)

| ID | Check |
|---|---|
| S1 | `ruff` with flake8-bandit `S` rules |
| S2 | `pip-audit` on locked requirements |
| S3 | Secret scan (working tree + git history) |
| S4 | No biometric files tracked by git; `data/` ignored |
| S5 | Data/key dirs `0700`, files `0600`, owned by the service user |
| S6 | `ss -tlnp` on the Pi: only intended ports listening |
| S7 | Hostile/malformed config rejected cleanly (`yaml.safe_load` only) |
| S8 | No `pickle`/`eval`/`exec`/`shell=True` on external input |
| S9 | Logs contain no images, templates or subject names |

Automated by `scripts/sprint_gate.sh` (built in Sprint 0).

---

## Sprints

**HW key:** 💻 laptop · 🍓 Pi · 📷 Pi + camera · 💡 visible LED circuit · 🔴 IR (Sprint 8+)

**Goal of Sprints 8 and 14–18 (user, 2026-12-22):** the user puts an eye in front of the camera, the
system recognises it and sends a **signed** signal, and a separate program shows the result on the
screen. Later that program opens a door; the platform itself never does (D5).

### Sprint 0 — Setup
| ID | Task | Done when | HW |
|---|---|---|---|
| P0-T1 | Repo, `pyproject.toml` (ruff+S, pytest), `.gitignore`, skeleton | `pytest` passes on laptop and Pi | 💻🍓 |
| P0-T2 | Pi venv (`--system-site-packages`); opencv/scipy (**approval**); pip-audit, detect-secrets | imports work, versions recorded | 🍓 |
| P0-T3 | Claude Code: skills, agents, hooks | destructive cmd blocked; ruff runs on edit | 💻 |
| ~~P0-T4~~ | ~~Mount HDD~~ **cancelled (D15: no HDD)**; data dir `~/iriskey-data` (0700) on the SD card | S5 passes on the Pi | 🍓 |
| P0-T5 | `scripts/sprint_gate.sh` | passes clean, fails on planted secret / planted `data/*.npy` | 💻🍓 |

Gate extras: SSH password login status recorded (disable needs approval); no stray private keys left in the Pi user's home directory.

### Sprint 1 — Camera core
| ID | Task | Done when | HW |
|---|---|---|---|
| P1-T1 | `Frame`, `CameraSource` port, `SyntheticSource` | unit tests pass (synthetic) | 💻 |
| P1-T2 | `Picamera2Source` + YAML profiles | 3 modes × 30 s, full metadata, controls read back | 📷 |
| P1-T3 | Camera ownership + cleanup | 10 open/kill cycles, no camera-busy | 📷 |
| P1-T4 | `FrameBus` (bounded `latest`/`fifo`, counters) | slow consumer never blocks producer | 💻 |
| P1-T5 | `FileReplaySource` (raw Y + JSONL, no pickle) | record→replay round-trip identical | 💻 |

Gate extras: config path traversal rejected; ownership code only stops its own processes.

### Sprint 2 — Recording, stream, CLI
Storage is the SD card only (D15). Raw Y at 120 fps is ~160 MB/s, far above SD write speed: P1-T6 first measures SD write speed and agrees a recording target with the user.

| ID | Task | Done when | HW |
|---|---|---|---|
| P1-T6 | Recorder (raw Y + H.264 HW) + stills | 0 recorder drops at a target set with the user (SD card only, D15) | 📷 |
| P1-T7 | Preview stream from same process (replaces `rpicam-vid`) | VLC + recording together 10 min | 📷💻 |
| P1-T8 | CLI `run/record/still/info`, watchdog, recovery by supervised restart (A12) | simulated camera loss → `camera_error` → process exits → restart reopens the camera | 📷 |

Gate extras: stream off by default, bound to configured interface; disk-full → clean stop.

### Sprint 3 — Camera characterization (Milestone 1)
Non-human targets only: printed eye (11.7 mm iris), ruler/checkerboard, visible LED.

| ID | Task | Done when | HW |
|---|---|---|---|
| P2-T1 | FPS / drops / timestamp jitter per mode | p50/p99 interval + drop % reported | 📷 |
| P2-T2 | Control latency (libcamera "unverified sensor delays") | frames-to-effect per control documented | 📷 |
| P2-T3 | Focus sweep 8–20 cm, min focus distance | repeatable `LensPosition` table (visible light) | 📷 |
| P2-T4 | Measured pixel density per mode/distance | **operating distance proposed to user** | 📷 |
| P2-T5 | Indicator-LED sync (GPIO → first lit frame) | 200-pulse delay distribution | 📷💡 |
| P2-T6 | 60-min soak + thermal | stable RSS, throttle state recorded (no full-rate raw recording; SD card) | 📷 |

Gate extras: GPIO pin allow-list; LED released on kill; no `sudo` in bench scripts.

### Sprint 4 — Benchmark gate G1 (language decision)
| ID | Task | Done when | HW |
|---|---|---|---|
| P3-T1 | W1 capture · W2 +preprocess · W3 +pupil · W4 +ONNX, in Python | full metrics (fps, drops, p50/95/99 latency, CPU, RSS, temp) | 📷 |
| P3-T2 | (only if Python fails) W1–W2 in C++/Rust | comparison table | 📷 |
| P3-T3 | Present A / C / D with numbers | **user decision** | — |

Rule: W3 @120 fps, < 1 % drops, p95 < 8 ms → stay Python. Gate extras (if native code): hardening flags, ASan run, `cargo audit`/pip-audit.

### Sprint 5 — Vision-module framework
| ID | Task | Done when | HW |
|---|---|---|---|
| P4-T1 | `VisionModule` + manifest + registry + config | dummy module toggled by config | 💻 |
| P4-T2 | `ModuleRunner` (thread/process, budgets) | module crash/hang → `module_failed`, camera keeps running | 💻📷 |
| P4-T3 | `EventBus`, schema v1, JSONL + callback sinks | schema validated; no biometric fields allowed | 💻 |
| P4-T4 | Compatibility test | fails if `camera/` imports `modules/` | 💻 |

Gate extras: modules loaded only from a package allow-list (no import paths from config); crafted payloads rejected; JSONL files `0600`.

### Sprint 6 — Pupil and quality (non-human targets)
| ID | Task | Done when | HW |
|---|---|---|---|
| P5-T1 | Synthetic eye generator with ground truth | seeded, parametric | 💻 |
| P5-T2 | `PupilDetector` (sub-pixel ellipse) | error under threshold on synthetic (reported as upper bound) | 💻📷 |
| P5-T3 | `PupilTracker` + mm calibration + blink flags | mm curve from printed target | 📷 |
| P5-T4 | `IrisQuality` (sharpness, occlusion, glints, iris px) | pass/fail events with reasons | 💻📷 |

### Sprint 7 — First real eye (user's own, visible light, with consent)
| ID | Task | Done when | HW |
|---|---|---|---|
| S7-T1 | Encryption at rest for recordings + key handling | no plaintext frame on disk incl. temp files | 🍓 |
| S7-T2 | Stream auth (or disabled when a person is present) | unauthenticated access refused | 📷 |
| S7-T3 | Subject data deletion command | deletion verified by test | 🍓 |
| P5-T5 | Record and analyse user's own eye | honest failure-mode report | 📷 |

Gate extras: network test shows no frames leave the Pi except the enabled LAN stream.

### Sprint 8 — 🔴 IR gate (hardware + ethics; blocks Sprints 9–11 on humans)
| ID | Task | Done when | HW |
|---|---|---|---|
| P6-T1 | Choose 850 nm source (datasheet with radiant flux); ICNIRP calc at min distance, 10× margin | **user + supervisor approval** | 🔴 |
| P6-T2 | Constant-current driver; optional 850 nm long-pass filter | verified on non-human target | 🔴 |
| P6-T3 | Redo focus + pixel density under IR | IR focus table | 📷🔴 |
| P6-T4 | Consent text + ethics submission | committee approval before other participants | — |

Gate extras: software IR interlock (max on-time/duty, forced off on crash/kill); IR not enabled by config alone.

### Sprint 9 — Iris recognition core
| ID | Task | Done when | HW |
|---|---|---|---|
| P7-T1 | `IrisSegmenter` (IDO/Hough + eyelid/glint mask) | accuracy vs manual annotations | 💻📷🔴 |
| P7-T2 | Evaluate open-iris on laptop (Py 3.13/aarch64 check) | adopt/reject with numbers | 💻 |
| P7-T3 | Rubber-sheet normalization | invariance tests; dimensions justified | 💻 |
| P7-T4 | 1D Log-Gabor encoding + mask | deterministic; bit count documented | 💻 |
| P7-T5 | Masked fractional Hamming + rotation | HD(x,x)=0, symmetry, rotation tests | 💻 |

Gate extras: malformed/adversarial images fail cleanly; printed-iris and screen tests recorded.

### Sprint 10 — Enrollment and evaluation
| ID | Task | Done when | HW |
|---|---|---|---|
| P7-T6 | Encrypted template store (authenticated encryption) | no plaintext template; forged template rejected | 🍓 |
| P7-T7 | DET / EER, subject-level bootstrap CI, permutation test | operating threshold derived here, with n and CI | 💻 |

Gate extras: events/logs never expose the gallery score list; enrollment requires passing quality.

### Sprint 11 — PLR liveness
| ID | Task | Done when | HW |
|---|---|---|---|
| P8-T1 | Stimulus controller (indicator LED, < 3 Hz hard limit) | sync documented; limits enforced in code | 📷💡 |
| P8-T2 | PLR curve + features (CA, LAT, CV, CA/BPD, t63) | features recovered within tolerance | 💻📷 |
| P8-T3 | Liveness rules calibrated from our data; exploratory PAD | report labelled **not ISO/IEC 30107-3** | 📷🔴 |

Gate extras: limits not overridable by config; LED off on crash; match refused if liveness skipped/failed; non-monotonic timestamps invalidate the attempt.

### Sprint 12 — Integration
| ID | Task | Done when | HW |
|---|---|---|---|
| P9-T1 | Verify flow: capture → quality → liveness → segment → encode → match → events | end-to-end replay + hardware | 📷🔴 |
| P9-T2 | Example external consumer (no door logic) | imports nothing from core | 💻 |
| P9-T3 | (optional) MQTT/HTTP sink | only if a real consumer needs it | 💻 |

Gate extras: HMAC-signed events; consumer rejects duplicate/stale events; network adapters authenticated + fuzzed; abuse tests (print, screen, wrong person, covered camera).

### Sprint 13 — Hardening
| ID | Task | Done when | HW |
|---|---|---|---|
| P10-T1 | systemd service, non-root user, log rotation | auto-restart works | 🍓 |
| P10-T2 | 24-hour soak | no leaks; reconnect works | 📷 |
| P10-T3 | Docs + offline install from wheelhouse | install with no internet | 🍓 |

Final gate: re-run all earlier security checks; systemd sandboxing verified with `systemd-analyze security`; threat model `docs/security/threat-model.md`; full-codebase review.

### Sprint 8, second part — finish the IR safety work (open since 2026-12-22)
The software half is done and approved. This part closes P6-T1 and P6-T2.

| ID | Task | Done when | HW |
|---|---|---|---|
| S8-T5 | Facts from the user: board model or link, how it is powered, closest eye distance | written in `safety/ir-exposure.md`, section 1 and 2 | — |
| S8-T6 | Exposure calculation: **both boards together, worst case**, cornea/lens and retina, ICNIRP 2013 | smallest distance, longest time per recording and per day; or a list of what to measure or buy | 💻 |
| S8-T7 | Stop the boards from switching on by themselves (light sensor, ISSUE-036); time limit **in hardware** (ISSUE-059) | circuit and test steps written; user builds and tests it with a visible LED | 💡 |
| S8-T8 | Approval | **only the user and the supervisor** approve; the AI never sets the status line | — |

Gate extras: as Sprint 8. No IR on any human eye before S8-T8.

### Sprint 14 — Algorithms and live path (runs beside Sprint 8, no new light on an eye)
| ID | Task | Done when | HW |
|---|---|---|---|
| S14-T1 | Old infrared trial videos on the Pi (`ir-test`): is the pupil/iris found in the **right place**? Only the user's own eye, after the user says whose eye it is; numbers only leave the Pi | position and size error against an independent check, with n | 🍓 |
| S14-T2 | Pupil detector (A21), iris edge and masks improved on that measure | fewer wrong finds, same or better on synthetic; A21 chosen again | 💻🍓 |
| S14-T3 | Public infrared iris pictures, **if** the user puts them in `data/public/` | same-eye and different-eye distances, EER, number of people | 💻 |
| S14-T4 | Focus, exposure and pixels per mm under IR with a **printed** eye | IR focus table, measured px/mm | 📷🔴 |
| S14-T5 | `iriskey enrol --subject <code>` and `iriskey verify --subject <code>`: one camera owner, manual exposure, sharpest frames, feedback (closer, further, hold still), flash at a random time, limit on tries; threshold and liveness calibration from files | works end to end on replay; `no_decision` when a file is missing | 💻🍓 |

Gate extras: `verify` can never give a match without both files (or `--demo`, Sprint 16); no distance,
score or liveness value in events or on the screen; try limit survives a restart.

### Sprint 15 — 🔴 The user's own eyes, right and left (only after the user says that S8-T8 is approved)
Changed 2026-12-22 (user): **both** eyes, as two separate entries. Part 1 needs no eye and can start now
(2026-12-23); part 2 waits for S8-T8.

**Part 1: get everything ready, no human eye**

| ID | Task | Done when | HW |
|---|---|---|---|
| S15-P1 | Boards on their own 3.3 V supply (not 5 V, ISSUE-098), light sensor covered, no wire to the Pi (`safety/ir-exposure.md`, 5.5) | the camera sees dark when the switch is off, light when it is on | 💡 |
| S15-P2 | (page made 2026-12-23: `docs/targets/eye-page.pdf`, by `scripts/eye_page.py`; not printed yet) A printed eye with a ruler, made by a script (drawn eye, iris 11.7 mm), laser printer | the script writes a page in true size; the print is dark in infrared | 💻💡 |
| S15-P3 | (script ready 2026-12-23: `scripts/ir_position.py`; nothing measured yet) **Best place for the lamps**: camera at 11 and 12.5 cm, lamps at 50 cm and more, left/right, below, and different angles; then focus, exposure and pixels per mm (S14-T4) | a table with numbers for each place: sharpness, contrast of the iris, even light, share of overexposed pixels, px/mm; one place is chosen | 📷💡 |
| S15-P4 | Measure the light at the closest place an eye can reach (power meter, university lab) | value in W/m² in the safety document, section 4 | 💡 |
| S15-P5 | (software done 2026-12-23, A38) One attempt fits the infrared limits (ISSUE-082): one pulse to aim, one of at most 4.5 s to measure | tested on drawn eyes; the limits are **not** raised | 💻 |
| S15-P6 | (software done 2026-12-23: `iriskey record-eye`, `docs/verify.md`) Guided recording: right or left eye, day 1 or day 2, at most 4 s of light each, pause, counter for the day (5 minutes for both eyes together), clear words | works on drawn frames; refuses to start without the approval | 💻🍓 |
| S15-P7 | Spacer or chin rest, and the hardware timer (`safety/ir-exposure.md`, 5.2 to 5.4) | tests of 5.4 passed with a visible LED | 💡 |

**Part 2 in visible light (since 2026-12-25, A39):** red light needs no infrared, so S15-T1 to T4 can be done without
S8-T8. T3 and T4: done on the recordings of 2026-12-25, one night only (`docs/reports/sprint-15-part2.md`). T1 and T2:
both eyes on another day, still open.

**Part 2: the recordings with infrared (only after S8-T8).** Proposal for one session: 8 recordings of 4 s for each eye, together
64 s of light.

| ID | Task | Done when | HW |
|---|---|---|---|
| S15-T1 | Guided infrared recording of the right **and** the left eye, day 1 and day 2, inside the approved time and distance | sealed on the Pi, each file marked right or left, time counted per eye and per day | 📷🔴 |
| S15-T2 | Tune on day 1, test on day 2, for each eye | the two days are never mixed | 🍓 |
| S15-T3 | Enrol right and left as two separate entries; report how often each eye is accepted | rate per eye with n and confidence interval | 🍓 |
| S15-T4 | Compare right with left: how different the two irises are, and how often the **wrong eye** is reported | distances right-right, left-left, right-left; wrong-eye rate with n and confidence interval | 🍓 |

Gate extras: the exposure document covers **both eyes** (light that reaches the second eye while the
first is recorded counts too); the wrong-eye rate is known before Sprint 18 starts.

### Sprint 16 — Signal on the screen
| ID | Task | Done when | HW |
|---|---|---|---|
| S16-T1 | Separate program in `examples/` that imports nothing from `iriskey`: checks signature, time and its own `attempt_id`, then shows a large MATCH, NO MATCH or NO DECISION | works on replayed frames; forged, old, repeated and foreign events are refused | 💻🍓 |
| S16-T2 | `--demo`: without enough tested people a match needs this option, and the screen says DEMO | no way to get a match without it | 💻 |
| S16-T3 | (later) door relay in the same program | only after the screen version is approved | — |

### Sprint 17 — Other people (later, after ethics approval)
About 30 people, each on at least two days, to set the real match limit (P7-T7, A2).

### Sprint 18 — Silent alarm (after Sprint 16)
Two ways to send the silent alarm, equally important (user, 2026-12-23): the **left eye**, or **looking
right** (since 2026-12-29 also **up**, A42) after the match, with either eye. Both also open the door. The platform only reports what it saw;
the door program decides about the alarm (D5).

| ID | Task | Done when | HW |
|---|---|---|---|
| S18-T1 | (**approved by the user 2026-12-25**, A41) Proposal: the smallest change to the signed event for "which eye", encrypted on the network, so that nobody can read that an alarm was sent | **user approval before any code** | — |
| S18-T2 | (built 2026-12-25, tested on drawn eyes: `docs/reports/sprint-18.md`) Build the approved change in the platform and in the door program | a listener on the network cannot tell right from left, also not from the size or the time of a message | 💻🍓 |
| S18-T3 | (built 2026-12-25, `iriskey_screen.py --alarm`) Door program: screen, sound, timing and door are identical in both cases | a test compares both cases and fails on any difference | 💻 |
| S18-T4 | (built 2026-12-25, `iriskey_alarm.py`, `alarm_receiver.py`) Alarm to a **simulated** receiver (since 2026-12-28 a real one with a siren); when it cannot be sent: keep trying and log it, show nothing on the screen | tested with a receiver that is down, slow and back again | 💻 |
| S18-T5 | Alarm as a message to a person the user trusts | the user names the person and the way; **no automatic call to the police** | 💻 |
| S18-T6 | (software built 2026-12-25; **worked on one real eye 2026-12-29**, rates not measured) After a match, looking right or up (A42), 1.8 seconds longer than anywhere else, also sends the alarm. **Very important to the user** (2026-12-23; before: "later"). Proposal: `docs/which-eye-proposal.md`, section 7 | user approval before any code; then: how often it is missed and how often it comes by mistake, with n, measured on the user's own eyes after S8-T8 | 💻📷🔴 |

Gate extras: the alarm never appears on the screen or in a log that the person at the door can see; the
alarm log is `0600`; a wrong-eye report has a known rate (S15-T4), because it means a false alarm or a
missed one.

---

## Dependencies

```
S0 → S1 → S2 → S3 (Milestone 1) → S4 (G1) → S5 → S6 → S7 → S8 (IR) → S9 → S10 ┐
                                                                    └→ S11 ─────┴→ S12 → S13

S8 second part (safety, user + supervisor) ─────────────┬→ S15 (own eyes) → S17 (other people)
S14 (algorithms, live path) → S16 (screen, replay) ─────┤
                                                        └→ S18 (silent alarm; real use needs S15-T4)
```
