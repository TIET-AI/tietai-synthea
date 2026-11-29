"""Reader-based acceptance and reference integrity for companion stubs (#50)."""

import importlib
import json
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from synthea.export.companions import CompanionExportError, Settings, ecg_context
from synthea.export.exporter import Exporter
from synthea.export.fhir import FHIRExporter
from synthea.export.validation import validate_bundle
from synthea.helpers.config import Config
from synthea.world.dicom import uid
from synthea.world.health_record import Code
from synthea.world.person import Person
from synthea.world.provider import Provider

WHEN = datetime(2020, 1, 2, 12)


def config(root, **changes):
    c = Config()
    c.load()
    c.set("exporter.baseDirectory", str(root))
    c.set("exporter.use_uuid_filenames", True)
    c.set("exporter.report.reference_date", "2021-01-01T00:00:00")
    c.set("exporter.report.export", False)
    c.set("exporter.companions.ecg", True)
    c.set("exporter.companions.dicom", True)
    for key, value in changes.items():
        c.set(key.replace("__", "."), value)
    return c


def person(seed=50):
    p = Person(seed)
    p.init_health_record()
    p.attributes.update(
        birth_date=datetime(1980, 1, 1), gender="F", first_name="Ana", last_name="García López"
    )
    encounter = p.record.encounter_start(WHEN, "ambulatory")
    encounter.provider = Provider(
        "test-provider",
        "Test Hospital",
        "hospital",
        "Test street",
        "Test city",
        "Test state",
        "12345",
        (40, -3),
        "",
    )
    p.record.observation(WHEN, Code("LOINC", "8867-4", "Heart rate"), 90.0, "/min")
    p.record.procedure(
        WHEN + timedelta(minutes=1), Code("SNOMED-CT", "268400002", "12 lead electrocardiogram")
    )
    p.record.procedure(
        WHEN + timedelta(minutes=2), Code("SNOMED-CT", "29303009", "Electrocardiographic procedure")
    )
    study = p.record.imaging_study(WHEN, Code("SNOMED-CT", "168537006", "Chest X-ray"))
    study.dicom_uid = uid(p)
    study.series = [
        {
            "uid": uid(p),
            "modality": Code("DICOM-DCM", "DX", "Digital radiography"),
            "instances": [
                {
                    "uid": uid(p),
                    "sop_class": Code("DICOM-SOP", "1.2.840.10008.5.1.4.1.1.1.1", "DX image"),
                    "title": "Synthetic projection",
                }
                for _ in range(2)
            ],
        }
    ]
    p.record.encounter_end(encounter, WHEN + timedelta(hours=1))
    return p


@pytest.fixture
def readers():
    return pytest.importorskip("pydicom"), pytest.importorskip("wfdb")


def export(root, p=None, **changes):
    p = p or person()
    c = config(root, **changes)
    exporter = Exporter(c)
    exporter.begin_run()
    exporter.export(p)
    exporter.run_post_completion({"rejected": 0})
    return p, FHIRExporter(c, root).create_bundle(p)


def test_dicom_readers_pixels_and_fhir_identifiers(tmp_path, readers):
    pydicom, _ = readers
    p, bundle = export(tmp_path)
    study = next(
        e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "ImagingStudy"
    )
    actual = list(tmp_path.rglob("*.dcm"))
    assert len(actual) == study["numberOfInstances"] == 2
    instances = {i["uid"]: i for s in study["series"] for i in s["instance"]}
    for path in actual:
        ds = pydicom.dcmread(path)
        assert "urn:oid:" + ds.StudyInstanceUID == study["identifier"][0]["value"]
        assert ds.SeriesInstanceUID == study["series"][0]["uid"]
        assert "urn:oid:" + ds.SOPClassUID == instances[ds.SOPInstanceUID]["sopClass"]["code"]
        assert ds.file_meta.MediaStorageSOPInstanceUID == ds.SOPInstanceUID
        assert ds.file_meta.MediaStorageSOPClassUID == ds.SOPClassUID
        assert ds.PatientID == p.uuid
        assert str(ds.PatientName) == "García López^Ana"
        assert ds.pixel_array.shape == (64, 64)
        assert ds.pixel_array.dtype == np.uint8
        assert len(np.unique(ds.pixel_array)) > 1
        assert ds.ConversionType == "WSD"
        assert ds.ImageType == ["DERIVED", "SECONDARY"]


