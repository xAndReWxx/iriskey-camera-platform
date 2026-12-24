"""Unit tests for camera profiles (P1-T2). Evidence type: synthetic.

Also the baseline security check S7: hostile or malformed config is rejected cleanly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from iriskey.camera.profiles import (
    DEFAULT_PROFILES_DIR,
    CameraProfile,
    ProfileError,
    load_profile,
)

VALID = """\
schema_version: 1
name: test-120
sensor_mode: {width: 1536, height: 864}
output: {width: 1536, height: 864}
fps: 120.0
buffer_count: 6
controls:
  exposure_time_us: 4000
  analogue_gain: 2.0
  lens_position: 8.0
"""


def _write(tmp_path: Path, text: str, name: str = "test-120") -> Path:
    (tmp_path / f"{name}.yaml").write_text(text, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    "name", ["eye-60", "eye-60-auto", "eye-120", "eye-red", "wide-56", "full-14"]
)
def test_shipped_profiles_load(name: str) -> None:
    profile = load_profile(name)
    assert isinstance(profile, CameraProfile)
    assert profile.name == name
    assert DEFAULT_PROFILES_DIR.joinpath(f"{name}.yaml").is_file()


def test_valid_profile_fields_and_libcamera_controls(tmp_path: Path) -> None:
    profile = load_profile("test-120", profiles_dir=_write(tmp_path, VALID))
    assert (profile.sensor_width, profile.sensor_height) == (1536, 864)
    assert (profile.width, profile.height) == (1536, 864)
    assert profile.fps == 120.0
    assert profile.buffer_count == 6
    controls = profile.libcamera_controls()
    assert controls["AeEnable"] is False
    assert controls["ExposureTime"] == 4000
    assert controls["AnalogueGain"] == 2.0
    assert controls["AfMode"] == 0  # manual focus
    assert controls["LensPosition"] == 8.0
    assert controls["FrameDurationLimits"] == (8333, 8333)


@pytest.mark.parametrize(
    "name",
    [
        "../test-120",
        "..\\test-120",
        "/etc/passwd",
        "C:\\x",
        "sub/test-120",
        "Test-120",
        "",
        "a" * 40,
    ],
)
def test_names_that_could_escape_the_directory_are_rejected(tmp_path: Path, name: str) -> None:
    # Gate extra Sprint 1: config path traversal rejected.
    _write(tmp_path, VALID)
    with pytest.raises(ProfileError, match="name"):
        load_profile(name, profiles_dir=tmp_path)


def test_red_pictures_have_fixed_colours(tmp_path: Path) -> None:
    assert "AwbEnable" not in load_profile("eye-60").libcamera_controls()
    red = load_profile("test-120", profiles_dir=_write(tmp_path, VALID + "  red_only: true\n"))
    controls = red.libcamera_controls()
    assert controls["AwbEnable"] is False and controls["ColourGains"] == (1.6, 1.0)
    assert red.red_only and not red.measure_light


def test_missing_profile_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="not found"):
        load_profile("absent", profiles_dir=tmp_path)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("!!python/object/apply:os.system ['echo pwned']\n", "YAML"),
        ("name: [unclosed\n", "YAML"),
        ("- just\n- a list\n", "mapping"),
        (VALID + "extra: 1\n", "unknown"),
        (VALID.replace("buffer_count: 6\n", ""), "missing"),
        (VALID.replace("name: test-120", "name: other"), "file name"),
        (VALID.replace("fps: 120.0", "fps: fast"), "fps"),
        (VALID.replace("fps: 120.0", "fps: true"), "fps"),
        (VALID.replace("fps: 120.0", "fps: 121.0"), "fps"),
        (VALID.replace("fps: 120.0", "fps: 0"), "fps"),
        (
            VALID.replace("{width: 1536, height: 864}\nout", "{width: 1000, height: 864}\nout"),
            "mode",
        ),
        (VALID.replace("output: {width: 1536", "output: {width: 2000"), "output"),
        (VALID.replace("output: {width: 1536", "output: {width: 1535"), "output"),
        (VALID.replace("buffer_count: 6", "buffer_count: 99"), "buffer_count"),
        (VALID.replace("exposure_time_us: 4000", "exposure_time_us: 9000"), "exposure"),
        (VALID.replace("exposure_time_us: 4000", "exposure_time_us: 0"), "exposure"),
        (VALID.replace("analogue_gain: 2.0", "analogue_gain: 0.5"), "gain"),
        (VALID.replace("analogue_gain: 2.0", "analogue_gain: 17.0"), "gain"),
        (VALID.replace("lens_position: 8.0", "lens_position: 33.0"), "lens"),
        (VALID.replace("lens_position: 8.0", "lens_position: -1"), "lens"),
        (VALID + "  red_only: 1\n", "red_only"),
        (VALID + "  measure_light: soon\n", "measure_light"),
        (VALID + "  measure_light: true\n  auto_exposure: true\n", "exclude"),
        (VALID + "controls2: {}\n", "unknown"),
        (VALID + "fps: 60.0\n", "duplicate"),
        (VALID.replace("schema_version: 1", "schema_version: 2"), "schema_version"),
        (VALID.replace("schema_version: 1\n", ""), "missing"),
        (
            VALID.replace("  lens_position: 8.0\n", "  lens_position: 8.0\n  Brightness: 1\n"),
            "unknown",
        ),
    ],
)
def test_malformed_or_hostile_profiles_are_rejected(
    tmp_path: Path, text: str, message: str
) -> None:
    with pytest.raises(ProfileError, match=message):
        load_profile("test-120", profiles_dir=_write(tmp_path, text))


def test_oversized_file_is_rejected(tmp_path: Path) -> None:
    big = VALID + "#" * 70_000 + "\n"
    with pytest.raises(ProfileError, match="large"):
        load_profile("test-120", profiles_dir=_write(tmp_path, big))


def test_symlink_out_of_the_directory_is_rejected(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = _write(outside, VALID)
    inside = tmp_path / "profiles"
    inside.mkdir()
    try:
        (inside / "test-120.yaml").symlink_to(target / "test-120.yaml")
    except OSError:
        pytest.skip("symlinks not permitted on this machine")
    with pytest.raises(ProfileError, match="symlink"):
        load_profile("test-120", profiles_dir=inside)


def test_eye_60_is_the_eye_120_mode_at_60_fps() -> None:
    """D18: eye tracking runs at 60 fps (0 drops at default clocks, ISSUE-033)."""
    eye60, eye120 = load_profile("eye-60"), load_profile("eye-120")
    assert eye60.fps == 60.0
    assert eye60.libcamera_controls()["FrameDurationLimits"] == (16666, 16666)
    same = ("sensor_width", "sensor_height", "width", "height", "buffer_count")
    same += ("exposure_time_us", "analogue_gain", "lens_position")
    assert all(getattr(eye60, k) == getattr(eye120, k) for k in same)


def test_auto_exposure_profile_leaves_exposure_and_gain_to_the_camera(tmp_path: Path) -> None:
    text = VALID.replace("controls:\n", "controls:\n  auto_exposure: true\n")
    profile = load_profile("test-120", profiles_dir=_write(tmp_path, text))
    assert profile.auto_exposure is True
    controls = profile.libcamera_controls()
    assert controls["AeEnable"] is True
    assert "ExposureTime" not in controls and "AnalogueGain" not in controls
    assert controls["AfMode"] == 0 and controls["LensPosition"] == 8.0
    assert controls["FrameDurationLimits"] == (8333, 8333)  # AE stays inside the frame


def test_auto_exposure_defaults_to_off(tmp_path: Path) -> None:
    assert load_profile("test-120", profiles_dir=_write(tmp_path, VALID)).auto_exposure is False


@pytest.mark.parametrize("value", ['"yes"', "1", "null", "[true]"])
def test_auto_exposure_must_be_a_bool(tmp_path: Path, value: str) -> None:
    text = VALID.replace("controls:\n", f"controls:\n  auto_exposure: {value}\n")
    with pytest.raises(ProfileError, match="auto_exposure"):
        load_profile("test-120", profiles_dir=_write(tmp_path, text))


def test_eye_60_auto_matches_the_users_live_view() -> None:
    """The user's good view: 1536x864 at 60 fps, auto exposure, lens 7.74 (Sprint 7)."""
    profile = load_profile("eye-60-auto")
    assert profile.auto_exposure is True
    assert (profile.width, profile.height, profile.fps) == (1536, 864, 60.0)
    assert profile.lens_position == 7.74
