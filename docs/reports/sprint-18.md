# Sprint 18: silent alarm

Date: 2026-12-25 · Branch `sprint18/silent-alarm` · Evidence: **synthetic** (drawn eyes, simulated receiver on the same
computer). Nobody was in front of a camera, and no message left the computer.

The user approved the four choices of `docs/which-eye-proposal.md` on 2026-12-25. How it is built: section 8 there, A41.

## What works now

| Task | Result |
|---|---|
| S18-T1, T2: which eye, hidden | `iriskey enrol --eye right` / `left`; every `verify_result` has a keyed code that only the door program can read |
| S18-T3: door program | the screen shows the same words at the same moment; a test compares four cases and fails on any difference |
| S18-T4: simulated receiver | tested with a receiver that is down, slow, false and back again, with a restart and with a full disk: no alarm lost |
| S18-T6: looking right after the match | works on drawn eyes; on a real eye since 2026-12-29 (last part of this report) |
| S18-T5: message to a trusted person | **not built**: the user names the person and the way first |

The whole way, from pictures to the receiver (`scripts/screen_demo.py`):

| Drawn case | The door shows | The receiver gets |
|---|---|---|
| right eye | MATCH (DEMO) | nothing |
| left eye | MATCH (DEMO) | **alarm** |
| right eye, then looks right | MATCH (DEMO) | **alarm** |

## What is compared, so that nobody can see it

For right, left, looking right, looking left and going away after the measurement (one test each run, any difference fails):

- the events: names, order, fields, visible values and length;
- the words and hints for the person (none while it watches);
- the moment of the answer, on the clock of the pictures;
- the screen, the private log of the door program, the size and the delay of the message, and the empty queue afterwards.

**Found while building:** an eye that looks away takes longer to search, so the answer would have come a little later. Now
the answer leaves at a fixed moment, 1 second after the watching ends.

**Found by the code review and fixed:** the same leak one step earlier, in the moment of "Done" and in the end of the
infrared light (ISSUE-109), and seven weak points of the alarm; the worst one: a single message that nobody can read
blocked every later alarm (ISSUE-110). The new timing tests use a clock that goes on while the program works, and fail on
the old version. A second review of the fixes found five smaller points, fixed as well. Known limit: the 60-picture mode
(meant for infrared, not allowed today) can still fall behind during the measurement (ISSUE-109).

On the Pi, without the camera: the decision takes 0.18 to 0.19 s (drawn eyes), so it fits into that second. A picture without a pupil
takes 13 to 16 ms (median) and at most 65 ms in the red light mode (real recordings), so the margins of 0.4 and 0.5 s are enough
there.

## What is not shown

- **Nothing about real eyes.** How often a look is missed or seen by mistake is not known. People look around after a match.
- **How often the wrong eye is reported** is known only roughly: 0 of 36 tries, one person, one night; 11 to 63 % cannot be
  ruled out (`sprint-15-part2.md`). In 3 of 6 recordings the eye on the right of the picture gave no usable try. If that eye
  is the alarm eye, the alarm would often not come. Looking right with the other eye does not have this problem.
- A real `verify` on the camera still ends with `no_decision` (no liveness ranges, flash LED not confirmed), so there is no real
  alarm either.
- The receiver is simulated. A cut network is noticed only when the receiver misses the person.
- The repository is public: a person who forces somebody can know that such an alarm exists.

## Next

1. Both eyes on another day (S15-T1), and in the same session: look into the camera, then clearly to the right for 2 seconds.
2. From that: how often a look is found, and how often it is found when nobody meant it.
3. S18-T5: who gets the message, and how (user).

## Checks (sprint gate with `--sprint 18`, commit `c261884`)

| Machine | Result | Tests |
|---|---|---|
| Laptop | PASS | 2150 passed, 58 skipped (they need the Pi or Linux) |
| Pi, with the camera tests | PASS | 2208 passed, 1 skipped |

