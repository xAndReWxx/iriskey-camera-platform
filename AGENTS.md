# AGENTS.md — read this first

Entry point for any AI agent or new contributor. It is enough to start working
without reading the full plan. Keep it short and current: **update "Current status"
at the end of every task.**

## What this is
IrisKey Camera Platform: a reusable camera platform on a Raspberry Pi 4. The first
use case is close-range eye imaging: pupil tracking, PLR liveness, iris recognition.
The platform **reports** events; it never controls a door or lock.

## Current status
| | |
|---|---|
| Phase | Sprint 1 **approved 2026-12-14**; Sprint 2 **approved 2026-12-15** (`docs/reports/sprint-2.md`); **Sprint 3 (camera characterization) in progress** |
| Current sprint / task | **P2-T1 done** (`docs/reports/p2-t1.md`; D18: eye tracking at 60 fps, `eye-60`). **P2-T2 done, waiting for user approval** (`docs/reports/p2-t2.md`, branch `sprint3/p2-t2`, stacked on p2-t1; nothing merged into `main`): delays at 6 buffers exposure 11 / gain 12 / lens 14 frames (= buffer_count + 5/6/8), image on the same frame as the metadata (lens 1–2 frames earlier); in `camera.controls.CONTROL_DELAY_FRAMES`. User decisions open: buffer_count 3 in eye-60 (ISSUE-035), ISSUE-034 (G1 latency rule), ISSUE-038 (Windows-only flaky timing tests). **P2-T3/T4 done** (`docs/reports/p2-t3.md`, branch `sprint3/p2-t3`, stacked on p2-t2; scope cut by the user 2026-12-20: one distance, no printed target): focus at 12.5 cm = LensPosition 7.74 (profile 8.0 kept); pixel density calculated (eye-60 ≈ 14.2 px/mm, iris ≈ 166 px); **proposed operating distance 12.5 cm**. ISSUE-033 governor experiment done by the user (performance: eye-120 92.5 fps / 23 % drops, not enough for 120 fps). Next: P2-T6 soak (`frame_timing.py --profile eye-60 --encode video --seconds 3600 --target "none soak"`, skipped again by the user 2026-12-20), P2-T5 (LED wiring, needs approval), Sprint 3 gate. Rig notes: IR boards unplugged for visible-light tests (ISSUE-036); targets must stand fixed, not hand-held; `control_latency.py` uses a manual 8 ms × gain 8 base |
| Code written | Package skeleton, pytest + ruff (incl. `S`), `iriskey.envcheck`; Pi venv with apt opencv/scipy (see `docs/setup-pi.md`); Claude Code hooks, agents, skills in `.claude/`; sprint gate `scripts/sprint_gate.py`; `core.Frame`, `camera.CameraSource` port (contract in `camera/source.py`), `camera.SyntheticSource`; `camera.Picamera2Source` + validated YAML profiles in `config/profiles/` (eye-120, wide-56, full-14); `camera.ownership.owned_camera` (lock, busy check, signal/atexit cleanup; the real camera starts only inside it); `core.bus.FrameBus`; `camera.replay_source` (FileReplaySource + ReplayWriter); `camera.capabilities` (EncoderCapable, StillCapable, A11), `camera.capture.CaptureManager` (single owner), `core.recording` (format + writer, `.partial`, data-root check), `core.background_file`, `sinks/` (DataDir, RawBurstRecorder, VideoRecorder MPEG-TS, StillWriter PGM, PreviewStream TCP/MPEG-TS), `core.events` (events v0, `docs/events.md`), `app/` (config, runner, supervisor, exit codes A14), `cli.py` (`python -m iriskey info/run/record/still/supervise`); `bench/` (metrics, bounded TimingCollector, SystemSampler with clocks; A15) + `scripts/frame_timing.py` (P2-T1); `camera.controls` (measured control delays) + `scripts/control_latency.py` (P2-T2) |
| Last updated | 2026-12-20 |

## Where things are
| Need | Location |
|---|---|
| GitHub repo (**public**) | https://github.com/xAndReWxx/iriskey-camera-platform (branch `main`) |
| Working plan (sprints, tasks, gates) | `docs/PLAN.md` |
| Full detail for one task (look up its ID) | `docs/reference/plan-detailed.md` |
| Decisions and assumptions | `docs/DECISIONS.md` |
| Known problems, bugs and their fixes | `docs/ISSUES.md` (**read before debugging; log every new problem**) |
| Sprint gate reports / benchmarks | `docs/reports/` (created in Sprint 0) |
| Source code | `src/iriskey/` (created in Sprint 0) |
| Tests | `tests/` (`unit/ replay/ hw/ perf/ compat/ security/`) |
| Config (camera profiles, modules) | `config/` |
| Recordings, images, templates | `data/` locally, `~/iriskey-data` (SD card, 0700) on the Pi; no HDD (D15). **Gitignored. Biometric.** |
| Source PDF (IrisKey pupil plan, Arabic) | Not in the repo (owner keeps it locally; path in `LOCAL.md`). Text extracts with reversed Arabic, see ISSUES-002 |
| Machine-specific values (Pi user/host, local paths) | `LOCAL.md` (**gitignored**, never commit; copy `LOCAL.example.md`) |

