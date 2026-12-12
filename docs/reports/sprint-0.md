# Sprint 0 gate report — Setup

- Date: 2026-12-12
- Branch / commit: `sprint0/no-hdd` (stack: P0-T1 → P0-T2 → P0-T3 → P0-T5 → no-HDD)
- Gate command: `scripts/sprint_gate.sh --sprint 0`
- **Result: PASS** on laptop and Pi. No open Critical/High finding. No biometric data outside `data/`.
- **Approved by the user on 2026-12-12.** Sprint 1 may start.

## Tasks

| ID | Task | Status | Evidence |
|---|---|---|---|
| P0-T1 | Repo, `pyproject.toml` (ruff + S, pytest), skeleton | done (PR #1) | synthetic (laptop) + physical (Pi) |
| P0-T2 | Pi venv (`--system-site-packages`), apt OpenCV/SciPy, pip-audit, detect-secrets | done (PR #2) | physical (Pi) |
| P0-T3 | Claude Code hooks, agents, skills | done | synthetic (live hook in session) |
| P0-T4 | Mount HDD | **cancelled** (D15: no HDD; data in `~/iriskey-data` on SD) | — |
| P0-T5 | `scripts/sprint_gate.sh` | done | synthetic (planted repo) + physical (Pi) |

## Gate results

### Laptop (Windows 11, Python 3.11.9) — evidence: synthetic

| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 37 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | N/A | data directory permissions: Pi only |
| S6 | N/A | listening ports: Pi only |
| S7 | N/A | no config loader yet (Picamera2 profiles in Sprint 1, P1-T2) |
| S8 | PASS | 13 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | N/A | no runtime logging yet (from Sprint 1) |
| X0-ssh | N/A | Pi only |
| X0-keys | N/A | Pi only |
| Tests | PASS | 120 passed, 7 skipped (hw / POSIX-only) |

### Raspberry Pi 4 (Trixie, Python 3.13.5) — evidence: physical

| Check | Status | Detail |
|---|---|---|
| S1 | PASS | ruff check (incl. S rules) and format check clean |
| S2 | PASS | pip-audit: no known vulnerabilities in pip-installed packages (requirements.lock); apt packages not covered (ISSUE-013) |
| S3 | PASS | detect-secrets: 37 files + git history clean |
| S4 | PASS | no biometric files tracked; data/ ignored |
| S5 | PASS | ~/iriskey-data: dirs 0700, files 0600 (owner check from Sprint 13) |
| S6 | PASS | only allowed TCP ports listening: [22] |
| S7 | N/A | no config loader yet (Picamera2 profiles in Sprint 1, P1-T2) |
| S8 | PASS | 13 Python files: no pickle/eval/exec/shell=True/yaml.load |
| S9 | N/A | no runtime logging yet (from Sprint 1) |
| X0-ssh | INFO | password login ENABLED (server offers: publickey,password); change needs approval |
| X0-keys | PASS | no private key files in the user's home directory |
| Tests | PASS | 127 passed |

Pi state during the run: `throttled=0x0`, 40.4 °C.

### Planted violations (P0-T5 acceptance) — evidence: synthetic

On a throwaway local branch (never pushed, deleted afterwards): a fake AWS key in a
committed file and a force-added `data/x.npy`. Result: **S3 FAIL** (working tree **and**
history) and **S4 FAIL** (`data/x.npy`), gate exit 1. Automated equivalents in
`tests/security/test_gate_planted.py` (temp git repo): secret in tree, secret only in
history, secret with invalid UTF-8 in history, secret only in a merge commit, `.npy`
force-added, `data/` not ignored.

### Sprint 0 extras

| Extra | Result |
|---|---|
| SSH password login status | **Recorded: enabled** (server offers publickey,password). Disabling needs user approval. |
| No stray private keys in the Pi user's home | PASS |
| `.claude/settings.json` blocks destructive commands | PASS: live deny observed in session; 62 hook tests |

## Code review (read-only `code-reviewer` agent)

0 Critical, 0 High, 6 Medium, 6 Low. All logged as **ISSUE-013**.

| Severity | Finding | Status |
|---|---|---|
| Medium | S6 passed when `ss` failed or printed nothing | fixed, tested |
| Medium | S5 N/A (not FAIL) on the Pi when the data dir is missing | fixed, tested |
| Medium | S2 does not audit apt packages, PASS text overstated it | text fixed; **coverage gap open (user decision)** |
| Medium | Guard missed gdisk/sgdisk/cfdisk | fixed, tested |
| Medium | Guard missed other formatting/raw-write tools and quoted `of=` | fixed, tested |
| Medium | Guard had no Windows (PowerShell) disk patterns | fixed, tested |
| Low | `rm --recursive --force /*`, `rm -rf //` passed | fixed, tested |
| Low | Guard allowed the call when its own code raised | fixed (fail closed → ask), tested |
| Low | S5 skipped unreadable subdirs and dir symlinks | fixed, tested (Pi) |
| Low | S3 skipped merge-commit diffs | fixed, tested |
| Low | Home paths could reach the report via non-S5 details | fixed, tested |
| Low | Stale HDD docs, stale status line | fixed |

## Problems found during Sprint 0

| Issue | Severity | Status |
|---|---|---|
| ISSUE-005 HDD not connected | medium | wontfix (D15) |
| ISSUE-007 Laptop Python 3.11 vs Pi 3.13 | medium | workaround (D13: support `>=3.11`) |
| ISSUE-008 Pi rebooted during pip install | low | fixed (manual reboot) |
| ISSUE-009 Remote helper loop left running | low | fixed |
| ISSUE-010 Guard blocks commands that only mention a word | low | by design |
| ISSUE-011 rpcbind listening on port 111 | medium | fixed (D14) |
| ISSUE-012 Secret scan failed open | **high** | fixed, regression tests |
| ISSUE-013 Code-review findings | medium | fixed except apt audit gap |

## Open items for the user

1. **Apt packages are not vulnerability-audited** (ISSUE-013). Option A: install
   `debsecan` with apt (needs approval) and add it to S2. Option B: accept the gap.
2. **SSH password login is enabled.** Recommend disabling (key login already works);
   needs approval and a change to the SSH server config.
3. Open PRs #1, #2 and pushed branches for P0-T3, P0-T5, no-HDD (stacked): merge order
   #1 → #2 → P0-T3 → P0-T5 → no-HDD.
4. D12 still open: AI agent use by teammates, required PR approvals; branch protection
   revisit now that the gate exists.
