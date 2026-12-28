"""Sprint 16: from recorded frames to the word on the screen, through the real commands.

Evidence: **synthetic** and **replay** (drawn eyes in sealed recordings)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("cv2")
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("args", "lines"),
    [
        (["--case", "right"], ["*** DEMO ***", "MATCH (DEMO)"]),
        (["--case", "other"], ["*** DEMO ***", "NO MATCH (DEMO)"]),
        (["--case", "print"], ["NO DECISION (DEMO)", "The pupil did not react"]),
        (["--case", "right", "--real"], ["NO DECISION\n", "only a demo result"]),
        (["--case", "left"], ["*** DEMO ***", "MATCH (DEMO)"]),
        (["--case", "look"], ["*** DEMO ***", "MATCH (DEMO)"]),
        (["--case", "up"], ["*** DEMO ***", "MATCH (DEMO)"]),
    ],
)
def test_from_frames_to_the_screen(args: list[str], lines: list[str]) -> None:
    script = str(ROOT / "scripts" / "screen_demo.py")
    out = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, script, "--text", *args], capture_output=True, text=True, timeout=300
    )
    assert out.returncode == 0, out.stderr
    for line in lines:
        assert line in out.stdout, out.stdout + out.stderr
    raised = args[1] in ("left", "look", "up")  # only the receiver knows it (Sprint 18)
    assert f"Simulated receiver got: {'alarm' if raised else 'nothing'}\n" in out.stderr
    assert "alarm" not in out.stdout.lower()
    if "--real" in args:
        assert "MATCH" not in out.stdout and "DEMO" not in out.stdout
