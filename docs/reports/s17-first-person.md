# First comparison with another person (2026-12-25)

Evidence: **physical camera** recordings, compared as **replay** on the Pi. A second adult agreed that pictures of the eye are
taken and kept on the Pi (encrypted, code `s002`, a strip with one eye, not the face). Light of the room and a white LED
lamp, no infrared. Numbers only; no picture left the Pi except the live view for the operator (over SSH, not stored).

| | Accepted as the owner's saved eye | Distance |
|---|---|---|
| The other person, recording 1 (55 pictures) | **0 of 55** | 0.437 to 0.471 |
| The other person, recording 2 (9 pictures) | **0 of 9** | 0.450 to 0.476 |
| The owner's own eye, earlier recordings (68 pictures) | 67 of 68 | |

The limit is 0.32. All pictures of the other person against all pictures of both eyes of the owner: 6464 pairs, **lowest 0.423**,
none below the limit.

**The two recordings of the other person show the same eye**, although the second one was meant to be the other eye: 495 of 495
pairs are below the limit (median 0.249, highest 0.308). So the comparison also recognises this second person again about
three minutes later. Which eye it is, nobody noted.

## What this shows, and what not

- For the first time a real stranger was refused, clearly and every time.
- **One person, one eye.** That says nothing about how often a stranger is accepted. For a claim of 1 % about 25 people are
  needed, each on two days (Sprint 17).
- The program's own quality check, iris code and limit were used, but not the live `verify` (no liveness yet).
- The unexplained "same eye" of ISSUE-108 stays unexplained. These numbers make a mix-up of the persons more likely than a
  wrong answer, but they do not prove it.

## What helped with the recording

Without a picture for the operator two attempts gave nothing usable (eye 15 to 17 cm away, or beside the kept strip). With a
live view and the words "come closer" / "good" the first set had 55 good pictures of 55. VLC was not usable for it: it fell
behind; a browser showed the same stream without delay.
