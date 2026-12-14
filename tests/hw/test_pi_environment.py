"""Pi environment check (P0-T2): system packages visible in the project venv.

Evidence type: physical (Pi). numpy must come from apt only, because picamera2,
OpenCV and SciPy from apt are all built against that one copy.
"""

from importlib import metadata

import pytest

from iriskey import envcheck

SYSTEM_DIST = "/usr/lib/python3/dist-packages"
REQUIRED = ("picamera2", "libcamera", "numpy", "cv2", "scipy")


@pytest.mark.hw
def test_required_modules_import_from_system_packages() -> None:
    report = envcheck.collect(modules=REQUIRED)
    for name in REQUIRED:
        entry = report["modules"][name]
        assert entry is not None, f"{name} is not importable"
        assert entry["origin"].startswith(SYSTEM_DIST), (name, entry["origin"])


@pytest.mark.hw
def test_exactly_one_numpy_distribution() -> None:
    numpys = [d for d in metadata.distributions() if (d.metadata["Name"] or "").lower() == "numpy"]
    assert len(numpys) == 1, [str(d.locate_file("")) for d in numpys]


@pytest.mark.hw
def test_picamera2_is_the_tested_version() -> None:
    """A9: Picamera2Source relies on Picamera2 internals and error texts of this version
    (ISSUE-019, ISSUE-003). After an apt upgrade, re-check them, then update the pin."""
    from iriskey.camera.picamera2_source import PICAMERA2_TESTED

    assert metadata.version("picamera2") == PICAMERA2_TESTED
