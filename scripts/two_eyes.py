"""S15-T3 and S15-T4: right and left eye as two entries, on sealed recordings (runs on the Pi).

How often is each eye accepted, and how often is one eye reported as the other one?

    .venv/bin/python scripts/two_eyes.py --subject s001 \\
        --both <start of a name> ... --one <start of a name> ...

``--both``: starts of the names of recordings with **both eyes in the picture**. There the place in
the picture says which eye it is, never the comparison. ``--one``: recordings with one eye in the
picture; nobody noted which one, so the output only says what the program would answer.

The picture is searched with the program's own detector, quality check, iris outline, iris code and
demo limit. A take = the most typical code of up to 5 good pictures in a row (``app.live``), so it
is close to one run of ``iriskey enrol``, but without the aiming. Statistics: ``bench.two_eyes``.

Prints one JSON object with **numbers only**: no picture, name, path or iris code. Nothing is
written; iris codes stay in memory. Evidence: **replay** of physical camera recordings.
At most two processes (ISSUE-080).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from multiprocessing import Pool
from pathlib import Path

import cv2
import numpy as np

from iriskey.app.attempt import circle_of
from iriskey.app.biometrics import AnyThreshold, Gallery
from iriskey.app.config import ConfigError, load_config
from iriskey.app.live import SLOTS, most_typical
from iriskey.app.verify_files import load_threshold
from iriskey.bench.two_eyes import EYES, LEFT, RIGHT, Take, evaluate, spread
from iriskey.camera.replay_source import FileReplaySource
from iriskey.camera.source import SourceError
from iriskey.core.sealed import DataKey
from iriskey.core.secret_file import KeyFileError
from iriskey.modules.eye.detector import PupilDetector, PupilResult
from iriskey.modules.eye.quality import IrisQuality
from iriskey.sinks.datadir import DataDir, DataDirError
from iriskey.sinks.templates import TemplateStore
from iriskey.vision.iris import IrisCode, IrisSegmenter, encode, hamming, normalize

MARGIN = 0.05  # the two entries must differ by this much (chosen before the first run)
APART_PX = 450  # two eyes: about 4.6 iris widths, so 552 px at the smallest accepted iris (120 px)
SIDE_PX = 250  # a single eye belongs to the place where that eye was in the nearest pair


@dataclass(frozen=True)
class Look:
    """One good eye in one picture (in memory only)."""

    n: int  # picture number in the recording
    x: float
    blur: float
    code: IrisCode


def eyes_in(y: np.ndarray, detector: PupilDetector) -> list[PupilResult]:
    """Up to two pupils, at least ``APART_PX`` apart, from left to right."""
    h, w = y.shape
    first = detector.detect(y)
    if first is None:
        parts = [(0, 0, w // 2, h), (w // 2, 0, w, h)]
    else:
        parts = [(0, 0, int(first.cx) - APART_PX, h), (int(first.cx) + APART_PX, 0, w, h)]
    found = [] if first is None else [first]
    for part in parts:
        if part[2] - part[0] >= 200:
            pupil = detector.detect(y, region=part)
            if pupil is not None and all(abs(pupil.cx - p.cx) >= APART_PX for p in found):
                found.append(pupil)
    return sorted(found, key=lambda p: p.cx)[:2] if len(found) < 3 else []


def read(job: tuple[Path, Path, int]) -> tuple[dict[str, int], list[list[Look]]]:
    """All good eyes of one recording, one list per picture, and what was left out."""
    path, key_file, every = job
    cv2.setNumThreads(1)
    detector, quality, segmenter = PupilDetector(), IrisQuality(), IrisSegmenter()
    seen: Counter[str] = Counter()
    pictures: list[list[Look]] = []
    with FileReplaySource(path, key=DataKey.load(key_file)) as source:
        for n, frame in enumerate(source):
            if n % every:
                continue
            seen["pictures"] += 1
            looks = []
            for pupil in eyes_in(frame.pixels, detector):
                seen["pupils"] += 1
                if not quality.assess(frame.pixels, pupil).passed:
                    continue
                seen["good_quality"] += 1
                iris = segmenter.segment(frame.pixels, circle_of(pupil))
                if iris is not None:
                    code = encode(normalize(frame.pixels, iris))
                    looks.append(Look(n, pupil.cx, pupil.edge_blur_px, code))
            seen["codes"] += len(looks)
            seen["both_eyes"] += len(looks) == 2
            pictures.append(looks)
    return dict(seen), pictures


def by_place(pictures: Sequence[Sequence[Look]]) -> tuple[dict[str, list[Look]], int]:
    """Which eye is it? Two eyes in a picture: by their order. One eye: like the nearest picture
    with both, if it is close to one of their places and far from the other. Else it is left out
    (the second value counts them)."""
    pairs = [(p[0].n, p[0].x, p[1].x) for p in pictures if len(p) == 2]
    out: dict[str, list[Look]] = {eye: [] for eye in EYES}
    skipped = 0
    for looks in pictures:
        if len(looks) == 2:
            out[LEFT].append(looks[0])
            out[RIGHT].append(looks[1])
        elif looks:
            look = looks[0]
            _, left, right = min(pairs, key=lambda p: abs(p[0] - look.n), default=(0, 0.0, 0.0))
            near = sorted((abs(look.x - x), eye) for x, eye in ((left, LEFT), (right, RIGHT)))
            if pairs and near[0][0] <= SIDE_PX < near[1][0]:
                out[near[0][1]].append(look)
            else:
                skipped += 1
    return out, skipped


def takes_of(looks: Sequence[Look]) -> Iterator[IrisCode | None]:
    """Up to ``SLOTS`` good pictures in a row → their most typical code; None: they disagree, or
    they are too few (the program would say "no answer")."""
    for start in range(0, len(looks), SLOTS):
        best = most_typical([(look.code, None) for look in looks[start : start + SLOTS]])  # type: ignore[misc]
        yield None if best is None else best[0]


def matrix(codes: Sequence[IrisCode]) -> np.ndarray:
    d = np.zeros((len(codes), len(codes)))
    for i, a in enumerate(codes):
        for j in range(i):
            found = hamming(a, codes[j])
            d[i, j] = d[j, i] = float("nan") if found is None else found.hd_norm
    return d


def report(
    both: Sequence[tuple[dict[str, int], list[list[Look]]]],
    one: Sequence[tuple[dict[str, int], list[list[Look]]]],
    limit: float,
) -> tuple[dict[str, object], list[Take], list[IrisCode]]:
    takes: list[Take] = []
    codes: list[IrisCode] = []
    seen, no_answer, place_unknown = [], Counter[str](), 0
    for number, (counts, pictures) in enumerate([*both, *one], 1):
        labelled = number <= len(both)
        seen.append({"recording": number, "both_expected": labelled, **counts})
        if labelled:
            groups, skipped = by_place(pictures)
            place_unknown += skipped
        else:
            groups = {"eye_not_noted": [p[0] for p in pictures if len(p) == 1]}
        for eye, looks in groups.items():
            for code in takes_of(looks):
                if code is None:
                    no_answer[eye] += 1
                else:
                    takes.append(Take(number, eye if labelled else None))
                    codes.append(code)
    d = matrix(codes)
    ways = [evaluate(takes, d, limit=limit, margin=MARGIN, stored=k) for k in (1, 2, 3)]
    out: dict[str, object] = {
        "task": "S15-T3, S15-T4",
        "evidence": "replay",
        "limit": limit,
        "margin": MARGIN,
        "recordings": seen,
        "place_unknown": place_unknown,
        "takes": dict(Counter(t.eye or "eye_not_noted" for t in takes)),
        "takes_without_answer": dict(no_answer),
        "distances": spread(takes, d),
        "two_entries": [w for w in ways if w is not None],
    }
    return out, takes, codes


def saved_eye(
    gallery: Gallery,
    subject: str,
    takes: Sequence[Take],
    codes: Sequence[IrisCode],
    limit: AnyThreshold,
) -> dict[str, dict[str, int]]:
    """Which of the eyes is the one that ``iriskey enrol`` saved?"""
    out: dict[str, Counter[str]] = {}
    for take, code in zip(takes, codes, strict=True):
        answer = gallery.verify(subject, code, limit).decision
        out.setdefault(take.eye or "eye_not_noted", Counter())[answer] += 1
    return {eye: dict(counts) for eye, counts in out.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path)
    parser.add_argument("--subject", required=True, help="the code, never a name")
    parser.add_argument("--both", nargs="+", required=True, metavar="NAME")
    parser.add_argument("--one", nargs="*", default=[], metavar="NAME")
    parser.add_argument("--every", type=int, default=1, help="use every n-th picture")
    parser.add_argument("--jobs", type=int, choices=(1, 2), default=2)
    args = parser.parse_args(argv)
    if args.every < 1:
        parser.error("--every must be at least 1")
    try:
        config = load_config(args.config)
        config.check_keys_dir()
        limit = load_threshold(config.verify.files_path, demo=True)
        key = DataKey.load(config.data_key_path)
        folder = DataDir(config.data_path, key=key).existing_subject(args.subject)
        if limit is None or folder is None:
            raise ConfigError("threshold-demo.yaml or the subject is missing")
        names = [_find(folder.root, starts) for starts in (args.both, args.one)]
        if set(names[0]) & set(names[1]):
            raise ConfigError("a recording is in --both and in --one")
        jobs = [(path, config.data_key_path, args.every) for part in names for path in part]
        if args.jobs == 1:
            results = [read(job) for job in jobs]
        else:
            with Pool(args.jobs) as pool:
                results = pool.map(read, jobs, chunksize=1)
        split = len(names[0])
        out, takes, codes = report(results[:split], results[split:], limit.threshold)
        store = TemplateStore(folder)
        if store.names():
            gallery = Gallery([store])
            out["saved_eye"] = saved_eye(gallery, args.subject, takes, codes, limit)
    except (ConfigError, DataDirError, KeyFileError, SourceError) as exc:
        print(f"two_eyes: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out))
    return 0


def _find(folder: Path, starts: Sequence[str]) -> list[Path]:
    """The finished recordings whose name starts with one of ``starts``."""
    found: list[Path] = []
    for start in starts:
        hits = sorted(
            p
            for p in folder.iterdir()
            if p.is_dir() and p.name.startswith("burst-") and p.name.startswith(start)
        )
        hits = [p for p in hits if not p.name.endswith(".partial") and p not in found]
        if not hits:
            raise ConfigError("no (new) recording has a name that starts like that")
        found += hits
    return found


if __name__ == "__main__":
    sys.exit(main())
