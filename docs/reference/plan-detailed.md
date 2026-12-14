# IrisKey Camera Platform — Engineering Plan (detailed reference)

> **Superseded in part (2026-12-12, D15):** there is no HDD. Everything below that mentions the HDD or `/mnt/iriskey-data` is replaced by `~/iriskey-data` on the SD card; P0-T4 is cancelled. `docs/PLAN.md` and `docs/DECISIONS.md` win over this file.

> **Reference only.** The working plan is [`docs/PLAN.md`](../PLAN.md) (sprints). Read this file only for one task's full details; look up the task by its ID (e.g. `P1-T2`).

| | |
|---|---|
| Version | v0.2 (English), draft for approval |
| Date | 2026-12-12 |
| Status | **Awaiting approval. No code has been written.** |
| Scope | Camera and computer vision only. ESP32, lock driver, cryptographic key storage and quorum/roles are **out of scope**. |

---

## 1. Project understanding

We are building a **camera platform**, not a single-purpose script:

- one stable acquisition layer;
- pluggable vision modules on top of it;
- a versioned event output that independent applications can subscribe to.

The first use case is **close-range eye imaging**: pupil measurement and tracking, liveness from the Pupillary Light Reflex (PLR), and iris recognition (segmentation → normalization → IrisCode → masked Hamming matching).

The platform **reports** what it observed. It **never decides** whether to open a door.

## 2. Approved decisions

| # | Decision | Source |
|---|---|---|
| D1 | The Camera Module 3 NoIR is a **close-range eye camera only**: fixed rig, about 10–20 cm. The exact distance is set by measurement (P2-T4). | User |
| D2 | Distance use cases (doorway, person detection) will use a **separate second camera** later. | User |
| D3 | No IR illuminator exists yet. All characterization uses **non-human targets**. No IR on any human eye before an ICNIRP calculation is approved. | User |
| D4 | The prototype code in the IrisKey PDF is **not reused**. All modules are written fresh, with tests. | User |
| D5 | Door/lock logic is **outside the platform**. | Brief |
| D6 | **Every phase ends with a mandatory exit gate:** full test run plus a security test (Section 11). A phase is not done until its gate passes. | User |

## 3. Provisional assumptions (need approval; not requirements)

| # | Assumption | Rationale | Changes if |
|---|---|---|---|
| A1 | **Python + Picamera2** for the prototype and core. Final language decision at Gate G1. | Official camera API and the CV ecosystem | Python fails W1/W2 at 120 fps |
| A2 | Small-gallery identification (1:N, ≤ 30 subjects) plus 1:1 verification | Sample size in the PDF | Only 1:1, or a larger gallery |
| A3 | Output starts as an in-process callback plus a JSONL event log. MQTT/HTTP are added later as adapters. | Simplest option that meets the need | An external consumer needs events now |
| A4 | Preview stream and recording run at the same time, **from the same process** | Removes the camera-busy failure mode | — |
| A5 | The PLR stimulus is **visible** light (controlled white LED). IR is used only for imaging. | Visible light drives the reflex | — |

## 4. Verified hardware (inspected 2026-12-12)

| Item | Value |
|---|---|
| Board | Raspberry Pi 4 Model B Rev 1.5, 4 GB (3.7 GiB usable), `arm_freq=1800` |
| OS | Raspberry Pi OS **Trixie**, kernel 6.18.65+rpt, **Python 3.13.5** |
| Camera stack | `python3-picamera2 0.3.39`, `libcamera 0.8.0+rpt20261104`, `rpicam-apps 1.15.0` |
| Sensor | `imx708_noir`, 4608×2592, 10-bit RGGB |
| Sensor modes | 1536×864 @ 120.13 fps (centre crop of 3072×1728) · 2304×1296 @ 56.03 · 4608×2592 @ 14.35 |
| Controls | `ExposureTime`, `AnalogueGain` 1–16, `LensPosition` 0–32 dioptres, `AfMode/AfRange/AfSpeed`, `ScalerCrop`, `AeEnable`, `AwbEnable`, `ColourGains`, `HdrMode` |
| Python libraries | numpy 2.2.4, Pillow 11.1. **Missing:** scipy, opencv, onnxruntime |
| Storage | 32 GB microSD (21 GB free). **The 1 TB HDD is not connected.** |
| Thermal | 32–43 °C idle, `throttled=0x0` |
| Access | SSH key authentication works (host and user in `LOCAL.md`) |

## 5. Unknown hardware limits

| # | Unknown | Why it matters | Measured in |
|---|---|---|---|
| U1 | **Sensor delays.** libcamera logs `No sensor delays found … unverified defaults` for `imx708_noir`. | We do not know which frame an exposure or gain change lands on. This is critical for PLR timing. | P2-T2 |
| U2 | Real minimum focus distance, and the `LensPosition`-to-distance mapping | Close-range rig | P2-T3 |
| U3 | Real pixels across the iris for each mode and distance | Decides whether iris recognition is feasible at all | P2-T4 |
| U4 | Can Python sustain 120 fps? | Language decision | G1 |
| U5 | Thermal behaviour during long runs | Stability | P2-T6 |
| U6 | Focus shift and SNR under 850 nm | Calibration must be redone under IR | P6 |
| U7 | Visible-light contamination (the NoIR has no filter) | Image contrast | P6 |
| U8 | HDD power over USB 3 | Recording | P0-T4 |

### Pixel density (**calculated from the field of view, not measured**)

Assumptions: iris diameter ≈ 11.7 mm, horizontal FoV ≈ 66°.

| Distance | 120 / 56 fps (binned) | 14 fps (full resolution) |
|---|---|---|
| 35 cm | ≈ 59 px | ≈ 119 px |
| 20 cm | ≈ 104 px | ≈ 208 px |
| 15 cm | ≈ 138 px | ≈ 277 px |
| 10 cm | ≈ 207 px | ≈ 415 px |

Provisional target: **iris diameter ≥ 150 px** for recognition (to be checked against ISO/IEC 29794-6). This points to **~15 cm or closer**.

---

## 6. Python vs Rust (with C++ as reference)

