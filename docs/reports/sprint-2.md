# Sprint 2 gate report — Recording, stream, CLI

- Date: 2026-12-14
- Branch / commit: `sprint2/p1-t8` @ `3abd988` (code; this report and status docs are committed after it) (stack: `sprint1/p1-t5` → `sprint2/p1-t6` → `sprint2/p1-t7` → `sprint2/p1-t8`; nothing merged into `main`)
- Gate command: `scripts/sprint_gate.sh --sprint 2`
- **Result: PASS** on laptop and Pi. No open Critical/High finding. No biometric data outside `data/` / `~/iriskey-data`.
- **Approved by the user 2026-12-15.** Decisions **A13** (preview stream) and **A14** (exit codes and restart policy) stay provisional until the user approves them separately.

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P1-T6 | Recorder (H.264 + raw Y bursts) + stills | done, **approved** 2026-12-14 (`p1-t6.md`) | physical camera: 5 min, 0 recorder drops |
| P1-T7 | Preview stream from the same process | done (`p1-t7.md`) | physical camera: **10 min recording + preview over the LAN together**, viewer 601.8 s, 7909 frames, 0 lost packets, video 600.7 s without error |
| P1-T8 | CLI, watchdog, supervised restart (A12) | done (`p1-t8.md`) | physical camera: simulated camera loss → `camera_error` → exit 3 → supervisor restart → camera reopened → exit 0 |

## Gate results

### Laptop (Windows 11, Python 3.13.17) — evidence: synthetic

| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 100 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | PASS | 3 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 65 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 29 runtime files: no log, print or stdout output; events only via core.events.EventWriter (scalar fields only, tested); envcheck and cli exempt |
| X2-preview-off | PASS | preview stream off by default (code and shipped config) |
| X2-preview-bind | PASS | preview binds only the configured address; wildcard/mapped/names refused; LAN needs allow_lan |
| X2-disk-full | PASS | disk full while recording: clean stop, exit 4, no restart loop |
| X2-data-path | PASS | recordings only inside the data root; ../ in config refused |
| X2-preview-port | N/A | live preview port check: Pi only |
| X1-kill | PASS | 29 runtime files never signal or kill a process (ownership only reports) |
| Tests | PASS | 604 passed, 39 skipped |

### Raspberry Pi 4 (Trixie, Python 3.13.5, picamera2 0.3.39) — evidence: physical camera

| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 100 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | PASS | ~/iriskey-data: dirs 0700, files 0600 |
| S6 | PASS | only allowed TCP ports listening: [22] (preview off by default) |
| S7 | PASS | 3 profiles + config/iriskey.yaml valid; malformed, hostile and traversal input rejected |
| S8 | PASS | 65 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | PASS | 29 runtime files: no log, print or stdout output; events scalar-only |
| X2-preview-off | PASS | preview stream off by default (code and shipped config) |
| X2-preview-bind | PASS | bind address rules (unit tests) |
| X2-disk-full | PASS | disk full while recording: clean stop, exit 4, no restart loop |
| X2-data-path | PASS | recordings only inside the data root; ../ in config refused |
| X2-preview-port | PASS | **live**: `run --preview` with the shipped config listened only on 127.0.0.1:8090 (`ss -tlnH`); process exit 0 |
| X1-kill | PASS | 29 runtime files never signal or kill a process |
| Tests | PASS | **644 passed** (includes all hw tests on the physical camera) |

## Sprint 2 gate extras (docs/PLAN.md)

| Extra | How it is covered |
|---|---|
| Stream off by default | `PreviewSettings.enabled=False`, shipped `config/iriskey.yaml` has `enabled: false`; S6 on the Pi shows only port 22 |
| Bound to the configured interface | wildcard, IPv4-mapped, names, multicast refused; loopback default, LAN only with `allow_lan: true`; live `ss` check on the Pi |
| Disk full → clean stop | video stops with `disk_space`, file closed, `storage_error`/exit 4, the supervisor does not restart exit 4 (A14) |
| Stream exposure documented | unauthenticated; loopback + SSH tunnel by default; never with a human eye before S7-T2 (A13, `p1-t7.md`) |
| Recording paths inside the data dir | `DataDir` names and root checks; `data_dir` without `..` |
| Ownership stops only its own processes | X1-kill; the supervisor never signals its child (parent watch instead) |

## Code reviews (read-only agents)

| Review | Critical | High | Medium | Low | Outcome |
|---|---|---|---|---|---|
| P1-T7 code-reviewer | 0 | 0 | 3 | 10 | ISSUE-027, fixed |
| P1-T7 architecture-reviewer | 0 | 0 | 4 | 6 | ISSUE-027, fixed (2 deferred with reasons) |
| P1-T8 code-reviewer | 0 | 0 | 4 | 10 | ISSUE-029, fixed |
| P1-T8 architecture-reviewer | 0 | 0 | 10 | 14 | ISSUE-029, fixed (deferred items named) |
| ISSUE-029 re-review | 0 | 0 | 1 | 12 | ISSUE-030, fixed |

Open findings: **no Critical/High.** Deferred lows/mediums with owner tasks: shared
`EncoderSession` helper (after P2-T1, ISSUE-026), `frames_dropped` event (P4-T3), config
and profiles path for an installed system (P10-T3), "camera not installed" exit code and
systemd SIGKILL policy (P10-T1), session parts for the ModuleRunner (P4-T2), `modules/`
layer rule (P4-T1).

## Issues in this sprint
ISSUE-023 … ISSUE-031 (P1-T6: 023–025; P1-T7: 026, 027, 031; P1-T8: 028–030). Open: **ISSUE-026**
(the preview encoder costs a few fps; decide in P2-T1 with ISSUE-015); **ISSUE-031** (the Pi's
host name is in pushed history of `sprint2/p1-t7`; fixed in the tree, removing it from history
needs your decision).

## Notes
- No `sudo`, `apt`, boot or system change on the Pi. No force-push, no history rewrite, nothing merged into `main`.
- Recordings made by tests and acceptance runs were written to temporary folders under `~/iriskey-data` and deleted. The preview acceptance stream was parsed in memory on the laptop, never stored.
- The preview acceptance used an in-memory MPEG-TS checker instead of VLC so no camera image was shown or stored on the laptop. A quick visual check in VLC by the user is optional.

## Open items for the user
- Sprint 2 approved 2026-12-15. Still open: approve decisions **A13** and **A14**.
- ISSUE-031: keep the Pi's host name in the branch history, or rewrite and force-push the stack.
- ISSUE-015 / ISSUE-026: decide after P2-T1 (frame rate; preview encoder cost).
- Sprint 0 leftovers: apt audit (ISSUE-013), SSH password login, the old laptop's key, D12.
