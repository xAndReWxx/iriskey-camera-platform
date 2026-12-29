"""The silent alarm on a real eye (Pi, light of the room, A39; test tool for S18-T6).

    .venv/bin/python scripts/alarm_live.py --config config/red-light.yaml --subject s001 \\
        --alarm ~/.config/iriskey/alarm.json

**A photo of the eye passes: there is no check that the eye is alive.** ``iriskey verify`` has that
check and cannot match before it is set up, so this tool tries the alarm without it. It makes no
signed event and no ``verify_result``. **Open nothing with it.**

One visit is one attempt, and one message to ``alarm_receiver.py``:

1. the eye is recognised as in the live demo (``who_is_it.py``: the same focus and the same rule,
   never a guess between the two eyes);
2. "Nearly done": for 4.5 s the eye is watched, as ``iriskey verify`` does it (``vision/gaze.py``);
3. the answer, at a fixed moment: MATCH, NO MATCH or NO DECISION. Never which eye it was, or whether
   an alarm was sent;
4. after that the message goes out through the real alarm program (``iriskey_alarm.py``), which
   reads the hidden code as it does at the door;
5. the next attempt starts only when the eye went away: nobody raises the alarm twice by standing
   still.

What raises the alarm is only in the private settings file. ``--numbers FILE`` keeps where the
pupil was during the 4.5 s, in a private file, to measure how often a look is missed or seen by
mistake. That file shows which eye it was and where it looked: delete it after the measurement.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "examples" / "consumer")]

from iriskey_alarm import AlarmError, AlarmSender, _open_private, load_settings  # noqa: E402
from live_view import PORT, LiveView  # noqa: E402
from who_is_it import (  # noqa: E402
    ALIVE_S,
    NOTE,
    Answer,
    Entry,
    Focus,
    Memory,
    NobodyReads,
    Say,
    Steady,
    WhoIsIt,
    _distance,
    decide,
    hint_for,
    to_stdout,
)

from iriskey.app.attempt import circle_of, place_of  # noqa: E402
from iriskey.app.config import ConfigError, load_config  # noqa: E402
from iriskey.app.exit_codes import EXIT_OK, EXIT_USAGE  # noqa: E402
from iriskey.app.guide import IRIS_MM  # noqa: E402
from iriskey.app.live import ANSWER_S, BusFeed  # noqa: E402
from iriskey.app.meter import LightMeter, manual_exposure  # noqa: E402
from iriskey.app.runner import HANG_ALLOWANCE_S, KEY_HINT, UsageError  # noqa: E402
from iriskey.app.verify_files import load_threshold  # noqa: E402
from iriskey.app.verify_flow import MAX_BLINK_MS  # noqa: E402
from iriskey.camera.capabilities import CapabilityError  # noqa: E402
from iriskey.camera.capture import CaptureManager  # noqa: E402
from iriskey.camera.ownership import CameraLock  # noqa: E402
from iriskey.cli import Words, camera_source  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.core.eyes import EYES, NONE, Hidden  # noqa: E402
from iriskey.core.frame import Frame  # noqa: E402
from iriskey.core.secret_file import KeyFileError, load_secret_file  # noqa: E402
from iriskey.modules.eye import make_detector, make_tracker  # noqa: E402
from iriskey.modules.eye.quality import IrisQuality  # noqa: E402
from iriskey.sinks.datadir import DataDirError, subject_code  # noqa: E402
from iriskey.sinks.templates import TemplateError  # noqa: E402
from iriskey.vision.gaze import (  # noqa: E402
    MIN_REFERENCE,
    REFERENCE_S,
    WATCH_S,
    GazeWatch,
    PupilPlace,
)
from iriskey.vision.iris import IrisSegmenter, Probe, encode, normalize  # noqa: E402
from iriskey.vision.iris.template import TemplateFormatError  # noqa: E402

GIVE_UP_S = 6.0  # after the first answer that is not a match
HOLD_S = 3.0  # the answer stays at least this long
WATCH_HALF_PX = 320  # the eye region while it watches, as wide as in config/red-light.yaml:
# never the other eye, which would look like a very large movement
MATCH, NO_MATCH, NO_DECISION = "match", "no_match", "no_decision"
RESULTS = {"known": MATCH, "stranger": NO_MATCH, "unclear": NO_DECISION}

Report = Callable[[Mapping[str, object], bool], None]  # AlarmSender.report


class Places(GazeWatch):
    """``GazeWatch``, and what it saw, for ``--numbers``."""

    def __init__(self, px_per_mm: float, hold_s: float) -> None:
        super().__init__(px_per_mm, hold_s)
        self.rows: list[list[object]] = []

    def before(self, ts_ns: int, place: PupilPlace | None) -> None:
        super().before(ts_ns, place)
        self._row("before", ts_ns, place)

    def add(self, ts_ns: int, place: PupilPlace | None) -> None:
        super().add(ts_ns, place)
        self._row("watch", ts_ns, place)

    def _row(self, part: str, ts_ns: int, p: PupilPlace | None) -> None:
        numbers = [] if p is None else [p.cx, p.cy, p.major, p.minor, p.angle, p.top]
        self.rows.append([part, round(ts_ns / 1e6), *(round(n, 2) for n in numbers)])

    def why(self, stage: str) -> None:
        """Where the search stopped in the last picture."""
        self.rows[-1].append(stage)


@dataclass
class Found:
    """An eye that was recognised, or not, and what is known about it."""

    answer: Answer
    x: float
    y: float
    px_per_mm: float


class AlarmLive(WhoIsIt):
    def watch_for_alarms(
        self,
        subject: str,
        report: Report,
        say: Say,
        *,
        token: str = "",
        port: int = PORT,
        seconds: float = math.inf,
        attempts: int = 0,
        numbers: Callable[[dict[str, object]], None] | None = None,
        lock: CameraLock | None = None,
    ) -> int:
        """``report``: gets one record after every attempt. ``attempts``: 0 = no limit."""
        limit = load_threshold(self._config.verify.files_path, demo=True)
        if limit is None:
            raise UsageError("threshold-demo.yaml is missing")
        try:
            entries = self._entries(subject)
        except (DataDirError, TemplateError, TemplateFormatError) as exc:
            return self._storage(exc)
        if not entries:
            raise UsageError("this person has no saved eye")
        entries = [entry for entry in entries if entry.eye in EYES]  # without a side: no alarm
        if not entries:
            raise UsageError("no eye of this person was saved with its side")
        if not {*EYES} <= {entry.eye for entry in entries}:
            self._tell("Only one eye is saved with its side: the other one cannot raise the alarm.")
        try:
            eye_key = load_secret_file(self._config.eye_key_path)
        except KeyFileError as exc:
            raise UsageError(f"{exc}: {KEY_HINT}") from None

        def task(manager: CaptureManager) -> int:
            view = LiveView(manager, token, port) if token else None
            feed = BusFeed(manager, self._config.stall_timeout_s + HANG_ALLOWANCE_S)
            try:
                desk = _Desk(self, manager, feed, say, view, seconds)
                desk.explain = numbers is not None
                say({"state": "started"})  # the live picture is open now
                done = 0
                while not attempts or done < attempts:
                    outcome = desk.attempt(entries, limit.threshold)
                    if outcome is None:
                        break
                    found, look, watch = outcome
                    matched = RESULTS[found.answer.state] == MATCH
                    eye = (found.answer.eye or NONE) if matched else NONE
                    try:  # the screen first
                        desk.say({"state": RESULTS[found.answer.state]})
                    finally:  # and the message in any case, also when the screen was closed
                        report(_record(eye_key, eye, look if matched else NONE), matched)
                    done += 1
                    if numbers is not None:
                        numbers(_numbers(found, look, watch))
                    if desk.alone or (attempts and done >= attempts) or not desk.next_person():
                        break
            except NobodyReads:
                pass
            finally:
                feed.close()
                if view is not None:
                    view.close()
            return EXIT_OK

        return self._run_camera(lock if lock is not None else CameraLock(), task)


class _Desk:
    """The frames of one person after the other. Every method returns None or False when the time is
    over or the camera has stopped."""

    def __init__(
        self,
        tool: AlarmLive,
        manager: CaptureManager,
        feed: BusFeed,
        say: Say,
        view: LiveView | None,
        seconds: float,
    ) -> None:
        self._tool, self._manager, self._feed, self._say = tool, manager, feed, say
        self._view, self._seconds = view, seconds
        profile, self._info = tool._profile(), manager.info
        self._meter = LightMeter(profile, manager.set_controls) if profile.measure_light else None
        meter = self._meter
        self._settled = manual_exposure(profile) if meter is None else meter.settled
        self._scale = tool._scale(self._info.width)
        self._hold_s = tool._config.verify.look_hold_s
        self._quality, self._segmenter = IrisQuality(), IrisSegmenter()
        self._focus = Focus(profile.lens_position or 8.0)
        self._tracker = self._search({})
        self._memory, self._steady = Memory(), Steady()
        self._told: dict[str, object] = {}
        self._start: float | None = None
        self._alive = -math.inf
        self._must_end = False  # an eye was recognised: its message must go out
        self.alone = False  # nobody reads any more
        self.explain = False  # for ``--numbers``: also why a pupil was not found

    def say(self, line: dict[str, object]) -> None:
        """``NobodyReads`` ends the program, but not between a recognised eye and its message."""
        if self.alone:
            return
        try:
            self._say(line)
        except NobodyReads:
            if not self._must_end:
                raise
            self.alone = True

    def attempt(
        self, entries: list[Entry], limit: float
    ) -> tuple[Found, str, Places | None] | None:
        self._tracker = self._search({})
        self._memory, self._steady = Memory(), Steady()
        self._must_end = False
        if self._view is not None:
            self._view.cover(False)
        places: list[tuple[int, PupilPlace | None]] = []  # of the last moment, for the watching
        first: float | None = None  # the first answer that is no match
        while (frame := self._next()) is not None:
            now = frame.sensor_ts_ns / 1e9
            if not self._settled(frame) or (self._meter is not None and self._meter.adjust(frame)):
                places.clear()
                continue
            good = self._look(frame)
            pupil = self._tracker.last_pupil
            places = [*places[-60:], (frame.sensor_ts_ns, place_of(pupil))]
            if self._memory.lost(now):
                first = None  # somebody went away without an answer: no attempt
            if not good or pupil is None or not self._memory.wants(now):
                continue
            ring = self._segmenter.segment(frame.pixels, circle_of(pupil))
            code = None if ring is None else encode(normalize(frame.pixels, ring))
            typical = None if code is None else self._memory.add(now, code)
            if typical is None or ring is None:
                continue
            probe = Probe(typical)
            answer = decide(((e.who, e.eye, _distance(probe, e.code)) for e in entries), limit)
            found = Found(answer, pupil.cx, pupil.cy, 2 * ring.iris.r / IRIS_MM)
            if answer.state == "known":
                straight = _reference(found, places)
                if len(straight) < MIN_REFERENCE:
                    continue  # a look to the side could not be judged: one more picture
                watched = self._watch(found, straight)
                return found, watched.result(), watched
            first = now if first is None else first
            if now - first >= GIVE_UP_S:
                return found, NONE, None
        return None

    def _watch(self, found: Found, straight: list[tuple[int, PupilPlace]]) -> Places:
        """``iriskey verify`` does the same (``app.live``): 4.5 s whatever the eye does, no words,
        and the answer at a fixed moment. The lens and the exposure stay as they are. Whatever ends
        too early, what was seen until then counts."""
        self._must_end = True
        left, top = (max(0, round(v) - WATCH_HALF_PX) for v in (found.x, found.y))
        right = min(self._info.width, round(found.x) + WATCH_HALF_PX)
        bottom = min(self._info.height, round(found.y) + WATCH_HALF_PX)
        region = {"roi_x0": left, "roi_y0": top, "roi_x1": right, "roi_y1": bottom}
        tracker = self._search(region, turned=True)
        gaze = Places(found.px_per_mm, self._hold_s)
        for ts_ns, place in straight:
            gaze.before(ts_ns, place)
        if self._view is not None:
            self._view.cover(True)  # for every match, until the next attempt
        self._tell({"state": "wait"})
        while not gaze.done:
            frame = self._next()
            if frame is None:
                return gaze
            tracker.update(frame.index, frame.sensor_ts_ns, frame.pixels)
            gaze.add(frame.sensor_ts_ns, place_of(tracker.last_pupil))
            if self.explain and tracker.last_pupil is None:
                gaze.why(tracker.detector.diagnose(frame.pixels).stage)
        end_ns = gaze.started_ns + int((WATCH_S + ANSWER_S) * 1e9)
        while (frame := self._next()) is not None:
            if frame.sensor_ts_ns >= end_ns:
                break
        return gaze

    def next_person(self) -> bool:
        """The answer stays for ``HOLD_S``; then the eye must go away before the next attempt."""
        self._told, self._must_end = {}, False
        self._tracker = self._search({})
        self._memory = Memory()
        shown: float | None = None
        while (frame := self._next()) is not None:
            now = frame.sensor_ts_ns / 1e9
            if shown is None:
                shown = now
                self._memory.seen(now)
            self._look(frame, silent=True)
            if now - shown < HOLD_S:
                continue
            if self._memory.lost(now):
                return True
            self._tell({"state": "looking", "hint": "again"})
        return False

    # --- shared -------------------------------------------------------------------------

    def _search(self, settings: Mapping[str, object], turned: bool = False):  # type: ignore[no-untyped-def]
        """The whole picture, or a region of it."""
        detector = make_detector(settings, turned=turned)
        return make_tracker(detector, self._scale, self._info.fps, MAX_BLINK_MS)

    def _next(self) -> Frame | None:
        frame = self._feed.next(newest=True)
        if frame is None:
            return None
        now = frame.sensor_ts_ns / 1e9
        self._start = now if self._start is None else self._start
        if now - self._start > self._seconds:
            return None
        # Notices when nobody reads any more. Not while an answer is due: a search for an eye that
        # looks away takes longer, and the moment of these lines would show it.
        if not self._must_end and now - self._alive >= ALIVE_S:
            self._alive = now
            self.say({"state": "alive"})
        return frame

    def _look(self, frame: Frame, silent: bool = False) -> bool:
        """Guides the person and moves the lens. True: a picture good enough for a code."""
        now = frame.sensor_ts_ns / 1e9
        self._tracker.update(frame.index, frame.sensor_ts_ns, frame.pixels)
        pupil = self._tracker.last_pupil
        seen = self._quality.assess(frame.pixels, pupil)
        hint = hint_for(seen)
        eye = pupil is not None and hint != "no_eye"
        if self._view is not None:
            good = hint not in ("closer", "further")
            self._view.show(
                (pupil.cx, pupil.cy, seen.iris_px or 0.0, good) if eye and pupil else None
            )
        iris, blur = (seen.iris_px, seen.edge_blur_px) if eye else (None, None)
        lens = self._focus.next(now, iris, blur)
        if lens is not None:
            try:
                self._manager.set_controls({"LensPosition": lens})
            except CapabilityError:
                pass  # a camera without a movable lens (tests)
        if eye:
            self._memory.seen(now)
        if not silent:
            self._tell({"state": "looking", "hint": self._steady.update(now, hint)})
        return bool(seen.passed)

    def _tell(self, line: dict[str, object]) -> None:
        if line != self._told:
            self._told = line
            self.say(line)


def _reference(
    found: Found, places: list[tuple[int, PupilPlace | None]]
) -> list[tuple[int, PupilPlace]]:
    """The last pictures of **this** eye before the watching, while it looks into the camera. The
    search goes through the whole picture and may have been at the other eye for a moment."""
    since = places[-1][0] - REFERENCE_S * 1e9
    return [
        (ts_ns, p)
        for ts_ns, p in places
        if p is not None
        and ts_ns >= since
        and max(abs(p.cx - found.x), abs(p.cy - found.y)) < WATCH_HALF_PX
    ]


def _record(key: bytes, eye: str, look: str) -> dict[str, object]:
    """What the alarm program reads in a ``verify_result``. It is **not** one: no signature, never
    written anywhere."""
    event_id, attempt_id = secrets.token_hex(16), secrets.token_hex(16)
    code = Hidden(key, attempt_id, eye, look).code(event_id)
    return {"event_id": event_id, "payload": {"attempt_id": attempt_id, "eye": code}}


def _numbers(found: Found, look: str, watch: Places | None) -> dict[str, object]:
    return {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "result": RESULTS[found.answer.state],
        "eye": found.answer.eye,
        "look": look,
        "px_per_mm": round(found.px_per_mm, 3),
        "rows": [] if watch is None else watch.rows,
    }


def _to_file(path: Path) -> Callable[[dict[str, object]], None]:
    os.close(_open_private(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND))  # a mistake is said now

    def write(line: dict[str, object]) -> None:
        with os.fdopen(_open_private(path, os.O_WRONLY | os.O_APPEND), "a", encoding="ascii") as f:
            f.write(json.dumps(line) + "\n")

    return write


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path)
    parser.add_argument("--subject", required=True, help="a code, never a name")
    parser.add_argument("--alarm", type=Path, required=True, help="private settings of the alarm")
    parser.add_argument("--live-token", default="", help="show the picture on 127.0.0.1")
    parser.add_argument("--live-port", type=int, default=PORT)
    parser.add_argument("--seconds", type=float, default=math.inf)
    parser.add_argument("--attempts", type=int, default=0, help="stop after so many (0: never)")
    parser.add_argument("--numbers", type=Path, help="private file for the measurement")
    args = parser.parse_args(argv)
    if args.live_token and len(args.live_token) < 16:
        parser.error("--live-token must have at least 16 characters")
    if args.attempts < 0:
        parser.error("--attempts must be 0 or more")
    tell = Words()
    tell(NOTE)
    sender = None
    try:
        subject_code(args.subject)
        config = load_config(args.config)
        numbers = _to_file(args.numbers) if args.numbers is not None else None
        sender = AlarmSender(load_settings(args.alarm))
        tool = AlarmLive(config, EventWriter(sys.stderr), camera_source, tell)
        return tool.watch_for_alarms(
            args.subject,
            sender.report,
            to_stdout,
            token=args.live_token,
            port=args.live_port,
            seconds=args.seconds,
            attempts=args.attempts,
            numbers=numbers,
        )
    except (UsageError, ConfigError, DataDirError, AlarmError) as exc:
        tell(f"alarm_live: {exc}")
        return EXIT_USAGE
    except OSError as exc:
        tell(f"alarm_live: {type(exc).__name__}")
        return EXIT_USAGE
    finally:
        if sender is not None:
            sender.close()  # what waits is sent once more, or after the next start
        tell.close()


if __name__ == "__main__":
    sys.exit(main())