| | Python + Picamera2 | Rust | C++ (libcamera / rpicam-apps) |
|---|---|---|---|
| Camera API | **Official**, maintained by Raspberry Pi Ltd. Controls, per-frame metadata, HW encoders, multi-stream. | `libcamera` crate 0.7.0 is **experimental**. docs.rs build fails. Must match the `+rpt` libcamera fork. | Native. `rpicam-apps` has a post-processing stage framework. |
| CV / ML | OpenCV, NumPy, SciPy, ONNX Runtime, open-iris | `opencv` crate (heavy build), `ort`, `tract` | OpenCV, ONNX Runtime |
| Performance | Heavy work runs in C (NumPy/OpenCV). The risk is per-frame overhead at 120 fps (budget ≈ 8.3 ms). | High | High |
| Build on the Pi | Low (apt + venv) | High (bindgen, clang, ABI matching) | Medium |
| Research and debugging | Easiest | Hardest | Medium |

| Option | Architecture | Verdict |
|---|---|---|
| A | All Python | **Prototype, and likely long-term** |
| B | All Rust | **Rejected for now.** The camera ecosystem is experimental, and there is no measured benefit. |
| C | Python plus one native module for a **measured** hot spot (C++/pybind11 or Rust/PyO3) | Allowed only if profiling proves a specific bottleneck |
| D | `rpicam-apps` (C++) for acquisition, Python downstream | Fallback if Picamera2 cannot sustain 120 fps |

**Recommendation:** A. Move to C or D **only on G1 numbers.**

---

## 7. Architecture

### 7.1 Style

A **modular monolith** with **exactly one process that owns the camera**. Inside it: **ports & adapters**, and **producer–consumer with bounded queues**. No microservices.

```
                 ┌────────────────────── iriskey (one process) ──────────────────────┐
 CameraSource ──►│ CaptureManager ──► FrameBus ──┬─► Recorder sink (H.264 HW / raw Y) │
 (port)          │  profiles, watchdog,          ├─► Preview stream sink (TCP/MPEG-TS)│
  ├ Picamera2    │  ownership lock               ├─► Still sink                       │
  ├ FileReplay   │                               └─► ModuleRunner ──► VisionModules   │
  └ Synthetic    │                                                     │             │
                 │                                                EventBus           │
                 │                                    ┌───────────────┼──────────┐    │
                 │                                 JSONL log    in-proc cb   (MQTT)   │
                 └───────────────────────────────────────────────────────────────────┘
```

### 7.2 Camera acquisition layer

**`CameraSource` port:** `open()`, `configure(profile)`, `start()`, `stop()`, `close()`, `set_controls()`, `capture_still()`, `frames()`, `info()`.

**`Frame` (immutable):** `seq`, `sensor_ts_ns`, `wall_ts`, `exposure_us`, `analogue_gain`, `lens_position`, `frame_duration_us`, `mode`, `stream` (`main`/`lores`), `y: ndarray`, `metadata: dict`.

**Profiles (YAML):**

| Profile | Mode | Controls |
|---|---|---|
| `measurement` | 1536×864 @ 120 fps | AE off, AWB off, manual focus |
| `preview` | 2304×1296 @ 56 fps | — |
| `still` | 4608×2592 | — |

**Ownership:** a lock file, plus a check for other camera processes before `open()`. A clear error when the camera is busy (the known cause is a leftover `rpicam-vid`).

**Health:** a watchdog on frame gaps, reconnect with backoff, and the events `camera_started`, `camera_stopped`, `camera_error`.

**Drop counting:** from gaps in `sensor_ts_ns` (gap > 1.5 × frame duration), never from software counters.

### 7.3 Frame bus and backpressure

- Each subscriber gets a **bounded queue** with one of two policies:
  - `latest` (size 1, drop-oldest): preview and detection.
  - `fifo(N)`: recorder and PLR curve, which must not lose frames. On overflow, a `frames_dropped` event is emitted.
- Per-queue counters: `enqueued`, `dropped`, `max_depth`.
- No copies unless required. The Y-plane is passed as a view, with Picamera2 buffer lifetime handled explicitly.

### 7.4 Vision modules

**`VisionModule` interface:** `manifest()`, `setup(config)`, `process(frame, ctx) -> list[Result]`, `teardown()`.

**The manifest declares:**
- `name`, `version`
- `input`: format (Y8), minimum resolution, expected fps
- `queue_policy`
- `budget_ms`, `max_rss_mb`
- `output_schema`
- `hardware`: e.g. `needs_ir`, `needs_stimulus_gpio`
- `failure_states`

**ModuleRunner:**
- Each module runs in its **own thread**, with an opt-in **process** mode for heavy or untrusted modules.
- An exception or budget overrun emits `module_failed`. After N failures the module is disabled. **The camera never stops because of a module.**
- Modules are enabled and disabled in `config.yaml` through a name registry.

**Why threads by default:** NumPy and OpenCV release the GIL during heavy work, and the Pi has only 4 GB of RAM. Process isolation is a per-module choice.

### 7.5 Detection vs recognition

| Question | Task type | Module |
|---|---|---|
| Is there an eye, and where? | detection / localization | `EyeLocalizer` |
| Where is the pupil, and what is its diameter? | localization / measurement | `PupilTracker` |
| Is this image usable? | quality | `IrisQuality` |
| Where are the iris boundaries? | segmentation | `IrisSegmenter` |
| Who is this? | **recognition** | `IrisMatcher` |
| Is this a live human eye? | **liveness / PAD** | `PlrLiveness` |
| Is someone at the doorway? | detection, on the second camera | future |

### 7.6 Events

**Stable envelope:**

```json
{
  "schema": "iriskey.event/v1",
  "event_type": "identity_matched",
  "event_id": "uuid",
  "ts_wall": "2026-12-12T15:04:05.123Z",
  "ts_sensor_ns": 123456789000,
  "source_camera": "eye_cam_0",
  "module": {"name": "iris_matcher", "version": "0.1.0", "model_id": "logabor_v1"},
  "payload": {}
}
```

**Matching payload:** no vague `confidence`. The event carries the real measure:

```json
{"subject_id": "S03", "hamming_distance": 0.0, "threshold": 0.0,
 "usable_bits_ratio": 0.0, "rotation_shift": 0, "decision": "match|reject|uncertain",
 "threshold_source": "config: provisional, not validated"}
```

The values are placeholders. **No threshold is approved.** The threshold comes from our own DET curve (P7-T7).

**Event types:**
- Camera: `camera_started`, `camera_stopped`, `camera_error`, `frames_dropped`
- Eye and pupil: `eye_detected`, `eye_lost`, `pupil_measured`
- Quality: `iris_quality_passed`, `iris_quality_failed`
- Liveness: `liveness_passed`, `liveness_failed`
- Identity: `identity_matched`, `identity_rejected`, `recognition_failed`
- Modules: `module_failed`

