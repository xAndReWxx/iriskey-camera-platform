"""``iriskey enrol`` and ``iriskey verify`` (Sprint 14, S14-T5, A36).

This file joins the parts: config and files, the camera (through the ``Runner``, so there
is one owner and the usual exit codes), the flash LED, the try limit and the events.

``verify`` gives one ``verify_result`` event, signed, with the caller's ``attempt_id``. If the
program cannot do its work (camera busy or lost, a signal, a storage or config error) there
is **none**: the caller must treat silence as "no decision". The exit code says only whether
the program worked, **never** whether the eye matched (an exit code is not signed).

Everything that makes a match impossible is checked **before the camera opens**, so nobody
is filmed for nothing:
``too_many_tries``, ``no_templates``, ``gallery_error``, ``no_threshold``,
``not_calibrated`` and ``no_stimulus`` (the wiring of the flash LED is not confirmed).

``--source replay`` runs the same decision on a recording with a known flash time
(``--onset-ns``). Its events say ``input: replay``.

**Infrared (S15-P5, A38):** only with ``ir.enabled`` in the config, and then only when the safety
document is approved; ``app.light`` checks that before the camera opens, and somebody must type
the safety phrase at the keyboard in every run. Without it the light of the room is used.
"""

from __future__ import annotations

import contextlib
import re
import secrets
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from iriskey.app.biometrics import AnyThreshold, Gallery
from iriskey.app.config import AppConfig, ConfigError
from iriskey.app.exit_codes import EXIT_OK, EXIT_STORAGE
from iriskey.app.light import Light, LightError, RoomLight, check_infrared, day_light, open_infrared
from iriskey.app.live import BusFeed, IterFeed, LiveSession, Tell, refused
from iriskey.app.runner import HANG_ALLOWANCE_S, KEY_HINT, Runner, RunRequest, UsageError
from iriskey.app.tries import FILE_NAME, TryLimit
from iriskey.app.verify_files import load_liveness, load_threshold
from iriskey.app.verify_flow import FlowOutcome, VerifyFlow, emit_outcome
from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import CameraLock, owned_camera
from iriskey.camera.profiles import CameraProfile, ProfileError, load_profile
from iriskey.camera.replay_source import FileReplaySource
from iriskey.camera.source import CameraSource, SourceError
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
from iriskey.sinks.datadir import DataDir, DataDirError, subject_code
from iriskey.sinks.templates import TemplateError, TemplateStore
from iriskey.stimulus.controller import StimulusController, build_stimulus
from iriskey.vision.liveness import Calibration

ATTEMPT_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
EXPOSURE_TOLERANCE = 0.05  # the sensor rounds the exposure time a little
GAIN_TOLERANCE = 0.10

WHY = {  # what the person at the keyboard can do about it
    "too_many_tries": "Too many tries. Wait a few minutes.",
    "no_templates": "This person is not enrolled. Run 'iriskey enrol' first.",
    "gallery_error": "The saved iris code cannot be read. Enrol again.",
    "no_threshold": "There is no match limit yet (docs/verify.md).",
    "not_calibrated": "There are no liveness ranges yet (docs/verify.md).",
    "no_stimulus": "The flash LED is not confirmed in the config (stimulus.wiring_confirmed).",
    "light_limit": "The infrared light has reached its limit. Wait a minute, or until tomorrow.",
    "no_light": "The infrared light did not switch on.",
    "aim_timeout": "I did not see the eye well enough in time.",
    "frames_ended": "The pictures stopped too early.",
    "quality": "No picture was good enough.",
    "liveness": "The reaction of the pupil could not be confirmed.",
    "few_good_pictures": "Not enough good pictures. Try again.",
    "pictures_disagree": "The pictures do not agree with each other. Try again.",
    "too_few_bits": "Too little of the iris was visible. Open the eye wide and try again.",
}
IR_REMINDER = (
    "Reminder: no infrared light on an eye before docs/safety/ir-exposure.md is approved. "
    "Keep the infrared boards unplugged."
)


Ask = Callable[[], str]


def nobody_asked() -> str:
    """No keyboard: the safety phrase is never typed, so infrared is refused."""
    return ""


