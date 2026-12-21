# Participant information and consent — TEMPLATE (P6-T4)

Status: TEMPLATE — not approved by an ethics committee

> Draft for the ethics submission. The project lead and the supervisor adapt it to the
> university's own form. **No participant other than the project owner before the
> committee approves (P6-T4).** No names, contact details or signed forms go into the
> repository: signed forms are kept on paper (or in the university system), and the
> subject code list (code → person) is kept off the Pi and out of the repo (A19).

## 1. Study title

IrisKey: close-range eye imaging (pupil tracking, pupil light reflex, iris recognition)
on a Raspberry Pi camera — research prototype.

## 2. What we ask you to do

- Sit at the camera rig with your chin on a rest, about ___ cm from the lens.
- Look at a mark for short recordings (each at most 5 seconds; about ___ recordings,
  about ___ minutes in total).
- For the pupil light reflex test: a small visible light blinks slowly (less than 3
  times per second, never flashing fast).
- [If approved] Near-infrared light (850 nm, invisible or a faint red glow) lights your
  eye during recordings. Its strength is calculated to be at least 10 times below the
  international safety limits (`docs/safety/ir-exposure.md`, version ____).

## 3. Who may not take part (exclusion criteria — complete from the study plan)

- Photosensitive epilepsy or seizures triggered by light.
- Recent eye surgery or an eye disease (e.g. ________________).
- Medication that affects the pupil (e.g. eye drops) on the day.
- Under 18 years old.
- ______________________________________________

## 4. Risks and discomfort

- Bright or blinking visible light can be uncomfortable; you can close your eyes or
  stop at any time.
- Infrared light: calculated to be at least 10 times below the exposure limits (see 2.).
  Each exposure is limited in time by the software and, independently, by a hardware
  timer in the light's driver, so the light also goes off if the software fails.

## 5. Your data

- Recordings of your eye are **biometric data**. They are stored encrypted on the
  device's SD card only, under a code (e.g. `s007`), never under your name.
- Recordings are never copied off the device; only numbers (e.g. pupil size, match
  scores) are used in reports. While you sit at the rig, the operator may watch a live
  view of the camera on the device's screen or on the operator's laptop through an
  encrypted, password-protected connection; that view is not stored.
- The link between your name and your code is kept separately by ________ (on paper
  / in the university system), never on the device and never in the code repository.
- Data is kept until ________ and then deleted (`delete-subject <code>`).
- You can ask for your data to be deleted at any time, without giving a reason, by
  contacting ________.

## 6. Voluntary participation

Taking part is voluntary. You can stop at any time, during or after the session,
without giving a reason and without any disadvantage.

## 7. Contact

Project lead: ________  ·  Supervisor: ________  ·  Ethics committee: ________

## 8. Consent (on paper; do not fill in here)

- [ ] I have read the information above and could ask questions.
- [ ] I do not meet any of the exclusion criteria.
- [ ] I agree to visible light stimulation.
- [ ] I agree to near-infrared illumination (only if approved for this study).
- [ ] I agree that coded recordings of my eye are stored and analysed as described.

Signature, date: on the paper form only.
