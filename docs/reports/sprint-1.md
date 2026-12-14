# Sprint 1 gate report — Camera core

- Date: 2026-12-14
- Branch / commit: `sprint1/p1-t5` @ `8bf49ee` (code; this report and status docs are committed after it) (stack: P1-T1 → P1-T2 → P1-T3 → P1-T4 → P1-T5; nothing merged into `main`)
- Gate command: `scripts/sprint_gate.sh --sprint 1`
- **Result: PASS** on laptop and Pi. No open Critical/High finding. No biometric data outside `data/` / `~/iriskey-data`.
- **Waiting for user approval.** Decisions A6–A12 are *proposed* (the user delegated Sprint 1 choices on 2026-12-14) and need confirmation.

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P1-T1 | `Frame`, `CameraSource` port, `SyntheticSource` | done, approved earlier | synthetic |
| P1-T2 | `Picamera2Source` + YAML profiles | done, approved earlier | physical camera |
| P1-T3 | Camera ownership + cleanup | done: **10 open/read/kill cycles, never busy** | physical camera + synthetic |
| P1-T4 | `FrameBus` (bounded `latest`/`fifo`, counters) | done: **5000 frames, consumer 100× slower, producer worst case < 0.2 ms** | synthetic |
| P1-T5 | `FileReplaySource` (raw Y + JSONL, no pickle) | done: **record → replay identical** (synthetic and 120 real camera frames) | synthetic + physical camera |

### P1-T3 acceptance (physical camera, Pi 4, `imx708_noir`, non-human target)

`tests/hw/test_camera_ownership.py`, final gate run:

| Check | Result |
|---|---|
| Second IrisKey owner | `CameraBusyError` naming the holder PID in 7 ms |
| `rpicam-hello` running | named in the error by the process check in 62 ms; libcamera EBUSY mapped to `CameraBusyError` in 357 ms |
| Same process after a libcamera EBUSY (ISSUE-019) | 10 frames + close in 0.74 s |
| 10 cycles (SIGINT/SIGTERM/SIGKILL ×3, SIGINT) | all 10 ready in 0.80–0.85 s; exit 0.41–0.61 s (SIGINT rc 130, SIGTERM rc 143), 0.03 s (SIGKILL rc −9); never busy |

## Gate results

### Laptop (Windows 11, Python 3.13.17) — evidence: synthetic

| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 64 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 3 profiles valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 35 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 12 runtime files: no log or print output (nothing can leak yet; envcheck CLI exempt) |
| X1-config | PASS | config path traversal: covered by S7 (3 profiles valid; malformed, hostile and traversal input rejected) |
| X1-kill | PASS | 12 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 386 passed, 23 skipped in 39.60s |

### Raspberry Pi 4 (Trixie, Python 3.13.5, picamera2 0.3.39) — evidence: physical camera

| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 63 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | PASS | ~/iriskey-data: dirs 0700, files 0600 (owner check from Sprint 13) |
| S6 | PASS | only allowed TCP ports listening: [22] |
| S7 | PASS | 3 profiles valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 35 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 12 runtime files: no log or print output (nothing can leak yet; envcheck CLI exempt) |
| X1-config | PASS | config path traversal: covered by S7 (3 profiles valid; malformed, hostile and traversal input rejected) |
| X1-kill | PASS | 12 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 410 passed, 6 warnings in 145.52s (0:02:25) |

Pi state: `throttled=0x0` before and after, 51.6 → 55.5 °C. After the run: no camera or test process left; `~/iriskey-data` empty (the hw replay test deletes its recording).

Other hardware results in the same run (`tests/hw`, 12 passed):

- `eye-120: 2310 frames in 29.8 s, measured 77.37 fps (applied 120.13), drops 35.51 % (1275 gaps > 1.5 periods); ExposureTime [3996] (want 4000), AnalogueGain [2.0] (want 2.0), LensPosition [8.0] (want 8.0)`
- `wide-56: 1111 frames in 29.7 s, measured 37.33 fps (applied 56.03), drops 33.31 % (556 gaps > 1.5 periods); ExposureTime [7989] (want 8000), AnalogueGain [2.0] (want 2.0), LensPosition [8.0] (want 8.0)`
- `full-14: 416 frames in 29.6 s, measured 14.00 fps (applied 14.00), drops 0.00 % (0 gaps > 1.5 periods); ExposureTime [19980] (want 20000), AnalogueGain [2.0] (want 2.0), LensPosition [8.0] (want 8.0)`
- `120 frames recorded and replayed identically (159.3 MB, 19 metadata keys per frame)`

