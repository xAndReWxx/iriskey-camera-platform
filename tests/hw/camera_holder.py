"""Child process for the P1-T3 hw tests: own the camera and read frames until a signal.

Prints ``ready`` after the first frame, or ``busy: <reason>`` and exits 3.
Exit codes: 130 after SIGINT, 143 after SIGTERM (from owned_camera). No frame is kept.
"""

from __future__ import annotations

import sys

from iriskey.camera.ownership import owned_camera
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.camera.source import CameraBusyError


def main(profile: str) -> None:
    with owned_camera(Picamera2Source(load_profile(profile))) as camera:
        camera.read(timeout=5)
        print("ready", flush=True)
        while True:
            camera.read(timeout=5)


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) > 1 else "eye-120")
    except KeyboardInterrupt:
        sys.exit(130)
    except CameraBusyError as exc:
        print(f"busy: {exc}", flush=True)
        sys.exit(3)
