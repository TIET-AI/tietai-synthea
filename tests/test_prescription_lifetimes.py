"""Regression checks for course renewal, stop branches and timed prescriptions."""

import json
from datetime import datetime, timedelta

import pytest

from synthea.engine.logic import Logic
from synthea.engine.module import Module
from synthea.engine.state import MedicationEndState, MedicationOrderState, State
from synthea.export.fhir import FHIRExporter
from synthea.export.targets import measure
from synthea.helpers.config import Config
from synthea.helpers.resources import resource_path
from synthea.world.health_record import Code
from synthea.world.person import Person

START = datetime(2020, 1, 1)
RX = {"system": "RxNorm", "code": "834061", "display": "Penicillin V"}


@pytest.fixture
def person():
    p = Person(55)
    p.attributes.update(birth_date=datetime(1980, 1, 1), gender="F")
    p.init_health_record()
    p.attributes["current_encounter"] = p.record.encounter_start(START, "ambulatory")
    return p


def order(p, time=START, **extra):
    state = MedicationOrderState(
        Module("fixture"),
        "Order",
        {"type": "MedicationOrder", "codes": [RX], "assign_to_attribute": "drug", **extra},
    )
    state.run(p, time)
    return p.attributes["drug"]


def test_bundled_sore_throat_routes_to_antibiotic_stop(person):
    document = json.loads(resource_path("modules/sore_throat.json").read_text())
    module = Module("sore_throat")
    for name, definition in document["states"].items():
        module.states[name] = State.create_state(module, name, definition)
    module.states["Prescribe_Antibiotics_Child"].run(person, START)
    medication = person.attributes["Sore Throat Antibiotic"]
    end = START + timedelta(days=10)
    resolution = module.states["Condition_Resolves"]
    resolution.run(person, end)
    assert module._get_next_state(resolution, person, end) == "End_Antibiotics"
    module.states["End_Antibiotics"].run(person, end)
    assert medication.end_time == end
    reference = {"metric": "medication_prevalence", "window_days": 30, "stratification": {}}
    assert measure(person, START + timedelta(days=90), reference)["value"] == 0


@pytest.mark.parametrize(
    "selector",
    [
        {"referenced_by_attribute": "drug"},
        {"codes": [RX]},
        {"codes": [{"system": "RxNorm", "code": "absent"}, RX]},
    ],
)
def test_timed_course_is_active_until_expiry(person, selector):
    order(person, prescription={"duration": {"quantity": 10, "unit": "days"}})
    condition = {"condition_type": "Active Medication", **selector}
    assert not Logic.test(condition, person, START - timedelta(days=1))
    assert Logic.test(condition, person, START + timedelta(days=9))
    assert not Logic.test(condition, person, START + timedelta(days=10))


@pytest.mark.parametrize(
    "selector",
    [
        {"referenced_by_attribute": "drug"},
        {"medication_order": "Order"},
        {"codes": [RX]},
    ],
)
def test_explicit_stop_can_shorten_a_planned_course(person, selector):
    med = order(person, prescription={"duration": {"quantity": 30, "unit": "days"}})
    stop = START + timedelta(days=4)
    state = MedicationEndState(Module("fixture"), "Stop", {"type": "MedicationEnd", **selector})
    state.run(person, stop)
    state.run(person, stop + timedelta(days=20))
    assert med.end_time == stop
    assert not Logic.test({"condition_type": "Active Medication", "codes": [RX]}, person, stop)


def test_reorder_reuses_active_course_and_stop_leaves_no_orphan(person):
    first = order(person)
    second = order(person, START + timedelta(days=5))
    assert second is first
    assert len(person.record.medications) == 1
    MedicationEndState(
        Module("fixture"), "Stop", {"type": "MedicationEnd", "referenced_by_attribute": "drug"}
    ).run(person, START + timedelta(days=7))
    assert not person.record.has_active_medication(Code(**RX))
    assert all(m.end_time is not None for m in person.record.medications)
    assert order(person, START + timedelta(days=9)) is not first


