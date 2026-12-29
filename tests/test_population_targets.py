"""Reference measurements must preserve denominators, windows and provenance."""

import copy
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from synthea import locale
from synthea.cli import cli
from synthea.engine.generator import Generator, GeneratorOptions
from synthea.export.population import PopulationReport
from synthea.export.targets import ReferenceTargets, TargetError, load_reference, measure
from synthea.helpers.config import Config
from synthea.world.health_record import Code
from synthea.world.person import Person

END = datetime(2023, 1, 1)
SNOMED = "http://snomed.info/sct"


def target(metric="condition_prevalence", **changes):
    value = {
        "id": "fixture",
        "label": "Fixture target",
        "metric": metric,
        "stratification": {"min_age": 20},
        "window_days": 30,
        "value": 0.5,
        "unit": "proportion",
        "tolerance": {"type": "absolute", "value": 0.01, "rationale": "Fixture tolerance"},
        "min_samples": 1,
        "definition": "Synthetic test definition",
        "source": {
            "title": "Authored fixture",
            "publisher": "PySynthea tests",
            "url": "https://example.org/fixture",
            "reference_period": "2023",
            "accessed": "2026-11-30",
            "licence": "Apache-2.0",
            "licence_url": "https://www.apache.org/licenses/LICENSE-2.0",
        },
    }
    if metric == "condition_prevalence":
        value["selector"] = {"system": SNOMED, "codes": ["123"]}
    elif metric.startswith("observation_"):
        value.update(
            selector={"system": "http://loinc.org", "codes": ["39156-5"]},
            observation_unit="kg/m2",
            unit="kg/m2",
        )
    elif metric == "mortality_rate":
        value.update(unit="1/year", window_days=365)
    value.update(changes)
    return value


def file(tmp_path, *targets):
    path = tmp_path / "targets.yml"
    path.write_text(
        yaml.safe_dump(
            {
                "schema": "tietai.population-targets/v1",
                "locale": "us",
                "version": "fixture-1",
                "targets": list(targets or [target()]),
            }
        )
    )
    return path


def person(seed=1, birth=datetime(1980, 1, 1), sex="F"):
    p = Person(seed)
    p.attributes.update(birth_date=birth, gender=sex, state="Massachusetts", region_code="MA")
    p.init_health_record()
    return p


def condition(p, start, stop=None, system="SNOMED-CT"):
    c = p.record.condition_start(start, Code(system, "123", "Test condition"))
    c.end_time = stop
    return c


@pytest.mark.parametrize("code,count", [("us", 12), ("es", 10)])
def test_bundled_targets_validate_with_provenance(code, count):
    pack = locale.get(code)
    document, digest = load_reference(pack.data_path(pack.targets_file))
    assert len(document["targets"]) == count and len(digest) == 64
    assert document["locale"] == code
    assert all(t["source"]["licence"] and t["definition"] for t in document["targets"])


@pytest.mark.parametrize(
    "change",
    [
        {"value": float("nan")},
        {"value": float("inf")},
        {"value": True},
        {"value": 1.1},
        {"unit": "percent"},
        {"metric": "typo"},
        {"stratification": {"min_age": 65, "max_age": 20}},
        {"stratification": {"sex": "female"}},
        {"tolerance": {"type": "absolute", "value": -1}},
        {"source": {}},
        {"window_days": -1},
        {"unrecognized": 1},
    ],
)
def test_invalid_target_fails_before_generation(tmp_path, change):
    with pytest.raises(TargetError):
        load_reference(file(tmp_path, target(**change)))


def test_duplicate_ids_and_metric_specific_fields_are_rejected(tmp_path):
    with pytest.raises(TargetError, match="Duplicate"):
        load_reference(file(tmp_path, target(), target()))
    for t in [
        target("observation_quantile"),
        target("medication_prevalence", window_days=None),
        target("mortality_rate", window_days=0),
        target("observation_fraction", threshold={"min": 40, "max": 20}),
    ]:
        with pytest.raises(TargetError):
            load_reference(file(tmp_path, t))


@pytest.mark.parametrize(
    "metric",
    ["condition_prevalence", "medication_prevalence", "mortality_rate", "observation_mean"],
)
def test_missing_window_is_a_validation_error(tmp_path, metric):
    t = target(metric)
    del t["window_days"]
    with pytest.raises(TargetError):
        load_reference(file(tmp_path, t))


