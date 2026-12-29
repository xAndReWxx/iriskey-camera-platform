# P8-T3 — PLR liveness: calibration plan and report template

> **Not an ISO/IEC 30107-3 evaluation.** This is a research prototype's exploratory
> presentation-attack check with a handful of people and attack types. It gives no
> APCER/BPCER claim that could be compared with certified systems.

Status: **plan only**. The rules (`src/iriskey/vision/liveness.py`) refuse to pass until
a `Calibration` built from our own data exists (`not_calibrated`).

## 1. What is needed first (user)

- P2-T5 (LED-to-frame delay, moved to Sprint 11 by D19): measure with a visible LED on
  BCM 27 and a **non-human target** (the LED in view): 200 flashes, delay from the GPIO
  write (`flash()` returns its monotonic time) to the first lit frame
  (`SensorTimestamp`, same clock). Script: `scripts/led_check.py` (2026-12-29; 40 flashes in one run,
  the program allows 50). Wiring: `docs/flash-led.md`.
- Visible stimulus LED wired to BCM 27 through a resistor, **not aimed into the eye
  directly** (diffuse, a few cm beside the camera), under room light. Flash 200 ms,
  at least 5 s between flashes (the code allows ≥ 0.4 s; the protocol is slower so the
  pupil recovers).
- Manual exposure for PLR recordings (A20: AE would react to the flash).
- Consent (Sprint 8 template), the user's own eye first; other people only after the
  ethics approval (P6-T4).

**Since 2026-12-29: without infrared.** In the red part of the room light the pupil is found well (A39), so the first
measurement is made there with `scripts/plr_try.py`: the code of `iriskey verify`, one flash per attempt, numbers only, no
picture is saved. It replaces the recordings of section 2 for the first ranges.

## 2. Recording protocol (per attempt)

1. 2 s baseline (no flash), 0.2 s flash, 4 s after the flash; raw burst of ~6.5 s at
   eye-60 (D16 allows 5 s bursts: use two bursts or raise the burst limit after a
   decision).
2. 10 attempts per person per session, 2 sessions on different days.
3. Attack attempts (no person): a printed iris photo, a phone/tablet screen showing an
   eye video, a doll/glass eye; 10 attempts each.

## 3. Calibration from data

For each attempt: `vision.plr.features` → BPD, CA, CA/BPD, LAT, CV, t63, coverage.
Report per feature: n, median, 5th/95th percentile for live attempts and for each
attack type. Ranges for `Calibration` (proposal, to decide with numbers):

- `ca_bpd_min`: below the 1st percentile of live attempts, above the 99th of attacks;
- `lat_min_s`/`lat_max_s`: live 1st–99th percentile, widened by the frame period;
- `cv_min_mm_s`: as `ca_bpd_min`.

## 4. Report template (`docs/reports/p8-t3.md`, to be written with data)

| Group | n attempts | n people | CA/BPD p5/p50/p95 | LAT p5/p50/p95 (s) | CV p50 (mm/s) | coverage p50 |
|---|---|---|---|---|---|---|
| live | | | | | | |
| print | | | | | | |
| screen | | | | | | |
| glass eye | | | | | | |

Decision counts with the chosen calibration: live attempts passed / rejected (with
reasons), attacks passed / rejected. State n next to every rate; no rate below 3/n.
Label: **exploratory, not ISO/IEC 30107-3.**
