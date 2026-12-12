"""Hardware check: runs only on the Raspberry Pi (marker `hw`). Evidence type: physical."""

from pathlib import Path

import pytest


@pytest.mark.hw
def test_running_on_raspberry_pi_4() -> None:
    model = Path("/proc/device-tree/model").read_text(encoding="utf-8").rstrip("\x00")
    assert model.startswith("Raspberry Pi 4")