A new event type means a new payload schema. **The envelope does not change, and the capture engine is not touched.**

**Adapters:** `JsonlSink` and `CallbackSink` first. Later: `MqttSink`, `HttpSink` (FastAPI), `SerialSink`.

**Biometric data (images, IrisCodes) never appears in any event.**

### 7.7 Proposed repository layout

```
iriskey/
  pyproject.toml          # ruff (incl. flake8-bandit "S" rules), pytest config
  config/                 # profiles/*.yaml, modules.yaml
  src/iriskey/
    camera/               # source.py (port), picamera2_source.py, replay_source.py, synthetic_source.py, profiles.py, ownership.py
    core/                 # frame.py, bus.py, module.py, runner.py, events.py, config.py, clock.py
    sinks/                # recorder.py, preview_stream.py, stills.py, jsonl.py
    modules/
      eye/                # localizer.py
      pupil/              # detector.py, tracker.py, calibration.py
      quality/            # sharpness.py, occlusion.py
      iris/               # segment.py, normalize.py, encode.py, match.py, store.py
      liveness/           # stimulus.py, plr.py, features.py
    bench/                # workloads.py, metrics.py, report.py
    cli.py                # iriskey run|record|still|bench|calibrate|enroll|verify
  tests/
    unit/  replay/  hw/  perf/  compat/  security/
  scripts/
    phase_gate.sh         # runs the exit gate for a phase (Section 11)
  data/                   # gitignored; never committed
  docs/
    reports/              # one report per task and per phase gate
```

---

## 8. Algorithm roadmap

| Stage | Baseline (we write it) | Comparison candidate | Note |
|---|---|---|---|
| Eye ROI | Fixed crop from the rig, then a dark-blob search | — | The rig simplifies the problem |
| Pupil | Threshold + morphology + **sub-pixel ellipse fit** (OpenCV) | PuRe/PuReST via PyPupilEXT, **on the laptop only** (GPL-3 + non-commercial clause) | Sub-pixel is required: at 138 px across the iris, 1 px ≈ 0.085 mm |
| Pupil tracking | Short median / moving average | Kalman later, if many frames are lost | No Butterworth (phase delay corrupts latency) |
| mm calibration | Iris diameter 11.7 mm + ruler target in the eye plane | — | ~4 % systematic error, documented |
| Iris segmentation | Coarse-to-fine Daugman IDO, or Hough on Canny edges, with eyelid/glint masks | **open-iris** (MIT, ONNX), on the laptop first, on the Pi only if latency allows | All open-source iris code expects NIR images |
| Normalization | Daugman rubber sheet; size (e.g. 512×64 or 256×32) **set by measurement** | — | The sampling that yields the bit count must be defined explicitly |
| Encoding | 1D Log-Gabor, 2-bit phase quantization, with noise mask | 2D Gabor (Daugman) | |
| Matching | Masked fractional Hamming distance, rotation shifts, Daugman score normalization | — | Threshold from our DET curve |
| Liveness (PLR) | GPIO stimulus + in-frame indicator LED, diameter curve, features (CA, LAT, …), rules with calibrated ranges | DTW on the full curve | PLR is **liveness only**, never identity |
| Evaluation | FAR/FRR/EER/DET, subject-level bootstrap CI, permutation test | — | As recommended in the PDF |

Other repositories reviewed: CVRL OpenSourceIrisRecognition (research-only licence; models too heavy for the Pi 4 CPU) and pupil-labs `pupil-detectors` (LGPL/GPL; no aarch64 build). Both are kept as reference only.

---

## 9. Benchmark plan (Gate G1)

**Setup:** identical sensor mode, controls and target for every run. Each workload runs for 10 minutes. W1 and W3 also run a 60-minute soak.

| Workload | Content |
|---|---|
| W1 | Capture only (Y-plane), 120 fps crop and 56 fps |
| W2 | W1 + crop + CLAHE + blur |
| W3 | W2 + pupil detection + ellipse fit |
| W4 | W2 + one ONNX segmentation model on the ROI |

**Metrics:**
- sustained FPS;
- drop % (from `sensor_ts` gaps);
- latency from `sensor_ts` to end of processing (p50, p95, p99);
- CPU per core, RSS and peak RSS;
- temperature and `get_throttled`, sampled every second;
- startup time;
- recovery after killing the process.

**Decision rule (reviewed before execution):**
- W3 at 120 fps with < 1 % drops and p95 < 8 ms → **stay with Python**.
- W1 itself fails → **option D**.
- Only W3 fails → **option C** for the detector only.

C++/Rust are benchmarked on W1/W2 **only if** Python fails them.

---

## 10. Testing strategy

| Layer | Content | Runs on |
|---|---|---|
| Unit | Frame validation, metadata, ROI, measurements, schemas, config, algorithms on synthetic images with known ground truth | Laptop + Pi |
| Replay | Recorded video through `FileReplaySource`, compared to stored expected outputs | Laptop + Pi |
| Hardware (`@pytest.mark.hw`) | Real camera: modes, controls, timestamps, focus | Pi only |
| Performance (`@pytest.mark.perf`) | W1–W4 and soak runs | Pi only |
| Regression | Everything above, on every change | Both |
| Compatibility | A dummy module works with zero changes to `camera/` | Both |
| Fault injection | Module exception/timeout, camera loss and recovery, queue overflow | Both |
| **Security (`tests/security/`)** | See Section 11 | Both |

Every report states the evidence type explicitly: **synthetic**, **replay**, or **physical camera**.

**Definition of Done (per task):**
1. Requirements met.
2. Relevant tests exist.
3. The tests actually ran.
4. Expected behaviour demonstrated.
5. No known regressions.
6. Performance measured where relevant.
7. Documentation updated.
8. Limitations recorded.

---

## 11. Phase exit gate: tests + security test (mandatory)

Every phase (P0 … P10, and G1) ends with an exit gate. **The next phase does not start until the gate passes and you approve the gate report.**

### 11.1 Gate procedure

1. **Full test run.** All unit, replay and compatibility tests, plus hardware and performance tests for every phase that touches the Pi. Every test from earlier phases is re-run (regression).
2. **Baseline security test** (same for every phase; automated by `scripts/phase_gate.sh`).
3. **Phase-specific security tests** (listed under each phase in Section 16).
4. **Independent review** by the read-only `code-reviewer` agent, focused on security-relevant changes.
5. **Gate report** at `docs/reports/gate-P<n>.md`: what ran, pass/fail, evidence type, open findings with severity, and any accepted risks.