def test_wfdb_leads_duration_rate_and_attachment_links(tmp_path, readers):
    _, wfdb = readers
    p, bundle = export(
        tmp_path,
        exporter__companions__ecg__duration_seconds=4,
        exporter__companions__ecg__sample_rate=250,
    )
    headers = list(tmp_path.rglob("*.hea"))
    assert len(headers) == 2
    for path in headers:
        record = wfdb.rdrecord(str(path.with_suffix("")))
        assert record.n_sig == 12 and record.sig_len == 1000 and record.fs == 250
        assert record.sig_name == [
            "I",
            "II",
            "III",
            "aVR",
            "aVL",
            "aVF",
            "V1",
            "V2",
            "V3",
            "V4",
            "V5",
            "V6",
        ]
        assert record.units == ["mV"] * 12
        assert np.isfinite(record.p_signal).all()
        assert all(np.ptp(record.p_signal[:, i]) > 0 for i in range(12))
        assert record.base_date == WHEN.date()
        assert any('"heart_rate_bpm": 90.0' in comment for comment in record.comments)
        assert any("NOT DIAGNOSTIC" in comment for comment in record.comments)
    assert validate_bundle(bundle) == []
    resources = {e["fullUrl"]: e["resource"] for e in bundle["entry"]}
    docs = [
        r
        for r in resources.values()
        if r["resourceType"] == "DocumentReference"
        and r.get("description", "").startswith("Synthetic")
    ]
    assert len(docs) == 4
    for doc in docs:
        assert doc["subject"]["reference"] == "urn:uuid:" + p.uuid
        assert doc["context"]["related"][0]["reference"] in resources
        for item in doc["content"]:
            assert (tmp_path / item["attachment"]["url"]).is_file()
    for resource in resources.values():
        for extension in resource.get("extension", []):
            if "valueReference" in extension:
                assert extension["valueReference"]["reference"] in resources


def test_heart_rate_and_rhythm_use_the_procedure_time():
    p = person()
    procedure = p.record.procedures[0]
    p.set_vital_sign("Heart Rate", 180, "/min", WHEN + timedelta(days=20))
    future = p.record.observation(
        WHEN + timedelta(days=1), Code("LOINC", "8867-4", "Heart rate"), 150, "/min"
    )
    af = p.record.condition_start(WHEN + timedelta(days=2), Code("SNOMED-CT", "49436004", "AF"))
    assert ecg_context(p, procedure) == {
        "heart_rate_bpm": 90.0,
        "heart_rate_source": "recorded-heart-rate",
        "rhythm": "sinus-stub",
    }
    af.time = WHEN - timedelta(days=1)
    assert ecg_context(p, procedure)["rhythm"] == "atrial-fibrillation-stub"
    af.end_time = WHEN
    assert ecg_context(p, procedure)["rhythm"] == "sinus-stub"
    p.record.observations = [future]
    assert ecg_context(p, procedure)["heart_rate_source"] == "fallback-72-bpm"


def test_af_changes_waveform_without_consuming_patient_rng(tmp_path, readers):
    _, wfdb = readers
    p = person()
    initial = p.random.getstate()
    export(tmp_path / "normal", p)
    assert p.random.getstate() == initial
    p.record.condition_start(WHEN - timedelta(days=1), Code("SNOMED-CT", "49436004", "AF"))
    initial = p.random.getstate()
    export(tmp_path / "af", p)
    assert p.random.getstate() == initial
    a = wfdb.rdrecord(str(next((tmp_path / "normal").rglob("*.hea")).with_suffix("")))
    b = wfdb.rdrecord(str(next((tmp_path / "af").rglob("*.hea")).with_suffix("")))
    assert (
        not np.array_equal(a.d_signal, b.d_signal)
        if a.d_signal is not None
        else not np.array_equal(a.p_signal, b.p_signal)
    )


