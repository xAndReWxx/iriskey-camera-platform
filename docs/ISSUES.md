# Issues log

Every problem or bug found while working goes here **when it is found**, before the fix.
When resolved, fill in root cause, fix and the regression test. Newest first.

**Status:** `open` · `investigating` · `fixed` · `workaround` · `wontfix`
**Severity:** `critical` · `high` · `medium` · `low`

## Template

```
### ISSUE-NNN — <short title>
- Date: YYYY-MM-DD · Sprint/Task: <S#/ID> · Severity: <> · Status: <>
- Symptom: what was observed (exact error text)
- Root cause: why it happened (or "unknown yet")
- Fix / workaround: what was changed (files, commands)
- Regression test: test name that now covers it (or "n/a: hardware/manual" + reason)
- Evidence: synthetic / replay / physical camera
```

---

### ISSUE-014 — P1-T1 architecture review: layering-check gap and an incomplete port contract
- Date: 2026-12-12 · Sprint/Task: S1/P1-T1 · Severity: high (1 high, 5 medium, 3 low) · Status: fixed
- Symptom: read-only `architecture-reviewer` agent found:
  1. (high) `tests/compat/test_layering.py` missed `from iriskey import modules` (the module `iriskey` has one part, so it was skipped).
  2. The layering self-test wrote a probe file into `src/iriskey/camera/` (unsafe with parallel or killed runs).
  3. The CameraSource contract did not define threads (stop() from another thread while read() blocks), so FrameBus (P1-T4) and Picamera2Source (P1-T2) could assume different behaviour.
  4. `__iter__` called `read()` with no timeout: a stalled camera hangs the iterator forever.
  5. A failed `start()` inside `with` never called `stop()` (camera could stay owned; one-owner rule).
  6. Restart was undefined (replay rewind would break the "strictly increasing" rule).
  7. (low) Frame immutability was by convention (`frame.pixels.setflags(write=True)` worked); no common source exception base; `info` before/after start undefined; `__enter__` lost the subclass type.
- Root cause: the port was designed from the synthetic source only, not from the needs of the next adapters.
- Fix / workaround: `camera/source.py`: `SourceError` base with `SourceNotStartedError`, `SourceStoppedError`, `SourceFailedError`; contract written for single-use sources, failed start, one reader thread, stop() from any thread; `__enter__` stops on a failed start and returns `Self`; iteration uses `default_timeout()` (5 periods, at least 1 s). `SyntheticSource`: single-use, interruptible wait via `threading.Event`. `Frame`: read-only view of a read-only base (cannot be made writeable); zero-copy handover of owned read-only arrays. Layering checker parses source strings, checks `module.name` for every `from X import name`.
- Regression test: `tests/compat/test_layering.py::test_checker_resolves_every_import_form`; `tests/unit/test_frame.py::test_pixels_cannot_be_made_writeable_again`, `::test_owned_read_only_array_is_used_without_copy`; `tests/unit/test_synthetic_source.py::test_exception_hierarchy`, `::test_source_is_single_use`, `::test_stop_from_another_thread_ends_a_blocked_read`, `::test_failed_start_in_context_manager_still_stops`, `::test_iteration_uses_a_bounded_timeout`, `::test_context_manager_returns_the_source_itself`.
- Evidence: synthetic.

### ISSUE-013 — Sprint 0 code review: gate and guard gaps (fail-open and bypasses)
- Date: 2026-12-12 · Sprint/Task: S0/gate · Severity: medium (6 medium, 6 low findings; no high/critical) · Status: fixed, except S2 apt coverage (open, user decision)
- Symptom: read-only `code-reviewer` agent at the Sprint 0 gate found:
  1. S6 ignored the `ss` exit code; failed or empty `ss` output → PASS.
  2. S5 was N/A on the Pi when the data dir was missing (typo or never created) → gate passed.
  3. S2 PASS text overstated coverage: `requirements.lock` holds only pip-installed packages; apt packages (numpy, OpenCV, SciPy, Picamera2, requests, PyYAML …) are not audited.
  4. Guard deny list missed `gdisk`/`sgdisk`/`cfdisk`, `mke2fs`/`mkdosfs`/`mkntfs`/`mkswap`, quoted `of="/dev/…"`, `blkdiscard`, `shred /dev/…`, `> /dev/sdX`, `tee /dev/…`.
  5. Guard had no Windows patterns (`Format-Volume`, `Clear-Disk`, `Initialize-Disk`, `diskpart`, `format X:`) although it checks the PowerShell tool.
  6. Low: `rm --recursive --force /*` and `rm -rf //` passed; guard allowed the call on unexpected input types (exception → exit 1 = non-blocking); S5 walk skipped unreadable subdirs and dir symlinks; S3 did not scan merge-commit diffs; only S5/keys redacted home paths; stale HDD docs.
