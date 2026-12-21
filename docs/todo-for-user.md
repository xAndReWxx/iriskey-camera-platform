# To do for the user

Steps that need you (hardware, your eye, IR, `sudo`/`apt`, installs, approvals or a
decision). One short item each, with the exact command. Claude adds items; tick them
off or delete them when done.

## Sprint 7 follow-ups (branch `sprint7/p6-followups`)

- [ ] Review and approve Sprint 7 and the follow-ups (decisions A20, A21 are provisional).
- [ ] Re-record your eye with auto exposure (visible light, IR boards unplugged): see
  "Re-test plan" in `docs/reports/p5-t5.md`. Command on the Pi desktop:
  `~/iriskey-camera-platform/scripts/eye_session.sh s001`
- [ ] Back up `~/.config/iriskey/data.key` off the Pi (without it the recordings cannot be read).
- [ ] Decide: keep or delete the eye data (`.venv/bin/python -m iriskey delete-subject s001`, then `--yes`).
