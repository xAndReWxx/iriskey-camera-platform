# Enrol and verify (Sprint 14)

Two commands on the Pi:

```
.venv/bin/python -m iriskey enrol  --subject s001 --eye right   # save the iris code of one eye
.venv/bin/python -m iriskey verify --subject s001    # compare the eye with the saved code
```

`s001` is a pseudonym, never a name. The words for the person ("Come closer.", "Hold still.")
go to stderr, the events to stdout. **The exit code of `verify` never says whether the eye
matched**: read the signed `verify_result` event (or use the screen program, Sprint 16).

**Evidence:** the whole path only on drawn eyes (synthetic, `tests/replay/test_live_path.py`). `enrol` and the iris
comparison also on recordings of one real person (replay, `docs/reports/p5-t5.md`). `verify` was never run on a
real eye.

## What `verify` does

1. **Checks what it needs before the camera opens.** If something is missing it says so and ends
   with `no_decision`. Nobody is filmed for nothing.
2. **Aims.** It uses the newest picture only and says one thing at a time: closer, further, hold
   still, open your eye. Limit: 20 seconds.
3. **Waits 1.5 to 4 seconds.** Nobody can know how long. The eye must stay in place.
4. **Flashes the visible LED** for 0.2 s and records 4 seconds: a living pupil gets smaller.
5. **Watches 4.5 seconds more** (Sprint 18): did the eye look to one side, or up? Everybody hears the same words, and
   nothing shows what was seen.
6. **Decides.** It takes the **sharpest** good picture of the half second before the flash,
   checks that the picture with the smallest pupil after the flash shows the same iris at the
   same size, checks the reaction of the pupil, and only then compares with the saved code.

`enrol` aims the same way, takes the sharpest picture of each of 5 short parts of 2 seconds,
checks that they agree with each other, and saves **one** encrypted code. It does not flash.
`--eye right` or `--eye left` is the eye **of the person**. **Save each eye twice**: in the recordings of one person that
removed every wrong refusal (`docs/reports/sprint-15-part2.md`). A code is refused when it looks like the eye saved as
the other one (`saved_as_other_eye`), or not like the eye saved before (`not_the_saved_eye`).

## The three files it decides with (`config/verify/`)

| File | Holds | Exists? | Made in |
|---|---|---|---|
| `threshold.yaml` | the match limit, with the number of people it was tested on | **no** | Sprint 17 (about 30 people) |
| `liveness.yaml` | the normal range of the pupil reaction | **no** | Sprint 15 (own recordings, `docs/reports/p8-t3-plan.md`) |
| `threshold-demo.yaml` | a limit from published work, **not tested by us** | yes | used only with `--demo` |

A missing file gives `no_decision`. A file with a mistake stops the program with a message.
`--demo` changes the match limit only. It never skips the liveness check. Every result then says
`demo: true` in the signed event.

Format (the program refuses unknown or missing keys):

```yaml
# threshold.yaml
schema: iriskey.threshold/v1
threshold: 0.30            # from the evaluation report
code_format: iris-a24-v1   # must be the version in use
matcher: hdnorm-v1-s8-n10000-m2048
target_fmr: 0.01           # must be supported by the number of pairs of people
subjects: 30
genuine: 90
impostor: 435
report: docs/reports/p7-t7.md
```

```yaml
# liveness.yaml
schema: iriskey.liveness/v1
ca_bpd_min: 0.08           # example numbers, not measured
lat_min_s: 0.10
lat_max_s: 0.60
cv_min_mm_s: 0.5
subjects: 1
attempts: 5
source: docs/reports/p8-t3.md
onset_offset_ns: 0         # delay from the LED to the picture (P2-T5)
scale_source: calculated   # or configured: must be the same as in use
```

## Reasons for `no_decision`

