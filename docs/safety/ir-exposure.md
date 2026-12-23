# IR exposure calculation (P6-T1, S8-T6)

Status: DRAFT — not approved

> **No infrared on any human eye until the user and the supervisor have approved this document
> (D3).** Only they may change the status line. The software refuses IR unless that line reads
> `Status: approved (YYYY-MM-DD, names)`, no empty field (`_____`) is left, and the file's
> SHA-256 is both in the local config and in `APPROVED_EXPOSURE_SHA256` in
> `src/iriskey/safety/ir.py` (added only in a reviewed commit). An edited file is refused at the
> next start.

## 1. Answer in short

| Light source | Smallest distance | Longest time | Can it be approved? |
|---|---|---|---|
| **A. The two 3 W boards on 5 V** (what the user owns) | **not known** | **not known** | **No.** The seller gives no light output. Our estimate at 12.5 cm is 1 to 9 times **above** the target |
| **B. Two LEDs with a real datasheet** (Vishay VSMY3850, at most 100 mA) | **8 cm** (calculated 7.1 cm) | no limit from ICNIRP; project limit 5 s per recording, 120 s per session, **5 minutes per day in total for both eyes** | **Yes**, after the checks in sections 5 and 6 |

**One rule covers everything:** the light at the closest place an eye can reach, with **all lamps on**,
must stay at or below **10 W/m² (1 mW/cm²)**. Then the cornea, the lens and the retina are all at least
10 times below the ICNIRP limits, **even if the light never goes off**.

To use the boards (A), measure them first (section 4). To use the LEDs (B), buy them and build the
circuit in section 5.

## 2. The facts