@pytest.mark.parametrize("profile", ["ips", "ehds"])
def test_document_profiles_keep_companion_reference_closure(tmp_path, readers, profile):
    export(tmp_path, exporter__fhir__profile=profile)
    seen = 0
    for path in (tmp_path / "fhir").rglob("*.json"):
        bundle = json.loads(path.read_text())
        assert validate_bundle(bundle) == []
        resources = {e["fullUrl"]: e["resource"] for e in bundle["entry"]}
        for resource in resources.values():
            for ext in resource.get("extension", []):
                if "valueReference" in ext:
                    assert ext["valueReference"]["reference"] in resources
                    seen += 1
    assert seen > 0


@pytest.mark.parametrize(
    "key,value",
    [
        ("duration_seconds", "nan"),
        ("duration_seconds", 0),
        ("duration_seconds", 10000),
        ("sample_rate", 250.5),
        ("sample_rate", 0),
        ("sample_rate", "inf"),
    ],
)
def test_invalid_sampling_settings_fail_before_generation(tmp_path, key, value):
    c = config(tmp_path)
    c.set("exporter.companions.ecg." + key, value)
    with pytest.raises(ValueError, match="Companion ECG"):
        Exporter(c)


def test_missing_optional_dependency_is_actionable(tmp_path):
    original = importlib.import_module

    def missing(name, *args, **kwargs):
        if name in {"wfdb", "pydicom"}:
            raise ImportError("missing")
        return original(name, *args, **kwargs)

    with patch("synthea.export.companions.importlib.import_module", side_effect=missing):
        with pytest.raises(ImportError, match=r"tietai-synthea\[companions\]"):
            Exporter(config(tmp_path))


def test_disabled_companions_do_not_import_optional_dependencies(tmp_path):
    original = importlib.import_module

    def guarded(name, *args, **kwargs):
        assert name not in {"wfdb", "pydicom"}
        return original(name, *args, **kwargs)

    with patch("synthea.export.companions.importlib.import_module", side_effect=guarded):
        c = config(tmp_path, exporter__companions__ecg=False, exporter__companions__dicom=False)
        exporter = Exporter(c)
        assert exporter.companions is None
    assert not (tmp_path / "companions").exists()


def test_file_failure_aborts_before_publishing_references(tmp_path, readers):
    exporter = Exporter(config(tmp_path))
    with patch.object(exporter.companions, "_dicom", side_effect=OSError("disk full")):
        with pytest.raises(CompanionExportError, match="disk full"):
            exporter.export(person())
    assert not list(tmp_path.rglob("*.json"))
    assert not list(tmp_path.glob(".synthea-companions-*"))


def test_only_living_filter_applies_to_companions(tmp_path, readers):
    p = person()
    p.alive = False
    p.attributes["death_date"] = WHEN + timedelta(days=1)
    export(tmp_path, p, exporter__only_living=True)
    assert not (tmp_path / "companions").exists()


def test_invalid_dicom_uid_cannot_escape_output_directory(tmp_path, readers):
    p = person()
    p.record.imaging_studies[0].series[0]["instances"][0]["uid"] = "../../escape"
    with pytest.raises(CompanionExportError, match="valid Study"):
        export(tmp_path, p)
    assert not list(tmp_path.rglob("*.dcm"))


def test_dictionary_modality_matches_the_fhir_series(tmp_path, readers):
    pydicom, _ = readers
    p = person()
    p.record.imaging_studies[0].series[0]["modality"] = {"system": "DICOM-DCM", "code": "DX"}
    _, bundle = export(tmp_path, p)
    study = next(
        e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "ImagingStudy"
    )
    assert (
        pydicom.dcmread(next(tmp_path.rglob("*.dcm"))).Modality
        == study["series"][0]["modality"]["code"]
        == "DX"
    )


