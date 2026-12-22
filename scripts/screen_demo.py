"""Try the screen program of Sprint 16 with replayed, **drawn** eyes (no camera, no person).

It makes a private temporary folder with new keys, a liveness file with example numbers and
drawn recordings, enrols the drawn eye, and starts ``examples/consumer/iriskey_screen.py``
with the real ``iriskey verify`` command on the chosen recording. Everything is deleted at
the end.

    python scripts/screen_demo.py --case right       # MATCH, marked DEMO
    python scripts/screen_demo.py --case other       # NO MATCH: another eye
    python scripts/screen_demo.py --case print       # NO DECISION: the pupil does not react
    python scripts/screen_demo.py --case right --real   # NO DECISION: --demo was not given

Evidence: **synthetic** and **replay**. It shows that the parts work together, not how well a
real eye is recognised.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from fixtures.live_eye import H, LiveEye, Scene, W, only  # noqa: E402
from iriskey.core.recording import ReplayWriter  # noqa: E402
from iriskey.core.sealed import DataKey  # noqa: E402
from iriskey.core.secret_file import create_secret_file  # noqa: E402

SCREEN = ROOT / "examples" / "consumer" / "iriskey_screen.py"
ONSET_NS = 9_000_000_000  # 2 s after the start of each recording
CASES = {
    "right": Scene(),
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
    for name in ("data.key", "events.key"):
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


def record(folder: Path, name: str) -> None:
    eye = LiveEye(only(**vars(CASES[name])), seconds=6.5)
    eye.onset = ONSET_NS
    key = DataKey.load(folder / "keys" / "data.key")
    with ReplayWriter(folder / name, width=W, height=H, fps=30.0, key=key) as writer:
        for frame in eye:
            writer.write(frame)


def command(folder: Path, name: str, recording: str, *extra: str) -> list[str]:
    base = [sys.executable, "-m", "iriskey", "--config", str(folder / "iriskey.yaml"), name]
    base += ["--subject", "s001", "--source", "replay", "--recording", str(folder / recording)]
    return [*base, "--lock-dir", str(folder / "state"), *extra]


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
        for recording in sorted({"right", args.case}):
            record(folder, recording)
        enrol = subprocess.run(  # noqa: S603 - our own command
            command(folder, "enrol", "right"), stdout=subprocess.DEVNULL, check=False
        )
        if enrol.returncode != 0:
            return enrol.returncode
        verify = command(
            folder, "verify", args.case, "--onset-ns", str(ONSET_NS), "--demo", "--attempt-id"
        )
        screen = [sys.executable, str(SCREEN), "--key-file", str(folder / "keys" / "events.key")]
        screen += ["--demo"] * (not args.real) + ["--text"] * args.text
        done = subprocess.run([*screen, "--", *verify, "{attempt_id}"], check=False)  # noqa: S603
        return done.returncode


if __name__ == "__main__":
    raise SystemExit(main())