The first laptop run failed because of the tests, not the program (ISSUE-111).

## The sound, and the first tool for a real eye (2026-12-28, branch `feature/alarm-sound`)

Evidence so far: **synthetic**. The user asked for an alarm that can be heard, and for a test on a real eye.

- `alarm_receiver.py` is a real receiver now: a siren until somebody presses ENTER, no double alarm, and an alarm that nobody
  saw sounds again after a restart (`docs/verify.md`). It belongs in **another room**.
- `scripts/alarm_live.py` tries both ways on the camera without the liveness check, which `iriskey verify` cannot pass yet. It
  makes no signed event; `verify` is unchanged.
- Drawn eyes, from the picture to the siren: right eye: nothing; left eye: siren; right eye that looks right: siren; right eye
  that looks left: nothing. The screen shows the same words at the same moment.
- **Replay** (4 short recordings of 2026-12-24, one eye that looks into the camera): 0 of 157 pictures with a pupil counted as
  a look to the side. They last less than 2 s each, so they say nothing about a whole attempt.
- **Physical** (no camera): a test message went from the Pi through the SSH tunnel to the receiver on the laptop.
- A code review found 28 points (some of them twice) before the first use. The important ones: ISSUE-113 (the siren could stay silent) and ISSUE-114
  (a look could be missed, or seen where there was none).

## On a real eye (2026-12-29)

Evidence: **physical camera**, one person (`s001`), light of the room (profile `eye-red`), **no liveness check**
(`scripts/alarm_live.py`: a photo would pass). The siren was on the laptop; the person heard it and stopped it each time.

**The last version (commit `6243e1b`), one try each:**

| What the person did | Look that was seen | Siren |
|---|---|---|
| right eye, looks up at "Nearly done." | up, 3.7 s | **yes** |
| right eye, looks right | right, 3.8 s | **yes** |
| left eye, looks into the camera | none | **yes** |
| right eye, looks into the camera | none | no |

4 of 4 are right. **Four tries prove no rate**: how often a look is missed, or seen by mistake, is still not known.

**The way there** took 21 tries with older versions. They raised the alarm once (a look right) and gave "trouble" once. The numbers
of each try showed one fault after the other: ISSUE-115 (five causes) and ISSUE-116; the camera cable was ISSUE-117.

The person asked for a second direction, because looking right is hard to do: looking **up** (A42). The numbers agree: in an eye
that looks up the pupil was found in every picture; in one that looks right the lid often hides half of it.

What the 25 tries showed (numbers only; the file is deleted). What the person meant in each try was not written down, so this is a
judgement from the numbers:

| | Straight eye | Look up | Look right |
|---|---|---|---|
| Pictures | 1254 | 257 (4 looks) | 604 (14 looks) |
| Size in that direction / across it, compared with before (5 %, middle, 95 %) | 0.91, 1.00, 1.05 (1 %, middle, 99 %) | 0.87, 0.88, 0.91 | 0.67, 0.92, 1.22 (the lid) |
| Began after the words | | 0.8 to 3.3 s | 0.3 to 2.2 s |

- The limit for "narrower" is 0.92. A look up of this person reaches 0.88, so there is little to spare: a weak look up is missed.
- The head moved by up to 20 mm while the eye looked straight, and no look was seen in that.
- The last rule, run again over the numbers of all 25 tries, sees a look in 8 of them, and in none of the 8 tries
  without a turned eye (**replay**; the rule was made with 21 of these tries, so this is no independent test).

**After these tries** a code review found more cases in which a look is missed or seen by mistake (ISSUE-118, ISSUE-120), and the rule
was written anew. On drawn visits it is much better; **on a real eye it was not tried yet**.

**Still open:** the new rule on the real eye, rates (more tries, also other people and honest visitors who do not know about the alarm), liveness, and the same
with `iriskey verify`, which cannot match on a real eye yet.
