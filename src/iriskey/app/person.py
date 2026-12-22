"""What the commands with one person in front of the camera share (``enrol``, ``verify``,
``record-eye``): config and keys, the camera through the ``Runner`` (one owner, the usual exit
codes), a fixed exposure, the light, the flash LED and the events.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping

from iriskey.app.config import AppConfig, ConfigError
from iriskey.app.exit_codes import EXIT_STORAGE
from iriskey.app.light import (
    FAULT_WORDS,
    Light,
    LightError,
    RoomLight,
    check_infrared,
    day_light,
    open_infrared,
)
from iriskey.app.live import Tell
from iriskey.app.runner import KEY_HINT, Runner, RunRequest, UsageError
from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import CameraLock
from iriskey.camera.profiles import CameraProfile, ProfileError, load_profile
from iriskey.camera.source import CameraSource
from iriskey.core.events import EventWriter
from iriskey.core.frame import Frame
from iriskey.core.module import ModuleError, check_settings
from iriskey.core.recording import error_text
from iriskey.core.sealed import DataKey
from iriskey.core.secret_file import KeyFileError
from iriskey.gpio.lgpio_backend import LgpioBackend
from iriskey.gpio.port import OutputBackend
from iriskey.modules.eye import EyePipeline
from iriskey.modules.eye.calibration import Scale, scale_for
from iriskey.safety.ir import APPROVED_EXPOSURE_SHA256, ARM_PHRASE
from iriskey.sinks.datadir import DataDir
from iriskey.stimulus.controller import StimulusController, build_stimulus

EXPOSURE_TOLERANCE = 0.05  # the sensor rounds the exposure time a little
GAIN_TOLERANCE = 0.10
IR_REMINDER = (
    "Reminder: no infrared light on an eye before docs/safety/ir-exposure.md is approved. "
    "Keep the infrared boards unplugged."
)

Ask = Callable[[], str]


def nobody_asked() -> str:
    """No keyboard: the safety phrase is never typed, so infrared is refused."""
    return ""


class PersonCommand:
    def __init__(
        self,
        config: AppConfig,
        events: EventWriter,
        camera: Callable[[AppConfig], CameraSource],
        tell: Tell,
        *,
        gpio: Callable[[], OutputBackend] = LgpioBackend,
        ask: Ask = nobody_asked,
        check_processes: bool = True,
    ) -> None:
        """``ask``: asks the person at the keyboard for the infrared safety phrase."""
        self._config = config
        self._ask = ask
        self._events = events
        self._camera = camera
        self._tell = tell
        self._gpio = gpio
        self._phrase = ""  # what was typed in this run
        self._check_processes = check_processes
        try:
            given = next((m.settings for m in config.modules if m.name == "eye"), {})
            self._settings: Mapping[str, object] = check_settings(EyePipeline.SETTINGS, given)
        except ModuleError as exc:
            raise ConfigError(str(exc)) from None

    def _emit(self, name: str, fields: Mapping[str, object]) -> None:
        self._events.emit(name, **fields)

    def _storage(self, exc: Exception) -> int:
        self._events.emit("storage_error", error=error_text(exc))
        return EXIT_STORAGE

    def _data(self) -> DataDir:
        self._config.check_keys_dir()
        try:
            key = DataKey.load(self._config.data_key_path)
        except KeyFileError as exc:
            raise UsageError(f"{exc}: {KEY_HINT}") from None
        reserve = self._config.reserve_mb * 1024 * 1024
        return DataDir(self._config.data_path, reserve_bytes=reserve, key=key)

    def _scale(self, width: int) -> Scale:
        settings = self._settings
        try:
            return scale_for(width, float(settings["distance_mm"]), float(settings["px_per_mm"]))  # type: ignore[arg-type]
        except ValueError as exc:
            raise UsageError(f"eye settings: {exc}") from None

    @contextlib.contextmanager
    def _light(self, lock: CameraLock, backend: OutputBackend | None) -> Iterator[Light]:
        if not self._config.ir.enabled:
            yield RoomLight()
            return
        light = open_infrared(
            self._config.ir,
            backend if backend is not None else self._gpio(),
            self._phrase,
            day_light(lock.path.parent),
            self._emit,
            lambda: self._tell(FAULT_WORDS),
        )
        try:
            yield light
        finally:
            light.close()

    def _profile(self) -> CameraProfile:
        try:
            profile = load_profile(self._config.profile)
        except ProfileError as exc:
            raise UsageError(str(exc)) from None
        if profile.auto_exposure:
            raise UsageError(
                f"profile {profile.name} uses auto exposure: it would react to the flash; "
                "use a profile with a fixed exposure"
            )
        return profile

    def _check_light(self) -> None:
        """Infrared is allowed at all: the approval first, then the config."""
        try:
            check_infrared(self._config.ir)
        except LightError as exc:
            raise UsageError(str(exc)) from None

    def _run_camera(self, lock: CameraLock, task: Callable[[CaptureManager], int]) -> int:
        self._scale(self._profile().width)  # config errors before the camera opens
        if self._config.ir.enabled:
            self._check_light()
            self._phrase = self._ask()
            if self._phrase != ARM_PHRASE:
                raise UsageError("the safety phrase was not typed: no infrared light")
        elif not APPROVED_EXPOSURE_SHA256:
            self._tell(IR_REMINDER)
        runner = Runner(
            self._config,
            self._events,
            self._camera,
            lock=lock,
            check_processes=self._check_processes,
        )
        return runner.run(RunRequest(), task, drives_ir=True)

    def _stimulus(self, backend: OutputBackend) -> StimulusController:
        if not self._config.stimulus.wiring_confirmed:
            raise UsageError("the wiring of the flash LED is not confirmed")
        return build_stimulus(backend, on_event=self._emit)


def manual_exposure(profile: CameraProfile) -> Callable[[Frame], bool]:
    """True for a frame whose metadata shows the exposure and gain of the profile: the
    first frames after a start, or a camera that changes them, do not count."""

    def settled(frame: Frame) -> bool:
        exposure = frame.metadata.get("ExposureTime")
        gain = frame.metadata.get("AnalogueGain")
        if not isinstance(exposure, int | float) or not isinstance(gain, int | float):
            return False
        want_us, want_gain = profile.exposure_time_us, profile.analogue_gain
        return (
            abs(exposure - want_us) <= EXPOSURE_TOLERANCE * want_us
            and abs(gain - want_gain) <= GAIN_TOLERANCE * want_gain
        )

    return settled
