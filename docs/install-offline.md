# Offline install on the Pi (Sprint 13, P10-T3) — for the user

Nothing here has been run by the AI: every step that changes the system needs `sudo`
and is yours. The runtime needs no internet and no cloud service (CLAUDE.md).

## 1. On the laptop (with internet): build a wheelhouse for the Pi

The Pi uses Python 3.13 on aarch64 with **apt** packages for numpy, OpenCV, SciPy,
Picamera2 and PyYAML (`docs/setup-pi.md`); only the pip packages in
`requirements.lock` go into the wheelhouse.

```
python -m pip download --only-binary=:all: --platform manylinux2014_aarch64 --platform manylinux_2_28_aarch64 --python-version 3.13 --implementation cp -r requirements.lock -d wheelhouse
```

(Only the pip packages: today these are the dev tools in `requirements.lock`; the
runtime packages numpy, OpenCV, SciPy, Picamera2, PyYAML and cryptography come from apt.
The lock has no `--hash` lines yet: making a hashed runtime lock is open, ISSUE-065.)

Copy the folder to the Pi: `scp -r wheelhouse <pi-user>@<pi-host>:~/`.

## 2. On the Pi (no internet needed)

```
mkdir -p -m 700 ~/iriskey-data ~/.local/state/iriskey
cd ~/iriskey-camera-platform
python3 -m venv --system-site-packages .venv
.venv/bin/pip install --no-index --find-links ~/wheelhouse -r requirements.lock
.venv/bin/pip install --no-index --no-deps --no-build-isolation -e .
.venv/bin/python -m iriskey.envcheck
.venv/bin/python -m iriskey init-keys
```

`--no-build-isolation` is needed: without the internet pip cannot fetch the build tool
(`setuptools`), so it must use the one from apt (`python3-setuptools`, already on the Pi;
ISSUE-066).

Install **editable from the checkout** (`-e .`): the camera profiles and the default
config are found next to the source (`config/`); a normal wheel install cannot find
them (ISSUE-065). Back up `~/.config/iriskey/data.key` off the Pi (without it no
recording or template can be read).

## 3. Service (needs sudo; P10-T1)

**Do not enable the service yet.** With the shipped config it opens the camera and does
nothing else: no module, no recording, no identity check. It would only keep the camera busy
for every other command. Install it when the live path exists (ISSUE-065), or start it by hand
(step 2, without `enable`) to check the sandbox.

On a newly installed Pi, change the swap setting first (ISSUE-075, `docs/todo-for-user.md`).

1. Fill the placeholders in `deploy/systemd/iriskey.service` (`<service-user>`,
   `<pi-project-path>`, `<home>`) in a **local copy** (never commit real values).
   **`<service-user>` must be the login user who ran `init-keys`** and owns
   `~/iriskey-data`: the keys, the data root and the camera lock all belong to one user
   (a different service user cannot read the keys, and `delete-subject` run as you
   would look in your own data folder). Before the first start create the state folder:
   `mkdir -p -m 700 ~/.local/state/iriskey` (the unit needs it to exist).
2. Install: copy it to `/etc/systemd/system/iriskey.service`, then
   `sudo systemctl daemon-reload` and, only for a test, `sudo systemctl start iriskey`
   (later, with the live path: `sudo systemctl enable --now iriskey`).
3. Check the sandbox: `systemd-analyze security iriskey.service` (target: "OK" or
   better; write the score into the Sprint 13 report).
4. Check the restart policy (A14) without a person in front of the camera: unplugging
   the camera needs power off (AGENTS.md rule 8), so use the simulated camera loss in
   the tests instead; `journalctl -u iriskey -f` shows the events.
5. Events go to the journal (stdout). Optional journald limits: `SystemMaxUse=200M` in
   `/etc/systemd/journald.conf`. `deploy/logrotate/iriskey` is for a JSONL event file,
   which the app does not write yet (no config key): skip it for now.

## 4. Before running with a person

- Sprint 8 IR gate (approved exposure document + hardware time limit, ISSUE-059).
- Ethics approval for anyone other than you (P6-T4).
- The preview stays on loopback (A13) unless you decide otherwise.

## 5. 24-hour soak (P10-T2)

Not run (needs the Pi for a day with the camera on a non-human target). Command, after
the service is installed: let it run 24 h, then compare RSS and temperature from
`scripts/frame_timing.py`-style sampling; the plan is in `docs/reference/plan-detailed.md`.
