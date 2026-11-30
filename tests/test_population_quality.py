"""Clinical observation coverage must remain distinct from latent physiology."""

from datetime import timedelta

import pytest

from synthea.export.population import PopulationReport, patient_summary
from synthea.export.targets import ReferenceTargets, TargetError, load_reference, measure
from synthea.helpers.config import Config
from synthea.modules.core.encounter import interval_months
from synthea.world.health_record import Code
from tests.test_population_targets import END, file, person, target


def bmi_target(**changes):
    return target("observation_fraction", threshold={"min": 30}, unit="proportion", **changes)


def test_sparse_clinical_bmi_is_not_replaced_by_latent_bmi(tmp_path):
    p = person()
    p.set_vital_sign("Body Mass Index", 32, "kg/m2", END - timedelta(days=2))
    p.record.observation(END - timedelta(days=500), Code("LOINC", "39156-5", "BMI"), 27, "kg/m2")
    path = file(tmp_path, bmi_target(window_days=365, value=1))
    c = Config()
    c.set("exporter.report.targets", str(path))
    report = PopulationReport(c)
    summary = patient_summary(p, END)
    summary["target_samples"] = report.reference.sample(p, END)
    summary["physiology_samples"] = report.physiology_reference.sample(p, END)
    report.add(summary)
    result = report.result({}, {})
    recorded, simulated = result["targets"][0], result["physiology_targets"][0]
    assert recorded["observed"] is None and recorded["missing"] == 1
    assert recorded["status"] == "insufficient_data" and not result["targets_passed"]
    assert "measurement_coverage" in recorded["insufficient_reasons"]
    assert simulated["observed"] == 1 and simulated["measurement_basis"] == "simulated"
    assert simulated["passed"]
    assert len(p.record.observations) == 1
    assert interval_months(25) == 36 and interval_months(50) == 24


@pytest.mark.parametrize(
    "age,unit,value",
    [
        (-1, "kg/m2", 32),
        (8, "kg/m2", 32),
        (1, "wrong", 32),
        (1, "kg/m2", float("nan")),
        (1, "kg/m2", True),
    ],
)
def test_simulated_bmi_excludes_future_stale_wrong_unit_and_invalid_values(age, unit, value):
    p = person()
    p.set_vital_sign("Body Mass Index", value, unit, END - timedelta(days=age))
    t = bmi_target(measurement_basis="simulated", vital_sign="Body Mass Index", window_days=7)
    assert measure(p, END, t) == {"value": None}


@pytest.mark.parametrize(
    "change", [{"measurement_basis": "simulated"}, {"vital_sign": "Body Mass Index"}]
)
def test_measurement_basis_is_explicit_and_validated(tmp_path, change):
    with pytest.raises(TargetError):
        load_reference(file(tmp_path, bmi_target(**change)))


def test_mortality_exposes_events_and_low_sample_reason(tmp_path):
    ref = ReferenceTargets(file(tmp_path, target("mortality_rate", min_samples=30)), "test")
    ref.add(ref.sample(person(), END))
    row = ref.result()[0]
    assert row["events"] == 0 and row["person_years"] > 0
    assert row["insufficient_reasons"] == ["sample_size"]


def test_adult_weight_calibration_does_not_jump_at_twentieth_birthday():
    from synthea.modules.core.lifecycle import LifecycleModule

    p = person()
    p.attributes.update(
        adult_weight_baseline=60,
        adult_weight_gain_rate=0,
        geriatric_weight_loss_rate=0,
        calibration_dummy=0,
    )
    p.attributes["calibration.lifecycle.adult_weight_multiplier"] = 1.2
    module = LifecycleModule()
    assert module._adult_weight(p, 20, "F", 0.5) == 60
    assert module._adult_weight(p, 20.001, "F", 0.5) == pytest.approx(60, abs=0.01)
    assert module._adult_weight(p, 25, "F", 0.5) == 72
