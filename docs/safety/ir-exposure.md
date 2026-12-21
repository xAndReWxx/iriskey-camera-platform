# IR exposure calculation (P6-T1) — TEMPLATE

Status: TEMPLATE — not approved

> **Do not switch on any IR source near a human eye until this document is filled in,
> checked against the primary sources, and approved by the user and the supervisor
> (D3).** The software refuses IR unless the status line reads
> `Status: approved (YYYY-MM-DD, names)`, no placeholder is left, and the file's SHA-256
> is both in the local config and in `APPROVED_EXPOSURE_SHA256` in
> `src/iriskey/safety/ir.py` (added only in a reviewed commit). An edited file is
> refused at the next start (`iriskey.safety.ir.check_exposure_doc`).
>
> The formulas below were written by an AI assistant from memory of the standards.
> **Every limit and factor must be checked against the original texts** before use:
> ICNIRP 2013 guidelines on limits of exposure to incoherent visible and infrared
> radiation (Health Physics 105(1):74–96, 2013) and IEC 62471:2006 / CIE S 009
> (photobiological safety of lamps and lamp systems). Where they differ, use the
> stricter value and write down why.

## 1. Source (from the datasheet — the user supplies these)

| Field | Value | Source (datasheet page) |
|---|---|---|
| LED part number | _____ | |
| Peak wavelength λp (nm) | _____ (expected ~850) | |
| Spectral half width (nm) | _____ | |
| Radiant intensity I_e at the drive current (W/sr) | _____ | |
| or total radiant flux Φ_e (W) | _____ | |
| Half-intensity angle ±θ½ (deg) | _____ | |
| Emitting area / apparent source size (mm) | _____ | |
| Drive current (mA), constant-current driver (P6-T2) | _____ | |
| Number of LEDs and their layout | _____ | |
| Optics or diffuser in front | _____ | |

If only Φ_e is given: for a Lambertian-like beam, I_e ≈ Φ_e / Ω with
Ω = 2π(1 − cos θ½) (an estimate; prefer a measured or datasheet I_e).

## 2. Geometry (from the rig)

| Field | Value | Note |
|---|---|---|
| Minimum eye-to-LED distance d_min (m) | _____ | the **closest** the eye can get, not the working distance (P2-T4: working ~0.125 m) |
| Apparent source angle α = D / d_min (rad) | _____ | D = emitting size; limits below use 0.011 ≤ α ≤ 0.1 (IEC 62471) |
| Accumulated exposure per session t (s) | _____ | software hard limits: ≤ 5 s per pulse, ≤ 25 % duty in 60 s, ≤ 120 s per session (`HARD_LIMITS`, A23) |
| Longest total exposure per day (s) | _____ | |

**Use the accumulated exposure time, not one pulse.** Under ICNIRP, repeated exposures
add up: with many sessions per day, or if the session cap is not trusted, evaluate the
t > 1000 s limit (100 W/m², 3.1). Never evaluate `18000·t^-0.75` at a single 5 s pulse.

## 3. Limits to check (verify each against the primary source)

### 3.1 Infrared radiation hazard to the cornea and lens (780–3000 nm)

- Irradiance at the eye: E_IR = I_e / d_min² (W/m²) — sum over all LEDs that can
  reach the eye at once.
- Limit (ICNIRP 2013 / IEC 62471): E_IR ≤ 18 000 · t^−0.75 W/m² for t ≤ 1000 s;
  E_IR ≤ 100 W/m² for t > 1000 s.
- **With the 10× margin (this project):** E_IR ≤ limit / 10.

| Quantity | Value |
|---|---|
| E_IR at d_min (W/m²) | _____ |
| Limit at t (W/m²) | _____ |
| Limit / 10 | _____ |
| Pass? | _____ |

### 3.2 Retinal thermal hazard, weak visual stimulus (780–1400 nm)

850 nm is barely visible, so there is no aversion response: use the weak-visual-
stimulus limit.

- Burn-hazard weighting R(λ) for 700–1050 nm: R(λ) = 10^((700 − λ)/500); at
  850 nm, R ≈ 0.50 (check the table).
- Radiance of the source: L_e = I_e / A_s (W/(m²·sr)), A_s = emitting area (m²);
  weighted L_IR = Σ L_e(λ) · R(λ) · Δλ ≈ L_e · R(λp) for a narrow LED.
