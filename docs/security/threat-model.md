# IrisKey threat model (Sprint 13, P10 final gate)

Status: corrected by the full audit (2026-12-22); to be reviewed by the user. **No live path
exists yet:** everything about match and liveness below was tested only on drawn eyes. Scope: one Raspberry Pi 4 with the eye camera, the optional
preview to a laptop, event consumers. The platform **reports**; it never opens a door
(D5).

## 1. Assets

| Asset | Where | Protection |
|---|---|---|
| Eye recordings (biometric) | `~/iriskey-data/subjects/<code>/` (SD card) | sealed ChaCha20-Poly1305 per file, bound to subject/recording/name (A17); 0700/0600 (S5); deletion `delete-subject` (A19) |
| Iris templates (biometric) | same folders, `.iktpl` | sealed, bound to subject + name, versioned format, strict parse (A26) |
| Data key | `~/.config/iriskey/data.key` | 0600 in 0700, outside data dir and repo (checked at start); user keeps a backup off the Pi |
| Preview token, events key | `~/.config/iriskey/` | same as the data key |
| Which eye matched, and a look to one side or up (silent alarm) | `verify_result.eye`, `eye.key` | keyed code, new in every event, same length (A41, A42); `eye.key` like the data key, a copy only on the door computer |
| Code-to-person list | off the Pi, never in the repo | procedure (A19) |
| Decisions (match / liveness) | events | HMAC-signed (A29); decisions and counts only (A26, A28) |
| Eyes of participants | the rig | IR interlock + hardware time limit (Sprint 8, ISSUE-059), LED < 3 Hz (A28), consent (P6-T4) |

## 2. Trust boundaries and entry points

1. **LAN / SSH**: only SSH listens (S6). The preview listens on loopback by default
   (A13); viewers must answer an HMAC challenge (A18).
2. **Config files** (`config/*.yaml`): safe YAML, strict schemas, no path traversal (S7);
   modules by name from an allow-list (P4).
3. **SD card**: anyone with the card can read files but not open sealed ones without the
   key; they can delete or swap files: swaps fail authentication (A17, A26).
4. **Event consumers**: receive signed events; must check signature, duplicates and age
   (`examples/consumer`).
5. **The camera scene** (presentation attacks): prints, screens, glass eyes.
6. **The repo** (public): no secrets, hosts, paths or biometric data (S3, S4, LOCAL.md).

## 3. Threats (STRIDE) and mitigations

| # | Threat | Mitigation | Residual risk / open |
|---|---|---|---|
| T1 | Spoofing the subject with a printed iris or a screen | light-reflex liveness bound to the capture (A28); the eye after the flash must match the eye before it (A34); quality gate | **The random flash time (A29) is not built**: a video that shows a reflex at a known time passes. **Not detected at all:** a printed or textured contact lens on a living eye, and a print with a hole over a living pupil. Liveness is not calibrated (it never passes); no hardware test has been run (X12-abuse-hw) |
| T2 | Spoofing events (fake "match") | HMAC-SHA256 signatures, duplicate and age checks in consumers | key on the Pi; a stolen key forges events; consumers must be written correctly |
| T3 | Tampering with templates/recordings on the card | authenticated encryption bound to place; damaged gallery → `gallery_error`, never "no match" | an attacker can delete files (denial of service) |
| T4 | Hill-climbing a fake against scores | no distances or feature values in events (A26, A28) | a caller of the Python API sees `best_hd`; the number of tries is not limited yet (needed in the live path) |
| T5 | Information disclosure: plaintext frames | sealed files, no temp plaintext; core dumps off (`LimitCORE=0`) | swap stays in compressed RAM since the user's setting of 2026-12-22 (ISSUE-075; the gate line `S5-swap` checks it; a new Pi needs the setting again); frames in RAM while running; the preview sends video (authenticated; plain on LAN with `allow_lan`) |
| T6 | Disclosure through logs/events | scalar-only events, S9 gate, safe `repr` of templates (ISSUE-061) | — |
| T7 | Denial of service: disk full, camera loss | reserve space, exit 4 (no restart loop), supervised restart for camera loss (A14) | SD card wear |
| T8 | Elevation of privilege | non-root service user, systemd sandbox (`deploy/systemd`) | not installed yet; `systemd-analyze security` score to record |
| T9 | Eye injury from IR | software interlock (A23) + required hardware time limit (ISSUE-059) + approved exposure document pinned in code | no IR hardware yet; the calculation is a template |
| T10 | Seizure risk from the LED | < 3 Hz hard limit per pin, on-fraction and session caps (A28) | LED stays on after `kill -9` without a hardware limit |
| T11 | Supply chain | pip-audit on the pip lock (S2); offline wheelhouse; runtime packages from apt | apt packages not audited (ISSUE-013); the lock has no hashes (ISSUE-065) |
| T12 | Wrong person deleted / data kept | `delete-subject` dry run first, refused while the camera is owned | supervisor back-off window (ISSUE-051) |
| T13 | Restored files: a deleted template (or a deleted subject's templates under a reused code) copied back from an old card image still authenticates | **never reuse a subject code** (procedure, A19) | per-subject seal generation not built (ISSUE-065) |

| T14 | Somebody who forces the person sees that an alarm was sent (event, log, screen, network, or the time) | hidden code in every answer; no words while it watches; the answer leaves at a fixed moment; the door program sends one equal message after every attempt (A41, Sprint 18) | the repository is public: such a person knows that an alarm can exist and can watch the eye itself; the end of the camera session was not compared on a real camera |
| T15 | An alarm is lost or false: wrong eye reported, a look missed, receiver not reached | never a guess between two eyes; a code under the wrong word is refused; queue file, retry, answer that only the real receiver can make; "trouble" when the code cannot be read | rates on real eyes not measured (S15-T4 has 36 tries of one night); a cut network is noticed only when the receiver misses the person, not by itself |

## 4. Not covered

Physical theft of the Pi with the key (the key is on the same card: full disk
encryption or a hardware key would be needed); side channels; an attacker with root on
the Pi; certified PAD evaluation (not ISO/IEC 30107-3).

## 5. Review

Re-run this table at each release, together with the full sprint gate (S1–S9) and both
review agents.
