# Overnight autonomous prompt (Sprint 7 follow-ups, then Sprints 8–13 code)

Paste everything below the line into a new Claude Code session opened in the project folder.

---

Always speak English. Use clear, simple English.

Read `AGENTS.md` first, then `docs/PLAN.md`, `docs/DECISIONS.md`, `docs/ISSUES.md` (newest
entries first: ISSUE-050 to ISSUE-054), `docs/reports/sprint-7.md` and `docs/reports/p5-t5.md`.
Look up task details in `docs/reference/plan-detailed.md`.

## Situation

- Sprint 7 (security + first real eye) is done on branch `sprint7/p6`; its gate passed on the
  laptop and the Pi; it waits for my approval. Branches are stacked
  (`sprint3/...` → … → `sprint6/p5` → `sprint7/p6`); nothing is merged into `main`.
- I am asleep. **Work on your own the whole night. Do not stop to wait for my approval, and do
  not end your turn to ask me questions.** When something needs my decision, pick the safest
  reasonable option, record it in `docs/DECISIONS.md` as a provisional `A#` assumption
  ("needs user review"), and continue. I will review and approve everything when I wake up.
- Goal: write as much of the remaining code as possible: first the Sprint 7 follow-ups,
  then Sprints 8, 9, 10, 11, 12 and 13, in order. Code and tests come first; hardware steps
  that need me are written as scripts and instructions for me, not run.

## Hard limits (never break these, even to keep moving)

1. Never merge into `main`, never force-push, never rewrite history, never delete branches.
   Each sprint gets a new branch made from the previous one: `sprint8/p6-ir`,
   `sprint9/p7`, `sprint10/p7-eval`, `sprint11/p8`, `sprint12/p9`, `sprint13/p10`. Commit
   after every task; push the branch.
2. Never run `sudo`, `apt`, `pip install` on the Pi, systemd changes, boot/firmware changes or
   disk commands. Write such steps into a doc or script for me (`docs/todo-for-user.md`).
3. Never record a human eye, never switch on IR light or any GPIO output on the real Pi.
   The camera may be used only for automated hardware tests with no person in front of it
   (`pytest -m hw`). Never delete or change `~/iriskey-data/subjects/s001` (my eye data).
4. Never commit or print biometric data, images, keys or tokens. Never commit hostnames,
   user names or local paths (they live in `LOCAL.md`). Analysis of my recordings runs on the
   Pi and only numbers come back.
5. Follow every rule in `AGENTS.md`: tests first; label every result **synthetic / replay /
   physical camera**; log every problem in `docs/ISSUES.md` (root cause, fix, regression
   test); keep "Current status" in `AGENTS.md` up to date after every task; only one camera
   owner (`owned_camera()`); camera stops with SIGINT/SIGTERM, never SIGKILL (ISSUE-048).
6. Runtime code in `src/` kills no process and prints nothing (gate checks X1 and S9).
   Keep the layering: `camera/` never imports `modules/`; `core/` never imports `sinks/`,
   `app/` or `modules/`; nothing in `src/` imports `bench/` or `scripts/`.

## How to work (each task)

Tests first → smallest change → `.venv/Scripts/ruff check .` and
`.venv/Scripts/python -m pytest` on the laptop → run the relevant tests on the Pi
(SSH details in `LOCAL.md`; `git pull --ff-only` there, then
`.venv/bin/ruff check . && .venv/bin/python -m pytest`) → commit with evidence in the
message → push → update `AGENTS.md` status → next task. Use synthetic data for every new
algorithm. Run long Pi commands in the background.

## At the end of every sprint

1. Full gate on the laptop and the Pi: `sh scripts/sprint_gate.sh --sprint <n>`
   (Pi: in the Pi checkout), plus the sprint's gate extras from `docs/PLAN.md`.
2. The read-only `code-reviewer` and `architecture-reviewer` agents on the sprint's changes;
   fix every Medium or higher finding at once; log the rest in `docs/ISSUES.md`.
3. Write `docs/reports/sprint-<n>.md` (same format as `sprint-7.md`): tasks, evidence type,
   gate table, open findings, **what still needs me** (hardware, approvals, decisions).
4. Mark the sprint "done, waiting for user approval" in `AGENTS.md` and **continue with the
   next sprint without waiting**.

## Work list, in order

### A. Sprint 7 follow-ups (branch `sprint7/p6-followups` from `sprint7/p6`)

1. **Auto exposure for the eye tools.** My good live view (`~/iriskey-menu.sh`, option 1) is
   `rpicam-hello --width 1536 --height 864 --framerate 60 --autofocus-mode manual
   --lens-position 7.74`: auto exposure, auto gain, lens 7.74. Add an auto-exposure option:
   allow `AeEnable` (and optionally `AwbEnable`) through `camera.controls` / profiles (check
   the exact value types Picamera2 0.3.39 accepts on the Pi with a hw test, no person in
   view), add a profile `eye-60-auto` (AE on, `LensPosition` 7.74), and a key `A` in
   `scripts/eye_capture.py` that toggles AE and shows the exposure/gain the camera chose (from
   frame metadata). Record per burst the exposure and gain from the metadata. Prepare the
   session for me; do not record.
