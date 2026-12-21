"""Iris recognition core (Sprint 9, P7): segment → normalise → encode → match.

Plain classes and functions, not a ``VisionModule`` yet: the verify flow (Sprint 12)
runs them after quality and liveness. Iris codes are **biometric templates**: never in
events or logs, stored only through the encrypted template store (Sprint 10).

Evidence so far: synthetic irises only (``tests/fixtures/synth_eye.py`` with
``iris_pattern``). Real accuracy needs NIR images (Sprint 8 IR gate) and annotations.
"""

from iriskey.vision.iris.encode import BITS, IrisCode, encode
from iriskey.vision.iris.match import MATCHER_VERSION, MatchResult, PackedCode, Probe, hamming
from iriskey.vision.iris.normalize import NormalizedIris, normalize
from iriskey.vision.iris.segment import (
    Circle,
    IrisSegmentation,
    IrisSegmenter,
    SegmentationError,
)

__all__ = [
    "BITS",
    "Circle",
    "IrisCode",
    "IrisSegmentation",
    "IrisSegmenter",
    "MATCHER_VERSION",
    "MatchResult",
    "PackedCode",
    "Probe",
    "NormalizedIris",
    "SegmentationError",
    "encode",
    "hamming",
    "normalize",
]