| Reason | Meaning |
|---|---|
| `too_many_tries` | the limit of tries is used up (see below) |
| `no_templates`, `gallery_error` | nothing saved for this code / the saved file is damaged |
| `no_threshold`, `not_calibrated` | a file of the table above is missing |
| `no_stimulus` | the flash LED is not confirmed (`stimulus.wiring_confirmed: false`), or it refused |
| `aim_timeout` | the eye was not right within 20 seconds (with infrared: within the light that is allowed) |
| `light_limit`, `no_light` | the infrared light is used up for this minute or this day / it did not switch on |
| `frames_ended`, `quality` | the pictures stopped / none was good enough |
| `unclear` | it could be either of the two saved eyes: try again, never a guess |
| `liveness` | the reaction was missing, wrong, or of another eye; the `liveness_result` event names the check |

## Limits that protect

- **Tries:** 5 flashes in 10 minutes for the whole device (`verify.max_tries`,
  `verify.window_minutes`). The count is written before the flash, so ending the program does not
  hide it. A match takes back only its own try. The time is counted from the start of the Pi, not
  from its clock; after a restart the tries from before count as new ones.
- **Fixed exposure:** a profile with auto exposure is refused, and only pictures that really have
  the exposure of the profile count (the camera reports it with every picture).
- **Flash LED:** GPIO 27 is never touched while `stimulus.wiring_confirmed` is `false`.
- **Infrared:** off, and refused before the camera opens, until the safety document is approved (see below).
- **Nothing secret in the events or on the screen:** no distance, no score, no value of the pupil
  reaction, no subject code.

## Known limits

- **A good video can still pass.** Refused are: a print, a print that is swapped or moved, photos with
  a smaller pupil, and a video whose reaction comes at the wrong time. **Not** stopped is a device
  that *sees the flash* and then starts a video of the enrolled eye. A video that simply runs passes
  by luck in about 20 % of the tries (example numbers above); a second flash would make that about 4 %,
  but it does not stop the first kind.
  With infrared pulses (below) the flash time is less random: luck is then about 26 %.
  Idea, **not tested**: with infrared light and an 850 nm filter on the lens, phone and computer
  screens should look dark, because they give almost no infrared light. Prints stay visible, and the
  rules above refuse those. To be tested in Sprint 15 before anybody relies on it.
- The hint "closer / further" uses the size of the iris, which is a little different for every
  person. It is **not** a safety device: the smallest distance to a lamp needs a real spacer.
- The LED flash and the camera clock are the same clock on the Pi; the small delay between the
  LED and the picture is not measured yet (P2-T5).

## In the light of the room (red pictures, A39)

No infrared. The camera uses only the red part of the light: a brown iris is brighter there, the pupil is not.

**The lamp:** a bright **white LED** lamp beside the camera, at least 50 cm from the face. Do not look into it. **Never
a halogen, filament or heat lamp:** they give most of their power as infrared.

```
.venv/bin/python -m iriskey --config config/red-light.yaml enrol --subject s001 --eye right
.venv/bin/python scripts/eye_match.py --config config/red-light.yaml --subject s001
```

- Put **one** eye in front of the lens, about 12 cm away. The other eye is outside the search region.
- While you aim, the program measures the light and sets the exposure. After that it stays fixed.
- `eye_match.py` says `SAME EYE`, `NOT THE SAME EYE` or `NO ANSWER`. **It is a test of the iris comparison
  only: a photo of the eye would pass.** It sends no `verify_result` event. Never open anything with it.
- `iriskey verify` still ends with `no_decision` in this light: the flash LED and the liveness ranges are
  missing. Whether the reaction of the pupil can be measured in room light was not tried.
- Evidence: recordings of one person on one day (`docs/reports/p5-t5.md`).

## With infrared light (Sprint 15, not allowed yet)

**No infrared on any human eye before the user and the supervisor have approved
`docs/safety/ir-exposure.md`, also not for a few seconds.** The program refuses it: `ir.enabled` in the
config is not enough. It also needs the approved document, finished hardware, and a phrase that a
person types at the keyboard in every run. So the screen program cannot use infrared yet: it starts
`verify` without a keyboard. (The phrase stops accidents. It does not stop somebody who builds a program
that types it; the approved document and the config are needed in any case.)

When it is allowed, an attempt has short pulses with darkness between them (A38, ISSUE-082):