The frame rates are the open ISSUE-015 (decision after P2-T1).

### Sprint 1 extras

| Extra | Result |
|---|---|
| Config path traversal rejected | PASS (S7: malformed, hostile and `../` profile input rejected) |
| Ownership code only stops its own processes | PASS (new automated check X1-kill: no `os.kill`/`send_signal`/`terminate`/`kill`/`pkill` in runtime code; `owned_camera` only names other camera programs) |
| S9 (no images/templates/names in logs) | PASS (new automated check: runtime code has no log or print output yet; `envcheck` CLI exempt) |

## Reviews (read-only agents)

| Review | Critical | High | Medium | Low | Logged | Status |
|---|---|---|---|---|---|---|
| P1-T3 `code-reviewer` | 0 | 0 | 3 | 4 | ISSUE-020 | fixed |
| P1-T3 `architecture-reviewer` | 0 | 0 | 5 | 5 | ISSUE-020 | fixed / decisions A6–A10 |
| Gate `code-reviewer` (whole sprint) | 0 | 0 | 2 | 6 | ISSUE-021 | fixed |
| Gate `architecture-reviewer` (whole sprint) | 0 | **1** | 7 | 3 | ISSUE-021 | fixed: high resolved by decision **A11** (port capabilities for encoder/stills/controls); 5 items deferred to named tasks |
| Re-review of the fixes | 0 | 0 | 2 | 5 | ISSUE-022 | fixed (1 low deferred to P1-T8) |
| Final check of the last fixes | 0 | 0 | 0 | 3 | ISSUE-022 | fixed |

## Problems found during Sprint 1 (this session)

| Issue | Severity | Status |
|---|---|---|
| ISSUE-017 `kill -INT` ignored by a background `rpicam-*` | low | fixed (use `kill -TERM`) |
| ISSUE-018 Lock test failed on Windows (venv launcher PID) | low | fixed |
| ISSUE-019 `Picamera2.stop()` hung; a libcamera "busy" left the process unable to get frames | **high** | fixed; root cause read in Picamera2 0.3.39; hw regression test |
| ISSUE-020 P1-T3 review findings | medium | fixed |
| ISSUE-021 Sprint 1 gate review findings | high (design) | fixed / deferred items named |
| ISSUE-022 Re-review findings | medium | fixed |
| ISSUE-001 Camera busy from an old `rpicam-vid` | medium | fixed by P1-T3 (preview stream from the owner process: P1-T7) |
| ISSUE-003 "No camera detected" message promised | — | built (`no camera detected: power off, reseat …`) |
| ISSUE-015 120 fps mode delivers ~78 fps | high (for G1) | **open**: P2-T1 measures; Sprint 1 numbers recorded (2–7 % below P1-T2, not investigated) |

## Environment changes this session

- New laptop: Python 3.13.17 installed (winget), new `.venv`, old copied venv deleted; laptop SSH key created and added to the Pi by the user.
- Repo git author set for this repository only (same as earlier commits).
- Pi project copy is now a git checkout on `sprint1/p1-t5` (was `039b81e`, same content as the WIP commit).
- No `sudo`, `apt`, boot or system change on the Pi.

## Deferred items (owner task named)

- Recorder: writer refuses paths outside the data root; crash-safe partial recordings; recording format moved out of `camera/` → **P1-T6**.
- Rate-limited `frames_dropped` event (fifo drops only) and service logging of a close failure replaced by SIGTERM → **P1-T8**.
- Config directory passed explicitly (not `parents[3]`) → **P1-T8**.
- Lock for two different users (service user) → **P10-T1** (A6).

## Open items for the user

1. **Approve Sprint 1** (or ask for changes).
2. **Confirm decisions A6–A12** in `docs/DECISIONS.md`: lock path, signal policy, process restart on camera failure, Picamera2 0.3.39 pin, capture-thread rule, port capabilities, supervised restart (P1-T8 acceptance wording changed to match).
3. Still open from Sprint 0: apt packages not vulnerability-audited (ISSUE-013), SSH password login enabled on the Pi, D12 team/branch rules, old laptop SSH key still in the Pi's `authorized_keys`.
4. Branches: `sprint1/p1-t3`, `sprint1/p1-t4`, `sprint1/p1-t5` are pushed (stacked, no PRs opened yet). `backup/p1-t3-wip-20261212` is local only and can be deleted after approval.
5. ISSUE-015 (frame rate) decision after P2-T1.
