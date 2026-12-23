# To do for the user

Steps that need you (hardware, your eye, IR, `sudo`/`apt`, installs, approvals or a
decision). One short item each, with the exact command. Claude adds items; tick them
off or delete them when done.

## Now: Sprints 8, 14 and 16 (2026-12-23)

- [ ] **Unplug both infrared boards from the 5 V pin** (shut the Pi down first). They switch on by
  themselves in the dark, and together they can take more power than the Pi can give. No infrared on
  any eye, yours too, before the safety document is approved.
- [ ] Were the boards connected on 2026-12-22 at about 08:07, when the Pi restarted (ISSUE-080)?
- [ ] **Old infrared videos (ISSUE-081):** name the files in `~/iriskey-data/ir-test` that show
  **only your eye**. Decide with your supervisor about the videos of other people (recommended:
  delete them). Until then nobody opens them.
- [ ] **Infrared light (S8):** the user wants to use the 3 W boards (2026-12-23). The shop gives no light data, so
  they must be measured (850 nm power meter). Other way: two LEDs with a full datasheet
  (`docs/safety/ir-exposure.md`, case B).
- [ ] **Hardware time limit (S8):** build the one-shot timer from `docs/safety/ir-exposure.md` and test it
  with a **visible** LED.
- [ ] Read `docs/safety/ir-exposure.md` with your supervisor. Only you two approve it.
- [ ] **Flash LED:** confirm the wiring (visible LED + resistor on GPIO 27). Then set
  `stimulus.wiring_confirmed: true` in `config/iriskey.yaml`. Until then `verify` says `no_stimulus`.
- [ ] Copy `~/.config/iriskey/events.key` from the Pi to the computer with the screen program (over SSH,
  keep it private, never commit it).
- [ ] **Silent alarm (S18):** read `docs/which-eye-proposal.md` and answer its 4 questions. The last one is about
  looking right after the match (new, 2026-12-23): may every attempt take about 3 seconds longer for it?
- [ ] Optional: put public infrared iris pictures in `data/public/` (S14-T3).
- [ ] **Known hole (ISSUE-087):** a device that sees the flash and then plays a video of your eye would
  pass. Idea for Sprint 15: an 850 nm filter on the lens, because screens give almost no infrared
  light. Not tested. Decide with your supervisor whether the project should test it.

### Sprint 15, part 1: infrared set-up with a printed eye (can start now, no human eye)

- [ ] One **3.3 V** supply for each infrared board (at least 2 A, with a switch in the cable), not 5 V (ISSUE-098).
  Best: a lab supply, 3.3 V, current limit 1 A. No wire to the Pi.
- [ ] Cover the light sensor of each board with black tape.
- [ ] Print `docs/targets/eye-page.pdf` with a **laser** printer on matt paper, at **100 %** ("actual size").
  Then measure the check line with a ruler: it must be 100 mm long.
- [ ] Two small stands, so that the lamps can stand 50 cm or more from the print, left and right of the camera.
- [ ] Ask the physics or optics lab for a power meter for 850 nm (30 minutes are enough).
- [ ] Rules while the light is on: `docs/safety/ir-exposure.md`, section 5.5.
- [ ] Then on the Pi, in a terminal, with nobody in front (the program says each step; it only looks, you
  work the switch):
  `.venv/bin/python scripts/ir_position.py switch` and for each place
  `.venv/bin/python scripts/ir_position.py place --place left --camera-cm 12.5 --lamp-cm 50 --angle 25`

## First: from the full audit (branch `audit/refactor`, 2026-12-22)

- [x] Audit result accepted and `audit/refactor` merged into `main` (2026-12-22).
- [x] **Swap (ISSUE-075):** done on 2026-12-22 and checked. Memory can no longer reach the SD
  card. Old data may still be on the card; if that matters, write a new card later. A newly
  installed Pi needs the same setting:
  ```
  sudo mkdir -p /etc/rpi/swap.conf.d
  printf '[Main]\nMechanism=zram\n' | sudo tee /etc/rpi/swap.conf.d/90-iriskey-zram.conf
  sudo reboot
  ```
