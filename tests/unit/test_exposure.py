"""ICNIRP 2013 limits as code (S8-T6). Expected values were calculated by hand from the
equations in the paper (page and equation numbers in ``iriskey.safety.exposure``)."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import pytest

from iriskey.safety import exposure as ex

ROOT = Path(__file__).resolve().parents[2]


def test_cornea_limit_matches_equations_20_and_21():
    assert ex.cornea_limit(1.0) == pytest.approx(18_000)
    assert ex.cornea_limit(16.0) == pytest.approx(2250)  # 16^0.75 = 8
    assert ex.cornea_limit(999.9) == pytest.approx(101.2, abs=0.1)
    assert ex.cornea_limit(1000.0) == 100.0
    assert ex.cornea_limit(1e6) == 100.0


def test_retina_limit_matches_equation_8_and_the_corrected_equation_9():
    assert ex.retina_limit(1.0, 0.05) == pytest.approx(400_000)
    assert ex.retina_limit(16.0, 0.05) == pytest.approx(200_000)  # 16^0.25 = 2
    # The printed paper lost the factor in eq. 9; the errata say 6300 / alpha.
    assert ex.retina_limit(100.0, 0.05) == pytest.approx(126_000)
    assert ex.retina_limit(1e6, 0.05) == pytest.approx(126_000)


def test_source_angle_is_held_between_the_averaging_angle_and_alpha_max():
    assert ex.retina_limit(200, 0.001) == ex.retina_limit(200, 0.011)
    assert ex.retina_limit(200, 0.5) == ex.retina_limit(200, 0.1)


def test_weighting_at_850_nm():
    assert ex.r_weight(700) == 1.0
    assert ex.r_weight(850) == pytest.approx(0.5012, abs=1e-4)
    for wrong in (600, 1100, math.nan):
        with pytest.raises(ValueError):
            ex.r_weight(wrong)


def test_a_point_like_source_is_the_worst_case_for_the_retina():
    limits = [ex.retina_irradiance(200, angle) for angle in (0.011, 0.02, 0.05, 0.1)]
    assert limits == sorted(limits)
    assert ex.retina_irradiance(200) == limits[0]
    # by hand: 6300/0.011 * (pi/4 * 0.011^2) / 0.5012 = 108.6 W/m2
    assert limits[0] == pytest.approx(108.6, abs=0.2)


def test_the_target_passes_both_hazards_with_the_margin_for_any_time():
    for seconds in (0.25, 1, 5, 99, 100, 999, 1000, 30_000):
        assert ex.TARGET_IRRADIANCE <= ex.allowed_irradiance(seconds) + 1e-9
    assert ex.longest_time(ex.TARGET_IRRADIANCE) == math.inf


def test_longest_time_is_the_inverse_of_the_limit():
    for irradiance in (11.0, 15.0, 20.0, 30.0):
        seconds = ex.longest_time(irradiance)
        assert 0 < seconds < math.inf
        assert ex.allowed_irradiance(seconds * 0.999) >= irradiance
        assert ex.allowed_irradiance(seconds * 1.01) < irradiance
    assert ex.longest_time(12.0) > ex.longest_time(20.0)


def test_too_strong_light_has_no_allowed_time():
    assert ex.longest_time(1000.0) == 0.0


def test_a_meter_reading_becomes_irradiance():
    # 0.709 mW on a 9.5 mm opening is 10 W/m2
    assert ex.irradiance_from_meter(0.709, 9.5) == pytest.approx(10.0, abs=0.01)


@pytest.mark.parametrize("bad", [0, -1, math.nan, math.inf, True, "3"])
def test_bad_numbers_are_refused(bad):
    for call in (
        ex.cornea_limit,
        ex.allowed_irradiance,
        ex.longest_time,
        lambda v: ex.retina_limit(1, v),
        lambda v: ex.irradiance_from_meter(v, 9.5),
        lambda v: ex.irradiance_from_meter(1.0, v),
    ):
        with pytest.raises(ValueError):
            call(bad)


# --- scripts/ir_exposure.py -----------------------------------------------------------


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("ir_exposure", ROOT / "scripts/ir_exposure.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(script, capsys, *args):
    code = script.main(list(args))
    return code, json.loads(capsys.readouterr().out)


def test_script_picks_the_smallest_measured_distance_and_never_a_calculated_one(script, capsys):
    code, out = _run(
        script, capsys, "--opening-mm", "9.5",
        "--reading", "10=2.0", "--reading", "15=0.70", "--reading", "20=0.40",
    )  # fmt: skip
    assert code == 0
    assert out["smallest_distance_cm"] == 15
    assert [r["passes_always_on"] for r in out["readings"]] == [False, True, True]
    assert out["approved"] is False


def test_a_farther_failure_blocks_a_nearer_pass(script, capsys):
    """A lens can focus the light: weaker near, stronger far. Only distances from which
    every farther reading passes too may be used."""
    code, out = _run(
        script, capsys, "--opening-mm", "9.5",
        "--reading", "10=0.5", "--reading", "15=2.0", "--reading", "20=0.4",
    )  # fmt: skip
    assert code == 0
    assert out["smallest_distance_cm"] == 20


def test_script_says_no_when_nothing_passes(script, capsys):
    code, out = _run(script, capsys, "--opening-mm", "9.5", "--reading", "10=5")
    assert code == 1
    assert out["smallest_distance_cm"] is None


@pytest.mark.parametrize("reading", ["10", "10=x", "=1", "-1=2", "10=-2", "10=nan"])
def test_script_refuses_a_bad_reading(script, reading):
    with pytest.raises(SystemExit) as info:
        script.main(["--opening-mm", "9.5", f"--reading={reading}"])
    assert info.value.code == 2