## Hardware and access
- Raspberry Pi 4 Model B, 4 GB, Raspberry Pi OS **Trixie**, **Python 3.13.5**.
- SSH: `ssh <pi-user>@<pi-host>` (key auth from the laptop; real values in `LOCAL.md`).
- Camera: Camera Module 3 **NoIR** (`imx708_noir`). Modes: 1536×864 @ 120 fps (crop) · 2304×1296 @ 56 · 4608×2592 @ 14. `LensPosition` 0–15 in practice (higher values are clamped to 15, ISSUE-040); 12.5 cm ≈ 8.0.
- Stack: `picamera2 0.3.39`, `libcamera 0.8.0+rpt`, `rpicam-apps 1.15.0`.
- Pi 4 has **one** CSI port. A second camera (doorway) is planned separately.
- Laptop: Windows 11 (project path in `LOCAL.md`). Python: laptop 3.13 (since 2026-12-14), Pi 3.13; code must support `>=3.11` (D13).

## Key decisions (full list in docs/DECISIONS.md)
- This camera = close-range eye camera only (~10–20 cm rig).
- Language: Python + Picamera2, **provisional** until benchmark gate G1 (Sprint 4).
- Architecture: modular monolith, one process owns the camera; ports & adapters; bounded queues; pluggable `VisionModule`s; versioned events.
- No IR illuminator yet; no IR on human eyes before ICNIRP approval (Sprint 8).

## Rules (must follow)
1. One small task at a time; tests first; report real evidence labelled **synthetic / replay / physical camera**; then stop for user approval.
2. Every sprint ends with the **sprint gate**: full tests + security test S1–S9 + extras (see `docs/PLAN.md`).
3. Log every problem or bug in `docs/ISSUES.md` when found; add root cause, fix and regression test when solved.
4. Ask the user when anything is unclear. Do not guess requirements.
5. Never without explicit approval: `sudo`, `apt`, system/boot config changes, disk formatting, firmware updates.
6. Never commit or transmit biometric data; never put images/templates in events or logs. The repo is **public**: never commit hostnames, usernames, local paths or secrets (use `LOCAL.md`).
7. Only one process may own the camera: open it only through `owned_camera()` (lock file `~/.local/state/iriskey/camera.lock`). Before manual camera commands, check for leftover `rpicam-*` processes.
8. A CSI camera is detected only at boot: reseat the cable with power **off**, then boot.
9. Use English only: conversation, code, docs and commit messages.

## Commands (filled in during Sprint 0)
| Purpose | Command |
|---|---|
| Lint + tests (laptop) | `.venv/Scripts/ruff check .` then `.venv/Scripts/python -m pytest` |
| Lint + tests incl. `hw` (on Pi) | `cd <pi-project-path> && .venv/bin/ruff check . && .venv/bin/python -m pytest` |
| Environment report | `.venv/bin/python -m iriskey.envcheck` (Pi copy in `docs/reports/env-pi.json`) |
| Dependency audit (S2) | `.venv/bin/pip-audit -r requirements.lock` |
| Sprint gate (S1–S9 + tests) | `scripts/sprint_gate.sh --sprint <n> [--markdown docs/reports/sprint-<n>-gate.md]` (laptop: run with `sh`; S5/S6 and extras only on the Pi; allowed ports in `pyproject.toml` `[tool.iriskey.gate]`) |
| Camera check | `ssh <pi-user>@<pi-host> rpicam-hello --list-cameras` |
| Frame timing per mode (Pi, P2-T1) | `.venv/bin/python scripts/frame_timing.py --seconds 600 --target "printed eye"` (JSON line per mode; `--fps`, `--encode video`, numbers only) |
| Recorder acceptance (Pi, D16) | `.venv/bin/python scripts/recorder_acceptance.py --minutes 5 --burst-seconds 5` (prints JSON; deletes its recordings) |
| Run the platform (Pi) | `.venv/bin/python -m iriskey supervise -- run [--video] [--preview]` (events as JSON lines; config `config/iriskey.yaml` or `--config`) |
| Preview acceptance (Pi + laptop) | Pi: `scripts/preview_acceptance.py --host <pi-lan-address> --minutes 10`; laptop: `scripts/preview_check.py --host <pi-lan-address> --seconds 660 --min-seconds 595` |
| Watch the preview | `ssh -L 8090:127.0.0.1:8090 <pi-user>@<pi-host>`, then VLC `tcp://127.0.0.1:8090` (preview must be enabled; unauthenticated, never with a human eye before S7-T2) |