- [ ] **Power of the Pi (ISSUE-080):** it restarted by itself on 2026-12-22 at about 08:07, under
  test load, most likely because of a short loss of power. The system log is kept over a restart
  now (done). Still to do: check that the supply is plugged directly into the wall (no USB hub,
  no loose power strip) and that the USB-C plug sits tight. Add a heat sink or a fan before any
  24-hour run (83 °C under full test load).
- [x] A15 to A20, A22 and A24 to A34 approved (2026-12-22); A21 and A23 stay open, see `docs/DECISIONS.md`.
- [ ] Decide what the project should be able to claim. It sets how many people must be recorded,
  each on at least two days: false match ≤ 1 % needs **25** people, ≤ 0.7 % needs **30**, ≤ 0.1 %
  needs **78**. Searching 30 people without a name first needs about **135**. Recommendation: 30
  people and one-to-one checks only.
- [ ] Decide the camera distance: at 12.5 cm the iris is about 82 px in radius (calculated), at the
  lower edge of the ISO range. 11 cm is safer, but the sharp depth is only a few millimetres:
  plan a chin rest.

## Sprint 7 follow-ups (branch `sprint7/p6-followups`)

- [x] Sprint 7 and the follow-ups approved (2026-12-22). A21 (pupil detector settings) stays open
  until there are infrared pictures.
- [ ] Optional, low value (visible light cannot show this pupil reliably, ISSUE-053): re-record
  your eye with auto exposure (IR boards unplugged): see
  "Re-test plan" in `docs/reports/p5-t5.md`. Command on the Pi desktop:
  `~/iriskey-camera-platform/scripts/eye_session.sh s001`
- [ ] Back up `~/.config/iriskey/data.key` off the Pi (without it the recordings cannot be read).
- [ ] Decide: keep or delete the eye data (`.venv/bin/python -m iriskey delete-subject s001`, then `--yes`).

## Sprint 8 (branch `sprint8/p6-ir`): IR gate — nothing here switches IR on

- [x] Sprint 8 approved (2026-12-22). A23 (infrared limits) stays open until the calculation is
  approved.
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

- [x] Sprint 9 approved (2026-12-22) (A24 iris code format).
- [ ] P7-T2 decision: install open-iris on the laptop in a separate venv and run
  `scripts/open_iris_eval.py` (commands in `docs/reports/p7-t2.md`), or reject it.
- [ ] After the IR gate: record NIR images of your own eye (consent), annotate pupil and
  iris circles on ~20 frames (P7-T1 acceptance), and run the printed-iris and screen
  tests (gate extra X9-print-screen).

## Sprint 10 (branch `sprint10/p7-eval`): templates and evaluation (synthetic only)

- [x] Sprint 10 approved (2026-12-22) (A26 templates/threshold, A27 verify boundary).
- [ ] P7-T7 operating threshold: after the IR gate and ethics approval, record NIR
  images of enough people (A2: up to 30) with several takes each, then run the
  evaluation on them (the script's real-data input is added with that data). Until
  then no threshold exists and `verify` cannot be used for a decision.

## Sprint 11 (branch `sprint11/p8`): PLR liveness (synthetic only)

- [x] Sprint 11 approved (2026-12-22) (A28).
- [ ] Wire the visible stimulus LED (+ resistor) to BCM 27, diffuse, beside the camera,
  never shining straight into the eye; then P2-T5 LED-to-frame delay with a non-human
  target (script written with the wiring).
- [ ] PLR recordings for calibration: protocol in `docs/reports/p8-t3-plan.md` (your own
  eye first, manual exposure, consent; others only after ethics approval).

## Sprint 12 (branch `sprint12/p9`): integration (synthetic replay)

- [x] Sprint 12 approved (2026-12-22) (A29 signed events and PLR attempt sequence).
- [ ] On the Pi, create the events key: `.venv/bin/python -m iriskey init-keys` (creates
  only missing keys; then events are signed). Copy `~/.config/iriskey/events.key` to a
  consumer over SSH only if you run one; never commit it.
- [ ] After IR, LED and PLR calibration: hardware abuse tests (printed iris, phone screen,
  covered camera, wrong person) with the verify flow.

## Sprint 13 (branch `sprint13/p10`): service, install, threat model (written, not installed)

- [x] Sprint 13 approved (2026-12-22; A30) and the threat model `docs/security/threat-model.md`.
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
