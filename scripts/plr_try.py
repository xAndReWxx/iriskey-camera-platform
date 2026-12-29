"""How does the pupil react to the flash? (Pi, light of the room, for the liveness ranges, P8-T3)

    .venv/bin/python scripts/plr_try.py --config config/red-light.yaml --kind eye --count 10 \\
        --numbers ~/plr-numbers.jsonl
    .venv/bin/python scripts/plr_try.py --summary ~/plr-numbers.jsonl

It measures with the code of ``iriskey verify``: aim, wait a random time, one flash of the visible
LED, 4 s of pictures. It recognises nobody, saves no picture and decides nothing. After each flash
it says how much smaller the pupil got and how fast. ``--kind photo`` and ``--kind screen`` measure
what must be refused later: a printed eye, and a video of an eye on a phone.

It needs the flash LED (``docs/flash-led.md``) and ``stimulus.wiring_confirmed: true``. Infrared is
refused here. The numbers show how this person's pupil reacts: a private file, deleted after the
ranges were made. ``--summary`` prints the middle and the edges of each kind, and never a rate.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "examples" / "consumer")]

from iriskey_alarm import _open_private  # noqa: E402
from live_view import PORT, LiveView  # noqa: E402
from who_is_it import NobodyReads, Say, to_stdout  # noqa: E402

from iriskey.app.attempt import AttemptAnalysis  # noqa: E402
from iriskey.app.config import ConfigError, load_config  # noqa: E402
from iriskey.app.exit_codes import EXIT_OK, EXIT_USAGE  # noqa: E402
from iriskey.app.live import BusFeed, LiveSession  # noqa: E402
from iriskey.app.meter import LightMeter, manual_exposure  # noqa: E402
from iriskey.app.person import PersonCommand  # noqa: E402
from iriskey.app.runner import HANG_ALLOWANCE_S, UsageError  # noqa: E402
from iriskey.camera.capture import CaptureManager  # noqa: E402
from iriskey.camera.ownership import CameraLock  # noqa: E402
from iriskey.cli import Words, camera_source  # noqa: E402
from iriskey.core.events import EventWriter  # noqa: E402
from iriskey.stimulus.controller import MAX_FLASHES  # noqa: E402
from iriskey.vision.plr import PlrError, PlrFeatures, features  # noqa: E402

KINDS = ("eye", "photo", "screen")
REST_S = 6.0  # until the pupil is as large as before
SHOWN = ("ca_bpd", "lat_s", "cv_mm_s", "bpd_mm", "coverage")
NOTE = "Look beside the LED, never into it. People who react to flashing light do not take part."


class _EveryTry:
    """``iriskey verify`` limits the tries, so that nobody can practise. Here nothing is decided."""

    def start(self) -> None:
        pass


def judge(analysis: AttemptAnalysis) -> tuple[PlrFeatures | None, str]:
    """What the pupil did, or why nobody can say it."""
    if analysis.hole:
        return None, "pictures were lost"
    assert analysis.onset_ns is not None  # noqa: S101 - a measurement has a flash
    try:
        found = features(
            analysis.ts, analysis.diameters, analysis.onset_ns, 0, window_s=analysis.window_s
        )
    except PlrError as exc:
        return None, str(exc)
    return found, ""


class PlrTry(PersonCommand):
    def measure(
        self,
        kind: str,
        count: int,
        say: Say,
        *,
        write: Callable[[dict[str, object]], None] | None = None,
        token: str = "",
        port: int = PORT,
        rest_s: float = REST_S,
        lock: CameraLock | None = None,
    ) -> int:
        if not self._config.stimulus.wiring_confirmed:
            raise UsageError("the wiring of the flash LED is not confirmed (docs/flash-led.md)")
        if self._config.ir.enabled:
            raise UsageError("this tool is for the light of the room: switch infrared off")

        def task(manager: CaptureManager) -> int:
            view = LiveView(manager, token, port) if token else None
            feed = BusFeed(manager, self._config.stall_timeout_s + HANG_ALLOWANCE_S)
            stimulus = self._stimulus(self._gpio())
            flash_s = self._config.stimulus.flash_ms / 1000
            try:
                say({"state": "started"})
                for n in range(1, count + 1):
                    got = self._session(manager, feed, say)._measure(
                        lambda: stimulus.flash(flash_s),
                        _EveryTry(),  # type: ignore[arg-type]
                    )
                    if isinstance(got, str):  # nothing was measured, and there was no flash
                        say({"state": "reaction", "n": n, "of": count, "why": got})
                        if got == "frames_ended":
                            break
                        continue
                    found, why = judge(got)
                    say({"state": "reaction", "n": n, "of": count, **_short(found, why)})
                    if write is not None:
                        write(_row(kind, got, found, why))
                    if n < count and not _rest(feed, rest_s):
                        break
            except NobodyReads:
                pass
            finally:
                stimulus.close()
                feed.close()
                if view is not None:
                    view.close()
            return EXIT_OK

        return self._run_camera(lock if lock is not None else CameraLock(), task)

    def _session(self, manager: CaptureManager, feed: BusFeed, say: Say) -> LiveSession:
        profile = self._profile()
        meter = LightMeter(profile, manager.set_controls) if profile.measure_light else None

        def emit(name: str, fields: Mapping[str, object]) -> None:
            if name == "guide":
                say({"state": "looking", "hint": fields["hint"]})

        return LiveSession(
            feed,
            scale=self._scale(manager.info.width),
            fps=manager.info.fps,
            settings=self._settings,
            emit=emit,
            tell=lambda _words: None,  # the screen says it
            attempt_id="",
            source="camera",
            settled=manual_exposure(profile),
            meter=meter,
        )


def _rest(feed: BusFeed, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if feed.next(newest=True) is None:
            return False
    return True


def _short(found: PlrFeatures | None, why: str) -> dict[str, object]:
    if found is None:
        return {"why": why}
    after = None if found.lat is None else round(1000 * found.lat)
    return {"percent": round(100 * found.ca_bpd), "after_ms": after}


def _row(
    kind: str, analysis: AttemptAnalysis, found: PlrFeatures | None, why: str
) -> dict[str, object]:
    onset = analysis.onset_ns or 0
    return {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "kind": kind,
        "why": why,
        "features": None if found is None else {**found.report_fields(), "jump": found.jump},
        "ms": [round((ts - onset) / 1e6) for ts in analysis.ts],
        "mm": [None if d is None else round(d, 3) for d in analysis.diameters],
    }


def summary(rows: list[dict[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {"evidence": "physical camera", "note": "no rate: too few people"}
    for kind in KINDS:
        mine = [row for row in rows if row["kind"] == kind]
        if not mine:
            continue
        good = [row["features"] for row in mine if row["features"] is not None]
        line: dict[str, object] = {"flashes": len(mine), "usable": len(good)}
        for name in SHOWN:
            values = [f[name] for f in good if f[name] is not None]  # type: ignore[index]
            if values:
                edges = np.percentile(np.array(values, dtype=float), (0, 5, 50, 95, 100))
                keys = ("min", "p5", "p50", "p95", "max")
                line[name] = {k: round(float(v), 3) for k, v in zip(keys, edges, strict=True)}
        out[kind] = line
    return out


def _to_file(path: Path) -> Callable[[dict[str, object]], None]:
    import os

    os.close(_open_private(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND))

    def write(row: dict[str, object]) -> None:
        with os.fdopen(_open_private(path, os.O_WRONLY | os.O_APPEND), "a", encoding="ascii") as f:
            f.write(json.dumps(row) + "\n")

    return write


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path)
    parser.add_argument("--kind", choices=KINDS, default="eye")
    parser.add_argument("--count", type=int, default=10, help="flashes")
    parser.add_argument("--numbers", type=Path, help="private file")
    parser.add_argument("--summary", type=Path, help="only read such a file, no camera")
    parser.add_argument("--live-token", default="", help="show the picture on 127.0.0.1")
    parser.add_argument("--live-port", type=int, default=PORT)
    args = parser.parse_args(argv)
    if args.summary is not None:
        lines = args.summary.read_text(encoding="ascii").splitlines()
        print(json.dumps(summary([json.loads(line) for line in lines]), indent=1))
        return EXIT_OK
    if not 1 <= args.count <= MAX_FLASHES:
        parser.error(f"--count must be 1..{MAX_FLASHES}")
    if args.live_token and len(args.live_token) < 16:
        parser.error("--live-token must have at least 16 characters")
    tell = Words()
    tell(NOTE)
    try:
        config = load_config(args.config)
        write = _to_file(args.numbers) if args.numbers is not None else None
        tool = PlrTry(config, EventWriter(sys.stderr), camera_source, tell)
        return tool.measure(
            args.kind,
            args.count,
            to_stdout,
            write=write,
            token=args.live_token,
            port=args.live_port,
        )
    except (UsageError, ConfigError) as exc:
        tell(f"plr_try: {exc}")
        return EXIT_USAGE
    except OSError as exc:
        tell(f"plr_try: {type(exc).__name__}")
        return EXIT_USAGE
    finally:
        tell.close()


if __name__ == "__main__":
    sys.exit(main())
