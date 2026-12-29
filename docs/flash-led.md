# The flash LED (GPIO 27) for the liveness check

One small **white** LED flashes for 0.2 seconds. The pupil of a living eye gets smaller after about a quarter of a
second; a photo does not. Status: **not built yet**. `stimulus.wiring_confirmed` stays `false` until the tests below pass.

## Parts

| Part | Number | Why |
|---|---|---|
| white LED, 5 mm, ordinary (20 mA) | 1 | **never an infrared or a 1 W / 3 W LED** |
| NPN transistor: 2N2222, BC337 or BC547 | 1 | GPIO gives 3.3 V and little current; a white LED needs about 3.1 V |
| resistor 120 Ω (100 to 150 Ω) | 1 | current of the LED: (5 − 3.1 − 0.1) V / 120 Ω = 15 mA |
| resistor 1 kΩ | 1 | current out of GPIO 27: (3.3 − 0.7) V / 1 kΩ = 2.6 mA |
| resistor 10 kΩ | 1 | keeps the LED dark while the Pi starts |
| breadboard, wires | | |

## Wiring

```
 Pi pin 2  (5 V) ────[ 120 Ω ]────►|──── collector
                                  LED        │
                            long leg here    │
                                             │
 Pi pin 13 (GPIO 27) ──┬──[ 1 kΩ ]──── base  │  NPN transistor
                       │                     │
                    [ 10 kΩ ]                │
                       │                     │
 Pi pin 14 (GND) ──────┴──────────────── emitter
```

- The **long leg** of the LED goes to the resistor of 120 Ω, the short leg to the collector.
- The **5 V** wire touches nothing but the 120 Ω resistor. 5 V on GPIO 27 destroys the Pi.
- The legs of a transistor differ from type to type. Flat side towards you, legs down, from left to right:

| Type | left | middle | right |
|---|---|---|---|
| BC547, BC337 | collector | base | emitter |
| 2N2222A in a plastic case, marked PN2222A | emitter | base | collector |
| 2N2222A in a plastic case, marked P2N2222A | collector | base | emitter |
| 2N2222A in a metal case | see its data sheet | | |

## Where it goes

- 3 to 5 cm beside the lens, about 12 to 15 cm from the eye, turned towards the face, **not straight into the eye**. A piece of
  white paper or matt tape in front of it makes the light soft.
- Fix it so that nobody moves it. Its place belongs to the measurement: after a change, measure again.
- The white lamp of the room stays on as before.

## Limits

- An ordinary 5 mm LED at 15 mA for 0.2 s is far below the limits for the eye. The program allows less than 3 flashes in a
  second, at most 30 % of the time, and at most 50 in one run; no setting can change that (`stimulus/controller.py`).
- After a hard stop of the program during a flash the LED can stay on (ISSUE-059): pull the 5 V wire. It is not dangerous, but do
  not look into it.
- People who react to flashing light (epilepsy) do not take part.

## Steps

1. Switch the Pi off and unplug it. Build the circuit.
2. Look at three things: 5 V only at the 120 Ω resistor; the long leg of the LED there; the legs of the transistor.
3. Switch the Pi on. **The LED must stay dark.** If it lights, unplug the Pi and look for the mistake.
4. In a terminal on the Pi: `.venv/bin/python scripts/led_check.py look` and count the flashes.
5. Put the LED 20 to 40 cm in front of the camera, no eye there: `.venv/bin/python scripts/led_check.py delay`.
6. Put it in its place beside the lens. Then set `stimulus.wiring_confirmed: true` in the config.
7. The reaction of your own eye: `scripts/plr_try.py`.