A gate **fails** if there is any failing test, any open High/Critical security finding, or any biometric data found outside the allowed storage path.

### 11.2 Baseline security test (every phase)

| # | Check | Tool / method |
|---|---|---|
| S1 | Static security analysis of Python code | `ruff` with flake8-bandit (`S`) rules enabled |
| S2 | Known-vulnerable dependencies | `pip-audit` against the locked requirements |
| S3 | No secrets in the repo (keys, passwords, tokens) | Secret-pattern scan of the working tree and git history (`detect-secrets` or equivalent) |
| S4 | No biometric data in git | Test that `data/` is ignored and that no image/`.npy`/template files are tracked |
| S5 | File permissions on the Pi | Data and key directories are `0700`/`0600` and owned by the service user |
| S6 | Network exposure | `ss -tlnp` on the Pi: only the ports the phase intends are listening, bound to the expected interface |
| S7 | Config validation | Malformed or hostile config files are rejected with a clear error (no crash, no code execution: `yaml.safe_load` only) |
| S8 | No unsafe deserialization | No `pickle`, `eval`, `exec` or `shell=True` on any external input (enforced by S1 plus a grep test) |
| S9 | Logs do not leak sensitive data | Log output scanned for image paths outside `data/`, raw templates and subject names |

Tool installs (`pip-audit`, `detect-secrets`) go into the project venv only, and **need your approval** in P0-T2.

### 11.3 Severity rules

| Severity | Example | Gate effect |
|---|---|---|
| Critical | Biometric data leaves the Pi; secret committed to git | Blocks |
| High | Unauthenticated network port that exposes frames or events; vulnerable dependency with a known exploit in our use | Blocks |
| Medium | Overly broad file permissions; missing input validation in a non-network path | Fixed in the same phase or explicitly accepted by you |
| Low | Hardening suggestions | Recorded |

---

## 12. Claude Code environment (set up in P0)

- **`CLAUDE.md`** (short): hardware, stack, commands, safety rules, offline requirement, gate procedure.
- **Skills** (two to start; more only if a workflow repeats):
  1. `pi-camera-engineering`: IMX708, Picamera2, controls, modes, troubleshooting, ownership.
  2. `camera-benchmarking`: running W1–W4, reading reports, separating synthetic from physical evidence.
  3. `cv-pipeline-validation` may be added in P5 if needed.
- **Agents** (read-only):
  - `architecture-reviewer`: no coupling from `camera/` to modules.
  - `code-reviewer`: correctness and security review at each gate.
  - Only the main session edits files.
- **Hooks:**
  - `PostToolUse`: `ruff check` (including `S` rules) and `ruff format --check` on edited Python files.
  - `PreToolUse` on Bash: **block** `mkfs`, `dd of=/dev/`, `wipefs`, `parted`, `fdisk`, `rpi-eeprom-update`, `rm -rf /`.
  - **Require approval** for `sudo`, `apt`, `systemctl`, and any edit to `config.txt`.
- **MCP:** no additional servers.
- All of this is validated against the installed Claude Code version at P0-T3.

---

## 13. Deployment and offline operation

- **venv:** `python3 -m venv --system-site-packages` (Picamera2 and libcamera come from apt).
- **Packages** (need approval): `python3-opencv` and `python3-scipy` from apt, **or** pip wheels.
- **Offline:** a local wheelhouse on the HDD; installation works with no internet access.
- **Service:** `systemd` service in P10, with `Restart=on-failure`, running as a dedicated non-root user.
- **Data:** on the HDD (`/mnt/iriskey-data`). Biometric images and templates encrypted at rest, with a retention policy.
- **Source control:** git on the laptop, synced to the Pi over the local network. Data is never committed.

## 14. Scalability limits on the Pi 4

| Fits on the Pi 4 | Needs more or different hardware |
|---|---|
| One CSI camera, 120 fps, Y-plane + pupil (to be confirmed at G1) | **A second CSI camera.** The Pi 4 has one CSI port, so the second camera must be USB, another Pi, or a Pi 5. |
| Classical iris pipeline on stills | Continuous person detection **alongside** 120 fps iris processing |
| Small gallery (~30) | Deep iris models (ResNet100, ViT) |
| Local event output | Multiple cameras running different models. Closest options: AI Camera (IMX500) for the doorway, or a Pi 5 with an accelerator. |

The ports (`CameraSource`, `VisionModule`, `EventSink`) are what let the logic move to stronger hardware without a rewrite.

## 15. Risks and fallbacks

| Risk | Impact | Fallback |
|---|---|---|
| Pixel density too low at a safe distance | No iris recognition | Move closer (after ICNIRP), full-resolution stills for enrollment, or a macro/M12 lens later |
| Python cannot sustain 120 fps | PLR latency measured wrong | 56 fps, option C, or option D |
| Unverified sensor delays | Control timing errors | Rely on per-frame metadata and the in-frame indicator LED |
| No IR yet | No real iris data | Milestone 1 and pupil work under visible light; iris waits for P6 |
| Autofocus under IR | Blur | Calibrated manual `LensPosition` |
| Python 3.13 vs open-iris dependencies | Install fails | Evaluate on the laptop, or continue with the classical baseline |
| Licences (GPL, non-commercial, research-only) | Usage blocked | Use only as offline evaluation tools outside the platform |
| Heat | Throttling | Heatsink/fan, smaller ROI |
| SD card wear | Card failure | Record to the HDD only |
| Biometric data (Egypt Law 151/2020) | Legal and ethical exposure | Encryption, written consent, ethics approval before any participant, security gates |
| Preview stream is unauthenticated | Anyone on the Wi-Fi can watch the eye video | Bind to a chosen interface, off by default, security gate S6 (see P1) |

---

## 16. Phases and tasks

**Dependencies:** P0 → P1 → P2 → **G1** → P4 → P5 → (P6 gate) → P7 ‖ P8 → P9 → P10

**Hardware key:** 💻 laptop only · 🍓 Pi only · 📷 Pi + camera · 💡 simple visible-LED circuit · 🔴 IR (P6 onwards)

Every phase ends with **its exit gate (Section 11)**. The phase-specific security tests are listed under each phase.

### P0 — Environment and baseline

