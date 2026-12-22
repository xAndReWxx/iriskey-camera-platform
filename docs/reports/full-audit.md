# Full project audit

- Date: 2026-12-22 · Branch: `audit/refactor`, made from `sprint13/p10` at `33c297d`
- Written **before** any fix. Line numbers are those of `33c297d`. What was fixed later is in
  `docs/ISSUES.md` (ISSUE-066 and up) and in the last section of this file.
- Evidence labels: **synthetic** (generated data), **replay** (the 4 sealed recordings of the
  user's eye, read on the Pi, numbers only), **physical camera** (Pi camera, nobody in front),
  **physical** (Pi settings), **reading** (code read, not run).
- No eye was recorded, no IR and no GPIO output was used, nothing on the Pi was installed.

## 1. Short answer

**Is the idea sound? Yes, with conditions.** Close-range tracking and iris recognition fit this
camera on paper, but only with near-infrared light, a fixed head position and real data from
people. None of those exist yet. Today the project proves that the *software* runs; it does not
prove that it recognises or protects anybody.

| Question | Answer |
|---|---|
| Can the camera deliver? | Yes at 60 fps: 60.06 fps, 0 % drops (physical camera). Not at 120 fps |
| Pupil tracking in visible light? | Not reliable on the one real eye we have (section 3, F-13) |
| Iris recognition? | Works on synthetic eyes only. No real image, no threshold |
| Light-reflex liveness? | Works on synthetic curves only. It cannot stop every attack (F-14) |
| Can it be installed as written? | **No** (F-01, F-02) |
| Can it run live, camera to signed event? | **No**, not wired (section 6) |
| Does the structure scale? | Yes. No new abstraction is needed (section 7) |

## 2. Baseline on unchanged code (`33c297d`)

| Where | Result | Evidence |
|---|---|---|
| Laptop, `sprint_gate.py --sprint 13` | **GATE PASS**, 1415 passed, 48 skipped, 6 min 55 s | synthetic |
| Pi, tests without camera | 1438 passed, 4 failed; the 4 pass when started normally (below) | synthetic |
| Pi, camera tests (`-m hw`) | 22 passed in 4 min 11 s; no camera process left behind | physical camera |
| Pi, `sprint_gate.py --sprint 13 --skip-tests` | **did not finish**: hung for 25 min on the stray-key check (F-10). After it was unblocked by hand: PASS, SSH password login ENABLED (info) | physical |

Correction: 4 tests first failed on the Pi (all about Ctrl+C). Cause: the audit started them as
background shell jobs, where Linux ignores that signal (known, ISSUE-017). Run normally, they
pass (12 passed). They are not product bugs. One of them leaks its child process when it fails
(F-33).

This was the first time the last Sprint 13 fixes (`cb6e2d9`) ran on the Pi. The Pi checkout was
still at `e9c2db2`, so the "PASS on the Pi" in `sprint-13.md` was for older code. The gate
checks added in `cb6e2d9` had never run there, and one of them cannot finish.

## 3. Findings, most serious first

No finding is Critical, because the dangerous parts (IR, LED, verify flow) are not connected to
anything yet. High means: must be fixed before the part is used.

### High

**F-01 — The service can never start.** `deploy/systemd/iriskey.service:27`
- Why: it runs `iriskey run --config <file>`, but `--config` is only accepted *before* `run`
  (`src/iriskey/cli.py:89`).
- Fails: exit 2 at every start, and exit 2 is on the "do not restart" list.
- Proof: run on the laptop and the Pi: `unrecognized arguments: --config`, exit 2 (synthetic).
- The gate line X13-service said PASS because no test reads `ExecStart`.
- Fix: correct the order; a test that parses the unit's command with the real parser.

**F-02 — The offline install fails.** `docs/install-offline.md:28`
- Why: `pip install --no-index --no-deps -e .` needs `setuptools` in an isolated build, and it
  is not in the wheelhouse.
- Proof: run in a scratch copy: `No matching distribution found for setuptools>=69` (synthetic).
- Fix: `--no-build-isolation` (the Pi has setuptools 78 from apt).

**F-03 — Unencrypted eye data can reach the SD card through swap.** ISSUE-050 says it cannot.
- Why: ISSUE-050 looked at `/proc/swaps`, saw zram and concluded "never the card". On this Pi
  zram has a **write-back file**: `/sys/block/zram0/backing_dev` = `/dev/loop0` = `/var/swap`,
  on the card. A timer writes idle memory pages there 3 h after boot, then every 24 h.
- The service setting `MemorySwapMax=0` does not help: the kernel starts with
  `cgroup_disable=memory`, so it is ignored.
- Proof: physical, read-only. In this boot 0 blocks were written. Earlier boots are unknown.
- Fix: only the user can (needs `sudo`): `Mechanism=zram`. The gate must check it.

**F-04 — If the program that reads the events hangs, the camera is never released.**
`src/iriskey/core/events.py:286`, `src/iriskey/app/runner.py:302`
- Why: events are written to stdout directly, also during cleanup, before the camera closes. A
  full pipe blocks that write forever.
- Proof: a 5 s session with a stalled reader was still running after 35 s (synthetic). Only
  SIGKILL is left, which can block the camera driver until a reboot (ISSUE-048).
- Fix: bounded event writes.

**F-05 — A print of the enrolled eye followed by another live person matches.**
`src/iriskey/app/verify_flow.py:96-122`
- Why: the iris picture is taken before the flash and the light reflex is measured after it.
  Nothing checks that both came from the same eye, and time gaps are not noticed.
- Proof (synthetic replay): print shown until 0.3 s, or 0.1 s, before the flash, then a live
  impostor: `live`, **`match`**. Swap 50 ms after the flash: `match`. A 0.3 s hole in the
  frames before the flash: accepted.
- ISSUE-064 calls this attack fixed. Its test uses only a swap at 0.6 s, the safe moment.
- Lost sensor frames are invisible too: `Picamera2Source` numbers *delivered* frames, so a lost
  frame leaves no gap in the numbers.
- Fix: also check the iris during the reflex, and check timestamps, not only numbers.

**F-06 — The IR time limits reset when the interlock is rebuilt.** `src/iriskey/safety/ir.py:294-296`
- Why: the history lives in the object; A23 and the comments promise "per process".
- Proof (synthetic, fake GPIO): 40 rebuilds gave 199.6 s of IR in 199.6 s: **100 % duty**
  (limit 25 %), 200 s (limit 120 s), no rest.
- The LED controller had the same bug and was fixed (ISSUE-063); the IR code was not.
- Fix: keep the history per pin for the process.

**F-07 — The claimed false-match rate is not shown by the data.**
`src/iriskey/bench/biometric_eval.py:93-108`, `src/iriskey/app/biometrics.py:68`
- Three mistakes: (a) the "3/n" rule holds only with **zero** false matches, but the code
  accepts up to 3; (b) it counts comparisons as independent, but 1710 comparisons of 20 people
  are only 190 pairs of people; (c) `identify` uses a one-to-one threshold for many people.
- Proof (synthetic): target 0.001, n 3000: 3 false matches accepted, real 95 % limit 0.0026.
  In 2000 simulated evaluations the true rate was above the target in **41 %**.
  Calculated for (c), at 0.001 and 5 templates each: 14 % false identification with 30 people,
  78 % with 300.
- Fix: count pairs of people, use the exact upper limit, refuse `identify` when the group is too
  big for the threshold.

**F-08 — Eyes whose pupil is off-centre are measured wrongly.**
`src/iriskey/vision/iris/segment.py:30`
- Why: the iris centre is searched only within 0.15 × *pupil* radius. Small pupils get almost no
  search, and real pupils are off-centre (section 4).
- Proof (synthetic, independent eye generator written for this audit), genuine distance, lower
  is better, impostors start at 0.42:

| Pupil | Offset 0–0.3 mm | 0.5 mm | 0.8 mm |
|---|---|---|---|
| 2.5 mm | −0.02 | 0.14 (max 0.18) | 0.32 (max 0.39) |
| 4.0 mm | −0.02 | 0.03 | 0.27 (max 0.37) |
| 6.0 mm | −0.02 | −0.03 | 0.13 |

  With the true circles all values are −0.05, so the search is the cause.
- Fix: search relative to the iris, coarse then fine.

**F-09 — Many tests cannot fail.** The safety and matching rules were broken on purpose in
scratch copies; **8 of 9 changes were not noticed** by the tests that claim to cover them:

| Rule switched off | Noticed? |
|---|---|
| Liveness: coverage / velocity / lowest latency (3 changes) | no / no / no |
| Verify flow: pupil tracked from picture to flash | no |
| Iris centre in the normalisation | no |
| Glint mask | no |
| `MIN_BITS` 2048 → 1 | no |
| Bootstrap by person → by comparison | no |
| Distance normalised by compared bits | yes |

- Also: the synthetic eye draws its pattern with the same formula the normaliser undoes, so
  "genuine and impostor fully separated" is partly circular; the iris is always concentric with
  the pupil, with no lid, glint or blur difference between enrolment and probe.
- Fix: a test for each rule; a generator with separate centres.

**F-10 — The gate has holes, and one check hangs.** `scripts/sprint_gate.py`
- X0-keys (`:710`) opens every small file in the home folder, also named pipes. The GPIO library
  leaves one (`.lgd-nfy0`), so the check **waits forever** (physical, Pi).
- S4 (`:36`) does not know our own formats: `.iktpl` templates, `frames.y`, `.ts` video, keys.
  It also misses names with non-English letters: a tracked `data/é.npy` gave PASS (synthetic).
- S3 (`:384`): the older spelling of the silencing comment ("whitelist") hides a secret and the gate does not see it
  (synthetic).
- S9 (`:648`) reports INFO, never FAIL, when it finds a `print`. S6 checks TCP only.
- The "final gate re-runs everything" text is wrong: Sprints 3–7 have no automated extras, and
  the network check of Sprint 7 is never called.
- An extra with a skipped test still says PASS (IR and LED "off on SIGTERM" on the laptop).

### Medium

| ID | Where | Finding | Proof |
|---|---|---|---|
| F-11 | `app/runner.py:397,408,454` | A failed or cut raw recording exits 0 = success. A14 says 4 | run, synthetic: disk full, `complete: false`, exit 0 |
| F-12 | `app/runner.py:364` | `record --seconds 3600` stops the video at `max_minutes` (30) without a message, exit 0 | run, synthetic |
| F-13 | `modules/eye/detector.py`, `p5-t5.md` | "Pupil found" on the real eye was never checked for being right; missed frames cost 20–45 ms, budget 8 ms (ISSUE-053, 056) | replay: section 3.1 |
| F-14 | `docs/security/threat-model.md:37` | T1 leaves out textured contact lenses and a print with a hole over a live eye: the reflex cannot stop them. The "random flash delay" is listed as a mitigation but does not exist in the code | reading; section 4 |
| F-15 | `core/events.py`, `__main__.py` | If the reader of the events dies, a camera error exits 120 instead of 3, so it is not restarted | run, synthetic |
| F-16 | `app/runner.py:226-230` | A finished session whose camera close fails returns 3, so the supervisor records the person **again** | reading |
| F-17 | `camera/picamera2_source.py:178` | An error from `camera.close()` is swallowed and reported as closed; the lock is then freed (against A8) | reading |
| F-18 | `camera/capture.py:180`, `app/runner.py:389` | The stall watchdog runs on the capture thread, so it cannot see that thread hang inside the camera library | reading |
| F-19 | `scripts/network_check.py:95` | Passes when `ss` fails or never saw the preview | reading |
| F-20 | `scripts/preview_check.py:215` | A frozen stream passes | reading |
| F-21 | `deploy/systemd/iriskey.service` | Even when it starts, the shipped config does nothing useful and holds the camera, blocking other tools | reading |
| F-22 | `docs/security/threat-model.md` | Lists liveness, matching and signed results as working; nothing in the app calls them. "zram only" is wrong (F-03) | reading |
| F-23 | `modules/eye/quality.py:38` | Smallest iris accepted is 120 px. The standard's lower limit is 160 px (radius 80). Iris texture sharpness is not measured, only the pupil edge | reading; section 4 |
| F-24 | `requirements.lock` | S2 checks only developer tools, not numpy, OpenCV, PyYAML or cryptography (known, ISSUE-013) | reading |
| F-25 | `docs/reports/sprint-13.md`, `overnight-summary.md` | Overstated: see section 8 | comparison |

### 3.1 "Pupil found" on the real eye is mostly wrong (F-13)

New check on the Pi, read-only, on the 4 sealed recordings (**replay**, visible light, numbers
only). There is no hand-marked truth, so three independent signs were used:

| Clip | Found | Pupil size, 5 % / median / 95 % (px) | Size jumps no real pupil can make | A second method agrees | Iris edge found |
|---|---|---|---|---|---|
| 1 look straight | 28.9 % | 28 / 113 / 138 | 87 % of frames | 0 % | 0 % |
| 2 look straight | 85.1 % | 89 / 105 / 136 | 65 % | 60 % | 0 % |
| 3 blinks | 98.8 % | 22 / 29 / 44 | 53 % | 0 % | 0 % |
| 4 small moves | 48.7 % | 55 / 132 / 139 | 76 % | 18 % | 0 % |

- It is one person at one place, so a median of 29 px in one clip and 132 px in another cannot
  both be right. 99–100 % of the finds carry the `occluded` warning.
- "Size jump" = more than 1.5 px per frame, about 6 mm/s, the fastest a pupil can close. The
  second method is a circle search that only looks for sizes up to 120 px, so its low values in
  clips 1 and 4 are weak evidence; the size jumps are strong evidence.
- **Conclusion: these recordings do not show that pupil tracking works on a real eye.** The
  higher "found" rates after the Sprint 7 follow-up (0 % → 85–99 %) are mostly wrong finds. The
  verify flow would refuse all of them (occluded, no iris edge), which is the right behaviour.
- `p5-t5.md` gives median sizes of 30–56 px; the final code gives 29–132 px.

### Low

| ID | Finding |
|---|---|
| F-26 | A perfectly flat pupil curve gives `invalid` instead of `not_live` (`liveness.py:97`); the later check is unreachable. Refused either way (run, synthetic) |
| F-27 | `Picamera2Source.stop()` twice on the reader thread loses the camera object (no caller does this) |
| F-28 | A signal in the tiny window before `begin_cleanup()` skips closing the recordings |
| F-29 | `BackgroundFile` handles only `OSError`; another error would end the writer thread and the file would still be sealed as complete |
| F-30 | A signal plus a failed close reports `close_failed` twice; an unreadable config file exits 1, not 2 |
| F-31 | A preview that ends by itself is reported only at the end of the session |
| F-32 | A still is written straight to its final name: a full card leaves a torn file. `recorder_acceptance.py` ignores the final write error |
| F-33 | `test_cli_stops_cleanly_on_a_signal` leaves its child process running when it fails |
| F-34 | The example consumer reads a whole line before checking its length, and forgets seen events after a restart (open in ISSUE-064) |
| F-35 | Wrong comments: `replay_source.py:20`, `verify_flow.py:14`, `normalize.py:4`, `core/bus.py:13`, `safety/ir.py` (events), `bench/__init__.py:3`; README status is from Sprint 1 |
| F-36 | Dead code: `CapabilityIOError`, `FrameBus.on_drop`. Sensor gaps are counted but never reported |
| F-37 | `todo-for-user.md` has no Sprint 13 section |

### Uncertain, or checked and not a problem

- Camera controls after a still may go back to the profile while auto exposure is still marked
  on (`picamera2_source.py:585`). Uncertain; no code combines the two today.
- The service may need `AF_NETLINK` for libcamera to find the camera. Uncertain until installed.
- The service blocks `/dev/dma_heap/vidbuf_cached`: **not a problem** here, it is a link to an
  allowed device (physical).
- Slow natural pupil movement could look like a reflex: small on synthetic curves (0 % up to
  0.3 mm, 0.8 % at 0.5 mm). Needs real recordings.
- The fake GPIO library may behave differently from the real one when a call fails. Uncertain;
  needs the visible-LED test.

## 4. Is the idea sound? (research)

"Source" is what the document says. "Our inference" is a calculation from it.

| Topic | Source | Our inference for this rig |
|---|---|---|
| Iris size | At least 70 px iris radius; 80–130 typical ([Daugman 2004](https://www.cl.cam.ac.uk/~jgd1000/csvt.pdf)). ISO/IEC 29794-6 range: radius 80–253 px, at least 15.7 px/mm ([NIST slides](https://www.nist.gov/document/xxthursdaytabassiirisqstdibpc2014pdf)) | 60 fps mode at 12.5 cm: about 14.1 px/mm, radius ≈ 82 px (**calculated, never measured**). Enough for Daugman, at the edge of ISO, **below 15.7 px/mm**. Needs ≤ 11.3 cm, or the full-resolution mode (28 px/mm, 14 fps) |
| Focus | Lens 4.74 mm, f/1.8, focus from 10 cm ([Raspberry Pi](https://www.raspberrypi.com/documentation/accessories/camera.html)) | Only about **7 mm** of sharp depth at 12.5 cm: a chin rest is needed, and the sharpest frame must be chosen |
| Motion blur | — | 4 ms exposure, head moving 10 mm/s: about 0.6 px, fine. 16 ms: about 2.3 px, poor. Fast eye jumps must be skipped |
| Frame rate | Reflex delay about 180–230 ms ([review](https://pmc.ncbi.nlm.nih.gov/articles/PMC5934377/)). Liveness has been shown at 25 fps ([Czajka 2015](https://en.nask.pl/eng/form/r87028689,Pupil-dynamics-for-iris-liveness-detection.html)) | 60 fps (16.7 ms steps) is enough. 120 fps is not needed |
| Light | Iris standards ask for about 700–900 nm ([NIST IR 8252](https://nvlpubs.nist.gov/nistpubs/ir/2019/NIST.IR.8252.pdf)) | 850 nm is the right choice. In visible light a dark iris hides the pupil edge, as our own recordings show. No published 850 nm sensitivity for this sensor was found: measure it |
| Eye safety | ICNIRP 2013: cornea and lens `18 000·t^-0.75` W/m² below 1000 s, 100 W/m² above ([ICNIRP](https://www.icnirp.org/cms/upload/publications/ICNIRPVisible_Infrared2013.pdf)) | The formulas in `ir-exposure.md` **match the source**; its retina limit is slightly stricter. The calculation itself is still empty: no IR until it is done and approved |
| Off-centre pupils | Mean 0.19–0.27 mm, spread about 0.1 mm ([Yang 2002](https://pmc.ncbi.nlm.nih.gov/articles/PMC2989408)) | Up to about 0.6 mm is normal: see F-08 |
| Liveness | The pupil reflex easily finds printouts. No evidence that it finds a contact lens on a living eye; attack detection is not a solved problem ([Czajka & Bowyer](https://arxiv.org/abs/1804.00194)) | The reflex is one layer, not proof. A screen that plays a real reflex is stopped only by a **random** flash time, which is not built |
| Searching many people | The threshold must get stricter with the number of people ([Daugman TR-635](https://www.cl.cam.ac.uk/techreports/UCAM-CL-TR-635.pdf)); false positives rose 5 to 20 times for 16 times more people ([NIST IREX IX](https://nvlpubs.nist.gov/nistpubs/ir/2018/NIST.IR.8207.pdf)) | See F-07 (c) |
| Good accuracy today | Best one-to-one matcher: 0.57 % misses at 1 false match in 100 000 (IREX IX, best submission) | A goal for good NIR images, not something this project has shown |
| Test size | Zero errors in N independent tries shows an error rate of at most 3/N; ten tries from each of 100 people are worth less than one try from each of 1000 ([Mansfield & Wayman 2002](https://www.face-rec.org/databases/Mansfield02.pdf)) | See the table below |
| Flashing light | No more than 3 flashes per second ([WCAG 2.3.1](https://www.w3.org/WAI/WCAG22/Understanding/three-flashes-or-below-threshold.html)) | The limit in the code (2.5 per second) is right |

**How many people are needed** (our calculation, zero errors, 95 % confidence, one eye each,
counting each pair of people once):

| Claim | People |
|---|---|
| False match ≤ 1 % | 25 (300 pairs) |
| False match ≤ 0.7 % | 30 (435 pairs), the limit of decision A2 |
| False match ≤ 0.1 % | 78 (3003 pairs) |
| Genuine user refused ≤ 10 % | 30 |
| Genuine user refused ≤ 5 % | 60 |

Each person needs several pictures on **at least two different days**. Pairs that share a person
are still related, so these are minimum numbers.

**What is missing from the idea:** a chin rest or other head position aid; a sharpness-based
choice of the best frame; a real measurement of pixels per mm; a second defence against attacks
besides the reflex; and people. With at most 30 people the project can be an honest prototype,
not a security product.

## 5. Did we follow the plan?

**verified** = right evidence for the requirement · **synthetic only** = works, but only on
generated data · **partly** · **missing** · **wrong** = the claim does not hold.

| Task | Status | Why |
|---|---|---|
| P0-T1, T2, T3 | verified | tests and imports run on both machines |
| P0-T4 | cancelled | D15 |
| P0-T5 gate script | **partly** | works, with the holes in F-10 |
| P1-T1, T4 | verified (synthetic, as asked) | |
| P1-T2 camera modes | verified (physical camera) | eye-60 clean; eye-120 and wide-56 lose about a third of the frames (known, D18) |
| P1-T3 ownership | verified (physical camera) | the kill cycles are now 7 by default, without SIGKILL (ISSUE-048) |
| P1-T5 replay | verified (physical camera) | |
| P1-T6 recorder | **partly** | acceptance was met; a failed recording exits 0 (F-11) |
| P1-T7 preview | verified (physical camera) | |
| P1-T8 restart | **partly** | works; F-04, F-15, F-16 break it in special cases |
| P2-T1 frame rate, P2-T2 control delay | verified (physical camera) | |
| P2-T3 focus 8–20 cm | **partly** | one distance only (user decision, D19) |
| P2-T4 pixel density measured | **partly** | calculated, not measured |
| P2-T5 LED sync, P2-T6 60 min soak | **missing** | moved or cut by D19 |
| P3-T1 benchmark | partly (physical camera) | without W4 and with 60 s runs (D19) |
| P3-T2 | not needed | |
| P3-T3 language decision | done | D20 |
| P4-T1 … T4 modules, events | verified (synthetic, short camera run) | |
| P5-T1 eye generator | **partly** | pupil and iris pattern are always concentric (F-09) |
| P5-T2 pupil detector | synthetic only | on the real eye see F-13 |
| P5-T3 tracker, mm | synthetic only | the plan asked for a printed target; mm scale is calculated |
| P5-T4 quality | synthetic only | limits never tuned on an eye (F-23) |
| S7-T1 encryption | **partly** | files are sealed well; swap is not covered (F-03) |
| S7-T2 stream login | verified (physical camera) | |
| S7-T3 deletion | verified | |
| P5-T5 real eye | done (replay) | an honest report; correctness was open |
| P6-T1 IR light and calculation | **missing** | template only |
| P6-T2, T3 driver, IR focus | **missing** | |
| P6-T4 consent, ethics | **partly** | template only |
| Sprint 8 extra: IR interlock | **wrong**, then see ISSUES | limits can be reset (F-06) |
| P7-T1 iris segmenter | synthetic only | no manual annotations; F-08 |
| P7-T2 open-iris | **missing** | not run |
| P7-T3, T4, T5 | synthetic only | the maths follows Daugman and Masek; tests are weak (F-09) |
| P7-T6 template store | verified (synthetic) | sealing is sound |
| P7-T7 evaluation | **wrong**, then see ISSUES | the maths of the claim (F-07); no threshold, correctly refused |
| P8-T1 LED controller | synthetic only | no LED wired; sync not measured |
| P8-T2 reflex features | synthetic only | |
| P8-T3 liveness rules | **partly** | skeleton, correctly never passes; rules untested (F-09) |
| P9-T1 verify flow | **wrong**, then see ISSUES | replay only; the swap attack matches (F-05) |
| P9-T2 consumer | verified (synthetic) | |
| P9-T3 MQTT | not needed | |
| P10-T1 service | **wrong**, then see ISSUES | cannot start (F-01) |
| P10-T2 24 h soak | **missing** | |
| P10-T3 offline install | **wrong**, then see ISSUES | fails (F-02) |

### Decisions

D1–D20 and A1–A19: followed, except A8 (F-17), A14 (F-11, F-15, F-16) and A17 (F-03).

| Decision | Verdict |
|---|---|
| A20 auto exposure | Good. PLR and measurement stay manual; nothing enforces that yet |
| A21 detector defaults | Not proven: chosen by "found", not by "right" (F-13) |
| A22 GPIO roles | Good |
| A23 IR limits | Numbers are fine as placeholders; the code did not keep them (F-06) |
| A24 iris code | Sound and near the published method. The iris centre search is too narrow (F-08) |
| A25 shared vision library | Good; moving the pupil stages is still open |
| A26 templates, threshold | Storage good; the threshold rule is wrong (F-07) |
| A27 verify boundary | Good on paper, not built |
| A28 stimulus, liveness | Limits good and well built. Rules need tests |
| A29 attempt sequence, signing | The random flash delay is written, not built. Signing works |
| A30 service | Restart rules good; the unit cannot start (F-01) |
| A31 flow placement | Acceptable for now. Its "unbroken tracking" does not stop the swap (F-05) |

## 6. What blocks a real live run, in order

1. IR light: chosen LED, approved calculation, driver with a **hardware** time limit (ISSUE-059).
2. Ethics approval and consent, then NIR pictures of real people.
3. A stimulus LED, wired, with its delay measured (P2-T5).
4. A match threshold (P7-T7) and a reflex calibration (P8-T3), both from real data.
5. Code: load those two from a file (no loader exists); an `enrol` command; a `verify` session
   that owns the camera, sets manual exposure, waits a random time, flashes and collects frames;
   one owner for the GPIO; refuse to start without `events.key`.
6. `VerifyFlow.run` needs the flash time before the first frame. A live run knows it only later.
7. The service, installed and checked by the user; the 24 h soak.

Steps 5 and 6 can be built and shown with `no_decision` results before steps 1–4.

### Speed on the Pi

Measured on the Pi for this audit (**synthetic**, median of 9, one image):

| Step | Time |
|---|---|
| Iris edge search | 34.9 ms (max 89 ms) |
| Normalise + encode + prepare | 6.6 ms |
| Compare with 1 person, 5 templates | 6.7 ms |
| Compare with 30 people, 150 templates | 148 ms |
| Compare with 300 people, 1500 templates | 1455 ms |
| Load 150 templates at start | 266 ms |

After the fixes the iris edge search takes **84 ms** (max 87), because it now looks further for
off-centre pupils (F-08). The other times did not change.

The per-frame limit (8 ms, D20) applies to pupil tracking, not to these steps, which run once per
attempt. Time grows in a straight line with the number of templates (about 1 ms each). Missed
pupil frames are over the limit (ISSUE-056).

## 7. Will it scale?

The structure is good: clear layers enforced by a test, one camera owner, bounded queues, modules
by name. **No big refactor is justified.**

| Change | Today |
|---|---|
| New vision module | Good: one new file and two lines in a list |
| New output (e.g. MQTT) | Good as a separate program that reads the event lines. No platform change |
| More people | Fine for the planned 30 people: 0.15 s with 5 templates each, about 1.9 s with the maximum of 64 (calculated from the measured time). Memory about 8 MB (calculated). The **false match rate** is reached first (F-07) |
| Second camera | Needs edits in 4 files (camera number, lock name, config, event name). Do it when the camera exists. `delete-subject` would then need its own data lock |
| Other hardware (Pi 5) | GPIO chip is a setting. Video encoder and device list are Pi 4 specific |
| Bounded? | Yes. The unbounded items found are small or unused |

## 8. Overstated claims in older reports

| Claim | Reality |
|---|---|
| `sprint-13.md`: gate PASS on laptop and Pi | The Pi ran older code. The added checks had not run there; one hangs (F-10) |
| `sprint-13.md`: later changes were "only docs, the unit file, a test and the gate script" | True, but those are exactly the parts that were broken (F-01, F-02, F-10) |
| `sprint-13.md`: "re-runs every earlier sprint's extras" | Not Sprints 3–7 |
| `sprint-13-gate-laptop.md` | Made before the last gate change: three lines are missing |
| `sprint-12.md`: "print spliced before the baseline → refused" | Only when the swap is before the baseline. Later swaps match (F-05) |
| `overnight-summary.md`: "genuine and impostor fully separated" | On eyes drawn with the same formula the code undoes (F-09) |
| ISSUE-050: swap "never the card" | Wrong (F-03) |
| `sprint-8.md`: ≤ 120 s per session, ≤ 25 % | Only while one object lives (F-06) |

## 9. What this audit covered

- Read by the auditor: all of `src/iriskey` except `bench/system.py` and most of
  `bench/workloads.py`; `config/`, `deploy/`, the example consumer, the hooks, the gate script,
  the docs and all reports.
- Read by four read-only reviewer agents: all of `src/` (every file by at least one of them),
  all `scripts/`, all of `tests/hw`, `replay`, `security`, `compat`, `fixtures` and 18 unit test
  files completely. 35 other unit test files were only skimmed, and two of those only in part
  (`test_picamera2_source.py`, `test_synthetic_source.py`). Their findings were checked by the
  auditor before being listed; "reading" in the tables means checked in the code, not run.
- **Not covered:** a real eye under IR, any GPIO output, an installed service, long runs, the
  security of apt packages, and whether `/var/swap` already holds old data (needs `sudo`).

## 10. After the audit: what was fixed (2026-12-22, branch `audit/refactor`)

Sections 1–9 describe the code **before** the fixes and are left as they were.

| Finding | Result | Issue |
|---|---|---|
| F-01, F-02 service and offline install | fixed; not installed on the Pi (needs the user) | ISSUE-066 |
| F-03 swap | fixed by the user's setting on 2026-12-22; the gate checks it | ISSUE-075 |
| F-04, F-15 stuck or closed event output | fixed | ISSUE-067 |
| F-05 print swapped for a person | fixed; the random flash time is still missing | ISSUE-069 |
| F-06 IR limits per object | fixed | ISSUE-068 |
| F-07 false-match claims, searches | fixed; A32 to confirm | ISSUE-070 |
| F-08 off-centre pupils | fixed | ISSUE-071 |
| F-09, F-26 rules without a test | fixed: 15 of 15 deliberate faults are noticed now (8 of 9 were missed before) | ISSUE-072 |
| F-10 gate | fixed | ISSUE-073 |
| F-11, F-12 lost recordings end with 0 | fixed | ISSUE-076 |
| F-13 wrong pupil finds | reports corrected; needs infrared pictures | ISSUE-053 |
| F-14, F-22, F-25, F-35, F-37 wrong or missing text | corrected | — |
| F-16, F-17, F-18 close failure, stuck camera library | fixed; A33 to confirm | ISSUE-077 |
| F-19, F-20, F-32 check scripts that see nothing | fixed | ISSUE-074 |
| F-21 service only holds the camera | documented: do not enable it yet | ISSUE-065 |
| F-23 iris size limit below ISO | proposal: decide the distance first | — |
| F-24 apt packages are not audited | open, known | ISSUE-013 |
| F-27, F-29 to F-34, F-36 small faults | fixed | ISSUE-078 |
| F-28 signal in a very short moment | accepted, file stays readable with `--salvage` | ISSUE-078 |

**Refactoring.** The structure was good, so it was left as it is. Changed: one table for the
extras of every sprint in the gate script (F-10), one function instead of two copies for reading
a frame and a still, one helper for signal exit codes, one constant for "the sensor skipped a
frame", and one unused error class removed. `FrameBus.on_drop` is still unused by the app; it is
small, tested and documented as such.

**Final test runs** (commit `26aae5d`; later commits change only documents). The gate ran with
`--skip-tests`, because all tests were run beside it, split over several processes:

| Where | Result | Evidence |
|---|---|---|
| Laptop, all tests | **1535 passed, 49 skipped, 0 failed**. Skipped: 22 camera tests, the rest needs Linux | synthetic |
| Laptop, `sprint_gate.py --sprint 13` | **GATE PASS**: 31 PASS, 5 PARTIAL, 0 FAIL, 3 INFO, 7 only on the Pi | synthetic |
| Pi, tests without camera | **1563 passed, 0 failed** | synthetic |
| Pi, camera tests (`-m hw`) | **22 passed**, run three times, on `269c240`, `abdbded` and last on `6fb9e65` (`src/` is the same in all). eye-60: 60.06 fps, 0 % drops. eye-120: 79 to 94 fps, 22 to 34 % drops. No camera process left behind | physical camera, nobody in front |
| Pi, `sprint_gate.py --sprint 13` | first **FAIL** (only `S5-swap`); after the user changed the swap setting, on `6fb9e65`: **GATE PASS**, 42 PASS, 0 FAIL, 4 INFO | synthetic, physical, physical camera |

- **The one FAIL is solved.** The user changed the swap setting later that day (ISSUE-075). The
  full gate and the camera tests were then run again, one after the other: all pass, 64 °C at
  most, no warning from the firmware, swap not used.
- `PARTIAL` on the laptop means: passed, but a few tests need Linux and were skipped. The same
  lines are `PASS` on the Pi.
- Only reported, not judged: SSH password login is on (`X0-ssh`). Not run, because they need
  infrared pictures, the LED or a calibration: print and screen tests (`X9-print-screen`,
  `X12-abuse-hw`).
- An earlier run on `abdbded` had two failed tests on the busy Pi. Both tests depended on timing
  (ISSUE-079); the program was not changed.
- **The Pi restarted by itself once** during these runs, after the tests had passed and before the gate
  was finished. The cause is not known (ISSUE-080). The recordings are intact. The gate was then
  run again alone and finished.
- Three test processes at once heated the Pi to 83 °C, and the firmware reported its soft
  temperature limit. The gate alone stayed below 70 °C, earlier 5-minute runs of the platform
  below 62 °C. Check the temperature in the 24 h run, above all in a closed box.
- Two gate checks (`X2-preview-port` and the new `X7-network`) start the platform with the real
  camera outside `pytest -m hw`. They store no picture.

**Coverage since section 9.** The auditor has now read `bench/system.py`, `bench/workloads.py`,
`test_picamera2_source.py` and `test_synthetic_source.py` completely, and a script looked at all
936 test functions for tests that cannot fail: one has no check of its own (it tests that
valid limits are accepted without an error), none is empty. The other 33 skimmed unit test files
were covered by that script and by the runs, not read line by line.

**Proposals waiting for a decision** (not done, in recommended order):

1. Live path in steps, each with `no_decision` as the result until real data exists: an `enrol`
   command, a `verify` session that owns the camera, **a random flash time**, one owner for the
   GPIO, loading the threshold and the calibration from files, a limit on the number of tries.
2. IR and LED drivers with a time limit **in hardware** (ISSUE-059). Nothing in software can
   replace it.
3. A second defence against attacks besides the reflex, for example checking the texture for print
   patterns. Contact lenses are not detected today.
4. Ed25519 signatures instead of one shared key, before a second consumer exists. This changes the
   event contract, so it is not done here.
5. A systemd watchdog for a process that is stuck as a whole (ISSUE-077).
