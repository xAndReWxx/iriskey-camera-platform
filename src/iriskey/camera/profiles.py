"""Camera profiles: validated YAML descriptions of a sensor mode, output and controls.

Profiles are loaded **by name** from ``config/profiles/``, with a safe YAML loader that
also rejects duplicate keys, and a strict, versioned schema: unknown keys, wrong types and
out-of-range values are rejected with ProfileError (security check S7).

``profiles_dir`` exists for tests only: never fill it from config, the CLI or the network.
Where an installed (non-editable) service finds ``config/`` is decided in P1-T3.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_PROFILES_DIR = Path(__file__).resolve().parents[3] / "config" / "profiles"
MAX_FILE_BYTES = 64 * 1024
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")

# imx708 (Camera Module 3, incl. NoIR) sensor modes: (width, height) -> max fps,
# as listed by `rpicam-hello --list-cameras` on the project Pi (see AGENTS.md).
IMX708_MODES: dict[tuple[int, int], float] = {
    (1536, 864): 120.13,
    (2304, 1296): 56.03,
    (4608, 2592): 14.35,
}
GAIN_RANGE = (1.0, 16.0)
LENS_RANGE = (0.0, 32.0)
BUFFER_RANGE = (2, 8)

SCHEMA_VERSION = 1
_TOP_KEYS = {"schema_version", "name", "sensor_mode", "output", "fps", "buffer_count", "controls"}
_SIZE_KEYS = {"width", "height"}
_CONTROL_KEYS = {"exposure_time_us", "analogue_gain", "lens_position"}
_OPTIONAL_CONTROL_KEYS = {"auto_exposure", "red_only", "measure_light"}
RED_COLOUR_GAINS = (1.6, 1.0)  # (red, blue) of the P5-T5 recordings of 2026-12-25


class ProfileError(ValueError):
    """A profile is missing, malformed or out of range."""


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys (safe_load keeps the last one)."""


def _construct_mapping(loader: _StrictLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    keys = [loader.construct_object(key_node) for key_node, _ in node.value]
    for key in keys:
        if keys.count(key) > 1:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", node.start_mark
            )
    return loader.construct_mapping(node)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


@dataclass(frozen=True)
class CameraProfile:
    name: str
    sensor_width: int
    sensor_height: int
    width: int
    height: int
    fps: float
    buffer_count: int
    exposure_time_us: int
    analogue_gain: float
    lens_position: float
    auto_exposure: bool = False  # AE on: exposure/gain are only the values for AE off
    red_only: bool = False  # the grey picture is the red part of the light (A39)
    measure_light: bool = False  # exposure/gain are first values; ``app.meter`` sets them (A39)

    @property
    def frame_duration_us(self) -> int:
        return int(1_000_000 / self.fps)

    def libcamera_controls(self) -> dict[str, Any]:
        """Controls for Picamera2: manual focus and a fixed frame rate always; manual
        exposure and gain unless ``auto_exposure`` (then the camera picks them, within the
        frame period, and reports them in each frame's metadata)."""
        controls: dict[str, Any] = {"AeEnable": self.auto_exposure}
        if not self.auto_exposure:
            controls["ExposureTime"] = self.exposure_time_us
            controls["AnalogueGain"] = self.analogue_gain
        controls["AfMode"] = 0  # libcamera AfModeEnum.Manual
        controls["LensPosition"] = self.lens_position
        controls["FrameDurationLimits"] = (self.frame_duration_us, self.frame_duration_us)
        if self.red_only:  # fixed colours: an automatic white balance would change the picture
            controls["AwbEnable"] = False
            controls["ColourGains"] = RED_COLOUR_GAINS
        return controls


# --- validation helpers ------------------------------------------------------------


