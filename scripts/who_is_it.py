"""Whose eye is in front of the camera, and which one? A live demo (Pi, light of the room, A39).

    python -m iriskey ...            is the platform; this is only a demonstration tool:
    .venv/bin/python scripts/who_is_it.py --config config/red-light.yaml --subjects s001 s002
    .venv/bin/python scripts/who_is_it.py ... --save s002:left       # save an eye, two codes

**A photo of the eye passes.** There is no check that the eye is alive, and the match limit was
never tested on enough people. It sends no event; open nothing with it. It also says openly which
eye it was: never use it beside the silent alarm (Sprint 18), which hides exactly that.

One JSON object per line on stdout, whenever something changes: ``{"state": ..., "who": <subject
code>, "eye": "right" | "left" | ""}``. States: ``looking`` (with ``hint``), ``known``,
``stranger``, ``unclear``, ``saved``, ``refused`` (with ``reason``). Codes only, **never a name**:
the names stay on the computer that shows them (``scripts/who_screen.py``, A19). No distance and no
score.

The whole picture is searched, so the eye need not be in the middle. The focus follows the size of
the iris (nearly the same for everybody). An answer needs three pictures that agree with each other.
``--save`` wants the eye twice, with a pause between: two codes of one eye are recognised better.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from live_view import PORT, LiveView

from iriskey.app.attempt import circle_of
from iriskey.app.biometrics import EnrollmentRefused, check_eye, enroll
from iriskey.app.config import ConfigError, load_config
from iriskey.app.exit_codes import EXIT_OK, EXIT_USAGE
from iriskey.app.live import MIN_SHOTS, BusFeed, most_typical
from iriskey.app.meter import LightMeter, manual_exposure
from iriskey.app.person import PersonCommand
from iriskey.app.runner import HANG_ALLOWANCE_S, UsageError
from iriskey.app.verify_files import load_threshold
from iriskey.app.verify_flow import MAX_BLINK_MS
from iriskey.camera.capabilities import CapabilityError
from iriskey.camera.capture import CaptureManager
from iriskey.camera.ownership import CameraLock
from iriskey.cli import Words, camera_source
from iriskey.core.events import EventWriter
from iriskey.core.eyes import EYE_MARGIN, EYES, NONE
from iriskey.modules.eye import make_detector, make_tracker
from iriskey.modules.eye.quality import MAX_EDGE_BLUR_PX, IrisQuality, QualityResult
from iriskey.sinks.datadir import DataDirError, subject_code
from iriskey.sinks.templates import TemplateError, TemplateStore
from iriskey.vision.iris import IrisCode, IrisSegmenter, PackedCode, Probe, encode, normalize
from iriskey.vision.iris.template import TemplateFormatError, from_payload

NOTE = "Demo: a photo of the eye would pass too. Open nothing with it."
NO_EYE = {"no_pupil", "no_iris", "weak_pupil", "pupil_ratio"}
IRIS_PX = (120.0, 240.0)  # smaller: too far away; larger: too near
PX_PER_DIOPTRE = 20.75  # iris width / lens position: 166 px at 8.0 (12.5 cm)
LENS = (5.0, 12.0)
OFFSETS = (0.0, 0.5, -0.5, 1.0, -1.0)  # dioptres to try while the pupil edge is not sharp
SWEEP = (8.0, 7.0, 6.0, 6.5, 7.5, 8.5, 9.5)  # to search when no eye is seen
SETTLED_S = 0.4  # the lens needs 8 pictures
LOST_S = 1.0  # so long without an eye: the next eye may be somebody else's
MEMORY_S, MEMORY = 3.0, 5  # good pictures that one answer looks at
APART_S = 0.15  # neighbouring pictures are nearly the same picture
STEADY_S = 0.6  # a hint is said only after it stayed the same for so long
SAVES = 2
SHOW_S = 3.0  # with --save: first only "show your right eye"
ALIVE_S = 2.0  # a line comes at least this often, so an ended reader is noticed

Say = Callable[[dict[str, object]], None]


@dataclass(frozen=True)
class Entry:
    who: str  # subject code
    eye: str  # right, left or none (nobody noted it)
    code: PackedCode


@dataclass(frozen=True)
class Answer:
    state: str  # known | stranger | unclear
    who: str = ""
    eye: str = ""

    def line(self) -> dict[str, object]:
        return {"state": self.state, "who": self.who, "eye": self.eye}


def decide(near: Iterable[tuple[str, str, float]], limit: float) -> Answer:
    """``near``: (person, eye, distance) of every saved code. Never a guess: two people, or the two
    eyes of one person, must differ clearly."""
    best: dict[tuple[str, str], float] = {}
    for who, eye, distance in near:
        if math.isfinite(distance):
            best[who, eye] = min(distance, best.get((who, eye), math.inf))
    inside = {key: d for key, d in best.items() if d <= limit}
    if not inside:
        return Answer("stranger" if best else "unclear")
    who = min(inside, key=lambda key: inside[key])[0]
    if _too_close(best, {key for key in best if key[0] == who}, limit):
        return Answer("unclear")
    named = {key: d for key, d in best.items() if key[0] == who and key[1] != NONE}
    seen = {key: d for key, d in named.items() if d <= limit}
    if not seen:
        return Answer("known", who)  # this person, but nobody noted which eye that code is
    eye = min(seen, key=lambda key: seen[key])
    if _too_close(named, {eye}, limit):
        return Answer("unclear")
    return Answer("known", who, eye[1])


def _too_close(
    best: dict[tuple[str, str], float], chosen: set[tuple[str, str]], limit: float
) -> bool:
    mine = min(best[key] for key in chosen)
    others = [d for key, d in best.items() if key not in chosen]
    return any(d <= limit or d - mine < EYE_MARGIN for d in others)


class Focus:
    """Which lens position next? From the size of the iris, then small steps until it is sharp."""

    def __init__(self, lens: float) -> None:
        self.lens = lens
        self._offset = self._step = 0
        self._changed = self._seen = -math.inf

    def next(self, now: float, iris_px: float | None, blur: float | None) -> float | None:
        """The new position, or None: stay."""
        if iris_px is not None:
            self._seen = now
        if now - self._changed < SETTLED_S:
            return None
        if iris_px is None:
            if now - self._seen < LOST_S:
                return None
            self._step = (self._step + 1) % len(SWEEP)
            return self._go(now, SWEEP[self._step])
        if blur is not None and blur <= MAX_EDGE_BLUR_PX * 0.8:
            return None  # sharp enough: never touch it
        want = iris_px / PX_PER_DIOPTRE
        if abs(want + OFFSETS[self._offset] - self.lens) < 0.3:  # it is there, and not sharp
            self._offset = (self._offset + 1) % len(OFFSETS)
        return self._go(now, want + OFFSETS[self._offset])

    def _go(self, now: float, lens: float) -> float:
        self._changed, self.lens = now, round(min(LENS[1], max(LENS[0], lens)), 2)
        return self.lens


class Memory:
    """The iris codes of the last good pictures of the eye that is there now."""

    def __init__(self) -> None:
        self._codes: deque[tuple[float, IrisCode]] = deque(maxlen=MEMORY)
        self._last_eye = -math.inf

    def seen(self, now: float) -> None:
        self._last_eye = now

    def lost(self, now: float) -> bool:
        """The eye was away for so long that everything before it does not count any more."""
        if now - self._last_eye < LOST_S:
            return False
        self._codes.clear()
        return True

    def wants(self, now: float) -> bool:
        return not self._codes or now - self._codes[-1][0] >= APART_S

    def add(self, now: float, code: IrisCode) -> IrisCode | None:
        """The code that is most typical, once enough pictures agree."""
        self._codes.append((now, code))
        while now - self._codes[0][0] > MEMORY_S:
            self._codes.popleft()
        if len(self._codes) < MIN_SHOTS:
            return None
        best = most_typical([(code, None) for _, code in self._codes])  # type: ignore[misc]
        return None if best is None else best[0]


class Steady:
    """The hint for the person: it does not jump with every picture."""

    def __init__(self) -> None:
        self.shown = self._raw = ""
        self._since = -math.inf

    def update(self, now: float, hint: str) -> str:
        if hint != self._raw:
            self._raw, self._since = hint, now
        if not self.shown or now - self._since >= STEADY_S:
            self.shown = hint
        return self.shown


def hint_for(quality: QualityResult) -> str:
    reasons = set(quality.reasons)
    if quality.iris_px is None or reasons & NO_EYE:
        return "no_eye"
    if quality.iris_px < IRIS_PX[0]:
        return "closer"
    if quality.iris_px > IRIS_PX[1]:
        return "further"
    for reason, hint in (
        ("occluded", "open_eye"),
        ("glints", "reflection"),
        ("blur", "hold_still"),
    ):
        if reason in reasons:
            return hint
    return "ok"


class NobodyReads(Exception):
    """The program that started this one is gone: stop and free the camera."""


def to_stdout(line: dict[str, object]) -> None:
    try:
        print(json.dumps(line), flush=True)
    except OSError:
        raise NobodyReads from None


class WhoIsIt(PersonCommand):
    def run(
        self,
        subjects: Sequence[str],
        say: Say,
        *,
        save: tuple[str, str] | None = None,
        token: str = "",
        port: int = PORT,
        seconds: float = math.inf,
        lock: CameraLock | None = None,
    ) -> int:
        limit = load_threshold(self._config.verify.files_path, demo=True)
        if limit is None:
            raise UsageError("threshold-demo.yaml is missing")
        try:
            data = self._data()
            entries = [e for who in subjects for e in self._entries(who)]
            store = TemplateStore(data.for_subject(save[0])) if save else None
        except (DataDirError, TemplateError, TemplateFormatError) as exc:
            return self._storage(exc)
        if not entries and save is None:
            raise UsageError("none of these people has a saved eye")

        def task(manager: CaptureManager) -> int:
            view = LiveView(manager, token, port) if token else None
            try:
                self._watch(manager, entries, limit.threshold, say, store, save, view, seconds)
            finally:
                if view is not None:
                    view.close()
            return EXIT_OK

        return self._run_camera(lock if lock is not None else CameraLock(), task)

    def _entries(self, who: str) -> list[Entry]:
        folder = self._data().existing_subject(who)
        if folder is None:
            return []
        records = [record for _, record in TemplateStore(folder).load_all()]
        return [
            Entry(who, r.eye, PackedCode(from_payload(r.code_format, r.payload))) for r in records
        ]

    def _watch(
        self,
        manager: CaptureManager,
        entries: list[Entry],
        limit: float,
        say: Say,
        store: TemplateStore | None,
        save: tuple[str, str] | None,
        view: LiveView | None,
        seconds: float,
    ) -> None:
        profile, info = self._profile(), manager.info
        meter = LightMeter(profile, manager.set_controls) if profile.measure_light else None
        settled = manual_exposure(profile) if meter is None else meter.settled
        # The whole picture: the search region of the config is for one eye in the middle.
        tracker = make_tracker(make_detector({}), self._scale(info.width), info.fps, MAX_BLINK_MS)
        quality, segmenter, memory = IrisQuality(), IrisSegmenter(), Memory()
        focus, steady = Focus(profile.lens_position or 8.0), Steady()
        told: dict[str, object] = {}
        asked = {"who": save[0], "eye": save[1]} if save else {}
        saved, away, start, alive = 0, True, None, -math.inf

        def tell(line: dict[str, object]) -> None:
            nonlocal told
            if line != told:
                told = line
                say(line)

        feed = BusFeed(manager, self._config.stall_timeout_s + HANG_ALLOWANCE_S)
        try:
            say({"state": "started"})  # the live picture is open now
            while (frame := feed.next(newest=True)) is not None:
                now = frame.sensor_ts_ns / 1e9
                start = now if start is None else start
                if now - start > seconds:
                    return
                if now - alive >= ALIVE_S:
                    alive = now
                    say({"state": "alive"})
                if not settled(frame) or (meter is not None and meter.adjust(frame)):
                    continue
                tracker.update(frame.index, frame.sensor_ts_ns, frame.pixels)
                pupil = tracker.last_pupil
                look = quality.assess(frame.pixels, pupil)
                hint = hint_for(look)
                eye = pupil is not None and hint != "no_eye"
                shown = steady.update(now, hint)
                if view is not None:
                    good = hint not in ("closer", "further")
                    size = look.iris_px or 0.0
                    view.show((pupil.cx, pupil.cy, size, good) if eye and pupil else None)
                iris, blur = (look.iris_px, look.edge_blur_px) if eye else (None, None)
                lens = focus.next(now, iris, blur)
                if lens is not None:
                    try:
                        manager.set_controls({"LensPosition": lens})
                    except CapabilityError:
                        pass  # a camera without a movable lens (tests)
                if eye:
                    memory.seen(now)
                if asked and now - start < SHOW_S:
                    tell({"state": "looking", "hint": "show", **asked})
                    continue
                gone = memory.lost(now)
                away = away or gone
                if gone or told.get("state") in (None, "looking"):
                    tell({"state": "looking", "hint": shown, **asked})
                if not look.passed or pupil is None or not memory.wants(now):
                    continue
                found = segmenter.segment(frame.pixels, circle_of(pupil))
                code = None if found is None else encode(normalize(frame.pixels, found))
                typical = None if code is None else memory.add(now, code)
                if typical is None:
                    continue
                if store is None or save is None:
                    probe = Probe(typical)
                    near = [(e.who, e.eye, _distance(probe, e.code)) for e in entries]
                    tell(decide(near, limit).line())
                elif away:  # the second code: only after the eye went away and came back
                    away = False
                    reason = _save(store, typical, save[1])
                    if reason:  # probably the other eye by mistake: wait for the right one
                        tell({"state": "refused", "reason": reason, **asked})
                        continue
                    saved += 1
                    tell({"state": "saved", "count": saved, **asked})
                    if saved >= SAVES:
                        return
        except NobodyReads:
            return
        finally:
            feed.close()


def _distance(probe: Probe, code: PackedCode) -> float:
    found = probe.against(code)
    return math.inf if found is None else found.hd_norm


def _save(store: TemplateStore, code: IrisCode, eye: str) -> str:
    """ "" = saved, else the reason why not."""
    try:
        reason = check_eye(store, code, eye)
        if not reason:
            enroll(store, code, quality_passed=True, eye=eye)
    except EnrollmentRefused:
        return "too_few_bits"
    except TemplateError as exc:  # full or damaged
        raise DataDirError(str(exc)) from None
    return reason


def _eye_to_save(text: str) -> tuple[str, str]:
    who, _, eye = text.partition(":")
    try:
        subject_code(who)
    except DataDirError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    if eye not in EYES:
        raise argparse.ArgumentTypeError("use <subject code>:right or <subject code>:left")
    return who, eye


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path)
    parser.add_argument("--subjects", nargs="*", default=[], help="codes, never names")
    parser.add_argument("--save", type=_eye_to_save, metavar="CODE:EYE", help="save an eye instead")
    parser.add_argument("--live-token", default="", help="show the picture on 127.0.0.1")
    parser.add_argument("--live-port", type=int, default=PORT)
    parser.add_argument("--seconds", type=float, default=math.inf)
    args = parser.parse_args(argv)
    if bool(args.subjects) == bool(args.save):
        parser.error("either --subjects or --save")
    if args.live_token and len(args.live_token) < 16:
        parser.error("--live-token must have at least 16 characters")
    tell = Words()
    tell(NOTE)
    try:
        for who in args.subjects:
            subject_code(who)
        tool = WhoIsIt(load_config(args.config), EventWriter(sys.stderr), camera_source, tell)
        return tool.run(
            args.subjects,
            to_stdout,
            save=args.save,
            token=args.live_token,
            port=args.live_port,
            seconds=args.seconds,
        )
    except (UsageError, ConfigError, DataDirError) as exc:
        tell(f"who_is_it: {exc}")
        return EXIT_USAGE
    finally:
        tell.close()


if __name__ == "__main__":
    sys.exit(main())
