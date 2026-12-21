# Offline install on the Pi (Sprint 13, P10-T3) — for the user

Nothing here has been run by the AI: every step that changes the system needs `sudo`
and is yours. The runtime needs no internet and no cloud service (CLAUDE.md).

## 1. On the laptop (with internet): build a wheelhouse for the Pi

The Pi uses Python 3.13 on aarch64 with **apt** packages for numpy, OpenCV, SciPy,
Picamera2 and PyYAML (`docs/setup-pi.md`); only the pip packages in
`requirements.lock` go into the wheelhouse.

```
python -m pip download --only-binary=:all: --platform manylinux2014_aarch64 --platform manylinux_2_28_aarch64 --python-version 3.13 --implementation cp -r requirements.lock -d wheelhouse
python -m pip wheel --no-deps -w wheelhouse .
```

Check the hashes in `requirements.lock` are honoured (pip checks them when the lock has
`--hash` lines) and copy the folder to the Pi: `scp -r wheelhouse <pi-user>@<pi-host>:~/`.

## 2. On the Pi (no internet needed)

```
cd ~/iriskey-camera-platform
python3 -m venv --system-site-packages .venv
.venv/bin/pip install --no-index --find-links ~/wheelhouse -r requirements.lock
.venv/bin/pip install --no-index --find-links ~/wheelhouse --no-deps iriskey
.venv/bin/python -m iriskey.envcheck
.venv/bin/python -m iriskey init-keys
```

Back up `~/.config/iriskey/data.key` off the Pi (without it no recording or template
can be read).

## 3. Service (needs sudo; P10-T1)

1. Fill the placeholders in `deploy/systemd/iriskey.service` (`<service-user>`,
   `<pi-project-path>`, `<home>`) in a **local copy** (never commit real values).
2. Install: copy it to `/etc/systemd/system/iriskey.service`, then
   `sudo systemctl daemon-reload` and `sudo systemctl enable --now iriskey`.
3. Check the sandbox: `systemd-analyze security iriskey.service` (target: "OK" or
   better; write the score into the Sprint 13 report).
4. Check the restart policy (A14) without a person in front of the camera: unplugging
   the camera needs power off (AGENTS.md rule 8), so use the simulated camera loss in
   the tests instead; `journalctl -u iriskey -f` shows the events.
5. Optional log rotation for a JSONL event file: copy `deploy/logrotate/iriskey` to
   `/etc/logrotate.d/` with the placeholders filled.
6. Optional journald limits: `SystemMaxUse=200M` in `/etc/systemd/journald.conf`.

## 4. Before running with a person

- Sprint 8 IR gate (approved exposure document + hardware time limit, ISSUE-059).
- Ethics approval for anyone other than you (P6-T4).
- The preview stays on loopback (A13) unless you decide otherwise.

## 5. 24-hour soak (P10-T2)

Not run (needs the Pi for a day with the camera on a non-human target). Command, after
the service is installed: let it run 24 h, then compare RSS and temperature from
`scripts/frame_timing.py`-style sampling; the plan is in `docs/reference/plan-detailed.md`.
