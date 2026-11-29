"""Issue #48: deliberate errors, complete linkage and exact duplicate counts."""

import copy
import csv
import json
import runpy
from datetime import date, datetime
from pathlib import Path

import pytest

from synthea.engine.generator import Generator, GeneratorOptions
from synthea.export.dataset_manifest import regenerate
from synthea.export.dirty_data import DirtyDataInjector, OPERATIONS, PREFIX, TAG, perturb, rng
from synthea.helpers.config import Config


def config(root, **overrides):
    result = Config()
    result.load()
    result.set("exporter.baseDirectory", str(root))
    result.set("exporter.dirty_data.enabled", True)
    result.set("exporter.dirty_data.seed", 48)
    result.set("generate.modules.enabled", "allergies")
    for key, value in overrides.items():
        result.set(key.replace("__", "."), value)
    return result


def run(root, count=3, workers=1, locale="es", **overrides):
    options = GeneratorOptions()
    options.population_size, options.seed, options.threads = count, 48, workers
    options.min_age, options.max_age = 0, 1
    options.reference_date = datetime(2020, 1, 1)
    options.locale = locale
    generator = Generator(options, config(root, **overrides))
    generator.run()
    return generator


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def patient():
    return {
        "resourceType": "Patient",
        "id": "p1",
        "gender": "male",
        "birthDate": "1980-02-29",
        "name": [{"given": ["José"], "family": "Muñoz García", "text": "José Muñoz García"}],
        "identifier": [{"system": "urn:synthetic", "value": "test-id"}],
        "address": [{"postalCode": "28001"}],
    }


@pytest.mark.parametrize("operation", OPERATIONS)
def test_each_perturbation_changes_only_its_intended_fields(operation):
    before = patient()
    if operation == "unit_mixup":
        before = {
            "resourceType": "Observation",
            "id": "o1",
            "valueQuantity": {"value": 150, "unit": "mg/dL", "code": "mg/dL"},
        }
    if operation == "timezone_shift":
        before = {
            "resourceType": "Encounter",
            "id": "e1",
            "period": {"start": "2020-01-01T10:00:00+00:00", "end": "2020-01-01T11:00:00+00:00"},
        }
    after = copy.deepcopy(before)
    assert perturb(after, operation, rng(48, operation))
    assert after != before and after["id"] == before["id"]
    if operation == "name_typo":
        assert len(after["name"][0]["given"][0]) == len("José") + 1
    elif operation == "name_transposition":
        assert sorted(after["name"][0]["given"][0]) == sorted("José")
    elif operation == "accent_stripping":
        assert after["name"][0] == {"given": ["Jose"], "family": "Munoz Garcia"}
    elif operation == "swapped_names":
        assert after["name"][0] == {"given": ["Muñoz García"], "family": "José"}
    elif operation == "birth_date_digit":
        date.fromisoformat(after["birthDate"])
        assert sum(a != b for a, b in zip(before["birthDate"], after["birthDate"])) == 1
    elif operation == "missing_identifiers":
        assert "identifier" not in after
    elif operation == "postal_truncation":
        assert after["address"][0]["postalCode"] == "2800"
    elif operation == "inconsistent_sex":
        assert after["gender"] == "female"
    elif operation == "unit_mixup":
        assert after["valueQuantity"] == {"value": 150, "unit": "mmol/L", "code": "mmol/L"}
    elif operation == "timezone_shift":
        for key in ("start", "end"):
            a, b = datetime.fromisoformat(before["period"][key]), datetime.fromisoformat(
                after["period"][key]
            )
            assert a.hour == b.hour and abs((a - b).total_seconds()) == 7200
    changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    allowed = {
        "name_typo": "name",
        "name_transposition": "name",
        "accent_stripping": "name",
        "swapped_names": "name",
        "birth_date_digit": "birthDate",
        "missing_identifiers": "identifier",
        "postal_truncation": "address",
        "inconsistent_sex": "gender",
        "unit_mixup": "valueQuantity",
        "timezone_shift": "period",
    }
    assert changed == {allowed[operation]}


def test_ineligible_values_remain_unchanged():
    for operation in OPERATIONS:
        resource = {"resourceType": "Patient", "id": "empty"}
        assert perturb(resource, operation, rng(1)) is False
        assert resource == {"resourceType": "Patient", "id": "empty"}


@pytest.mark.parametrize("value", [-0.1, 1.1, "nan", "inf", "bad", True])
def test_invalid_rates_fail_before_generation(tmp_path, value):
    with pytest.raises(ValueError, match="rates"):
        DirtyDataInjector(config(tmp_path, exporter__dirty_data__name_typo=value), tmp_path)
    assert not (tmp_path / "dirty").exists()


