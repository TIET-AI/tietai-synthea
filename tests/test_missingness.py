"""Care-process missingness (#61), including export and reproducibility evidence."""

import copy
import csv
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
import yaml

from synthea import locale as locales
from synthea.engine.generator import Generator, GeneratorOptions
from synthea.engine.module import Module
from synthea.export.dataset_manifest import regenerate
from synthea.export.exporter import Exporter
from synthea.export.plausibility import validate_directory
from synthea.helpers.config import Config
from synthea.helpers.resources import resource_path
from synthea.world.health_record import Code, Report
from synthea.world.missingness import MissingnessModel, context, eligible, load_rules
from synthea.world.notes import write_notes
from synthea.world.person import Person

START = datetime(2019, 1, 1)
HR = Code("LOINC", "8867-4", "Heart rate")


def configuration(root, **values):
    config = Config()
    config.load()
    for key, value in {
        "exporter.baseDirectory": str(root),
        "generate.missingness.enabled": True,
        "generate.missingness.seed": 61,
        "exporter.report.reference_date": START.isoformat(),
        **values,
    }.items():
        config.set(key, value)
    return config


def patient(kind="virtual", count=1, value=75):
    person = Person(61)
    person.locale = locales.get("us")
    person.attributes.update(
        birth_date=datetime(1980, 1, 1), first_name="Case", last_name="Missing", gender="F"
    )
    person.init_health_record()
    encounter = person.record.encounter_start(START, kind)
    for _ in range(count):
        observation = person.record.observation(START, HR, value, "/min")
        observation.category = "vital-signs"
    person.record.encounter_end(encounter, START + timedelta(hours=1))
    return person


def rule(kind="MCAR", probability=1, **fields):
    return {
        "id": "fixture",
        "mechanism": kind,
        "probability": probability,
        "source": "urn:synthea:fixture",
        "rationale": "Synthetic test assumption",
        **fields,
    }


def rules_file(path, rules):
    path.write_text(
        yaml.safe_dump(
            {"schema": "tietai.missingness-rules/v1", "version": "test-1", "rules": rules}
        )
    )
    return path


def model(tmp_path, rules):
    pack = replace(locales.get("us"), missingness_rules_file=None)
    config = configuration(
        tmp_path, **{"generate.missingness.rules": str(rules_file(tmp_path / "rules.yml", rules))}
    )
    return MissingnessModel(config, pack)


@pytest.mark.parametrize("locale", ["us", "es"])
def test_locale_virtual_rule_removes_vitals_and_preserves_truth_and_links(tmp_path, locale):
    p = patient(count=2)
    panel = p.record.observations[1]
    panel.components = [(Code("LOINC", "8480-6", "Systolic"), 120, "mm[Hg]")]
    record = p.record
    old = copy.deepcopy([o.to_dict() for o in record.observations])
    report = Report(START, observations=list(record.observations))
    record.reports.append(report)
    record.encounters[0].reports.append(report)
    record.register_state_entry("test", "Vital", panel)
    state = p.random.getstate()
    config = configuration(tmp_path)
    MissingnessModel(config, locales.get(locale)).apply(p)
    assert not record.observations and not record.encounters[0].observations
    assert not report.observations and not record._latest_observation and not record._by_state
    assert p.random.getstate() == state
    assert {r["observation_id"] for r in p.missingness_truth} == {o["id"] for o in old}
    assert all(r["mechanism"] == "MAR:virtual-visit" for r in p.missingness_truth)
    assert all(r["observation"]["value"] == 75 for r in p.missingness_truth)
    assert any(r["observation"]["components"] for r in p.missingness_truth)


def test_virtual_policy_does_not_remove_in_person_vitals_or_virtual_labs(tmp_path):
    p = patient("ambulatory")
    virtual = p.record.encounter_start(START, "virtual")
    lab = p.record.observation(START, Code("LOINC", "2345-7", "Glucose"), 90, "mg/dL")
    lab.category = "laboratory"
    MissingnessModel(configuration(tmp_path), p.locale).apply(p)
    assert len(p.record.observations) == 2 and not p.missingness_truth
    assert virtual.observations == [lab]


