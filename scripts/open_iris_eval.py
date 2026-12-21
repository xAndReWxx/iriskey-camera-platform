"""P7-T2: compare open-iris (Worldcoin, package ``open-iris``, import ``iris``) with the
IrisKey baseline (``iriskey.modules.iris``) on the same synthetic irises.

Prints one JSON object (numbers only). If ``open-iris`` is not installed, it prints
``{"status": "not run", ...}`` and exits 0: this script **never installs anything**
(project rule: no pip install on the Pi; on the laptop the user decides). Evidence:
synthetic (seeded ``synth_eye`` irises), an upper bound.

    python scripts/open_iris_eval.py [--people 6] [--json-out results.json]

What it measures, per pipeline: segmentation success rate, genuine and impostor
Hamming distances (same person = same ``iris_pattern`` seed with new noise, dilation,
position and a small rotation), d-prime, and time per image. open-iris expects NIR
640x480 images of one eye; the synthetic frame is cropped and resized to that.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import platform
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))


def open_iris_available() -> tuple[bool, str]:
    spec = importlib.util.find_spec("iris")
    if spec is None:
        return False, "package open-iris (import name 'iris') is not installed"
    try:
        module = importlib.import_module("iris")
    except Exception as exc:  # a broken install is a result too
        return False, f"open-iris import failed: {type(exc).__name__}"
    if not hasattr(module, "IRISPipeline"):
        return False, "installed 'iris' package is not open-iris (no IRISPipeline)"
    return True, str(getattr(module, "__version__", "unknown"))


def _dprime(genuine: list[float], impostor: list[float]) -> float | None:
    if len(genuine) < 2 or len(impostor) < 2:
        return None
    mg, mi = statistics.mean(genuine), statistics.mean(impostor)
    vg, vi = statistics.variance(genuine), statistics.variance(impostor)
    return round(abs(mi - mg) / ((vg + vi) / 2) ** 0.5, 2) if vg + vi > 0 else None


def _samples(people: int) -> list[tuple[int, int, np.ndarray]]:
    from fixtures.synth_eye import EyeParams, make_eye

    out = []
    for person in range(people):
        for take in range(2):
            kw = (
                {}
                if take == 0
                else {
                    "pupil_axes": (64.0, 64.0),
                    "pupil_center": (740.0, 450.0),
                    "iris_rotation": 2.5,
                }
            )
            img, _ = make_eye(
                EyeParams(iris_pattern=person, iris_texture=14.0, seed=person * 10 + take, **kw)
            )
            out.append((person, take, img))
    return out


def baseline(samples: list[tuple[int, int, np.ndarray]]) -> dict[str, object]:
    from iriskey.modules.eye.detector import PupilDetector
    from iriskey.modules.iris import Circle, IrisSegmenter, encode, hamming, normalize

    det, seg = PupilDetector(), IrisSegmenter()
    codes, times, failed = {}, [], 0
    for person, take, img in samples:
        t0 = time.perf_counter()
        pupil = det.detect(img)
        s = (
            None
            if pupil is None
            else seg.segment(img, Circle(pupil.cx, pupil.cy, pupil.diameter / 2))
        )
        if s is None:
            failed += 1
            continue
        codes[(person, take)] = encode(normalize(img, s))
        times.append((time.perf_counter() - t0) * 1e3)
    return _scores("iriskey-baseline", codes, times, failed, len(samples), hamming)


def open_iris(samples: list[tuple[int, int, np.ndarray]]) -> dict[str, object]:
    import cv2
    import iris  # type: ignore[import-not-found]

    pipeline = iris.IRISPipeline()
    matcher = iris.HammingDistanceMatcher()
    codes, times, failed = {}, [], 0
    for person, take, img in samples:
        h, w = img.shape
        crop = img[max(0, h // 2 - 240) : h // 2 + 240, max(0, w // 2 - 320) : w // 2 + 320]
        crop = cv2.resize(crop, (640, 480))
        t0 = time.perf_counter()
        out = pipeline(iris.IRImage(img_data=crop, eye_side="left"))
        times.append((time.perf_counter() - t0) * 1e3)
        if out.get("error") is not None or out.get("iris_template") is None:
            failed += 1
            continue
        codes[(person, take)] = out["iris_template"]

    def match(a: object, b: object) -> object:
        return type("R", (), {"hd": float(matcher.run(a, b))})()

    return _scores("open-iris", codes, times, failed, len(samples), match)


def _scores(name, codes, times, failed, n, match):  # type: ignore[no-untyped-def]
    genuine, impostor = [], []
    keys = sorted(codes)
    for i, a in enumerate(keys):
        for b in keys[i + 1 :]:
            r = match(codes[a], codes[b])
            if r is None:
                continue
            (genuine if a[0] == b[0] else impostor).append(float(r.hd))
    return {
        "pipeline": name,
        "images": n,
        "segmentation_failed": failed,
        "genuine_hd": {
            "n": len(genuine),
            "max": max(genuine, default=None),
            "mean": round(statistics.mean(genuine), 4) if genuine else None,
        },
        "impostor_hd": {
            "n": len(impostor),
            "min": min(impostor, default=None),
            "mean": round(statistics.mean(impostor), 4) if impostor else None,
        },
        "d_prime": _dprime(genuine, impostor),
        "ms_per_image_median": round(statistics.median(times), 1) if times else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--people", type=int, default=6)
    args = parser.parse_args(argv)
    if not 2 <= args.people <= 50:
        parser.error("--people must be 2..50")
    report: dict[str, object] = {
        "task": "P7-T2",
        "evidence": "synthetic",
        "python": platform.python_version(),
        "machine": platform.machine(),
    }
    ok, detail = open_iris_available()
    samples = _samples(args.people)
    report["baseline"] = baseline(samples)
    if not ok:
        report["open_iris"] = {"status": "not run", "reason": detail}
    else:
        report["open_iris_version"] = detail
        try:
            report["open_iris"] = open_iris(samples)
        except Exception as exc:  # report, do not crash: the comparison is the result
            report["open_iris"] = {"status": "failed", "reason": f"{type(exc).__name__}"}
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
