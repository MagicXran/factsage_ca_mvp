import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.models import JobRequest
from app.services.slag_conversion import prepare_calculation


def request_data():
    data = json.loads((Path(__file__).parents[1] / "presets/deox_Al_target.json").read_text("utf-8"))
    data.pop("slag", None)
    data["slag_parts"] = {"Al2O3": 20, "SiO2": 15, "MnO": 10, "FeO": 10, "CaO": 40, "MgO": 5}
    return data


def test_normalizes_without_mutating_input_and_preserves_parts():
    original = JobRequest.model_validate(request_data())
    prepared = prepare_calculation(original)
    assert original.slag is None
    assert prepared.slag.model_dump() == pytest.approx({
        "Al2O3_g": .2, "SiO2_g": .15, "MnO_g": .1, "FeO_g": .1, "CaO_g": .4, "MgO_g": .05,
    })
    assert prepared.slag_parts == original.slag_parts
    restored = JobRequest.model_validate_json(prepared.model_dump_json())
    assert restored == prepared


@pytest.mark.parametrize("scale", [0.1, 1e-100, 1e100])
def test_equal_proportions_give_equal_masses(scale):
    data = request_data()
    data["slag_parts"] = {k: v * scale for k, v in data["slag_parts"].items()}
    result = prepare_calculation(JobRequest.model_validate(data))
    assert result.slag.CaO_g == pytest.approx(.4)
    assert sum(result.slag.model_dump().values()) == pytest.approx(1)


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), "bad", "", None, True])
def test_rejects_invalid_parts(value):
    data = request_data()
    data["slag_parts"]["MgO"] = value
    with pytest.raises(ValidationError):
        JobRequest.model_validate(data)


def test_rejects_missing_component():
    data = request_data()
    del data["slag_parts"]["MgO"]
    with pytest.raises(ValidationError):
        JobRequest.model_validate(data)


def test_zero_total_rejected_but_zero_component_allowed():
    data = request_data()
    data["slag_parts"] = {k: 0 for k in data["slag_parts"]}
    with pytest.raises(ValueError, match="总量"):
        prepare_calculation(JobRequest.model_validate(data))
    data["slag_parts"]["CaO"] = 1
    assert prepare_calculation(JobRequest.model_validate(data)).slag.CaO_g == 1


@pytest.mark.parametrize("value", [99, float("inf")])
def test_requires_100g_steel(value):
    data = request_data()
    data["steel"]["Fe_g"] = value
    with pytest.raises(ValueError, match="钢液"):
        prepare_calculation(JobRequest.model_validate(data))


@pytest.mark.parametrize("value", ["oops", "-0.1", "nan", "inf"])
def test_rejects_invalid_mn(value):
    data = request_data()
    data["steel"]["Mn_field"] = value
    with pytest.raises(ValueError, match="Mn"):
        prepare_calculation(JobRequest.model_validate(data))


def test_empty_mn_is_explicit_zero_in_solver_input():
    data = request_data()
    data["steel"]["Mn_field"] = ""
    data["steel"]["Fe_g"] += .1
    assert prepare_calculation(JobRequest.model_validate(data)).steel.Mn_field == "0.0"


def test_legacy_read_does_not_rescale_and_new_submission_checks_ratio():
    data = request_data()
    del data["slag_parts"]
    data["slag"] = {"CaO_g": 1.5, "Al2O3_g": .5, "SiO2_g": 1}
    legacy = JobRequest.model_validate(data)
    assert legacy.slag.CaO_g == 1.5
    with pytest.raises(ValueError, match="1 g"):
        prepare_calculation(legacy)


def test_desulfurization_unchanged_and_parts_not_accepted():
    data = json.loads((Path(__file__).parents[1] / "presets/desul_S_target.json").read_text("utf-8"))
    request = JobRequest.model_validate(data)
    assert prepare_calculation(request) == request
    data["slag_parts"] = request_data()["slag_parts"]
    with pytest.raises(ValueError, match="脱氧"):
        prepare_calculation(JobRequest.model_validate(data))


def test_rejects_overflow_and_underflow():
    data = request_data()
    data["slag_parts"] = {k: 1e308 for k in data["slag_parts"]}
    with pytest.raises(ValueError):
        prepare_calculation(JobRequest.model_validate(data))
    data["slag_parts"] = {k: 0 for k in data["slag_parts"]}
    data["slag_parts"].update(CaO=1e308, MgO=1e-300)
    with pytest.raises(ValueError, match="下溢"):
        prepare_calculation(JobRequest.model_validate(data))


def test_parts_are_authoritative_even_if_client_sends_wrong_grams():
    data = request_data()
    data["slag"] = {"CaO_g": 999, "Al2O3_g": 999, "SiO2_g": 999}
    req = JobRequest.model_validate(data)
    prepared = prepare_calculation(req)
    assert prepared.slag.CaO_g == .4
    assert req.slag.CaO_g == 999


def test_deoxidation_cannot_use_desulfurization_target():
    data = request_data()
    data["target"]["element"] = "S"
    with pytest.raises(ValueError, match="目标元素"):
        prepare_calculation(JobRequest.model_validate(data))
