"""Try the door program with replayed, **drawn** eyes (Sprints 16 and 18; no camera, no person).

It makes a private temporary folder with new keys, a liveness file with example numbers and
drawn recordings, enrols both drawn eyes, starts a simulated alarm receiver and
``examples/consumer/iriskey_screen.py`` with the real ``iriskey verify`` command on the chosen
recording. Everything is deleted at the end. In this demo the left eye, or looking right or up after
the match, raises the alarm. The door shows the same for the first four; only the receiver differs.

    python scripts/screen_demo.py --case right       # MATCH, marked DEMO; receiver: nothing
    python scripts/screen_demo.py --case left        # MATCH, marked DEMO; receiver: ALARM
    python scripts/screen_demo.py --case look        # MATCH, marked DEMO; receiver: ALARM
    python scripts/screen_demo.py --case up          # the same
    python scripts/screen_demo.py --case other       # NO MATCH: another eye
    python scripts/screen_demo.py --case print       # NO DECISION: the pupil does not react
    python scripts/screen_demo.py --case right --real   # NO DECISION: --demo was not given

Evidence: **synthetic** and **replay**. It shows that the parts work together, not how well a
real eye is recognised.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from fixtures.live_eye import H, LiveEye, Scene, W, only  # noqa: E402
from iriskey.core.recording import ReplayWriter  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402

CONSUMER = ROOT / "examples" / "consumer"
sys.path.insert(0, str(CONSUMER))

from alarm_receiver import Receiver  # noqa: E402
from iriskey_alarm import load_key, make_key  # noqa: E402

SCREEN = CONSUMER / "iriskey_screen.py"
ONSET_NS = 9_000_000_000  # 2 s after the start of each recording
LEFT_EYE = 9  # another drawn iris
SAVE_S, CASE_S, LOOK_S = 3.4, 6.5, 9.6  # seconds of a recording; 40 MB each
CASES = {
    "right": Scene(),
    "left": Scene(person=LEFT_EYE),
    "look": Scene(look=30.0),
    "up": Scene(up=30.0),
    "other": Scene(person=8),
    "print": Scene(reflex=False),
}
EXAMPLE_LIVENESS = {  # invented numbers that fit the drawn pupil, never for a real eye
    "schema": "iriskey.liveness/v1",
    "ca_bpd_min": 0.08,
    "lat_min_s": 0.1,
    "lat_max_s": 0.6,
    "cv_min_mm_s": 0.5,
    "subjects": 1,
    "attempts": 5,
    "source": "docs/reports/example-drawn-eyes.md",  # does not exist: nothing was measured
    "onset_offset_ns": 0,
    "scale_source": "calculated",
}


def prepare(folder: Path) -> Path:
    """Keys, files and config in ``folder``; returns the config file."""
    for name in ("data", "keys", "state", "files"):
        (folder / name).mkdir(mode=0o700)
    for name in ("data.key", "events.key", "eye.key"):
        create_secret_file(folder / "keys" / name)
    (folder / "files" / "liveness.yaml").write_text(yaml.safe_dump(EXAMPLE_LIVENESS), "utf-8")
    limit = (ROOT / "config" / "verify" / "threshold-demo.yaml").read_bytes()
    (folder / "files" / "threshold-demo.yaml").write_bytes(limit)
    config = {
        "data_dir": (folder / "data").as_posix(),
        "keys_dir": (folder / "keys").as_posix(),
        "reserve_mb": 0,
        "verify": {"files_dir": (folder / "files").as_posix()},
    }
    path = folder / "iriskey.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def record(folder: Path, name: str, scene: Scene, seconds: float) -> None:
    script = only(**vars(scene))
    if scene.look or scene.up:  # after the measurement of the reflex
        script = lambda t: scene if t > 7.0 else Scene()  # noqa: E731
    eye = LiveEye(script, seconds=seconds)
    eye.onset = ONSET_NS
    key = DataKey.load(folder / "keys" / "data.key")
    with ReplayWriter(folder / name, width=W, height=H, fps=30.0, key=key) as writer:
        for frame in eye:
            writer.write(frame)


def command(folder: Path, name: str, recording: str, *extra: str) -> list[str]:
    base = [sys.executable, "-m", "iriskey", "--config", str(folder / "iriskey.yaml"), name]
    base += ["--subject", "s001", "--source", "replay", "--recording", str(folder / recording)]
    return [*base, "--lock-dir", str(folder / "state"), *extra]


def alarm_settings(folder: Path) -> tuple[Path, Receiver, list[str]]:
    """A simulated receiver on this computer, and the private settings of the door."""
    private = folder / "keys"
    make_key(private / "alarm.key")
    got: list[str] = []
    key = load_key(private / "alarm.key")
    receiver = Receiver(("127.0.0.1", 0), key, lambda kind, _when: got.append(kind))
    settings = {
        "eye_key_file": "eye.key",
        "alarm_key_file": "alarm.key",
        "receiver": f"127.0.0.1:{receiver.server_address[1]}",
        "alarm_eye": "left",
        "alarm_look": "right, up",
        "queue_file": "alarm.queue",
        "log_file": "alarm.log",
    }
    path = private / "alarm.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps(settings), encoding="utf-8")
    threading.Thread(target=receiver.serve_forever, args=(0.05,), daemon=True).start()
    return path, receiver, got


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", choices=sorted(CASES), default="right")
    parser.add_argument("--real", action="store_true", help="start the screen without --demo")
    parser.add_argument("--text", action="store_true", help="terminal instead of a window")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="iriskey-demo-") as name:
        folder = Path(name)
        prepare(folder)
        sys.stderr.write("Drawing the eyes (some seconds the first time) ...\n")
        for eye, scene in (("right", Scene()), ("left", Scene(person=LEFT_EYE))):
            record(folder, f"save-{eye}", scene, SAVE_S)
            enrol = subprocess.run(  # noqa: S603 - our own command
                command(folder, "enrol", f"save-{eye}", "--eye", eye),
                stdout=subprocess.DEVNULL,
                check=False,
            )
            if enrol.returncode != 0:
                return enrol.returncode
        # Where the eye matches, it must stay until the watching is over: else nobody can know
        # where it looked, and the receiver gets "trouble".
        matches = args.case in ("right", "left", "look", "up")
        record(folder, args.case, CASES[args.case], LOOK_S if matches else CASE_S)
        settings, receiver, got = alarm_settings(folder)
        verify = command(
            folder, "verify", args.case, "--onset-ns", str(ONSET_NS), "--demo", "--attempt-id"
        )
        screen = [sys.executable, str(SCREEN), "--key-file", str(folder / "keys" / "events.key")]
        screen += ["--alarm", str(settings)]
        screen += ["--demo"] * (not args.real) + ["--text"] * args.text
        with receiver:
            done = subprocess.run(  # noqa: S603 - our own command
                [*screen, "--", *verify, "{attempt_id}"], check=False
            )
            receiver.shutdown()
        print(f"Simulated receiver got: {', '.join(got) or 'no message'}", file=sys.stderr)
        return done.returncode


if __name__ == "__main__":
    raise SystemExit(main())
