"""How often is a look after the match missed, or seen where there was none? (S18-T6)

Drawn persons (``tests/fixtures/visits.py``): they look to one side or up, or they move, lean back,
close the eye or go away. The pictures go through the real search for the pupil and the real rule
(``vision/gaze.py``). For each kind of visit it prints the answers and how many were right.

    python scripts/look_benchmark.py --count 20 --jobs 6

``--rule FILE`` judges the same visits with another version of ``gaze.py`` too, for example from
``git show <commit>:src/iriskey/vision/gaze.py``. "blind" is no alarm, but the receiver gets
"trouble". Persons whose straight eye is not found in the beginning are left out, as at the door.

Evidence label: **synthetic**. It compares versions with each other; it is no rate of a real eye.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from fixtures.visits import KINDS, LOOKS, pupils  # noqa: E402
from iriskey.vision import gaze  # noqa: E402


def load_rule(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"rule_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ValueError("not a Python file")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look there
    spec.loader.exec_module(module)
    return module


def one(task: tuple[str, int, str | None]) -> dict[str, object] | None:
    kind, seed, other = task
    visit, px_per_mm, found = pupils(kind, seed)
    if sum(place is not None for t, place in found if t < 0) < gaze.MIN_REFERENCE:
        return None
    rules = {"now": gaze, **({"other": load_rule(Path(other))} if other else {})}
    row: dict[str, object] = {"kind": kind, "seed": seed}
    for name, rule in rules.items():
        watch = rule.GazeWatch(px_per_mm)
        for t, place in found:
            (watch.before if t < 0 else watch.add)(round((t + 5) * 1e9), place)
        answer = watch.result()
        row[name], row[f"{name}_right"] = answer, answer in visit.right_answers
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--count", type=int, default=20, help="visits of each kind")
    parser.add_argument("--first-seed", type=int, default=0)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--kinds", nargs="+", choices=KINDS, default=list(KINDS))
    parser.add_argument("--rule", type=Path, help="another gaze.py, to compare")
    args = parser.parse_args(argv)
    if not (1 <= args.count <= 1000 and 1 <= args.jobs <= 16):
        parser.error("--count must be 1..1000 and --jobs 1..16")
    other = None if args.rule is None else str(args.rule.resolve())
    seeds = range(args.first_seed, args.first_seed + args.count)
    tasks = [(kind, seed, other) for kind in args.kinds for seed in seeds]
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = [row for row in pool.map(one, tasks, chunksize=2) if row is not None]
    report: dict[str, object] = {"evidence": "synthetic", "first_seed": args.first_seed}
    names = ["now", "other"] if other else ["now"]
    for kind in args.kinds:
        mine = [row for row in rows if row["kind"] == kind]
        line: dict[str, object] = {"n": len(mine)}
        for name in names:
            wrong = sum(not row[f"{name}_right"] for row in mine)
            line[name] = {
                "missed" if kind in LOOKS else "false": wrong,
                "answers": dict(Counter(str(row[name]) for row in mine).most_common()),
            }
        report[kind] = line
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