def test_already_absent_values_are_not_counted_as_new_missingness(tmp_path):
    p = patient(value=None)
    MissingnessModel(configuration(tmp_path), p.locale).apply(p)
    assert len(p.record.observations) == 1 and not p.missingness_truth
    assert p.missingness_summary["rules"]["virtual-visit"]["eligible"] == 0


@pytest.mark.parametrize(
    "mechanism,when",
    [
        ("MCAR", {}),
        ("MAR", {"encounter_classes": ["ambulatory"]}),
        ("MNAR", {"value": {"unit": "/min", "min": 70}}),
    ],
)
def test_configured_rate_within_one_percentage_point(tmp_path, mechanism, when):
    p = patient("ambulatory", count=10000)
    scenario = model(tmp_path, [rule(mechanism, 0.25, when=when)])
    scenario.apply(p)
    rate = len(p.missingness_truth) / 10000
    assert abs(rate - 0.25) <= 0.01
    assert p.missingness_summary["rules"]["fixture"]["eligible"] == 10000


@pytest.mark.parametrize(
    "when,expected",
    [
        ({"min_age": 39, "max_age": 39}, True),
        ({"min_age": 40}, False),
        ({"site_profiles": ["hospital"]}, True),
        ({"site_profiles": ["outpatient"]}, False),
        ({"condition": {"system": "http://snomed.info/sct", "codes": ["123"]}}, True),
        ({"condition": {"system": "http://snomed.info/sct", "codes": ["absent"]}}, False),
        ({"value": {"unit": "/min", "min": 75, "max": 75}}, True),
        ({"value": {"unit": "/min", "max": 74}}, False),
        ({"value": {"unit": "mg/dL", "min": 0}}, False),
    ],
)
def test_context_predicates_use_observation_time_and_declared_units(tmp_path, when, expected):
    p = patient("ambulatory")
    p.record.encounters[0].provider = SimpleNamespace(id="site", organization_type="hospital")
    p.record.condition_start(START - timedelta(days=1), Code("SNOMED-CT", "123", "Test"))
    observation = p.record.observations[0]
    assert eligible(rule(when=when), observation, context(p, observation)) is expected


def test_conditions_must_be_active_at_observation_time(tmp_path):
    p = patient()
    c = p.record.condition_start(START + timedelta(days=1), Code("SNOMED-CT", "123", "Future"))
    assert not context(p, p.record.observations[0])["active_conditions"]
    c.time, c.end_time = START - timedelta(days=2), START
    assert not context(p, p.record.observations[0])["active_conditions"]


def test_first_matching_rule_owns_trial_and_selection_is_stable(tmp_path):
    first = rule(probability=0)
    second = {**rule(probability=1), "id": "second"}
    p = patient()
    scenario = model(tmp_path, [first, second])
    scenario.apply(p)
    assert not p.missingness_truth and p.missingness_summary["rules"]["second"]["eligible"] == 0
    with pytest.raises(ValueError, match="already"):
        scenario.apply(p)
    scenario = model(tmp_path, [rule(probability=0.5)])
    left, right = patient(count=100), patient(count=100)
    right.record.observations.reverse()
    scenario.apply(left)
    scenario.apply(right)
    assert left.missingness_truth == right.missingness_truth


def test_model_preserves_latent_state_and_other_clinical_events(tmp_path):
    p = patient()
    p.vital_signs["Heart Rate"] = {"value": 75, "time": START}
    condition = p.record.condition_start(START, Code("SNOMED-CT", "123", "Test"))
    medication = p.record.medication_start(START, Code("RxNorm", "test", "Test drug"))
    before = copy.deepcopy((p.attributes, p.vital_signs, p.random.getstate()))
    MissingnessModel(configuration(tmp_path), p.locale).apply(p)
    assert (p.attributes, p.vital_signs, p.random.getstate()) == before
    assert p.record.conditions == [condition] and p.record.medications == [medication]


