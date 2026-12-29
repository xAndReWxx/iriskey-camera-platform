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

### ISSUE-120 — The rule for a look: missed when the head moved, false when somebody leaned back
- Date: 2026-12-29 · Sprint/Task: S18-T6 (found by the code review, with whole drawn visits) · Severity: high · Status: fixed on
  drawn eyes; **the new rule was not tried on a real eye yet** (the 4 good tries of the night were with the one before)
- Symptoms: (1) 1.6 to 3 mm of head movement against a look up ended it, without a word. (2) The size of the pupil from before the
  watching was kept for ever: after the head went back by 2.5 cm, or when the pupil opened again after the flash, looks were
  missed; and somebody who leaned back to 19 cm "looked to the side". (3) A look to the upper right counted as straight, because
  only width and height were compared. (4) A lid over the pupil before the watching made false looks when the eye opened. (5) In
  the search, three points of a lash in one line made a circle of 1 to 20 m that every ray agreed with: the narrow pupil was
  refused. (6) `iriskey verify` searched only in the fixed region of the settings, which a turned eye can leave.
- Fix: `vision/gaze.py` was written anew. It asks in which **direction** the pupil got narrower and how far it moved in that
  direction; place, speed, size and shape of the straight eye follow the pictures. Under a lid only the width counts. The vote of
  the search takes only circles as large as the points themselves. While it watches, the region is around the eye itself.
- Drawn visits (`scripts/look_benchmark.py`, 48 of each of 18 kinds): looks missed 167 of 423
  before, 59 now, and without a word to the receiver 98 before, 12 now. False looks 18 of 420 before, 8 now, all with a lid over
  the pupil, a closed eye or nobody there; none in 188 visits in which a person only moved, leaned back or backed away.
- Known rest: with a lid over the pupil, a few false looks and a few missed ones; on drawn faces most of these misses are told as
  "trouble".
- Regression test: `tests/unit/test_eyes.py`, `tests/unit/test_turned_eye.py`, `tests/replay/test_which_eye.py`
- Evidence: synthetic

### ISSUE-119 — Infrared: the watching for a look often gets no light, and "15 s in any minute" starts new with every attempt
- Date: 2026-12-29 · Sprint/Task: S18-T6 / S15 (found by the code review) · Severity: high before infrared is used · Status: open
- Symptom (by reading and calculating; infrared was never used on an eye): (1) one attempt may use 15 s of light in a minute.
  Aiming 5 s + measuring 4.5 s + watching 4.65 s = 14.15 s fits. With a second aiming pulse of 2.3 s or more nothing is left for
  the watching, so a look cannot raise the alarm. (2) `left_s()` counts only the pulses of its own process. Two attempts
  40 s apart can give 20 to 28 s of light in one minute. The limit of a day (300 s) and of a pulse (5 s) still hold.
- Partly solved: in (1) the receiver now gets "trouble" (`blind`), so nobody waits for an alarm that cannot come.
- Still to do **before infrared is approved**: count the pulses of the last 60 s from `light-day.json` for every process; the user
  decides whether an attempt that needs a second aiming pulse ends with `light_limit` instead of a match without watching.
- Regression test: `tests/replay/test_ir_attempt.py` for the length of the pulses; the rest is open
- Evidence: code reading

### ISSUE-118 — After a match the eye was gone, and the receiver heard "nothing"
- Date: 2026-12-29 · Sprint/Task: S18-T6 (found by the code review) · Severity: high · Status: fixed
- Symptom: somebody pulls the person away or covers the camera right after "Nearly done"; or the camera stops (ISSUE-117); or no
  light is left. The door shows MATCH, no look can be seen, and the receiver gets "nothing": the same as "looked nowhere".
- Root cause: one word (`none`) for two different things.
- Fix: a fifth word for the look, `blind`: no pupil, or none that can be judged, for as long as a look needs (1.8 of the 4.5 s).
  The door program makes "trouble" of it: a short low sound, not the siren, because a person who only leaves early does the
  same. An alarm by the eye still wins. The screen, the moments and the sizes are the same.
- Found on the way and fixed: (1) a look was lost when the eye relaxed for 0.1 s or went up in two steps, because the "place of
  the straight eye" moved with it; now only a clearly round pupil moves it. (2) A blink at the end of the measurement took away
  the pictures to compare with. (3) An old platform with a new door program would have missed every look up in silence: the
  label of the hidden code is now `iriskey.eye/v2`, so any mismatch is "trouble" at the first match. (4) `alarm_live.py` sent
  "alive" lines while an answer was due; their moments could show that the eye looked away.
- Regression test: `tests/unit/test_eyes.py`, `tests/unit/test_alarm.py` (`test_an_eye_that_was_gone_after_the_match_is_trouble`,
  `test_a_platform_of_another_version_is_trouble_at_the_first_match`), `tests/unit/test_alarm_live.py`,
  `tests/replay/test_which_eye.py`
- Evidence: synthetic

### ISSUE-117 — The camera stops in the middle of a session: "no frame for 2.0 s: camera stalled"
- Date: 2026-12-29 · Sprint/Task: S18-T6 · Severity: high (no camera, no alarm) · Status: workaround (cable reseated); watch it
- Symptom: two stops within 6 minutes (exit code 3, "camera stalled"). Before them libcamera wrote "PDAF data in unsupported
  format" and "Lin/Log histogram mismatch" 35 times: the data from the sensor arrived broken. It began 30 minutes after the
  start, and only while a person was close to the camera. Alone, the camera ran for 35 s without one such line.
- Root cause: probably the ribbon cable, moved by the person (not proven). The program did the right thing: it stopped and
  said why.
- Fix / workaround: the user reseated the cable; after that 4 minutes with a person and no broken line. **Reseat it only with
  the power off** (this time the Pi was still running), and fix it so that nobody can move it.
- Regression test: n/a: hardware. Before a long session, count "PDAF data" in the output: it must be 0.
- Evidence: physical camera

### ISSUE-116 — A lid that hangs over the pupil looks like a look up: a false alarm
- Date: 2026-12-29 · Sprint/Task: S18-T6 (looking up, A42) · Severity: high · Status: fixed, a small rest is known
- Symptom (found while building, before any use): with the first rule for "up", a straight eye with the lid over 20 to 45 % of
  the pupil, in a head that went up by 4 mm, counted as a look up in 35 of 132 drawn pictures.
- Root cause: the lid cuts the pupil from above, so it is lower than wide, exactly as in an eye that turned up.
- Fix: when an eye looks up the lid goes up with it. So a look up counts only when at least 70 % of the upper edge of the
  pupil is visible (`PupilResult.top_coverage`).
- Known rest: where skin and iris are equally bright, the lid looks like the edge of the pupil. Of 80 drawn visits with a lid
  over 15 to 40 % of the pupil **and** a head that goes up by 5 mm, 2 still count as a look up (19 without the check). On the
  real eye: not seen, but few tries.
- Regression test: `tests/unit/test_turned_eye.py::test_a_lid_over_the_pupil_is_no_look_up`, `tests/unit/test_eyes.py`
- Evidence: synthetic

### ISSUE-115 — A real look to the side was missed: 7 tries, no alarm
- Date: 2026-12-29 · Sprint/Task: S18-T6 · Severity: high · Status: fixed; worked in the last round on the real eye
- Symptom: first tries on the real eye. The person looked right after "Nearly done"; the answer was MATCH and no alarm came.
  One other try ended with TROUBLE at the receiver: the eye was recognised, but not which eye it was.
- Root causes, each one found from the numbers of the tries:
  1. **Too little time.** The voice needs 1.5 s for "Nearly done." and 3.9 s for the whole sentence, and the person waits for
     its end. The eye turned 0.3 to 3.3 s after the watching began; of 3 s, 2 had to be a look.
  2. **The pupil search refused the pupil of a turned eye.** A real look right turns the eye by 42 to 60 degrees; the pupil is
     then narrower than 0.80, and the rule of Sprint 14 against lashes refused it when a lash or a lid covered more than 8 % of
     its edge, or made a small circle of a part of it. At 55 degrees also the iris was smaller than the check allowed.
  3. **The lid** often hangs over half of the pupil of such an eye. Then its height says nothing.
  4. **The head moves.** The place was measured from the beginning of the watching; the head had moved by 4 mm before the eye did.
  5. The oldest saved code of this person has no side; when only that one was close enough, no alarm was possible.
- Why no test found it: the drawn eyes turned by only 30 degrees, and their lids turned along.
- Fix: watched for 4.5 s, a look needs 1.8 s more than all other directions; the voice says "Nearly done." only. While somebody
  is watched, the search also votes for narrow pupils (`PupilDetector(turned=True)`); recognition and the measurement keep the
  old search. The place is measured from where the eye last looked straight. A very narrow pupil counts whatever its height is;
  a cut one counts next to a clear one at the same place. `scripts/alarm_live.py` uses only codes with a side.
- Drawn eyes (`tests/fixtures/turned_eye.py`: the face stays, only the eye turns): a look of 50 degrees after 1.3 s was seen in
  27 of 45 faces before, in 45 of 45 with the new search.
- Regression test: `tests/unit/test_turned_eye.py`, `tests/unit/test_eyes.py`, `tests/unit/test_alarm_live.py`,
  `tests/replay/test_which_eye.py`
- Evidence: physical camera (one person, 25 tries, `docs/reports/sprint-18.md`); the counts are synthetic

### ISSUE-114 — The camera test of the alarm could miss a look, or see one that was not there
- Date: 2026-12-28 · Sprint/Task: S18-T6 · Severity: high · Status: fixed
- Symptom: found by the code review of `scripts/alarm_live.py`, before the first use. (1) After a long blink or a change of the
  exposure, the 3 s of watching started with fewer than 3 pictures of the straight eye. Then no look can be judged: MATCH, and
  no alarm, without a word. (2) With both eyes in the picture, the pictures before the watching could come from the other eye,
  so the recognised eye seemed to have moved 60 mm: a false alarm. (3) Somebody who closed the screen program after "Nearly
  done" stopped the alarm. (4) The live picture on the laptop showed the eye while it looked to the side.
- Root cause: this tool searches the whole picture and matches while the person still moves; `iriskey verify` does not
  (region of one eye, 4 s of measurement with a fixed exposure before the watching).
- Fix: the watching starts only with 3 pictures of the last half second, all from the place of the recognised eye; a recognised
  eye always gives its message; the live picture is grey during the watching, for every match.
- Regression test: `tests/unit/test_alarm_live.py`
- Evidence: synthetic

### ISSUE-113 — The siren could stay silent although the alarm was received
- Date: 2026-12-28 · Sprint/Task: S18-T4 · Severity: high · Status: fixed
- Symptom: found by the code review of the new receiver, before the first use. (1) The sound files were in `/tmp`; the
  Raspberry Pi deletes files there that nobody used for 10 days (checked on the Pi: `q /tmp 1777 root root 10d`). (2) A frozen
  terminal (Ctrl+S, or marked text in a Windows console) kept back the next alarm, and ENTER could not stop the siren.
  (3) An alarm that nobody had seen was dropped without a word when the receiver started with another key.
- Root cause: (1) temporary folder for something that is needed later; (2) printing on the thread that starts the siren;
  (3) lines that the key cannot read were skipped.
- Fix: (1) the sounds are in a folder beside the memory file; (2) words are printed on their own thread; (3) such lines are
  kept in `<memory>.unreadable`, and the start says how many there are.
- Regression test: `tests/unit/test_alarm_receiver.py`
- Evidence: synthetic; (1) checked on the Pi
- Known limit: with `--host <address>`, a computer in the network that keeps 16 connections open blocks the receiver. The
  alarm then waits in the queue of the door. With the SSH tunnel nobody else can reach it.

### ISSUE-112 — The alarm receiver forgot everything at a restart, and showed an alarm before it answered
- Date: 2026-12-28 · Sprint/Task: S18-T4 · Severity: medium · Status: fixed
- Symptom: found while reading the code, before a real receiver was built. (1) After a restart, a message that came before is
  shown as new, so somebody who recorded it on the network could make an old alarm sound again. (2) An alarm was shown first
  and answered after that, so the time of the answer could tell an alarm from "nothing".
- Root cause: the receiver was only a simulation. It kept the messages in memory, and did the showing inside the connection.
- Fix: `examples/consumer/alarm_receiver.py` writes each message to a private file, answers, closes the connection, and only
  then shows it on another thread. Every kind writes the same lines at the same moments. An alarm is crossed out only when somebody pressed ENTER, so it sounds again after a crash.
- Regression test: `tests/unit/test_alarm_receiver.py`
- Evidence: synthetic

### ISSUE-111 — Infrared tests failed because another test file had used up the light
- Date: 2026-12-25 · Sprint/Task: S18 gate (fault since S15-P5) · Severity: low · Status: fixed
- Symptom: laptop gate FAIL, 15 errors in `test_ir_attempt.py`: the drawn enrolment ended with `frames_ended`.
- Root cause: the interlock remembers the light of each pin for the whole process, on purpose. The enrolment that all tests
  of this file share is made before the clean-up of each test, so it met the history of `test_ir_interlock.py`. The two
  files met in one process only because new test files changed how the gate shares them out. First guess (a busy computer)
  was tested and was wrong.
- Fix: the shared enrolment starts with an empty history. The same file also waited for no real time while the lamp was ending
  a pulse by itself; now it does (`tests/fixtures/approved_ir.py::let_the_watchdog_see`).
- Regression test: `pytest tests/unit/test_ir_interlock.py tests/replay/test_ir_attempt.py` (failed before).
- Evidence: synthetic.

### ISSUE-110 — One message that the receiver cannot read blocked every later alarm
- Date: 2026-12-25 · Sprint/Task: S18-T4 · Severity: high · Status: fixed (found by the code review, never used for real)
- Symptom: a message in the queue file that was made with another `alarm.key`, or with one changed digit, is never taken by the
  receiver. All later messages waited behind it for ever, while the `test` command said that the receiver answers.
- Root cause: the queue checked only the length of a line, and messages leave it strictly in their order.
- Fix: lines that the present key cannot read are moved to `<queue_file>.unreadable`, counted in the log, and the receiver
  gets "trouble". Found in the same review and fixed: a strange network error (a typing mistake in the address) ended the
  sending for good; an alarm was only in memory while a slow delivery ran; two door programs with one queue file overwrote
  each other; a dead first address used up the time for the answer; a log that cannot be written was not reported; a look
  was thrown away when the matched code had no eye. A second review found three more, also fixed: a queue file that could
  not be written for a moment was not written again when the program ended; the folder was not synced, so a power cut could
  bring back the old file; the note about unreadable messages was written later than their removal.
- Regression test: `tests/unit/test_alarm.py` (each point has its own test; gate line `X18-not-lost`).
- Evidence: synthetic.

### ISSUE-109 — The moment of "Done" showed that the eye had looked away
- Date: 2026-12-25 · Sprint/Task: S18-T6 · Severity: medium · Status: fixed (found by the code review)
- Symptom: with a pupil that is lost at the end of the 3 s, the hint `done` came up to 0.1 s later than for an eye that looks
  straight, while the answer came at its fixed moment. With infrared, `ir_off` also said `deadline` instead of `requested`.
  Both can be read in plain text in the events.
- Root cause: only the answer had a fixed moment. "Done" and the end of the light came when the last picture was searched,
  and a lost pupil takes about three times as long (ISSUE-056).
- Fix: "done" and the end of the light come 0.4 s after the watching, whatever was seen (`DONE_S`, `app/live.py`). A second
  review found the same at the end of the measurement (looking away a little too early): now that ends at a fixed moment
  too (`MEASURED_S`, 0.5 s).
- Known limit: at 60 pictures a second the Pi can fall behind by more than 0.5 s during the measurement (real recordings: 22 ms
  for a picture with a pupil, 66 ms without, 17 ms between pictures). Then "Nearly done" comes later when pictures without
  a pupil were among them, a blink too. In the red light mode (33 ms between pictures, at most 65 ms, median 13 to 16 ms) it
  does not. To be solved before infrared is used with this.
- Also found there: with infrared, the word "Nearly done" came before the dark second, so a look of two seconds was not seen.
  Now the word comes when the lamp is on again (`test_a_look_that_starts_at_the_word_is_seen`).
- Regression test: `tests/replay/test_which_eye.py::test_a_slow_search_changes_no_moment` and
  `test_the_infrared_light_ends_the_same_way` (both fail with the old behaviour).
- Evidence: synthetic, on a clock that goes on while the program works.

### ISSUE-108 — The live test tool does not note who is in front of the camera
- Date: 2026-12-25 · Sprint/Task: S15 part 2 · Severity: high until explained · Status: open
- Symptom: in a short live try with `scripts/eye_match.py`, one "same eye" came in a part where a different eye was
  expected, and one "not the same eye" where the saved eye was expected. Nobody noted who was in front at that moment, and
  the tool saves nothing, so the two answers cannot be explained: a mix-up of the order, or a wrong answer.
- Root cause: unknown yet. A wrong outline of the pupil can explain a wrong "not the same eye" (ISSUE-107). It does not
  explain a wrong "same eye": in the recordings the closest two different eyes are at 0.408, the limit is 0.32.
- Next: before each run the helper asks who is in front and which eye, and waits for the answer.
- Later on the same day: 64 pictures of another person's eye, 0 accepted, lowest distance 0.423
  (`docs/reports/s17-first-person.md`). A mix-up is now more likely, but not proven. **Do not say how often the program
  refuses other people: it was one person.**
- Regression test: none yet.
- Evidence: physical camera.

### ISSUE-107 — A shadow inside the iris passed as a pupil: "not the same eye" to the right eye
- Date: 2026-12-25 · Sprint/Task: S15-T3 · Severity: medium · Status: fixed
- Symptom: on one of 8 recordings `two_eyes.py` answered "none of the two eyes" to a recording of the saved eye
  (distance 0.436 to 0.461), with 5 pictures that agreed with each other.
- Root cause: the outline was not the pupil's: about 0.65 of the iris wide, not round, only 0.24 to 0.32 darker than the iris
  beside it (a real pupil: 0.50 to 0.62). `IrisQuality` had no rule about how dark a pupil must be.
- Fix: reason `weak_pupil` below 0.42 (`modules/eye/quality.py`, A40). The program then says "no answer", and the person can
  try again.
- Regression test: `tests/unit/test_eye_tracking.py::test_failures_name_their_reason` (weak_pupil) and
  `test_a_dark_picture_of_a_real_pupil_is_not_a_weak_pupil`.
- Evidence: replay of physical camera recordings (18 recordings); tests synthetic.

