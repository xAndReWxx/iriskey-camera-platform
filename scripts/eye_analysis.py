"""P5-T5: analyse a recording of a real eye with the Sprint 6 stages (runs on the Pi).

Replays a (sealed) raw burst through PupilDetector -> PupilTracker -> IrisQuality,
exactly as the ``eye`` module does, and prints **one JSON object with numbers only**
(no image, no path, no name): detection rate, tracker flags, pupil size in px and mm,
centre steps between frames, edge blur and contrast, image brightness, quality pass
rate and reasons, blinks, and processing time per frame. The recording is only read;
nothing is written. Evidence label: ``replay`` (of a physical camera recording).

    .venv/bin/python scripts/eye_analysis.py --recording ~/iriskey-data/subjects/s001/burst-...

Use ``--salvage`` for a ``.partial`` recording; ``--distance-mm`` / ``--px-per-mm`` set
the mm scale (default: calculated for 12.5 cm, D19). Defaults come from the ``eye``
module's settings and the key from the app config (``--config``, ``keys_dir``).
Known limit (architecture review): the per-frame loop repeats ``EyePipeline.process``
(quality cadence, occluded frames left out); keep the two in step until the module
offers a per-frame results hook (A16).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

from iriskey.app.config import ConfigError, load_config
from iriskey.camera.replay_source import FileReplaySource, ReplayFormatError
from iriskey.core.sealed import DataKey
from iriskey.core.secret_file import KeyFileError
from iriskey.modules.eye import ROI_KEYS, EyePipeline, make_detector
from iriskey.modules.eye.calibration import scale_for
from iriskey.modules.eye.detector import PupilDetector
from iriskey.modules.eye.quality import IrisQuality
from iriskey.modules.eye.tracker import PupilTracker

EYE = EyePipeline.SETTINGS


def _stats(values: list[float], digits: int = 2) -> dict[str, float | None]:
    if not values:
        return {"median": None, "p5": None, "p95": None, "min": None, "max": None}
    a = np.asarray(values, dtype=float)
    return {
        "median": round(float(np.median(a)), digits),
        "p5": round(float(np.percentile(a, 5)), digits),
        "p95": round(float(np.percentile(a, 95)), digits),
        "min": round(float(a.min()), digits),
        "max": round(float(a.max()), digits),
    }


def analyse(
    source: FileReplaySource,
    *,
    distance_mm: float,
    px_per_mm: float,
    quality_every: int,
    max_blink_ms: float,
    detector: PupilDetector | None = None,
) -> dict[str, object]:
    """``detector``: default = the ``eye`` module's default detector."""
    info = source.info
    scale = scale_for(info.width, distance_mm, px_per_mm)
    if detector is None:
        detector = make_detector({k: v.default for k, v in EYE.items()})
    tracker = PupilTracker(detector, scale, fps=info.fps, max_blink_ms=max_blink_ms)
    quality = IrisQuality()
    flags: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    diam_px, diam_mm, steps, blur, contrast, coverage = [], [], [], [], [], []
    brightness, saturated, dark, timing, q_timing, iris_px = [], [], [], [], [], []
    blinks_ms: list[float] = []
    frames = found = q_runs = q_pass = 0
    last_centre: tuple[float, float] | None = None
    for frame in source:
        y = frame.pixels
        frames += 1
        t0 = time.perf_counter()
        r = tracker.update(frame.index, frame.sensor_ts_ns, y)
        timing.append((time.perf_counter() - t0) * 1e3)
        flags.update(r.flags)
        sample = y[::8, ::8]
        brightness.append(float(sample.mean()))
        saturated.append(100.0 * float((sample >= 250).mean()))
        dark.append(100.0 * float((sample <= 5).mean()))
        for b in tracker.take_blinks():
            blinks_ms.append(b.duration_ms)
        if not r.found:
            last_centre = None
            continue
        found += 1
        if r.cx is not None and r.cy is not None:
            if last_centre is not None:
                steps.append(float(np.hypot(r.cx - last_centre[0], r.cy - last_centre[1])))
            last_centre = (r.cx, r.cy)
        if "occluded" not in r.flags:
            diam_px.append(float(r.diameter_px or 0.0))
            diam_mm.append(float(r.diameter_mm or 0.0))
        if r.edge_blur_px is not None:
            blur.append(float(r.edge_blur_px))
        if r.coverage is not None:
            coverage.append(float(r.coverage))
        pupil = tracker.last_pupil
        if pupil is not None:
            contrast.append(float(pupil.contrast))
        if (found - 1) % quality_every == 0:
            t1 = time.perf_counter()
            q = quality.assess(y, pupil)
            q_timing.append((time.perf_counter() - t1) * 1e3)
            q_runs += 1
            q_pass += int(q.passed)
            reasons.update(q.reasons)
            if q.iris_px is not None:
                iris_px.append(float(q.iris_px))
    return {
        "evidence": "replay",
        "detector": {
            "min_contrast": detector.min_contrast,
            "min_relative_contrast": detector.min_relative_contrast,
            "roi": None if detector.roi is None else list(detector.roi),
        },
        "width": info.width,
        "height": info.height,
        "fps": info.fps,
        "frames": frames,
        "found_pct": round(100.0 * found / frames, 1) if frames else 0.0,
        "flags": dict(sorted(flags.items())),
        "scale": {"source": scale.source, "px_per_mm": round(scale.px_per_mm, 3)},
        "diameter_px": _stats(diam_px),
        "diameter_mm": _stats(diam_mm, 3),
        "centre_step_px": _stats(steps),
        "edge_blur_px": _stats(blur),
        "contrast": _stats(contrast, 1),
        "coverage": _stats(coverage, 3),
        "image": {
            "mean_level": _stats(brightness, 1),
            "saturated_pct": _stats(saturated, 2),
            "black_pct": _stats(dark, 2),
        },
        "quality": {
            "runs": q_runs,
            "pass_pct": round(100.0 * q_pass / q_runs, 1) if q_runs else None,
            "reasons": dict(sorted(reasons.items())),
            "iris_px": _stats(iris_px, 1),
        },
        "blinks": {"count": len(blinks_ms), "duration_ms": _stats(blinks_ms, 1)},
        "timing_ms": {
            **{k: v for k, v in _stats(timing, 2).items() if k in ("median", "p95", "max")},
            "p50": round(float(np.median(timing)), 2) if timing else None,
            "quality_p95": _stats(q_timing, 2)["p95"],
        },
    }