def test_code_selectors_and_site_profile_override(tmp_path):
    p = patient()
    p.record.encounters[0].provider = SimpleNamespace(
        id="site", organization_type="hospital", missingness_profile="study-site"
    )
    observation = p.record.observations[0]
    selected = rule(
        "MAR",
        select={"codes": {"system": "http://loinc.org", "codes": ["8867-4"]}},
        when={"site_profiles": ["study-site"]},
    )
    assert eligible(selected, observation, context(p, observation))
    selected["select"]["codes"]["codes"] = ["other"]
    assert not eligible(selected, observation, context(p, observation))


def test_dirty_data_receives_masked_records_and_truth_keeps_original_ids(tmp_path):
    p = patient(value=777)
    config = configuration(
        tmp_path,
        **{"exporter.dirty_data.enabled": True, "exporter.dirty_data.duplicate_registration": 1},
    )
    MissingnessModel(config, p.locale).apply(p)
    exporter = Exporter(config, p.locale)
    exporter.begin_run()
    exporter.export(p)
    exporter.run_post_completion({"total_generated": 1, "living": 1, "dead": 0})
    bundles = list((tmp_path / "dirty/fhir").glob("*.json"))
    assert bundles
    for path in bundles:
        resources = [e["resource"] for e in json.loads(path.read_text())["entry"]]
        assert not any(r["resourceType"] == "Observation" for r in resources)
    rows = [
        json.loads(line)
        for line in (tmp_path / "truth/missingness/observations.ndjson").read_text().splitlines()
    ]
    assert rows[0]["patient_id"] == p.uuid and rows[0]["observation"]["value"] == 777


@pytest.mark.parametrize(
    "change",
    [
        {"mechanism": "unknown"},
        {"probability": -0.1},
        {"probability": 2},
        {"probability": float("nan")},
        {"probability": True},
        {"when": {"min_age": 1}},  # MCAR cannot condition on age
        {"mechanism": "MAR", "when": {}},
        {"mechanism": "MAR", "when": {"value": {"unit": "/min", "min": 5}}},
        {"mechanism": "MNAR"},
        {"mechanism": "MAR", "when": {"min_age": 50, "max_age": 20}},
        {"mechanism": "MNAR", "when": {"value": {"unit": "/min", "min": 5, "max": 1}}},
        {"mechanism": "MAR", "when": {"encounter_classes": ["typo"]}},
        {"unexpected": 1},
    ],
)
def test_invalid_or_mislabelled_rules_fail_closed(tmp_path, change):
    with pytest.raises(ValueError):
        model(tmp_path, [{**rule(), **change}])


def test_missing_locale_file_duplicate_ids_and_no_rules_are_rejected(tmp_path):
    config = configuration(tmp_path)
    with pytest.raises(ValueError, match="Missing locale"):
        load_rules(config, replace(locales.get("us"), resource_root=tmp_path))
    with pytest.raises(ValueError, match="no rules"):
        load_rules(config, replace(locales.get("us"), missingness_rules_file=None))
    config.set(
        "generate.missingness.rules",
        str(rules_file(tmp_path / "rules.yml", [{**rule(), "id": "virtual-visit"}])),
    )
    with pytest.raises(ValueError, match="Duplicate"):
        load_rules(config, locales.get("us"))


def test_generator_filters_before_notes_are_rendered(tmp_path, monkeypatch):
    p = Person(61)
    p.locale = locales.get("us")
    p.attributes.update(birth_date=START, first_name="Test", last_name="Case", gender="F")

    def process(person, time):
        encounter = person.record.encounter_start(time, "virtual")
        o = person.record.observation(time, HR, 777, "/min")
        o.category = "vital-signs"
        person.record.encounter_end(encounter, time + timedelta(hours=1))

    monkeypatch.setattr(Module, "get_module", lambda name: SimpleNamespace(process=process))
    generator = Generator.__new__(Generator)
    generator.options = GeneratorOptions()
    generator.options.reference_date = START + timedelta(days=1)
    generator.config = configuration(tmp_path)
    generator.module_list = ["fixture"]
    generator.missingness = MissingnessModel(generator.config, p.locale)
    generator._simulate_life(p)
    assert not p.record.observations
    assert "777" not in p.record.encounters[0].note_text
    assert p.missingness_truth[0]["observation"]["value"] == 777


