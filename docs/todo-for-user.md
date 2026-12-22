# To do for the user

Steps that need you (hardware, your eye, IR, `sudo`/`apt`, installs, approvals or a
decision). One short item each, with the exact command. Claude adds items; tick them
off or delete them when done.

## First: from the full audit (branch `audit/refactor`, 2026-12-22)

- [ ] Read [`docs/reports/full-audit.md`](reports/full-audit.md), then review the branch
  `audit/refactor`. It contains all sprint branches plus the fixes, so you can review and merge
  **this one** instead of the seven stacked branches.
- [ ] **Swap (ISSUE-075, important):** stop eye pictures in memory from reaching the SD card.
  On the Pi (these three lines need `sudo`):
  ```
  sudo mkdir -p /etc/rpi/swap.conf.d
  printf '[Main]\nMechanism=zram\n' | sudo tee /etc/rpi/swap.conf.d/90-iriskey-zram.conf
  sudo reboot
  ```
  Then check: `cat /sys/block/zram0/backing_dev` must print `none`, and `ls /var/swap` must say
  that the file does not exist. The gate line `S5-swap` fails until this is done. Until then keep
  eye sessions inside the first 2.5 hours after a boot. Deleted data can stay readable on an SD
  card for a while; if that matters, write a new card later. After this restart also run
  `vcgencmd get_rsts` once and note the value (it helps with ISSUE-080).
- [ ] **Power of the Pi (ISSUE-080):** it restarted by itself on 2026-12-22 at about 08:07, under test
  load. Nobody had unplugged it, and the supply is the official one. Do these two lines **before**
  the restart of the swap step: they keep the system log over a restart (at most 100 MB), so the
  next case can be explained:
  ```
  sudo mkdir -p /etc/systemd/journald.conf.d
  printf '[Journal]\nStorage=persistent\nSystemMaxUse=100M\n' | sudo tee /etc/systemd/journald.conf.d/90-iriskey-persistent.conf
  ```
  Also check that the supply is plugged directly into the wall (no USB hub, no loose power strip)
  and that the USB-C plug sits tight. Add a heat sink or a fan before any 24-hour run (83 °C under
  full test load).
- [ ] Approve or change the new decisions A32 (1 % limit for searches), A33 (exit codes) and A34
  (same eye before and after the flash), and read the recommendations for A20–A31 in
  `docs/DECISIONS.md`.
- [ ] Decide what the project should be able to claim. It sets how many people must be recorded,
  each on at least two days: false match ≤ 1 % needs **25** people, ≤ 0.7 % needs **30**, ≤ 0.1 %
  needs **78**. Searching 30 people without a name first needs about **135**. Recommendation: 30
  people and one-to-one checks only.
- [ ] Decide the camera distance: at 12.5 cm the iris is about 82 px in radius (calculated), at the
  lower edge of the ISO range. 11 cm is safer, but the sharp depth is only a few millimetres:
  plan a chin rest.

## Sprint 7 follow-ups (branch `sprint7/p6-followups`)

- [ ] Review and approve Sprint 7 and the follow-ups (decisions A20, A21 are provisional).
- [ ] Optional, low value (visible light cannot show this pupil reliably, ISSUE-053): re-record
  your eye with auto exposure (IR boards unplugged): see
  "Re-test plan" in `docs/reports/p5-t5.md`. Command on the Pi desktop:
  `~/iriskey-camera-platform/scripts/eye_session.sh s001`
- [ ] Back up `~/.config/iriskey/data.key` off the Pi (without it the recordings cannot be read).
- [ ] Decide: keep or delete the eye data (`.venv/bin/python -m iriskey delete-subject s001`, then `--yes`).

## Sprint 8 (branch `sprint8/p6-ir`): IR gate — nothing here switches IR on

- [ ] Review and approve Sprint 8 (A22 pins/roles, A23 provisional IR limits).
- [ ] P6-T1: choose the 850 nm LED (datasheet with radiant intensity or flux) and fill in
  `docs/safety/ir-exposure.md` with your supervisor; check every formula against ICNIRP
  2013 and IEC 62471 (the template was written from memory and says so).
