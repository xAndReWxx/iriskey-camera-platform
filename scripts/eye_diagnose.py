"""P5-T5: why does the pupil detector fail on a recording? (runs on the Pi)

For every ``--every``-th frame of a sealed burst it runs ``PupilDetector.diagnose``
(the public stage API) and counts where the frame drops out: ``no_candidate``,
``low_contrast`` (the candidate is not darker than its local surround by
``max(min_contrast, min_relative_contrast x surround)``), ``first_ellipse_failed``,
``ray_fit_failed`` or ``found``. It also reports grey-level percentiles, the
candidate's place, contrast and surround, sharpness (variance of the Laplacian) around
it, coverage when found, and the real frame rate from ``SensorTimestamp``.
**Numbers only; nothing written.**

    .venv/bin/python scripts/eye_diagnose.py ~/iriskey-data/subjects/s001/burst-...

``--min-contrast``, ``--min-relative-contrast`` and ``--roi x0,y0,x1,y1`` are ``eye``
module settings, checked like the module's (``make_detector``); experiments only.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

import cv2
import numpy as np

from iriskey.app.config import load_config
from iriskey.camera.replay_source import FileReplaySource
from iriskey.core.frame import Frame
from iriskey.core.sealed import DataKey
from iriskey.modules.eye import ROI_KEYS, make_detector
from iriskey.modules.eye.detector import MIN_CONTRAST, MIN_RELATIVE_CONTRAST, PupilDetector


def _pct(values: list[float], digits: int = 1) -> dict[str, float | None]:
    if not values:
        return {"p5": None, "p50": None, "p95": None}
    a = np.asarray(values, dtype=float)
    return {f"p{q}": round(float(np.percentile(a, q)), digits) for q in (5, 50, 95)}


def diagnose(
    frames: Iterable[Frame], every: int, detector: PupilDetector | None = None
) -> dict[str, object]:
    d = detector or PupilDetector()
    stages: Counter[str] = Counter()
    contrast, surround, cand_x, cand_y, sharp, cover = [], [], [], [], [], []
    levels: dict[str, list[float]] = {k: [] for k in ("p1", "p5", "p50", "p95", "p99")}
    ts: list[int] = []
    n = 0
    for frame in frames:
        ts.append(frame.sensor_ts_ns)
        n += 1
        if (n - 1) % every:
            continue
        y = frame.pixels
        for key, q in zip(levels, (1, 5, 50, 95, 99), strict=True):
            levels[key].append(float(np.percentile(y[::4, ::4], q)))
        result = d.diagnose(y)
        stages[result.stage] += 1
        cand = result.candidate
        if cand is not None:
            contrast.append(cand.contrast)
            surround.append(cand.surround)
            cand_x.append(cand.x)
            cand_y.append(cand.y)
            cx, cy = int(cand.x), int(cand.y)
            patch = y[max(0, cy - 100) : cy + 100, max(0, cx - 100) : cx + 100]
            if patch.size:
                sharp.append(float(cv2.Laplacian(patch, cv2.CV_64F).var()))
        if result.result is not None:
            cover.append(result.result.coverage)
    gaps = np.diff(np.asarray(ts, dtype=np.int64)) / 1e6 if len(ts) > 1 else np.array([])
    return {
        "evidence": "replay",
        "frames": n,
        "sampled": sum(stages.values()),
        "stages": dict(sorted(stages.items())),
        "found_pct": round(100.0 * stages["found"] / max(1, sum(stages.values())), 1),
        "detector": {
            "min_contrast": d.min_contrast,
            "min_relative_contrast": d.min_relative_contrast,
            "roi": None if d.roi is None else list(d.roi),
        },
        "grey_levels": {k: _pct(v) for k, v in levels.items()},
        "candidate_contrast": _pct(contrast),
        "candidate_surround": _pct(surround),
        "candidate_x": _pct(cand_x, 0),
        "candidate_y": _pct(cand_y, 0),
        "sharpness_lap_var": _pct(sharp),
        "coverage_when_found": _pct(cover, 3),
        "fps_measured": round(1000.0 / float(np.median(gaps)), 2) if gaps.size else None,
        "frame_gaps_over_1_5_periods": int((gaps > 1.5 * float(np.median(gaps))).sum())
        if gaps.size
        else 0,
        "span_s": round(float((ts[-1] - ts[0]) / 1e9), 2) if len(ts) > 1 else 0.0,
    }


def _roi(text: str) -> tuple[int, int, int, int]:
    parts = text.split(",")
    if len(parts) != 4 or not all(p.strip().isdigit() for p in parts):
        raise argparse.ArgumentTypeError("use x0,y0,x1,y1 (non-negative integers)")
    x0, y0, x1, y1 = (int(p) for p in parts)
    return x0, y0, x1, y1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("recordings", nargs="+", type=Path)
    parser.add_argument("--every", type=int, default=5)
    parser.add_argument("--min-contrast", type=float, default=MIN_CONTRAST)
    parser.add_argument("--min-relative-contrast", type=float, default=MIN_RELATIVE_CONTRAST)
    parser.add_argument("--roi", type=_roi, help="eye region x0,y0,x1,y1 (frame px)")
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    settings: dict[str, object] = {
        "min_contrast": args.min_contrast,
        "min_relative_contrast": args.min_relative_contrast,
    }
    if args.roi is not None:
        settings.update(zip(ROI_KEYS, args.roi, strict=True))
    try:
        detector = make_detector(settings)
    except ValueError as exc:
        parser.error(str(exc))
    config = load_config(args.config)
    config.check_keys_dir()
    key = DataKey.load(config.data_key_path)
    for rec in args.recordings:
        with FileReplaySource(rec.expanduser(), key=key) as source:
            report = diagnose(source, max(1, args.every), detector)
        print(json.dumps({"recording": rec.name, **report}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
