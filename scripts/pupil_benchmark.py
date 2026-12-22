"""How often is the pupil found in the RIGHT place? (Sprint 14, S14-T2.)

Runs the shipped detector on drawn hard scenes with known truth
(``tests/fixtures/hard_scene.py``) and counts, for each kind of scene:

- ``right``: centre within 10 % and size within 15 % of the true pupil diameter;
- ``wrong``: something else was reported as a pupil;
- ``missed``: nothing was reported.

``--iris`` also checks the iris edge and the mask (only where the pupil was right): the
circle within 5 % of the true iris diameter, and the share of the iris that is used.

    python scripts/pupil_benchmark.py --count 100 --jobs 6

Evidence label: **synthetic**. It compares versions of the detector with each other; it
does not say how well a real eye works. Prints JSON, numbers only.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from fixtures.hard_scene import KINDS, hard_scene  # noqa: E402
from iriskey.modules.eye import make_detector  # noqa: E402
from iriskey.vision.iris import Circle, IrisSegmenter, normalize  # noqa: E402

CENTRE_TOLERANCE = 0.10  # x true pupil diameter
SIZE_TOLERANCE = 0.15
IRIS_TOLERANCE = 0.05  # x true iris diameter, for centre and size


def one(task: tuple[str, int, bool]) -> dict[str, object]:
    kind, seed, with_iris = task
    img, truth = hard_scene(kind, seed)
    detector = make_detector({})
    t = time.perf_counter()
    found = detector.detect(img)
    row: dict[str, object] = {"kind": kind, "seed": seed, "ms": 1e3 * (time.perf_counter() - t)}
    if found is None:
        return {**row, "result": "missed"}
    if truth is None:
        return {**row, "result": "wrong"}
    off = math.hypot(found.cx - truth.cx, found.cy - truth.cy) / truth.diameter
    size = found.diameter / truth.diameter - 1
    if off > CENTRE_TOLERANCE or abs(size) > SIZE_TOLERANCE:
        return {**row, "result": "wrong"}
    row |= {"result": "right", "off": off, "size": size}
    if with_iris:
        seg = IrisSegmenter().segment(img, Circle(found.cx, found.cy, found.diameter / 2))
        if seg is None:
            return {**row, "iris": "missed"}
        d = truth.iris_diameter
        shift = math.hypot(seg.iris.cx - truth.iris_cx, seg.iris.cy - truth.iris_cy) / d
        ok = shift <= IRIS_TOLERANCE and abs(2 * seg.iris.r / d - 1) <= IRIS_TOLERANCE
        row |= {"iris": "right" if ok else "wrong", "usable": normalize(img, seg).usable}
    return row


def summary(rows: list[dict[str, object]]) -> dict[str, object]:
    n = len(rows)
    out: dict[str, object] = {"n": n}
    for name in ("right", "wrong", "missed"):
        out[name] = sum(r["result"] == name for r in rows)
    right = [r for r in rows if r["result"] == "right"]
    if right:
        out["centre_error_pct_p50"] = round(100 * float(np.median([r["off"] for r in right])), 2)  # type: ignore[misc]
        sizes = [abs(r["size"]) for r in right]  # type: ignore[arg-type]
        out["size_error_pct_p50"] = round(100 * float(np.median(sizes)), 2)
    if any("iris" in r for r in right):
        for name in ("right", "wrong", "missed"):
            out[f"iris_{name}"] = sum(r.get("iris") == name for r in right)
        usable = [r["usable"] for r in right if r.get("iris") == "right"]
        if usable:
            out["usable_p50"] = round(float(np.median(usable)), 3)  # type: ignore[arg-type]
    out["ms_p50"] = round(float(np.median([r["ms"] for r in rows])), 1)  # type: ignore[misc]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int, default=100, help="scenes of each kind")
    parser.add_argument("--first-seed", type=int, default=0)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--iris", action="store_true", help="check iris edge and mask too")
    parser.add_argument("--list", action="store_true", help="also list the wrong seeds")
    args = parser.parse_args(argv)
    if not (1 <= args.count <= 10_000 and 1 <= args.jobs <= 16):
        parser.error("--count must be 1..10000 and --jobs 1..16")
    seeds = range(args.first_seed, args.first_seed + args.count)
    tasks = [(kind, seed, args.iris) for kind in KINDS for seed in seeds]
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(one, tasks, chunksize=4))
    report: dict[str, object] = {"evidence": "synthetic", "first_seed": args.first_seed}
    for kind in KINDS:
        report[kind] = summary([r for r in rows if r["kind"] == kind])
        if args.list:
            bad = [r["seed"] for r in rows if r["kind"] == kind and r["result"] == "wrong"]
            report[f"{kind}_wrong_seeds"] = bad
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