- Root cause: deny patterns written from the plan's short list, not from the full family of tools; checks treated "probe produced nothing" as "nothing found".
- Fix / workaround: `.claude/hooks/guard.py` broader patterns + Windows patterns + fail-closed `main()` (any error → ask); `scripts/sprint_gate.py`: `evaluate_ports()` fails on `ss` error or zero listeners; S5 FAIL on the Pi when the dir is missing; `os.walk(onerror=…)` + dir-symlink check; `git log --diff-merges=first-parent`; `to_markdown` redacts home in every detail (case-insensitive on Windows); S2 text now says "pip-installed packages only". Docs: `LOCAL.example.md`, banner in `plan-detailed.md`.
- **Still open (3):** apt packages are not vulnerability-audited. Options: install `debsecan` (apt, needs approval) for an apt-side check, or accept the gap explicitly. Hook command still uses `python` from PATH (not pinned), accepted for now (works on laptop and Pi; documented in `CLAUDE.md`).
- Regression test: `tests/unit/test_claude_hooks.py` (new deny cases, safe cases, `test_guard_hook_asks_on_unexpected_input`); `tests/unit/test_sprint_gate.py` (`test_s6_*`, `test_missing_data_dir_fails_on_the_pi`, `test_loose_dir_and_dir_symlink_are_flagged`, `test_unreadable_subdir_is_reported_not_skipped`, `test_markdown_redacts_home_in_every_detail`); `tests/security/test_gate_planted.py::test_secret_added_only_in_merge_commit_fails_s3`.
- Evidence: synthetic (laptop) + physical (Pi gate run).

### ISSUE-012 — Secret scan (S3) silently skipped files and history (fail-open)
- Date: 2026-12-12 · Sprint/Task: S0/P0-T5 · Severity: high · Status: fixed
- Symptom: planted run on a throwaway branch: S3 reported the planted key in the working tree but **not** in `git log -p`, although the commit contained it.
- Root cause: two decode problems, both swallowed. (1) detect-secrets opens files with the locale encoding (cp1252 on the Windows laptop); a file with a character outside it (the 💻 emoji in `docs/PLAN.md`, now part of the history dump) is skipped without error. (2) the gate decoded `git log -p` strictly as text; invalid UTF-8 bytes (e.g. a binary-like blob) make the reader fail, stdout becomes `None`, and the history scan was skipped.
- Fix / workaround: `scripts/sprint_gate.py` reads all bytes itself, decodes UTF-8 with replacement, writes normalised copies to a temp dir and runs `python -X utf8 -m detect_secrets scan --all-files` there; `git log` output is captured as bytes. A history that cannot be read now FAILs instead of being skipped.
- Regression test: `tests/unit/test_sprint_gate.py::test_secret_next_to_non_ascii_text_is_found`, `tests/security/test_gate_planted.py::test_secret_in_history_with_invalid_utf8_fails_s3`.
- Evidence: synthetic (planted throwaway branch, laptop).