def _mapping(
    value: object, where: str, keys: set[str], optional: frozenset[str] | set[str] = frozenset()
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProfileError(f"{where} must be a mapping")
    unknown = set(value) - keys - set(optional)
    if unknown:
        raise ProfileError(f"{where}: unknown key(s) {sorted(map(str, unknown))}")
    missing = keys - set(value)
    if missing:
        raise ProfileError(f"{where}: missing key(s) {sorted(missing)}")
    return value


def _int(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProfileError(f"{where} must be an integer, got {value!r}")
    return value


def _number(value: object, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ProfileError(f"{where} must be a number, got {value!r}")
    return float(value)


def _in_range(value: float, low: float, high: float, where: str) -> None:
    if not low <= value <= high:
        raise ProfileError(f"{where} must be in [{low}, {high}], got {value}")


def _parse(data: object, expected_name: str) -> CameraProfile:
    top = _mapping(data, "profile", _TOP_KEYS)
    if top["schema_version"] != SCHEMA_VERSION or isinstance(top["schema_version"], bool):
        raise ProfileError(f"schema_version must be {SCHEMA_VERSION}")
    if top["name"] != expected_name:
        raise ProfileError(f"name {top['name']!r} does not match the file name")
    sensor = _mapping(top["sensor_mode"], "sensor_mode", _SIZE_KEYS)
    output = _mapping(top["output"], "output", _SIZE_KEYS)
    controls = _mapping(top["controls"], "controls", _CONTROL_KEYS, _OPTIONAL_CONTROL_KEYS)
    flags = {key: controls.get(key, False) for key in sorted(_OPTIONAL_CONTROL_KEYS)}
    for key, value in flags.items():
        if not isinstance(value, bool):
            raise ProfileError(f"controls.{key} must be true or false, got {value!r}")
    if flags["auto_exposure"] and flags["measure_light"]:
        raise ProfileError("controls: auto_exposure and measure_light exclude each other")

    mode = (
        _int(sensor["width"], "sensor_mode.width"),
        _int(sensor["height"], "sensor_mode.height"),
    )
    if mode not in IMX708_MODES:
        raise ProfileError(f"sensor mode {mode} is not an imx708 mode {sorted(IMX708_MODES)}")
    width, height = _int(output["width"], "output.width"), _int(output["height"], "output.height")
    if not (0 < width <= mode[0] and 0 < height <= mode[1]) or width % 2 or height % 2:
        raise ProfileError(f"output {width}x{height} must be even and fit the sensor mode {mode}")

    fps = _number(top["fps"], "fps")
    if not 0 < fps <= IMX708_MODES[mode]:
        raise ProfileError(f"fps must be in (0, {IMX708_MODES[mode]}] for mode {mode}, got {fps}")
    buffers = _int(top["buffer_count"], "buffer_count")
    _in_range(buffers, *BUFFER_RANGE, "buffer_count")

    exposure = _int(controls["exposure_time_us"], "controls.exposure_time_us")
    period_us = int(1_000_000 / fps)
    if not 0 < exposure <= period_us:
        raise ProfileError(f"exposure_time_us must be in (0, {period_us}] at {fps} fps")
    gain = _number(controls["analogue_gain"], "controls.analogue_gain")
    _in_range(gain, *GAIN_RANGE, "controls.analogue_gain")
    lens = _number(controls["lens_position"], "controls.lens_position")
    _in_range(lens, *LENS_RANGE, "controls.lens_position")

    return CameraProfile(
        name=expected_name,
        sensor_width=mode[0],
        sensor_height=mode[1],
        width=width,
        height=height,
        fps=fps,
        buffer_count=buffers,
        exposure_time_us=exposure,
        analogue_gain=gain,
        lens_position=lens,
        **flags,
    )


def load_profile(name: str, profiles_dir: Path = DEFAULT_PROFILES_DIR) -> CameraProfile:
    """Load and validate ``<profiles_dir>/<name>.yaml``.

    ``name`` must be lower-case letters, digits and dashes (max 32 chars), so it can
    never form a path. The resolved file must stay inside ``profiles_dir``.
    """
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ProfileError(f"invalid profile name {name!r} (use a-z, 0-9 and '-')")
    root = profiles_dir.resolve()
    path = profiles_dir / f"{name}.yaml"
    if not path.is_file():
        raise ProfileError(f"profile {name!r} not found in {profiles_dir.name}/")
    if path.is_symlink() or path.resolve().parent != root:
        raise ProfileError(f"profile {name!r}: symlinks and files outside the directory refused")
    # Open once, then check that the opened file is still the plain file at that path
    # (lstat: a symlink swapped in after the check above does not match) and read
    # with a hard size cap.
    with path.open("rb") as handle:
        if not os.path.samestat(os.fstat(handle.fileno()), os.lstat(path)):
            raise ProfileError(f"profile {name!r}: symlink or file changed while opening")
        raw = handle.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ProfileError(f"profile {name!r} is too large (> {MAX_FILE_BYTES} bytes)")
    try:
        loader = _StrictLoader(raw.decode("utf-8"))
        try:
            data = loader.get_single_data()
        finally:
            loader.dispose()
    except yaml.YAMLError as exc:
        reason = getattr(exc, "problem", None) or type(exc).__name__
        raise ProfileError(f"profile {name!r}: invalid YAML ({reason})") from exc
    except UnicodeDecodeError as exc:
        raise ProfileError(f"profile {name!r}: not UTF-8 text") from exc
    return _parse(data, name)
