"""Fixtures and CLI behavior for the clinical plausibility gate (#49)."""

import copy
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from click.testing import CliRunner

from synthea import locale as locales
from synthea.cli import cli
from synthea.engine.generator import Generator, GeneratorOptions
from synthea.engine.module import Module
from synthea.export.plausibility import (
    PlausibilityError,
    load_rules,
    time_interval,
    validate_directory,
)
from synthea.helpers.config import Config
from synthea.world.health_record import Code, EncounterClass, Report
from synthea.world.person import Person

CASES = json.loads((Path(__file__).parent / "fixtures/plausibility/violations.json").read_text())


def dataset(root, resources):
    root.mkdir(parents=True, exist_ok=True)
    bundle = {
        "resourceType": "Bundle",
        "type": "collection",
        "entry": [
            {
                "fullUrl": "https://example.test/fhir/" + r["resourceType"] + "/" + r["id"],
                "resource": r,
            }
            for r in resources
        ],
    }
    (root / "patients.json").write_text(json.dumps(bundle), encoding="utf-8")
    return root


def patient(**fields):
    return {"resourceType": "Patient", "id": "p", "birthDate": "1980-01-01", **fields}


@pytest.mark.parametrize("rule_id", list(CASES))
def test_every_bundled_rule_has_a_fixture_that_triggers_it(tmp_path, rule_id):
    rules, _ = load_rules(locales.get("us"))
    assert {r["id"] for r in rules} == set(CASES)
    report = validate_directory(dataset(tmp_path, CASES[rule_id]))
    expected = next(r for r in rules if r["id"] == rule_id)
    assert any(
        f["rule"] == rule_id and f["severity"] == expected["severity"] for f in report["findings"]
    )


@pytest.mark.parametrize(
    "birth,death,start,end,message",
    [
        ("2020-01-01", "2019-01-01", None, None, "Death precedes birth"),
        ("2020-01-01", None, "2019-12-30", "2019-12-31", "before birth"),
        ("1980-01-01", None, "2020-01-02", "2020-01-01", "ends before"),
        ("1980-01-01", "2020-01-01T00:00:00Z", "2020-01-02", "2020-01-03", "after death"),
    ],
)
def test_temporal_errors(tmp_path, birth, death, start, end, message):
    p = patient(birthDate=birth)
    if death:
        p["deceasedDateTime"] = death
    resources = [p]
    if start:
        resources.append(
            {
                "resourceType": "Encounter",
                "id": "e",
                "subject": {"reference": "Patient/p"},
                "period": {"start": start, "end": end},
            }
        )
    report = validate_directory(dataset(tmp_path, resources))
    assert report["errors"] and any(message in f["message"] for f in report["findings"])


def test_partial_dates_and_timezone_offsets_do_not_invent_chronology_errors(tmp_path):
    records = [
        patient(birthDate="1980", deceasedDateTime="2020-01-01T00:00:00Z"),
        {
            "resourceType": "Encounter",
            "id": "e",
            "subject": {"reference": "Patient/p"},
            "period": {"start": "1980-06", "end": "2020-01-01T01:00:00+01:00"},
        },
    ]
    assert validate_directory(dataset(tmp_path, records))["errors"] == 0
    assert time_interval("1980")[0].year == time_interval("1980")[1].year == 1980


def test_missing_indication_is_reviewable_not_a_claim_of_inappropriate_care(tmp_path):
    root = dataset(tmp_path / "input", CASES["medication-indication"])
    normal = CliRunner().invoke(cli, ["validate", str(root)])
    strict = CliRunner().invoke(cli, ["validate", str(root), "--fail-on-warning"])
    assert normal.exit_code == 0 and json.loads(normal.output)["status"] == "pass_with_warnings"
    assert strict.exit_code == 1


def test_reference_types_contained_resources_and_external_links(tmp_path):
    p = patient()
    p["contained"] = [{"resourceType": "Organization", "id": "org"}]
    p["managingOrganization"] = {"reference": "#org", "type": "Organization"}
    p["generalPractitioner"] = [{"reference": "https://external.invalid/fhir/Practitioner/x"}]
    report = validate_directory(dataset(tmp_path, [p]))
    assert report["errors"] == 0 and report["warnings"] == 1
    p["managingOrganization"]["type"] = "Patient"
    report = validate_directory(dataset(tmp_path, [p]))
    assert report["errors"] == 1


