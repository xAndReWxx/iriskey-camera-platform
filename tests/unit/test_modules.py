"""P4-T1: VisionModule, manifest, registry (allow-list), module config.

Evidence: synthetic.
"""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np
import pytest

from iriskey.app.config import ConfigError, parse_config
from iriskey.core.frame import Frame
from iriskey.core.module import (
    ModuleError,
    ModuleEvent,
    ModuleManifest,
    Setting,
    VisionModule,
)
from iriskey.modules import AVAILABLE, load_module_class


def _frame(i: int = 0, value: int = 100) -> Frame:
    return Frame(i, 1_000_000 * (i + 1), np.full((8, 8), value, np.uint8), {})


class Echo(VisionModule):
    manifest = ModuleManifest(
        name="echo", version="1.0", emits={"echo_count": frozenset({"frames"})}
    )
    SETTINGS = {"every_n": Setting(2, 1, 100), "label": Setting("x")}

    def process(self, frame: Frame) -> Iterable[ModuleEvent]:
        if frame.index % self.settings["every_n"] == 0:
            yield ModuleEvent("echo_count", {"frames": frame.index})


# --- manifest -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "Bad-Name"},
        {"name": "x" * 40},
        {"version": "1.0; rm"},
        {"policy": "lifo"},
        {"queue": 0},
        {"budget_ms": 0},
        {"budget_ms": float("nan")},
        {"emits": frozenset({"x"})},  # a set: fields must be declared
        {"emits": {"Not An Event": frozenset()}},
        {"emits": {"ok_event": frozenset({"Bad Field"})}},
        {"emits": {"ok_event": frozenset({"module"})}},  # added by the runner
    ],
)
def test_bad_manifests_are_refused(kwargs: dict) -> None:
    base = {"name": "ok", "version": "1.0", "emits": {}}
    with pytest.raises(ModuleError):
        ModuleManifest(**{**base, **kwargs})


def test_manifest_defaults_follow_d20() -> None:
    m = ModuleManifest(name="ok", version="1.0", emits={})
    assert m.policy == "latest" and m.queue == 1
    assert m.budget_ms == 8.0  # D20: processing p95 < 8 ms


# --- settings -----------------------------------------------------------------------


def test_settings_get_defaults_and_are_checked() -> None:
    assert Echo({}).settings == {"every_n": 2, "label": "x"}
    assert Echo({"every_n": 5}).settings["every_n"] == 5
    for bad in ({"every_n": 0}, {"every_n": "5"}, {"every_n": True}, {"other": 1}):
        with pytest.raises(ModuleError):
            Echo(bad)


def test_a_module_yields_events() -> None:
    m = Echo({"every_n": 2})
    events = [e for i in range(4) for e in m.process(_frame(i))]
    assert [e.payload["frames"] for e in events] == [0, 2]


# --- registry: names only, from the package's allow-list ----------------------------


def test_the_registry_knows_the_built_in_modules() -> None:
    assert "frame_stats" in AVAILABLE
    cls = load_module_class("frame_stats")
    assert issubclass(cls, VisionModule)
    assert cls.manifest.name == "frame_stats"


@pytest.mark.parametrize(
    "name",
    [
        "os",
        "iriskey.camera.capture",
        "iriskey.modules.frame_stats",
        "frame_stats:FrameStats",
        "../frame_stats",
        "__import__('os')",
        "",
        None,
        123,
    ],
)
def test_import_paths_and_unknown_names_are_refused(name: object) -> None:
    with pytest.raises(ModuleError):
        load_module_class(name)  # type: ignore[arg-type]


def test_every_registered_module_matches_its_name() -> None:
    for name, cls in AVAILABLE.items():
        assert cls.manifest.name == name


# --- config: enable / disable -------------------------------------------------------


def test_modules_are_off_by_default() -> None:
    assert parse_config({}).modules == ()


def test_a_module_is_enabled_and_disabled_through_config() -> None:
    on = parse_config({"modules": {"frame_stats": {"enabled": True, "settings": {"every_n": 30}}}})
    assert [(m.name, m.enabled, dict(m.settings)) for m in on.modules] == [
        ("frame_stats", True, {"every_n": 30})
    ]
    off = parse_config({"modules": {"frame_stats": {"enabled": False}}})
    assert off.modules[0].enabled is False
    assert off.enabled_modules == ()
    assert [m.name for m in on.enabled_modules] == ["frame_stats"]


@pytest.mark.parametrize(
    "modules",
    [
        {"os.system": {"enabled": True}},
        {"iriskey.modules.frame_stats": {"enabled": True}},
        {"frame_stats": {"enabled": "yes"}},
        {"frame_stats": {"enabled": True, "path": "evil/x.py"}},
        {"frame_stats": {"enabled": True, "settings": {"every_n": -1}}},
        {"frame_stats": {"enabled": True, "settings": {"unknown": 1}}},
        {"frame_stats": {"enabled": True, "settings": {"every_n": [1]}}},
        ["frame_stats"],
    ],
)
def test_bad_module_config_is_refused(modules: object) -> None:
    with pytest.raises(ConfigError):
        parse_config({"modules": modules})
