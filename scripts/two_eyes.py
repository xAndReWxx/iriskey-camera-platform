"""S15-T3 and S15-T4: right and left eye as two entries, on sealed recordings (runs on the Pi).

How often is each eye accepted, and how often is one eye reported as the other one?

    .venv/bin/python scripts/two_eyes.py --subject s001 --recordings <start of a name> ...

**Which eye is it?** The place in the picture says that, never the comparison: some pictures of the
recording must show both eyes, of about the same size and as far apart as two eyes are. Without them
nobody knows (``eye_not_noted``): then the output only says what the program would answer.

The picture is searched with the program's own detector, quality check, iris outline, iris code and
demo limit. A take = the most typical code of up to 5 good pictures in a row (``app.live``), so it
is close to one run of ``iriskey enrol``, but without the aiming. An eye without any take in a
recording is counted in ``no_take``, with the reason. Statistics: ``bench.two_eyes``.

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
from iriskey.app.live import MIN_SHOTS, SLOTS, most_typical
from iriskey.app.verify_files import load_threshold
from iriskey.bench.two_eyes import EYES, LEFT, NOT_NOTED, RIGHT, Take, evaluate, spread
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
NO_EYE = {"no_iris", "weak_pupil", "pupil_ratio"}  # quality reasons: this dark spot is no pupil
MIN_PAIRS = 3  # pictures with both eyes, else one false dark spot could name the eyes
PAIR_APART = (3.3, 6.0)  # x iris width between two eyes (measured: 4.2 to 4.6)
PAIR_SIZE = 0.75  # the smaller iris / the larger one, at least
PAIR_HEIGHT = 1.5  # x iris width: more is no pair of eyes
SIDE_PX = 250  # a single eye belongs to the place where that eye was in the nearest pair


@dataclass(frozen=True)
class Look:
    """One good eye in one picture (in memory only)."""

    n: int  # picture number in the recording
    x: float
    code: IrisCode


@dataclass(frozen=True)
class Seen:
    """What one recording gives (in memory only)."""

    counts: dict[str, int]
    pairs: list[tuple[int, float, float]]  # picture number, place of the left and the right eye
    looks: list[list[Look]]  # one list per picture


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


def are_pair(eyes: Sequence[tuple[float, float, float]]) -> bool:
    """Two eyes of one face? Each one: x, y, iris width (px)."""
    if len(eyes) != 2:
        return False
    (xa, ya, a), (xb, yb, b) = eyes
    width = (a + b) / 2
    return (
        min(a, b) >= PAIR_SIZE * max(a, b)
        and PAIR_APART[0] <= abs(xb - xa) / width <= PAIR_APART[1]
        and abs(yb - ya) <= PAIR_HEIGHT * width
    )


def read(job: tuple[Path, Path, int]) -> Seen:
    """All good eyes of one recording, and where the two eyes are."""
    path, key_file, every = job
    cv2.setNumThreads(1)
    detector, quality, segmenter = PupilDetector(), IrisQuality(), IrisSegmenter()
    seen: Counter[str] = Counter()
    pairs: list[tuple[int, float, float]] = []
    pictures: list[list[Look]] = []
    with FileReplaySource(path, key=DataKey.load(key_file)) as source:
        for n, frame in enumerate(source):
            if n % every:
                continue
            seen["pictures"] += 1
            looks, places = [], []
            for pupil in eyes_in(frame.pixels, detector):
                seen["dark_spots"] += 1
                result = quality.assess(frame.pixels, pupil)
                if not NO_EYE & set(result.reasons) and result.iris_px:  # an eye, sharp or not
                    seen["eyes"] += 1
                    places.append((pupil.cx, pupil.cy, result.iris_px))
                if not result.passed:
                    continue
                seen["good_quality"] += 1
                iris = segmenter.segment(frame.pixels, circle_of(pupil))
                if iris is not None:
                    code = encode(normalize(frame.pixels, iris))
                    looks.append(Look(n, pupil.cx, code))
            seen["codes"] += len(looks)
            if are_pair(places):
                pairs.append((n, places[0][0], places[1][0]))
            pictures.append(looks)
    seen["both_eyes"] = len(pairs)
    return Seen(dict(seen), pairs if len(pairs) >= MIN_PAIRS else [], pictures)


def by_place(seen: Seen) -> tuple[dict[str | None, list[Look]], int]:
    """Which eye is it? Like the nearest picture with both eyes, if it is close to one of their
    places and far from the other; else it is left out (the second value counts them). Without
    any picture of both eyes: None, nobody knows."""
    if not seen.pairs:
        return {None: [p[0] for p in seen.looks if len(p) == 1]}, sum(
            len(p) == 2 for p in seen.looks
        )
    out: dict[str | None, list[Look]] = {eye: [] for eye in EYES}
    skipped = 0
    for look in (look for picture in seen.looks for look in picture):
        _, left, right = min(seen.pairs, key=lambda p: abs(p[0] - look.n))
        near = sorted((abs(look.x - x), eye) for x, eye in ((left, LEFT), (right, RIGHT)))
        if near[0][0] <= SIDE_PX < near[1][0]:
            out[near[0][1]].append(look)
        else:
            skipped += 1
    return out, skipped


def takes_of(looks: Sequence[Look]) -> Iterator[IrisCode | str]:
    """Up to ``SLOTS`` good pictures in a row → their most typical code, or the reason why there is
    none. One or two pictures left over after a full group are no try of their own."""
    if not looks:
        yield "no_good_picture"
    for start in range(0, len(looks), SLOTS):
        group = looks[start : start + SLOTS]
        if len(group) < MIN_SHOTS:
            if not start:
                yield "too_few_pictures"
            return
        best = most_typical([(look.code, None) for look in group])  # type: ignore[misc]
        yield "pictures_disagree" if best is None else best[0]


def matrix(codes: Sequence[IrisCode]) -> np.ndarray:
    d = np.zeros((len(codes), len(codes)))
    for i, a in enumerate(codes):
        for j in range(i):
            found = hamming(a, codes[j])
            d[i, j] = d[j, i] = float("nan") if found is None else found.hd_norm
    return d


def report(
    seen: Sequence[Seen], limit: float
) -> tuple[dict[str, object], list[Take], list[IrisCode]]:
    takes: list[Take] = []
    codes: list[IrisCode] = []
    recordings, place_unknown = [], 0
    no_take: dict[str, Counter[str]] = {}
    for number, recording in enumerate(seen, 1):
        recordings.append({"recording": number, **recording.counts})
        groups, skipped = by_place(recording)
        place_unknown += skipped
        for eye, looks in groups.items():
            for code in takes_of(looks):
                if isinstance(code, str):
                    no_take.setdefault(eye or NOT_NOTED, Counter())[code] += 1
                else:
                    takes.append(Take(number, eye))
                    codes.append(code)
    d = matrix(codes)
    ways = [evaluate(takes, d, limit=limit, margin=MARGIN, stored=k) for k in (1, 2, 3)]
    out: dict[str, object] = {
        "task": "S15-T3, S15-T4",
        "evidence": "replay",
        "limit": limit,
        "margin": MARGIN,
        "recordings": recordings,
        "place_unknown": place_unknown,
        "takes": dict(Counter(t.eye or NOT_NOTED for t in takes)),
        "no_take": {eye: dict(reasons) for eye, reasons in no_take.items()},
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
        out.setdefault(take.eye or NOT_NOTED, Counter())[answer] += 1
    return {eye: dict(counts) for eye, counts in out.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path)
    parser.add_argument("--subject", required=True, help="the code, never a name")
    parser.add_argument("--recordings", nargs="+", required=True, metavar="NAME")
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
        names = _find(folder.root, args.recordings)
        jobs = [(path, config.data_key_path, args.every) for path in names]
        if args.jobs == 1:
            results = [read(job) for job in jobs]
        else:
            with Pool(args.jobs) as pool:
                results = pool.map(read, jobs, chunksize=1)
        out, takes, codes = report(results, limit.threshold)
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
