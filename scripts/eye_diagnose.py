"""P5-T5: why does the pupil detector fail on a recording? (runs on the Pi)

For every ``--every``-th frame of a sealed burst it runs the detector's stages one by
one and counts where the frame drops out: coarse contrast (the darkest spot vs the
frame median, ``MIN_CONTRAST``), the first ellipse (pupil vs surrounding level, blob
size), and the ray fit (coverage, axis ratio). It also reports grey-level percentiles,
the darkest spot's place and spread, sharpness (variance of the Laplacian) around it,
and the real frame rate from ``SensorTimestamp``. **Numbers only; nothing written.**

    .venv/bin/python scripts/eye_diagnose.py ~/iriskey-data/subjects/s001/burst-...
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from iriskey.app.config import load_config
from iriskey.camera.replay_source import FileReplaySource
from iriskey.core.sealed import DataKey
from iriskey.modules.eye import detector as det


def _pct(values: list[float], digits: int = 1) -> dict[str, float | None]:
    if not values:
        return {"p5": None, "p50": None, "p95": None}
    a = np.asarray(values, dtype=float)
    return {f"p{q}": round(float(np.percentile(a, q)), digits) for q in (5, 50, 95)}


def diagnose(source: FileReplaySource, every: int, window: int = 0) -> dict[str, object]:
    d = det.PupilDetector()
    stages: Counter[str] = Counter()
    coarse, first_contrast, spots_x, spots_y, sharp, cover = [], [], [], [], [], []
    levels: dict[str, list[float]] = {k: [] for k in ("p1", "p5", "p50", "p95", "p99")}
    ts: list[int] = []
    n = 0
    for frame in source:
        ts.append(frame.sensor_ts_ns)
        n += 1
        if (n - 1) % every:
            continue
        y = frame.pixels
        if window:  # only the middle of the frame (where the user aimed the eye)
            h, w = y.shape
            y = y[
                max(0, h // 2 - window) : h // 2 + window, max(0, w // 2 - window) : w // 2 + window
            ]
        for key, q in zip(levels, (1, 5, 50, 95, 99), strict=True):
            levels[key].append(float(np.percentile(y[::4, ::4], q)))
        small = y[det.COARSE // 2 :: det.COARSE, det.COARSE // 2 :: det.COARSE]
        k = max(3, int(d.min_d / det.COARSE) | 1)
        lo, _, loc, _ = cv2.minMaxLoc(cv2.blur(small, (k, k)))
        c = float(np.median(small[::2, ::2])) - lo
        coarse.append(c)
        cx, cy = loc[0] * det.COARSE + 2, loc[1] * det.COARSE + 2
        spots_x.append(cx)
        spots_y.append(cy)
        x0, y0 = max(0, cx - 100), max(0, cy - 100)
        patch = y[y0 : cy + 100, x0 : cx + 100]
        sharp.append(float(cv2.Laplacian(patch, cv2.CV_64F).var()))
        if c < det.MIN_CONTRAST:
            stages["no_dark_spot"] += 1
            continue
        roi = cv2.GaussianBlur(
            y[max(0, cy - 112) : cy + 113, max(0, cx - 112) : cx + 113], (5, 5), 0
        )
        h2, w2 = roi.shape
        pupil = float(np.median(roi[h2 // 2 - 3 : h2 // 2 + 4, w2 // 2 - 3 : w2 // 2 + 4]))
        first_contrast.append(float(np.median(roi[::4, ::4])) - pupil)
        first = d._first(y, (cx, cy))
        if first is None:
            stages["first_ellipse_failed"] += 1
            continue
        found = d._rays(y, *first)
        if found is None:
            stages["ray_fit_failed"] += 1
            continue
        cover.append(found.coverage)
        stages["found"] += 1
    gaps = np.diff(np.asarray(ts, dtype=np.int64)) / 1e6 if len(ts) > 1 else np.array([])
    return {
        "evidence": "replay",
        "frames": n,
        "sampled": sum(stages.values()),
        "stages": dict(stages),
        "grey_levels": {k: _pct(v) for k, v in levels.items()},
        "coarse_contrast": _pct(coarse),
        "min_contrast_needed": det.MIN_CONTRAST,
        "around_minus_pupil": _pct(first_contrast),
        "darkest_spot_x": _pct(spots_x, 0),
        "darkest_spot_y": _pct(spots_y, 0),
        "sharpness_lap_var": _pct(sharp),
        "coverage_when_found": _pct(cover, 3),
        "fps_measured": round(1000.0 / float(np.median(gaps)), 2) if gaps.size else None,
        "frame_gaps_over_1_5_periods": int((gaps > 1.5 * float(np.median(gaps))).sum())
        if gaps.size
        else 0,
        "span_s": round(float((ts[-1] - ts[0]) / 1e9), 2) if len(ts) > 1 else 0.0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("recordings", nargs="+", type=Path)
    parser.add_argument("--every", type=int, default=5)
    parser.add_argument("--window", type=int, default=0, help="half size of a centre crop (px)")
    parser.add_argument(
        "--min-contrast", type=float, help="experiment: override the detector's MIN_CONTRAST"
    )
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    config = load_config(args.config)
    config.check_keys_dir()
    key = DataKey.load(config.data_key_path)
    if args.min_contrast is not None:  # experiment only; the module keeps its value
        det.MIN_CONTRAST = float(args.min_contrast)
    for rec in args.recordings:
        with FileReplaySource(rec.expanduser(), key=key) as source:
            report = diagnose(source, max(1, args.every), max(0, args.window))
        print(json.dumps({"recording": rec.name, "window": args.window, **report}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