def test_duplicate_instance_uid_fails_without_publishing_files(tmp_path, readers):
    p = person()
    instances = p.record.imaging_studies[0].series[0]["instances"]
    instances[1]["uid"] = instances[0]["uid"]
    with pytest.raises(CompanionExportError, match="Duplicate companion SOP"):
        export(tmp_path, p)
    assert not list(tmp_path.rglob("*.dcm"))


def test_server_push_requires_hosted_attachment_urls(tmp_path):
    with pytest.raises(ValueError, match="base_url"):
        Settings(config(tmp_path, exporter__fhir__server_url="https://example.test/fhir"))
    c = config(tmp_path, exporter__companions__base_url="https://example.test/datasets/run/")
    bundle = FHIRExporter(c, tmp_path).create_bundle(person())
    urls = [
        item["attachment"]["url"]
        for e in bundle["entry"]
        for item in e["resource"].get("content", [])
        if "url" in item["attachment"]
    ]
    assert urls and all(
        url.startswith("https://example.test/datasets/run/companions/") for url in urls
    )


def _worker_export(args):
    root, seed = args
    export(Path(root), person(seed))


def test_companion_and_fhir_bytes_match_across_processes(tmp_path, readers):
    for seed in [51, 52]:
        _worker_export((str(tmp_path / "seq"), seed))
    with ProcessPoolExecutor(max_workers=2) as pool:
        list(pool.map(_worker_export, [(str(tmp_path / "parallel"), seed) for seed in [51, 52]]))

    def files(root):
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    assert files(tmp_path / "seq") == files(tmp_path / "parallel")


def test_bulk_export_retains_companion_documents(tmp_path, readers):
    export(tmp_path, exporter__fhir__bulk_data=True)
    docs = [
        json.loads(line)
        for line in (tmp_path / "fhir/bulk/DocumentReference.ndjson").read_text().splitlines()
    ]
    companions = [doc for doc in docs if doc.get("description", "").startswith("Synthetic")]
    assert len(companions) == 4
    assert all(
        doc["context"]["related"][0]["reference"].startswith(("Procedure/", "ImagingStudy/"))
        for doc in companions
    )


def test_cli_generates_companions_identically_with_workers(tmp_path, readers):
    pydicom, wfdb = readers
    recipe = tmp_path / "companions.properties"
    patches = Path(__file__).parent / "fixtures/companion_acceptance.yml"
    recipe.write_text(
        "exporter.companions.ecg = true\nexporter.companions.dicom = true\n"
        "exporter.use_uuid_filenames = true\nexporter.fhir.bulk_data = true\n"
        "generate.modules.enabled = myocardial_infarction\n"
        f"generate.module_patches = {patches.resolve()}\n"
    )
    snapshots = []
    for threads in (1, 2):
        root = tmp_path / str(threads)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "synthea.cli",
                "-p",
                "2",
                "-s",
                "50",
                "-a",
                "1-2",
                "-r",
                "20200101",
                "--threads",
                str(threads),
                "-c",
                str(recipe),
                "-o",
                str(root),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        images, records = list(root.rglob("*.dcm")), list(root.rglob("*.hea"))
        assert len(images) == len(records) == 2
        for path in images:
            assert pydicom.dcmread(path).pixel_array.shape == (64, 64)
        for path in records:
            record = wfdb.rdrecord(str(path.with_suffix("")))
            assert record.n_sig == 12 and record.sig_len == 5000
        snapshots.append(
            # Independent runs have different provenance timestamps/worker
            # counts; patient artifacts and captured inputs must still match.
            {
                str(p.relative_to(root)): p.read_bytes()
                for p in root.rglob("*")
                if p.is_file() and p != root / "manifest.json"
            }
        )
    assert snapshots[0] == snapshots[1]