2. **Detector on real eyes (ISSUE-053).** Replace "darkest spot of the whole frame" with an
   eye-region search: a local-contrast candidate (dark blob vs a brighter ring, e.g. a
   difference of box filters at pupil scale) and an optional configured ROI; make
   `MIN_CONTRAST` relative to the local surround. Keep every Sprint 6 synthetic test green;
   add synthetic cases with dark shadows/hair at the frame edge (the real failure). Then
   replay my 4 sealed bursts on the Pi with `scripts/eye_analysis.py` and
   `scripts/eye_diagnose.py` and report before/after numbers (replay; numbers only).
3. Live window: show every 3rd frame (or smaller) so capture stays at 60 fps while
   recording; measure on the Pi with no person in view (frame gaps from `SensorTimestamp`).
4. Open low items from ISSUE-052/054 that are quick (e.g. public diagnostic stage API in
   `PupilDetector` for `eye_diagnose.py`, `min_contrast` as a constructor parameter, a test for
   `diagnose()`).
5. Update `docs/reports/p5-t5.md` with a "re-test plan" section for me (exact commands).

### B. Sprint 8 — IR gate (code only; branch `sprint8/p6-ir`)

No IR light is switched on. Write: the software IR interlock (`P6`: max on-time, max duty
cycle, forced off on crash/kill/exit, IR **never** enabled by config alone: needs an explicit
run-time arm + a hardware-ready flag), a GPIO port with a pin allow-list and a fake GPIO
backend for tests, tests for every interlock rule (synthetic). Write
`docs/safety/ir-exposure.md` as a template for the ICNIRP calculation (formulas, 10× margin,
fields for the datasheet values I must supply) and `docs/ethics/consent-template.md`. Gate
extras from PLAN.md. Everything needing hardware or approval goes in the sprint report.

### C. Sprint 9 — iris recognition core (branch `sprint9/p7`)

P7-T1 `IrisSegmenter` (integro-differential operator or Hough for the iris/pupil circles,
eyelid and glint mask), P7-T3 rubber-sheet normalisation, P7-T4 1-D Log-Gabor encoding with
mask, P7-T5 masked fractional Hamming distance with rotation search. All with synthetic
irises (extend `tests/fixtures/synth_eye.py` with a textured, seeded iris pattern and ground
truth). Properties to test: HD(x, x) = 0, symmetry, rotation invariance, determinism, bit
counts documented. P7-T2 (open-iris evaluation): write the evaluation script and record
"not run" if the package is missing; do not install anything on the Pi. Malformed/adversarial
image tests (gate extra).

### D. Sprint 10 — enrollment and evaluation (branch `sprint10/p7-eval`)

P7-T6 encrypted template store (authenticated encryption, reuse `core.sealed`, templates bound
to subject; forged/moved template rejected; deletion through `delete-subject`). P7-T7 DET/EER
with subject-level bootstrap CI and a permutation test (synthetic genuine/impostor scores).
Events never carry the gallery score list; enrollment requires passing quality.

### E. Sprint 11 — PLR liveness (branch `sprint11/p8`)

P8-T1 stimulus controller for the visible indicator LED as a port driven by `app/` (A16), hard
limit < 3 Hz and on-time limits in code (not overridable by config), LED off on crash; fake
backend for tests. P8-T2 PLR curve and features (CA, latency, CV, CA/BPD, t63) with a
synthetic PLR generator and tolerances. P8-T3: the rules skeleton and the report template
labelled "not ISO/IEC 30107-3"; calibration needs real data (write the plan for me).

### F. Sprint 12 — integration (branch `sprint12/p9`)

P9-T1 verify flow on replay (capture → quality → liveness → segment → encode → match →
events), P9-T2 example external consumer (imports nothing from core), HMAC-signed events,
the consumer rejects duplicate/stale events. No door/lock logic (D5). P9-T3 only if needed.

### G. Sprint 13 — hardening (branch `sprint13/p10`)

Write (do not install) the systemd unit with the A14 restart mapping and sandboxing options,
log rotation config, offline install docs from a wheelhouse, `docs/security/threat-model.md`,
and a full-codebase review with both agents. Installing is for me.

## When you are blocked

If a task needs hardware, my eye, IR, `sudo`, an install or a real decision: write what is
needed in `docs/todo-for-user.md` (one short item each, with the exact command), add a
provisional decision if a default is needed, and **move on to the next task**. If the Pi
cannot be reached, keep working on the laptop and note which Pi checks are still to run.

## Last thing before you stop

Update `AGENTS.md` "Current status" and write `docs/reports/overnight-summary.md`: for
every branch, what was done, tests/gate results with evidence labels, open findings, and the
list from `docs/todo-for-user.md`. Keep it short and clear.
