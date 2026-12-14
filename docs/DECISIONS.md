# Decisions log

`D#` = approved by the user. `A#` = provisional assumption (not yet approved).
Add new entries at the bottom; never delete — mark superseded entries instead.

| ID | Date | Decision | Why | Status |
|---|---|---|---|---|
| D1 | 2026-12-12 | Camera Module 3 NoIR is a close-range eye camera only (~10–20 cm rig; exact distance from P2-T4) | At 30–40 cm the iris is ~60 px in 120/56 fps modes (calculated) | approved |
| D2 | 2026-12-12 | Doorway / person detection uses a separate second camera later | Different optics; Pi 4 has one CSI port | approved |
| D3 | 2026-12-12 | No IR owned yet; characterization on non-human targets; no IR on human eyes before ICNIRP approval | Eye safety | approved |
| D4 | 2026-12-12 | PDF prototype code is not reused; modules written fresh with tests | User decision | approved |
| D5 | 2026-12-12 | Door/lock logic is outside the platform | Brief | approved |
| D6 | 2026-12-12 | Every sprint ends with full tests + security test gate, then user approval | User request | approved |
| D7 | 2026-12-12 | Plan split into sprints; compact `docs/PLAN.md` is the working plan; detailed plan kept as reference | Save AI tokens | approved |
| D8 | 2026-12-12 | Every problem/bug logged in `docs/ISSUES.md` with root cause, fix and regression test | User request | approved |
| D9 | 2026-12-12 | `AGENTS.md` is the entry file for any AI; `CLAUDE.md` imports it | User request | approved |
| D10 | 2026-12-12 | Code hosted on a **public** GitHub repo `iriskey-camera-platform`; machine-specific values only in gitignored `LOCAL.md`; biometric data never committed | Project will grow; user choice | approved |
| A1 | 2026-12-12 | Python + Picamera2; final language decision at G1 (Sprint 4) | Official API, ecosystem | approved 2026-12-12 |
| A2 | 2026-12-12 | Small-gallery identification (≤ 30) + 1:1 verification | PDF sample size | approved 2026-12-12 |
| A3 | 2026-12-12 | Events: in-process callback + JSONL first; MQTT/HTTP later | Simplest | approved 2026-12-12 |
| A4 | 2026-12-12 | Preview stream + recording from the same process | Avoid camera-busy | approved 2026-12-12 |
| A5 | 2026-12-12 | PLR stimulus is visible light; IR is for imaging only | Visible light drives the reflex | approved 2026-12-12 |
| D11 | 2026-12-12 | No fixed deadline; sprint order stays as in `docs/PLAN.md` | User answer | approved |
| D12 | 2026-12-12 | Team of at least 5 people works on the repo: feature branches + pull requests instead of direct commits to `main` (branch protection on `main`: not now, revisit after P0-T5; still open: AI agent use, required approvals) | User answer | approved |
| D13 | 2026-12-12 | Supported Python: `>=3.11` (laptop 3.11, Pi 3.13; **laptop 3.13 since 2026-12-14**, user choice on the new laptop); tests must pass on both | User answer; resolves ISSUE-007 | approved |
| D14 | 2026-12-12 | Disable `rpcbind` (service + socket) on the Pi; only SSH (22) may listen on the network for now (gate S6 allow-list) | Not used by IrisKey; reduces attack surface (ISSUE-011) | approved |
| D15 | 2026-12-12 | **No HDD, permanently.** P0-T4 cancelled. Data lives on the SD card in `~/iriskey-data` (mode 0700) on the Pi; recording sizes and soak tests must fit the SD card (~21 GB free) | User cannot connect an HDD (ISSUE-005) | approved |
| A6 | 2026-12-14 | Camera lock file is `<home of the uid>/.local/state/iriskey/camera.lock` (flock; home from the user database, not the environment). Two different users are not covered (libcamera EBUSY is the backstop); revisit with the service user in P10-T1 (e.g. systemd `RuntimeDirectory` + shared group) | Same file for SSH, CLI and service of one user; not in shared `/tmp` (ISSUE-020) | approved 2026-12-14 |
| A7 | 2026-12-14 | Signal policy belongs to the entrypoint/service. `owned_camera()` installs SIGINT/SIGTERM/SIGHUP → exit handlers only on the main thread (default) and defers a signal during the camera close; SIGHUP means exit until the service defines reload | Process-wide state should not be hidden in the camera layer (ISSUE-020) | approved 2026-12-14 |
| A8 | 2026-12-14 | After a camera failure the process exits and is restarted (systemd later); no in-process reopen as the recovery path. If the camera does not close (`CameraCloseError`) the lock stays held until exit | ISSUE-019 showed in-process reopen after EBUSY is fragile; a free lock must mean a free camera (ISSUE-020) | approved 2026-12-14 |
| A9 | 2026-12-14 | `Picamera2Source` relies on Picamera2 **0.3.39** internals (`Picamera2._cm._cms`) and English libcamera error texts; `PICAMERA2_TESTED` pins it and a Pi hw test fails on any other version; re-check both after an apt upgrade | Needed for ISSUE-019/ISSUE-003; makes an upgrade visible instead of silent | approved 2026-12-14 |
| A10 | 2026-12-14 | Thread that reads the camera (capture loop, later CaptureManager) always uses a finite `read()` timeout, and shutdown calls `stop()` before `join()`; making it a daemon thread is only a backstop | Python joins non-daemon threads before atexit cleanup runs, and a daemon thread can still be inside Picamera2 C code at exit (ISSUE-020, ISSUE-021) | approved 2026-12-14 |
| A11 | 2026-12-14 | `CameraSource` stays the frame port (start/stop/read of Y frames). Sprint 2 adds **optional capability interfaces** (typing `Protocol`s) that `Picamera2Source` implements and replay/synthetic sources do not: `ControlCapable.set_controls()` (P2), `StillCapable.capture_still()` (P1-T6; the CaptureManager owns pause → mode switch → resume) and `EncoderCapable` (hardware H.264 on the owned camera for the recorder P1-T6 and preview P1-T7). Sinks get them only through the CaptureManager, the single owner; nothing else touches Picamera2 | Encoders and stills attach to the Picamera2 object, which the Y-only FrameBus cannot carry; keeps the one-owner rule (ISSUE-021, architecture review high finding) | approved 2026-12-14; design detail in P1-T6 |
| A12 | 2026-12-14 | Camera loss is recovered by a **supervised process restart**: the process emits `camera_error`, exits non-zero, and a supervisor (a wrapper loop now, systemd in P10-T1) starts it again; no in-process reopen. P1-T8 acceptance changed to match | Follows A8; ISSUE-019 showed in-process reopen after libcamera errors is fragile | approved 2026-12-14 |
| D16 | 2026-12-14 | **Recording target (P1-T6):** (A) H.264 hardware video runs continuously for viewing (every 2nd frame by default, ~1 MB/s); (B) raw Y + metadata at full rate only as **bursts of up to 5 s**, held in RAM (at most 1 GiB) and written to the SD card in the background. One burst at a time. Done when: 5 min of H.264 plus repeated 5 s raw bursts with 0 recorder drops | SD card sustains ~19 MB/s (`docs/reports/p1-t6-sd-write-speed.md`); raw Y at 120 fps is ~159 MB/s; on the Pi, H.264 on every frame cost ~13 fps of capture, every 2nd frame cost nothing (physical camera) | approved 2026-12-14 (user chose A + B) |