def test_wrong_patient_medication_reason_is_a_hard_error(tmp_path):
    records = [
        patient(),
        patient(id="other"),
        {"resourceType": "Condition", "id": "c", "subject": {"reference": "Patient/other"}},
        {
            "resourceType": "MedicationRequest",
            "id": "m",
            "subject": {"reference": "Patient/p"},
            "reasonReference": [{"reference": "Condition/c"}],
        },
    ]
    report = validate_directory(dataset(tmp_path, records))
    assert any(
        "another patient" in f["message"] and f["severity"] == "error" for f in report["findings"]
    )


def test_errors_are_retained_ahead_of_warnings_when_findings_are_capped(tmp_path):
    resources = [patient()]
    resources += [
        {"resourceType": "MedicationRequest", "id": str(i), "subject": {"reference": "Patient/p"}}
        for i in range(20)
    ]
    resources += [
        {"resourceType": "Encounter", "id": "bad", "subject": {"reference": "Patient/missing"}}
    ]
    report = validate_directory(dataset(tmp_path, resources), max_findings=2)
    assert report["errors"] == 1 and report["warnings"] == 21
    assert report["findings"][0]["severity"] == "error" and report["findings_truncated"]


def test_unknown_units_are_not_compared_as_if_they_were_known(tmp_path):
    resources = copy.deepcopy(CASES["glucose-nonnegative"])
    resources[1]["valueQuantity"].update(value=150, code="mmol/L", unit="mmol/L")
    report = validate_directory(dataset(tmp_path, resources))
    assert report["errors"] == 0 and report["warnings"] == 1
    assert next(r for r in report["rules"] if r["id"] == "glucose-nonnegative")["skipped"] == 1


def test_components_receive_quantity_checks(tmp_path):
    observation = copy.deepcopy(CASES["oxygen-saturation-fraction"])[1]
    component = {"code": observation.pop("code"), "valueQuantity": observation.pop("valueQuantity")}
    observation["code"] = {"text": "Panel"}
    observation["component"] = [component]
    report = validate_directory(dataset(tmp_path, [patient(), observation]))
    assert report["errors"] == 1 and "/component/0/" in report["findings"][0]["path"]


def test_bulk_and_bundles_have_the_same_results(tmp_path):
    resources = CASES["oxygen-saturation-fraction"]
    bundled = validate_directory(dataset(tmp_path / "bundles", resources))
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    for r in resources:
        (bulk / (r["resourceType"] + ".ndjson")).write_text(json.dumps(r) + "\n")
    flat = validate_directory(bulk)
    assert flat["input_format"] == "bulk"
    for key in ("errors", "warnings", "patients", "resource_occurrences"):
        assert flat[key] == bundled[key]


def test_clean_root_ignores_dirty_and_archived_copies(tmp_path):
    dataset(tmp_path / "fhir", [patient()])
    dataset(tmp_path / "dirty/fhir", CASES["heart-rate-nonnegative"])
    dataset(tmp_path / ".synthea-inputs", CASES["heart-rate-nonnegative"])
    assert validate_directory(tmp_path)["errors"] == 0
    assert validate_directory(tmp_path / "dirty")["errors"] == 1


@pytest.mark.parametrize("raw", ["null", "[]", "{}", "invalid", '{"value":NaN}'])
def test_invalid_input_cannot_pass(tmp_path, raw):
    (tmp_path / "bad.json").write_text(raw)
    assert validate_directory(tmp_path)["passed"] is False


def test_empty_directory_missing_patients_and_report_overwrites_are_rejected(tmp_path):
    with pytest.raises(PlausibilityError, match="No FHIR"):
        validate_directory(tmp_path)
    dataset(tmp_path, [{"resourceType": "Organization", "id": "o"}])
    assert validate_directory(tmp_path)["errors"] == 1
    dataset(tmp_path, [patient()])
    assert validate_directory(tmp_path, require_patients=100)["errors"] == 1
    result = CliRunner().invoke(
        cli, ["validate", str(tmp_path), "--report", str(tmp_path / "patients.json")]
    )
    assert result.exit_code == 2


