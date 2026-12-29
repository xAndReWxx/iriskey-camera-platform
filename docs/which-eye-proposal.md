# Proposal (S18-T1): which eye matched

Date: 2026-12-22 · Status: **approved by the user on 2026-12-25** (all four questions: yes). Section 8 says how it is
built and what was added.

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

## 8. How it is built (2026-12-25, A41)

The four answers of the user: the keyed code is fine; "try again" when it is not clear; one message after every
attempt; every attempt may take about 3 seconds longer.

**The hidden field.** `eye` = HMAC-SHA256(`eye.key`, "iriskey.eye/v2", `event_id`, `attempt_id`, value). The value has
two parts of fixed length: the eye (`right`, `left`, `none`) and where it looked (`none`, `right`, `left`, `up`, `blind`). Only a match
carries them; every other answer carries `none`, `none`. The event writer refuses a plain word in this field. `verify`
does not start without `eye.key` (`iriskey init-keys` makes it).

**Enrolling.** `iriskey enrol --eye right` or `--eye left`. The letter is inside the encrypted file, with the same length
for both. A code is refused when it looks like the eye that is saved as the **other** one, or not like the eye saved
before under the same word: one wrong word would be a false alarm, or no alarm. Codes from before have no word: they can
match, but nobody knows which eye it was.

**Looking right or up** (up since 2026-12-29, A42). After the flash measurement the platform says "Nearly done" to
everybody and watches for 4.5 seconds, after **every** measured attempt. A look counts when the pupil gets narrower in one
direction **and** moves at least 3 mm in that direction, as a turned eye does (about 23 degrees); a head that only moves does
not count. The person must look there 1.8 seconds longer than anywhere else (`verify.look_hold_s`). A look to the upper right is
both right and up; the nearer one counts. A look up needs a free upper edge of the pupil: a lid that hangs over a straight eye
looks the same otherwise (ISSUE-116). How the rule is judged: `scripts/look_benchmark.py` (ISSUE-120).

**Same time (added while building).** Searching for an eye that looks away takes longer than following one that looks
straight. So everything comes at a fixed moment, not when the program is ready: "Nearly done" 0.5 s after the last picture
of the measurement, "Done" (and the end of an infrared pulse) 0.4 s and the answer 1 s after the watching. No words are said while it watches, because "I cannot
see an eye" would show that somebody looked away.

**The door program** (`examples/consumer/iriskey_screen.py --alarm <settings>` and `iriskey_alarm.py`):

- Which eye and which side raise the alarm is in a private settings file, never in the platform or in this repository.
- The answer is shown first. After that a separate thread reads the hidden code and puts **one sealed message of 60
  bytes** into a queue file, for every attempt. It is sent after a fixed delay. "Nothing" and "alarm" look the same in
  the file and on the network, and wait in the same queue when the receiver does not answer.
- The receiver answers with a code only it can make. Only then is the message removed: a false receiver cannot
  swallow an alarm.
- The queue file is written at once, on its own thread, also while the network is slow. Only one door program can use
  it at a time. Messages that the present key cannot read are moved aside, because they would block the queue.
- A third kind of message, "trouble", tells the receiver that the hidden code could not be read (wrong `eye.key`, or another
  version), that the matched code has no eye, that waiting messages could not be read, or that the eye could not be seen for
  1.8 of the 4.5 seconds after a match (`blind`: the person was pulled away, or something covered the camera). Nothing of
  this is shown at the door.
- `alarm_receiver.py` makes the noise (since 2026-12-28; before that it was a simulation). The message to a trusted person
  (S18-T5) is not built. A receiver must do the same work for every kind before it answers: store the message, answer, and
  only then show it or send it on. Otherwise the time of its answer tells which kind it was.
