"""Sprint 14: the match limit and the liveness ranges come from files; a missing file is
"no decision", a wrong one is an error. Evidence: synthetic."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytest.importorskip("cv2")

from iriskey.app.biometrics import DemoThreshold, ThresholdSpec  # noqa: E402
from iriskey.app.config import CHECKOUT, ConfigError, parse_config  # noqa: E402
from iriskey.app.verify_files import (  # noqa: E402
    DEMO_FILE,
    LIVENESS_FILE,
    THRESHOLD_FILE,
    load_liveness,
    load_threshold,
)
from iriskey.vision.iris import MATCHER_VERSION  # noqa: E402
from iriskey.vision.iris.encode import CODE_FORMAT  # noqa: E402

SPEC = {
    "schema": "iriskey.threshold/v1",
    "threshold": 0.3,
    "code_format": CODE_FORMAT,
    "matcher": MATCHER_VERSION,
    "target_fmr": 0.01,
    "subjects": 30,
    "genuine": 90,
    "impostor": 435,
    "report": "docs/reports/p7-t7.md",
}
DEMO = {
    "schema": "iriskey.threshold-demo/v1",
    "threshold": 0.32,
    "code_format": CODE_FORMAT,
    "matcher": MATCHER_VERSION,
    "source": "a test",
}
LIVENESS = {
    "schema": "iriskey.liveness/v1",
    "ca_bpd_min": 0.08,
    "lat_min_s": 0.1,
    "lat_max_s": 0.6,
    "cv_min_mm_s": 0.5,
    "subjects": 1,
    "attempts": 5,
    "source": "docs/reports/p8-t3.md",
    "onset_offset_ns": 0,
    "scale_source": "calculated",
}


def _write(folder: Path, name: str, data: object) -> Path:
    (folder / name).write_text(yaml.safe_dump(data), encoding="utf-8")
    return folder


def test_missing_files_give_nothing_and_no_error(tmp_path: Path) -> None:
    assert load_threshold(tmp_path, demo=False) is None
    assert load_threshold(tmp_path, demo=True) is None
    assert load_liveness(tmp_path) is None


def test_the_demo_limit_and_the_real_limit_are_never_mixed(tmp_path: Path) -> None:
    _write(tmp_path, DEMO_FILE, DEMO)
    assert load_threshold(tmp_path, demo=False) is None  # a demo file alone: no real limit
    assert isinstance(load_threshold(tmp_path, demo=True), DemoThreshold)
    _write(tmp_path, THRESHOLD_FILE, SPEC)
    assert isinstance(load_threshold(tmp_path, demo=False), ThresholdSpec)
    assert isinstance(load_threshold(tmp_path, demo=True), DemoThreshold)
    _write(tmp_path, THRESHOLD_FILE, DEMO)  # a demo limit under the other name
    with pytest.raises(ConfigError, match="schema"):
        load_threshold(tmp_path, demo=False)


@pytest.mark.parametrize(
    "change",
    [
        {"subjects": 5, "impostor": 10},  # too few people for this error rate
        {"threshold": "0.3"},
        {"threshold": True},
        {"threshold": float("nan")},
        {"threshold": 0.6},
        {"subjects": 30.0},
        {"code_format": "iris-old-v0"},
        {"matcher": "other"},
        {"report": "/etc/passwd"},
        {"extra": 1},
    ],
)
def test_a_wrong_limit_file_is_an_error(tmp_path: Path, change: dict[str, object]) -> None:
    _write(tmp_path, THRESHOLD_FILE, {**SPEC, **change})
    with pytest.raises(ConfigError, match=r"threshold\.yaml"):
        load_threshold(tmp_path, demo=False)


def test_liveness_ranges_are_read_and_checked(tmp_path: Path) -> None:
    loaded = load_liveness(_write(tmp_path, LIVENESS_FILE, LIVENESS))
    assert loaded is not None and loaded.lat_max_s == 0.6
    for change in ({"ca_bpd_min": 2.0}, {"source": "my notes"}, {"attempts": 0}, {"x": 1}):
        _write(tmp_path, LIVENESS_FILE, {**LIVENESS, **change})
        with pytest.raises(ConfigError, match=r"liveness\.yaml"):
            load_liveness(tmp_path)


@pytest.mark.parametrize(
    "raw", [b"\xff\xfe", b"a: [", b"- 1", b"!!python/object/apply:os.getcwd []", b"x" * 20_000]
)
def test_junk_is_refused(tmp_path: Path, raw: bytes) -> None:
    (tmp_path / LIVENESS_FILE).write_bytes(raw)
    with pytest.raises(ConfigError):
        load_liveness(tmp_path)


def test_the_files_in_the_repo_are_valid_and_hold_no_real_limit_yet() -> None:
    folder = parse_config({}).verify.files_path
    assert folder == CHECKOUT / "config" / "verify"
    demo = load_threshold(folder, demo=True)
    assert isinstance(demo, DemoThreshold)
    # Sprint 17 (about 30 people) and Sprint 15 make these. Until then: no decision.
    assert load_threshold(folder, demo=False) is None
    assert load_liveness(folder) is None


@pytest.mark.parametrize(
    "bad",
    [
        {"verify": {"files_dir": "../x"}},
        {"verify": {"max_tries": 0}},
        {"verify": {"max_tries": 1000}},
        {"verify": {"window_minutes": 0}},
        {"verify": {"skip_liveness": True}},
        {"verify": 1},
        {"stimulus": {"wiring_confirmed": "yes"}},
        {"stimulus": {"flash_ms": 5000}},
        {"stimulus": {"pin": 17}},
        {"stimulus": []},
    ],
)
def test_bad_settings_are_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ConfigError):
        parse_config(bad)


def test_the_flash_led_is_off_until_somebody_confirms_the_wiring() -> None:
    assert parse_config({}).stimulus.wiring_confirmed is False
    from iriskey.app.config import load_config

    assert load_config(None).stimulus.wiring_confirmed is False  # the file in the repo too