1. **Aim:** light for at most 5 seconds. If that was not enough, 1 second dark and once more.
2. **Dark** for 1 second.
3. **Measure:** light for 4.5 seconds. The flash comes 0.8 to 2.75 seconds after the light; then the pupil
   is watched for 1.7 seconds.
4. **Dark** for 1 second.
5. **Watch:** light for 4.65 seconds: did the eye look to one side or up? Only if that much light is left in this minute.
   After a second aiming pulse it often is not: then nobody can see a look, and the receiver of the alarm gets "trouble".
   With one aiming pulse an attempt has at most 14.15 seconds of light.

The light goes off at once when the eye is lost. All limits stay: 5 s at a time, 15 s in a minute,
120 s in one run, and 5 minutes in 24 hours for both eyes together (`light-day.json` beside the camera lock).

### Guided recordings of one eye

```
.venv/bin/python -m iriskey record-eye --subject s001 --eye right --day 1
```

- Refused before the camera opens: no approval, a clock that was not set by the network since the start of the
  Pi, not enough light left today, wrong day, too little space.
- 8 recordings (`--count`, at most 10) with 4 seconds of light each (`--seconds`, never more). It says which
  eye, counts down, rests in the dark, and says after each one whether it is good.
- `--flash`: one flash of the visible LED in every recording, at a random time. Needed for the liveness ranges.
- `--day 2` works at the earliest 12 hours after the last recording of day 1, for each eye separately.
- One eye and day: 32 s of light, about 3 GB on the card (calculated), about 3 minutes.
- Files: `eye-right-day1-<time>…` in the folder of the person, encrypted, and beside each a small encrypted
  `.note` with the times of the light and the flash. A recording without a `.note` does not count (no light, or
  not saved to the end). Old recordings are never touched.
- Ctrl+C: the light goes off at once, the last recording is still saved (up to about 20 s).

**Evidence: synthetic only** (drawn eye, simulated lamp).

## The screen program (Sprint 16)

`examples/consumer/iriskey_screen.py` is a separate program for the laptop or the door. It imports
nothing from IrisKey. For every attempt it makes a new random `attempt_id`, starts the verify
command, shows the words for the person, and then **MATCH**, **NO MATCH** or **NO DECISION**.

```
python examples/consumer/iriskey_screen.py --key-file events.key -- \
    ssh <user>@<pi> "cd <project> && .venv/bin/python -m iriskey verify --subject s001 --attempt-id {attempt_id}"
```

- `events.key` is a copy of the file from the Pi (`~/.config/iriskey/events.key`). Copy it over SSH,
  keep it private, never commit it. Who has this key can make a false MATCH.
- It shows an answer only if the signature is right, the event is at most 10 seconds old
  (`--max-age`), was not used before, and carries the `attempt_id` of **this** attempt.
- ESC or the time limit ends only this program. An attempt that runs on the Pi through `ssh` goes on
  to its own end (at most about half a minute); until then the camera is busy.
- No answer, or an answer it does not trust, is NO DECISION. The answer goes away after 5 seconds.
- Without `--demo` it never shows a demo or replay result as MATCH. With `--demo` the word DEMO
  stays on the screen all the time. For a live demo **both** programs need `--demo`: this one and
  the `iriskey verify` command.
- The clocks of both computers must agree within 5 to 10 seconds.
- On Raspberry Pi OS the window needs the package `python3-tk`; `--text` works without it.

Try it without a camera, on drawn eyes: `python scripts/screen_demo.py --case right` (also `other`,
`print`, and `--real` to see it without `--demo`).

## On a recording (tests, demo)

```
python -m iriskey verify --subject s001 --source replay --recording <folder> \
    --lock-dir <private folder> --onset-ns <time of the flash> --demo
```

The events then say `input: replay`. The recording must be sealed with the same data key.

## The silent alarm (Sprint 18)

One saved eye, or looking to one side or up after the match, can send a silent alarm. The platform only reports which eye it was and
where it looked, as a hidden code. **The door program decides** (`--alarm`), and at the door nothing shows it.
How it works and what it does not solve: `docs/which-eye-proposal.md`.

