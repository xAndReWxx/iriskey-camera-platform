"""The numbers ``iriskey verify`` decides with, read from files (Sprint 14, A36).

Three YAML files in ``verify.files_dir`` (default ``config/verify``):

- ``threshold.yaml``: the match limit from an evaluation with enough people
  (``ThresholdSpec``: refuses a limit its own numbers do not support);
- ``threshold-demo.yaml``: a limit nobody has tested enough (``DemoThreshold``), used
  only with ``--demo``. The two files are never mixed;
- ``liveness.yaml``: the light-reflex ranges from our own recordings (``Calibration``).

**A missing file is a normal state:** the loader returns None and the attempt ends with
``no_decision``. A file that exists but is wrong (unknown or missing key, bad number,
made for another iris code or matcher) raises ``ConfigError``: it must be repaired, not
skipped. The files hold no biometric data and no secret, so they are kept in git, where
every change can be reviewed.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from iriskey.app.biometrics import AnyThreshold, DemoThreshold, ThresholdSpec
from iriskey.app.config import ConfigError
from iriskey.vision.iris import MATCHER_VERSION
from iriskey.vision.iris.encode import CODE_FORMAT
from iriskey.vision.liveness import Calibration

THRESHOLD_FILE = "threshold.yaml"
DEMO_FILE = "threshold-demo.yaml"
LIVENESS_FILE = "liveness.yaml"
MAX_BYTES = 16 * 1024

_SPEC_KEYS = {
    "threshold": float,
    "code_format": str,
    "matcher": str,
    "target_fmr": float,
    "subjects": int,
    "genuine": int,
    "impostor": int,
    "report": str,
}
_DEMO_KEYS = {"threshold": float, "code_format": str, "matcher": str, "source": str}
_LIVENESS_KEYS = {
    "ca_bpd_min": float,
    "lat_min_s": float,
    "lat_max_s": float,
    "cv_min_mm_s": float,
    "subjects": int,
    "attempts": int,
    "source": str,
    "onset_offset_ns": int,
    "scale_source": str,
}


def load_threshold(folder: Path, *, demo: bool) -> AnyThreshold | None:
    """The match limit, or None if its file does not exist."""
    name, schema, keys, make = (
        (DEMO_FILE, "iriskey.threshold-demo/v1", _DEMO_KEYS, DemoThreshold)
        if demo
        else (THRESHOLD_FILE, "iriskey.threshold/v1", _SPEC_KEYS, ThresholdSpec)
    )
    data = _read(folder / name, schema, keys)
    if data is None:
        return None
    spec: AnyThreshold = _build(name, make, data)
    if (spec.code_format, spec.matcher) != (CODE_FORMAT, MATCHER_VERSION):
        raise ConfigError(
            f"{name} was made for {spec.code_format} / {spec.matcher}, but this version uses "
            f"{CODE_FORMAT} / {MATCHER_VERSION}: the evaluation must be run again"
        )
    return spec


def load_liveness(folder: Path) -> Calibration | None:
    """The light-reflex ranges, or None if the file does not exist."""
    data = _read(folder / LIVENESS_FILE, "iriskey.liveness/v1", _LIVENESS_KEYS)
    return None if data is None else _build(LIVENESS_FILE, Calibration, data)


def _build(name: str, make: Any, data: dict[str, Any]) -> Any:
    try:
        return make(**data)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name}: {exc}") from None


def _read(path: Path, schema: str, keys: Mapping[str, type]) -> dict[str, Any] | None:
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError(f"{path.name} cannot be read: {type(exc).__name__}") from None
    if len(raw) > MAX_BYTES:
        raise ConfigError(f"{path.name} is too large")
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path.name} is not valid YAML: {type(exc).__name__}") from None
    if not isinstance(data, Mapping) or data.get("schema") != schema:
        raise ConfigError(f"{path.name} must start with 'schema: {schema}'")
    found = {str(k) for k in data} - {"schema"}
    if found != set(keys):
        missing, unknown = sorted(set(keys) - found), sorted(found - set(keys))
        raise ConfigError(f"{path.name}: missing keys {missing}, unknown keys {unknown}")
    return {key: _value(path.name, key, data[key], kind) for key, kind in keys.items()}


def _value(name: str, key: str, value: object, kind: type) -> Any:
    ok = isinstance(value, int | float) if kind is float else isinstance(value, kind)
    if not ok or isinstance(value, bool):
        raise ConfigError(f"{name}: {key} must be a {kind.__name__}")
    return float(value) if kind is float else value  # type: ignore[arg-type]