### ISSUE-011 — rpcbind listens on all interfaces on the Pi (port 111)
- Date: 2026-12-12 · Sprint/Task: S0/P0-T5 (security check S6) · Severity: medium · Status: fixed
- Symptom: `ss -tlnH` → `0.0.0.0:111` and `[::]:111` besides SSH (22). `rpcbind.service` and `rpcbind.socket` enabled; pulled in by `nfs-common` 1:2.8.3-1 (`nfs-common` service itself masked).
- Root cause: OS image default; IrisKey does not use NFS or RPC.
- Fix / workaround: decision D14. The user ran `sudo systemctl disable --now rpcbind.service rpcbind.socket` (2026-12-12). Verified: both units `disabled` + `inactive`; `ss -tlnH` shows only port 22; gate S6 PASS on the Pi. If `nfs-common` is ever needed, revisit D14.
- Regression test: `scripts/sprint_gate.py` S6 (only allow-listed listening ports).
- Evidence: physical (Pi).

### ISSUE-010 — Guard hook blocks shell commands that only mention a blocked word
- Date: 2026-12-12 · Sprint/Task: S0/P0-T3 · Severity: low · Status: workaround (by design)
- Symptom: a Bash heredoc writing `CLAUDE.md` text that mentions a disk-formatting command was denied: `Blocked by project hook: command formats a filesystem`.
- Root cause: `.claude/hooks/guard.py` matches patterns anywhere in the command string; it does not parse shell syntax. This is deliberate (fail safe; also catches commands inside `ssh '...'`).
- Fix / workaround: write or edit docs with the Edit/Write tools (the guard checks only their file path). Documented in `CLAUDE.md`.
- Regression test: `tests/unit/test_claude_hooks.py::test_destructive_commands_are_denied` (incl. the `ssh` case).
- Evidence: synthetic (live hook in this session).

### ISSUE-009 — Remote helper loop left running after a Pi test run
- Date: 2026-12-12 · Sprint/Task: S0/P0-T1 · Severity: low · Status: fixed
- Symptom: SSH command never returned after tests finished; a background `vcgencmd get_throttled` loop kept running on the Pi.
- Root cause: `sort | uniq -c < file` redirected the file into `uniq`, so `sort` waited on SSH stdin forever; the cleanup `pkill` lines after it never ran.
- Fix / workaround: killed the two processes by PID; removed the temp log. Use `sort file | uniq -c`, and prefer `timeout` for ad-hoc remote monitors.
- Regression test: n/a: one-off shell command, not project code.
- Evidence: physical (Pi shell).

### ISSUE-008 — Pi rebooted during `pip install` in P0-T1
- Date: 2026-12-12 · Sprint/Task: S0/P0-T1 · Severity: low · Status: fixed (not a fault)
- Symptom: SSH session running `pip install -e ".[dev]"` hung ~8 min; afterwards `uptime` showed the Pi up 2 min. venv existed but pytest/ruff were not installed.
- Root cause: manual reboot by the user (confirmed 2026-12-12), not a power or system fault. Notes from the investigation: no persistent journal (`journalctl -b -1`: "no persistent journal was found"); `vcgencmd get_throttled` = `0x0` after boot (counters reset at boot, so undervoltage not ruled out).
- Fix / workaround: re-ran the install. Lesson: tell the user before long remote operations so the Pi is not rebooted mid-run. If an unexplained reboot happens: check 5 V 3 A supply, watch `vcgencmd get_throttled` during load; enabling persistent journal is a system change (needs approval).
- Regression test: n/a: hardware/power.
- Evidence: physical.

### ISSUE-007 — Laptop Python (3.11.9) differs from Pi Python (3.13.5)
- Date: 2026-12-12 · Sprint/Task: S0/P0-T1 · Severity: medium · Status: workaround
- Symptom: `python --version` on the laptop → `Python 3.11.9` (only interpreter per `py -0`); Pi → `Python 3.13.5`. Pi also has no `pytest` in system Python.
- Root cause: different interpreters installed on each machine.
- Fix / workaround: user decision D13: support `requires-python = ">=3.11"`, run tests on both machines; no 3.12+-only syntax or stdlib APIs. `pytest` on the Pi comes from the project venv (no `apt`).
- Regression test: planned smoke test asserting the supported Python version range (P0-T1).
- Evidence: n/a (tooling).