#### P0-T1 — Repository and tooling
- **Goal:** `git init`, `pyproject.toml` (ruff with `S` rules, pytest), `.gitignore` (excludes `data/`), empty package skeleton.
- **Dependencies:** —
- **Technology:** Python 3.13, pytest, ruff
- **Files:** `pyproject.toml`, `.gitignore`, `src/iriskey/__init__.py`, `tests/test_smoke.py`
- **Expected output:** `pytest` passes (one test)
- **Test procedure:** `pytest -q` on the laptop and the Pi
- **Acceptance:** same command passes on both
- **Hardware:** 💻🍓
- **Risks:** version drift between Windows and the Pi; mitigated by pinning dependencies

#### P0-T2 — Pi virtual environment
- **Goal:** venv with `--system-site-packages`; Picamera2 imports inside it. Install the security tools.
- **Dependencies:** P0-T1
- **Technology:** venv; apt (**needs approval**: `python3-opencv`, `python3-scipy`); pip (`pip-audit`, `detect-secrets`)
- **Files:** `docs/setup-pi.md`, `requirements.lock`
- **Expected output:** `python -c "import picamera2, cv2, scipy"` works
- **Test procedure:** environment-check script
- **Acceptance:** all imports succeed; versions recorded
- **Hardware:** 🍓
- **Risks:** apt vs pip conflicts on numpy 2.x

#### P0-T3 — Claude Code environment
- **Goal:** `CLAUDE.md`, two skills, two agents, hooks (Section 12).
- **Dependencies:** P0-T1
- **Files:** `CLAUDE.md`, `.claude/skills/*/SKILL.md`, `.claude/agents/*.md`, `.claude/settings.json`
- **Expected output:** hooks active
- **Test procedure:** a blocked command is refused (dry test); editing a file triggers ruff
- **Acceptance:** block and lint both observed
- **Hardware:** 💻
- **Risks:** settings format differs across Claude Code versions

#### P0-T4 — Mount the HDD
- **Goal:** mount the HDD at `/mnt/iriskey-data` through a safe fstab entry (`nofail`).
- **Dependencies:** you connect the HDD
- **Technology:** existing filesystem or ext4. **No formatting without explicit approval.**
- **Files:** `docs/setup-pi.md`
- **Expected output:** writable space
- **Test procedure:** write 1 GB and measure throughput; reboot
- **Acceptance:** throughput ≥ the recording requirement (computed in P1-T6); the Pi survives a reboot with the drive attached or absent
- **Hardware:** 🍓
- **Risks:** HDD power, wrong filesystem (NTFS?)

#### P0-T5 — Phase-gate script
- **Goal:** `scripts/phase_gate.sh` runs all tests plus S1–S9 and writes a report.
- **Dependencies:** P0-T2
- **Files:** `scripts/phase_gate.sh`, `tests/security/`
- **Test procedure:** run it on the empty project; then plant a fake secret and a fake `data/x.npy` in a throwaway branch and confirm the gate fails
- **Acceptance:** the gate passes on clean code and fails on each planted violation
- **Hardware:** 💻🍓

**🔒 P0 exit gate, phase-specific security tests:**
- SSH: confirm key-based login works, and record whether password login is still enabled (recommend disabling it; **change needs your approval**).
- Confirm no stray private key files remain in the Pi user's home directory.
- `.claude/settings.json` blocks the destructive commands listed in Section 12.

### P1 — Camera acquisition core (Milestone 1, part 1)

#### P1-T1 — `Frame`, `CameraSource` port, `SyntheticSource`
- **Goal:** the interfaces, and a synthetic source with exact timestamps.
- **Dependencies:** P0
- **Technology:** dataclasses, numpy
- **Files:** `core/frame.py`, `camera/source.py`, `camera/synthetic_source.py`
- **Test procedure:** unit: ordering, immutability, validation
- **Acceptance:** tests pass (**synthetic only**)
- **Hardware:** 💻
- **Risks:** weak interface; reviewed by `architecture-reviewer`

#### P1-T2 — `Picamera2Source` and profiles
- **Goal:** open the camera, apply a profile, deliver frames with complete metadata.
- **Dependencies:** P1-T1
- **Technology:** Picamera2, YAML (`safe_load`)
- **Files:** `camera/picamera2_source.py`, `camera/profiles.py`, `config/profiles/*.yaml`
- **Test procedure:** hw: each of the 3 modes opens; metadata is complete; controls are applied (read back from metadata)
- **Acceptance:** 3 modes × 30 s with no errors; metadata includes `SensorTimestamp`, `ExposureTime`, `AnalogueGain`, `LensPosition`
- **Hardware:** 📷
- **Risks:** U1

#### P1-T3 — Ownership and cleanup
- **Goal:** one owner process; clear busy error; guaranteed cleanup (signals, `atexit`).
- **Dependencies:** P1-T2
- **Files:** `camera/ownership.py`
- **Test procedure:** hw: start `rpicam-hello` in the background and try to open → clear error; `kill -INT` → camera released
- **Acceptance:** 10 open/close/kill cycles with no camera-busy
- **Hardware:** 📷

#### P1-T4 — `FrameBus` with bounded queues
- **Goal:** `latest` and `fifo` policies, counters, `frames_dropped`.
- **Dependencies:** P1-T1
- **Files:** `core/bus.py`
- **Test procedure:** unit: a slow consumer never blocks the producer; counters exact
- **Acceptance:** producer never blocks under `latest`
- **Hardware:** 💻
- **Risks:** Picamera2 buffer lifetime

#### P1-T5 — `FileReplaySource`
- **Goal:** replay recorded frames with their original timestamps.
- **Dependencies:** P1-T1
- **Technology:** raw Y frames + JSONL sidecar metadata (**no pickle**)
- **Files:** `camera/replay_source.py`
- **Test procedure:** unit round-trip (record → replay → compare)
- **Acceptance:** seq and timestamps identical
- **Hardware:** 💻

#### P1-T6 — Recorder and stills
- **Goal:** raw Y + metadata recording (for analysis), H.264 HW recording (for viewing), full-resolution stills.
- **Dependencies:** P1-T4, P0-T4
- **Files:** `sinks/recorder.py`, `sinks/stills.py`
- **Test procedure:** hw: 5 min at 120 fps with 0 recorder drops
- **Acceptance:** drops below the agreed threshold; files readable by replay
- **Hardware:** 📷 + HDD
- **Risks:** HDD throughput

#### P1-T7 — Preview stream sink
- **Goal:** replace standalone `rpicam-vid` with a stream from the same process, viewable in VLC.
- **Dependencies:** P1-T4
- **Technology:** H264Encoder + MPEG-TS over TCP
- **Files:** `sinks/preview_stream.py`
- **Test procedure:** hw + manual: VLC on the laptop shows the stream **while** the recorder runs
- **Acceptance:** stream and recording together for 10 min
- **Hardware:** 📷 + 💻
- **Risks:** encoder load; unauthenticated stream (see gate)