def test_disabled_injector_writes_nothing_and_does_not_change_clean_outputs(tmp_path):
    shared = {
        "exporter__csv__export": True,
        "exporter__fhir__bulk_data": True,
        "exporter__json__export": True,
    }
    run(tmp_path / "clean", exporter__dirty_data__enabled=False, **shared)
    run(
        tmp_path / "dirty",
        exporter__dirty_data__name_typo=1,
        exporter__dirty_data__duplicate_registration=1,
        **shared,
    )
    assert not (tmp_path / "clean/dirty").exists()
    for subdirectory in ("fhir", "report", "csv", "json"):
        assert tree(tmp_path / "clean" / subdirectory) == tree(tmp_path / "dirty" / subdirectory)
    doc = json.loads((tmp_path / "dirty/manifest.json").read_text())
    assert doc["features"]["dirty_data"] == {"enabled": True, "manifest": "dirty/manifest.json"}


def test_sequential_parallel_and_manifest_replay_match(tmp_path):
    options = {"exporter__dirty_data__" + name: 1 for name in OPERATIONS}
    options["exporter__dirty_data__duplicate_registration"] = 0.5
    run(tmp_path / "one", **options)
    run(tmp_path / "two", workers=2, **options)
    assert tree(tmp_path / "one/dirty") == tree(tmp_path / "two/dirty")
    regenerate(tmp_path / "one/manifest.json", tmp_path / "replayed", threads=2)
    assert tree(tmp_path / "one") == tree(tmp_path / "replayed")
    with (tmp_path / "one/dirty/linkage.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    manifest = json.loads((tmp_path / "one/dirty/manifest.json").read_text())
    counts = {}
    for row in rows:
        for operation in filter(None, row["perturbations"].split(";")):
            counts[operation] = counts.get(operation, 0) + 1
    assert counts == manifest["perturbations"]
    assert len([r for r in rows if r["resource_type"] == "Patient"]) == 5  # half-up rounding


@pytest.mark.slow
def test_ten_percent_of_one_thousand_patients_creates_exactly_one_hundred_duplicates(tmp_path):
    run(
        tmp_path,
        count=1000,
        workers=2,
        locale="us",
        exporter__fhir__export=False,
        exporter__report__export=False,
        exporter__dirty_data__duplicate_registration=0.10,
    )
    with (tmp_path / "dirty/linkage.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    patients = [row for row in rows if row["resource_type"] == "Patient"]
    duplicates = [row for row in patients if row["duplicate_of"]]
    assert len(patients) == 1100 and len(duplicates) == 100
    originals = {row["true_patient_id"]: row for row in patients if not row["duplicate_of"]}
    found = {}
    for path in (tmp_path / "dirty/fhir").glob("*.json"):
        bundle = json.loads(path.read_text(encoding="utf-8"))
        assert bundle["type"] == "collection" and TAG in bundle["meta"]["tag"]
        for entry in bundle["entry"]:
            if entry["resource"]["resourceType"] == "Patient":
                record = entry["resource"]
                assert record["id"] not in found
                found[record["id"]] = record
    assert len(found) == 1100
    for duplicate in duplicates:
        original = originals[duplicate["true_patient_id"]]
        assert duplicate["duplicate_of"] == original["record_id"]
        assert duplicate["provider_id"] != original["provider_id"]
        assert found[duplicate["record_id"]]["name"] != found[original["record_id"]]["name"]
        assert (
            found[duplicate["record_id"]]["identifier"]
            != found[original["record_id"]]["identifier"]
        )
    manifest = json.loads((tmp_path / "dirty/manifest.json").read_text())
    assert manifest["intentionally_dirty"] is True and manifest["duplicate_patients"] == 100


def test_repeat_run_removes_stale_owned_duplicates_and_replays(tmp_path):
    run(tmp_path / "original", exporter__dirty_data__duplicate_registration=1)
    run(tmp_path / "original", exporter__dirty_data__duplicate_registration=0)
    assert len(list((tmp_path / "original/dirty/fhir").glob("*.json"))) == 3
    regenerate(tmp_path / "original/manifest.json", tmp_path / "replayed")
    assert tree(tmp_path / "original") == tree(tmp_path / "replayed")


def test_unrelated_existing_files_are_preserved(tmp_path):
    run(tmp_path)
    (tmp_path / "dirty/keep.txt").write_text("unrelated")
    with pytest.raises(ValueError, match="intact owned dataset"):
        run(tmp_path)
    assert (tmp_path / "dirty/keep.txt").read_text() == "unrelated"


def test_failure_does_not_leave_a_success_manifest(tmp_path, monkeypatch):
    run(tmp_path)

    def fail(*args):
        raise RuntimeError("injected failure")

    monkeypatch.setattr(DirtyDataInjector, "write", fail)
    with pytest.raises(RuntimeError, match="injected failure"):
        run(tmp_path)
    assert not (tmp_path / "manifest.json").exists()
    assert not (tmp_path / "dirty/manifest.json").exists()
    assert not list(tmp_path.glob(".synthea-run-*"))


def test_dirty_manifest_is_mandatory_even_when_root_manifest_is_disabled(tmp_path):
    run(tmp_path, exporter__manifest__export=False)
    assert not (tmp_path / "manifest.json").exists()
    assert json.loads((tmp_path / "dirty/manifest.json").read_text())["intentionally_dirty"] is True


def test_duplicates_are_not_posted_to_the_fhir_server(tmp_path, monkeypatch):
    from synthea.export.exporter import FHIRServerExporter
    from synthea.export.fhir import FHIRExporter

    posted = []

    def capture(self, person, time):
        posted.append(
            FHIRExporter(self.config, tmp_path, person.locale).create_patient_entry(person)[
                "resource"
            ]
        )

    monkeypatch.setattr(FHIRServerExporter, "export", capture)
    run(
        tmp_path,
        exporter__fhir__server_url="https://example.invalid/fhir",
        exporter__dirty_data__duplicate_registration=1,
        exporter__dirty_data__name_typo=1,
    )
    assert len(posted) == 3
    for record in posted:
        dirty = json.loads((tmp_path / "dirty/fhir" / (record["id"] + ".json")).read_text())
        changed = next(
            e["resource"] for e in dirty["entry"] if e["resource"]["resourceType"] == "Patient"
        )
        assert record["name"] != changed["name"]
        assert TAG not in record.get("meta", {}).get("tag", [])


def test_single_provider_duplicate_has_a_new_synthetic_site_and_resolved_references(tmp_path):
    source = patient()
    source["managingOrganization"] = {"reference": "urn:uuid:site-1"}
    stage = tmp_path / "stage"
    stage.mkdir()
    bundle = {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {"fullUrl": "urn:uuid:p1", "resource": source},
            {
                "fullUrl": "urn:uuid:site-1",
                "resource": {"resourceType": "Organization", "id": "site-1"},
            },
        ],
    }
    # A payer also has resourceType Organization, but must never become a care site.
    bundle["entry"].append(
        {
            "fullUrl": "urn:uuid:payer",
            "resource": {
                "resourceType": "Organization",
                "id": "payer",
                "name": "Synthetic insurance payer",
            },
        }
    )
    (stage / "p1.json").write_text(json.dumps({"dirty_bundle": bundle}))
    injector = DirtyDataInjector(
        config(tmp_path, exporter__dirty_data__duplicate_registration=1), tmp_path
    )
    injector.begin()
    injector.write(stage)
    files = list((tmp_path / "dirty/fhir").glob("*.json"))
    assert len(files) == 2
    duplicate = json.loads(next(p for p in files if p.name != "p1.json").read_text())
    registration = next(
        e["resource"] for e in duplicate["entry"] if e["resource"]["resourceType"] == "Patient"
    )
    assert registration["managingOrganization"]["reference"] != "urn:uuid:site-1"
    assert registration["managingOrganization"]["reference"] != "urn:uuid:payer"
    assert registration["managingOrganization"]["reference"] in {
        e["fullUrl"] for e in duplicate["entry"]
    }
    assert all("request" not in e for e in duplicate["entry"])


def test_empi_example_scores_merges_and_splits_and_rejects_incomplete_predictions(tmp_path):
    score = runpy.run_path(str(Path(__file__).parents[1] / "examples/score_empi.py"))["score"]
    truth, predictions = tmp_path / "linkage.csv", tmp_path / "predictions.csv"
    truth.write_text(
        "resource_type,record_id,true_patient_id\nPatient,a,A\nPatient,b,A\nPatient,c,C\nPatient,d,C\nObservation,o,A\n"
    )
    predictions.write_text("record_id,cluster_id\na,X\nb,X\nc,X\nd,Y\n")
    result = score(truth, predictions)
    assert result["true_positive_pairs"] == 1 and result["false_positive_pairs"] == 2
    assert result["false_negative_pairs"] == 1 and result["records"] == 4
    assert result["precision"] == pytest.approx(1 / 3)
    assert result["recall"] == 0.5 and result["f1"] == pytest.approx(0.4)
    predictions.write_text("record_id,cluster_id\na,A\nb,A\nc,C\nd,C\n")
    assert score(truth, predictions)["f1"] == 1
    predictions.write_text("record_id,cluster_id\na,A\nb,A\nc,C\n")
    with pytest.raises(ValueError, match="exactly"):
        score(truth, predictions)
    predictions.write_text("")
    with pytest.raises(ValueError, match="required columns"):
        score(truth, predictions)