def _roi(text: str) -> tuple[int, int, int, int]:
    parts = text.split(",")
    if len(parts) != 4 or not all(p.strip().isdigit() for p in parts):
        raise argparse.ArgumentTypeError("use x0,y0,x1,y1 (non-negative integers)")
    x0, y0, x1, y1 = (int(p) for p in parts)
    return x0, y0, x1, y1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--recording", type=Path, required=True)
    parser.add_argument("--config", type=Path, help="app config (for keys_dir)")
    parser.add_argument("--key-file", type=Path, help="default: data.key in keys_dir")
    parser.add_argument("--salvage", action="store_true")
    parser.add_argument("--distance-mm", type=float, default=EYE["distance_mm"].default)
    parser.add_argument("--px-per-mm", type=float, default=EYE["px_per_mm"].default)
    parser.add_argument("--quality-every", type=int, default=EYE["quality_every"].default)
    parser.add_argument("--max-blink-ms", type=float, default=EYE["max_blink_ms"].default)
    parser.add_argument("--min-contrast", type=float, default=EYE["min_contrast"].default)
    parser.add_argument(
        "--min-relative-contrast", type=float, default=EYE["min_relative_contrast"].default
    )
    parser.add_argument("--roi", type=_roi, help="eye region x0,y0,x1,y1 (frame px)")
    args = parser.parse_args(argv)
    settings: dict[str, object] = {k: v.default for k, v in EYE.items()}
    settings["min_contrast"] = args.min_contrast
    settings["min_relative_contrast"] = args.min_relative_contrast
    if args.roi is not None:
        settings.update(zip(ROI_KEYS, args.roi, strict=True))
    try:
        detector = make_detector(settings)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        if args.key_file is not None:
            key_file = args.key_file
        else:
            config = load_config(args.config)
            config.check_keys_dir()
            key_file = config.data_key_path
        key = DataKey.load(key_file)
        source = FileReplaySource(args.recording.expanduser(), key=key, salvage=args.salvage)
        with source:
            report = analyse(
                source,
                distance_mm=args.distance_mm,
                px_per_mm=args.px_per_mm,
                quality_every=args.quality_every,
                max_blink_ms=args.max_blink_ms,
                detector=detector,
            )
    except (KeyFileError, ReplayFormatError, ConfigError) as exc:
        print(f"eye_analysis: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