def test_conditions_use_alive_denominator_and_interval_overlap():
    p = person()
    condition(p, END - timedelta(days=90), END - timedelta(days=31))
    assert measure(p, END, target())["value"] == 0
    assert measure(p, END, target(window_days=None))["value"] == 1
    p.record.conditions[0].end_time = END - timedelta(days=2)
    assert measure(p, END, target())["value"] == 1
    assert measure(p, END, target(window_days=0))["value"] == 0
    p.record.conditions[0].time = END + timedelta(days=1)
    assert measure(p, END, target())["value"] == 0
    p.attributes["death_date"] = END - timedelta(days=1)
    assert measure(p, END, target()) is None


def test_age_sex_region_and_system_filters():
    p = person()
    condition(p, END - timedelta(days=1), system="other")
    t = target(stratification={"min_age": 43, "max_age": 43, "sex": "F", "region": "MA"})
    assert measure(p, END, t) == {"value": 0}
    p.record.conditions[0].codes[0].system = SNOMED
    assert measure(p, END, t) == {"value": 1}
    for changes in ({"sex": "M"}, {"region": "NY"}, {"min_age": 44}, {"max_age": 42}):
        altered = copy.deepcopy(t)
        altered["stratification"].update(changes)
        assert measure(p, END, altered) is None


def test_recent_prescriptions_exclude_administrations_and_expired_courses():
    p = person()
    t = target("medication_prevalence", window_days=14)
    med = p.record.medication_start(END - timedelta(days=40), Code("RxNorm", "1", "Medicine"))
    med.end_time = END - timedelta(days=15)
    assert measure(p, END, t)["value"] == 0
    med.end_time = END - timedelta(days=1)
    assert measure(p, END, t)["value"] == 1
    med.administration = True
    assert measure(p, END, t)["value"] == 0


def test_latest_numeric_observation_and_components_require_exact_unit():
    p = person()
    t = target("observation_mean")
    code = Code("LOINC", "39156-5", "BMI")
    p.record.observation(END - timedelta(days=40), code, 99, "kg/m2")
    assert measure(p, END, t) == {"value": None}
    p.record.observation(END - timedelta(days=3), code, 31, "kg/m2")
    p.record.observation(END - timedelta(days=1), code, 50, "wrong unit")
    p.record.observation(END, code, float("nan"), "kg/m2")
    assert measure(p, END, t) == {"value": 31}
    panel = p.record.observation(END, Code("LOINC", "panel", "Panel"))
    panel.components = [(code, 28, "kg/m2")]
    assert measure(p, END, t) == {"value": 28}
    p.record.observation(END + timedelta(days=1), code, 99, "kg/m2")
    assert measure(p, END, t) == {"value": 28}


def test_mortality_uses_exposure_within_time_and_attained_age_boundaries():
    p = person(birth=datetime(1957, 7, 1))
    t = target("mortality_rate", stratification={"min_age": 65, "max_age": 65})
    m = measure(p, END, t)
    assert m["value"] == 0
    assert m["exposure"] == pytest.approx(184 / 365.25)
    p.attributes["death_date"] = datetime(2022, 10, 1)
    m = measure(p, END, t)
    assert m["value"] == 1 and m["exposure"] == pytest.approx(92 / 365.25)
    p.attributes["death_date"] = datetime(2022, 6, 30)
    assert measure(p, END, t) is None


def test_reference_aggregates_quantiles_thresholds_and_insufficient_data(tmp_path):
    targets = [
        target("observation_quantile", id="median", quantile=0.5, value=30),
        target("observation_fraction", id="obese", threshold={"min": 30}, unit="proportion"),
        target(id="empty", stratification={"min_age": 100}),
    ]
    ref = ReferenceTargets(file(tmp_path, *targets), "configured")
    for index, value in enumerate([20, 40]):
        p = person(index)
        p.record.observation(END, Code("LOINC", "39156-5", "BMI"), value, "kg/m2")
        ref.add(ref.sample(p, END))
    rows = ref.result()
    assert rows[0]["observed"] == 30 and rows[0]["passed"]
    assert rows[1]["observed"] == 0.5 and rows[1]["passed"]
    assert rows[2]["observed"] is None and rows[2]["status"] == "insufficient_data"
    ref.add(ref.sample(person(3), END))
    assert ref.result()[0]["status"] == "insufficient_data"  # coverage 2/3 < 80%