#### P1-T8 — CLI and health
- **Goal:** `iriskey run|record|still|info`; watchdog and reconnect.
- **Dependencies:** P1-T2 … T7
- **Files:** `cli.py`, `app/runner.py`, `app/supervisor.py`, `app/config.py`, `app/exit_codes.py`, `core/events.py` (events v0, `docs/events.md`)
- **Test procedure:** fault injection: camera loss simulated in software (**no cable pulling**)
- **Acceptance:** `camera_error` emitted; the process exits and a supervised restart reopens the camera (A12: no in-process reopen)
- **Hardware:** 📷

**🔒 P1 exit gate, phase-specific security tests:**
- The preview stream is **off by default**, binds only to the configured interface, and the gate verifies the listening port with `ss -tlnp`.
- The stream's exposure is documented: it is unauthenticated and limited to the trusted LAN. Authentication is added before any use with human eyes (P5-T5).
- Recording paths: files are written only under the configured data directory; path traversal in config (`../`) is rejected.
- The lock file and ownership check cannot be abused to kill unrelated processes. The platform stops only its own processes.
- Resource-exhaustion test: disk-full during recording ends in a clean stop (`recording_stopped: disk_space`, `storage_error`, exit 4: not restarted, A14), not corruption or a crash loop.

### P2 — Camera characterization (Milestone 1, part 2)

All targets are **non-human**: a printed eye with an 11.7 mm iris, a ruler/checkerboard, a visible LED.

#### P2-T1 — FPS, drops and timestamps per mode
- **Dependencies:** P1
- **Files:** `bench/metrics.py`, `docs/reports/P2-T1.md`
- **Test procedure:** 3 modes × 10 min
- **Acceptance:** report contains p50/p99 frame interval and drop %
- **Hardware:** 📷

#### P2-T2 — Control latency (U1)
- **Goal:** how many frames until `ExposureTime`, `AnalogueGain` and `LensPosition` take effect.
- **Dependencies:** P2-T1
- **Technology:** step changes, read back from metadata, constant-brightness target
- **Files:** `bench/control_latency.py`
- **Test procedure:** 50 steps per control
- **Acceptance:** distribution documented and fed into `CaptureManager`
- **Hardware:** 📷

#### P2-T3 — Focus calibration
- **Goal:** best `LensPosition` at 8, 10, 12, 15 and 20 cm; real minimum focus distance.
- **Dependencies:** P2-T1
- **Technology:** sweep + sharpness (variance of Laplacian / Tenengrad), autofocus for comparison
- **Files:** `bench/focus_sweep.py`, `config/focus_table.yaml`
- **Test procedure:** 3 repeats per distance
- **Acceptance:** repeatable LensPosition (tolerance to be set); result labelled **visible light**; redone under IR in P6
- **Hardware:** 📷 + rig
- **Risks:** U6

#### P2-T4 — Real pixel density (U3)
- **Goal:** px/mm and px across the iris for each mode and distance.
- **Dependencies:** P2-T3
- **Files:** `bench/pixel_density.py`
- **Expected output:** a measured table replacing the calculated one in Section 5
- **Acceptance:** **operating-distance decision** presented to you
- **Hardware:** 📷 + rig
- **Risks:** if binned modes are not enough, use full-resolution stills for iris

#### P2-T5 — Indicator LED sync
- **Goal:** a visible LED on GPIO, in the frame; measure GPIO-to-first-lit-frame delay.
- **Dependencies:** P2-T1
- **Technology:** gpiozero or lgpio; `time.monotonic_ns` vs `SensorTimestamp`
- **Files:** `bench/led_sync.py`
- **Test procedure:** 200 pulses
- **Acceptance:** delay distribution documented; method approved for PLR
- **Hardware:** 📷 💡 (visible LED + resistor, **never aimed at an eye**)
- **Risks:** rolling shutter can light only part of a frame

#### P2-T6 — Soak and thermal
- **Goal:** 60 min at 120 fps with recording.
- **Dependencies:** P1-T6
- **Files:** `docs/reports/P2-T6.md`
- **Acceptance:** no memory leak (stable RSS); throttle state documented
- **Hardware:** 📷 + HDD

**🎯 Milestone 1 is complete when:** acquisition is reliable, image quality is repeatable, iris pixel coverage is known, focus is stable, timestamps are correct, video capture is reliable and frame delivery is consistent. **All of it measured on the physical camera with non-human targets.**

**🔒 P2 exit gate, phase-specific security tests:**
- GPIO safety: the code refuses pin numbers outside an allow-list, and LED drive is always released on exit or crash (tested by killing the process mid-pulse).
- Benchmark scripts run as a normal user (no `sudo`).
- Bench reports contain no raw images, only numbers and plots of non-human targets.

### G1 — Benchmark gate and language decision

#### P3-T1 — W1–W4 in Python
- **Dependencies:** P2
- **Files:** `bench/workloads.py`, `docs/reports/G1.md`
- **Acceptance:** full metric set (Section 9)
- **Hardware:** 📷

#### P3-T2 — (Conditional) W1–W2 in C++ or Rust
- **Goal:** compare **only if** Python fails.
- **Dependencies:** P3-T1
- **Files:** `bench/native/`
- **Hardware:** 📷

#### P3-T3 — Decision
- **Goal:** present option A, C or D with the numbers.
- **Acceptance:** **your approval**

**🔒 G1 exit gate, phase-specific security tests:** if a native module (C/D) is chosen, add compiler hardening flags (`-fstack-protector-strong`, `-D_FORTIFY_SOURCE=2`), run the native code under AddressSanitizer in tests, and run `pip-audit`/`cargo audit` on the new toolchain dependencies.

### P4 — Processing framework

#### P4-T1 — `VisionModule`, manifest, registry, config
- **Dependencies:** P1-T4
- **Files:** `core/module.py`, `config/modules.yaml`
- **Test procedure:** unit
- **Acceptance:** a dummy module is enabled and disabled through config
- **Hardware:** 💻

#### P4-T2 — `ModuleRunner`, isolation, budgets
- **Dependencies:** P4-T1
- **Files:** `core/module_runner.py` (not `runner.py`: the P1-T8 session runner is `app/runner.py`)
- **Test procedure:** fault injection: exception, hang, budget overrun
- **Acceptance:** the camera keeps running; `module_failed` emitted
- **Hardware:** 💻📷