### ISSUE-106 — A test in real time fails when the laptop is overloaded
- Date: 2026-12-25 · Sprint/Task: S15 part 1 gate · Severity: low · Status: workaround
- Symptom: `test_a_slow_card_before_the_light_loses_no_pictures` failed once in a laptop gate with `--jobs 5` ("pictures are
  missing").
- Root cause: the drawn camera works in real time. On a busy computer it loses pictures, and the program rightly calls the
  recording not good. Alone 3 of 3 runs passed; with 24 at once 6 of 24 failed.
- Workaround: run the laptop gate with `--jobs 2` (6.5 min instead of 4) when other programs are busy. No test was changed.
- Regression test: n/a: load of the computer.
- Evidence: synthetic (laptop).

### ISSUE-105 — A stop order (SIGTERM, Ctrl+C) at a bad moment was lost or left a lock behind
- Date: 2026-12-25 · Sprint/Task: S15 part 1 gate (fault since P1-T3) · Severity: high · Status: fixed
- Symptom: `test_ten_open_read_kill_cycles_never_report_busy` failed in two full runs on the Pi and passed 19 times alone:
  "cycle 4: exit code 1" instead of 143. The program had said "capture failed: cannot release un-acquired lock".
- Root cause: the signal handler of `owned_camera()` raises an exception wherever the main thread is. Inside
  `threading.Condition` (used by `Future.result`, the frame bus and events) there are moments when that breaks the lock:
  1. just after the lock was given up: the `with` around it fails with a `RuntimeError` that takes the place of the stop
     order. The program then reports a camera failure, and a supervisor would start it again after a stop;
  2. just after the lock was taken: it is never given back, the thread that closes the camera waits for it, and the stop
     takes 5 s or does not end;
  3. (found by the review) on the first line of `Picamera2Source._leave_busy`: the camera lock was free while the camera
     was still open;
  4. between the first handler and the `try` around it: the old handlers were never put back.
- Fix (`camera/ownership.py`, `camera/picamera2_source.py`): a signal that arrives while a lock is taken is raised 0.5 ms
  later (POSIX alarm clock, at most 0.1 s); a stop order behind another error always wins (`keep_stop_order`, also in
  `app/runner.py`); `owned_camera()` tells the source that the reader has left; the handlers are set inside the `try`.
- Found by the review of the first fix, and fixed too: the first version also hid other errors behind a stop order, above
  all "the infrared lamp did not go off" (exit code 143 instead of 1); now only a broken lock counts. Two older gaps: a
  signal in the first line of `begin_cleanup()` skipped the step that closes the files, and a signal while the camera
  closed after a failed start left the lock free. Known and left: a gate started with `nohup` in a terminal reports a
  false FAIL if the connection drops (never a false PASS).
- Measured on the Pi without the camera, SIGTERM from a second program at random moments: old code 20 545 stops, 207 lost
  and 491 with a lock left behind; new code 23 142 stops, none lost and no lock left. On the real camera the old code
  lost 1 of 131.
- Regression test: `tests/unit/test_ownership.py::test_stop_orders_at_any_moment_end_as_stop_orders_and_keep_no_lock` (Pi),
  `::test_a_stop_order_inside_a_lock_of_the_library_is_not_lost`, `tests/unit/test_app.py::test_a_stop_order_inside_a_lock_is_no_camera_error`,
  `tests/unit/test_picamera2_source.py::test_a_signal_on_the_way_out_of_read_does_not_leave_the_camera_open`. All fail without the fix.
- Evidence: physical (Pi) and synthetic.

### ISSUE-104 — `record-eye --flash` sometimes gave no flash, and the recording was lost
- Date: 2026-12-25 · Sprint/Task: S15-P6 · Severity: medium · Status: fixed
- Symptom: `test_one_flash_at_a_time_that_leaves_enough_light` failed once in a full laptop run ("there was no flash").
- Root cause: the random time of the flash could lie at the very end of the allowed range. The flash comes with the next
  picture, up to 33 ms later; then the light would not last long enough after it, so the program rightly left the flash
  out. Calculated: about 2 to 5 % of the recordings, each one with infrared light for nothing.
- Fix: the latest random time is 0.1 s earlier (`LATE_S`). No limit of the light changed. In `verify` the same case only
  goes back to aiming (`app/live.py`), so nothing is lost there.
- Regression test: `tests/replay/test_record_eye.py::test_there_is_a_flash_whatever_the_random_time_is` (fails without the
  fix).
- Evidence: synthetic. The command is still refused: infrared is not approved.

### ISSUE-103 — Six tests failed on the Pi because the gate was started as a background job
- Date: 2026-12-25 · Sprint/Task: S15 part 1 gate · Severity: medium · Status: fixed
- Symptom: gate on the Pi: 6 failed, 2033 passed in 27 min; after the first fix 2 failed, 2042 passed. All of them send
  SIGINT or SIGHUP to a program and wait for its end.
- Root cause: the gate was started with `nohup … &` from a script. A shell starts such jobs with SIGINT ignored (ISSUE-017),
  `nohup` ignores SIGHUP, and every test process inherits both. The same tests fail again when they are started like that and
  pass when they are started normally.
- Fix: `sprint_gate.py` gives its child processes normal signals (`hear_signals`), names every failed test (the list was
  cut after 400 letters, so the SIGHUP test stayed unknown for one run), and gives the tests 60 minutes instead of 30
  (27 were used).
- Also seen: two pytest processes at once on the Pi share the one camera lock, so two tests of `test_subject_data.py` fail
  then. Run the unit tests of the Pi in one process.
- Regression test: `tests/unit/test_sprint_gate.py::test_the_tests_hear_signals_also_in_a_background_job`,
  `::test_every_failed_test_is_named`.
- Evidence: physical (Pi).

### ISSUE-102 — Two checks failed because the full tests were not run after Sprint 15 commits
- Date: 2026-12-25 · Sprint/Task: S15 part 1 · Severity: low · Status: fixed
- Symptom: the first full gate of this branch failed twice: `test_layering.py` (the wall method in `bench/` imported
  `safety/` and `modules/`), and S3-names (a warning text used a word that the check refuses on this machine).
- Root cause: only the tests of the changed files were run before those commits.
- Fix: `wall_light.py` lives in `safety/`; the warning has other words. No check was made weaker.
- Regression test: the two checks themselves; `test_ir_wall.py::test_the_field_of_view_is_the_one_of_the_eye_module`.
- Evidence: synthetic (laptop gate).

### ISSUE-101 — The iris edge of a real eye is weaker than the limit, one eye gives no iris code
- Date: 2026-12-25 · Sprint/Task: S15 part 1 · Severity: high · Status: fixed
- Symptom: in the first good pictures of real eyes (red part of the light of the room, `docs/reports/p5-t5.md`, third
  session) `IrisSegmenter` found no iris circle in one eye (0 of 47 believable pupils) and in only half of the
  pictures of the other eye (46 of 91).
- Root cause: `vision/iris/segment.py` `MIN_EDGE` = 2.5 grey levels per px was set on drawn eyes. The real edge is
  1.7 to 2.7.
- Fix: `MIN_EDGE` = 1.2. Drawn eyes with weak contrast and blur: 54 of 55 right circles instead of 31, and no wrong
  circle at any limit from 2.5 to 0.7. Cost: a dark spot **without** an iris gets a circle in 150 of 600 drawn pictures
  instead of 109 (13 instead of 8 if the pupil detector must accept the spot too). Such a code is noise and does not
  match. Real eyes: 137 of 138 pupils give a code, left against right never came below 0.417.
- Regression test: `tests/unit/test_iris_core.py::test_the_weak_iris_edge_of_a_real_eye_is_found`.
- Evidence: replay of physical camera recordings (numbers only) and synthetic.

### ISSUE-100 — In wide-56 a new gain works some frames later than the code says
- Date: 2026-12-24 · Sprint/Task: S15-P4 · Severity: medium · Status: fixed in the lamp scripts; `CONTROL_DELAY_FRAMES` itself is unchanged
- Symptom (physical camera, room light): half the exposure gave 0.55 to 1.1 times the expected level. The metadata showed two gains in pictures that should have one.
- Root cause: `ControlRequest.effective_index` uses the delays that P2-T2 measured in eye-60. In wide-56 the gain comes later, so the first frames of a mean picture still had the old gain.
- Fix: `scripts/ir_position.py` and `ir_wall.py` use a frame only if its metadata has the wanted exposure and gain (`bench.ir_position.taken_with`). Other code that changes controls in wide-56 must read the metadata too.
- Regression test: `tests/unit/test_ir_position.py::test_a_frame_counts_only_with_the_exposure_and_gain_that_were_asked_for`; the simulated camera of `test_ir_wall.py` is 19 frames late
- Evidence: physical camera, room light

### ISSUE-099 — No power meter: the light of a lamp from its spot on a wall could come out too low
- Date: 2026-12-24 · Sprint/Task: S15-P4 · Severity: high (eye safety; found before it was ever used on a lamp) · Status: fixed, not measured on the real lamp yet
- Why: the user has no power meter and no laser printer. `scripts/ir_wall.py` calculates the **highest possible** light at a distance: electrical power x the share of the light that falls on the brightest place of a white wall.
- Symptom (three independent reviews of the first version, simulation and derivation): the result could be **below** the true light: two lamps lit at once 2x, other light only while the lamp is on up to 5x, a small clipped bright spot 6x and more, a current read while the board's light sensor dims the lamp (no limit), a bent grey curve or clipped colours 1.2x, an uneven wall 1.2x; and a bad result ended like a good one.
- Also found: the normal picture of the camera can not be used at all: its grey curve is bent and changes with the picture (`rpi.contrast`, `ce_enable`), and grey levels go from 16 to 235, not 0 to 255 (physical camera).
- Fix: one lamp only; at least the printed watts; a straight curve and fixed colours, checked with half the exposure (4 %); light at the border of the picture is taken off the sum; the brightest **pixels** set the exposure; a stated factor of 1.5 for wall, curve, distances and tilt; the strict reading of the retina limit decides; clear last words and exit code 4 for too much light.
- Regression test: `tests/unit/test_ir_wall.py`
- Evidence: synthetic (simulated lamp with known light); the grey curve: physical camera, room light

### ISSUE-098 — The infrared boards may be made for 3.3 V, but the set-up said 5 V
- Date: 2026-12-23 · Sprint/Task: S15-P1 · Severity: medium (heat, unknown light) · Status: fixed in the instructions, not measured
- Symptom: the sources disagree. The user's shop says "DC 3V – 5V" and up to 2 A. [The Pi Hut](https://thepihut.com/products/850nm-ir-led-modules) says 3.3 V for a similar pair, not from the Pi. [Waveshare](https://www.waveshare.com/infrared-led-board-b.htm), whose board looks the same, feeds it through the screw holes of the camera board and states no voltage.
- Why it matters: with more voltage the LED can take much more current. That means more heat and more light than expected.
- Fix: 3.3 V is allowed by every source, so the set-up now uses 3.3 V, with a current limit where possible. **The light must be measured with the same supply that is used later**; another voltage needs a new measurement.
- Also looked at (user's link, 2026-12-23): a [1 W version with a lens](https://store.ichibot.id/product/1w-high-power-850nm-night-vision-surveillance-camera-dedicated-automatic-photosensitive-module-led-infrared-light-module/). It states 1 W and 850 nm, but no light output, beam, voltage or current, so no safe distance can be calculated from it. A lens can make the middle of the beam brighter than a board with more watts.
- Regression test: n/a (hardware)
- Evidence: shop pages, read 2026-12-23; nothing measured

### ISSUE-097 — The lamp script could end without saying "switch the lamp OFF"
- Date: 2026-12-23 · Sprint/Task: S15-P1, S15-P3 (code review) · Severity: medium (no person in front, but the lamp gets hot) · Status: fixed
- Symptom (from reading the code): (1) `switch` measured "dark" without first asking for the lamp to be off. (2) If the lamp was on from the start and the picture too bright, the script stopped without a word about the lamp. (3) A lamp that the camera did not see could stay on for 90 s. (4) Waiting for dark had no end when somebody switched the room light on, and the finished measurement was lost.
- Fix: the script asks for "lamp OFF" first and treats the lamp as on until it saw it go dark; 40 s for the switch; after 60 s without darkness it says to pull the plug, and keeps the numbers with `dark_again: false`.
- Regression test: `tests/unit/test_ir_position.py::test_a_lamp_that_was_on_already_is_never_left_on`, `::test_a_room_light_after_the_measurement_does_not_lose_it`
- Evidence: synthetic

### ISSUE-096 — Ctrl+C while a recording was being written lost it
- Date: 2026-12-23 · Sprint/Task: S15-P6 (code review) · Severity: medium · Status: fixed
- Root cause: only the part with light was protected. Writing 4 s takes about 20 s on the SD card (calculated); a stop in that time left a `.partial` folder.
- Fix: the light goes off at once, the program says "Wait" and writes to the end. A second Ctrl+C changes nothing: `owned_camera()` lets only the first signal through (corrected 2026-12-25; the text said that a second one gives up).
- Regression test: `tests/replay/test_record_eye.py::test_a_stop_while_the_card_is_written_waits_for_the_recording`
- Evidence: synthetic

### ISSUE-095 — A recording without light used up day 1 or day 2
- Date: 2026-12-23 · Sprint/Task: S15-P6 (code review) · Severity: medium · Status: fixed
- Root cause: the rule for the days counted folder names, also of a recording where the lamp did not switch on.
- Fix: only the `.note` files count, and only a recording with light, written to the end, gets one.
- Regression test: `tests/replay/test_record_eye.py::test_a_recording_without_a_note_uses_up_no_day`
- Evidence: synthetic

### ISSUE-094 — With a wrong clock, day 1 and day 2 could be the same day
- Date: 2026-12-23 · Sprint/Task: S15-P6 (code review) · Severity: medium · Status: fixed
- Root cause: the Pi has no hardware clock (ISSUE-085). After a start without a network the names of day 1 could be days too old.
- Fix: `record-eye` refuses until the time service has set the clock once since the start of the Pi.
- Regression test: `tests/replay/test_record_eye.py::test_a_clock_that_nobody_confirmed_is_refused`
- Evidence: synthetic

### ISSUE-093 — The light could last longer than the recording, and the note said "good"
- Date: 2026-12-23 · Sprint/Task: S15-P6 (code review) · Severity: medium · Status: fixed
- Root cause: the recording started before the light of the day was written to the SD card, with only 0.2 s to spare. A slow card moved the light back, and the last pictures (perhaps the end of the reflex) were missing.
- Fix: the recording may take 0.6 s longer and ends right after the light. A recording that ends before the light is "not good: pictures are missing".
- Regression test: `tests/replay/test_record_eye.py::test_a_slow_card_before_the_light_loses_no_pictures`, `::test_a_recording_that_ends_before_the_light_is_not_good`
- Measured on the Pi (SD card, drawn eye, fake pin, 3 recordings): 12 to 37 ms to write the day before the light, 170 to 300 ms after it, when the lamp is off already. So 0.6 s is enough.
- Evidence: synthetic; the times are from the Pi

### ISSUE-092 — A stop at the wrong moment made the counted light of the day smaller
- Date: 2026-12-23 · Sprint/Task: S15-P5 (code review) · Severity: medium (safety limit; infrared was never on) · Status: fixed
- Symptom (from reading the code): Ctrl+C while a new pulse was being written changed the entry of the pulse **before** it, for example from 4 s to 0.5 s. Repeated, more than 5 minutes a day would have been possible.
- Root cause: "the pulse is over" always changed the newest entry.
- Fix: every pulse has its own entry, and only that one is changed.
- Regression test: `tests/unit/test_day_light.py::test_the_end_of_one_pulse_never_changes_another`, `tests/replay/test_ir_attempt.py::test_a_stop_while_the_light_is_being_counted_hides_nothing`
- Evidence: synthetic

### ISSUE-091 — A lamp that could not be switched off looked like a used-up limit
- Date: 2026-12-23 · Sprint/Task: S15-P5, P6 (code review) · Severity: medium (must be fixed before the approval; infrared was never on) · Status: fixed in software, the hardware timer is still required
- Symptom (from reading the code): when the "off" write to the pin fails, the interlock reports a fault, but the program did not read it. It could say "this recording is good" and end without an error, with the lamp still on.
- Fix: the person hears "WARNING … move your face away now and pull the plug" at once; the program ends with exit code 1 and gives no result; the light is counted at least in full, and as the whole day if nobody knows when it went off.
- **The software cannot switch off a lamp whose pin is stuck.** The hardware timer (`docs/safety/ir-exposure.md`, 5.2) is what holds then.
- Regression test: `tests/replay/test_ir_attempt.py::test_a_lamp_that_does_not_go_off_ends_the_attempt`, `::test_a_lamp_that_goes_off_late_is_counted_at_least_in_full`, `::test_the_person_hears_at_once_that_the_lamp_does_not_obey`; `tests/replay/test_record_eye.py::test_a_lamp_that_does_not_obey_ends_the_program`
- Evidence: synthetic (fake pin)

### ISSUE-090 — At the end of a pulse the program could say "limit reached" by mistake
- Date: 2026-12-23 · Sprint/Task: S15-P5 · Severity: low (never too much light, only a wrong stop) · Status: fixed
- Symptom (new test): nobody in front, two aiming pulses: the reason was `light_limit` and not `aim_timeout`.
- Root cause: a race. The pulse was over by its time, but the interlock's own thread had not switched off yet. In these few milliseconds it answers "no new pulse possible" to every question, and the program took that for a used-up limit.
- Fix: the program ends the old pulse itself before it asks for the next one (`app/live.py`, `_light_on`).
- Regression test: `tests/replay/test_ir_attempt.py::test_nobody_there_ends_in_the_dark_without_a_flash`
- Evidence: synthetic

### ISSUE-089 — The test files filled the memory of the Pi, and the gate failed
- Date: 2026-12-23 · Sprint/Task: S16, sprint gate on the Pi · Severity: medium (tests only) · Status: fixed
- Symptom (Pi): from the check `X14-attacks` on, nearly every test failed: `No space left on device`, 58 failed and 68 errors. The SD card had 21 GB free.
- Root cause: `/tmp` of the Pi is in memory (1.9 GB of the 3.8 GB). Two test files write three drawn recordings each (570 and 780 MB), pytest keeps the files of its last three runs, and the gate starts pytest many times. The new store of drawn eyes adds up to 0.5 GB.
- Also true before: the first of these test files is older than Sprint 14, so earlier gates on the Pi probably left up to 1.7 GB in memory too. Whether that has to do with the restart in ISSUE-080 is not known.
- Fix: the recordings are deleted when their test file is done; pytest keeps nothing after a good run; fewer drawings are held by the process; on the Pi the gate removes the drawings when it ends.
- Regression test: `tests/unit/test_sprint_gate.py::test_a_good_run_leaves_no_test_files_behind`, `::test_only_the_drawings_are_removed`
- Evidence: Pi (test run, drawn eyes)

### ISSUE-088 — Two tests of the screen program failed only in a long run
- Date: 2026-12-23 · Sprint/Task: S16, sprint gate · Severity: low (test only, the program was right) · Status: fixed
- Symptom: the gate said "2 failed" twice, but every test file passed when it ran alone. The gate did not say which tests failed.
- Root cause: the signed answers were made in the `parametrize` list, so when pytest starts. In a long run they are older than the limit of 10 s before the test begins, and the screen program refuses them as `stale` before it looks whose answer it is. It refused them in both cases.
- Fix: the answers are made inside the test. The gate now names the tests that failed.
- How to repeat it: wait 12 s between loading and running the tests (a `pytest_collection_finish` hook): 2 failed before, 33 passed after.
- Regression test: `tests/unit/test_screen.py::test_forged_and_foreign_answers_are_never_shown`, `tests/unit/test_sprint_gate.py::test_the_gate_names_the_tests_that_failed`
- Evidence: synthetic

### ISSUE-087 — Two photos with different pupils were a `match`
- Date: 2026-12-22 · Sprint/Task: S14-T5 (second code review) · Severity: high · Status: fixed on synthetic replay; a triggered video stays open
- Symptom: a photo of the enrolled eye, swapped 0.3 s after the flash for the same photo with a 16 % smaller pupil: `live` and `match`. Shown with a test before the fix.
- Root cause: iris, size, time and speed all fit. Nothing checked that a pupil gets smaller over many frames, not in one step.
- Fix: `jump` = the largest step between neighbouring frames as a share of the whole constriction; more than 0.4 is refused. A drawn reflex needs about 0.09 at 30 fps.
- Also fixed: one bad frame with a too small pupil made a real attempt fail (`no_reflex_frame`); the smallest pupil now uses the same running median as the reflex features.
- **Open (user decision):** a device that sees the flash and then plays a video of the enrolled eye passes all rules. The docs said this needs luck; that was wrong and is corrected. Idea to test in Sprint 15: an 850 nm filter on the lens, because screens give almost no infrared light (`docs/verify.md`).
- Regression test: `tests/replay/test_verify_flow.py::test_photos_with_a_smaller_pupil_are_refused`, `::test_one_bad_picture_does_not_spoil_a_living_eye`; `tests/unit/test_plr.py::test_two_photos_are_one_step`, `::test_a_real_reflex_takes_many_steps`
- Evidence: synthetic

### ISSUE-086 — Smaller findings of the Sprint 14/16 review
- Date: 2026-12-22 · Sprint/Task: S14, S16 (code review) · Severity: low to medium · Status: fixed, one documented
- Symptom / fix: (1) the new iris check looked at the cropped search window, so an eye whose iris reaches outside a configured `roi` was never found: it uses the whole frame now. (2) A first outline outside the picture could crash the iris check: refused now. (3) The try limit was checked only before the camera lock: checked again under the lock. (4) A closed stderr ended `verify` with a storage error, and one that nobody reads could hold the camera: the words for the person are written by a thread now, and words that do not fit are left out. (5) A docstring said there is always one `verify_result`; if the program cannot work there is none, and silence means "no decision". (6) Documented, not changed: ESC on the screen program does not stop an attempt that runs through `ssh`.
- Regression test: `tests/unit/test_iris_ring.py::test_the_roi_may_be_smaller_than_the_iris`, `::test_a_place_outside_the_picture_is_no_iris`; `tests/unit/test_pupil_detector.py::test_diagnose_and_detect_agree`
- Evidence: synthetic

### ISSUE-085 — The limit on tries could be reset
- Date: 2026-12-22 · Sprint/Task: S14-T5 (code review) · Severity: medium · Status: fixed
- Symptom: (1) any match cleared the count, so an enrolled person could give an attacker new tries without end. (2) The times came from the clock of the Pi, which has no battery: after a jump forward all tries looked old.
- Fix: a match takes back only its own try; the times count from the start of the computer, and tries from before a restart count as made at the start.
- Regression test: `tests/unit/test_tries.py::test_a_match_takes_back_only_its_own_try`, `::test_a_restart_never_gives_new_tries`, `::test_the_clock_of_the_computer_does_not_matter`
- Evidence: synthetic

### ISSUE-084 — A print pulled back after the flash was a `match`
- Date: 2026-12-22 · Sprint/Task: S14-T5 (code review) · Severity: high · Status: fixed on synthetic replay
- Symptom: a print of the enrolled eye that moves 10 % away 0.25 s after the (visible) flash gave `live` and `match`. Shown with a test before the fix. No real match was possible at any time: the liveness and limit files do not exist.
- Root cause: the pupil is measured with a fixed number of pixels per mm, and nobody compared the size of the iris before and after the flash.
- Fix: the iris must keep its size (within 5 %), and the pupil must get smaller **within its iris** by at least the calibrated minimum; else `size_changed`.
- Limit: a video or a screen that shows a real reflex at the right moment still passes this check (`docs/verify.md`, known limits).
- Regression test: `tests/replay/test_live_path.py::test_a_print_that_moves_away_after_the_flash_is_refused`, `::test_a_living_eye_that_moves_a_little_still_matches`
- Evidence: synthetic

### ISSUE-083 — The reflex of another eye counted if its pictures were bad
- Date: 2026-12-22 · Sprint/Task: S14-T5 (code review), rest of ISSUE-069 · Severity: high · Status: fixed on synthetic replay
- Symptom: a print of the enrolled eye until 0.05 or 0.1 s after the flash, then another living eye with strong reflections: `live` and `match`. Shown with a test before the fix.
- Root cause: the "same eye" check used the smallest pupil **of the good pictures**. All pictures of the second eye were bad, so the check used the print, while the reflex came from the second eye.
- Fix: the good picture must show the smallest pupil of the whole reaction (within 3 %); else `no_reflex_frame`.
- Regression test: `tests/replay/test_verify_flow.py::test_a_reflex_that_only_bad_pictures_show_is_refused`
- Evidence: synthetic

### ISSUE-082 — One attempt needs more infrared time than the limits allow
- Date: 2026-12-22 · Sprint/Task: S14-T5 · Severity: medium (blocks Sprint 15; harmless now, infrared is off) · Status: fixed on drawn eyes (S15-P5, 2026-12-23), not shown with a lamp
- Symptom (calculated): `verify` may aim for up to 20 s, waits 1.5 to 4 s and then records 4 s. The code allows infrared for at most 5 s at a time and 25 % of any minute (`safety.ir.HARD_LIMITS`), and the hardware timer in `docs/safety/ir-exposure.md` ends a pulse after 5 to 6 s. The light would go off in the middle of an attempt.
- Root cause: the limits were set before the attempt was designed.
- Proposal: do **not** raise the limits. Use one pulse to aim (at most 5 s, repeated if needed) and one pulse for the measurement: 0.5 s before + random wait of at most 2.5 s + 1.5 s after the flash = 4.5 s. That works because the liveness rules use only the first 1.5 s after the flash; the other 2.5 s are recorded for the re-dilation time, which is only reported.
- Fix (A38): built as proposed. Aim: a pulse of at most 5 s, a second one only if the measurement still fits. Dark for 1 s. Measure: one pulse of 4.5 s with the flash 0.8 to 2.75 s after the light. The light goes off at once when the eye is lost or the program ends. Every pulse also counts for the day (5 minutes in 24 hours, both eyes together, kept over a restart). No limit was changed.
- Price: the flash time is less random (range 1.95 s instead of 2.5 s), so a video that simply runs passes by luck in about 26 % of the tries instead of 20 % (`docs/verify.md`).
- Not solved: the safety phrase must be typed at a keyboard, so the screen program (which starts `verify` without one) cannot use infrared yet.
- Regression test: `tests/replay/test_ir_attempt.py` (all), `tests/unit/test_day_light.py`, `tests/unit/test_ir_interlock.py::test_the_interlock_says_how_long_to_wait_and_is_right`
- Evidence: synthetic (drawn eye, dark unless the fake lamp pin is on).

### ISSUE-081 — Old infrared trial videos show the eyes of other people
- Date: 2026-12-22 · Sprint/Task: S14-T1 · Severity: high (privacy, ethics) · Status: open (user decision)
- Symptom: the user confirmed that the 17 trial videos from 2026-12-15 in `~/iriskey-data/ir-test` on the Pi show the user **and other people**. They were recorded before the ethics approval (P6-T4) and before the exposure calculation (D3), and the files are not encrypted (made before A17).
- What was done: nobody opened them in this sprint. S14-T1 waits for the names of the files that show only the user.
- Next (user): name the files with only the user's own eye; delete the others, unless there is written consent and the supervisor agrees to keep them.
- Regression test: n/a (data handling).
- Evidence: user statement; file list only.

### ISSUE-080 — The Pi restarted by itself during the last test run
- Date: 2026-12-22 · Sprint/Task: full audit, final gate run · Severity: medium · Status: open (cause not known)
- Symptom (physical): the SSH connection dropped and the Pi started again at about 08:07, while the gate ran on it. The tests without camera had already passed; the gate and its log were lost.
- What is known: at 08:05:22 the Pi reported 79 °C and `throttled=0x80000` (soft temperature limit reached earlier, **no** low voltage). No log of the old boot exists, because the journal was only in memory then.
- Reset status (`vcgencmd get_rsts`): `1000` after this restart, `1000` after a restart at about 08:35, and `1020` after the `sudo reboot` at 21:37. So `1000` is **not** what a software restart leaves behind on this Pi. That fits my reading of the bit as a power-on reset (from memory, no source found). The restart at 08:35 therefore does not look like a `sudo reboot` either; the user's answer can mean either of the two.
- Load at that time: the audit had run three test processes at once for 11 minutes at 80–83 °C, more than before. In the last minutes only the gate was running.
- Checked afterwards: the user confirms that nobody unplugged it or switched it off. The laptop reports no battery and logged no power or network event at that time, so the mains did not fail. The Pi has no fan that the system knows of.
- The user confirms that the power supply is the official Raspberry Pi one.
- Most likely (inference, not proven): a short loss of power at the socket, the power strip, the USB-C plug or the supply. A freeze is less likely: as far as I know a software restart and the hardware watchdog use the same reset circuit, so a watchdog restart should look like `1020`. Heat alone is less likely: according to the Raspberry Pi documentation the firmware slows the processor between 80 and 85 °C to protect it.
- Damage: none found. All 8 sealed files of `s001` were read to the end and are intact, the project checkout is clean, no card errors in the kernel log.
- Next: the log is kept over a restart now (`Storage=persistent`, set by the user). After any unexpected restart read `vcgencmd get_rsts` and the end of the log with `journalctl -b -1`. The user checks the socket and the plug, and adds a heat sink or a fan before the 24 h run. Until this is solved, run at most two heavy test processes at once on the Pi.
- **New possible cause (2026-12-22, inference, not proven):** the user feeds the two 3 W infrared boards from the 5 V pin of the Pi. The seller states up to 2 A for each board, together more than the supply can give, and the boards switch on by themselves in the dark (ISSUE-036). If they were connected at 08:07, they can have pulled the voltage down. To check: were they connected that morning?
- Regression test: none (hardware)

### ISSUE-079 — Two tests failed on a busy Pi: a lost signal in a test child, and event order
- Date: 2026-12-22 · Sprint/Task: full audit, final gate run · Severity: low · Status: fixed (tests only, no program change)
- Symptom (Pi, synthetic, 3 test processes at once, 77 °C): `test_the_led_is_off_when_the_process_ends[sigterm]`: the child did not end within 10 s after SIGTERM. `test_enabled_modules_run_beside_the_camera`: a `frame_stats` event came after `module_stopped`. Both had passed in every earlier run.
- Root cause:
  - LED test: the child slept 30 s in one call. A signal that arrives in the very short moment before the call starts does not interrupt it, and Python runs the handler only when the call returns. Its files show this: started 07:39:28.38, ended 07:39:58.39. The LED itself was off after its 1 s flash (watchdog). Reproduced on the Pi with a signal that does not interrupt the sleep: one 4 s sleep ends after 4.00 s, short sleeps after 0.30 s.
  - Event order: core events have their own lane and are delivered first (documented in `docs/events.md`), so `module_stopped` can overtake a module event that is still queued. The test expected the order of delivery; the true order is in `ts_mono_ns`.
- Is the program affected? No: the runner looks for signals every 0.2 s. The supervisor waits in one long call, but Ctrl+C also ends its child and so the wait, a second Ctrl+C always works, and SIGTERM ends it at once. The example consumer already accepts the small disorder (ISSUE-064).
- Fix: the child sleeps in short steps; both tests that check the order sort by `ts_mono_ns`. The checks themselves are unchanged.
- Regression test: `tests/unit/test_plr.py::test_the_led_is_off_when_the_process_ends`, `tests/unit/test_app.py::test_enabled_modules_run_beside_the_camera`, `tests/unit/test_module_runner.py::test_a_working_module_emits_started_events_and_stopped`
- Evidence: synthetic

### ISSUE-078 — Small faults in failure paths
- Date: 2026-12-22 · Sprint/Task: full audit (F-27, F-29 to F-34, F-36) · Severity: low · Status: fixed
- Symptom and fix:
  - A second `stop()` on the reader thread (two Ctrl+C) lost the camera object. It is kept now.
  - The background file writer caught only `OSError`; any other error ended its thread and the file was sealed as complete. Every error now marks the file as broken.
  - A signal together with a failed close reported `close_failed` twice. Now once.
  - A config file that cannot be read ended with exit 1 (a bug) instead of 2 (usage).
  - A preview that ended by itself was reported only when the session ended. Now at once.
  - A still on a full card left half an image under its final name. Now both files are removed; a file that was there before is never touched.
  - The example consumer read a whole line before it checked the length. Now it reads at most 64 KiB of it.
  - Lost sensor frames were counted but never reported: `camera_stopped` now has `sensor_gaps` (new field, nothing removed).
  - A signal test left its child process running when it failed.
- Still open (accepted): a signal in the very short moment before the cleanup begins can skip closing a recording (F-28). The file is then cut off but readable with `cat --salvage`.
- Regression test: `tests/unit/test_app.py` (last section), `test_picamera2_source.py::test_two_stops_on_the_reader_thread_still_close_the_camera`, `test_background_file.py::test_any_error_in_the_writer_thread_marks_the_file_broken`, `test_sinks.py` (two `test_a_still_…`), `test_signed_events.py::test_a_line_without_an_end_is_never_read_into_memory`
- Evidence: synthetic

### ISSUE-077 — A failed camera close was reported as closed, repeated the session, and a stuck camera library was not noticed
- Date: 2026-12-22 · Sprint/Task: full audit (F-16, F-17, F-18) · Severity: medium · Status: fixed
- Symptom (reading, then shown by tests): (1) an error from `camera.close()` was dropped and the lock was freed, although the camera was not free (against A8). (2) When a finished session could not close the camera it ended with exit 3, so the supervisor started it again and recorded the same person twice. (3) The stall watchdog runs on the capture thread; if that thread never comes back from the camera library, nothing noticed.
- Fix / workaround: (1) a failed close is `CameraCloseError` and the lock is kept. (2) A session that ran to its end keeps its own exit code; `close_failed` is still emitted (**A33**, provisional). (3) The capture loop leaves a time mark on every step and the runner checks it: no step for `stall_timeout_s` + 15 s → `camera_error: unresponsive`, exit 3.
- Limit: a call that blocks the whole Python process cannot be seen from inside it. Only an outside watchdog can (proposal: `WatchdogSec` in the service, after the live wiring).
- Regression test: `tests/unit/test_picamera2_source.py::test_a_close_that_fails_is_never_reported_as_closed`; `tests/unit/test_app.py::test_a_finished_session_is_not_repeated_because_the_close_failed`, `::test_a_capture_thread_stuck_in_the_camera_library_is_noticed`
- Evidence: synthetic

### ISSUE-076 — A lost or shortened recording ended with exit 0
- Date: 2026-12-22 · Sprint/Task: full audit (F-11, F-12) · Severity: medium · Status: fixed
- Symptom: with a full card a raw burst was reported `complete: false`, but the session ended with exit 0 = success. The same for a video error found only while closing the file. `record --seconds 3600` stopped the video after `video.max_minutes` (30) and also ended with 0.
- Root cause: only the check inside the main loop looked at the video result; the burst result and the results of the cleanup were only printed.
- Fix / workaround: any burst or video that was not written completely ends the session with exit 4 (A14: storage, no restart). A video longer than `max_minutes` is refused before the camera opens (exit 2).
- Regression test: `tests/unit/test_app.py::test_a_raw_burst_that_could_not_be_written_is_a_storage_exit`, `::test_a_video_write_error_found_at_the_end_is_a_storage_exit`, `::test_a_video_longer_than_the_limit_is_refused_before_the_camera_opens`
- Evidence: synthetic

### ISSUE-075 — Eye frames in memory can reach the SD card unencrypted through swap
- Date: 2026-12-22 · Sprint/Task: full audit (F-03) · Severity: high · Status: fixed (setting changed by the user on 2026-12-22)
- Symptom: `/sys/block/zram0/backing_dev` on the Pi is `/dev/loop0`, which is the file `/var/swap` on the SD card. A system timer writes idle memory pages there 3 hours after boot and then every 24 hours. ISSUE-050 looked only at `/proc/swaps`, saw zram, and concluded "never the card". That was wrong.
- Root cause: Raspberry Pi OS Trixie sets up zram **with a write-back file** by default. `MemorySwapMax=0` in the service file does not help: this kernel starts with the memory controller off (`cgroup_disable=memory`), so systemd cannot apply it.
- Risk: raw frames, decrypted templates or the data key in plain text on the card, against A17. In the boot that was checked 0 pages had been written; earlier boots are unknown.
- Fix / workaround: user step in `docs/todo-for-user.md` (compressed RAM only, no file). Until then do not run eye sessions longer than about 2.5 hours after a boot. New gate line `S5-swap`: it **fails** on the Pi until this is done.
- Done 2026-12-22 (physical, read after the restart at 21:37): `backing_dev` is `none`, `/var/swap` is gone, the write-back timer is gone, zram is still active (2 GiB, compressed RAM). `S5-swap` is PASS, and so are the full gate (`--sprint 13`) and the 22 camera tests on the Pi (physical camera, 21:45 to 21:56). Not known: whether an earlier boot wrote pages to the old file; the free space of the card was not erased.
- Regression test: `tests/unit/test_sprint_gate.py::test_swap_that_can_reach_the_card_is_found`; the gate on the Pi
- Evidence: physical (settings read on the Pi, nothing changed)

### ISSUE-074 — Three acceptance scripts could pass without having seen anything
- Date: 2026-12-22 · Sprint/Task: full audit (F-19, F-20, F-32) · Severity: medium · Status: fixed
- Symptom (reading): `network_check.py` passed when `ss` failed or when the preview never appeared; `preview_check.py` printed the longest pause and the frame rate but never judged them, so a frozen stream passed; `recorder_acceptance.py` ignored an error in the last write, and `--keep` kept files whose key existed only in memory.
- Fix / workaround: each condition now fails the check (`--max-stall 3`, `--min-fps 10` for the preview); `--keep` is gone.
- Regression test: `tests/unit/test_network_check_script.py::test_nothing_seen_is_not_a_pass`, `tests/unit/test_preview_check.py::test_a_frozen_or_slow_stream_does_not_pass`; the recorder script needs the camera (no unit test)
- Evidence: synthetic

### ISSUE-073 — The sprint gate had holes, and one check never ended on the Pi
- Date: 2026-12-22 · Sprint/Task: full audit (F-10) · Severity: high · Status: fixed
- Symptom: X0-keys waited for ever on the Pi (25 minutes, then unblocked by hand). S4 passed with a tracked template (`.iktpl`), raw frames (`frames.y`), video (`.ts`), a key, or `é.npy`. S3 passed when the secret's line had `whitelist secret` or no space in the comment. S9 only reported INFO for a `print`. S6 did not mention UDP. The final gate did not repeat Sprints 3–7, and extras with skipped tests said PASS.
- Root cause: X0-keys opened every small file in the home folder, also the named pipe `.lgd-nfy0` that the GPIO library leaves behind. S4 listed general file types but not our own. `git ls-files` quotes names that are not plain English letters, so they matched no rule.
- Fix / workaround: regular files only; own formats and keys added to S4 and `.gitignore`; `git ls-files -z`; every spelling of the comment; S9 fails; UDP ports are listed; skipped tests give `PARTIAL`; S5 also checks the keys folder and the owner; X2-preview-port needs exit 0. A check that takes too long now fails instead of stopping the whole gate. New lines: `S3-names` (no user, host or home path in the public repo), `S5-swap` (ISSUE-075), X5-modules, X7-encrypted, X7-preview-login, X7-delete, X7-network. The final gate now runs the extras of every sprint from one table.
- Regression test: `tests/unit/test_sprint_gate.py` (section ISSUE-073), `tests/security/test_gate_planted.py` (last section)
- Evidence: synthetic; the hang was seen on the Pi

### ISSUE-072 — Eight safety and matching rules could be removed without any test failing
- Date: 2026-12-22 · Sprint/Task: full audit (F-09, F-26) · Severity: high · Status: fixed
- Symptom: 9 rules were switched off one at a time in scratch copies; 8 changes passed the tests that claim to cover them: liveness coverage, velocity and shortest latency; pupil tracking up to the flash; the iris centre in the normaliser; the glint mask; `MIN_BITS`; the bootstrap over people.
- Root cause: the tests came from the same author and the same model as the code. Most checked only that good input passes, or that one bad input fails several rules at once.
- Fix / workaround: one test per rule in which only that rule can refuse; an independent eye generator (ISSUE-071). Repeated with 15 changes (also the new rules of ISSUE-069 and ISSUE-070): all 15 are noticed. Found on the way: a perfectly flat pupil curve was reported as `invalid` instead of `not_live` (refused either way); fixed.
- Regression test: `tests/unit/test_plr.py::test_each_liveness_rule_refuses_on_its_own`, `::test_a_pupil_that_does_not_move_at_all_is_not_live`; `tests/unit/test_iris_offset.py`; `tests/unit/test_biometric_eval.py` (three `test_the_interval_grows_…`); `tests/replay/test_verify_flow.py`
- Evidence: synthetic

### ISSUE-071 — The iris circle was wrong when the pupil is not in the middle of the iris
- Date: 2026-12-22 · Sprint/Task: full audit (F-08) · Severity: high · Status: fixed on synthetic eyes
- Symptom: with a 2.5 mm pupil 0.8 mm off-centre the iris centre was up to 10 px and the radius 8 px off; the genuine distance rose from −0.02 to 0.32 (impostors start at 0.42). No test saw it: the synthetic eye was always concentric and drawn with the formula the normaliser undoes.
- Root cause: the iris centre was searched within 0.15 × **pupil** radius (2–3 px for a small pupil) on a grid without refinement. Real pupils are 0.2–0.3 mm off-centre on average (Yang 2002).
- Fix / workaround: search up to 0.15 × **iris** radius from the pupil centre, in three steps from coarse to fine. Centre and radius are now within 0.4 px, and the genuine distance is the same as with the true circles (−0.05 to −0.04). The search costs about 3 times more, once or twice per attempt, not per frame.
- Also added: `tests/fixtures/rubber_eye.py`, an eye with separate pupil and iris centres, written without the normaliser's formula.
- Regression test: `tests/unit/test_iris_offset.py` (12 pupil sizes and offsets, matching, the normaliser's use of the iris centre, glint mask, `MIN_BITS`)
- Evidence: synthetic

### ISSUE-070 — The claimed false-match rate was not shown by the data
- Date: 2026-12-22 · Sprint/Task: full audit (F-07) · Severity: high · Status: fixed (no real threshold exists yet)
- Symptom: for a target FMR of 0.001 with 3000 impostor scores the tool accepted 3 false matches, although the 95 % upper bound is then 0.0026. In 2000 simulated evaluations the true rate was above the target in 41 %. `identify` used a one-to-one threshold for a whole gallery: at 0.001 and 5 templates each about 14 % false identification with 30 people, 78 % with 300 (calculated).
- Root cause: (1) the rule of three (3/n) holds only for zero errors. (2) comparisons were counted as independent: 1710 comparisons of 20 people are 190 pairs. (3) every extra template and person adds risk, which nothing limited.
- Fix / workaround: `claim_threshold` allows only as many false matches as an exact 95 % upper bound permits, counted in pairs of people; `threshold_at_fmr` stays as a description of the data. `ThresholdSpec` refuses a target that its pairs cannot show. `verify` refuses more templates per person than the evaluation compared (`too_many_templates`); `identify` refuses a gallery whose summed risk is over 1 % (A32, provisional).
- Consequence: 20 people can show 1.6 % at best, 30 people 0.7 %, 78 people 0.1 %. With 30 enrolled people `identify` needs an evaluation with about 135 people.
- Tests changed: `test_a_demonstrable_target_gives_a_threshold_with_intervals` and `test_a_small_synthetic_run` expected the old counting; three `identify` tests used a 5 % threshold for a search.
- Regression test: `tests/unit/test_biometric_eval.py` (`test_the_upper_bound_matches_published_values`, `test_false_matches_make_a_low_claim_impossible_not_free`, `test_the_claim_is_wrong_in_at_most_one_of_twenty_evaluations`, `test_errors_are_counted_per_pair_of_people`); `tests/unit/test_templates.py` (`test_a_one_to_one_threshold_is_refused_for_a_search`, `test_more_templates_than_the_evaluation_compared_are_refused`, `test_the_two_rules_of_the_evidence_agree`)
- Evidence: synthetic

### ISSUE-069 — A print of the enrolled eye, then another living person, was a `match`
- Date: 2026-12-22 · Sprint/Task: full audit (F-05) · Severity: high · Status: fixed on synthetic replay (the random flash time of A29 is still open)
- Symptom: a print of the enrolled eye until 0.3 s or 0.1 s before the flash, or 50 ms after it, then a living impostor: `live` and `match`. A hole of 0.3 s in the frames before the flash was accepted too. ISSUE-064 calls this attack fixed; its test only swaps at 0.6 s, before the baseline.
- Root cause: the matched picture comes from before the flash and the reflex from after it, and nothing checked that both are the same eye. Tracking only compares positions. `Picamera2Source` numbers delivered frames, so frames lost by the sensor leave no gap in the numbers.
- Fix / workaround: the frame with the smallest pupil in the response (the one the constriction is measured from) must pass quality and show the same iris as the matched frame, at the same threshold; else liveness is `invalid` with `eye_changed` or `no_reflex_frame`. More than 0.12 s between two frames also makes the attempt invalid.
- Limits: a video with a reflex at the right moment still passes until the flash time is random and the live path exists. The extra check costs one more segmentation and code (about 90 ms on the Pi since the wider search of ISSUE-071, once per attempt; measured, synthetic).
- Regression test: `tests/replay/test_verify_flow.py::test_a_print_followed_by_another_live_eye_never_matches` (4 moments), `::test_frames_lost_by_the_sensor_invalidate_the_attempt`, `::test_the_pupil_must_be_tracked_from_the_matched_frame_to_the_flash`, `::test_the_reflex_needs_a_frame_good_enough_to_compare`
- Evidence: synthetic (replay of drawn eyes)

### ISSUE-068 — IR duty, rest and session limits started from zero with every new interlock
- Date: 2026-12-22 · Sprint/Task: full audit (F-06) · Severity: high · Status: fixed (no IR hardware was ever used)
- Symptom: 40 times build, pulse 5 s, close gave 199.6 s of IR in 199.6 s: 100 % duty (limit 25 %) and more than the 120 s session limit, with a fake GPIO.
- Root cause: the pulse history lived in the `IrInterlock` object, although A23 and the docstring promise limits per process. The LED controller had the same bug and was fixed in ISSUE-063; the IR code was not checked for it.
- Fix / workaround: one history per pin for the whole process. Time in which IR may have stayed on after a failed write is now counted too. A rule in the layering tests refuses `approved=`, `clock=` and `clock_ns=` (they switch checks off, for tests only) anywhere in `src/`, `scripts/` and `examples/`. A restart of the process still starts from zero: only the hardware time limit (ISSUE-059) covers that.
- Regression test: `tests/unit/test_ir_interlock.py::test_rebuilding_the_interlock_does_not_reset_the_rest_time_or_the_duty`, `::test_rebuilding_the_interlock_does_not_reset_the_session_time`, `::test_ir_that_stays_on_after_a_failed_off_write_is_counted`, `::test_a_failed_on_write_counts_until_the_off_write_works`; `tests/compat/test_layering.py::test_no_code_outside_the_tests_replaces_the_ir_approval_or_a_safety_clock`
- Evidence: synthetic

### ISSUE-067 — A stuck or dead reader of the events kept the camera or changed the exit code
- Date: 2026-12-22 · Sprint/Task: full audit (F-04, F-15) · Severity: high · Status: fixed
- Symptom: `run --seconds 5` whose stdout nobody read was still running after 35 s, camera not released; with a reader it ended after 5.9 s. A session that lost the camera after its reader had died ended with exit 120, not 3, so the supervisor did not restart it.
- Root cause: `EventWriter` wrote to stdout directly, also during cleanup, before the camera closes: a full pipe blocks that write forever. After a broken pipe Python fails again when it flushes stdout at exit and replaces the exit code with 120.
- Fix / workaround: a small writer thread on the raw file descriptor. `emit` still returns only when the event is written, but waits at most 2 s, once, for a reader that does not read; later events are queued (1024), then dropped and counted. The CLI flushes at the end (2 s at most).
- Regression test: `tests/unit/test_events.py::test_a_reader_that_stops_reading_blocks_an_event_only_for_a_short_time`, `::test_an_event_is_on_the_stream_when_emit_returns`, `::test_a_closed_reader_is_counted_and_never_raises`; `tests/unit/test_app.py::test_a_session_ends_although_nobody_reads_its_events`, `::test_a_camera_error_keeps_its_exit_code_when_the_reader_is_gone`
- Evidence: synthetic

### ISSUE-066 — The service could never start, and the offline install failed
- Date: 2026-12-22 · Sprint/Task: full audit (F-01, F-02) · Severity: high · Status: fixed (still not installed: user step)
- Symptom: the unit's command ended with `unrecognized arguments: --config`, exit 2, which the unit never retries. `pip install --no-index --no-deps -e .` ended with `No matching distribution found for setuptools>=69`.
- Root cause: `--config` is an option of the main command and must come before `run`. Without a network, pip cannot build an isolated build environment. The gate line X13-service only compared settings and never looked at the command.
- Fix / workaround: `python -m iriskey --config <file> run`; `--no-build-isolation` in the guide.
- Regression test: `tests/unit/test_deploy_files.py::test_the_service_command_is_accepted_by_the_real_command_line`, `::test_the_offline_install_never_needs_an_isolated_build`
- Evidence: synthetic (both commands run in a scratch folder); not run as a service

### ISSUE-065 — Final (Sprint 13) reviews: install would fail as written; live path not wired; open hardening items
- Date: 2026-12-21 · Sprint/Task: S13 final gate (full-codebase code + architecture review) · Severity: medium · Status: partly fixed (open items below)
- Symptom (review, code reading): (1) `docs/install-offline.md` installed a normal wheel, but `config/profiles` and the default config are found next to the source: the service would exit 2 and stay down. (2) the unit had a separate service user, but keys, data root and camera lock belong to one user. (3) `~/.local/state/iriskey` must exist before the unit starts. (4) the logrotate file covered a JSONL file nothing writes. (5) the final gate did not re-run the preview-port and Sprint 0 checks; S5 claimed an owner check that does not exist. (6) frames could reach the card through swap. Architecture: the Sprint 8–12 pieces (verify flow, gallery, stimulus, results channel, GPIO) are not wired into the runner/CLI; pupil stages still in `modules/eye` (A25); `ModuleContext` has no channel handles (A16/A27); one GPIO backend per process; HMAC shared key (A31). Low: operator signals restart under `on-failure`; lgpio needs a writable working dir (`LG_WD`); an `ExecStopPost` GPIO-low helper when GPIO is wired; a restored deleted template or a reused subject code still authenticates; `identify_result` has no `attempt_id`; `quality_passed` is a bare flag; `requirements.lock` has no hashes and only dev tools.
- Fix / workaround: (1) editable install from the checkout (`-e .`); (2) the unit and the doc say the service user is the login user who ran `init-keys`; (3) `mkdir` step in the doc; (4) logrotate marked "not used yet"; (5) Sprint 13 gate adds preview-port and Sprint 0 checks, S5 text corrected; (6) `MemorySwapMax=0`, `LG_WD=/tmp`; restart test checks camera-error codes are not prevented. Procedure: **never reuse a subject code** after `delete-subject` (A19).
- **Correction 2026-12-22 (full audit):** the install guide and the service file still failed as written (ISSUE-066), and `MemorySwapMax=0` in (6) has no effect on this Pi (ISSUE-075). The live path is still not wired; the ordered list of what blocks it is in `docs/reports/full-audit.md`, section 6.
- **2026-12-22 (Sprint 14):** the live path is wired: `iriskey enrol` and `iriskey verify` (`app/live.py`, `app/recognise.py`, A36), tested on drawn eyes with a running camera thread and a fake GPIO pin. Not yet run with a real LED, infrared light or a real eye.
- Open: ~~the live wiring (runner `verify` session under `owned_camera`, one GPIO owner, stimulus + results channel, A29/A31)~~ (done, see above), `vision/pupil` move, `ModuleContext` channels, Ed25519 events, packaged config (`importlib.resources`), hashed runtime lock, `ExecStopPost` GPIO-low helper, per-subject seal generation (restored templates), `identify_result.attempt_id`, quality as a token like liveness, `systemd-analyze security` score and 24 h soak (user).
- Regression tests: `tests/unit/test_deploy_files.py` (`MemorySwapMax`, restart codes not prevented).
- Evidence: code reading; synthetic.

### ISSUE-064 — Sprint 12 reviews: probe splice, consumer ordering and crashes, verify flow outside a module
- Date: 2026-12-21 · Sprint/Task: S12 gate (code + architecture review) · Severity: medium · Status: fixed (open items below)
- Symptom (review, code reading): (1) the probe frame could come from before the liveness window: a print shown early, then a live impostor eye, could match (splice). (2) the consumer required strictly increasing `ts_mono_ns`, but the bus delivers its two lanes out of stamp order: real events refused as stale. (3) a non-ASCII `sig` or a 5000-digit integer crashed the consumer; bad UTF-8 stopped it. (4) wall-clock freshness needs synced clocks; the Pi has no RTC. (5) the flow could not see dropped frames; events had no attempt id; `sig` changed the "envelope never changes" contract; a bad `events.key` blocked `info`/`cat`. Architecture: the flow runs per-frame CV in `app/` with the eye stages (A25/A27 not followed); HMAC is a shared key (any consumer can forge); the canonical form is Python-specific.
- Root cause: first version of the Sprint 12 code.
- Fix / workaround: (1) probe only from the 0.5 s baseline, tracked without a break up to the flash, liveness window from the probe frame; (2) duplicates by `event_id`, `ts_mono_ns` may be up to 5 s behind within a run; (3) hex-only `sig`, `ValueError` caught, decode errors replaced; (4) `--max-age 0` turns the wall check off, documented; (5) `dropped_frames` and index gaps → `invalid`; `attempt_id` and `input` in both events; optional-envelope-key rule documented; signing only for camera commands. A31 records the placement for now.
- **Correction 2026-12-22 (ISSUE-069):** fix (1) stopped only a swap before the baseline. A later swap still matched; fixed there.
- Open (before the live wiring, A31): move pupil stages to `vision/pupil` and the per-frame part into a module with the A27 channel; Ed25519 signatures; RFC 8785 canonical JSON; signing on/off visible in an event; consumer replay memory survives a restart.
- Regression tests: `tests/replay/test_verify_flow.py::test_a_print_shown_before_the_baseline_can_not_become_the_probe`, `::test_dropped_frames_invalidate_the_attempt`; `tests/unit/test_signed_events.py::test_real_bus_output_with_both_lanes_passes_the_consumer`, `::test_signature_check_refuses_non_hex`, `::test_the_consumer_refuses_forged_unsigned_stale_and_reordered_events` (junk lines).
- Evidence: synthetic (replay).

### ISSUE-063 — Sprint 11 reviews: no results channel, per-controller rate limit, sink on the watchdog thread, PLR glitch and NaN, liveness not bound to the capture
- Date: 2026-12-21 · Sprint/Task: S11 gate (code + architecture review) · Severity: high (architecture: A16 channel missing) / medium (code) · Status: fixed (open items below)
- Symptom (review, code reading): (1) A16's results channel never existed: PLR samples and stimulus onsets had no way between threads. (2) the < 3 Hz limit and caps lived in one controller: build/flash/close loops could flash fast. (3) the watchdog thread called the event sink: a blocked sink kept the LED on past its limits (the IR interlock had the same pattern). (4) one bad detection at 30 fps, or between lost frames, could fake a constriction; coverage counted delivered, not expected frames. (5) `evaluate` passed NaN features. (6) a hand-made `LivenessResult("live")` or one from another capture passed `verify_attempt`; identify had no gate; a predictable flash lets a timed video fake a reflex. Low: stimulus/IR/liveness events not in the schema; feature values shaped like an event payload; onset recorded after the write; real off time not counted; no onset offset or scale source in the calibration; float/NaN timestamps; LED stays on after kill -9 (ISSUE-059).
- Root cause: first version of the Sprint 11 code.
- Fix / workaround: (1) `core/results.py` (lanes, fifo/latest, drop counters, scalar tuples only); (2) per-pin history for the process; (3) events go to a delivery thread through a bounded queue (stimulus **and** IR), flash refused if the watchdog died; (4) raw median of 5, ≥ 25 fps, response gaps ≤ 0.12 s, coverage from the measured rate; (5) NaN/inf → `invalid`; (6) only `evaluate` makes a passing result, bound to the frame window, checked against the probe frame time; `identify_attempt`; random flash delay in A29. Low items: schema entries for `ir_*`, `stimulus_*`, `liveness_result`; `report_fields` (never events); onset before the write; real off time; `onset_offset_ns` and `scale_source`; integer timestamps; LED note in the controller.
- Open: storing stimulus onsets with a raw burst (a sealed sidecar) for offline PLR recalculation (with the live wiring, A29); the 5 s burst limit vs the 6.5 s PLR protocol (user decision, `docs/reports/p8-t3-plan.md`); one GPIO backend per process in `app/` (Sprint 12/13).
- Regression tests: `tests/unit/test_results_channel.py`; `tests/unit/test_plr.py` (`test_the_rate_limit_holds_across_rebuilt_controllers`, `test_a_blocking_event_sink_never_keeps_the_led_on`, `test_onsets_go_to_the_results_channel`, `test_nan_features_never_pass`, `test_a_hand_made_live_result_does_not_pass`, `test_a_lone_glitch_between_missing_frames_does_not_fake_a_reflex`, `test_slow_frames_or_a_gap_in_the_response_invalidate_the_attempt`, `test_timestamps_must_be_integers_and_the_offset_shifts_the_onset`); `tests/unit/test_ir_interlock.py::test_a_blocking_event_sink_never_delays_the_off`; `tests/unit/test_templates.py` (`test_a_match_is_refused_without_quality_and_liveness`, `test_identify_has_the_same_liveness_gate`).
- Evidence: synthetic.

### ISSUE-062 — Sprint 10 reviews: threshold beyond what the data shows, bootstrap crash, gallery per request, unversioned threshold, events with a distance
- Date: 2026-12-21 · Sprint/Task: S10 gate (code + architecture review) · Severity: medium · Status: fixed (open item below)
- Symptom (review, code reading): (1) `threshold_at_fmr` returned a threshold for an FMR target below 1/n impostor comparisons and reported FMR 0. (2) the subject-level bootstrap crashed on a draw with fewer than 2 genuine scores (subjects whose takes failed). (3) verify/identify decrypted every template on every request and rotated each template 17 times. (4) the threshold was a bare float, not tied to the code format or matcher settings. (5) no event schema for verify; `best_hd` (a distance) planned in events helps a hill-climbing attack. (6) one damaged or old-format template made identify raise for everyone. (7) the "never half-written" promise had no test; a crash mid-write left a torn file blocking the gallery; no fsync of the folder. Low: slow `list.index` in the bootstrap, permutation p-value at comparison level (optimistic), subject count in the script, the 64-template limit not atomic, verify of an unknown code created a folder, parser paths untested.
- Root cause: first version of the Sprint 10 code.
- Fix / workaround: (1) `demonstrable()` (target ≥ 3/n), `iris_eval.py` refuses a threshold below it, `ThresholdSpec` refuses it too; (2) such draws skipped; (3) `Gallery` (load once, packed) + `Probe` (probe rotated once, popcount on packed bytes); (4) `ThresholdSpec` with code format, `MATCHER_VERSION`, target FMR, n and report; (5) `verify_result`/`identify_result`/`gallery_error` in the event schema with decision and counts only; (6) per-subject `gallery_error`, identify skips and counts; (7) temp file + link + folder fsync, leftovers removed. Low items fixed (dict index, labelled optimistic p-value, `subjects_compared`, enrol lock, `existing_subject()` creates nothing, parser tests).
- Open: the P7-T7 operating threshold itself (needs real NIR data, `docs/todo-for-user.md`); identify time at 30 x 64 templates on the Pi not measured yet.
- Regression tests: `tests/unit/test_templates.py` (`test_a_failed_write_leaves_no_template`, `test_a_crashed_save_leaves_only_a_temp_file_that_is_ignored_and_removed`, `test_the_parser_behind_the_seal_is_strict`, `test_the_per_subject_template_limit`, `test_identify_skips_a_damaged_subject_and_says_so`, `test_an_old_format_template_marks_the_subject_stale`, `test_the_gallery_matches_like_the_plain_matcher`, `test_a_threshold_spec_is_checked`, `test_a_threshold_for_another_format_or_matcher_is_refused`, `test_looking_up_subjects_creates_no_folder`, `test_the_biometric_events_are_in_the_schema`); `tests/unit/test_biometric_eval.py` (`test_an_fmr_target_must_be_shown_by_the_data`, `test_bootstrap_survives_subjects_without_genuine_pairs`); `tests/unit/test_iris_eval_script.py`.
- Evidence: synthetic.

### ISSUE-061 — Sprint 9 reviews: template repr leaks, no code format version, raw HD favours hidden irises, segmenter range
- Date: 2026-12-21 · Sprint/Task: S9 gate (code + architecture review) · Severity: high (architecture: template contract) / medium (code) · Status: fixed (open items below)
- Symptom (review, code reading): (1) the default dataclass `repr` of `IrisCode` and `NormalizedIris` printed template bits and iris grey levels (a log line or traceback would leak biometric data); `==` raised. (2) `IrisCode` had no format version: after a parameter change old and new codes would be compared silently. (3) `IrisCode` accepted values other than 0/1, set bits under the mask, and writable arrays. (4) the raw HD minimum over shifts falls lower when few bits are compared (a mostly hidden iris looks closer). (5) segmenter radius range 1.6–5 x the pupil missed dilated (0.7) and constricted (0.17) pupils, and an end-of-range argmax was accepted. (6) iris code in `modules/` while the Sprint 12 verify flow must combine it with the eye module (modules never import each other). Low: edge strength unit, fragile bits judged on the magnitude instead of each sign, rotation test ignored the sign, numpy numbers refused, full-frame blur, script flag/doc mismatch, a gate extra with all tests skipped passed.
- Root cause: first version of the Sprint 9 code.
- Fix / workaround: (1) `repr` shows only size/usable share; `eq=False` + `same_as()`; (2) `format` field (`iris-a24-v1`), `hamming` refuses mixed formats; (3) values, mask and read-only copies checked in `__post_init__`; (4) Daugman normalisation, `MatchResult` = `hd_norm`, `hd`, `shift`, `common_bits`, `max_shift`, `format`; (5) range 1.35–7, ends rejected, search on a crop; (6) moved to `src/iriskey/vision/iris` (A25). Low items all fixed (gate: an extra needs at least one passed test).
- Open: moving the pupil stages to `vision/pupil` (Sprint 12, A25); iris time on the Pi not measured yet (A25: only selected frames).
- Regression tests: `tests/unit/test_iris_core.py::test_templates_never_show_values_in_repr_and_compare_safely`, `::test_iris_code_validates_values_and_freezes_its_arrays`, `::test_codes_of_different_formats_are_never_compared`, `::test_fewer_compared_bits_do_not_make_an_impostor_look_closer`, `::test_numpy_numbers_are_accepted_for_the_pupil`, `::test_normalize_refuses_impossible_circles`, `::test_iris_circle_matches_the_ground_truth` (dilated and constricted cases), `::test_rotation_is_found_by_the_shift_search` (sign); `tests/unit/test_sprint_gate.py::test_an_extra_whose_tests_are_all_skipped_fails`.
- Evidence: synthetic.

### ISSUE-060 — Sprint 8 reviews: interlock could be built around the checks; shared pin list; self-approved document; events under the lock
- Date: 2026-12-21 · Sprint/Task: S8 gate (code + architecture review) · Severity: high (safety design; no IR hardware connected) · Status: fixed (open items below)
- Symptom (review, code reading): (1) `IrInterlock(GpioOutput(...))` + `arm(ARM_PHRASE)` switched IR on with no config, hardware flag or document. (2) one allow-list {17, 27} for every role: `ir.pin: 27` was accepted and the LED code could claim the IR pin. (3) the same user who edits the config could add a document with `Status: approved` and its hash; the status regex accepted `approved-pending`. (4) a failed off write tripped the interlock but reported `ir_off`, stopped the watchdog and never retried. (5) the state became `on` after the write, so an interrupt right after the write left IR on with no deadline. (6) events ran under the lock (a slow sink stalled the watchdog). Medium/low: no session cap; heartbeat from any thread; leaked pin claim on a failed build; two outputs on one pin; atexit registered at import; template asked for a single-pulse exposure time; ISSUE-036 boards not mentioned; consent text over-claimed; `ir.enabled` accepted though nothing drives IR; inline S3 pragmas not watched; A22/A23 missing.
- Root cause: first version of the Sprint 8 safety code.
- Fix / workaround: (1) private approval token: only `build_ir_interlock` can build one; (2) `IR_ENABLE_PINS`={17}, `STIMULUS_PINS`={27}, one claim per pin per process, compat test: only `safety/` (and `stimulus/`) build outputs, only `app/` the lgpio backend, `ARM_PHRASE` only in `safety/`/`app/`; (3) approved hashes pinned in code (`APPROVED_EXPOSURE_SHA256`, empty), strict status line with date and names, no placeholders, gate X8-docs fails on uncommitted `docs/safety`; (4) `ir_fault` event, the watchdog keeps retrying off, `on_fault` asks the app to exit; (5) state, deadline set before the write, `BaseException` undoes it; (6) events queued and delivered outside the lock. Plus: `max_session_s` (120 s), only the arming thread may pulse/heartbeat, claim released on a failed build, atexit on the first interlock, template and consent text fixed, runner refuses `ir.enabled`, S3 fails on pragmas outside `pyproject.toml`, A22/A23 added.
- Open: the hardware time limit (ISSUE-059, P6-T2); IR events join the versioned schema when `app/` wires IR (Sprint 12); a single GPIO owner in `app/` for both roles (Sprint 11/12).
- Regression tests: `tests/unit/test_ir_interlock.py` (`test_the_interlock_can_not_be_built_around_the_checks`, `test_each_role_has_its_own_pins`, `test_a_pin_is_claimed_once_per_process`, `test_the_document_hash_must_be_approved_in_the_code`, `test_an_unapproved_document_is_refused`, `test_a_gpio_error_on_off_trips_reports_a_fault_and_keeps_retrying`, `test_a_gpio_error_on_the_on_write_trips_and_ends_low`, `test_an_interrupt_right_after_the_on_write_leaves_ir_off`, `test_events_are_delivered_outside_the_lock`, `test_only_the_arming_thread_may_pulse_or_keep_ir_alive`, `test_the_session_cap_limits_the_total_on_time`, `test_an_early_off_counts_only_the_real_on_time_and_old_pulses_leave_the_window`, `test_a_failed_build_never_leaves_the_pin_claimed`); `tests/compat/test_layering.py::test_gpio_outputs_are_built_only_by_their_role_owners`; `tests/unit/test_app.py::test_ir_enabled_in_the_config_is_refused_until_the_runner_drives_it`.
- Evidence: synthetic.

### ISSUE-059 — GPIO lines keep their last level after the process dies (`persist_gpio_outputs = Y`)
- Date: 2026-12-21 · Sprint/Task: S8 (code review question, checked on the Pi) · Severity: high (IR safety) · Status: open (hardware requirement, user decision)
- Symptom (physical Pi, read-only check): `/sys/module/pinctrl_bcm2835/parameters/persist_gpio_outputs` = `Y` (kernel 6.18.65+rpt-rpi-v8). With this, a GPIO line freed by a dead process keeps driving its last level; the reset pull-down does not take over.
- Root cause: Raspberry Pi kernel option (default on this image).
- Fix / workaround: the software cannot act after SIGKILL or a freeze, so the IR driver needs a **hardware time limit** (AC-coupled enable or a retriggerable one-shot; required in `docs/safety/ir-exposure.md` section 4, A22). Optional and needing approval: `pinctrl_bcm2835.persist_gpio_outputs=n` on the kernel command line. User check with a visible LED: `kill -9` during a pulse (`docs/todo-for-user.md`).
- The same holds for the visible PLR LED (BCM 27): after `kill -9` during a flash it stays on; use a driver with a hardware time limit for it too (Sprint 11 review).
- Regression test: n/a (kernel/hardware); the exposure template requires the measured time limit.
- Evidence: physical (Pi configuration).

### ISSUE-058 — Secret scan (S3): a false positive in a committed report; a fake key literal pushed in a test
- Date: 2026-12-21 · Sprint/Task: S8 gate · Severity: low (no real secret) · Status: fixed
- Symptom (laptop gate): S3 FAIL on `docs/reports/sprint-7.md:15 Secret Keyword` (tree and history). While adding a regression test, the AWS documentation example key (ends in `EXAMPLEKEY`, public, not a real key) was committed and pushed as a literal in `tests/unit/test_sprint_gate.py`, and the first allow-list lines were flagged too: S3 FAIL on history.
- Root cause: detect-secrets' keyword plugin matched the file name `core/layout.py` after `secret_file.py` (the Sprint 7 report was written after the Sprint 7 gate ran). History cannot be rewritten (project rule), so a flagged line stays flagged for ever. The test literal was my mistake: earlier planted-secret tests build their values at run time.
- Fix / workaround: `[tool.iriskey.gate] allowed_secret_hashes` in `pyproject.toml`: reviewed `hashed_secret` values (SHA-1 of the match, stable in tree and history), each with a comment; every line of that list carries the detect-secrets inline allowlist pragma. The test now builds the fake key at run time. No real secret was involved; nothing to rotate.
- Regression test: `tests/unit/test_sprint_gate.py::test_reviewed_false_positives_are_allowed_by_hash` (an allowed hash is skipped; other secrets are still found).
- Evidence: synthetic (laptop gate).

### ISSUE-057 — Sprint 7 follow-up reviews: AE across requests, diagnose vs detect, ROI checks, scratch cleanup
- Date: 2026-12-21 · Sprint/Task: S7 follow-up (code + architecture review) · Severity: medium · Status: fixed (low items below)
- Symptom (review, code reading): (1) a lone `ExposureTime` after AE was switched on (or with `eye-60-auto`) passed, was ignored by libcamera and still reported an effective frame. (2) `diagnose()` ran stages 2-4 on the full frame, `detect()` on the cropped region: `eye_diagnose.py` could disagree with the module near the ROI edge. (3) a half-set or too-small ROI was found only at `open()` (reported as a bare `ValueError`), an ROI outside the frame silently found nothing. (4) `eye_analysis`/`eye_diagnose` could use settings the module refuses. (5) the `--measure-burst` scratch folder (a sealed burst outside every subject) stayed in the data root when anything failed. (6) A20 did not say where AE may be used (AE reacts to the PLR stimulus). Low: `window_candidates`/`max_candidates` unchecked; the tracker window and hint ignored the ROI; a resize mapped back with a slightly wrong factor; refine lowered the core level (contrast overstated); `AwbEnable` allowed with no use; AE delay looked measured; module version not bumped; stale comments.
- Root cause: first version of the follow-up code.
- Fix / workaround: (1) `Picamera2Source` tracks the AE state across requests; (2) one `_search()` path for both, results shifted to frame pixels; (3) `roi_from()` checks all-0 or a full box ≥ 24 px at settings load (`ModuleError`), `open()` refuses an ROI outside the frame; (4) `make_detector()` runs `check_settings` and both scripts use it, `make_tracker()` shared; (5) `main()` removes the scratch folder in `finally`; (6) A20 scope added. Low items: validated ints ≥ 1, window and hint clipped to the ROI, crop to a multiple of the factor before resizing, contrast measured at the scored place, `AwbEnable` removed, `ControlRequest.estimated`, `eye` module version 0.2, comments fixed. Open (low, accepted): the stage API (`candidates`, `first_ellipse`, `fit_rays`) is public for diagnosis; treat it as provisional until IR tuning.
- Regression tests: `tests/unit/test_picamera2_source.py::test_manual_exposure_while_auto_exposure_is_on_is_refused_across_requests`; `tests/unit/test_pupil_detector.py::test_diagnose_and_detect_agree`, `::test_the_roi_limits_the_tracker_window_and_the_hint`, `::test_max_candidates_is_validated`; `tests/unit/test_eye_module.py::test_a_bad_roi_is_refused_when_the_settings_load`, `::test_a_roi_outside_the_frame_is_refused_at_open`, `::test_make_detector_checks_settings_like_the_module`; `tests/unit/test_eye_tracking.py::test_tracker_search_parameters_are_validated`; `tests/unit/test_eye_capture_script.py::test_the_measure_scratch_folder_is_removed_when_the_session_fails`; `tests/unit/test_controls.py::test_a_request_with_an_unmeasured_switch_is_marked_estimated`.
- Evidence: synthetic.

### ISSUE-056 — Pupil search on a missed frame is over the D20 time budget on the Pi (real eye)
- Date: 2026-12-21 · Sprint/Task: S7 follow-up (detector) · Severity: medium · Status: open
- Symptom (replay of the 4 real-eye bursts on the Pi): frames where the pupil is not found cost 20–45 ms (p95 31–49 ms); found frames 3–5 ms. D20 budget: p95 < 8 ms. Synthetic on the Pi: candidate search ~5 ms, a whole-frame `detect` on noise ~6.5 ms.
- Root cause: a missed frame runs the hint, the window search and (every 2nd missed frame during a blink, every frame once lost) the whole-frame search, each with up to 3 candidates; each candidate that passes the contrast rule costs a first ellipse and a ray fit (~4 ms each on the Pi, mostly numpy overhead). On the real eye in visible light many candidates pass the contrast rule but fail the ray fit (weak edges).
- Fix / workaround so far: uint8 search (18 → 5 ms), larger scales on a reduced image, full search rationed during a blink (`full_search_every=2`), measured trade-off (every 4th: lower found rate). Options left: cheaper rejection before the ray fit, a whole-frame search at a lower rate when lost (e.g. every 3rd frame), or accept skipped frames (the module runner's `latest` queue drops frames, the camera never waits). Re-measure under IR (Sprint 8): with real contrast far fewer candidates reach the ray fit.
- 2026-12-22 (S14-T2): the quick iris check (0.2 ms on the laptop) now comes before the ray fit, so a false place no longer costs a ray fit, but more places are tried (8, before 3). Laptop, one process, scene without an eye: about 11 to 12 ms per frame, before about 10 ms. **Pi (replay of the 4 real bursts): 48 to 65 ms per missed frame, before 22 to 26 ms**; drawn scenes without an eye 47 ms, with an eye 19 to 20 ms. Accepted for now: right finds matter more than speed, aiming uses only the newest picture, and the measurement queue holds more than 2 s. Next, if a live run needs it: search the whole picture at a lower rate, or fewer places.
- Regression test: `tests/unit/test_eye_tracking.py::test_a_blink_searches_the_whole_frame_only_every_nth_missed_frame` (the rationing); timing is measured on the Pi, not in unit tests.
- Evidence: replay of physical camera recordings (timing only), synthetic.

### ISSUE-055 — Small Sprint 7 follow-up findings: ray stage crash, imx708 lowest gain
- Date: 2026-12-21 · Sprint/Task: S7 follow-up · Severity: medium (crash) · Status: fixed
- Symptom: (1) replay of a real-eye burst on the Pi crashed: `cv2.error ... !_src.empty() in function 'GaussianBlur'` in `PupilDetector._rays` (window search). (2) hw test: manual `AnalogueGain` 1.0 read back as 1.12.
- Root cause: (1) a first ellipse fitted to a dark blob in the window had its centre outside the image, so the ray region was empty (no check; existed since Sprint 6, the new search reached it). (2) the imx708's lowest analogue gain is about 1.12; libcamera clamps.
- Fix / workaround: (1) `_rays` returns None for a non-finite value or a centre outside the image. (2) the hw test uses gain 2.0 (noted in the test).
- Regression test: `tests/unit/test_pupil_detector.py::test_a_first_ellipse_outside_the_image_gives_none`; `tests/hw/test_auto_exposure_camera.py`.
- Evidence: replay of physical camera recordings (crash), physical camera (gain).

### ISSUE-054 — Sprint 7 final reviews: capture-tool labels, relative paths, a results file outside the data dir, copied layout names
- Date: 2026-12-21 · Sprint/Task: S7 gate (code + architecture review) · Severity: medium · Status: fixed (2 low items accepted, below)
- Symptom (review, code reading): (1) `eye_capture.py` wrote the exposure/gain at the end of the session for every burst, not the values used for each (P5-T5 evidence mislabelled if keys were pressed between bursts; in the real session all 4 bursts used 16 ms / gain 8, so the report is right). (2) `context_for` used the path as given: `cat video.ts` run inside the subject folder gave a false "changed or moved" error. (3) the layout names (`subjects`, `frames.y`, `frames.jsonl`, `.partial`) were copied in three modules; a rename would silently drop the subject from every seal. (4) `eye_capture.py` stopped on a `.partial` burst or a refused burst; closing the window with X reopened it. (5) the scripts read the key without `check_keys_dir()`; `bench/media.py` could leave ffprobe as a zombie after a sealed-file error.
- Root cause: P5-T5 tools written fast during the session.
- Fix / workaround: (1) the settings are stored per burst when R is pressed; (2) `context_for` uses the absolute path (lexical); (3) `core/layout.py` holds the names, used by `recording`, `datadir`, `sealed`; (4) per-burst `salvage` and error handling, window close ends the session; (5) `check_keys_dir()` in `eye_analysis` (without `--key-file`) and `eye_diagnose`; ffprobe is always waited for (stdin closed, so it ends by itself; runtime code kills nothing, gate X1).
- Accepted (low): the per-subject results file `~/iriskey-eye-<code>-<time>-results.jsonl` (numbers only, now 0600) is outside the data dir, so `delete-subject` does not remove it: delete it by hand with the subject's data. Logins in progress share `PENDING_LIMIT` = 4: a local process (or a LAN peer with `allow_lan`) holding 4 silent connections blocks new logins for ~3 s at a time (no data exposed; viewers already watching continue). `eye_diagnose.py` uses detector internals and has no test (a diagnostic tool; since the Sprint 7 follow-up it uses the public `diagnose()` and has `tests/unit/test_eye_diagnose_script.py`).
- Regression tests: `tests/unit/test_sealed.py::test_context_for_a_relative_path_is_the_same`; `tests/unit/test_encryption_at_rest.py::test_a_recording_moved_to_another_subject_is_refused` (now built through `DataDir` and asserts the context).
- Evidence: synthetic.

### ISSUE-053 — Real eye (visible light): pupil not found; preview too dark; frames lost with the live window
- Date: 2026-12-21 · Sprint/Task: S7/P5-T5 · Severity: high (for eye tracking on humans) · Status: open (needs a decision: IR in Sprint 8, detector ROI/local contrast)
- Symptom (replay of physical camera recordings, user's own eye, room light, `docs/reports/p5-t5.md`): the shipped detector found the pupil in 0–2 % of frames. The first preview (eye-60 exposure 4 ms, gain 2, over VLC/TCP) was almost black. With the live OpenCV window open, capture delivered ~48 of 60 fps (~50 gaps per 5 s).
- Root cause: (1) the coarse search takes the darkest spot of the whole frame, which was a shadow at the top edge, not the pupil (synthetic eyes had even skin around the eye); (2) under visible light the pupil is only ~11–22 grey levels darker than this dark iris (`MIN_CONTRAST` 25; synthetic ~70), and pupil edges are weak (coverage 0.49–0.65 even when found); (3) under-exposure: median 37–74 at 16 ms / gain 8, the most 60 fps allows; (4) the window's CPU/GIL cost.
- Fix / workaround: `scripts/eye_capture.py` (window on the Pi screen, start 16 ms / gain 8, brightness keys) replaced the VLC preview for aiming. Detection: not fixed; recommendations in the report (IR in Sprint 8; eye ROI or local-contrast candidate; relative threshold; eye-30 profile for visible tests; lighter window).
- Follow-up 2026-12-21 (branch `sprint7/p6-followups`): (1) local-contrast eye-region search + optional ROI, contrast relative to the local surround: found on the same 4 bursts 2/0/0/0 % → 29/85/99/49 % (replay, final code; "found" is not verified correct, see `docs/reports/p5-t5.md`). (3) auto exposure: profile `eye-60-auto` (AE on, lens 7.74), key A in `eye_capture.py`, per-burst exposure/gain from the metadata. (4) window shows every 3rd frame: 0 frames lost with a burst recording vs 11 % with every frame (physical camera, no person). Still open: visible-light contrast and weak edges (IR, Sprint 8), time on missed frames (ISSUE-056), a new recording with auto exposure (user).
- **Correction 2026-12-22 (full audit, replay on the Pi, numbers only):** the finds are mostly **wrong**. The size jumps by an impossible amount in 87/65/53/76 % of the neighbouring frames, the median size differs between clips of the same eye (113/105/29/132 px), a second method agrees in 0/60/0/18 %, and the iris edge is found in 0 %. These recordings do not show that pupil tracking works on a real eye.
- **2026-12-22 (S14-T2, synthetic):** the detector now asks for an iris around the pupil. Drawn hard scenes with known truth: wrong finds 102 → 1 of 200 (infrared), 122 → 4 (visible), 151 → 1 (no eye); `docs/reports/s14-t2.md`, `tests/unit/test_iris_ring.py`. Replay of the 4 real bursts (visible light): "found" went from 62 to 4 of 164 frames; 11 of the 15 old neighbouring pairs were impossible. Still open: a real eye under infrared.
- Regression test: `tests/unit/test_pupil_detector.py::test_dark_hair_at_the_frame_edge_does_not_hide_the_pupil`, `::test_shadowed_corners_and_hair_with_a_low_contrast_eye`, `::test_the_contrast_rule_is_relative_to_the_surround`, `::test_a_configured_roi_ignores_a_dark_spot_outside_it`; `tests/unit/test_eye_capture_script.py::test_capture_gaps_count_frames_the_sensor_made_but_the_capture_lost`.
- Evidence: replay of physical camera recordings (numbers only; images never left the Pi).

### ISSUE-052 — Sprint 7 reviews: sealed files not tied to their place; plain fallback; smaller gaps
- Date: 2026-12-21 · Sprint/Task: S7 (code + architecture review) · Severity: medium · Status: fixed (2 low items open, below)
- Symptom (review, code reading; synthetic regression tests): (1) a sealed file was not bound to its subject, recording or role, so with write access to the card a file could be moved to another subject's folder, or `frames.y` swapped between recordings, and still pass authentication (wrong person, wrong deletion scope). (2) With a key given, a file that was not sealed was read as plaintext, so a crafted plain file could replace a sealed one. (3) Encryption was opt-in: any new `DataDir(root)` without a key wrote plaintext silently. (4) `init-keys` and `cat` skipped the "keys outside the data dir and the repo" check. Low: `SealedWriter` could seal again under a used nonce after a write error; the sealed video used a buffered stream that could flush after its fd was closed; a delete that failed part-way showed only a generic error; logins in progress took the preview's viewer slots (2 idle connections blocked real viewers); the proxy had no send timeout; `cat ... > out` wrote plaintext to a file; `encrypted=True` was a constant in the event; `network_check` ignored `--config`; the ffprobe-on-a-pipe code was copied twice and called `communicate()` on a closed pipe (made the two Pi recorder tests fail, physical camera).
- Root cause: first version of S7-T1..T3.
- Fix / workaround: (1) `core.sealed.context_for(path)` (subject, recording, file name) goes into the HKDF info and every tag; renaming or moving a sealed file makes it unreadable (A17 updated). (2) `reader_for` refuses unsealed files when a key is given. (3) `DataDir` needs a key unless `allow_plaintext=True` (tests with synthetic data, the delete command). (4) `AppConfig.check_keys_dir()` used by runner, `init-keys`, `cat` (also refuses a folder under any `.git`). Low items: writer fails closed (`abort`), unbuffered raw stream for sealed video, `DataDirError("deletion incomplete: N files remain")`, `PENDING_LIMIT` logins on top of the viewer slots (OK sent only with a free slot), proxy timeout + note, `cat` refuses a regular file, `encrypted=data.encrypted`, `network_check` passes `--config`, `bench/media.count_video_packets`. Secret files moved to stdlib-only `core/secret_file.py`.
- Open (low): `scripts/eye_analysis.py` repeats `EyePipeline.process` (keep in step until a per-frame results hook exists, A16; since the Sprint 7 follow-up both build the detector with `modules.eye.make_detector`, and `eye_diagnose.py` uses the public `PupilDetector.diagnose()`, ISSUE-054 low items done); `--subject` is checked to need a recording, but "no `--subject` = non-human only" stays a procedure.
- Regression tests: `tests/unit/test_encryption_at_rest.py::test_a_frames_file_swapped_between_recordings_is_refused`, `::test_a_recording_moved_to_another_subject_is_refused`, `::test_index_and_frames_files_can_not_swap_roles`, `::test_a_plain_file_is_refused_when_a_key_is_given`, `::test_a_data_dir_without_a_key_is_refused_unless_asked`; `tests/unit/test_sealed.py::test_a_different_context_fails`, `::test_a_writer_is_broken_after_a_write_error`, `::test_short_raw_writes_are_completed`; `tests/unit/test_keys_app.py::test_cli_init_keys_refuses_a_keys_dir_inside_the_data_dir`, `::test_cli_cat_never_writes_plaintext_into_a_file`; `tests/unit/test_subject_data.py::test_a_delete_that_fails_partway_says_so`; `tests/unit/test_preview_auth.py::test_idle_connections_never_block_a_real_viewer`, `::test_too_many_logins_in_progress_are_refused_at_once`.
- Evidence: synthetic (physical camera for the ffprobe pipe failure).

### ISSUE-051 — `delete-subject` can run while a supervisor waits to restart its child
- Date: 2026-12-21 · Sprint/Task: S7/S7-T3 (code review) · Severity: low · Status: workaround (procedure)
- Symptom (review): the camera lock is free during the supervisor's restart back-off, so a deletion goes ahead; the restarted child (`--subject s001`) then creates the folder again and records on.
- Root cause: the supervisor holds no lock of its own.
- Fix / workaround: documented: stop the supervisor (Ctrl+C) before `delete-subject`. A supervisor lock is for the service work (P10-T1).
- Regression test: n/a (procedure).
- Evidence: code reading.

### ISSUE-050 — Plaintext frames can still reach the SD card through swap or a core dump
- Date: 2026-12-21 · Sprint/Task: S7/S7-T1 · Severity: medium · Status: workaround (checked: not present on this Pi)
- Symptom (design review, no observation): S7-T1 seals every file the app writes, but frames held in RAM (a raw burst queue is up to 1 GiB) can be paged out to swap or written into a core dump. If the Pi swaps to a file or partition on the SD card, plaintext pixels land on the card outside `~/iriskey-data`.
- Root cause: OS memory management; not controlled by IrisKey code.
- Fix / workaround (proposed, not done): check the Pi's swap setup (`swapon --show`; Trixie may use zram, which stays in RAM); if a disk swap exists, disable it or encrypt it, and set `ulimit -c 0` / systemd `LimitCORE=0` for the service (P10-T1). Needs the user's approval (system change).
- **Correction 2026-12-22 (ISSUE-075):** "never the card" below is wrong. The zram device writes idle pages back to `/var/swap` on the card, 3 hours after boot and then daily. Status is **open** there.
- Checked 2026-12-21 (physical): `/proc/swaps` shows only `/dev/zram0` (compressed RAM, never the card); `ulimit -c` is 0 and `core_pattern` is `core` (no dumps by default). Re-check after OS changes and in P10-T1 (`LimitCORE=0`).
- Regression test: n/a (system configuration); the Sprint 7 gate records the swap state.
- Evidence: physical (Pi configuration).

### ISSUE-049 — Sprint 6 review: pupil at the frame edge mismeasured; search cost while the eye is away
- Date: 2026-12-21 · Sprint/Task: S6 (code review) · Severity: medium · Status: fixed
- Symptom (review; reproduced synthetic): a pupil cut by the bottom of the frame (centre 12 px above it) was reported as a 74 x 57 px ellipse (true 56 px) with coverage 0.82, so not flagged `occluded`: rays leaving the frame read the replicated border row (`BORDER_REPLICATE`) and gave false edge points. After a loss the tracker kept the old window, so every frame with no eye ran up to three searches (hint, window, full frame) and could lock onto a dark spot near the old position. A hint 25 px off gave a centre 0.65 px off (rays from an off-centre start).
- Fix / workaround: rays whose edge or outside window leave the frame are rejected (coverage drops, the frame is flagged `occluded`); a non-finite ellipse gives None; after a loss (`lost`) the tracker forgets its window; a hinted fit that moved > 1 px is refined once from the new centre. Low items also fixed: occluded frames are left out of the summary diameters; the quality state is reported again after `pupil_lost`; docs say blink durations include up to one frame and that `SensorTimestamp` must increase. Open (low): a frame width other than 1536/2304/4608 with no context makes the module fail (clear `ValueError`), acceptable until replays of cropped recordings exist.
- Regression tests: `tests/unit/test_pupil_detector.py::test_a_pupil_cut_by_the_frame_edge_is_flagged_not_mismeasured`, `::test_a_far_hint_still_finds_the_pupil`, `::test_black_and_saturated_frames_give_none`; `tests/unit/test_eye_tracking.py::test_after_a_loss_the_old_window_is_forgotten`.
- Evidence: synthetic.

### ISSUE-048 — SIGKILL of a streaming camera process can wedge the ISP driver until reboot
- Date: 2026-12-20 · Sprint/Task: S5 gate (Pi) · Severity: high (Pi needs a reboot) · Status: workaround
- Symptom (physical camera, Sprint 5 gate, second run): 9 failed / 6 errors, every camera test "busy"; a test child process (camera holder) stayed as a zombie with its `CameraManager` thread in state D. Kernel: `task:CameraManager state:D … vb2_wait_for_all_buffers ← bcm2835_isp_node_stop_streaming ← vb2_core_queue_release ← v4l2_release ← do_exit ← get_signal`. A later `rpicam-hello` and pytest also hung in state D. The first gate run the same evening passed (910 tests).
- Root cause: kernel driver (`bcm2835_isp` / videobuf2): when a process that is streaming is killed, the release path waits for ISP buffers that never come back. Intermittent. Triggered by `tests/hw/test_camera_ownership.py::test_ten_open_read_kill_cycles_never_report_busy`, which sends SIGKILL to a camera holder mid-stream (3 times per run). Not caused by IrisKey code (the process was SIGKILLed); a process in state D cannot be killed: only a reboot frees the camera.
- Fix / workaround: SIGKILL cycles are opt-in (`IRISKEY_HW_SIGKILL=1`, run right after a reboot); the routine gate uses SIGINT/SIGTERM only (both close the camera cleanly through `owned_camera`). The service (P10-T1) must never stop the camera with SIGKILL (`KillMode`/`TimeoutStopSec` long enough for a clean close, A14). Report upstream if it repeats.
- Regression test: n/a (kernel driver); the opt-in test above documents it.
- Evidence: physical camera.

### ISSUE-047 — Sprint 5 gate review: module/event robustness gaps
- Date: 2026-12-20 · Sprint/Task: S5/P4-T2, P4-T3 (code + architecture review) · Severity: medium · Status: fixed (L2, arch 7–9 open, see below)
- Symptom (review, code reading; synthetic regression tests):
  - M1: `ModuleRunner._publish` checked `event_type in manifest.emits` outside any `try`: an unhashable `event_type` (or a payload whose `items()` raises) killed the module thread with no `module_failed`.
  - M2: integers of any size passed the schema: a 2048-bit IrisCode packed into one int would leave in an event.
  - M3/L1: `EventBus.close()` used a blocking `put()`: with a stuck sink (a supervisor not reading stdout) it blocked forever after `begin_cleanup()`, so the camera was never released; on a join timeout the sinks were closed under the writer.
  - L3: a module hung at shutdown made `stop()` return with neither `module_failed` nor `module_stopped`.
  - L4: watchdog/worker race on `_busy_since`: results published around a `hang` for a call that finished.
  - Architecture: lifecycle events shared one drop-new queue with module data events (a chatty module could push out `module_failed`); every new module event type needed an edit of core `EVENT_FIELDS` (breaks the P4-T4 rule); modules could import each other; no start hook with stream facts.
- Fix / workaround: `_publish` fully guarded; ints limited to 64 bits; EventBus rewritten with two lanes (core lifecycle/error events first, never behind data; module data events bounded, drop-new) and a `close(timeout)` that never blocks (left-over events counted in `lost_on_close`, sinks left open if the writer is stuck); `stop()` reports a shutdown hang as `module_failed: hang`; `_busy_since` and `failed` checked under one lock. Modules declare `emits = {event: fields}` in their manifest; the runner registers them on the bus (`EventBus.register`, core names refused); `frame_stats` moved out of core. `VisionModule.open(ModuleContext)` (size, fps, profile, calibration numbers). Compatibility test forbids imports between modules (helpers only in `modules/_common/`).
- Open: L2 (drops after close are counted in `dropped_after_close` but not reported in an event); arch 7 (fifo backlog/drop events for PLR, Sprint 11), arch 8 (LED stimulus port, Sprint 11), arch 9 (per-frame payloads carry `frame_index`/`sensor_ts_ns` by convention, docs/events.md).
- Regression tests: `tests/unit/test_module_runner.py::test_a_malformed_event_object_fails_the_module_instead_of_killing_the_thread`, `::test_module_failed_survives_a_flood_of_module_events`, `::test_open_gets_the_stream_context_before_frames`, `::test_a_module_that_hangs_during_stop_is_reported`; `tests/unit/test_events.py::test_huge_integers_are_refused`, `::test_close_never_blocks_on_a_stuck_sink`, `::test_module_event_types_are_registered_on_the_bus`; `tests/compat/test_module_compat.py::test_modules_do_not_import_each_other`.
- Evidence: synthetic.

### ISSUE-046 — `focus_distance.py` noticed a dead camera only after a long wait
- Date: 2026-12-20 · Sprint/Task: S3/P2-T3 (Sprint 3–4 gate review) · Severity: low · Status: fixed
- Symptom (review, code reading): `_Levels.collect()` set its deadline from the absolute frame index (`(first_index + count) / fps + 5` s), and never checked the capture loop: late in a sweep (index ~2000) a failed camera was noticed after ~40 s, with the camera still owned.
- Root cause: deadline counted from frame 0, not from now.
- Fix / workaround: deadline = frames still to come / fps + 5 s from now; the wait wakes every 0.5 s and stops when `manager.running` is false.
- Regression test: `tests/unit/test_focus_distance_script.py::test_collect_stops_waiting_when_the_capture_loop_ended`.
- Evidence: synthetic.

### ISSUE-045 — Workload end latency reported even when the clocks differ
- Date: 2026-12-20 · Sprint/Task: S4/P3-T1 (Sprint 3–4 gate review) · Severity: low · Status: fixed
- Symptom (review): `frame_timing.py` reports `latency_ms` only when `same_clock()` passes, but `workload.end_latency_ms` was always reported, meaningless on a replay or other clock.
- Fix / workaround: `measure()` sets `workload.end_latency_ms` to null when the clock check fails. The G1 physical-camera numbers are unaffected (same clock).
- Regression test: `tests/unit/test_frame_timing_script.py::test_workload_end_latency_needs_the_same_clock`.
- Evidence: synthetic.

### ISSUE-044 — `control_latency.py`: the last step of each control was analysed up to the end of the recording
- Date: 2026-12-20 · Sprint/Task: S3/P2-T2 (Sprint 3–4 gate review) · Severity: low · Status: fixed
- Symptom (review): the restore request was not kept, so the last step's "after" window ran to the final frames; with an odd `--steps` the last exposure/gain step got a wrong image change (`image_frames` None). The P2-T2 runs used 50 steps (even) and are not affected.
- Fix / workaround: the restore request per control is kept; the last step ends at its `after_index`.
- Regression test: `tests/unit/test_control_latency_script.py::test_an_odd_step_count_measures_the_last_step_too`.
- Evidence: synthetic.

### ISSUE-043 — `sweep_positions` could go above the top of the lens range
- Date: 2026-12-20 · Sprint/Task: S3/P2-T3 (Sprint 3–4 gate review) · Severity: low · Status: fixed
- Symptom (review): `round((high - low) / step) + 1` positions: `--step 1.3` swept up to 15.6, above 15 where the lens stops (ISSUE-040), so the sweep reported a position the lens never reached. The P2-T3 run used step 0.5 and is not affected.
- Fix / workaround: `floor((high - low) / step) + 1` positions.
- Regression test: `tests/unit/test_bench_focus.py::test_sweep_never_passes_the_top_of_the_range`.
- Evidence: synthetic.

### ISSUE-042 — `focus_distance.py` crashes with `KeyError: 'error'` after printing its report
- Date: 2026-12-20 · Sprint/Task: S3/P2-T3 · Severity: low · Status: fixed
- Symptom (physical camera, first run, `--distance-cm 12.5`): the JSON report was printed, then `KeyError: 'error'` at the exit-code line, so the exit code was wrong (data not lost).
- Root cause: `main()` stores the swept mode's density dict in `modes`, which has no `"error"` key; the exit-code line indexed `m["error"]`. The unit tests never ran `main()` past the argument checks.
- Fix / workaround: `exit_code(sweep, modes)` uses `.get("error")`.
- Regression test: `tests/unit/test_focus_distance_script.py::test_exit_code_with_the_swept_mode_density`.
- Evidence: physical camera (symptom), synthetic (test).

### ISSUE-041 — Sharpness measure was dominated by sensor noise (lens image delay not found)
- Date: 2026-12-15 · Sprint/Task: S3/P2-T2 · Severity: medium · Status: fixed
- Symptom (physical camera, eye-60, 8 ms x gain 8, printed pack with text in view): `frame_levels()` sharpness stayed at ~1.87 for every `LensPosition` 0–15, so no lens image delay was found. One frame of the (non-human) target, viewed with the user's OK and deleted afterwards, showed readable text: the camera and the image path were fine.
- Root cause: the measure was the mean absolute difference of neighbouring pixels over the whole frame. At gain 8 the pixel noise (sigma ~2) gives ~1.9 by itself, and text edges cover too few pixels to move the mean.
- Fix / workaround: `iriskey.bench.control_latency.frame_levels()` now uses the central half of the picture, 4x4 block means (noise / 4) and horizontal + vertical block differences; `MIN_IMAGE_CHANGE["sharp"]` 0.5 → 0.2. Synthetic: noise only 1.13, coarse edges 13.3 (old measure: ~2.3 for noise).
- Regression test: `tests/unit/test_bench_control_latency.py::test_sharpness_ignores_sensor_noise_but_sees_edges`.
- Evidence: physical camera (symptom), synthetic (test).

### ISSUE-040 — `LensPosition` above 15 is clamped to 15 (AGENTS.md says 0–32)
- Date: 2026-12-15 · Sprint/Task: S3/P2-T2 (feeds P2-T3 focus sweep) · Severity: low · Status: workaround
- Symptom (physical camera, eye-60, focus sweep): requested 20.0, metadata reports 15.00; 0–15 are reported as requested.
- Root cause: unknown yet (likely the lens limits in the libcamera tuning/driver for imx708; 15 dioptres ≈ 6.7 cm, closer than the rig needs).
- Fix / workaround: none needed for the rig (8.0 ≈ 12.5 cm). P2-T3 confirms the real range and AGENTS.md is corrected then.
- Update 2026-12-20 (P2-T3, physical camera): sweeps 0–15 found a clear peak at 7.74 for 12.5 cm; AGENTS.md and the camera skill now say 0–15 in practice. Validation keeps 0–32 (what libcamera accepts); bench sweeps stop at 15 (`LENS_MAX`). Root cause (driver/tuning limit) not investigated: not needed for the rig.
- Regression test: n/a until P2-T3 (hardware fact).
- Evidence: physical camera.

### ISSUE-039 — P2-T2 lens step 10 ↔ 6 cannot show an image change (equal blur on both sides of focus)
- Date: 2026-12-15 · Sprint/Task: S3/P2-T2 · Severity: medium · Status: fixed
- Symptom (physical camera, eye-60, printed target at ~12–13 cm, `control_latency.py --steps 4`): exposure and gain image delays were found on every step, but the lens image delay on none (median sharpness change 0.01, threshold 0.5).
- Root cause: the profile's `LensPosition` 8.0 is in focus at ~12.5 cm; the steps 10 and 6 are both 2 dioptres off, so both frames are about equally blurred. The synthetic test source modelled sharpness as rising away from 4.0 (monotonic), so the unit test could not see this.
- Fix / workaround: lens steps changed to 4.0 ↔ 8.0 (blurred ↔ in focus) in `scripts/control_latency.py`; the synthetic source now peaks at the in-focus position.
- Regression test: `tests/unit/test_control_latency_script.py::test_measure_finds_the_known_delays` (synthetic lens sharpness peaks at 8.0) and `test_lens_steps_cross_the_focus_peak`.
- Evidence: physical camera (symptom), synthetic (test).

### ISSUE-038 — `test_latency_is_reported_when_the_clocks_match` is flaky on the Windows laptop
- Date: 2026-12-15 · Sprint/Task: S3/P2-T1 (test) · Severity: low · Status: open
- Symptom: laptop full run: 1 failed, 740 passed, 40 skipped; `assert result["latency_clock"].endswith("(same clock)")` got `'different clocks: latency not reported'`. Alone: failed 1 of 3 runs.
- Root cause (likely): on Windows `time.monotonic_ns` is `GetTickCount64()` with 15.6 ms resolution, so a delivery delay can be exactly 0 and `same_clock()` requires every delay > 0. On the Pi the clock is fine-grained.
- Fix / workaround: not decided (options: skip when the monotonic clock resolution is coarse, or build the synthetic timestamps so the measured delay is always > 0). Needs user approval.
- Update 2026-12-15: `test_warmup_frames_are_not_measured` in the same file is flaky on the laptop too (got 68 frames, limit 62; 5 of 6 runs failed on the unchanged branch): `time.sleep` and the synthetic real-time source on Windows' coarse timer. Same fix decision as above.
- Regression test: the test itself, once fixed.
- Evidence: synthetic.

### ISSUE-037 — `rpicam-vid` cannot record 1536×864 @ 60 fps cleanly (H.264 level, encoder throughput)
- Date: 2026-12-15 · Sprint/Task: outside the plan (IR light trial; relates to D18, ISSUE-026) · Severity: low · Status: workaround
- Symptom: `rpicam-vid --codec libav` at 1536×864 @ 60: `output set status ON failed: err=No such process`, `VIDIOC_STREAMON failed`, `libav: error encoding frame: -3`; kernel log `bcm2835_codec_start_streaming: Failed enabling i/p port, ret -3`. With `--codec h264 --level 4.2` it runs, but a repack with `ffmpeg -framerate 60` played about 25 % too fast.
- Root cause: 1536×864 @ 60 needs more than H.264 level 4.1 (the default); the `libav` (mp4) path ignores `--level`. Even at level 4.2 the Pi 4 encoder cannot keep up: 20 s runs with `--save-pts` gave about 50 fps with ~200 gaps over 25 ms (same with fixed focus). Without the encoder (`--codec yuv420 -o /dev/null`) the camera gives 60.1 fps with 0 gaps; H.264 at 1280×720 gives 58.1 fps with 19 gaps.
- Fix / workaround: for manual recordings use `--codec h264 --level 4.2 --save-pts x.pts -o x.h264`, then `mkvmerge -o x.mkv --timestamps 0:x.pts x.h264` (true timing, no re-encode). `--save-pts` cannot be combined with `libav`. The runtime is not affected for tracking (frames are read directly); the app's own `VideoRecorder` at eye-60 is covered by the P2-T6 soak.
- Regression test: n/a: manual `rpicam-vid` commands, not runtime code.
- Evidence: physical camera.

### ISSUE-036 — Manual test videos blocky (default bitrate); IR board light sensor turns IR on
- Date: 2026-12-15 · Sprint/Task: outside the plan (IR light trial, Sprint 8 hardware) · Severity: high (safety part) · Status: open
- Symptom: 20 s `rpicam-vid --codec libav` videos at 1536×864 @ 30 were heavily blocky (about 488 KB each) and soft (Laplacian variance 2–7). With room lights on, frames were grey with LED glints on the cornea.
- Root cause: (1) `rpicam-vid` encoded at its default 200 kb/s (shown in its log); (2) focus not checked at the real distance. (3) Safety: the 3W 850 nm IR boards have a light sensor that switches the IR on when it is dark, and a face close to the camera shades the sensor. So "room lights on" does **not** mean "IR off".
- Update 2026-12-15 (video review): `data/ir-test/object-ir-v3.mp4`, named as an object recording, shows a human eye lit by the IR boards. (1) Possible IR exposure of a human eye before P6-T1 (D3); user informed. (2) A file name does not tell whether a recording is biometric: one frame was shown to the AI assistant because it was selected by name (`object-*`); the extracted frame was deleted. Rule from now: treat every trial recording as biometric (numbers-only analysis) unless the user confirms there is no person in it.
- Fix / workaround: record with `--bitrate 15000000` or more, `--saturation 0` on the NoIR sensor, `--shutter 8000` against motion blur; best frames then reach Laplacian variance about 50 and an iris of about 170–230 px at 10–15 cm. Remaining blur comes from head movement: needs a fixed rig. For any test without IR, physically disconnect the IR boards (power off first). D3 still applies; the ICNIRP check (P6-T1) needs the board's datasheet.
- Update 2026-12-22 (S8-T5 to S8-T7): the boards run from the 5 V pin of the Pi. The seller gives no light output, so no safe distance can be calculated. `docs/safety/ir-exposure.md` now has the ICNIRP limits checked against the original text, the target of 10 W/m² at the closest eye position, how to stop the automatic switching, and the circuit with a time limit in hardware. Still open: the measurement or other LEDs, the hardware, the approval.
- Regression test: n/a: manual hardware trial.
- Evidence: physical camera.

### ISSUE-035 — A control change shows in the metadata only 11–14 frames later (buffer_count)
- Date: 2026-12-15 · Sprint/Task: S3/P2-T2 (feeds P2-T5 LED sync, PLR, CaptureManager) · Severity: medium · Status: workaround (measured; buffer_count 3 needs a user decision)
- Symptom (physical camera, eye-60, `scripts/control_latency.py`, 10 steps each, frames counted from `SensorTimestamp` after the last frame read before the change): metadata delay with `buffer_count` 6: ExposureTime 11, AnalogueGain 12, LensPosition 14 (one step 12) frames; 4 buffers: 9 / 10 / 12; 3 buffers: 8 / 9 / 11 (0 drops); 2 buffers: 9 / 9–11 / 11–13 with ~50 % sensor gaps. libcamera assumes 2 frames ("unverified defaults", ISSUE-006).
- Root cause (partly): a control rides on the next request queued to libcamera, behind every buffer already queued, so each buffer adds one frame. The remaining ~5 frames (at 3 buffers) are not explained yet (Picamera2 request recycling, IPA delays). Whether the **image** changes at the same frame as the metadata is not measured yet: the rig target is too dark (mean level 17/255; halving the exposure moved it by < 1 level).
- Image delay (2026-12-15, P2-T2 full run, lit printed page, 8 ms × gain 8, 50 steps each): exposure and gain change the image on **the same frame** as the metadata, every step (6 buffers 11/12, 3 buffers 8/9; 0 drops); the lens image starts 1–2 frames before the metadata (6 buffers: 12–13 vs 14). All delays = buffer_count + 5 / 6 / 8 (`docs/reports/p2-t2.md`).
- Fix / workaround: `camera.controls.control_delay_frames()` and `CONTROL_DELAY_FRAMES` = 11 / 12 / 14 (6 buffers) feed `ControlRequest.effective_index` from `CaptureManager.set_controls()`. Whether to lower `buffer_count` to 3 in `eye-60` (−3 frames, 0 drops in a short run) is decided after the image delay is known and a longer drop check.
- Regression test: `tests/unit/test_controls.py` (`test_delays_are_the_p2t2_measurements`, `test_delay_follows_the_buffer_count`, `test_the_table_matches_the_eye_tracking_profiles`), `tests/unit/test_control_latency_script.py` (synthetic delays are found exactly).
- Evidence: physical camera.

### ISSUE-034 — Frames reach the capture thread 30–100 ms after SensorTimestamp (G1 latency rule)
- Date: 2026-12-15 · Sprint/Task: S3/P2-T1 (feeds G1, P3-T1) · Severity: high (for G1) · Status: workaround (D20: G1 gates on processing time)
- Symptom (physical camera, `scripts/frame_timing.py`, delay = `time.monotonic_ns()` on the capture thread − `SensorTimestamp`, after the Y copy): eye-120 p50 77.8 / p99 96.7 ms (min 48.1); wide-56 p50 155.6 / p99 166.5 ms; full-14 p50 127.3 / p99 162.9 ms. Without overload it is still large: eye-120 at 60 fps p50 29.1 ms, at 30 fps 31.2 ms.
- Root cause: (1) when the pipeline cannot keep up, raw frames wait in libcamera's queue in front of the ISP: the minimum delay is about `buffer_count` (6) × period (eye-120 6 × 8.33 = 50 ms, min 48.1; wide-56 6 × 17.85 = 107 ms, min 96–106); Picamera2 keeps at most one finished request, so the queue is not in Python. (2) Without overload, the base delay is about one frame (readout of the whole frame, then the ISP), plus the copy. The clocks were checked to be the same (`same_clock()`: every delay in (0, 1 s)); which instant of the frame `SensorTimestamp` marks is not documented for this sensor (the 30 fps result fits "start of frame").
- Impact: G1 rule "W3 at 120 fps, p95 < 8 ms latency SensorTimestamp → end of processing" cannot be met by **any** language: the frame arrives later than 8 ms after its timestamp before any processing starts. G1 needs a redefined latency (e.g. measured from delivery to the capture thread, or 8 ms on top of the measured base delay). **User decision before Sprint 4.**
- Fix / workaround: none yet. Every benchmark reports this delay (`latency_ms`) with the clock check.
- Update 2026-12-20 (G1, physical camera, `docs/reports/G1.md`): at eye-60 delivery p50 24 ms, W3 processing p95 6.6 ms, SensorTimestamp → end p95 32 ms. Proposed rule: gate on processing time p95 < 8 ms, report the end-to-end delay. User decision with P3-T3.
- Regression test: `tests/unit/test_frame_timing_script.py::test_latency_is_reported_when_the_clocks_match`; numbers in `docs/reports/p2-t1.md`.
- Evidence: physical camera.

### ISSUE-033 — The `ondemand` CPU governor slows the camera pipeline (main cause of ISSUE-015)
- Date: 2026-12-15 · Sprint/Task: S3/P2-T1 · Severity: high (for G1) · Status: workaround (D18)
- Symptom (physical camera, eye-120): the delivered rate stays at ~73–75 fps whatever is asked between 80 and 120 fps (asked 100 → 74.8, 90 → 73.7, 80 → 73.1; 60 → 60.06 with 0 drops). With the recorder's H.264 encoder on, the rate goes **up** (83.5 fps), with video + preview 75.8.
- Root cause: the CPU governor is `ondemand` (ARM 600–1800 MHz); the GPU core clock follows (300–500 MHz), and the ISP runs on the core clock. The capture process uses only ~55 % of one core, so during capture the ARM stays mostly at 1.0–1.1 GHz and the core at ~325 MHz. Test (25 s each, same mode): normal run 74.1 fps, 38.3 % drops, delay p50 77.9 ms (ARM mostly 1.1 GHz, core 325 MHz); with a plain busy loop on one core (no camera code) **98.6 fps, 17.9 % drops**, delay p50 55.3 ms (ARM 1.8 GHz, core 500 MHz all the time). Extra load (an encoder) raises the clocks, which is why the encoder seemed to make capture faster.
- Even at full clocks eye-120 reaches ~99 fps, not 120 (matches ISSUE-015's bare Picamera2 loop, 97.7 fps, and `rpicam-vid`, 88.7): the remaining limit is the ISP/pipeline at 500 MHz core.
- Fix / workaround (not applied: system configuration, rule 5): (a) governor `performance` (or `ondemand` with a higher minimum) via a root-owned setting/service; (b) a fixed core/ARM clock in the boot config; (c) no change: run eye tracking at 60 fps (0 drops at any clock) and keep 120 fps for G1 experiments; (d) for > 99 fps: raw/lores stream or a native path (G1 options C/D). **User decision 2026-12-15: D18** = (c) now, and (a)/(b) later as a separate experiment that needs the user's approval for the system change. `eye-60` verified: 60.06 fps, 0.00 % drops in 60 s (hw test, physical camera).
- Update 2026-12-20, experiment (a), run by the user on the Pi (temporary governor `performance` until reboot; physical camera, bottle target, `frame_timing.py`, 60 s per mode, no encoder). ondemand → performance: eye-60 60.06 fps 0 % → 60.06 fps 0 %, delay p50 32.0 → 23.8 ms; eye-120 73.8 fps 38.5 % → **92.5 fps 23.0 %**, 81.6 → 58.6 ms; wide-56 34.6 fps 38.2 % → **47.6 fps 15.0 %**, 170.1 → 113.7 ms; full-14 14.00 fps 0 % in both, 128.9 → 131.1 ms. Clocks: ARM mean 1.2 → 1.8 GHz, core 352 → 500 MHz. Max 60.9 °C, `throttled` 0x0. Full clocks help a lot but are **not enough** for 120 fps or 56 fps without drops: the remaining limit is in the pipeline (G1 options d / C / D).
- Regression test: `tests/unit/test_bench_system.py::test_sampler_summary_from_fake_readers` (ARM/core clocks are now part of every benchmark result); hw evidence in `docs/reports/p2-t1.md`.
- Evidence: physical camera.

### ISSUE-032 — P2-T1 review findings (lost results, measurement window, unbounded lists)
- Date: 2026-12-15 · Sprint/Task: S3/P2-T1 · Severity: medium · Status: fixed
- Symptom: read-only reviews of `sprint3/p2-t1` (commit 873da29). `code-reviewer`: 0 critical/high, 1 medium, 9 low. `architecture-reviewer`: 0 critical/high, 7 medium, 5 low.
  - **medium** — one failed mode (open error, `CameraCloseError`, a failing `stop_video`) raised out of `main()`: the results of the modes already measured (up to 20 min of physical-camera evidence) were never printed.
  - **medium** — the warm-up counted from the first frame, before the encoders started, and frames were still collected while `stop_video()` ran: encoder start/stop pauses could be counted as drops in the `--encode` comparison (ISSUE-026).
  - **medium (architecture)** — per-frame data in unbounded Python lists on the capture thread: fine for 10 min, a self-made RSS "leak" in the 60-min soak (P2-T6).
  - **medium (architecture)** — the layering rule "bench imports only itself" conflicts with the planned `bench/control_latency.py`, `led_sync.py`, `workloads.py` (they open the camera and print) and `bench/native/`.
  - **low** — encoders and sampler were not stopped on every error path; `stats()` read before `stop()`; latency clock check too loose (10 s) and its positive path untested; `--seconds nan/inf`, `--warmup nan`, negative `--pause` accepted; free-text `--target` could carry a name or host into a committed report; `jitter_ms` includes the drop gaps; `SystemSampler` not single-use; `source.info` read past the manager.
  - **deferred (owner task)** — `CaptureManager.set_controls()` returning the last frame before the change (P2-T2); an LED/GPIO port outside `bench` with pin allow-list and release on kill (P2-T5); G1 latency measured in a bus subscriber after processing, plus subscription drops (P3-T1); a `Writable` protocol instead of `BinaryIO` for encoder outputs, and `vcgencmd` sampled less often or via sysfs (low, with P2-T6).
- Root cause: the script was written as a single happy-path run; the bench package layout was not decided before the first file.
- Fix: `scripts/frame_timing.py`: `measure()` always returns a result with the failure's class name, stops encoders, sampler and capture on every path, reads stats after `stop()`; `main()` catches errors per mode and prints each mode as one JSON line when it ends. Measurement window: `TimingCollector.arm()` after the last encoder started, `disarm()` before any encoder stops. New `bench/collector.py`: preallocated numpy arrays (capacity from duration × fps × 1.2) and an overflow counter. `bench/metrics.py`: `same_clock()` (delays in (0, 1 s)), `jitter_on_time_ms` (intervals of one period only; `jitter_ms` unchanged). Argument checks (finite numbers, `--target` limited to `[a-z0-9 _-]{0,40}`). `SystemSampler` single-use. Layout decision **A15**: `iriskey.bench` is a numbers-only library (may import `core`), drivers that open the camera or GPIO live in `scripts/`, native code later in a top-level folder; no runtime file imports `bench`.
- Regression test: `tests/unit/test_frame_timing_script.py` (`test_one_failed_mode_keeps_the_others`, `test_a_failed_second_encoder_stops_the_first_and_releases_the_camera`, `test_an_open_failure_is_reported_not_raised`, `test_latency_is_reported_when_the_clocks_match`, `test_bad_arguments_are_refused`), `tests/unit/test_bench_collector.py`, `tests/unit/test_bench_metrics.py::test_on_time_jitter_ignores_the_drop_gaps`, `test_same_clock`, `tests/compat/test_layering.py::test_no_runtime_file_imports_bench`.
- Evidence: synthetic (unit tests).

### ISSUE-031 — The Pi's host name was committed in a test (public repo)
- Date: 2026-12-14 · Sprint/Task: S2/P1-T7 · Severity: low · Status: closed (user decision 2026-12-15: keep history)
- Symptom: `tests/unit/test_preview_stream.py` used the Pi's real mDNS host name as an example of a host name the preview must refuse. Found by a scan of tracked files before the Sprint 2 gate commit. It is in pushed commit `5f4b700` (branch `sprint2/p1-t7`) and later commits of the stack.
- Root cause: a "realistic" test value copied from the working environment (rule 6: never commit host names).
- Fix / workaround: replaced with `camera.local` on `sprint2/p1-t8`. History kept: on 2026-12-15 the user decided not to rewrite history or force-push; the name stays in old commits of `sprint2/p1-t7`. Impact is small (a local `.local` name, not reachable from the internet; no user name, address or secret). Pre-commit scan to repeat before each gate: `git grep -n -E "<values from LOCAL.md>"`.
- Regression test: n/a (procedure); the S3 secret scan does not catch host names. Prevention: test values that look like hosts use reserved or invented names (`camera.local`, `example.invalid`).
- Evidence: n/a (repository content).

### ISSUE-030 — Re-review of the ISSUE-029 fixes
- Date: 2026-12-14 · Sprint/Task: S2/P1-T8 · Severity: medium · Status: fixed (1 low deferred)
- Symptom: read-only `code-reviewer` re-review of commit d4d664f and the next: 0 critical/high, 1 medium, 12 low.
  - **medium (caused by the fix)** — narrowing the CLI's `except ValueError` sent a bad profile name (`ProfileError`) and bad `supervise` limits to `internal_error`, exit 1, instead of a usage error (exit 2).
  - **low** — a close failure replaced by a deferred SIGINT was not reported (only SIGTERM/SIGHUP); an operator's signal followed by a failed close exited 3 (restart) instead of the signal code; an error inside `_finish` escaped past `camera_stopped`; a signal between `manager.start()` and the `try` skipped the cleanup; the burst RAM check ran after the camera opened (custom profiles); the gate's live preview check had no time limit, inherited `IRISKEY_*` variables and hid stderr; no test called `begin_cleanup()` through the Runner, and the parent watch during a run was untested; SIGINT sent to the supervisor alone made it wait forever; `begin_cleanup()` marked other threads' guards; `process_stopped: supervisor_gone` had no `exit_code` and a burst-write timeout did not match the `storage_error` doc; A14's systemd mapping restarts after SIGKILL while the wrapper does not.
- Root cause: the ISSUE-029 fixes were checked against their own findings only.
- Fix: `cli.py`: profile names are loaded before the session (`ProfileError` → usage), `supervise` limits checked (usage); `_close_failure()` for SIGINT and SIGTERM. `app/runner.py`: `CameraCloseError` with a signal as context re-raises the signal after `camera_error: close_failed`; `_finish` errors become `internal_error` only if nothing else was reported, and `camera_stopped` is always emitted; the `try` starts right after `manager.start()`; the burst RAM check runs in `_check()` from the configured size and rate (usage error before the camera opens); `supervisor_gone` carries `exit_code` 0. `camera/ownership.py`: `begin_cleanup()` marks only the calling thread's blocks. `app/supervisor.py`: a second interrupt stops waiting (the parent watch ends the child). `scripts/sprint_gate.py`: 30 s deadline via a reader thread, clean environment, stderr shown, the gate stops its own child if it hangs. Docs: `docs/events.md` (`camera_stopped` reports the session result; a held signal is reported by `process_stopped`; burst-timeout exception), A14 notes the SIGKILL difference (P10-T1 decides).
- Deferred: none of the code findings; the systemd restart policy for SIGKILL → **P10-T1**.
- Regression test: `test_a_signal_while_the_runner_closes_the_video_waits_for_the_close` (fails without `begin_cleanup()` in the runner), `test_the_session_ends_when_the_supervisor_vanishes_mid_run` (POSIX), `test_a_second_ctrl_c_stops_the_supervisor_waiting`, `test_bad_profile_and_supervisor_limits_are_usage_errors`.
- Evidence: synthetic (unit tests); physical camera (Pi gate and hw tests).

### ISSUE-029 — P1-T8 review findings (exit-code contract, signals during cleanup, event envelope)
- Date: 2026-12-14 · Sprint/Task: S2/P1-T8 · Severity: medium · Status: fixed (deferred items named below)
- Symptom: read-only reviews of `sprint2/p1-t8` (commit 979c852). `code-reviewer`: 0 critical/high, 4 medium, 10 low. `architecture-reviewer`: 0 critical/high, 10 medium, 14 low.
  - **medium** — parent watch read `os.getppid()` at start instead of the supervisor PID (an early supervisor death was missed); a SIGINT/SIGTERM during the normal cleanup could cut a file close short (the deferral only covered the camera close); every `CapabilityError` became a usage error, so a runtime encoder failure exited 2 without an event and was never restarted; the new signal handling had no tests.
  - **medium (architecture)** — `except ValueError` in the CLI turned runtime faults into "usage"; unexpected exceptions left with a traceback and exit 1 outside the contract; the exit-code contract was only in code; the v0 event envelope shared no key with planned v1 and mixed payload with envelope keys; no run/attempt correlation; `frames_dropped` and the `parents[3]` config path (deferred from Sprint 1) neither done nor re-deferred; synchronous `emit()` unsafe for future emitters on the capture thread; the gate wording said `camera_error` for disk full; the gate did not check the live preview port with `ss`.
  - **low** — children killed by a signal reported -n; Ctrl+C during the back-off gave a traceback; back-off could overflow; bursts not stopped/waited in cleanup and a slow burst write reported as a camera error; an invalid `--burst` found after the video started; `still --count 0` ran forever; `info` takes the lock briefly; a flaky disk-full test (timer); `_finish` not exception-safe; a capture-thread bug reported as a camera failure; no `camera_stopped`; event names (`process_restart`); supervisor imported the runner for its codes; fault injection could crash-loop a service; no layer rule for top-level modules; plan file names (`core/runner.py` twice); status/decision gaps.
- Root cause: P1-T8 grew from the happy path; the contract between process, supervisor and service was implicit.
- Fix: `app/exit_codes.py` (A14: 0/1/2/3/4/128+n; restart 3 and native crashes 134/135/139). `app/runner.py`: unservable requests (video/preview without encoder, stills without still profile, burst over 5 s or over RAM) fail before the camera opens or anything is written; runtime encoder/still failures → `camera_error: unresponsive`, exit 3; output-file failures → storage; any other exception → `internal_error`, exit 1 (also for a bug on the capture thread); `camera_stopped` ends every session; `begin_cleanup()` (new in `camera/ownership.py`) holds signals from the start of cleanup until the camera is closed; `_finish` stops burst → video → preview → manager, each step in `finally`; the parent watch compares with `IRISKEY_SUPERVISOR_PID` (POSIX). `app/supervisor.py`: Ctrl+C anywhere in the loop, -n → 128+n, capped back-off, codes from `exit_codes`. `core/events.py`: v1-shaped envelope (`schema`, `event_type`, `event_id`, `ts_wall`, `ts_mono_ns`, `source`, `run_id`, `attempt`, `payload`), `camera_stopped`, `internal_error`, `process_restarted`; documented in `docs/events.md`; main-thread-only stated. `cli.py`: only `ConfigError`/`UsageError` are usage; `$IRISKEY_CONFIG`; `info` reports the config file; fault injection needs `IRISKEY_FAULT_INJECTION=1` and not for `still`; `still --count` 1..100; a close failure replaced by a deferred signal is reported (`camera_error: close_failed`, Sprint 1 deferred item). Gate: S7 loads `config/iriskey.yaml` explicitly; Pi-only `X2-preview-port` runs the preview and checks `ss -tlnH`. Layering: only `cli.py`/`__main__.py` import `app/`. Plan: P1-T8 files, disk-full wording, P4-T2 file `core/module_runner.py`.
- Deferred (named owner tasks): rate-limited `frames_dropped` event → **P4-T3** (needs the bounded event queue; drops are reported now as `recorder_drops`); profiles directory and default config path from the checkout (`parents[3]`) → **P10-T3** (offline install; `$IRISKEY_CONFIG`/`--config` already work); a "camera not installed/detected" code that is not restarted → **P10-T1**; session parts refactor for the ModuleRunner → **P4-T2**; `modules/` layer rule and registry location → **P4-T1**; `info` takes the camera lock for a moment (documented).
- Regression test: `tests/unit/test_app.py`: `test_events_are_json_lines_with_version_and_scalars_only`, `test_a_runtime_encoder_failure_is_a_camera_error_not_usage`, `test_a_bug_is_an_internal_error_and_not_restarted`, `test_unservable_requests_fail_before_the_camera_opens`, `test_a_signal_during_cleanup_waits_for_the_camera_close`, `test_supervisor_waits_for_the_child_after_ctrl_c`, `test_supervisor_ctrl_c_during_the_back_off`, `test_a_child_killed_by_a_signal_reports_128_plus_n`, `test_cli_stops_cleanly_on_a_signal` (POSIX: Pi), `test_the_session_ends_when_the_supervisor_is_gone` (POSIX), `test_a_close_failure_replaced_by_a_signal_is_still_reported`, `test_cli_rejects_bad_usage`, `test_disk_full_during_recording_is_a_clean_storage_stop` (no timer); `tests/compat/test_layering.py::test_only_the_cli_imports_the_app_layer`; `tests/unit/test_sprint_gate.py::test_preview_listeners_are_read_from_ss`.
- Evidence: synthetic (unit tests); physical camera (hw CLI tests and gate on the Pi, see `docs/reports/p1-t8.md`).

### ISSUE-028 — A manual test's `pgrep -f` matched its own SSH shell
- Date: 2026-12-14 · Sprint/Task: S2/P1-T8 (manual test) · Severity: low · Status: fixed (procedure)
- Symptom: a one-off check over SSH ran `pgrep -f "iriskey supervise"` and then `kill -TERM` on the result, to stop the supervisor. The pattern also matched the `bash -c` command line of the SSH session itself, so the kill ended that shell (exit 255) and the supervisor and its child kept running.
- Root cause: `pgrep -f` matches the full command line of every process, including the shell whose command contains the pattern.
- Fix / workaround: list with `ps -eo pid,ppid,args | grep -E "[i]riskey ..."` (the bracket trick does not match itself), check the PIDs are the ones this session started, then signal those exact PIDs. Both leftover processes (supervisor and child, started by the test) were found this way and the test was repeated correctly. Runtime code never signals processes (gate X1-kill).
- Regression test: n/a: manual procedure (same family as ISSUE-009, ISSUE-017).
- Evidence: physical camera.

### ISSUE-027 — P1-T7 review findings (IPv4-mapped wildcard, stop retry hid a stall, orphan encoder after a late start)
- Date: 2026-12-14 · Sprint/Task: S2/P1-T7 · Severity: medium · Status: fixed (2 items deferred, below)
- Symptom: read-only reviews of `sprint2/p1-t7`. `code-reviewer`: 0 critical/high, 3 medium, 10 low. `architecture-reviewer`: 0 critical/high, 4 medium, 6 low.
  - **medium** — `host: "::ffff:0.0.0.0"` passed the wildcard check; on Linux it binds every IPv4 interface (unauthenticated stream on all interfaces).
  - **medium** — a failing encoder stop was retried every 0.1 s; each retry was a served capability call, which restarted the CaptureManager stall timer, so a real camera stall was never detected (no A12 restart).
  - **medium** — failure paths without tests (failed pause, failed restart after a still, stop failure, last viewer leaving during a still).
  - **medium (architecture)** — the stream may go to a LAN address with only a comment as protection; the recorder and the preview both need an encoder (`max_encoders`); `video_running` was also true for a preview only; the encoder-session logic is now in two sinks.
  - **low** — `client_buffer_bytes` could be below one PyAV write (every viewer dropped at once); `host` as an int and `port: 0.0`/`port: 0` from config passed; a start that timed out but finished later left an encoder nobody could stop (stills then blocked); accept errors could spin; the listening socket leaked if a later start step failed; `_shutdown` removed the still hooks without the still guard; a test did not test its name; a slow-viewer test could be flaky; the TS checker crashed on short tables and reports CC errors after a still; `iperiod` unit not stated; no decision entry for the preview; status/report missing.
  - Found while fixing: a viewer that left during a still (no data flowing) was not noticed, so the encoder restarted for nobody.
- Root cause: `ipaddress` treats IPv4-mapped addresses as IPv6 (not unspecified); the stall timer was reset by any served call, not by the time calls took; `Future.cancel()` cannot cancel a running call; viewer disconnects were only seen by a failing send.
- Fix: `sinks/preview_stream.py`: IPv4-mapped hosts refused, `host` must be a str, `port` exactly an int, port 0 only from code; a non-loopback host needs `allow_lan: true` (default loopback: view through an SSH tunnel); buffer minimum 64 KiB and an empty queue always takes one chunk; a failed encoder stop ends the preview (`encoder_failed`, viewers closed) with no retry loop; accept errors wait one poll; start cleans up on any failure; `_shutdown` sets the stop flag and removes the hooks under the still guard first; viewers are checked with `select` every poll, so a close is seen without data. `camera/capture.py`: only the time spent in calls is excused from the stall timer; `call(..., undo_late=...)` undoes a success that came after the caller timed out (`start_video` stops that encoder); `video_running` renamed `encoders_running` (a count). `capabilities.py`: `iperiod` counts encoded frames. `cli` (P1-T8) sets `max_encoders = 1 + preview.enabled`. `scripts/preview_check.py`: short tables counted (`table_errors`); CC errors after a still documented. Decision A13.
- Deferred: (1) one shared `EncoderSession` helper for `VideoRecorder` and `PreviewStream` (architecture medium): wait for the P2-T1 decision on ISSUE-026 (one encoder with two outputs would change both sinks); (2) recorder priority over the preview when only one encoder is allowed: not needed while the CLI allows two.
- Regression test: `test_wildcard_names_and_multicast_hosts_are_rejected` (IPv4-mapped, int host), `test_a_lan_address_needs_allow_lan`, `test_hostile_config_is_rejected` (port 0, 8090.0, 32 KiB buffer), `test_an_empty_queue_takes_one_large_chunk`, `test_failed_pause_aborts_the_still_and_keeps_the_preview`, `test_failed_restart_after_a_still_closes_the_viewers`, `test_a_failed_encoder_stop_ends_the_preview_without_a_retry_loop`, `test_the_last_viewer_leaving_during_a_still_leaves_the_encoder_off`, `test_a_failing_viewer_never_raises_into_the_encoder`, `test_an_encoder_start_that_finishes_too_late_is_undone`, `test_many_short_calls_never_hide_a_stall` (both fail without the fix), `test_a_short_table_is_counted_not_a_crash`.
- Evidence: synthetic (unit tests); physical camera (hw preview tests re-run after the fix).

### ISSUE-026 — A second hardware encoder (preview) costs capture frame rate
- Date: 2026-12-14 · Sprint/Task: S2/P1-T7 (feeds P2-T1 and G1, with ISSUE-015) · Severity: medium · Status: open
- Symptom: hw test `test_preview_while_recording` failed its 10 % guard: capture 83.7 fps with the recorder video, 73.0 fps with video + preview (preview every 4th frame). Experiment (physical camera, eye-120, 2 x 4 s each): alone 72-94; video (every 2nd frame) 83; video + preview every 4th frame 76, every 8th 78, every 12th 81; preview alone 89-94.
- Root cause: unknown yet. The cost grows with the number of frames handed to the encoders (encoder input path / memory bandwidth on the Pi 4); the base rate is itself unstable (ISSUE-015).
- Fix / workaround: preview default is every 6th frame at 2 Mbit/s (`PREVIEW_ENCODER`); the encoder runs only while a viewer is connected. The hw guard is 20 % (gross regressions only). Options for P2-T1: encode the preview from a small `lores` stream, or one encoder with two outputs (file + network).
- Regression test: `tests/hw/test_preview_camera.py::test_preview_while_recording` (prints the rates).
- P2-T1 (2026-12-15, physical camera, eye-120, 120 s, encoders into a discarding stream): none 73.8 fps (10 min run), video 83.5, video + preview 75.8. The "cost" is mixed with clock scaling (ISSUE-033): an encoder raises the CPU load, the governor raises the clocks and capture gets faster. Compare encoder costs only at fixed clocks; decide together with ISSUE-033.
- Evidence: physical camera.

### ISSUE-025 — D17 review: a failed pause lost the encoder handle; flaky test
- Date: 2026-12-14 · Sprint/Task: S2/P1-T6 (D17) · Severity: medium · Status: fixed
- Symptom: read-only `code-reviewer` of the D17 commit: 0 critical/high, 2 medium, 4 low.
  - **medium** — if `stop_video` failed during a pause, `VideoRecorder._close_segment` had already cleared the handle and closed the file: the encoder kept running with no handle, the still failed with a misleading message and the video ended `resume_failed`.
  - **medium** — `test_failed_resume_ends_the_video_cleanly` could fail: the 0.05 s watcher saw the patched free space first (`disk_space`).
  - **low** — an empty file stayed after a failed segment start; a video started during a still was not paused; an old watcher thread could loop on after a quick restart; missing tests.
- Root cause: segment state was cleared before the stop was known to succeed; the test shared a timer with the watcher; hooks were registered without the still lock; one stop Event was reused across runs.
- Fix: `sinks/video.py`: a failed stop during a pause keeps the segment and re-raises, so the still aborts with the real cause and the video keeps running (at the end the error goes into the result); a failed segment start removes its empty file; `start()` holds `CaptureManager.still_guard()` (lock order: still guard, then the video lock); each run has its own stop Event. Test uses `check_interval=60`.
- Regression test: `test_failed_pause_aborts_the_still_and_keeps_the_video`, `test_stop_while_a_still_is_in_progress`, `test_an_existing_segment_file_is_never_overwritten`, `test_failed_start_leaves_no_orphan_file`; hooks list checked empty after `resume_failed`.
- Evidence: synthetic (unit tests); physical camera (hw test of the success path).

### ISSUE-024 — P1-T6 review findings (false stall after a still, video close on the capture thread, encoder interface)
- Date: 2026-12-14 · Sprint/Task: S2/P1-T6 · Severity: medium · Status: fixed
- Symptom: read-only reviews of `sprint2/p1-t6`. `code-reviewer`: 0 critical/high, 2 medium, 5 low. `architecture-reviewer`: 0 critical/high, 5 medium, 6 low.
  - **medium** — `CaptureManager` stall timer is not reset after a slow capability call: a still of ~2 s followed by one late frame raises a false `camera stalled` (process restart, A12).
  - **medium** — `stop_encoder()` drains and fsyncs the video file (up to 64 MB) on the capture thread: seconds without frames while a burst writes (part of ISSUE-023 again).
  - **medium (architecture)** — `EncoderCapable` allows one encoder, takes a path and opens the file itself: P1-T7 (TCP preview next to the recorder) does not fit, and the camera layer writes biometric files with only a caller-side data-root check. `manager.source` is public, so sinks can reach the source past the single owner. Stills are refused while video runs, although D16 keeps video running (needs a user decision).
  - **low** — `stop_video()` is a no-op once the loop ended while the encoder still runs; `ReplayWriter.__exit__` renames a recording after an exception; error texts keep absolute paths (user name); `DataDir.new_name()` can repeat after a restart in the same second; an encoder start failure ends the capture loop; the layering test ignores unknown packages and `picamera2` imports; no way to wait for the loop end (P1-T8).
- Root cause: capability calls were added to the loop without counting their time as activity; the first encoder design put file ownership in the adapter.
- Fix: `capture.py`: the stall timer restarts after any capability call; the source is private (`manager.info` instead); `stop_video()` stops the encoder directly when no reader is left; `wait()` returns the error that ended the loop (for P1-T8). `EncoderCapable` is now handle-based and stream-based: `start_encoder(settings, output) -> handle`, `stop_encoder(handle)`; `max_encoders` (default 1, P1-T7 measures two); an encoder start/stop failure is a `CapabilityError` (the loop keeps running). `sinks/video.py` opens the file inside the data root (`BackgroundFile` over `open_new_private`), and stops the encoder on the capture thread but drains/closes the file on its own thread; a file write error stops the video (`write_error`). `core/recording.py`: `__exit__` keeps `.partial` after an exception; `error_text()` keeps only type, errno and reason (no paths) for burst/video results. `DataDir.new_name()` adds a random part. Layering test: every package needs a rule; only the adapter imports `picamera2`. Stills during video: the user chose **D17**: the CaptureManager pauses registered sinks (`add_still_hooks`), takes the still and the video continues in a new segment (`test_still_pauses_the_video_and_it_continues_in_a_new_segment`; hw: video paused 1.60 s, 2 segments).
- Re-review (read-only `code-reviewer`, commit 541e303): 10 of 11 fixed; 1 new medium, 5 low, fixed: `BackgroundFile.write()` after close drops and marks the file broken instead of raising into Picamera2's encoder thread; the adapter keeps an encoder handle when its stop fails (honest count: no second encoder, no still); `stop_video()` waits for an ending loop and then stops directly; `DataRootError` names only the last path part; MP4 wording removed.
- Regression test: `test_write_after_close_never_raises_into_the_encoder`, `test_failed_encoder_stop_keeps_the_handle`, `test_video_stops_on_a_write_error`, `test_video_stop_after_the_capture_ended`, `test_a_slow_still_is_not_a_stall` (fails without the fix), `test_stop_video_works_after_the_loop_ended`, `test_wait_returns_the_error_that_ended_the_loop`, `test_the_source_is_private`, `test_video_file_is_private_and_closed_off_the_capture_thread`, `test_burst_error_text_has_no_path`, `test_error_inside_with_keeps_the_recording_partial`, `test_error_text_never_contains_a_path`, `test_encoder_writes_into_the_callers_stream_and_stops_by_handle`, `test_two_encoders_when_allowed`, `test_encoder_start_failure_is_a_capability_error`, `test_every_package_has_a_layer_rule`, `test_picamera2_is_imported_only_by_its_adapter`; hw: `tests/hw/test_recorder_camera.py` and the 5-minute acceptance run.
- Evidence: synthetic (unit tests); physical camera (hw tests, acceptance).

### ISSUE-023 — Camera stalls for seconds while a raw burst and H.264 video are written together
- Date: 2026-12-14 · Sprint/Task: S2/P1-T6 · Severity: high · Status: fixed
- Symptom: hw test `test_video_and_raw_burst_together` failed: `SourceFailedError: no frame for 2.0 s: camera stalled`. Experiment (physical camera, 3 s burst): burst alone: no gap over 0.5 s; burst + video: one **5.0 s** gap that ended exactly when the burst finished writing (16.8 s after start).
- Root cause: the burst wrote ~400 MB into the kernel page cache much faster than the SD card (~19 MB/s) takes it; the final `fsync` (and the kernel's dirty-page throttling) then made every other writer on the card wait. The H.264 output file is written from Picamera2's encoder thread; when that write blocks, the encoder's buffers are not returned and Picamera2's event loop stops delivering frames.
- Fix: (1) `core/background_file.py`: the video file is written by its own thread from a bounded RAM queue (64 MB); the encoder thread never waits for the disk; overflow drops data and marks the file broken (`CapabilityIOError` at stop, the capture keeps running). (2) `ReplayWriter(sync_every_bytes=…)`: the burst syncs every 16 MB, so the dirty cache stays small. (3) The video container is MPEG-TS (no seek-back, playable after a crash) instead of MP4.
- Regression test: `tests/hw/test_recorder_camera.py::test_video_and_raw_burst_together` (physical camera); unit: `test_write_never_waits_for_a_slow_disk`, `test_overflow_drops_data_and_reports_it`, `test_writer_syncs_every_n_bytes`.
- Evidence: physical camera.

### ISSUE-022 — Re-review of the ISSUE-021 fixes: stop() waits on its own close; nested metadata not recordable
- Date: 2026-12-14 · Sprint/Task: S1/gate · Severity: medium · Status: fixed (1 low deferred to P1-T8)
- Symptom: read-only `code-reviewer` re-review of commit 0ab94c6: 2 medium, 5 low, no critical/high.
  - **medium** — `stop()` also waits for close events started by its own thread: a signal handler calling `stop()` while the same thread is in `_leave_busy()`'s close waits 5 s for an event it is blocking, then marks the close failed (false `CameraCloseError`, lock kept).
  - **medium** — `Frame` now deep-freezes nested dicts into `MappingProxyType`, which `json.dumps` refuses, so the writer silently skips any nested-dict metadata value.
  - **low** — `ReplayWriter.close()`: if `flush()` fails (disk full), `close()` in `finally` raises again and the second file is not closed; failed-open path with a hung close does not set the permanent close flag; a deferred SIGTERM replaces a `CameraCloseError` without a trace; `speed < 1e-9` divides by zero and `timeout=inf` overflows in replay pacing; numpy arrays in metadata stay writable and shared, namedtuples lose their fields.
- Root cause: the close registry did not record which thread started a close; `_jsonable` did not know the read-only mappings that the new deep-freeze creates; `close()` assumed `stream.close()` cannot fail; edge values of `speed`/`timeout` were not bounded; `_freeze` handled only mappings and sequences.
- Fix: `picamera2_source.py`: `_closes` holds `(thread id, event)`; `stop()` never waits for a close started by its own thread; the failed-open path with a hung close sets the permanent close flag. `replay_source.py`: `_jsonable` stores any `Mapping` as a dict; `close()` catches a failing `close()` too and still closes the other file; `speed` must be in 1e-6..1e6; a non-finite `timeout` means no limit. `core/frame.py`: numpy arrays in metadata become read-only copies; namedtuples keep their type. Accepted limit (documented): a `stop()` racing `start()` from another thread returns at once; `start()` then closes the camera and reports a failure itself (`owned_camera` runs both on one thread). **Deferred to P1-T8 (logging):** when a deferred SIGTERM replaces a `CameraCloseError`, write the error type and message (no frame data) to the service log.
- Final check (read-only `code-reviewer`, commit b36cb14): no critical/high/medium; 3 low fixed: an interrupted close (Ctrl+C) now marks the close failed (never "free"), `timeout=-inf` gives up at once like Picamera2Source, the failed-open test also checks the permanent flag.
- Regression test: `test_interrupted_close_is_never_reported_as_closed`, `test_negative_timeout_gives_up_at_once`, `test_stop_inside_this_threads_own_close_does_not_wait_for_itself` (fails without the fix: waits 5 s), `test_nested_metadata_survives_the_round_trip`, `test_writer_close_survives_a_failing_flush_and_close`, `test_infinite_timeout_is_no_limit`, `test_speed_is_validated` (1e-12, 1e9), `test_metadata_arrays_and_namedtuples_are_frozen_safely`.
- Evidence: synthetic (unit tests).

### ISSUE-021 — Sprint 1 gate review findings (close/lock race, lost signal, port gap, bus and replay robustness)
- Date: 2026-12-14 · Sprint/Task: S1/gate · Severity: high (one design finding) · Status: fixed (5 items deferred to named tasks)
- Symptom: read-only gate reviews on branch `sprint1/p1-t5` (commit before fixes: gate-script commit on top of 7390308). `code-reviewer`: 2 medium, 6 low. `architecture-reviewer`: 1 high, 7 medium, 3 low.
  - **high (architecture)** — the `CameraSource` port has only start/stop/read; P1-T6 (H.264 hardware encoder, stills), P1-T7 (H.264 preview) and P2 (controls) need more, and building them behind the FrameBus would reach into the adapter and break the one-owner rule. Needs a recorded design before P1-T6.
  - **medium** — concurrent `stop()` calls: only the reader's deferred close set `_closing`, so a second `stop()` could return (and `owned_camera` free the lock) while another thread was still closing; a close failure was reported only once.
  - **medium** — a signal deferred during cleanup was dropped when the `with` body ended with an error.
  - **medium** — `FrameBus.on_drop` passes the whole Frame (pixels kept alive, invites leaking into events) and fires for normal `latest` drops; `fifo` has no byte limit (1.3 MB/frame); replay metadata comes back as mutable lists inside a frozen Frame shared by all subscribers; one non-JSON metadata value stops a recording; `ReplayWriter.close()` not exception-safe; header lacks pixel format/profile; A8 ("no in-process reopen") conflicts with P1-T8 acceptance "reconnect succeeds".
  - **low** — signal during `start()` with a hung close frees the lock; replay `index`/`sensor_ts_ns` unbounded (OverflowError in realtime); a FIFO as recording file blocks `open()`; `1e999` parses as inf; header `source` unbounded text in `info.name`; realtime `read(timeout)` raises at once instead of after `timeout`; writer does not check the data root; A10 wording allows a daemon thread inside C code at exit; `profiles.DEFAULT_PROFILES_DIR` only works from a checkout.
- Root cause: the ISSUE-020 close fix tracked only the reader's deferred close and reported a failure once; the signal guard raised a deferred signal only on a clean exit; P1-T4/P1-T5 were written for the happy path of their first users.
- Fix:
  - **high** → decision **A11** (capability interfaces `ControlCapable`/`StillCapable`/`EncoderCapable`, reached only through the CaptureManager); design detail in P1-T6.
  - `picamera2_source.py`: every close (stop(), deferred, start paths) is registered under the lock; every `stop()` waits for all running closes; a close failure is permanent (every later `stop()` raises `CameraCloseError`); an interrupted `start()` with a hung close raises `CameraCloseError` (lock kept).
  - `ownership.py`: a deferred signal is raised in `finally`, also after a failed body (the body's error becomes its context).
  - `core/frame.py`: metadata deep-frozen (lists → tuples, dicts → read-only), so FrameBus subscribers cannot change each other's view and replayed metadata equals live Picamera2 metadata.
  - `core/bus.py`: `on_drop(DroppedFrame)` (name, policy, index, timestamp; no pixels); `fifo` `max_bytes` (default 256 MiB, one frame always fits); `queued_bytes` counter.
  - `replay_source.py`: unsupported metadata values skipped and listed (`skipped` / `ReplaySkippedKeys`), not fatal; `close()` closes both files even if one fails; header `pixel_format: "Y8"` (required) and `profile`; index/ts ≤ 2^63−1; `1e999` rejected; FIFO refused without hanging (`O_NONBLOCK` + `fstat`); header names cleaned (printable, ≤ 64); realtime wait in 1 s slices, `TimeoutError` only after `timeout` (same in `synthetic_source.py`).
  - Decisions: A10 tightened (finite timeout, daemon only as backstop); **A12** supervised restart; `PLAN.md`/`plan-detailed.md` P1-T8 acceptance changed to match A8/A12.
  - **Deferred (named owner tasks):** writer refuses paths outside the data root, crash-safe partial recordings (complete marker / truncate option), moving the recording format out of `camera/` → **P1-T6**; rate-limited `frames_dropped` event (fifo only) → CaptureManager (**P1-T8**); config directory passed explicitly instead of `parents[3]` → **P1-T8**.
- Regression test: `test_second_stop_waits_for_a_close_running_on_another_thread`, `test_every_stop_reports_a_close_stuck_on_another_thread`, `test_stop_reports_a_camera_that_does_not_close_in_time` (now: permanent), `test_signal_deferred_during_cleanup_is_kept_when_the_body_failed`, `test_nested_metadata_is_deep_frozen`, `test_fifo_byte_limit_drops_new_frames_but_always_fits_one`, `test_max_bytes_is_validated`, `test_on_drop_reports_each_dropped_frame` (DroppedFrame, no pixels), `test_fifo_in_place_of_a_file_is_refused_without_hanging`, `test_untrusted_source_name_is_cleaned`, `test_realtime_timeout_waits_the_timeout_first`, `test_writer_close_closes_both_files_even_if_one_fails`, new bad-header/bad-record cases (huge ints, `1e999`, `pixel_format`, `skipped`), `test_realtime_timeout_waits_then_keeps_the_frame` (synthetic).
- Evidence: synthetic (unit tests); physical camera re-run in the gate.

### ISSUE-020 — P1-T3 review findings (lock released while camera open, lock path, double close, ownership not enforced)
- Date: 2026-12-14 · Sprint/Task: S1/P1-T3 · Severity: medium · Status: fixed
- Symptom: read-only `code-reviewer` (3 medium, 4 low) and `architecture-reviewer` (5 medium, 5 low) passes on P1-T3 (commit b8d340d). No critical/high.
  - **medium** — the lock can be released while the camera is still open: (a) a signal during `source.stop()` interrupts the bounded close and `finally` releases the lock; (b) when `stop()` reports "did not close within 5 s" the lock is released anyway.
  - **medium** — lock path depends on `XDG_RUNTIME_DIR`: an SSH session and a service without it lock different files, so the second owner only fails at libcamera EBUSY (the ISSUE-019 path).
  - **medium** — a deferred close (stop() on the reader thread) and a concurrent stop() on another thread can close the same Picamera2 object twice at once.
  - **medium** — `Picamera2Source.start()` works without `owned_camera()`, skipping the lock and the `rpicam` check (AGENTS rule 7).
  - **medium** — signal handlers are process-wide policy set inside the camera layer; off the main thread they are silently skipped; Python joins non-daemon threads before atexit (constraint for the capture thread).
  - **low** — Picamera2 0.3.39 internals and English libcamera texts not pinned; ignored `_close_camera` results (failed open, stop during start, deferred close); `/tmp` fallback can be pre-created by another user (refused, but a denial of service); docstrings; test gaps (signal during cleanup, SIGHUP, concurrent stop, lock path).
- Root cause: P1-T3 cleanup assumed the close always finishes and nothing interrupts it; the lock path came from the session environment; the deferred-close object was cleared only after closing; ownership was a convention, not a check.
- Fix (commit abd1b0f): `ownership.py`: lock path from the user database (`~/.local/state/iriskey/camera.lock`, A6); a signal after cleanup has begun is deferred and raised once the camera is closed; `CameraCloseError` keeps the lock until the process exits (A8); `handle_signals=None` = main thread only, `True` off the main thread raises (A7). `picamera2_source.py`: whoever takes a camera object under the lock closes it, a concurrent `stop()` waits for that close; failed open / stop during start report `CameraCloseError`; `require_owner` (default for the real camera) refuses to start outside `owned_camera()`; `_forget_camera_manager` only for `PICAMERA2_TESTED` = 0.3.39 (A9). Capture-thread rule recorded (A10). Docstrings point to `owned_camera`.
- Regression test: unit: `test_default_lock_path_does_not_depend_on_the_environment`, `test_signal_during_cleanup_waits_until_the_camera_is_closed`, `test_camera_that_does_not_close_keeps_the_lock`, `test_signal_handling_on_request_needs_the_main_thread`, `test_owned_camera_binds_its_lock_to_the_source`, SIGHUP case of `test_signal_stops_camera_releases_lock_and_restores_handlers`, `test_real_camera_starts_only_inside_owned_camera`, `test_owner_check_passes_inside_owned_camera`, `test_deferred_close_and_concurrent_stop_close_the_camera_once`, `test_failed_open_whose_camera_does_not_close_is_a_close_error`, `test_untested_picamera2_version_is_left_alone`; hw: `test_picamera2_is_the_tested_version`; P1-T2 hw test now opens through `owned_camera`. Pi: all 11 hw tests pass.
- Evidence: synthetic (unit) and physical camera (hw).

### ISSUE-019 — `Picamera2.stop()` hangs; a libcamera "busy" leaves the process unable to get frames
- Date: 2026-12-14 · Sprint/Task: S1/P1-T3 · Severity: high · Status: fixed
- Symptom: full `pytest` on the Pi (commit a5fad52) hung in `test_ten_open_read_kill_cycles_never_report_busy`. All 10 helper open/kill cycles passed; then the pytest process's own open logged `/dev/video0: Failed to queue buffer 0..5: Invalid argument`, `read()` timed out (`no frame within 5 s`), and closing hung in `Picamera2.stop()` → `dispatch_functions` → `job.get_result()` (no timeout), ~0 % CPU, camera and `camera.lock` held. Diagnosis runs: the test file alone fails the same way; test 3 alone passes (13.6 s); tests 2 + 3 together fail. So test 2's libcamera EBUSY in the same process is the trigger.
- Root cause (read in Picamera2 0.3.39 on the Pi): (a) `Picamera2()` that fails with EBUSY raises before `self._cm.add()`, so `CameraManager.cleanup()` never runs and the libcamera manager created while the sensor was held by `rpicam-hello` (`Unable to set controls: Device or resource busy`) stays cached in `Picamera2._cm._cms`; later opens in the process reuse it and cannot queue buffers. Our `raise ... from exc` also kept the failed Picamera2 object (and its manager) alive. (b) `Picamera2.stop()` only wakes its event loop when the stop is the *only* job; the capture job left by our timed-out `read()` was still queued, so `stop()` waited for a frame that never came.
- Fix: `picamera2_source.py`: the close first calls `cancel_all_and_flush()`, then `stop()`/`close()`, in a helper thread limited to `CLOSE_WAIT_S` (5 s); `stop()` raises `SourceFailedError` if the camera did not close. After a failed open, `_forget_camera_manager()` drops `Picamera2._cm._cms` when no camera is open in the process (internal API, guarded: other shapes are a no-op), and the open error is raised outside the `except` block with the cause chain as text, so nothing keeps the broken manager alive.
- Regression test: unit (fake, synthetic): `test_close_cancels_a_pending_capture_so_stop_does_not_wait_for_a_frame`, `test_stop_reports_a_camera_that_does_not_close_in_time`, `test_failed_open_drops_the_cached_camera_manager`, `test_failed_open_keeps_the_manager_while_another_camera_is_open`, `test_open_error_does_not_keep_the_failed_camera_alive`. hw: `test_same_process_gets_frames_after_a_libcamera_busy_error` (10 frames + close in 0.73 s after EBUSY). Pi commit 8a8a6f5: ownership hw tests 4/4 pass (10 cycles: ready 0.78–0.86 s, exit 0.41 s SIGINT/SIGTERM, 0.03–0.04 s SIGKILL); full suite 279 passed, 0 skipped; no camera process left.
- Evidence: physical camera (diagnosis, hw tests) and synthetic (unit tests).

### ISSUE-018 — P1-T3 lock test fails on Windows: killing the venv launcher leaves the real Python holding the lock
- Date: 2026-12-14 · Sprint/Task: S1/P1-T3 · Severity: low · Status: fixed
- Symptom: on the Windows laptop (Python 3.13.17), `tests/unit/test_ownership.py::test_lock_held_by_another_process_and_freed_when_it_dies` fails: after `child.kill()`, `CameraLock(lock_path).acquire()` raises `CameraBusyError: camera is held by IrisKey process <pid> (lock camera.lock)`. Passes on Linux (cloud sandbox, 3.11 and 3.13).
- Root cause: a Windows venv `python.exe` is a launcher that starts the real interpreter as a child process with another PID (checked: `Popen` PID 26720, interpreter PID 20844). `child.kill()` ended only the launcher; the real interpreter kept running and kept the lock. A test bug, not a lock bug; the Pi (Linux) has no launcher.
- Fix / workaround: the holder script prints its own PID (`locked <pid>`); the test kills that PID (`SIGKILL` on POSIX, `TerminateProcess` on Windows), checks the exact PID in the `CameraBusyError` message on both platforms, and on early failure still kills the holder so no process is left over.
- Regression test: `test_lock_held_by_another_process_and_freed_when_it_dies` (passes 5/5 on Windows, no leftover `python.exe`; full suite 256 passed, 17 skipped; sprint gate 1 PASS on the laptop).
- Evidence: synthetic (Windows laptop).

### ISSUE-017 — `kill -INT` does not stop an `rpicam-*` started in the background by a script
- Date: 2026-12-12 · Sprint/Task: S1/P1-T3 · Severity: low · Status: fixed (workaround documented)
- Symptom: `rpicam-hello -t 0 -n &` started over SSH kept running (and holding the camera) after `kill -INT <pid>`; `kill -TERM` stopped it at once.
- Root cause: a non-interactive shell starts background jobs with SIGINT and SIGQUIT ignored (POSIX job-control rule), and the program inherits that. Not a camera fault. (A second slip the same session: `cd dir && cmd &` puts the `cd` in the background subshell too.)
- Fix / workaround: stop camera processes you started with `kill -TERM <pid>`, then check with `pgrep`; the `pi-camera-engineering` skill now says so. Tests start helpers with `subprocess.Popen` (no shell), so signals behave normally.
- Regression test: `tests/hw/test_camera_ownership.py` stops its `rpicam-hello` helper with SIGTERM and asserts no camera process is left.
- Evidence: physical camera.

### ISSUE-016 — P1-T2 architecture-review findings (Picamera2Source threading, profile loader)
- Date: 2026-12-12 · Sprint/Task: S1/P1-T2 · Severity: high · Status: fixed (perf item open → P2-T1)
- Symptom: read-only `architecture-reviewer` pass on P1-T2: 1 high, 5 medium, 5 low findings.
- Root cause and fix:
  - **high** — `stop()` before or during `start()` left the camera open (start succeeded after stop; a stop while `Picamera2()` was opening found nothing to close). Fix: `stop()` marks the source used; `start()` re-checks the stop flag under the lock after the camera has started and closes it if stopped. `SyntheticSource.stop()` also marks it used.
  - **medium** — `stop()` could close the camera between `wait()` returning and the request being released. Fix: the reader marks a *busy* section while it holds a job or request; `stop()` waits for it (bounded, 2 s) before `camera.stop()/close()`, which now run outside the lock. On the reader's own thread (signal handler) the close is deferred to the end of the busy section.
  - **medium** — `request.release()` errors could replace the original error or escape as non-`SourceError`; `capture_request()` errors escaped raw. Fix: both mapped to `SourceFailedError`; the first error wins.
  - **medium** — the fake Picamera2 hid these bugs. Fix: stateful fake (closed camera raises, late completion from another thread, cancel-on-stop, `make_array` copies).
  - **low** — adapter now enforces strictly increasing `SensorTimestamp`; profile loader rejects duplicate YAML keys, has `schema_version: 1`, reads the opened file once with a size cap; `profiles_dir` documented as test-only.
  - **open (perf)** — two copies per frame (`make_array` copies the whole YUV420 buffer, then the Y plane is copied). Measure and fix with `MappedArray` in P2-T1 (feeds ISSUE-015). Also: decide how an installed service finds `config/` (moved from P1-T3 to the service task, user-approved 2026-12-12).
- Review round 2 (same reviewer, after the fixes): all of the above confirmed fixed; new findings, all fixed:
  - **medium** — an interrupt (Ctrl-C) between entering the busy section and the `try/finally` could leave it marked busy; a later `stop()` then deferred the close forever (camera leaked for the process). Fix: the busy section is entered inside the `try`; `_leave_busy()` is safe when nothing was entered and keeps the deferred camera referenced until it is closed; `stop()` from another thread also closes a deferred camera.
  - **low** — `poll_interval` validated to (0, STOP_WAIT_S/4]; after a fallback close, the reader's error is `SourceStoppedError`, not `SourceFailedError`; `stop()` docstring states the close is deferred on the reader's own thread (P1-T3 must wait for the reader before reopening).
  - **low** — profile loader refuses symlinks and compares the opened file with `lstat` of the path, so a symlink swapped in after the check is refused.
  - **low** — timing-dependent tests replaced by event-driven ones.
- Regression tests: `tests/unit/test_picamera2_source.py` (`stop_before_start…`, `stop_while_camera_is_opening…`, `stop_cancelling_the_job…`, `stop_waits_for_a_request_being_copied…`, `first_error_wins…`, `stop_on_the_reader_thread…`, `interrupt_inside_read…`, `stop_fallback…`, `poll_interval_is_validated`, `capture_error…`, `timestamp_going_backwards…`), `tests/unit/test_synthetic_source.py::test_stop_before_start_makes_start_fail`, `tests/unit/test_profiles.py` (duplicate key, schema_version, symlink).
- Evidence: synthetic (fake Picamera2) + physical camera rerun.

### ISSUE-015 — 120 fps mode delivers ~80–100 fps (frames dropped), also with native rpicam-vid
- Date: 2026-12-12 · Sprint/Task: S1/P1-T2 (feeds P2-T1 and gate G1) · Severity: high (for G1) · Status: open
- Symptom (physical camera, 30 s per mode, non-human target): `Picamera2Source` delivered eye-120 **79.4 fps (33.8 % drops)**, wide-56 **40.1 fps (28.4 %)**, full-14 13.97 fps (0.24 %). Applied FrameDuration matched the profile (120.13 / 56.03 / 14.00 fps). Pi 41 °C, `throttled=0x0`.
- Diagnosis so far (eye-120, YUV420 1536×864, 4 ms, gain 2; 5–6 s runs, throwaway scripts, nothing saved):
  - bare Picamera2 `capture_request()` loop: 97.7 fps (no copy), 99.6 fps (with Y copy); job + `wait(0.05)` polling: 102.0 fps;
  - Picamera2 `post_callback` (camera thread, no round trip): 89.5 fps with Y copy; 97.8 fps counting only;
  - config variants (counting only): 12 buffers 65.4 fps (worse), `queue=False` 102.0, `raw=None` 101.9, `raw=None`+`queue=False`+8 buffers 64.8 (noisy);
  - **native `rpicam-vid --codec yuv420 -o /dev/null` at the same settings: 88.7 fps, 171 gaps > 12.5 ms.**
- Root cause: mainly the Pi 4 camera pipeline (ISP producing YUV420 at 1536×864×120 ≈ 159 Mpixel/s), not Python: the C++ app shows the same limit. The adapter plus the test loop cost a further ~20 fps (79 vs ~98) through Picamera2's request round trip per frame.
- Fix / workaround: none yet; outside P1-T2 acceptance (open, configure, metadata, controls). Candidates for P2-T1 (measure) and G1 (decide): (a) take frames from Picamera2's `post_callback` into a bounded queue (removes the per-frame round trip; fits FrameBus P1-T4); (b) bypass the ISP with the raw Bayer stream (unicam only) and build the grey image ourselves; (c) smaller output or lower frame rate; (d) a native capture path (G1 option C/D). Needs a user decision after P2-T1 numbers.
- Sprint 1 gate runs (2026-12-14, same test, after the ownership hw tests in the same pytest run, Pi 45–52 °C, `throttled=0x0`): eye-120 77.4–78.4 fps (~35 % drops), wide-56 37.1–37.3 fps (~33.5 %), full-14 14.00 fps (0 %): 2–7 % below the P1-T2 numbers. The per-frame read path did not change in Sprint 1; not investigated (temperature, test order, noise). P2-T1 must measure with the `camera-benchmarking` method before any conclusion.
- Regression test: `tests/hw/test_picamera2_camera.py` prints measured fps and drop % per mode; P2-T1 adds pass/fail thresholds.
- P2-T1 (2026-12-15, physical camera, 10 min per mode, `scripts/frame_timing.py`): eye-120 73.8 fps (38.6 % drops), wide-56 36.1 fps (35.5 %), full-14 14.00 fps (0 %). **Main cause found: ISSUE-033** (the `ondemand` governor keeps the ARM/core clocks low; with full clocks eye-120 gives 98.6 fps). Workaround D18 (2026-12-15): eye tracking at 60 fps (`eye-60`, 0 drops). Stays open for 120 fps (clock experiment later, then G1).
- Evidence: physical camera.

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
- Regression test: n/a for the cable itself (hardware). Since P1-T3, `Picamera2Source.start()` turns Picamera2's `No camera number 0 found` / `Camera(s) not found` into `SourceFailedError("no camera detected: power off, reseat the camera ribbon, then boot …")`; covered by `test_no_camera_detected_says_how_to_fix_it` (synthetic).
- Evidence: physical camera.

### ISSUE-002 — Arabic text from the IrisKey PDF extracts reversed
- Date: 2026-12-12 · Sprint/Task: discovery (tooling) · Severity: low · Status: workaround
- Symptom: `pdftotext` output has Arabic in visual (reversed) order; `-layout` drops Arabic glyphs.
- Root cause: PDF stores Arabic in visual order.
- Fix / workaround: `pdftotext -enc UTF-8 -raw`, then reverse each Arabic line and re-reverse Latin/digit runs (script used during discovery, not kept in repo). Tables still lose structure; read numbers carefully.
- Regression test: n/a: one-off tooling.
- Evidence: n/a.

### ISSUE-001 — Camera busy because an old `rpicam-vid` holds the camera
- Date: before 2026-12-12 (reported by user) · Sprint/Task: S1/P1-T3 · Severity: medium · Status: fixed (preview stream from the owner process still planned in P1-T7)
- Symptom: camera-busy error when starting a new capture while an earlier `rpicam-vid -t 0 … tcp://0.0.0.0:8888?listen=1` was still running.
- Root cause: libcamera gives a camera to one process only; the old stream process was never stopped.
- Fix / workaround: manual: `pgrep -af 'rpicam|libcamera'` then `kill -TERM <pid>` (not `-INT`: a background job started by a script ignores SIGINT, ISSUE-017). In code (P1-T3): `camera.ownership.owned_camera()` takes a lock file (a second IrisKey owner gets `CameraBusyError` naming its PID), checks for `rpicam-*`/`libcamera-*` processes (named in the error with the `kill -TERM` hint), maps libcamera EBUSY to `CameraBusyError`, and stops the camera and frees the lock on exit, SIGINT/SIGTERM/SIGHUP and atexit (ISSUE-019 made the close itself bounded). Preview stream from the same process: P1-T7.
- Regression test: `tests/hw/test_camera_ownership.py` (4 tests: IrisKey owner busy, `rpicam-hello` named + libcamera busy mapped, same process recovers after busy, 10 open/read/kill cycles never busy) and `tests/unit/test_ownership.py`.
- Evidence: physical camera (hw tests, 2026-12-14) and user report.
