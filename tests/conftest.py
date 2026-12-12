"""Shared pytest setup: tests marked `hw` run only on a Raspberry Pi."""

from pathlib import Path

import pytest

_MODEL_FILE = Path("/proc/device-tree/model")


def _is_raspberry_pi() -> bool:
    try:
        return _MODEL_FILE.read_text(encoding="utf-8").startswith("Raspberry Pi")
    except OSError:
        return False


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _is_raspberry_pi():
        return
    skip_hw = pytest.mark.skip(reason="hw test: needs the Raspberry Pi")
    for item in items:
        if "hw" in item.keywords:
            item.add_marker(skip_hw)
