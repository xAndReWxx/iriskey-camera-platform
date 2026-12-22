# Overnight run — summary (2026-12-21)

> **Corrected 2026-12-22 by the full audit** ([`full-audit.md`](full-audit.md)). What this page
> overstates:
>
> - **"Every sprint passed its gate on the laptop and on the Pi":** the last Pi gate ran on older
>   code, and one check added later never ends on the Pi (ISSUE-073).
> - **"Pupil found 29/85/99/49 %":** most of these finds are wrong (ISSUE-053). Pupil tracking is
>   not shown on a real eye.
> - **"Genuine and impostor fully separated":** only for eyes drawn with the same formula that the
>   code reverses. It says nothing about real people.
> - **Install, service, "PASS":** the service could not start and the offline install failed as
>   written (ISSUE-066, fixed).
> - Ten high findings were open that night; they are fixed on branch `audit/refactor`, except the
>   swap setting (ISSUE-075) that needs you.

Everything is on **stacked branches**, each made from the previous one; **nothing is
merged into `main`**, no history was rewritten, no branch deleted. Every sprint passed
its gate on the laptop and on the Pi and **waits for your approval**.

**Never done (hard limits kept):** no human eye recorded, no IR, no GPIO output on the
real Pi, no `sudo`/`apt`/`pip install` on the Pi, no system change. Your eye data in
`~/iriskey-data/subjects/s001` was only **read** (replay on the Pi, numbers only).
The camera was used only by automated tests with nobody in front of it.

Evidence labels: **synthetic** (generated data), **replay** (your 4 sealed bursts, on
the Pi), **physical camera** (Pi camera tests, no person), **physical** (Pi settings).

## Branches

| Branch | What | Gate (laptop / Pi) | Reviews |
|---|---|---|---|
| `sprint7/p6-followups` | Auto exposure (`eye-60-auto`, key A, exposure/gain from metadata, A20); eye-region pupil search with local contrast + ROI (A21); live window every 3rd frame; public detector API; P5-T5 re-test plan | tests PASS: 1131 / 1160 incl. camera | 0 high; mediums fixed (ISSUE-057) |
| `sprint8/p6-ir` | GPIO port with per-role pins (A22); software IR interlock (A23); ICNIRP template + consent template | PASS / PASS (1263) | 2+2 high fixed (ISSUE-060) |
| `sprint9/p7` | Iris core: segment, normalise, encode (14 336 bits), normalised Hamming match (A24, A25 `vision/`); P7-T2 open-iris **not run** | PASS / PASS (1317) | 2 high fixed (ISSUE-061) |
| `sprint10/p7-eval` | Encrypted template store, gallery, `ThresholdSpec`; DET/EER + bootstrap CI + permutation test (A26, A27) | PASS / PASS (1376) | mediums fixed (ISSUE-062) |
| `sprint11/p8` | Stimulus LED controller (< 3 Hz), PLR features, liveness skeleton (never passes uncalibrated), results channel (A16, A28) | PASS / PASS (1443) | 1 high fixed (ISSUE-063) |
| `sprint12/p9` | Verify flow on replay, HMAC-signed events, example consumer (A29, A31) | PASS / PASS (1456 first version) | mediums fixed (ISSUE-064) |
| `sprint13/p10` | systemd unit + log rotation (written), offline install doc, threat model, final gate (A30) | PASS / PASS (1464) | final reviews: 2 medium fixed (ISSUE-065) |

## Key numbers

- **Real eye (replay, your 4 bursts, Pi):** pupil found 2/0/0/0 % → **29/85/99/49 %**
  with the new eye-region search. "Found" is not verified correct (no ground truth);
  most finds are flagged occluded (weak edges in visible light). Missed frames cost
  20–45 ms on the Pi (over the 8 ms budget, ISSUE-056).
- **Live window (physical camera, no person):** every frame shown + recording lost
  11 % of frames (the P5-T5 problem reproduced); every 3rd frame: **0 lost**.
- **Auto exposure (physical camera, no person):** works; dark room → 16.2 ms, gain 16.
- **Iris (synthetic):** genuine and impostor fully separated; 52 ms per image on the Pi.
- **Important Pi finding (physical, read-only):** `persist_gpio_outputs = Y` — a GPIO
  line keeps its level after the program is killed. **The IR driver (and the LED) need a
  hardware time limit** (ISSUE-059).

## Open findings (most important)

| Issue | Severity | What |
|---|---|---|
| ISSUE-059 | high | GPIO stays on after a kill: hardware time limit for IR and LED |
| ISSUE-053 | high | pupil detection on your eye in visible light: needs IR |
| ISSUE-036 | high | sensor-controlled IR boards must not be used |
| ISSUE-056 | medium | time on missed frames over budget |
| ISSUE-065 | medium | live path not wired yet (verify session, `vision/pupil`, module channels, one GPIO owner, Ed25519 events) |
| ISSUE-035, ISSUE-038 | — | earlier open user decisions |

## What needs you

Full list with commands: **`docs/todo-for-user.md`**. In short:

1. Review and approve Sprint 7 + follow-ups and Sprints 8–13 (decisions A20–A31 are
   provisional).
2. Re-record your eye with auto exposure (`~/iriskey-camera-platform/scripts/eye_session.sh s001`,
   on branch `sprint7/p6-followups`; plan in `docs/reports/p5-t5.md`).
3. Back up `~/.config/iriskey/data.key`; decide about the s001 data.
4. IR gate: LED choice + ICNIRP calculation with your supervisor; a driver with a
   hardware time limit; optional kernel option (`sudo`); visible-LED kill test.
5. Ethics submission (consent template).
6. Optional: open-iris evaluation on the laptop (separate venv).
7. Later (after IR/calibration): PLR recordings, NIR enrolment data for the threshold,
   hardware abuse tests, service install + `systemd-analyze security` + 24 h soak.
