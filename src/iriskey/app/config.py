"""Application config (P1-T8): ``config/iriskey.yaml``, read with ``yaml.safe_load`` only.

Untrusted input (gate S7): unknown keys and wrong types are refused, and ``data_dir``
must not contain ``..`` (gate: path traversal in config is rejected). The data root
itself is checked again when it is opened (``DataDir``: exists, 0700, not a symlink).
The preview stream is off unless ``preview.enabled: true`` (P1 gate).

Example (all keys optional)::

    profile: eye-60
    still_profile: full-14
    data_dir: ~/iriskey-data
    keys_dir: ~/.config/iriskey
    reserve_mb: 1024
    stall_timeout_s: 2.0
    video: {enabled: false, bitrate: 8000000, frame_skip: 2, max_minutes: 30}
    preview: {enabled: false, host: 127.0.0.1, port: 8090}
    modules: {frame_stats: {enabled: false, settings: {every_n: 60}}}
    ir: {enabled: false}   # Sprint 8: see iriskey.safety.ir (never on by config alone)
    verify: {files_dir: config/verify, max_tries: 5, window_minutes: 10}  # Sprint 14
    stimulus: {wiring_confirmed: false, flash_ms: 200}

``keys_dir`` (S7-T1) holds ``data.key`` (seals every recording) and ``preview.token``
(S7-T2); create them with ``python -m iriskey init-keys``. It must be outside the data
directory and outside the repository (checked when the app starts).

``modules`` (P4-T1): keys must be names in ``iriskey.modules.AVAILABLE`` (never import
paths); ``settings`` are checked against the module's declared ``SETTINGS``.

``verify`` (Sprint 14, A36): where the match limit and the liveness ranges are read from (a
relative folder is inside the checkout) and how many tries are allowed in a time window.
``stimulus.wiring_confirmed``: the flash LED (BCM 27) is never switched on while this is
false. Set it only after a person has checked the wiring.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import yaml

from iriskey.camera.capabilities import EncoderSettings
from iriskey.core.module import ModuleError, Scalar, check_settings
from iriskey.modules import load_module_class
from iriskey.safety.ir import IrConfig, IrSafetyError
from iriskey.sinks.preview_stream import PreviewSettings

DEFAULT_CONFIG = Path(__file__).resolve().parents[3] / "config" / "iriskey.yaml"
CHECKOUT = DEFAULT_CONFIG.parents[1]  # the repository (keys must never be inside it)
DEFAULT_KEYS_DIR = "~/.config/iriskey"
DATA_KEY_FILE = "data.key"
PREVIEW_TOKEN_FILE = "preview.token"  # noqa: S105 - a file name, not a secret
EVENTS_KEY_FILE = "events.key"  # Sprint 12: HMAC key for signed events (A29)
EYE_KEY_FILE = "eye.key"  # Sprint 18: hides which eye it was (A41); only for the door program
MAX_CONFIG_BYTES = 64 * 1024


class ConfigError(ValueError):
    """The config file is missing, unreadable or invalid."""


@dataclass(frozen=True)
class VideoConfig:
    enabled: bool = False
    encoder: EncoderSettings = field(default_factory=EncoderSettings)
    max_minutes: float = 30.0


@dataclass(frozen=True)
class ModuleConfig:
    name: str
    enabled: bool = False
    settings: Mapping[str, Scalar] = field(default_factory=dict)


@dataclass(frozen=True)
class VerifyConfig:
    files_dir: str = "config/verify"
    max_tries: int = 5
    window_minutes: float = 10.0
    look_hold_s: float = 2.0  # how long the eye must look to one side after the match (A41)

    @property
    def files_path(self) -> Path:
        return CHECKOUT / Path(self.files_dir).expanduser()  # an absolute one stays


@dataclass(frozen=True)
class StimulusConfig:
    wiring_confirmed: bool = False
    flash_ms: int = 200


@dataclass(frozen=True)
class AppConfig:
    profile: str = "eye-60"  # D18
    still_profile: str | None = "full-14"
    data_dir: str = "~/iriskey-data"
    keys_dir: str = DEFAULT_KEYS_DIR
    reserve_mb: int = 1024
    stall_timeout_s: float = 2.0
    video: VideoConfig = field(default_factory=VideoConfig)
    preview: PreviewSettings = field(default_factory=PreviewSettings)
    modules: tuple[ModuleConfig, ...] = ()
    ir: IrConfig = field(default_factory=IrConfig)
    verify: VerifyConfig = field(default_factory=VerifyConfig)
    stimulus: StimulusConfig = field(default_factory=StimulusConfig)

    @property
    def enabled_modules(self) -> tuple[ModuleConfig, ...]:
        return tuple(m for m in self.modules if m.enabled)

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).expanduser()

    @property
    def keys_path(self) -> Path:
        return Path(self.keys_dir).expanduser()

    @property
    def data_key_path(self) -> Path:
        return self.keys_path / DATA_KEY_FILE

    @property
    def preview_token_path(self) -> Path:
        return self.keys_path / PREVIEW_TOKEN_FILE

    @property
    def events_key_path(self) -> Path:
        return self.keys_path / EVENTS_KEY_FILE

    @property
    def eye_key_path(self) -> Path:
        return self.keys_path / EYE_KEY_FILE

    def check_keys_dir(self) -> None:
        """S7: the keys must live outside the data dir (not containing it either) and
        outside any repository (this checkout, or any folder with a ``.git``). Every
        command that creates or reads a key calls this first."""
        keys = self.keys_path.resolve()
        data = self.data_path.resolve()
        if keys == data or data in keys.parents or keys in data.parents:
            raise ConfigError("keys_dir must be outside the data directory (and not contain it)")
        if keys == CHECKOUT or CHECKOUT in keys.parents:
            raise ConfigError("keys_dir must be outside the repository")
        if any((folder / ".git").exists() for folder in (keys, *keys.parents)):
            raise ConfigError("keys_dir must be outside the repository (a .git folder is above it)")


def _check_keys(where: str, data: Mapping[str, Any], known: set[str]) -> None:
    unknown = set(map(str, data)) - known
    if unknown:
        raise ConfigError(f"unknown keys in {where}: {sorted(unknown)}")


def _number(where: str, value: object, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise ConfigError(f"{where} must be a number in {low}..{high}, got {value!r}")
    return float(value)


def _int(where: str, value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{where} must be an int in {low}..{high}, got {value!r}")
    return value


def _name(where: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where} must be a profile name")
    return value  # load_profile() checks the exact pattern


def check_data_dir(value: object, name: str = "data_dir") -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ConfigError(f"{name} must be a non-empty path string")
    if any(not ch.isprintable() for ch in value):
        raise ConfigError(f"{name} must be printable")
    for parts in (PurePosixPath(value).parts, PureWindowsPath(value).parts):
        if ".." in parts:
            raise ConfigError(f"{name} must not contain '..' (path traversal)")
    return value


def parse_config(data: object) -> AppConfig:
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        raise ConfigError("the config must be a mapping")
    _check_keys(
        "config",
        data,
        {
            "profile",
            "still_profile",
            "data_dir",
            "keys_dir",
            "reserve_mb",
            "stall_timeout_s",
            "video",
            "preview",
            "modules",
            "ir",
            "verify",
            "stimulus",
        },
    )
    kwargs: dict[str, Any] = {}
    if "profile" in data:
        kwargs["profile"] = _name("profile", data["profile"])
    if "still_profile" in data:
        value = data["still_profile"]
        kwargs["still_profile"] = None if value is None else _name("still_profile", value)
    if "data_dir" in data:
        kwargs["data_dir"] = check_data_dir(data["data_dir"])
    if "keys_dir" in data:
        kwargs["keys_dir"] = check_data_dir(data["keys_dir"], "keys_dir")
    if "reserve_mb" in data:
        kwargs["reserve_mb"] = _int("reserve_mb", data["reserve_mb"], 0, 1024 * 1024)
    if "stall_timeout_s" in data:
        kwargs["stall_timeout_s"] = _number("stall_timeout_s", data["stall_timeout_s"], 0.5, 60)
    if "video" in data:
        kwargs["video"] = _video(data["video"])
    if "preview" in data:
        try:
            kwargs["preview"] = PreviewSettings.from_mapping(data["preview"])
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
    if "modules" in data:
        kwargs["modules"] = _modules(data["modules"])
    if "ir" in data:
        try:
            kwargs["ir"] = IrConfig.from_mapping(data["ir"])
        except IrSafetyError as exc:
            raise ConfigError(str(exc)) from None
    if "verify" in data:
        kwargs["verify"] = _verify(data["verify"])
    if "stimulus" in data:
        kwargs["stimulus"] = _stimulus(data["stimulus"])
    return AppConfig(**kwargs)


def _verify(data: object) -> VerifyConfig:
    if not isinstance(data, Mapping):
        raise ConfigError("verify must be a mapping")
    _check_keys("verify", data, {"files_dir", "max_tries", "window_minutes", "look_hold_s"})
    default = VerifyConfig()
    return VerifyConfig(
        files_dir=check_data_dir(data.get("files_dir", default.files_dir), "verify.files_dir"),
        max_tries=_int("verify.max_tries", data.get("max_tries", default.max_tries), 1, 20),
        window_minutes=_number(
            "verify.window_minutes", data.get("window_minutes", default.window_minutes), 1, 1440
        ),
        look_hold_s=_number(
            "verify.look_hold_s", data.get("look_hold_s", default.look_hold_s), 1.6, 2.6
        ),
    )


def _stimulus(data: object) -> StimulusConfig:
    if not isinstance(data, Mapping):
        raise ConfigError("stimulus must be a mapping")
    _check_keys("stimulus", data, {"wiring_confirmed", "flash_ms"})
    confirmed = data.get("wiring_confirmed", False)
    if not isinstance(confirmed, bool):
        raise ConfigError("stimulus.wiring_confirmed must be true or false")
    # The controller has its own fixed limits; this is only the usual length.
    flash_ms = _int("stimulus.flash_ms", data.get("flash_ms", 200), 20, 1000)
    return StimulusConfig(wiring_confirmed=confirmed, flash_ms=flash_ms)


def _modules(data: object) -> tuple[ModuleConfig, ...]:
    if data is None:
        return ()
    if not isinstance(data, Mapping):
        raise ConfigError("modules must be a mapping of module names")
    out = []
    for name, entry in data.items():
        try:
            cls = load_module_class(name)  # allow-list: names only, never import paths
        except ModuleError as exc:
            raise ConfigError(str(exc)) from None
        if not isinstance(entry, Mapping):
            raise ConfigError(f"modules.{name} must be a mapping")
        _check_keys(f"modules.{name}", entry, {"enabled", "settings"})
        enabled = entry.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ConfigError(f"modules.{name}.enabled must be true or false")
        try:
            settings = check_settings(cls.SETTINGS, entry.get("settings") or {})
        except ModuleError as exc:
            raise ConfigError(f"modules.{name}: {exc}") from None
        out.append(ModuleConfig(name=name, enabled=enabled, settings=settings))
    return tuple(out)


def _video(data: object) -> VideoConfig:
    if not isinstance(data, Mapping):
        raise ConfigError("video must be a mapping")
    _check_keys("video", data, {"enabled", "bitrate", "frame_skip", "max_minutes"})
    enabled = data.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError("video.enabled must be true or false")
    default = EncoderSettings()
    try:
        encoder = EncoderSettings(
            bitrate=data.get("bitrate", default.bitrate),
            frame_skip=data.get("frame_skip", default.frame_skip),
        )
    except ValueError as exc:
        raise ConfigError(f"video: {exc}") from None
    minutes = _number("video.max_minutes", data.get("max_minutes", 30.0), 0.1, 24 * 60)
    return VideoConfig(enabled=enabled, encoder=encoder, max_minutes=minutes)


def load_config(path: Path | None = None) -> AppConfig:
    """Read the config file; a missing default file means all defaults."""
    target = Path(path) if path is not None else DEFAULT_CONFIG
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        if path is None:
            return AppConfig()
        raise ConfigError(f"config file {target.name!r} not found") from None
    except OSError as exc:
        raise ConfigError(
            f"config file {target.name!r} cannot be read: {type(exc).__name__}"
        ) from None
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError("config file is too large")
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"config file is not valid YAML: {type(exc).__name__}") from None
    return parse_config(data)