| Field | A: 3 W boards | B: VSMY3850 |
|---|---|---|
| Source | [shop page](https://microohm-eg.com/3w-infrared-ir-led-night-vision-light-for-raspberry-pi-camera/), read 2026-12-22 | [Vishay datasheet](https://www.vishay.com/docs/83399/vsmy3850.pdf), values from a search extract: check them in the PDF |
| Wavelength | 850 nm | 850 nm typical, 840 to 870 nm |
| Radiant intensity | **not stated** | 12 / 17 / **25 mW/sr** (min / typical / max) at 100 mA |
| Beam | not stated (a similar pair at [The Pi Hut](https://thepihut.com/collections/adafruit-leds/products/850nm-ir-led-modules): "FoV 90°") | ±60° |
| Current | "500 mA to 2 A" | 100 mA at most |
| Supply | "DC 3V – 5V"; the user connects them to the **5 V pin of the Pi**. The Pi Hut says **3.3 V** for the similar pair, not from the Pi, and warns that it "can get hot enough to burn you" | 5 V through a fixed resistor |
| Number | 2 | 2 |
| Closest eye position today | **0 cm: nothing stops the head** (user, 2026-12-22) | the same: a spacer is needed |

**Lamp the user plans to use (2026-12-23):** a
[1 W, 850 nm board with a lens and a light sensor](https://store.ichibot.id/product/1w-high-power-850nm-night-vision-surveillance-camera-dedicated-automatic-photosensitive-module-led-infrared-light-module/).
The page states no light output, beam, voltage or current, so it belongs to case A: **no safe distance is known
until the light is measured** (section 4). Because of the lens, the estimates below do not hold for it.

Two 3 W parts sold for the same use (datasheets found on 2026-12-22) give 400 mW and 1250 mW of light, and
one of them contradicts itself (400 mW over 140° cannot be 30 mW/sr). So the light of an unknown
board cannot be guessed safely.

## 3. The limits (ICNIRP 2013)

Checked on 2026-12-22 against the original text: *ICNIRP Guidelines on limits of exposure to incoherent
visible and infrared radiation*, Health Physics 105(1):74–96 (2013), **with its errata**
([PDF](https://www.icnirp.org/cms/upload/publications/ICNIRPVisible_Infrared2013.pdf)). The formulas are
in `src/iriskey/safety/exposure.py` with tests.

| Part of the eye | Limit | Place in the paper |
|---|---|---|
| Cornea and lens | 18 000 · t^−0.75 W/m² below 1000 s, then 100 W/m² | eq. 20, 21, p. 88 |
| Retina, light that the eye does not notice | 20 000 · t^−0.25 / α W/(m²·sr) below 100 s, then **6300 / α** | eq. 8, 9, p. 86. Eq. 9 is misprinted; the errata correct it |
| Weighting for the retina | R = 10^((700 − λ)/500), at 850 nm **0.501** | table 2, p. 84 |
| Smallest angle, averaging | α at least 0.011 rad, at most 0.1 rad | p. 85 to 86 |
| Repeated exposures | they add up, inside a window of up to 1000 s | p. 88 to 89 |

**Choices on the strict side**

- 10 times below every limit (project rule).
- The paper lets infrared LEDs count with a factor of 0.3 for the cornea (eq. 19). **Not used.**
- The source size is unknown, so the retina is calculated for the worst even source: all light from one
  spot of 0.011 rad. A larger, evenly bright source allows more light.
- All light of all lamps is counted as if it came from that one spot.
- The paper takes 200 mm as the closest distance for the retina, because the eye cannot focus closer.
  Here the real, shorter distance is used.

**Allowed light with the margin of 10** (synthetic: calculated)

| Light stays on for | Cornea and lens | Retina | Allowed |
|---|---|---|---|
| 5 s | 538 | 23.1 | 23.1 W/m² |
| 30 s | 140 | 14.7 | 14.7 W/m² |
| 100 s | 57 | 10.9 | 10.9 W/m² |
| 1000 s and more | 10.0 | 10.9 | **10.0 W/m²** |

For comparison, the paper gives about 10 W/m² of infrared at the cornea outdoors in sunlight (p. 80).

### Result for A (estimate only, not a basis for approval)

| Assumption for each board | Both boards at 12.5 cm | Distance for 10 W/m² |
|---|---|---|
| 400 mW of light, 140° | 12 W/m² | 14 cm |
| 400 mW, 90° | 28 W/m² | 21 cm |
| 1250 mW, 90° | 87 W/m² | 37 cm |

At 0 cm the light of such an LED is thousands of W/m². **Without a spacer no time is short enough.**

### "Only 3 to 4 seconds" (question of the user, 2026-12-23)

Short light helps, but less than one would think, because the retina limit falls slowly with time
(synthetic: calculated with `safety/exposure.py`):

| Light on for | Allowed with the margin of 10 | The ICNIRP limit itself |
|---|---|---|
| 3 s | 26 W/m² | 262 W/m² |
| 4 s | 24 W/m² | 244 W/m² |
| 16 recordings of 4 s in one session (64 s, they add up) | 12 W/m² | 122 W/m² |
| always | 10 W/m² | 100 W/m² |

- For the recordings of a data set the total counts, so the target stays **10 W/m²**.
- Even the brightest similar board (87 W/m² at 12.5 cm) would be under the ICNIRP limit itself for one flash
  of 4 s. So an injury at 12.5 cm is **not likely**, but it is **not shown** either: the real boards are not
  measured, at 5 cm the same light is 544 W/m², and question 2 in section 6 can make the limit much lower.
- **Distance helps far more than time.** The lamps need not be as close as the camera:

| Both boards, estimate | 12.5 cm | 30 cm | **50 cm** | 100 cm |
|---|---|---|---|---|
| 400 mW, 90° | 28 | 4.9 | **1.8** | 0.4 W/m² |
| 1250 mW, 90° | 87 | 15 | **5.4** | 1.4 W/m² |

**Proposal: camera at 12.5 cm, lamps at least 50 cm from the eye**, left and right of the camera. The estimates
are then below the target, and a head that moves 5 cm changes the light by about 20 % instead of 180 %.
This is still an estimate: the measurement in section 4 and the approval in section 8 stay necessary.

### Result for B (calculated from the datasheet maximum)

Both LEDs at the maximum, straight at the eye: 2 × 0.025 = 0.050 W/sr. E = 0.050 / d².

| Distance | Light | Part of the target |
|---|---|---|
| 7.1 cm | 10.0 W/m² | 100 % |
| **8 cm** (smallest allowed) | 7.8 W/m² | 78 % |
| 12.5 cm (planned) | 3.2 W/m² | 32 % |

Four LEDs instead of two: the smallest distance becomes 10 cm.

### Both eyes (Sprint 15)

The light reaches **both** eyes, also when only one is recorded. So every recording counts for the right
**and** the left eye. The daily time is counted once for both: 5 minutes a day in total, not 5 minutes
for each eye. The distance rule holds for the eye that is closer to a lamp.

## 4. What to measure or buy

**To use the 3 W boards (A):**

1. Borrow a **calibrated optical power meter** for 850 nm with a known opening (for example a
   photodiode sensor of 9.5 mm; ask the physics or optics lab).
2. Both boards on, at the highest voltage they can get, light sensors covered. Nobody looks at the light.
3. Hold the sensor where the eye will be, at the **closest** possible place, and at 2 or 3 longer distances.
   Move it a little sideways and write down the highest value.
4. `python scripts/ir_exposure.py --opening-mm 9.5 --reading 10=<mW> --reading 12.5=<mW> --reading 20=<mW>`

With a 9.5 mm opening the target is **0.71 mW**. Most likely the boards must be made weaker first.

**To avoid the measurement (B, recommended):** 2 × Vishay VSMY3850 (or another 850 nm LED whose datasheet
gives a **maximum** radiant intensity), 1 resistor 33 Ω / 1 W, 1 × 74HC123, 1 logic-level N-MOSFET that is
specified at 2.5 V gate voltage, resistors 10 kΩ and 100 kΩ, and the timing parts from section 5.

| Measured value | Result |
|---|---|
| Source that is used (A or B) | _____ |
| Current through the LEDs at the highest supply voltage (mA) | _____ |
| Light at the closest eye position, all lamps on (W/m²), only for A | _____ |
| Closest eye position, given by the spacer (cm) | _____ |

## 5. Hardware

### 5.1 Today: the boards must not switch on by themselves

Each board has a light sensor that switches the LED on in the dark. A face near the camera also makes it dark
(ISSUE-036).

1. **Switch the Pi off and unplug both boards from the 5 V pin.** Never plug them into the Pi again. Before the
   approval they may only be used as in section 5.5: printed eye, nobody in front.
2. Later, if the boards are used: cover the light sensor completely with black tape or black heat-shrink
   tube. The board then "sees" dark all the time and is on **whenever it has power**. So the power switch
   in 5.2 is the only thing that decides.
3. Check it with no person in front: in a bright room the board must react only to its power switch. Look at it
   through the camera, never directly.

Never connect the boards to a pin of the Pi that always has 5 V. Two boards can take up to 4 A by the seller's own
numbers, more than the Pi's supply can give.

### 5.2 Time limit in hardware

On this Pi a GPIO pin **keeps its last level** when the program is killed (ISSUE-059). So a separate timer must
switch the light off.

```
 3.3 V ────────────┬──────────────┬─────── 74HC123 pin 16 (VCC)
                   │              └─────── pin 2  (1B)   = always high
                 [Rext]
                   ├─── pin 15 (1REXT/CEXT)          5 V ──[33 Ω 1 W]──▶|──▶|──┐
                 [Cext]                                    two LEDs in series  │
                   └─── pin 14 (1CEXT)                                         │ drain
 BCM 17 ──┬──────────── pin 3  (1RD)      pin 13 (1Q) ──┬──────────── gate  MOSFET
        [10 kΩ]                                      [100 kΩ]                  │ source
 GND ─────┴──────────── pin 1 (1A), pin 8 (GND) ────────┴───────────────────────┴── GND
 Second half of the chip, not used: pin 9 and pin 10 to GND, pin 11 to 3.3 V.
```

- From the function table of the
  [74HC123](https://hallaweb.jlab.org/tech/Detectors/public_html/manuals/chip_specs/M-Z/philips/74HC_HCT123_3.pdf)
  (p. 6): with 1A low and 1B high, a **rising** edge on 1RD gives **one** pulse, and a **low** level ends it at
  once. So the program can switch off early, and a pin that is stuck high gives one pulse and then **dark**.
- Pulse length: a little longer than the longest recording, **between 5 and 6 s**. About 0.45 · Rext · Cext
  (from memory, check the datasheet); start with 1 MΩ and 10 µF (film or ceramic). Only the **measured** time
  counts.
- The timer does not stop a program that starts pulse after pulse. That case is safe because of the light level:
  10 W/m² may stay on.
- The resistor limits the current without any electronics: at most 86 mA at 5.25 V, also when both LEDs have an
  unusually low voltage of 1.2 V. If one LED fails as a short circuit: 123 mA through one LED, so less light in
  total than two at the maximum.
- For the 3 W boards the same timer and MOSFET switch their ground wire. The MOSFET and the supply must
  then carry the full current.

### 5.3 Spacer

A fixed frame (chin rest and forehead bar, or a tube in front of the lamps) must make it **impossible** to
bring an eye closer than the smallest distance. Today nothing stops the head.

### 5.4 Test before any eye, with a **visible** LED in place of the infrared LEDs

- [ ] Dark while the Pi starts, and dark after the program ends.
- [ ] Pin held high: dark after _____ s (10 tries, longest value; must be below 6 s).
- [ ] `kill -9` during a pulse: dark after _____ s (same limit).
- [ ] Pin low during a pulse: dark at once.
- [ ] Timer without power: dark.

Claude writes the test script after the user has confirmed the wiring. No GPIO output is switched on before that.

### 5.5 Set-up with a printed eye, nobody in front (allowed before the approval)

This finds the best place for the lamps, the focus and the exposure. **No human eye, also not "only for a
second".**

1. Each board gets its **own supply of 3.3 V** (at least 2 A, with a switch in the cable), **not 5 V** (ISSUE-098). Best: a lab
   supply set to 3.3 V with the current limited to 1 A. **No wire to the Pi.** Start with one board. The Pi and its GPIO have nothing to do with the light here.
2. Light sensor covered (5.1), so only the switch decides. Check through the camera that "off" is dark.
3. Everybody stays **behind** the lamps or at least **1 m** in front of them, and nobody looks into them. The light is
   faint red or not visible at all, so the eye does not protect itself.
4. Switch off **before** anybody moves a lamp, the print or the camera.
5. On for at most 1 minute at a time, then let the board cool. It can get hot enough to burn: do not touch it, no
   paper or plastic on it.
6. Print the eye with a **laser** printer on matt paper. Much ink of inkjet printers is nearly invisible in infrared
   (from general knowledge, check it with the camera).

## 6. Questions for the supervisor

1. Is a margin of 10 enough for this study, and may the target of 10 W/m² be used?
2. The retina is calculated for an evenly bright source. If a lamp has a small, very bright spot inside a
   large lens, the paper can be read more strictly (radiance of the spot, angle of the whole lamp): in the
   strictest reading, 1.2 W/m² instead of 10.9 W/m². The VSMY3850 has no large lens. Is the even
   source accepted for it?
3. Are there reasons to exclude somebody: eye surgery, no natural lens, eye drops that open the pupil?
4. IEC 62471 was not checked (no copy available). Does the university need it?

## 7. Software limits

`iriskey.safety.ir.HARD_LIMITS` may only become stricter.

| Limit | In the code | Needed by this calculation | Proposal |
|---|---|---|---|
| Longest pulse | 5 s | none at 10 W/m² | keep 5 s |
| Share of time on, in 60 s | 25 % | none | keep |
| Rest between pulses | 1 s | none | keep |
| Heartbeat | 0.5 s | none | keep |
| Total per session | 120 s | none | keep |
| Total in any 24 hours, both eyes together | 5 minutes, counted in a file (`app/day_light.py`, 2026-12-23) | none | keep **5 minutes** |

## 8. Approval (only the user and the supervisor)

- Calculated by: Claude (AI assistant), 2026-12-22. **An AI calculation is not an approval.**
- Values of the light source checked in the original datasheet by: _____ (date)
- Hardware tests of section 5.4 done by: _____ (date)
- Approved by the user: _____ (date)
- Approved by the supervisor: _____ (date)

After both have signed: change the status line, fill every empty field, commit the file, then put its
SHA-256 into the local config (`ir.exposure_doc_sha256`) and into `APPROVED_EXPOSURE_SHA256` in a
reviewed commit.
