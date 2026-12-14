# IrisKey Camera Platform — Sprint Plan (v0.3)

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

---

## Dependencies

```
S0 → S1 → S2 → S3 (Milestone 1) → S4 (G1) → S5 → S6 → S7 → S8 (IR) → S9 → S10 ┐
                                                                    └→ S11 ─────┴→ S12 → S13
```
