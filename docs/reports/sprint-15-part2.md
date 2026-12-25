# Sprint 15, part 2: two eyes as two entries (visible light)

Date: 2026-12-25 · Branch `sprint15/part2-two-eyes` · Evidence: **replay** on the Pi of physical camera recordings
of the user's own eyes (with consent, light of the room, **no infrared**). Numbers only; the pictures stayed on the Pi.

The plan has this part with infrared, after the safety approval. The red part of white light is enough for the iris
(A39), so S15-T3 and S15-T4 were done on the 8 recordings of 2026-12-25 (01:12 and 01:23, ten minutes apart; 55
pictures each, a focus sweep). The infrared version stays blocked.

## How it was measured

`scripts/two_eyes.py`, statistics in `src/iriskey/bench/two_eyes.py`.

- **Which eye is it?** Only the place in the picture says that, never the comparison. For this, at least 3 pictures of
  a recording must show both eyes, of about the same size and as far apart as two eyes are. 6 of 8 recordings do.
- **A try** is the most typical iris code of up to 5 good pictures in a row, like one run of `iriskey enrol`.
- **Enrolling**: one try of each eye (or two, or three, from different recordings) is stored, drawn 400 times. Tries
  from a recording that was used for storing are never tested in that draw.
- **The answer**: the closer entry, but only inside the limit (0.32, from published work) and only if the other entry is
  outside it and at least 0.05 farther away; else "unclear". This is the rule of `docs/which-eye-proposal.md`.
- The limit and the 0.05 were fixed before the first run. Changed after it: how an eye gets its label (the first way
  could label only 5 of 29 tries), the new quality check below, and, after the code review, how failures are counted.

## Result

| | Eye on the left of the picture | Eye on the right of the picture |
|---|---|---|
| Tries (recordings) | 25 (4) | 11 (3) |
| Accepted, 1 stored code per eye | 99.7 % | 95.0 % |
| Tries refused at least once, 1 stored code | 2 of 25 | 2 of 11 |
| Accepted, 2 stored codes per eye | 100 % (0 of 25 refused) | 100 % (0 of 11 refused) |
| **Reported as the other eye** | **0 of 25** | **0 of 11** |
| Highest rate that still fits 0 mistakes (95 %), if every try counted | 11 % | 24 % |
| The same, if only every recording counts | 53 % | 63 % |
| Recordings with both eyes in the picture, but no usable try of this eye | 2 of 6 | 3 of 6 |

Distances between two tries (normalised; same eye only from different recordings):

| Pairs | Number | Lowest | Median | Highest |
|---|---|---|---|---|
| Left eye with itself | 215 | 0.132 | 0.232 | 0.321 |
| Right eye with itself | 34 | 0.192 | 0.242 | 0.338 |
| **Left against right** | 275 | **0.408** | 0.462 | 0.498 |

- The two eyes of one person are as different as two people: there is a gap between 0.338 and 0.408.
- **Store two codes for each eye**, not one: run `iriskey enrol` twice. It removed all refusals of the right eye here.
- The eye that `iriskey enrol` saved in the live try is the one on the left of the picture: 25 of 25 tries match, and 0
  of 11 of the other eye. The upper lid hides part of the iris at the top of the picture and nothing at the bottom, so
  the camera stood upright and this is most likely the person's **right** eye. The person has not confirmed it.
- **The last line of the table is the real weak point.** The percentages count only tries that gave an iris code. The eye on
  the right of the picture was there in all three labelled recordings of the second session, but darker and not sharp: no
  usable try. This fits the live test, where the other eye was hard to aim. In real use the camera looks at one eye.
- Besides that, one group of 5 pictures of each eye did not agree with itself, and two recordings without a mark for
  the eye gave no try.

## The quality check got one more rule (ISSUE-107, A40)

In one recording the program would have said "not the same eye" to the right eye. The pupil outline was wrong: a shadow
inside the iris, about two thirds of the iris wide. The quality check let it pass.

| How much darker than the iris beside it | Pictures | Range |
|---|---|---|
| Real pupils, both eyes | 197 | 0.50 to 0.62 |
| Wrong outlines, 2026-12-25 | 6 | 0.22 to 0.32 |
| Older recordings (dim light, 2026-12-24), never matched | 12 | 0.26 to 0.37 |

New limit: 0.42 (`weak_pupil`). Such a picture now gives "no answer, try again" instead of a wrong answer. It is a share,
so the exposure does not matter. It explains why the older recordings never matched: all 12 of their pictures that passed
the old check fail this one. The four recordings of 2026-12-21 had no picture that passed.

## What this does not show

- **One person, one night, ten minutes.** The eye on the right was tested only within the same minute.
- The upper bounds are the honest answer to "how often is the wrong eye reported": not seen, but 11 to 63 % cannot be
  ruled out with so few recordings. The same holds for "100 % accepted". Sprint 18 needs a much better number.
- Nothing about strangers: that is Sprint 17.
- The limit 0.42 was chosen on the pictures in the table. Another day must confirm it (S15-T2).
- No liveness: a photo would pass this comparison.

## Still open in this part

- S15-T1 and S15-T2: the same on **another day**, both eyes, at least 4 recordings each.

## Checks (sprint gate, commit `4fdd661`)

| Machine | Result | Tests |
|---|---|---|
| Laptop | PASS | 2038 passed, 53 skipped (they need the Pi) |
| Pi, with the camera tests | PASS | 2091 passed, 1 skipped |

The code review found no fault in the program and four in the evaluation (failures that were not counted, an interval that
looked too certain, a label that hung on one dark spot, left-over pictures counted as a failed try). All four were
fixed before the numbers above were made.