#### P4-T3 — `EventBus`, schema v1, `JsonlSink`, `CallbackSink`
- **Dependencies:** P4-T1
- **Technology:** pydantic or jsonschema
- **Files:** `core/events.py`, `sinks/jsonl.py`, `docs/events.md`
- **Test procedure:** schema validation; no biometric fields allowed in any payload
- **Acceptance:** new event types need no change to the envelope
- **Hardware:** 💻

#### P4-T4 — Compatibility test
- **Goal:** a new module = a new file + config, with **zero** changes to `camera/`.
- **Dependencies:** P4-T1 … T3
- **Files:** `tests/compat/`
- **Acceptance:** the test fails if `camera/` imports anything from `modules/`
- **Hardware:** 💻

**🔒 P4 exit gate, phase-specific security tests:**
- The module registry loads modules **only by name from an allow-list in the package**. Arbitrary import paths from config are rejected (prevents code injection through config).
- Event schema enforcement: payloads with unknown fields, image arrays or IrisCode bytes are rejected (test with crafted payloads).
- JSONL sink: files are created `0600`; log rotation cannot be pointed outside the data directory.
- Process-isolated modules receive only the frame data they need, not the full config or keys.

### P5 — Eye and pupil (visible light; non-human targets first, then your own eye with your consent)

#### P5-T1 — Synthetic eye generator with ground truth
- **Goal:** synthetic eye images with known pupil/iris, glints, eyelids, noise.
- **Dependencies:** P4
- **Files:** `tests/fixtures/synth_eye.py`
- **Acceptance:** controllable parameters, fixed seed
- **Hardware:** 💻

#### P5-T2 — `PupilDetector` (sub-pixel ellipse)
- **Dependencies:** P5-T1
- **Technology:** OpenCV
- **Files:** `modules/pupil/detector.py`
- **Test procedure:** unit on synthetic images; replay on the printed target
- **Acceptance:** error on synthetic images below a set threshold, **reported as an upper bound, not real performance**
- **Hardware:** 💻📷

#### P5-T3 — `PupilTracker`, mm calibration, quality flags
- **Dependencies:** P5-T2, P2-T4
- **Files:** `modules/pupil/tracker.py`, `modules/pupil/calibration.py`
- **Test procedure:** replay
- **Acceptance:** diameter curve in mm from the target, with blink/occlusion flags
- **Hardware:** 📷

#### P5-T4 — `IrisQuality`
- **Goal:** sharpness, occlusion, glints, iris diameter in px, usable pixels.
- **Dependencies:** P5-T2
- **Files:** `modules/quality/`
- **Acceptance:** `iris_quality_passed/failed` with reasons
- **Hardware:** 💻📷

#### P5-T5 — First real-eye video (your own eye)
- **Goal:** test the detector under normal visible light.
- **Dependencies:** P5-T3, **your consent**, P5 security items below in place
- **Technology:** **no IR, no strong stimulus**
- **Files:** `data/` (gitignored, encrypted)
- **Expected output:** a failure-mode report
- **Acceptance:** honest report of what worked and what failed
- **Hardware:** 📷
- **Risks:** dark irises under visible light

**🔒 P5 exit gate, phase-specific security tests (first real biometric data):**
- **Encryption at rest:** eye recordings are written encrypted (e.g. `cryptography` Fernet / AES-GCM); a test confirms no plaintext frame is ever written to disk, including temp files.
- **Key handling:** the encryption key is outside the repo and outside `data/`, with `0600` permissions; the gate's secret scan confirms it.
- **Preview stream:** authenticated or disabled whenever a human eye is in front of the camera.
- **Retention:** a deletion command removes a subject's recordings, and a test verifies the files are gone.
- **No exfiltration:** network test confirms no process sends frames off the Pi except the explicitly enabled preview stream on the LAN.

### P6 — 🔴 IR gate (hardware; blocks P7/P8 on humans)

#### P6-T1 — IR selection and calculation
- **Goal:** 850 nm source whose datasheet gives radiant flux or radiant intensity; ICNIRP calculation at the **minimum** operating distance from P2-T4, with a 10× margin.
- **Dependencies:** P2-T4
- **Files:** `docs/safety/ir-exposure.md`
- **Acceptance:** **approval from you and the supervisor**
- **Hardware:** 🔴

#### P6-T2 — Driver and filter
- **Goal:** constant-current driver (never an LED directly on GPIO); optional 850 nm long-pass filter.
- **Dependencies:** P6-T1
- **Files:** `docs/hardware/`
- **Acceptance:** measured on a **non-human** target first
- **Hardware:** 🔴

#### P6-T3 — Re-characterization under IR
- **Goal:** redo P2-T3 and P2-T4 under IR (focus shift, SNR, exposure).
- **Dependencies:** P6-T2
- **Acceptance:** an IR focus table
- **Hardware:** 📷🔴

#### P6-T4 — Ethics
- **Goal:** consent text, ethics committee submission, exclusion criteria (from the PDF).
- **Acceptance:** committee approval **before any participant other than you**

**🔒 P6 exit gate, phase-specific security tests:**
- IR safety interlock in software: the IR enable signal has a maximum on-time and duty cycle enforced in code, and it is forced off on crash, kill or watchdog timeout (tested).
- IR cannot be turned on through config alone without the approved exposure profile.
- Safety documents (`docs/safety/`) are version-controlled and referenced by the config.

### P7 — Iris recognition (after P6)

#### P7-T1 — `IrisSegmenter`
- **Goal:** coarse-to-fine IDO or Hough, with eyelid/glint masks.
- **Dependencies:** P5, P6-T3
- **Files:** `modules/iris/segment.py`
- **Test procedure:** synthetic + NIR replay
- **Acceptance:** boundary accuracy measured against manual annotations on a small frame set
- **Hardware:** 💻📷🔴

#### P7-T2 — Evaluate open-iris on the laptop
- **Goal:** compare its segmentation with the baseline on the same data; check installation on Python 3.13 / aarch64.
- **Dependencies:** P7-T1
- **Files:** `docs/reports/P7-T2.md`
- **Acceptance:** adopt-or-reject decision backed by numbers
- **Hardware:** 💻

#### P7-T3 — `normalize.py` (rubber sheet)
- **Dependencies:** P7-T1
- **Test procedure:** unit: scale/translation invariance on synthetic images
- **Acceptance:** dimensions chosen and justified
- **Hardware:** 💻