### ISSUE-006 — libcamera has no sensor-delay data for `imx708_noir`
- Date: 2026-12-12 · Sprint/Task: S3/P2-T2 · Severity: medium · Status: open
- Symptom: `WARN CameraSensor … 'imx708_noir': No sensor delays found in static properties. Assuming unverified defaults.` (also `No static properties available for 'imx708_noir'`).
- Root cause: libcamera 0.8.0+rpt20261104 sensor-properties database has no entry for the NoIR variant name.
- Fix / workaround: planned. Measure the real control latency in P2-T2; always read applied values from per-frame metadata, never assume when a control takes effect.
- Regression test: `tests/hw/test_control_latency.py` (to be written in P2-T2).
- Evidence: physical camera (log output).

### ISSUE-005 — 1 TB HDD not connected
- Date: 2026-12-12 · Sprint/Task: S0/P0-T4 · Severity: medium · Status: wontfix
- Symptom: HDD absent from `lsblk` and `lsusb`.
- Root cause: not plugged in (user action).
- Fix / workaround: user cannot connect an HDD, ever (D15). P0-T4 cancelled; data on the SD card in `~/iriskey-data`. Raw 120 fps recording (~160 MB/s) exceeds SD write speed; recording limits are decided in P1-T6.
- Regression test: n/a: hardware; P0-T4 reboot test covers mount behaviour.
- Evidence: physical.

### ISSUE-004 — Pi unreachable on network after reboot
- Date: 2026-12-12 · Sprint/Task: discovery · Severity: low · Status: fixed (transient)
- Symptom: `ssh: Could not resolve hostname <pi-host>`; no Raspberry Pi MAC in the laptop ARP table for ~2.5 min.
- Root cause: unknown; Pi came back after the user checked it. Likely slow boot / Wi-Fi association.
- Fix / workaround: wait and retry; if it repeats, check ACT/PWR LEDs and power supply (5 V 3 A).
- Regression test: n/a: network/hardware.
- Evidence: physical.

### ISSUE-003 — Camera not detected ("No cameras available!")
- Date: 2026-12-12 · Sprint/Task: discovery · Severity: high · Status: fixed
- Symptom: `rpicam-hello --list-cameras` → `No cameras available!`; Picamera2 → `No camera number 0 found`; no `imx708` lines in kernel log.
- Root cause: CSI cable/connection issue; and after reseating, the Pi had not been rebooted. CSI cameras are probed only at boot.
- Fix / workaround: power off, reseat ribbon (Pi 4: contacts toward HDMI), boot. Verified: `imx708 10-001a: camera module ID 0x0381`.
- Regression test: n/a: hardware. Startup check in `camera/ownership.py` will report "no camera detected — reseat with power off and reboot".
- Evidence: physical camera.

### ISSUE-002 — Arabic text from the IrisKey PDF extracts reversed
- Date: 2026-12-12 · Sprint/Task: discovery (tooling) · Severity: low · Status: workaround
- Symptom: `pdftotext` output has Arabic in visual (reversed) order; `-layout` drops Arabic glyphs.
- Root cause: PDF stores Arabic in visual order.
- Fix / workaround: `pdftotext -enc UTF-8 -raw`, then reverse each Arabic line and re-reverse Latin/digit runs (script used during discovery, not kept in repo). Tables still lose structure; read numbers carefully.
- Regression test: n/a: one-off tooling.
- Evidence: n/a.

### ISSUE-001 — Camera busy because an old `rpicam-vid` holds the camera
- Date: before 2026-12-12 (reported by user) · Sprint/Task: S1/P1-T3 · Severity: medium · Status: open (design fix planned)
- Symptom: camera-busy error when starting a new capture while an earlier `rpicam-vid -t 0 … tcp://0.0.0.0:8888?listen=1` was still running.
- Root cause: libcamera gives a camera to one process only; the old stream process was never stopped.
- Fix / workaround: now: `pgrep -af 'rpicam|libcamera'` then `kill -INT <pid>`. Design: one owner process with ownership check (P1-T3) and the preview stream served from that same process (P1-T7).
- Regression test: `tests/hw/test_ownership.py` (to be written in P1-T3).
- Evidence: physical (user report + shell history).
