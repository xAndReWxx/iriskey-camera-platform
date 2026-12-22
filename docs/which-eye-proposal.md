# Proposal (S18-T1): which eye matched

Date: 2026-12-22 · Status: **PROPOSAL, waits for the user. No code is written.**

Wanted: right eye = open; left eye = open and send a silent alarm. The platform only reports which
eye matched. Nobody who watches the network, the screen or the logs may see the difference.

## 1. The smallest change to the signed event

One new field in `verify_result`:

```
"eye": "<64 letters and digits>"
```

- It is a keyed code: `HMAC-SHA256(eye.key, "iriskey.eye/v1" + event_id + attempt_id + value)`, with
  value `right`, `left` or `none`.
- The door program has the same `eye.key`. It calculates the three possible codes and sees which
  one is there. Without the key, the code looks random, and it is new for every attempt.
- **It is in every `verify_result`**, also for no match and no decision (`none`). So the size is
  always the same, and the field itself says nothing.
- `eye.key` is a new key, not `events.key`: a program that only checks signatures or keeps a log
  cannot read which eye it was.
- The door program still needs only the Python standard library.

To be exact: this is a keyed code, not encryption in the usual sense. For three known values it
hides just as well, if the key stays secret. The whole event also travels inside SSH, which
encrypts it.

**Other ways I looked at**

| Way | Why not |
|---|---|
| A plain field `"eye": "left"` | Anybody who can read a log on the Pi or the door computer sees it |
| AES-GCM encryption of a small text | Just as good, but the door program then needs an extra package. Choose this if you want "encryption" in the strict sense |
| A separate alarm event | An extra message shows that something happened |

## 2. How the platform knows which eye

- Enrolment gets `--eye right` or `--eye left`. The word is stored **inside** the encrypted file. The
  file names look the same for both eyes.
- `verify` always compares with **all** saved codes of the person and takes the closest, then makes
  the field. No early stop, so the time does not depend on the eye.
- If both eyes are inside the limit, or the two are too close to call: `no_decision`, "try again".
  Never a guess, because a wrong guess is a false alarm or a missed one.
- Two entries mean about twice the chance that a stranger matches. The match limit must be tested
  with both eyes (Sprint 17). How often the wrong eye is reported comes from Sprint 15 (S15-T4).

## 3. The door program

- **Which eye raises the alarm is a private setting of the door program.** It is not in the platform,
  not in an event and not in this repository.
- It opens the door and shows MATCH **first**, in the same way for both eyes. The alarm is handled
  after that, by a separate part that cannot slow down or change the first one.
- **An alarm that is sent only sometimes can be seen on the network, even when it is encrypted.**
  Therefore the door program sends one encrypted message of the same size after **every** attempt, at
  the same delay: "nothing" or "alarm". Only the receiver can read which.
- No contact with the receiver: keep trying, write it to a private log (`0600`), show nothing.
  Both kinds of message wait in the same queue, so the retries look the same too.

## 4. What it does not solve

1. **This repository is public.** Everybody can read that such an alarm exists, so a person who
   forces you can ask for "the other eye". The private setting in section 3 hides only which eye it is.
2. Somebody who has full control of the Pi or of the door computer can read the keys there.
3. If the camera cannot see the alarm eye well, there is no match and no alarm.
4. The message to a trusted person (S18-T5) goes through a phone network or a messenger. There the
   fixed size and time end; choose the way together.

## 5. What I need from the user

1. Is the field `eye` as a keyed code fine, or do you want strict encryption (AES-GCM)?
2. Is "no decision, try again" right when it is not clear which eye it was?
3. Is a message after every attempt fine?

## 6. Tests that must pass (S18-T2 to T4)

- Right and left: the event has the same fields and the same number of bytes; the time from the last
  picture to the event has no measurable difference over many attempts.
- Without `eye.key`, right, left and none cannot be told apart.
- Screen, sound, door and the visible log are compared step by step for both eyes; any difference fails.
- The receiver is down, slow, and back again: no alarm is lost, nothing is shown.

## 7. Looking right after the match (S18-T6, added 2026-12-23)

The user says this is very important, so it is planned together with the left eye, not later. Still a
proposal: **no code is written.**

- After a match the camera keeps watching for about 3 seconds. If the eye looks right for 2 of them,
  the result is "alarm". It works with both eyes.
- **"Right" is the right side of the person**, not of the picture.
- The answer travels in the same hidden field as the eye (section 1), so nobody can see it in the event.
- The camera must watch after **every** attempt, also without a match, and the result is sent only
  after that. Otherwise the extra time would show that something happened. Every attempt therefore gets
  about 3 seconds longer.
- **Light:** these seconds need infrared light too, inside the same limits (15 s in a minute, 5 minutes a
  day). It fits when the eye is found quickly. If aiming needed a second pulse, there may be too little
  light left: then there is a match, but looking right cannot be seen. The limits are not raised for it.
- **Mistakes:** people look around after a match. How often that gives a false alarm, and how often a real
  one is missed, must be measured first.
- Because this repository is public, the direction and the time should be private settings, like the eye
  in section 3.

Question for the user: may every attempt take about 3 seconds longer for this?
