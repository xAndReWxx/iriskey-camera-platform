# Raspberry Pi setup

How the Pi environment for the IrisKey Camera Platform is built. Machine-specific
values (user, host, paths) are in `LOCAL.md`, never here.

Target: Raspberry Pi 4, Raspberry Pi OS Trixie (64-bit), Python 3.13 (system).

## 1. System packages (apt, needs approval)

Already present on the OS image: `python3-picamera2`, `python3-libcamera`,
`python3-numpy`, `python3-venv`, `python3-pip`.

Added in P0-T2 (approved 2026-12-12):

```
sudo apt install --no-install-recommends python3-opencv python3-scipy
```

**Why apt and not pip for the numeric stack:** Picamera2 comes from apt and uses the
apt numpy. The apt builds of OpenCV and SciPy are compiled against that same numpy.
pip wheels (`opencv-python`, `scipy`) can pull in a second numpy and break this
(see risk in P0-T2). Rule: **numpy, OpenCV, SciPy, Picamera2 come from apt only.**
`tests/hw/test_pi_environment.py` checks this.

## 2. Project checkout and venv (no sudo)

```
cd ~
git clone https://github.com/xAndReWxx/iriskey-camera-platform.git
cd iriskey-camera-platform
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -e ".[dev]"
```

`--system-site-packages` lets the venv see the apt packages above. pip installs only
the project and its dev tools (pytest, ruff, pip-audit, detect-secrets).

## 2b. Data directory (no sudo)

There is no HDD (D15): biometric data lives on the SD card, owner-only.

```
mkdir -m 700 ~/iriskey-data
```

Files inside must be mode `0600`, folders `0700` (gate check S5). Keep an eye on free
space (`df -h ~`); the SD card is also the system disk.

## 3. Check

```
.venv/bin/python -m iriskey.envcheck     # versions + where each module comes from
.venv/bin/ruff check .
.venv/bin/python -m pytest               # includes `hw` tests on the Pi
```

Recorded versions: `docs/reports/env-pi.json` (regenerate with the first command
after any apt or pip change, and commit it).

## 4. Lock file

`requirements.lock` pins the pip-installed packages of the Pi venv (apt packages are
not included). Regenerate after changing dependencies:

```
.venv/bin/python -m pip freeze --local --exclude-editable > requirements.lock
```

`pip-audit -r requirements.lock` (security check S2) audits it.