- [ ] P6-T2: choose an IR driver **with a hardware time limit** (AC-coupled enable or a
  retriggerable one-shot): on this Pi a GPIO pin stays high after `kill -9`
  (ISSUE-059). Do not use the sensor-controlled 3 W boards (ISSUE-036).
- [ ] Decide (needs `sudo` and a boot config change, so only you): add
  `pinctrl_bcm2835.persist_gpio_outputs=n` to `/boot/firmware/cmdline.txt` (one line,
  space-separated) and reboot; check with
  `cat /sys/module/pinctrl_bcm2835/parameters/persist_gpio_outputs` (expect `N`).
  Optional; the hardware time limit is still required.
- [ ] Safety check with a **visible LED + resistor on BCM 17** (never an IR LED, no eye in
  front), once the driver exists: off at boot; on/off under the program; off after the
  program ends; **off within the hardware time limit after `kill -9` during a pulse**.
  The test script is written with the driver (it needs the approved document flow).
- [ ] P6-T4: adapt `docs/ethics/consent-template.md` to the university form and submit it.

## Sprint 9 (branch `sprint9/p7`): iris recognition core (synthetic only)

- [ ] Review and approve Sprint 9 (A24 iris code format).
- [ ] P7-T2 decision: install open-iris on the laptop in a separate venv and run
  `scripts/open_iris_eval.py` (commands in `docs/reports/p7-t2.md`), or reject it.
- [ ] After the IR gate: record NIR images of your own eye (consent), annotate pupil and
  iris circles on ~20 frames (P7-T1 acceptance), and run the printed-iris and screen
  tests (gate extra X9-print-screen).

## Sprint 10 (branch `sprint10/p7-eval`): templates and evaluation (synthetic only)

- [ ] Review and approve Sprint 10 (A26 templates/threshold, A27 verify boundary).
- [ ] P7-T7 operating threshold: after the IR gate and ethics approval, record NIR
  images of enough people (A2: up to 30) with several takes each, then run the
  evaluation on them (the script's real-data input is added with that data). Until
  then no threshold exists and `verify` cannot be used for a decision.

## Sprint 11 (branch `sprint11/p8`): PLR liveness (synthetic only)

- [ ] Review and approve Sprint 11 (A28).
- [ ] Wire the visible stimulus LED (+ resistor) to BCM 27, diffuse, beside the camera,
  never shining straight into the eye; then P2-T5 LED-to-frame delay with a non-human
  target (script written with the wiring).
- [ ] PLR recordings for calibration: protocol in `docs/reports/p8-t3-plan.md` (your own
  eye first, manual exposure, consent; others only after ethics approval).

## Sprint 12 (branch `sprint12/p9`): integration (synthetic replay)

- [ ] Review and approve Sprint 12 (A29 signed events and PLR attempt sequence).
- [ ] On the Pi, create the events key: `.venv/bin/python -m iriskey init-keys` (creates
  only missing keys; then events are signed). Copy `~/.config/iriskey/events.key` to a
  consumer over SSH only if you run one; never commit it.
- [ ] After IR, LED and PLR calibration: hardware abuse tests (printed iris, phone screen,
  covered camera, wrong person) with the verify flow.

## Sprint 13 (branch `sprint13/p10`): service, install, threat model (written, not installed)

- [ ] Review and approve Sprint 13 (A30) and the threat model `docs/security/threat-model.md`.
- [ ] **Do not enable the service yet:** today it would only hold the camera (ISSUE-065). When the
  live path exists: `docs/install-offline.md`, then `systemd-analyze security iriskey.service`
  (write the score into the report) and the 24-hour soak (P10-T2) on a non-human target.
- [ ] SSH password login is **on** on the Pi (gate line `X0-ssh`). You log in with a key,
  so it can be switched off. Keep one open SSH session while you change it, and test a second
  login before you close it:
  ```
  printf 'PasswordAuthentication no\n' | sudo tee /etc/ssh/sshd_config.d/10-iriskey.conf
  sudo systemctl reload ssh
  ```
- [ ] Never reuse the code of a deleted subject (threat model T13).
