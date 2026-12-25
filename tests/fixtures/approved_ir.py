"""An approved safety document **for tests only**: a made-up file in a temporary folder and a
fake GPIO. It approves nothing. The real document stays a draft until the user and the
supervisor sign it (D3)."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from iriskey.app import light as light_module
from iriskey.app.day_light import DayLight
from iriskey.app.light import InfraredLight
from iriskey.gpio.fake import FakeGpio
from iriskey.safety import ir as ir_module
from iriskey.safety.ir import ARM_PHRASE, IrConfig, build_ir_interlock

TEXT = "# IR exposure\n\nStatus: approved (2027-01-10, made up for a test)\n"


def approved_folder(root: Path) -> tuple[Path, str]:
    folder = root / "docs" / "safety"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ir-exposure.md").write_bytes(TEXT.encode())
    return root, hashlib.sha256(TEXT.encode()).hexdigest()


def approve(monkeypatch, root: Path) -> dict[str, object]:  # type: ignore[no-untyped-def]
    """The whole program believes this folder; returns the ``ir`` section of its config."""
    folder, digest = approved_folder(root)
    monkeypatch.setattr(light_module, "CHECKOUT", folder)
    monkeypatch.setattr(ir_module, "APPROVED_EXPOSURE_SHA256", frozenset({digest}))
    return {"enabled": True, "hardware_ready": True, "exposure_doc_sha256": digest}


def let_the_watchdog_see(light: InfraredLight, gpio: FakeGpio, pin: int = 17) -> None:
    """The interlock ends a pulse in real time, the drawn eye lives on its own, faster clock. Call
    it after each picture: when the pulse is over, wait until the lamp is really off."""
    end = time.monotonic() + 2.0
    while gpio.levels.get(pin) and light.lasting_s() <= 0 and light._interlock.fault is None:
        if time.monotonic() > end:
            break
        time.sleep(0.002)


def drawn_light(
    root: Path,
    gpio: FakeGpio,
    clock: Callable[[], float],
    day: DayLight | None = None,
    on_event: Callable[[str, Mapping[str, object]], None] | None = None,
) -> InfraredLight:
    """The real interlock with its real limits, on a fake pin and the clock of a drawn eye."""
    folder, digest = approved_folder(root)
    config = IrConfig(enabled=True, hardware_ready=True, exposure_doc_sha256=digest)
    interlock = build_ir_interlock(
        config, gpio, folder, approved=frozenset({digest}), clock=clock, on_event=on_event
    )
    interlock.arm(ARM_PHRASE)
    day = day or DayLight(root / "day.json", clock=clock, boot=lambda: "test")
    return InfraredLight(interlock, day)