def test_virtual_measurements_absent_from_fhir_bulk_csv_notes_and_present_in_truth(tmp_path):
    p = patient(value=777)
    config = configuration(
        tmp_path,
        **{
            "exporter.fhir.bulk_data": True,
            "exporter.csv.export": True,
            "exporter.text.export": True,
        },
    )
    MissingnessModel(config, p.locale).apply(p)
    write_notes(p)
    exporter = Exporter(config, p.locale)
    exporter.begin_run()
    exporter.export(p)
    exporter.run_post_completion({"total_generated": 1, "living": 1, "dead": 0})
    for path in (tmp_path / "fhir").rglob("*.json"):
        doc = json.loads(path.read_text())
        assert not any(e["resource"]["resourceType"] == "Observation" for e in doc.get("entry", []))
    assert not (tmp_path / "fhir/bulk/Observation.ndjson").exists()
    assert not list(csv.DictReader((tmp_path / "csv/observations.csv").open()))
    assert all("777" not in p.read_text() for p in (tmp_path / "notes").glob("*.txt"))
    rows = [
        json.loads(line)
        for line in (tmp_path / "truth/missingness/observations.ndjson").read_text().splitlines()
    ]
    assert len(rows) == 1 and rows[0]["observation"]["value"] == 777
    schema = json.loads(resource_path("missingness/truth.schema.json").read_text())
    jsonschema.validate(rows[0], schema)
    assert validate_directory(tmp_path, require_patients=1)["errors"] == 0


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def run(root, rules_path, workers=1, enabled=True):
    options = GeneratorOptions()
    options.seed, options.population_size, options.threads = 61, 3, workers
    options.reference_date = START
    options.min_age, options.max_age, options.locale = 0, 1, "es"
    config = configuration(
        root,
        **{
            "generate.missingness.enabled": enabled,
            "generate.missingness.rules": str(rules_path),
            "generate.modules.enabled": "allergies",
            "exporter.fhir.bulk_data": True,
            "exporter.csv.export": True,
        },
    )
    generator = Generator(options, config)
    generator.run()
    return generator


def test_actual_generation_replay_workers_and_archived_rules(tmp_path):
    path = rules_file(tmp_path / "scenario.yml", [rule(probability=0.5)])
    run(tmp_path / "one", path)
    run(tmp_path / "many", path, workers=2)
    left, right = tree(tmp_path / "one"), tree(tmp_path / "many")
    for name in left.keys() | right.keys():
        if name != "manifest.json":
            assert left[name] == right[name], name
    doc = json.loads(left["manifest.json"])
    assert doc["features"]["missingness"]["enabled"]
    summary = json.loads(left["truth/missingness/manifest.json"])
    assert summary["removed_observations"] > 0
    path.unlink()
    regenerate(tmp_path / "one/manifest.json", tmp_path / "replay", threads=2)
    assert tree(tmp_path / "one") == tree(tmp_path / "replay")
    assert validate_directory(tmp_path / "one", require_patients=3)["errors"] == 0


def test_disabled_mode_has_no_truth_or_behavior_change(tmp_path):
    path = rules_file(tmp_path / "rules.yml", [rule()])
    run(tmp_path / "output", path, enabled=False)
    assert not (tmp_path / "output/truth").exists()
    assert (
        json.loads((tmp_path / "output/manifest.json").read_text())["features"]["missingness"][
            "enabled"
        ]
        is False
    )


def test_reusing_dataset_fails_before_changing_old_manifest(tmp_path):
    root = tmp_path / "output"
    (root / "fhir").mkdir(parents=True)
    (root / "fhir/old.json").write_text("old")
    (root / "manifest.json").write_text("old manifest")
    config = configuration(root)
    generator = Generator(GeneratorOptions(), config)
    with pytest.raises(ValueError, match="new output"):
        generator.run()
    assert (root / "manifest.json").read_text() == "old manifest"
    assert (root / "fhir/old.json").read_text() == "old"


def test_csv_append_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="append"):
        Exporter(configuration(tmp_path, **{"exporter.csv.append_mode": True}), locales.get("us"))