def test_report_reference_golden_and_relative_tolerance(tmp_path):
    t = target(tolerance={"type": "relative", "value": 0.1, "rationale": "Test"})
    ref = ReferenceTargets(file(tmp_path, t), "configured")
    yes, no = person(1), person(2)
    condition(yes, END - timedelta(days=2))
    ref.add(ref.sample(yes, END))
    ref.add(ref.sample(no, END))
    row = ref.result()[0]
    assert {
        key: row[key]
        for key in (
            "observed",
            "expected",
            "lower",
            "upper",
            "samples",
            "eligible",
            "coverage",
            "status",
            "passed",
        )
    } == {
        "observed": 0.5,
        "expected": 0.5,
        "lower": 0.45,
        "upper": 0.55,
        "samples": 2,
        "eligible": 2,
        "coverage": 1.0,
        "status": "pass",
        "passed": True,
    }


def test_locale_default_explicit_override_and_no_report(tmp_path):
    us = locale.get("us")
    c = Config()
    r = PopulationReport(c, us)
    assert r.reference.document["locale"] == "us"
    result = r.write(tmp_path, {}, {})
    assert result["targets_passed"] is False and result["target_policy"] == "informational"
    c.set("exporter.report.targets", str(file(tmp_path)))
    r = PopulationReport(c, us)
    assert len(r.reference.document["targets"]) == 1
    with pytest.raises(TargetError, match="targets missed"):
        r.write(tmp_path, {}, {})
    c.set("exporter.report.export", False)
    with pytest.raises(TargetError, match="require reporting"):
        PopulationReport(c, us)
    c.set("exporter.report.targets", "")
    assert PopulationReport(c, us).reference is None


def test_missing_or_mislabeled_pack_file_fails_early(tmp_path):
    pack = replace(locale.get("us"), resource_root=str(tmp_path), targets_file="absent.yml")
    with pytest.raises(TargetError, match="Missing declared"):
        PopulationReport(Config(), pack)
    file(tmp_path)
    with pytest.raises(TargetError, match="locale does not match"):
        PopulationReport(Config(), replace(pack, code="test", targets_file="targets.yml"))


def test_custom_pack_defaults_are_discovered_without_engine_changes(tmp_path):
    file(tmp_path)
    pack = replace(locale.get("us"), resource_root=str(tmp_path), targets_file="targets.yml")
    assert PopulationReport(Config(), pack).reference.provenance()["role"] == "locale:us"


def test_versioned_cli_target_is_a_gate(tmp_path):
    path = file(tmp_path)
    result = CliRunner().invoke(
        cli, ["-p", "0", "--targets", str(path), "-o", str(tmp_path / "out")]
    )
    assert result.exit_code == 1 and "Population targets missed" in result.output
    row = json.loads((tmp_path / "out/report/population.json").read_text())["targets"][0]
    assert row["status"] == "insufficient_data" and row["observed"] is None


@pytest.mark.parametrize("explicit", [False, True])
def test_reference_reports_match_across_workers_and_regenerate(tmp_path, explicit):
    from synthea.export.dataset_manifest import regenerate

    path = (
        file(
            tmp_path,
            target(
                "medication_prevalence",
                stratification={},
                tolerance={
                    "type": "absolute",
                    "value": 0.5,
                    "rationale": "Fixture accepts either outcome",
                },
            ),
        )
        if explicit
        else None
    )

    def generate(out, workers):
        c = Config()
        c.load()
        c.set("exporter.baseDirectory", str(out))
        c.set("generate.modules.enabled", "allergies")
        if path:
            c.set("exporter.report.targets", str(path))
        options = GeneratorOptions()
        options.population_size, options.seed, options.threads = 2, 55, workers
        options.min_age, options.max_age = 0, 1
        options.reference_date = END
        Generator(options, c).run()
        return (out / "report/population.json").read_bytes()

    before = generate(tmp_path / "one", 1)
    assert before == generate(tmp_path / "two", 2)
    if path:
        path.unlink()  # replay must restore the archived explicit target file
    regenerate(tmp_path / "one/manifest.json", tmp_path / "replayed", threads=2)
    assert before == (tmp_path / "replayed/report/population.json").read_bytes()
