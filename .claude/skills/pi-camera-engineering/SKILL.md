---
name: pi-camera-engineering
description: Working with the IrisKey camera on the Raspberry Pi 4 - IMX708 NoIR modes, Picamera2 controls, focus, camera ownership and troubleshooting (camera busy, no camera detected, unverified sensor delays). Use before writing or debugging any code or command that opens the camera.
---

# Pi camera engineering (IrisKey)

Hardware facts and access are in `AGENTS.md`; SSH user/host in `LOCAL.md`.

## Before opening the camera
1. Only one process may own the camera. Check first:
   `pgrep -af 'rpicam|libcamera|picamera2'`. Stop only processes you started
   (`kill -TERM <pid>`: a background job started by a script ignores SIGINT, ISSUE-017),
   then check again with `pgrep`; ask the user about any other.
2. `rpicam-hello --list-cameras` must list `imx708_noir`. If "No cameras available!":
   the CSI camera is probed only at boot. Ask the user to power off, reseat the ribbon
   (Pi 4: contacts toward HDMI), and boot. (ISSUE-003)

## Sensor modes (Camera Module 3 NoIR, imx708_noir)
| Mode | FPS | Note |
|---|---|---|
| 1536×864 | 120 | cropped; eye-tracking mode |
| 2304×1296 | 56 | binned full FOV |
| 4608×2592 | 14 | full resolution stills |

`LensPosition` range 0–15 in practice (dioptres, higher = closer; above 15 is clamped, ISSUE-040). Rig 12.5 cm ≈ 8.0 (measured 7.74). Close-range rig ~10–20 cm (D1).

## Controls and metadata
- libcamera has **no sensor-delay data** for `imx708_noir` (ISSUE-006): never assume
  when a control takes effect. Read the applied value from per-frame metadata
  (`ExposureTime`, `AnalogueGain`, `LensPosition`, `SensorTimestamp`).
- Use `SensorTimestamp` (ns) for timing, drops and latency, not wall-clock time.
- Use the Y plane (YUV420) for vision work; no colour needed on a NoIR sensor.

## Safety
- No IR illumination on a human eye before the Sprint 8 ICNIRP approval (D3).
- Recordings and images are biometric: write only under `data/` (laptop) or
  `~/iriskey-data` (Pi, SD card: watch free space, no HDD); never commit them, never put them in logs or events.
- No `sudo`, `apt` or boot-config changes without the user's explicit approval.

## Evidence
Label every result **synthetic**, **replay** or **physical camera**.
Log every new problem in `docs/ISSUES.md` before fixing it.