def test_locale_rules_extend_defaults_with_versioned_provenance(tmp_path):
    extra = {
        "schema": "tietai.plausibility-rules/v1",
        "version": "fixture-1",
        "rules": [
            {
                "id": "fixture-local-range",
                "kind": "quantity",
                "severity": "error",
                "source": "fixture",
                "rationale": "Test only",
                "system": "http://loinc.org",
                "codes": ["2345-7"],
                "units": ["mg/dL"],
                "max": 10,
            }
        ],
    }
    path = tmp_path / "local.yml"
    path.write_text(yaml.safe_dump(extra))
    pack = replace(locales.get("us"), validation_rules_file="local.yml", resource_root=tmp_path)
    rules, sources = load_rules(pack)
    assert len(rules) == len(CASES) + 1 and sources[-1]["version"] == "fixture-1"
    assert len(sources[-1]["sha256"]) == 64
    root = dataset(
        tmp_path / "input",
        [
            patient(),
            {
                "resourceType": "Observation",
                "id": "o",
                "code": {"coding": [{"system": "http://loinc.org", "code": "2345-7"}]},
                "valueQuantity": {"value": 20, "code": "mg/dL"},
            },
        ],
    )
    report = validate_directory(root, rules_files=[path])
    assert any(f["rule"] == "fixture-local-range" for f in report["findings"])
    extra["rules"][0]["id"] = "reference-integrity"
    path.write_text(yaml.safe_dump(extra))
    with pytest.raises(PlausibilityError, match="Duplicate"):
        load_rules(locales.get("us"), [path])


def test_invalid_rule_bounds_and_unused_fields_fail_validation(tmp_path):
    rules, _ = load_rules(locales.get("us"))
    rule = next(r for r in rules if r["id"] == "glucose-nonnegative")
    rule["id"] = "fixture"
    for update in ({"min": float("nan")}, {"max": -1}, {"min_age": 2}):
        path = tmp_path / "bad.yml"
        path.write_text(
            yaml.safe_dump(
                {
                    "schema": "tietai.plausibility-rules/v1",
                    "version": "1",
                    "rules": [{**rule, **update}],
                }
            )
        )
        with pytest.raises(PlausibilityError):
            load_rules(locales.get("us"), [path])


def test_extension_rule_ids_do_not_collide_with_severity_totals(tmp_path):
    rules, _ = load_rules(locales.get("us"))
    rule = next(r for r in rules if r["id"] == "glucose-nonnegative")
    rule["id"] = "warning"
    path = tmp_path / "local.yml"
    path.write_text(
        yaml.safe_dump({"schema": "tietai.plausibility-rules/v1", "version": "1", "rules": [rule]})
    )
    report = validate_directory(
        dataset(tmp_path / "input", CASES["glucose-nonnegative"]), rules_files=[path]
    )
    assert report["errors"] == 2 and report["warnings"] == 0
    assert report["rules"][-1]["findings"] == 1


def test_death_stops_later_modules_and_closes_open_encounter_at_death(monkeypatch):
    birth = datetime(2020, 1, 1)
    person = Person(49)
    person.attributes["birth_date"] = birth
    calls = []

    def process(person, time):
        if time == birth:
            person.record.encounter_start(time, EncounterClass.INPATIENT)
        else:
            person.record.death(birth + timedelta(days=3))

    modules = {
        "first": SimpleNamespace(process=process),
        "later": SimpleNamespace(process=lambda p, t: calls.append(t)),
    }
    monkeypatch.setattr(Module, "get_module", lambda name: modules[name])
    generator = Generator.__new__(Generator)
    generator.options = GeneratorOptions()
    generator.options.reference_date = birth + timedelta(days=30)
    generator.module_list = ["first", "later"]
    generator.config = Config()
    generator.config.set("generate.clinical_notes", False)
    generator._simulate_life(person)
    assert calls == [birth]
    assert person.record.encounters[0].end_time == person.death_date == birth + timedelta(days=3)


def test_finalization_truncates_previously_planned_encounter_end_at_death():
    person = Person(49)
    person.init_health_record()
    start = datetime(2020, 1, 1)
    encounter = person.record.encounter_start(start, EncounterClass.INPATIENT)
    person.record.encounter_end(encounter, start + timedelta(days=30))
    person.record.death(start + timedelta(days=3))
    person.record.finalize(start + timedelta(days=7))
    assert encounter.end_time == person.death_date


