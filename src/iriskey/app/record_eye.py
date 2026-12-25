"""``iriskey record-eye``: guided infrared recordings of one eye (S15-P6, A38).

    iriskey record-eye --subject s001 --eye right --day 1

One recording is one pulse of at most ``MAX_LIGHT_S`` seconds and nothing more: there is no extra
light for aiming, the words help the person during the pulse and the next one is better. A few
dark frames before and after the pulse are recorded too. Between two recordings the light
rests (``safety.ir``) while the last one is written to the card.

**Refused before the camera opens**, in this order: no approved safety document, infrared off
in the config, a clock that nobody confirmed, not enough light left for today, wrong day, not
enough space, safety phrase not typed.

**Day 1 and day 2** are never mixed (S15-T2): the names say which eye and which day, all
recordings of one day are at most ``SAME_DAY_S`` apart, and day 2 starts at least that long after
day 1. The name of a recording says: ``eye-<right|left>-day<1|2>-<UTC time>-<n>-<random>``. Next to
it lies a small sealed file ``<name>.note`` with the time of the light and of the flash. **A
recording without a note does not count** (no light, or it was not written to the end).

The program cannot know which eye it sees. It says the side in words before every recording;
the person decides.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import secrets
import time
from calendar import timegm
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from iriskey.app.day_light import clock_is_sure
from iriskey.app.exit_codes import EXIT_OK
from iriskey.app.guide import TEXTS, Guide
from iriskey.app.light import Light, LightError, day_light
from iriskey.app.live import AFTER_FLASH_S, PULSE_MIN_WAIT_S, SETTLE_S, BusFeed
from iriskey.app.meter import manual_exposure
from iriskey.app.person import PersonCommand
from iriskey.app.runner import BURST_WRITE_TIMEOUT, HANG_ALLOWANCE_S, UsageError
from iriskey.app.verify_flow import MAX_BLINK_MS
from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import CameraLock
from iriskey.camera.source import SourceError, SourceInfo
from iriskey.core.bus import FrameBus
from iriskey.core.eyes import EYES
from iriskey.core.recording import open_new_private
from iriskey.core.sealed import writer_for
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.quality import IrisQuality
from iriskey.sinks.burst import DEFAULT_MAX_SECONDS, Burst, RawBurstRecorder
from iriskey.sinks.datadir import DataDir, DataDirError, subject_code
from iriskey.stimulus.controller import StimulusError

MAX_LIGHT_S = 4.0  # one recording; never more, also not by an option
MIN_LIGHT_S = 1.0
DEFAULT_COUNT, MAX_COUNT = 8, 10
MARGIN_S = 0.2  # recorded before and after the light
SLACK_S = 0.6  # room for a slow SD card before the light goes on (ISSUE-093)
READY_S = 3.0  # "look into the camera", then the light
GOOD_SHARE = 0.5  # of the pictures that were checked (provisional)
SAME_DAY_S = 12 * 3600.0
NOTE_SCHEMA = "iriskey.eye-recording/v1"
NOTE_SUFFIX = ".note"
_random = secrets.SystemRandom()
NOTE_RE = re.compile(r"eye-(right|left)-day([12])-(\d{8}T\d{6}Z)-\d+-[0-9a-f]+\.note")
LATE_S = 0.1  # the flash comes with the next picture, and that one may be late (ISSUE-104)


@dataclass(frozen=True)
class RecordRequest:
    subject: str
    eye: str
    day: int
    count: int = DEFAULT_COUNT
    seconds: float = MAX_LIGHT_S
    flash: bool = False  # one flash of the visible LED, for the reflex of the pupil
    lock_dir: Path | None = None  # tests only

    def __post_init__(self) -> None:
        try:
            subject_code(self.subject)
        except DataDirError as exc:
            raise UsageError(str(exc)) from None
        if self.eye not in EYES or self.day not in (1, 2):
            raise UsageError("--eye is right or left, --day is 1 or 2")
        if not 1 <= self.count <= MAX_COUNT:
            raise UsageError(f"--count must be 1 to {MAX_COUNT}")
        if not MIN_LIGHT_S <= self.seconds <= MAX_LIGHT_S:
            raise UsageError(f"--seconds must be {MIN_LIGHT_S:g} to {MAX_LIGHT_S:g} (light)")
        if self.flash and self.seconds < PULSE_MIN_WAIT_S + AFTER_FLASH_S + 0.2:
            raise UsageError("--flash needs --seconds 3 or more")

    @property
    def light_s(self) -> float:
        return self.count * self.seconds

    @property
    def burst_s(self) -> float:
        """The longest that one recording may take; it ends earlier, right after the light."""
        return min(DEFAULT_MAX_SECONDS, self.seconds + 2 * MARGIN_S + SLACK_S)

    def lock(self) -> CameraLock:
        folder = self.lock_dir
        return CameraLock() if folder is None else CameraLock(folder / "camera.lock")


def check_day(names: Iterable[str], eye: str, day: int, now: float) -> str:
    """Why a recording of this eye may not get this day now ("" = it may). ``names``: what is
    in the folder of the person. Only the notes count: a recording without light has none."""
    times: dict[int, list[float]] = {1: [], 2: []}
    for name in names:
        found = NOTE_RE.fullmatch(name)
        if found and found[1] == eye:
            times[int(found[2])].append(timegm(time.strptime(found[3], "%Y%m%dT%H%M%SZ")))
    first, second = times[1], times[2]
    if any(t > now + 60 for t in first + second):
        return "The clock of this computer is wrong: a recording comes from the future."
    if day == 1:
        if second:
            return f"Day 2 of the {eye} eye exists already. Day 1 is finished."
        if first and now - min(first) > SAME_DAY_S:
            return f"Day 1 of the {eye} eye was more than 12 hours ago. Use --day 2."
        return ""
    if not first:
        return f"There is no day 1 of the {eye} eye yet. Use --day 1."
    if now - max(first) < SAME_DAY_S:
        return f"Day 1 of the {eye} eye was less than 12 hours ago. Come back tomorrow."
    if second and now - min(second) > SAME_DAY_S:
        return f"Day 2 of the {eye} eye is finished (it was more than 12 hours ago)."
    return ""


class EyeRecorder(PersonCommand):
    def record(self, request: RecordRequest) -> int:
        self._check_light()
        info = self._profile()
        if request.flash and not self._config.stimulus.wiring_confirmed:
            raise UsageError("--flash: the wiring of the flash LED is not confirmed")
        if not clock_is_sure():
            raise UsageError(
                "the clock of this computer is not confirmed, so day 1 and day 2 could be mixed. "
                "Connect it to the network for a minute, then try again"
            )
        lock = request.lock()
        day = day_light(lock.path.parent)
        if day.left_s() < request.light_s:
            raise UsageError(
                f"light left for today: {day.left_s():.0f} s, these recordings need "
                f"{request.light_s:.0f} s (both eyes together, {day.limit_s:.0f} s in 24 hours)"
            )
        try:
            root = self._data()
            folder = root.existing_subject(request.subject)
            names = [] if folder is None else [p.name for p in folder.root.iterdir()]
            reason = check_day(names, request.eye, request.day, time.time())
            if reason:
                raise UsageError(reason)
            size = SourceInfo(info.name, info.width, info.height, info.fps)
            plan = RawBurstRecorder(FrameBus(), root, size).plan(request.burst_s)
            root.require_free(request.count * plan[1])
        except DataDirError as exc:
            return self._storage(exc)
        self._tell(
            f"{request.eye.upper()} eye, day {request.day}: {request.count} recordings with "
            f"{request.seconds:g} s of light each. Light today: {day.used_s():.0f} of "
            f"{day.limit_s:.0f} s. Space: {request.count * plan[1] / 1e9:.1f} GB."
        )

        def task(manager: CaptureManager) -> int:
            backend = self._gpio()
            stimulus = self._stimulus(backend) if request.flash else None
            try:
                flash_s = self._config.stimulus.flash_ms / 1000
                flash = None if stimulus is None else lambda: stimulus.flash(flash_s)
                with self._light(lock, backend) as light:
                    data = root.for_subject(request.subject)
                    session = _Session(self, manager, data, light, request, flash)
                    session.run()
            finally:
                if stimulus is not None:
                    stimulus.close()
            self._tell(f"Light today: {day.used_s():.0f} of {day.limit_s:.0f} s.")
            return EXIT_OK

        return self._run_camera(lock, task)


class _Session:
    """The recordings of one run, on the main thread, with the camera and the light."""

    def __init__(
        self,
        command: EyeRecorder,
        manager: CaptureManager,
        data: DataDir,
        light: Light,
        request: RecordRequest,
        flash: Callable[[], int] | None,
    ) -> None:
        self._command = command
        self._tell = command._tell
        self._emit = command._emit
        self._data = data
        self._light = light
        self._request = request
        self._flash = flash
        self._settled = manual_exposure(command._profile())
        info = manager.info
        self._scale = command._scale(info.width)
        self._fps = info.fps
        config = command._config
        self._bursts = RawBurstRecorder(manager.bus, data, info, profile=config.profile)
        self._feed = BusFeed(manager, config.stall_timeout_s + HANG_ALLOWANCE_S)

    def run(self) -> None:
        good = done = 0
        try:
            for number in range(1, self._request.count + 1):
                if not self._rest(number):
                    break
                result = self._one()
                if result is None:
                    break
                done += 1
                good += result
        finally:
            self._feed.close()
        self._tell(f"{good} of {done} recordings are good.")

    def _rest(self, number: int) -> bool:
        """In the dark until the next pulse is allowed. False: there will be none."""
        request = self._request
        wait = self._light.wait_s(request.seconds)
        if math.isinf(wait):
            self._tell("Stop: the infrared light has reached its limit.")
            return False
        if wait > READY_S:
            self._tell(f"Rest. The next light comes in {wait:.0f} seconds.")
        start = time.monotonic() + max(READY_S, wait)
        told = False
        while (left := start - time.monotonic()) > 0:
            if left <= READY_S and not told:
                told = True
                self._tell(
                    f"Recording {number} of {request.count}: {request.eye.upper()} eye. "
                    "Look into the camera."
                )
            if self._feed.next(newest=True) is None:
                return False
        return True

    def _one(self) -> bool | None:
        """One recording. True: it is good; None: no light or no pictures."""
        request = self._request
        name = self._data.new_name(f"eye-{request.eye}-day{request.day}")
        note = _Note(name, request.eye, request.day, request.seconds, request.flash)
        burst = self._bursts.start(request.burst_s, name)
        self._emit("recording_started", {"kind": "burst", "name": name, "encrypted": True})
        stopped: BaseException | None = None
        try:
            try:
                if self._dark(MARGIN_S):
                    note.light_on_ns = self._light.pulse(request.seconds)
                    self._watch(note)
            finally:
                self._light.off()  # first of all, also after a signal
            if note.light_on_ns:
                self._dark(MARGIN_S)
        except LightError as exc:
            self._tell(f"The infrared light did not switch on ({exc}).")
        except BaseException as exc:  # noqa: BLE001 - raised again when the pictures are safe
            stopped = exc
        burst.stop()
        stopped = self._save(burst, note, stopped)
        if stopped is not None:
            raise stopped
        if not note.light_on_ns:
            return None
        why = note.problem()
        self._tell(f"Not good: {why}" if why else "This recording is good.")
        return not why

    def _save(
        self, burst: Burst, note: _Note, stopped: BaseException | None
    ) -> BaseException | None:
        """Write the pictures to the end, also when somebody stops the program now (about 20 s
        on the SD card, at most some minutes with a card that hangs). Only the first signal counts
        (``owned_camera``): a second Ctrl+C does not end this. Returns the first reason to end."""
        while True:
            try:
                self._finish(burst, note)
            except (KeyboardInterrupt, SystemExit) as exc:
                if stopped is not None:
                    raise
                stopped = exc
                self._tell("Wait. The last recording is being saved.")
                continue
            except Exception as exc:  # noqa: BLE001 - the first reason counts
                stopped = stopped or exc
            return stopped

    def _dark(self, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self._feed.next(newest=True) is None:
                return False
        return True

    def _watch(self, note: _Note) -> None:
        """Look at the newest frames while the light is on, and give words."""
        eye = make_detector(self._command._settings)
        tracker = make_tracker(eye, self._scale, self._fps, MAX_BLINK_MS)
        quality, guide, said = IrisQuality(), Guide(self._scale), ""
        flash = self._flash
        latest = self._request.seconds - AFTER_FLASH_S - LATE_S
        flash_after = _random.uniform(PULSE_MIN_WAIT_S, latest)
        while self._light.lasting_s() > 0:
            frame = self._feed.next(newest=True)
            self._light.beat()
            if frame is None:
                return
            now = frame.sensor_ts_ns
            note.light_s = (now - note.light_on_ns) / 1e9
            if note.light_s < SETTLE_S:
                continue
            tracker.update(frame.index, now, frame.pixels)
            pupil = tracker.last_pupil
            hint = guide.update(now, frame.pixels, pupil, quality.assess(frame.pixels, pupil))
            note.hints[hint if self._settled(frame) else "exposure"] += 1
            if guide.shown and guide.shown != said:
                said = guide.shown
                self._tell(TEXTS[said])
            if flash is not None and note.light_s >= flash_after:
                if self._light.lasting_s() >= AFTER_FLASH_S:  # else: too late in this pulse
                    try:
                        note.flash_on_ns = flash()
                    except StimulusError as exc:
                        self._tell(f"The flash did not work ({exc}).")
                flash = None

    def _finish(self, burst: Burst, note: _Note) -> None:
        end = time.monotonic() + BURST_WRITE_TIMEOUT
        trouble: SourceError | None = None
        try:
            while not burst.done and time.monotonic() < end:
                if self._feed.next(newest=True) is None:  # empty the queue; see a dead camera
                    break
        except SourceError as exc:  # what is in memory is still written
            trouble = exc
        result = burst.wait(BURST_WRITE_TIMEOUT)
        self._emit(
            "burst_written",
            {
                "name": result.name,
                "complete": result.complete,
                "frames": result.frames_written,
                "recorder_drops": result.recorder_drops,
                "error": result.error,
            },
        )
        note.missing = result.recorder_drops + result.sensor_gaps
        note.frames = result.frames_written
        note.last_ts_ns = result.last_ts_ns or 0
        if not result.complete:
            raise DataDirError(f"the recording is not complete: {result.error}")
        if note.light_on_ns:  # without light it is no recording of this day
            save_note(self._data, note)
        if trouble is not None:
            raise trouble


@dataclass
class _Note:
    """What somebody needs to know about one recording later. It holds no picture."""

    name: str
    eye: str
    day: int
    wanted_s: float
    wants_flash: bool
    light_on_ns: int = 0  # the clock of the frames
    light_s: float = 0.0
    flash_on_ns: int | None = None
    frames: int = 0
    last_ts_ns: int = 0  # the last picture of the recording
    missing: int = 0  # frames that did not fit, and gaps of the sensor
    hints: Counter[str] = field(default_factory=Counter)  # of the pictures that were checked

    @property
    def good_share(self) -> float:
        return self.hints["ok"] / max(1, self.hints.total())

    def problem(self) -> str:
        """In words; "" = the recording is good."""
        if self.light_s < self.wanted_s - 0.3:
            return "the light went off too early."
        if self.missing or self.last_ts_ns < self.light_on_ns + self.light_s * 1e9:
            return "pictures are missing."
        if self.wants_flash and self.flash_on_ns is None:
            return "there was no flash."
        if self.good_share >= GOOD_SHARE:
            return ""
        worst = (self.hints - Counter(ok=self.hints["ok"])).most_common(1)
        return TEXTS.get(worst[0][0], "the exposure was wrong.") if worst else "no pictures."

    def as_json(self) -> bytes:
        body = {
            "schema": NOTE_SCHEMA,
            "recording": self.name,
            "eye": self.eye,
            "day": self.day,
            "light_on_ns": self.light_on_ns,
            "light_s": round(self.light_s, 3),
            "flash_on_ns": self.flash_on_ns,
            "frames": self.frames,
            "frames_missing": self.missing,
            "good_share": round(self.good_share, 3),
            "problem": self.problem(),
        }
        return json.dumps(body).encode() + b"\n"


def save_note(data: DataDir, note: _Note) -> Path:
    """Sealed, private, never over an old file."""
    path = data.path(note.name, NOTE_SUFFIX)
    raw = os.fdopen(open_new_private(path), "wb")
    with contextlib.closing(writer_for(raw, data.key, path)) as out:
        out.write(note.as_json())
    return path