- Limit (IEC 62471, exempt group, t > 10 s): L_IR ≤ 6000 / α W/(m²·sr), with α in rad
  (0.011 ≤ α ≤ 0.1). Check the ICNIRP 2013 form of this limit as well.
- **With the 10× margin:** L_IR ≤ limit / 10.

| Quantity | Value |
|---|---|
| A_s (m²) | _____ |
| L_e (W/(m²·sr)) | _____ |
| L_IR = L_e · R(λp) | _____ |
| Limit 6000/α | _____ |
| Limit / 10 | _____ |
| Pass? | _____ |

### 3.3 Other checks

- [ ] Visible red glow of the LED noted (not a hazard limit, but it is a stimulus for PLR).
- [ ] Skin thermal limit not relevant at these powers (state why, with numbers).
- [ ] Failure case: driver fault gives the maximum current the supply allows — recompute
      E_IR and L_IR at that current, or show a hardware current limit.
- [ ] Eye closer than d_min is mechanically impossible (chin rest / spacer), described.

## 4. Hardware safety (P6-T2; the software relies on it)

**On this Pi a GPIO line keeps driving its last level after the program dies**
(`/sys/module/pinctrl_bcm2835/parameters/persist_gpio_outputs` = `Y`, checked
2026-12-21, ISSUE-059). So if the program is killed (`kill -9`, out of memory) during a
pulse, the pin can stay **high** and nothing in software can switch IR off. The
software watchdog also needs the Python process to run: a frozen process or a long
native call delays it. Therefore:

- [ ] **Hardware time limit (required):** the driver is enabled only while the enable
      signal keeps **changing** (AC-coupled enable or a retriggerable one-shot such as a
      74HC123 / 555 monostable), or a one-shot caps every high pulse at ≤ `max_on_s`.
      A pin stuck high or low switches IR off within ≤ 50 ms (state the measured value).
      The software side for a toggling enable is added when the driver is chosen.
- [ ] Constant-current driver; the LED is never driven from a GPIO pin directly.
- [ ] Driver enable input is **active-high with its own pull-down resistor**, wired to
      GPIO BCM 17 (the IR role's only pin, pulled down at reset, A22).
- [ ] The existing sensor-controlled 3 W 850 nm boards (ISSUE-036) are **not** used, or
      their light sensor is defeated and their power goes only through the enable-gated
      driver: a board that switches itself on in the dark bypasses every interlock.
- [ ] Optional (needs approval, boot config): `pinctrl_bcm2835.persist_gpio_outputs=n`
      on the kernel command line, so a freed line returns to its pull. Not a
      replacement for the hardware time limit.
- [ ] Checked with a **visible LED** in place of the IR LED (no eye in front): off at
      boot; off after the program ends normally; **off within the time limit after
      `kill -9` while the pin is high** (during a pulse) (`docs/todo-for-user.md`).
- [ ] Optional 850 nm long-pass filter on the camera (P6-T3).

## 5. Software limits (fill in after 3.1 and 3.2)

The code's hard limits (`iriskey.safety.ir.HARD_LIMITS`) may only become stricter.
Write here the values the calculation allows, then set `ir.limits` in the config:

| Limit | Code hard limit | Allowed by this calculation | Configured |
|---|---|---|---|
| max_on_s | 5.0 | _____ | _____ |
| max_duty (in window_s) | 0.25 in 60 s | _____ | _____ |
| min_off_s | 1.0 | _____ | _____ |
| watchdog_s | 0.5 | _____ | _____ |
| max_session_s | 120 | _____ | _____ |

The effective on-time of a pulse can exceed `max_on_s` by the watchdog latency (about
50 ms, more under heavy load): use the hardware time limit as the bound in 3.1/3.2.

## 6. Approval

- Calculated by: _____ (date)
- Checked by (supervisor): _____ (date)
- Primary sources used (edition, page): _____

When both have signed off: replace the status line at the top with
`Status: approved (<YYYY-MM-DD>, <names>)`, remove the template notes and every
placeholder, commit the file, put its SHA-256 (`sha256sum docs/safety/ir-exposure.md`)
into the local config (`ir.exposure_doc_sha256`) **and** into
`APPROVED_EXPOSURE_SHA256` in `src/iriskey/safety/ir.py` in a reviewed commit. Any
later edit changes the hash: IR is refused at the next start until it is approved again.