def test_retrospective_death_removes_unrealized_care_and_all_record_links():
    person = Person(49)
    person.init_health_record()
    record = person.record
    start = datetime(2020, 1, 1)
    code = Code("LOINC", "8867-4", "Heart rate")
    old = record.encounter_start(start, EncounterClass.INPATIENT)
    before = record.observation(start, code, 70, "/min")
    after = record.observation(start + timedelta(days=7), code, 80, "/min")
    report = Report(start, observations=[before, after])
    record.reports.append(report)
    old.reports.append(report)
    later = record.encounter_start(start + timedelta(days=7), EncounterClass.AMBULATORY)
    condition = record.condition_start(start + timedelta(days=7), Code("SNOMED", "1", "test"))
    record.register_state_entry("test", "AfterDeath", condition)
    record.death(start + timedelta(days=3))
    record.finalize(start + timedelta(days=7))
    assert record.encounters == [old]
    assert old.end_time == person.death_date
    assert later not in record.encounters and record.current_encounter is None
    assert record.observations == old.observations == report.observations == [before]
    assert record.get_latest_observation(code) is before
    assert not record.conditions and not record._active_conditions and not record._by_state


@pytest.mark.parametrize("duration", [5, 30])
def test_scheduled_death_is_honored_without_core_modules(monkeypatch, duration):
    birth = datetime(2020, 1, 1)
    person = Person(49)
    person.attributes.update(birth_date=birth, death_time=birth + timedelta(days=3))
    calls = []
    monkeypatch.setattr(
        Module, "get_module", lambda name: SimpleNamespace(process=lambda p, t: calls.append(t))
    )
    generator = Generator.__new__(Generator)
    generator.options = GeneratorOptions()
    generator.options.reference_date = birth + timedelta(days=duration)
    generator.module_list = ["clinical"]
    generator.config = Config()
    generator.config.set("generate.clinical_notes", False)
    generator._simulate_life(person)
    assert calls == [birth]
    assert person.death_date == birth + timedelta(days=3)


def test_death_state_stops_same_module_before_later_care():
    module = Module._create_from_json(
        "terminal-test",
        {
            "states": {
                "Initial": {"type": "Initial", "direct_transition": "Death"},
                "Death": {"type": "Death", "direct_transition": "After"},
                "After": {"type": "Simple", "direct_transition": "Terminal"},
                "Terminal": {"type": "Terminal"},
            }
        },
    )
    person = Person(49)
    assert module.process(person, datetime(2020, 1, 1))
    assert not person.alive
    assert "terminal-test.After_visited" not in person.attributes


def test_report_exposes_uncovered_codes(tmp_path):
    root = dataset(
        tmp_path,
        [
            patient(),
            {
                "resourceType": "Observation",
                "id": "o",
                "code": {"coding": [{"system": "http://loinc.org", "code": "unknown"}]},
                "valueQuantity": {"value": 1, "code": "mg/dL"},
            },
        ],
    )
    report = validate_directory(root)
    assert report["passed"]
    coverage = report["code_coverage"]["quantity"]
    assert coverage["unmatched_occurrences"] == 1
    assert coverage["uncovered_codes"] == [
        {"system": "http://loinc.org", "code": "unknown", "occurrences": 1}
    ]


def test_cli_report_preserves_input_and_exposes_dirty_label(tmp_path):
    p = patient()
    p["meta"] = {
        "tag": [{"system": "urn:tietai:synthea:data-quality", "code": "intentionally-dirty"}]
    }
    root = dataset(tmp_path / "input", [p])
    before = (root / "patients.json").read_bytes()
    report_path = tmp_path / "report.json"
    result = CliRunner().invoke(cli, ["validate", str(root), "--report", str(report_path)])
    assert result.exit_code == 0, result.output
    report = json.loads(report_path.read_text())
    assert report["intentionally_dirty"] and report["warnings"] == 1
    assert (root / "patients.json").read_bytes() == before
    assert len(report["input_sha256"]["patients.json"]) == 64


def test_symlink_input_is_rejected(tmp_path):
    root = dataset(tmp_path / "input", [patient()])
    try:
        (root / "alias.json").symlink_to(root / "patients.json")
    except OSError:
        pytest.skip("Symlinks are not available on this platform")
    with pytest.raises(PlausibilityError, match="symlink"):
        validate_directory(root)
