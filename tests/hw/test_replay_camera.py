"""Record from the physical camera, replay, compare (P1-T5). Evidence: physical camera.

Non-human target. The recording goes to a temporary folder under ``~/iriskey-data``
(the biometric data location, D15) and is deleted at the end of the test.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import numpy as np
import pytest

from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.camera.replay_source import FileReplaySource, ReplayWriter
from iriskey.core.sealed import DataKey

DATA_DIR = Path.home() / "iriskey-data"
FRAMES = 120


@pytest.mark.hw
def test_camera_recording_replays_identically() -> None:
    if not DATA_DIR.is_dir():
        pytest.skip("~/iriskey-data missing (P0-T4/D15)")
    profile = load_profile("eye-120")
    work = Path(tempfile.mkdtemp(prefix="replay-test-", dir=DATA_DIR))
    key = DataKey.generate()  # S7-T1: sealed on the card
    try:
        rec = work / "rec"
        originals = []
        with (
            owned_camera(Picamera2Source(profile)) as camera,
            ReplayWriter(
                rec,
                width=profile.width,
                height=profile.height,
                fps=profile.fps,
                source="hw",
                key=key,
            ) as writer,
        ):
            for _ in range(FRAMES):
                frame = camera.read(timeout=5)
                writer.write(frame)
                originals.append(frame)
        with FileReplaySource(rec, key=key) as replay:
            replayed = list(replay)
        assert len(replayed) == FRAMES
        for a, b in zip(originals, replayed, strict=True):
            assert (b.index, b.sensor_ts_ns) == (a.index, a.sensor_ts_ns)
            assert np.array_equal(a.pixels, b.pixels)
            assert set(b.metadata) == set(a.metadata)
        size_mb = sum(p.stat().st_size for p in rec.iterdir()) / 1e6
        keys = len(originals[0].metadata)
        print(
            f"\n[physical camera] {FRAMES} frames recorded and replayed identically "
            f"({size_mb:.1f} MB, {keys} metadata keys per frame)"
        )
    finally:
        shutil.rmtree(work)
