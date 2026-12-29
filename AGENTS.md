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
| Phase | Sprints 1, 2, 5, 6 **approved**; Sprint 3 closed with cuts (D19); Sprint 4 G1 **decided: Python at 60 fps (D20)**; Sprints 7–13 **audited and approved as software (2026-12-22)**, not shown on a real eye |
| Current sprint / task | **Sprints 8 (part 2), 14 and 16: software done, gate PASS on the laptop and the Pi, merged into `main` (2026-12-23)**, reports `docs/reports/sprint-14.md` and `sprint-16.md`. **Sprint 8:** `docs/safety/ir-exposure.md` is a DRAFT; only the user and the supervisor approve it. **No infrared on any human eye before that.** The user's 3 W boards have no light data, so they have no safe distance. **Sprint 14:** `iriskey enrol` / `iriskey verify` work on drawn eyes (`docs/verify.md`, A36); the pupil detector is judged by right / wrong / missed (A37, `docs/reports/s14-t2.md`). Waiting for the user: S14-T1 (names of the video files with only the user's eye, ISSUE-081), S14-T3 (`data/public/`), S14-T4 (now S15-P3). **Sprint 16:** separate screen program `examples/consumer/iriskey_screen.py`, works on replayed frames. **Sprint 18 (silent alarm): approved by the user and built on 2026-12-25 (A41, `docs/reports/sprint-18.md`), drawn eyes only; gate PASS on the laptop and the Pi (commit c261884), merged into `main` on 2026-12-25.** Two ways, equally important to the user: the left eye, and looking right after a match (S18-T6). `verify_result.eye` hides which one it was; the door program (`iriskey_screen.py --alarm`) decides. Not built: S18-T5 (message to a trusted person; the user names person and way). Not measured: looks and mix-ups on real eyes. **Sprint 15, part 1 (S15-P1 to P7), merged into `main` on 2026-12-25:** infrared set-up with a **printed** eye, nobody in front (`docs/safety/ir-exposure.md`, 5.5), lamps at 50 cm or more. Software done on 2026-12-23 (synthetic evidence): S15-P2 page `docs/targets/eye-page.pdf`, S15-P5 pulses and 5 minutes a day (A38, `app/light.py`), S15-P6 `iriskey record-eye` (refused without the approval), `scripts/ir_position.py` for S15-P1 and P3. Waiting for the user: print the page, wire the boards, measure places and light; then the gate. **Part 2 with infrared starts only after the safety approval**; 3 to 4 seconds of light do not replace it (calculated there). **What is proven:** capture, encrypted recording, stills, preview, events (physical camera). **What is not:** liveness on a real eye (drawn eyes only); iris matching on another day, against other people, or with `iriskey verify` itself. A live MATCH is not possible yet: no liveness ranges, no tested match limit, flash LED not confirmed, infrared not approved. **Open and important:** a device that sees the flash and then plays a video of the eye would pass (ISSUE-087); run at most two heavy test processes at once on the Pi (ISSUE-080); GPIO keeps its level after a kill, so IR and LED need a time limit in hardware (ISSUE-059). Do not enable the service yet. Eye data in `~/iriskey-data/subjects/s001`: 4 sealed bursts of 2026-12-21 (never change or delete) 6 of 2026-12-24 (visible light; the pupil is believable in 8 % of the frames) and 8 of 2026-12-25 (**red part of the light of the room: pupil found; ten minutes later the same eye was accepted in 81 of 82 pictures, the other eye in 0 of 82**; one person, analysis script only, ISSUE-101; `docs/reports/p5-t5.md`, third and fourth session). The infrared lamp was never measured: no light seen on the wall; the user dropped that test on 2026-12-25. **Red light mode (A39, 2026-12-25):** profile `eye-red`, `config/red-light.yaml`, light meter `app/meter.py`, test tool `scripts/eye_match.py` (no liveness); the program enrolled and recognised the real eye on recordings, no wrong answer. Live on the camera: `enrol` saved the real eye; `eye_match.py` recognised it 4 times (2 times no answer), and refused the other eye once (2 times no answer: that eye is hard to aim, reason unknown). **Gate PASS on the laptop and the Pi (commit 24f4b60), merged into `main` on 2026-12-25** (`docs/reports/sprint-15-part1-gate-*.md`); on the way a lost stop order was found and fixed (ISSUE-105). S15-P1, P3, P4 (lamp places, light) and P7 are **not** done. **Sprint 15, part 2 in visible light is the current work; its first part is merged into `main` (2026-12-25)** (`docs/reports/sprint-15-part2.md`): S15-T3 and T4 done on the recordings of one night (replay): both eyes as two entries, 36 tries, no mix-up, with 2 stored codes no refusal; the other eye often gives no usable picture; bounds still wide (11 to 63 %). New quality rule `weak_pupil` (A40, ISSUE-107). **First other person (`s002`, agreed, 2026-12-25, `docs/reports/s17-first-person.md`): one eye, 0 of 64 pictures accepted, lowest distance 0.423; one person proves no rate. An earlier live answer stays unexplained (ISSUE-108).** **Live demo "who is it, and which eye?" (branch `feature/who-is-it`, 2026-12-25):** worked live with two people; both eyes of `s001` saved with their side, the eye of `s002` without (nobody noted which one). **Current work (branch `feature/alarm-sound`, on top of `feature/who-is-it`): a silent alarm that can be heard. It worked on the real eye on 2026-12-29** (`docs/reports/sprint-18.md`, last part): look up, look right and the left eye each raised the siren, the straight right eye did not; one try each, so **no rate is known**. Looking **up** is new (A42, asked for by the user); how a look is seen was rebuilt after 21 tries (`vision/gaze.py`, search mode `turned` in `modules/eye/detector.py`; ISSUE-115, 116), and **written anew after the review (ISSUE-120): this last version needs a few tries on the real eye**. `examples/consumer/alarm_receiver.py` is the receiver with the siren (ISSUE-112, 113); `scripts/alarm_live.py` tries it on the camera **without liveness** (ISSUE-114; no signed event). The camera stopped twice, probably its ribbon cable (ISSUE-117). No full gate yet, not merged. **Order set by the user (2026-12-28):** 1 silent alarm (**done as a test, 2026-12-29**), 2 liveness with the LED on GPIO 27, 3 full gate with everything together, 4 both eyes of `s002` with their side, 5 door relay as a separate part, 6 more people and the match limit, 7 service and 24 hours. Both own eyes on another day (S15-T1, T2) stay open. Open user decisions: ISSUE-035, ISSUE-038 |
| Code written | Package skeleton, pytest + ruff (incl. `S`), `iriskey.envcheck`; Pi venv with apt opencv/scipy (see `docs/setup-pi.md`); Claude Code hooks, agents, skills in `.claude/`; sprint gate `scripts/sprint_gate.py`; `core.Frame`, `camera.CameraSource` port (contract in `camera/source.py`), `camera.SyntheticSource`; `camera.Picamera2Source` + validated YAML profiles in `config/profiles/` (eye-120, wide-56, full-14); `camera.ownership.owned_camera` (lock, busy check, signal/atexit cleanup; the real camera starts only inside it); `core.bus.FrameBus`; `camera.replay_source` (FileReplaySource + ReplayWriter); `camera.capabilities` (EncoderCapable, StillCapable, A11), `camera.capture.CaptureManager` (single owner), `core.recording` (format + writer, `.partial`, data-root check), `core.background_file`, `sinks/` (DataDir, RawBurstRecorder, VideoRecorder MPEG-TS, StillWriter PGM, PreviewStream TCP/MPEG-TS), `core.events` (events v0, `docs/events.md`), `app/` (config, runner, supervisor, exit codes A14), `cli.py` (`python -m iriskey info/run/record/still/supervise/init-keys/cat/delete-subject`); `modules/eye` (pupil detector, tracker, quality), `vision/` (iris code, PLR, liveness), `app/biometrics.py` + `app/verify_flow.py` (replay only), `gpio/`, `safety/ir.py`, `stimulus/` (never used on real hardware); Sprint 14: `app/live.py`, `app/recognise.py`, `app/attempt.py`, `app/guide.py`, `app/tries.py`, `app/verify_files.py`, `modules/eye/iris_ring.py`; Sprint 15: `app/light.py` (the only door to infrared), `app/day_light.py`, `app/person.py`, `app/record_eye.py`, `bench/printed_eye.py`, `bench/ir_position.py`, `bench/two_eyes.py`; Sprint 18: `core/eyes.py` (hidden code, rule for two eyes), `vision/gaze.py`, `examples/consumer/iriskey_alarm.py` + `alarm_receiver.py` + `alarm_sound.py`, `scripts/alarm_live.py`; `bench/` (metrics, bounded TimingCollector, SystemSampler with clocks; A15) + `scripts/frame_timing.py` (P2-T1); `camera.controls` (measured control delays) + `scripts/control_latency.py` (P2-T2) |
| Last updated | 2026-12-29 |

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
| Sprint gate (S1–S9 + tests) | `scripts/sprint_gate.sh --sprint <n> [--markdown docs/reports/sprint-<n>-gate.md]` (laptop: run with `sh`; `--sprint 18` runs the extras of every sprint so far; S5, S5-swap, S6 and the camera extras only on the Pi; `PARTIAL` = passed, but some tests were skipped; laptop: `--jobs 6` runs test processes at the same time; allowed ports in `pyproject.toml` `[tool.iriskey.gate]`) |
| Camera check | `ssh <pi-user>@<pi-host> rpicam-hello --list-cameras` |
| Frame timing per mode (Pi, P2-T1) | `.venv/bin/python scripts/frame_timing.py --seconds 600 --target "printed eye"` (JSON line per mode; `--fps`, `--encode video`, numbers only) |
| Recorder acceptance (Pi, D16) | `.venv/bin/python scripts/recorder_acceptance.py --minutes 5 --burst-seconds 5` (prints JSON; deletes its recordings) |
| Run the platform (Pi) | `.venv/bin/python -m iriskey supervise -- run [--video] [--preview]` (events as JSON lines; config `config/iriskey.yaml` or `--config`) |
| Preview acceptance (Pi + laptop) | Pi: `scripts/preview_acceptance.py --host <pi-lan-address> --minutes 10`; laptop: `scripts/preview_check.py --host <pi-lan-address> --seconds 660 --min-seconds 595` |
| Enrol / verify an eye (Pi) | `.venv/bin/python -m iriskey enrol --subject s001 --eye right`, then `... verify --subject s001` (`docs/verify.md`; needs `events.key` and `eye.key`, the files in `config/verify` and the confirmed flash LED; **no infrared before the approval**) |
| Screen program (Sprint 16) | `python examples/consumer/iriskey_screen.py --key-file events.key -- <verify command with {attempt_id}>`; try it on drawn eyes: `python scripts/screen_demo.py --case right` (also `left`, `look`, `up`: silent alarm to a simulated receiver, Sprint 18) |
| Enrol an eye in room light, then compare (Pi, A39; **white LED lamp only, no halogen**) | `.venv/bin/python -m iriskey --config config/red-light.yaml enrol --subject s001 --eye right`, then `.venv/bin/python scripts/eye_match.py --config config/red-light.yaml --subject s001` (test tool: a photo would pass) |
| Live demo: who is it, and which eye? (Pi + laptop; no liveness, a photo would pass; names only in a private file on the laptop) | laptop: `python scripts/who_screen.py --names <private file> --speak -- ssh -L 8092:127.0.0.1:8092 <pi-user>@<pi-host> "cd <pi-project-path> && .venv/bin/python scripts/who_is_it.py --config config/red-light.yaml --subjects s001 s002 --live-token {token}"`; save an eye: `--save s002:left` instead of `--subjects ...` |
| Is a look seen, and never by mistake? | `python scripts/look_benchmark.py --count 24 --jobs 6` (whole visits of drawn persons; `--rule FILE` compares with an older `gaze.py`) |
| Alarm receiver with the siren (laptop or Pi, **in another room**) | `python examples/consumer/alarm_receiver.py --key-file <private folder>/alarm.key` (ENTER stops an alarm; `docs/verify.md`, "The sound") |
| Silent alarm on a real eye (Pi + laptop; no liveness, a photo would pass) | the `alarm_live.py` command in `docs/verify.md`, "Try the alarm on a real eye" |
| Two eyes as two entries, on sealed recordings (Pi, S15-T3/T4; numbers only) | `.venv/bin/python scripts/two_eyes.py --subject s001 --recordings burst-20261224T2313 burst-20261224T2324` |
| Guided infrared recording (Pi, Sprint 15) | `.venv/bin/python -m iriskey record-eye --subject s001 --eye right --day 1` (**refused until the safety approval**, `docs/verify.md`) |
| Lamp positions with the printed eye (Pi, in a terminal, nobody in front) | `.venv/bin/python scripts/ir_position.py switch`, then `... place --place left --camera-cm 12.5 --lamp-cm 50 --angle 25`, then `... table` |
| Highest light of ONE lamp, from its spot on a white wall (Pi, in a terminal, nobody in front; S15-P4 without a power meter) | `.venv/bin/python scripts/ir_wall.py --volts 3 --amps 0.5 --lamp-cm 100 --camera-cm 100` (exit 0 inside the limits, 4 too much light) |
| Pupil found in the right place? | `python scripts/pupil_benchmark.py --count 200 --jobs 6 --iris` (drawn hard scenes; right / wrong / missed) |
| Watch the preview | `ssh -L 8090:127.0.0.1:8090 <pi-user>@<pi-host>`; laptop: `python scripts/preview_proxy.py --connect 127.0.0.1:8090` then VLC `tcp://127.0.0.1:8091` (preview must be enabled; login with `~/.config/iriskey/preview.token` copied from the Pi, S7-T2) |
| Keys (S7) | `.venv/bin/python -m iriskey init-keys` (creates `~/.config/iriskey/data.key` + `preview.token`, never overwrites; **back up data.key off the Pi**); `python -m iriskey cat <sealed file> \| vlc -` to view a recording |
| Subject data (S7-T3) | record with `--subject s001` (pseudonym, never a name) → `~/iriskey-data/subjects/s001/`; delete: `.venv/bin/python -m iriskey delete-subject s001` (dry run) then `... --yes` (refused while the platform runs) |