def test_administration_does_not_reuse_or_activate_a_prescription(person):
    prescription = order(person)
    administration = order(person, START + timedelta(days=1), administration=True)
    assert administration is not prescription and administration.administration
    assert not prescription.administration and prescription.end_time is None
    assert not Logic.test(
        {"condition_type": "Active Medication", "referenced_by_attribute": "drug"},
        person,
        START + timedelta(days=1),
    )
    person.record.medication_end(prescription, START + timedelta(days=2))
    assert not person.record.has_active_medication(Code(**RX))


def test_codes_in_different_systems_do_not_alias(person):
    first = order(person)
    other = person.record.medication_start(START, Code("other-system", RX["code"], "Other"))
    assert other is not first
    person.record.medication_end(first, START + timedelta(days=1))
    assert not Logic.test(
        {"condition_type": "Active Medication", "codes": [RX]}, person, START + timedelta(days=2)
    )


def test_timed_renewal_preserves_secondary_codes(person):
    alias = {"system": "RxNorm", "code": "alias", "display": "Equivalent coding"}
    prescription = {"duration": {"quantity": 10, "unit": "days"}}
    med = order(person, codes=[RX, alias], prescription=prescription)
    assert order(person, START + timedelta(days=5), prescription=prescription) is med
    assert med.end_time == START + timedelta(days=15)
    assert Logic.test(
        {"condition_type": "Active Medication", "codes": [alias]},
        person,
        START + timedelta(days=12),
    )
    assert not Logic.test(
        {"condition_type": "Active Medication", "codes": [alias]},
        person,
        START + timedelta(days=15),
    )


def test_chronic_and_unspecified_courses_are_not_given_invented_end_dates(person):
    chronic = order(
        person, chronic=True, prescription={"duration": {"quantity": 30, "unit": "days"}}
    )
    assert chronic.end_time is None
    assert order(person, START + timedelta(days=40)) is chronic
    assert chronic.chronic and chronic.end_time is None


def test_code_list_stop_ends_each_selected_medication(person):
    first = order(person)
    second_code = {"system": "RxNorm", "code": "another", "display": "Second"}
    second = order(person, codes=[second_code])
    stop = START + timedelta(days=2)
    MedicationEndState(
        Module("fixture"), "Stop", {"type": "MedicationEnd", "codes": [RX, second_code]}
    ).run(person, stop)
    assert first.end_time == second.end_time == stop


def test_chronic_renewal_removes_previous_planned_end(person):
    med = order(person, prescription={"duration": {"quantity": 10, "unit": "days"}})
    assert order(person, START + timedelta(days=5), chronic=True) is med
    assert med.end_time is None
    assert Logic.test(
        {"condition_type": "Active Medication", "codes": [RX]},
        person,
        START + timedelta(days=40),
    )


@pytest.mark.parametrize("day,status", [(5, "active"), (30, "stopped")])
def test_fhir_status_and_timing_follow_reference_date(person, tmp_path, day, status):
    med = order(person, prescription={"duration": {"quantity": 30, "unit": "days"}})
    c = Config()
    c.set("exporter.report.reference_date", (START + timedelta(days=day)).isoformat())
    resource = FHIRExporter(c, tmp_path).create_medication_entry(med, person)["resource"]
    assert resource["status"] == status
    bounds = resource["dosageInstruction"][0]["timing"]["repeat"]["boundsPeriod"]
    assert bounds["start"].startswith("2020-01-01") and bounds["end"].startswith("2020-01-31")


def test_missing_attribute_and_wrong_type_are_false(person):
    condition = {"condition_type": "Active Medication", "referenced_by_attribute": "drug"}
    assert not Logic.test(condition, person, START)
    person.attributes["drug"] = "not a medication"
    assert not Logic.test(condition, person, START)


@pytest.mark.parametrize("day,expected", [(5, 8.5), (10, 10.0)])
def test_vitals_apply_drug_effect_only_during_course(person, monkeypatch, day, expected):
    from synthea.world import vitals

    person.attributes["diabetes"] = True
    monkeypatch.setattr(vitals, "_hba1c", lambda p: 10.0)
    order(
        person,
        codes=[{"system": "RxNorm", "code": "860975", "display": "Metformin"}],
        prescription={"duration": {"quantity": 10, "unit": "days"}},
    )
    assert vitals.calculate_vitals(person, START + timedelta(days=day))["Blood Glucose"] == expected