**Not ready for real use.** Tested on drawn eyes, and in 25 tries with one real eye through the test tool; that is no rate. How
often a wrong eye is reported and how often a look is missed or seen by mistake must be measured first, and there is no
liveness yet.

Set it up:

1. On the Pi: `.venv/bin/python -m iriskey init-keys` makes `eye.key` (keys that exist are kept).
2. Save both eyes, each one twice: `iriskey enrol --subject s001 --eye right`, then `--eye left`. A code from before
   Sprint 18 has no eye: it matches, but then the receiver gets "trouble" instead of an answer.
3. Copy `events.key` and `eye.key` over SSH to a private folder of the door computer. **Who has `eye.key` can read which
   eye it was.**
4. There, make a key for the receiver and give the receiver a copy: `python examples/consumer/iriskey_alarm.py make-key alarm.key`
5. Write the settings (names in the head of `iriskey_alarm.py`), mode 0600, never in a repository. What raises the
   alarm stands only there.
6. Test the way to the receiver: `python examples/consumer/iriskey_alarm.py test settings.json`
7. Start the screen program with `--alarm settings.json`.

How the person does it: after the flash the program says "Nearly done". **At these words** look clearly up or to the right, with
the eye and not with the head, and stay there until the answer comes. Up is easier: the lid goes up with the eye, and the camera
sees the whole pupil. To the right, half of the way is enough; at the very end the lid hides the pupil. Do not wait for the
end of the sentence: 1.8 of the next 4.5 seconds are needed. Do not look away before these words: that can spoil the
measurement, and then there is no match.

**Place of the screen:** not above the camera and not on the right side of the person. Somebody who only looks at the screen for
two seconds would raise the alarm. For the same reason a direction can be left out in the settings: `"alarm_look"` is
`"right"`, `"up"`, `"right, up"` or `"none"`.

### The sound (2026-12-28)

`python examples/consumer/alarm_receiver.py --key-file alarm.key` on a computer **in another room**. A sound beside the camera
would also warn the person who forces somebody.

- **Alarm:** a siren until somebody presses ENTER (`--minutes 5`: it ends by itself). A second alarm does not start a second
  sound. An alarm that nobody saw sounds again after a restart; a repeated message does not.
- **Trouble:** a short low sound, for example after a wrong key, or when the eye was gone too early after a match (somebody was
  pulled away, the camera was covered; also when a person simply leaves before the answer). **Test:** a short beep. **Nothing:** no sound, no word.
- At the start it beeps once. **If you hear nothing, the volume is off:** a program cannot notice that. A computer that sleeps
  warns nobody either.
- `--sound file.wav`: another alarm sound. On the Pi: `--device plughw:CARD=Headphones` for the 3.5 mm socket. It needs a
  speaker with its own power, or earphones. The output is muted after the installation; `alarm_receiver.py` does not change
  that: `amixer -c Headphones sset PCM 90% unmute`.
- It listens on this computer only. For another computer use an SSH tunnel (next part), or `--host <address>`.

The whole way on drawn eyes, without sound: `python scripts/screen_demo.py --case left` (also `look`, `up`, `right`).

### Try the alarm on a real eye (test tool, no liveness)

`scripts/alarm_live.py` recognises the eye like the live demo, watches it for 4.5 s, and sends the message through the real alarm
program. **A photo would pass, so open nothing with it.** It makes no signed event. One visit is one attempt: go away before
the next one. The private settings are the same file as for `iriskey_screen.py --alarm`; here it is on the Pi, with
`"receiver": "127.0.0.1:8765"`. On the laptop, the receiver in one terminal, and in another one:

    python scripts/who_screen.py --names <private file> --speak -- ssh -L 8092:127.0.0.1:8092 \
        -R 127.0.0.1:8765:127.0.0.1:8765 <pi-user>@<pi-host> "cd <pi-project-path> && .venv/bin/python \
        scripts/alarm_live.py --config config/red-light.yaml --subject s001 \
        --alarm ~/.config/iriskey/alarm.json --live-token {token}"

The screen says only MATCH, NO MATCH or NO DECISION. `--numbers <private file>` keeps where the pupil was during the 4.5 s, to
measure missed looks and mistakes; delete it afterwards.