#### P7-T4 — `encode.py` (1D Log-Gabor + mask)
- **Dependencies:** P7-T3
- **Test procedure:** unit: same image → same code; mask correctness
- **Acceptance:** bit count documented
- **Hardware:** 💻

#### P7-T5 — `match.py` (masked fractional HD, rotation, normalization)
- **Dependencies:** P7-T4
- **Test procedure:** unit: HD(x, x) = 0, symmetry, rotation handling
- **Acceptance:** tests pass
- **Hardware:** 💻

#### P7-T6 — `store.py` (encrypted enrollment on the Pi)
- **Dependencies:** P7-T5
- **Test procedure:** unit
- **Acceptance:** no plaintext template on disk
- **Hardware:** 🍓

#### P7-T7 — Evaluation harness
- **Goal:** DET, EER, subject-level bootstrap CI, permutation test.
- **Dependencies:** P7-T5
- **Files:** `bench/eval_iris.py`
- **Acceptance:** the operating threshold comes from here. Every number is reported with subject count and CI.
- **Hardware:** 💻

**🔒 P7 exit gate, phase-specific security tests:**
- **Template protection:** templates are encrypted at rest; a test confirms no plaintext IrisCode in the store, logs, events or temp files.
- **Matching side channels:** events and logs expose the decision and distance only for the claimed or best match, never the full gallery score list.
- **Replay of templates:** an injected template file (not produced by enrollment) is rejected (integrity check with an authenticated encryption tag).
- **Enrollment integrity:** enrollment requires the operator command plus the quality gate; a failed-quality capture cannot be enrolled.
- **Robustness:** malformed images (empty, wrong dtype, huge, truncated) and adversarial inputs (blank frame, printed iris photo) fail cleanly with `recognition_failed`, never crash.
- **Presentation-attack baseline:** printed iris and screen replay are tested and the results recorded (feeds P8).

### P8 — PLR liveness (after P6; can run in parallel with P7)

#### P8-T1 — Stimulus controller
- **Goal:** controlled visible LED with in-frame indicator, rate limit < 3 Hz, pulse schedule.
- **Dependencies:** P2-T5, P6-T4
- **Files:** `modules/liveness/stimulus.py`
- **Acceptance:** sync documented; safety limits enforced in code
- **Hardware:** 📷💡

#### P8-T2 — PLR curve and features
- **Goal:** CA, LAT, CV, etc., plus CA/BPD ratio and 63 % recovery time.
- **Dependencies:** P5-T3, P8-T1
- **Files:** `modules/liveness/plr.py`, `modules/liveness/features.py`
- **Test procedure:** synthetic curves with known values + replay
- **Acceptance:** features recovered within a set tolerance
- **Hardware:** 💻📷

#### P8-T3 — Liveness decision
- **Goal:** simple rules with ranges **calibrated from our data** (not from the PDF); exploratory PAD evaluation (printed photo, screen).
- **Dependencies:** P8-T2
- **Acceptance:** report on exploratory attacks, explicitly labelled **not ISO/IEC 30107-3 compliant**
- **Hardware:** 📷🔴

**🔒 P8 exit gate, phase-specific security tests:**
- Photosensitivity safety: the stimulus rate limit (< 3 Hz) and maximum brightness cannot be overridden by config (tested with hostile config).
- Stimulus fail-safe: the LED is forced off on crash or kill (tested).
- Liveness cannot be skipped: the verification flow refuses a match when liveness did not run or failed (tested by disabling the module).
- Timing manipulation: frames with a missing or non-monotonic `sensor_ts` invalidate the PLR attempt.

### P9 — Integration

#### P9-T1 — Verification flow orchestrator
- **Goal:** capture → quality → liveness → segment → encode → match → events.
- **Dependencies:** P7, P8
- **Files:** `cli.py verify|enroll`
- **Test procedure:** end-to-end replay + hardware
- **Acceptance:** complete flow with correct events; no biometric data in events
- **Hardware:** 📷🔴

#### P9-T2 — Example external consumer
- **Goal:** a separate script that reads events and prints them. **No door logic.**
- **Dependencies:** P4-T3
- **Acceptance:** the consumer imports nothing from the core
- **Hardware:** 💻

#### P9-T3 — (Optional) `MqttSink` or `HttpSink`
- **Dependencies:** P9-T2
- **Acceptance:** built only if a real consumer needs it

**🔒 P9 exit gate, phase-specific security tests:**
- **Event authenticity:** events consumed by external applications are signed (HMAC with a shared key) so a consumer can reject forged `identity_matched` events.
- **Replay protection:** each event carries a unique `event_id` and timestamp; the example consumer rejects duplicates and stale events.
- **Network adapters (if built):** MQTT uses authentication (and TLS if it leaves the Pi); HTTP binds to localhost or LAN only, with authentication; both are fuzzed with malformed input.
- **End-to-end abuse tests:** printed iris, screen replay, wrong person, no person, camera covered: each produces the correct rejection event.

### P10 — Hardening

#### P10-T1 — systemd service and logging
- **Acceptance:** automatic restart; log rotation; runs as a dedicated non-root user

#### P10-T2 — 24-hour soak
- **Acceptance:** no leaks; reconnect works

#### P10-T3 — Documentation and offline install
- **Acceptance:** installation from the wheelhouse succeeds with no internet

**🔒 P10 exit gate (final security review):**
- Full re-run of every earlier phase-specific security test (security regression).
- systemd sandboxing: `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, and `ReadWritePaths` limited to the data directory; verified with `systemd-analyze security`.
- Final `pip-audit` and secret scan on the release state.
- Threat-model document (`docs/security/threat-model.md`) covering: spoofing (presentation attacks), tampering (templates, events, config), information disclosure (biometric data, stream), denial of service (camera busy, disk full), elevation of privilege (service user).
- Independent review by the read-only `code-reviewer` agent across the full codebase.

---

## 17. Implementation loop (after approval)

For each task:
1. Explain the task.
2. Confirm the acceptance criteria.
3. Inspect existing files.
4. Write or update tests first.
5. Make the smallest change.
6. Run the relevant tests.
7. Run the regression tests.
8. Benchmark where applicable.
9. Review.
10. Update documentation.
11. Report the actual evidence (synthetic, replay or physical).
12. **Stop and wait for your approval.**

At the end of each phase: run the **exit gate (Section 11)**, publish the gate report, and **wait for your approval before the next phase.**

**Never, without explicit approval:**
- apt installs, `sudo`, system changes, or disk formatting.
- IR on a human eye before P6.
- Biometric images leaving the Pi.