@dataclass(frozen=True)
class RecogniseRequest:
    subject: str
    attempt_id: str = ""
    demo: bool = False
    recording: Path | None = None  # replay instead of the camera
    onset_ns: int | None = None  # verify on a replay: when the flash was
    lock_dir: Path | None = None  # tests and replays: not the camera's lock

    def __post_init__(self) -> None:
        try:
            subject_code(self.subject)
        except DataDirError as exc:
            raise UsageError(str(exc)) from None
        if not self.attempt_id:
            object.__setattr__(self, "attempt_id", secrets.token_hex(16))
        if not ATTEMPT_ID_RE.fullmatch(self.attempt_id):
            raise UsageError("--attempt-id must be 8 to 64 letters, digits, '_' or '-'")
        if self.recording is not None and self.lock_dir is None:
            raise UsageError("--source replay needs --lock-dir")
        if self.recording is None and self.onset_ns is not None:
            raise UsageError("--onset-ns is only for --source replay")

    @property
    def input(self) -> str:
        return "camera" if self.recording is None else "replay"

    def lock(self) -> CameraLock:
        folder = self.lock_dir
        return CameraLock() if folder is None else CameraLock(folder / "camera.lock")


class Recogniser:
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

    # --- verify -------------------------------------------------------------------------

    def verify(self, request: RecogniseRequest) -> int:
        if request.recording is not None and request.onset_ns is None:
            raise UsageError("verify on a replay needs --onset-ns (when the flash was)")
        limit = load_threshold(self._config.verify.files_path, demo=request.demo)
        calibration = load_liveness(self._config.verify.files_path)
        lock = request.lock()
        tries = TryLimit(
            lock.path.with_name(FILE_NAME),
            self._config.verify.max_tries,
            self._config.verify.window_minutes * 60,
        )
        try:
            gallery = self._gallery(request.subject)
        except DataDirError as exc:
            return self._storage(exc)
        reason = self._impossible(request, gallery, limit, calibration, tries)
        if reason:
            self._result(request, refused(reason))
            return EXIT_OK
        assert gallery is not None  # noqa: S101 - no_templates above
        if request.recording is not None:
            return self._verify_replay(request, gallery, limit, calibration, tries)

        def attempt(session: LiveSession, flash: Callable[[], int]) -> None:
            outcome = session.verify(gallery, request.subject, limit, calibration, flash, tries)
            self._result(request, outcome)

        def task(manager: CaptureManager) -> int:
            backend = self._gpio()
            stimulus = self._stimulus(backend)
            try:
                seconds = self._config.stimulus.flash_ms / 1000
                self._live(
                    manager, request, lambda s: attempt(s, lambda: stimulus.flash(seconds)), backend
                )
            finally:
                stimulus.close()
            return EXIT_OK

        return self._run_camera(request, task)

    def _impossible(
        self,
        request: RecogniseRequest,
        gallery: Gallery | None,
        limit: AnyThreshold | None,
        calibration: Calibration | None,
        tries: TryLimit,
    ) -> str:
        """Why no match can come out of an attempt now ("" = it can)."""
        if tries.blocked_s() > 0:
            return "too_many_tries"
        if gallery is None:
            return "no_templates"
        if gallery.errors:
            self._events.emit("gallery_error", **gallery.errors)
            return "gallery_error"
        if limit is None:
            return "no_threshold"
        if calibration is None:
            return "not_calibrated"
        if request.recording is None and not self._config.stimulus.wiring_confirmed:
            return "no_stimulus"
        return ""

    def _verify_replay(
        self,
        request: RecogniseRequest,
        gallery: Gallery,
        limit: AnyThreshold | None,
        calibration: Calibration | None,
        tries: TryLimit,
    ) -> int:
        assert request.onset_ns is not None  # noqa: S101
        with self._replay(request) as source:
            if tries.blocked_s() > 0:  # again, now under the lock
                self._result(request, refused("too_many_tries"))
                return EXIT_OK
            tries.start()
            flow = VerifyFlow(
                gallery, limit, calibration, self._scale(source.info.width), source.info.fps
            )
            outcome = flow.run(source, request.onset_ns, request.subject)
            if outcome.verify.decision == "match":
                tries.forgive()
        self._result(request, outcome)
        return EXIT_OK

    def _result(self, request: RecogniseRequest, outcome: FlowOutcome) -> None:
        verify = replace(outcome.verify, demo=request.demo)  # also when nothing was measured
        emit_outcome(self._emit, replace(outcome, verify=verify), request.attempt_id, request.input)
        words = verify.decision.replace("_", " ").upper()
        self._tell(f"{words}. {WHY.get(verify.reason, '')}".strip())

    # --- enrol --------------------------------------------------------------------------

    def enrol(self, request: RecogniseRequest) -> int:
        def store_from(session: LiveSession) -> None:
            data = self._data().for_subject(request.subject)
            try:
                outcome = session.enrol(TemplateStore(data))
            except TemplateError as exc:  # the store is full or damaged
                raise DataDirError(str(exc)) from None
            tag = {"attempt_id": request.attempt_id, "input": request.input}
            self._emit("enrol_result", {**outcome.event_fields(), **tag})
            word = "SAVED." if outcome.decision == "stored" else "NOT SAVED."
            self._tell(f"{word} {WHY.get(outcome.reason, '')}".strip())

        try:
            self._data()  # the key and the folder are checked before the camera opens
            if request.recording is None:

                def task(manager: CaptureManager) -> int:
                    self._live(manager, request, store_from)
                    return EXIT_OK

                return self._run_camera(request, task)
            with self._replay(request) as source:
                store_from(self._session(IterFeed(source), request, source.info.width, source))
            return EXIT_OK
        except DataDirError as exc:
            return self._storage(exc)

    # --- shared -------------------------------------------------------------------------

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

    def _gallery(self, subject: str) -> Gallery | None:
        """The saved codes of this one person; None: not enrolled. Creates nothing."""
        folder = self._data().existing_subject(subject)
        if folder is None:
            return None
        store = TemplateStore(folder)
        return Gallery([store]) if store.names() else None

    def _scale(self, width: int) -> Scale:
        settings = self._settings
        try:
            return scale_for(width, float(settings["distance_mm"]), float(settings["px_per_mm"]))  # type: ignore[arg-type]
        except ValueError as exc:
            raise UsageError(f"eye settings: {exc}") from None

    def _session(
        self,
        feed: BusFeed | IterFeed,
        request: RecogniseRequest,
        width: int,
        source: CameraSource | CaptureManager,
        settled: Callable[[Frame], bool] = lambda _frame: True,
        light: Light | None = None,
    ) -> LiveSession:
        return LiveSession(
            feed,
            scale=self._scale(width),
            fps=source.info.fps,
            settings=self._settings,
            emit=self._emit,
            tell=self._tell,
            attempt_id=request.attempt_id,
            source=request.input,
            settled=settled,
            light=light,
        )

    def _live(
        self,
        manager: CaptureManager,
        request: RecogniseRequest,
        work: Callable[[LiveSession], None],
        backend: OutputBackend | None = None,
    ) -> None:
        feed = BusFeed(manager, self._config.stall_timeout_s + HANG_ALLOWANCE_S)
        try:
            settled = manual_exposure(self._profile())
            with self._light(request, backend) as light:
                work(self._session(feed, request, manager.info.width, manager, settled, light))
        finally:
            feed.close()

    @contextlib.contextmanager
    def _light(self, request: RecogniseRequest, backend: OutputBackend | None) -> Iterator[Light]:
        if not self._config.ir.enabled:
            yield RoomLight()
            return
        light = open_infrared(
            self._config.ir,
            backend if backend is not None else self._gpio(),
            self._phrase,
            day_light(request.lock().path.parent),
            self._emit,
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

    def _run_camera(self, request: RecogniseRequest, task: Callable[[CaptureManager], int]) -> int:
        self._scale(self._profile().width)  # config errors before the camera opens
        if self._config.ir.enabled:
            try:
                check_infrared(self._config.ir)
            except LightError as exc:
                raise UsageError(str(exc)) from None
            self._phrase = self._ask()
            if self._phrase != ARM_PHRASE:
                raise UsageError("the safety phrase was not typed: no infrared light")
        elif not APPROVED_EXPOSURE_SHA256:
            self._tell(IR_REMINDER)
        runner = Runner(
            self._config,
            self._events,
            self._camera,
            lock=request.lock(),
            check_processes=self._check_processes,
        )
        return runner.run(RunRequest(), task, drives_ir=True)

    def _stimulus(self, backend: OutputBackend) -> StimulusController:
        """Only reached with ``stimulus.wiring_confirmed`` (``_impossible``)."""
        if not self._config.stimulus.wiring_confirmed:
            raise UsageError("the wiring of the flash LED is not confirmed")
        return build_stimulus(backend, on_event=self._emit)

    @contextlib.contextmanager
    def _replay(self, request: RecogniseRequest) -> Iterator[FileReplaySource]:
        """The recording as a source, under the lock (one writer of templates, A27). A bad
        recording is a usage error: there is no camera to restart."""
        assert request.recording is not None  # noqa: S101
        key = self._data().key
        try:
            source = FileReplaySource(request.recording, key=key)
        except (SourceError, OSError) as exc:
            raise UsageError(f"recording: {error_text(exc)}") from None
        try:
            with owned_camera(source, lock=request.lock(), check_processes=False):
                yield source
        except SourceError as exc:
            raise UsageError(f"recording: {error_text(exc)}") from None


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
