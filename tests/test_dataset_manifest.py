"""Round-trip and integrity acceptance for reproducible datasets (#74)."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from synthea.cli import cli
from synthea.engine.generator import Generator, GeneratorOptions
from synthea.export.dataset_manifest import (
    ARCHIVE,
    ManifestError,
    citation,
    encoded,
    read_manifest,
    regenerate,
)
from synthea.helpers.config import Config


def generate(root, seed=74, locale="us", **overrides):
    options = GeneratorOptions()
    options.seed, options.population_size = seed, 2
    options.min_age, options.max_age = 1, 2
    options.reference_date = datetime(2020, 1, 1)
    options.locale = locale
    config = Config()
    config.load()
    config.set("exporter.baseDirectory", str(root))
    config.set("exporter.use_uuid_filenames", True)
    config.set("generate.modules.enabled", "allergies")
    config.set("exporter.fhir.bulk_data", True)
    config.set("exporter.csv.export", True)
    config.set("exporter.json.export", True)
    for key, value in overrides.items():
        config.set(key.replace("__", "."), value)
    Generator(options, config).run()
    return root / "manifest.json"


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("locale", ["us", "es"])
def test_regeneration_matches_every_output_byte_including_manifest(tmp_path, locale):
    original, replay = tmp_path / "original", tmp_path / "replay"
    manifest = generate(original, locale=locale)
    result = CliRunner().invoke(
        cli, ["regenerate", str(manifest), "-o", str(replay), "--threads", "2"]
    )
    assert result.exit_code == 0, result.output
    assert "Verified sha256:" in result.output
    assert tree(original) == tree(replay)
    doc, _ = read_manifest(manifest)
    assert doc["modules"] and doc["locale"]["package_versions"]
    assert doc["statistics"]["total_generated"] == 2
    assert (
        doc["population_report"]["sha256"]
        == hashlib.sha256((original / "report/population.json").read_bytes()).hexdigest()
    )
    assert doc["features"]["scorecard"] == "not implemented"


def test_unseeded_generation_records_a_replayable_resolved_seed(tmp_path):
    manifest = generate(tmp_path / "source", seed=None)
    doc, _ = read_manifest(manifest)
    assert isinstance(doc["options"]["seed"], int)
    regenerate(manifest, tmp_path / "replayed")
    assert tree(manifest.parent) == tree(tmp_path / "replayed")


def test_external_targets_and_overlays_survive_removal_of_originals(tmp_path):
    targets, patches = tmp_path / "targets.yml", tmp_path / "patches.yml"
    targets.write_text("targets:\n  - {metric: /population/generated, min: 2, max: 2}\n")
    patches.write_text("patches: []\n")
    manifest = generate(
        tmp_path / "source",
        exporter__report__targets=str(targets),
        generate__module_patches=str(patches),
    )
    targets.unlink()
    patches.unlink()
    regenerate(manifest, tmp_path / "replayed")
    assert tree(manifest.parent) == tree(tmp_path / "replayed")


def test_append_run_preserves_initial_dataset_and_index(tmp_path):
    root = tmp_path / "source"
    generate(root)
    manifest = generate(root, seed=75, exporter__csv__append_mode=True)
    doc, _ = read_manifest(manifest)
    assert "csv/.synthea-rows.ndjson" in doc["initial_files"]
    regenerate(manifest, tmp_path / "replayed")
    assert tree(root) == tree(tmp_path / "replayed")


def test_companion_files_round_trip(tmp_path):
    pytest.importorskip("pydicom")
    pytest.importorskip("wfdb")
    manifest = generate(
        tmp_path / "source",
        exporter__companions__ecg=True,
        exporter__companions__dicom=True,
        generate__modules__enabled="myocardial_infarction",
        generate__module_patches=str(Path(__file__).parent / "fixtures/companion_acceptance.yml"),
    )
    assert len(list(manifest.parent.rglob("*.dcm"))) == 2
    regenerate(manifest, tmp_path / "replayed", threads=2)
    assert tree(manifest.parent) == tree(tmp_path / "replayed")


@pytest.fixture
def small_manifest(tmp_path):
    return generate(tmp_path / "source")


@pytest.mark.parametrize("field", ["engine", "modules", "locale", "environment"])
def test_incompatible_inputs_are_rejected_without_output(small_manifest, tmp_path, field):
    doc = json.loads(small_manifest.read_text())
    if field == "engine":
        doc[field]["version"] = "0.0.0"
    else:
        doc[field]["changed"] = True
    small_manifest.write_text(encoded(doc))
    with pytest.raises(ManifestError, match="Cannot regenerate"):
        regenerate(small_manifest, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()


def test_corrupt_archive_fails_before_generation(tmp_path):
    targets = tmp_path / "targets.yml"
    targets.write_text("targets: []\n")
    manifest = generate(tmp_path / "source", exporter__report__targets=str(targets))
    blob = next((manifest.parent / ARCHIVE).iterdir())
    blob.write_text("tampered")
    with pytest.raises(ManifestError, match="Missing or changed archived input"):
        regenerate(manifest, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()


def test_output_mismatch_does_not_publish_a_partial_dataset(small_manifest, tmp_path):
    doc = json.loads(small_manifest.read_text())
    doc["options"]["seed"] += 1
    small_manifest.write_text(encoded(doc))
    with pytest.raises(ManifestError, match="Regenerated output differs"):
        regenerate(small_manifest, tmp_path / "rejected")
    assert not (tmp_path / "rejected").exists()
    assert not list(tmp_path.glob(".synthea-regenerate-*"))


def test_regeneration_never_overwrites_existing_data(small_manifest, tmp_path):
    target = tmp_path / "existing"
    target.mkdir()
    (target / "keep.txt").write_text("keep me")
    with pytest.raises(ManifestError, match="must not already exist"):
        regenerate(small_manifest, target)
    assert (target / "keep.txt").read_text() == "keep me"


def test_manifest_rejects_parent_traversal(small_manifest, tmp_path):
    doc = json.loads(small_manifest.read_text())
    doc["initial_files"]["../escape"] = "0" * 64
    small_manifest.write_text(encoded(doc))
    with pytest.raises(ManifestError, match="Invalid relative path"):
        regenerate(small_manifest, tmp_path / "rejected")
    assert not (tmp_path / "escape").exists()


def test_secrets_are_not_recorded_and_replay_never_posts(tmp_path, monkeypatch):
    # A fake destination confirms the original run's side effect without making
    # network requests. Replay must disable it even if the manifest is edited.
    from synthea.export.exporter import FHIRServerExporter

    posted = []
    monkeypatch.setattr(FHIRServerExporter, "export", lambda self, *args: posted.append(True))
    manifest = generate(
        tmp_path / "source",
        exporter__fhir__server_url="https://user:secret@example.invalid/fhir",
        service__api_key="secret-value",
    )
    assert len(posted) == 2
    raw = manifest.read_text()
    assert "secret-value" not in raw and "user:secret" not in raw
    doc = json.loads(raw)
    doc["configuration"]["exporter.fhir.server_url"] = "https://example.invalid/fhir"
    manifest.write_text(encoded(doc))
    regenerate(manifest, tmp_path / "replayed")
    assert len(posted) == 2


def test_failed_run_invalidates_previous_success_manifest(tmp_path, monkeypatch):
    root = tmp_path / "source"
    generate(root)
    from synthea.export.run_output import RunOutput

    monkeypatch.setattr(
        RunOutput, "finish", lambda *args: (_ for _ in ()).throw(ValueError("failed"))
    )
    with pytest.raises(ValueError, match="failed"):
        generate(root)
    assert not (root / "manifest.json").exists()


def test_citation_and_explicit_doi_hook(small_manifest, monkeypatch):
    calls = []

    def register(document):
        calls.append(document["dataset_id"])
        return "10.1234/test-dataset"

    monkeypatch.setattr(
        "synthea.export.dataset_manifest.metadata.entry_points",
        lambda **kwargs: [SimpleNamespace(name="test", load=lambda: register)],
    )
    plain = CliRunner().invoke(cli, ["cite", str(small_manifest)])
    assert plain.exit_code == 0 and "sha256:" in plain.output
    assert calls == []
    assert "https://doi.org/10.1234/test-dataset" in citation(small_manifest, registrar="test")
    assert len(calls) == 1
    assert not (small_manifest.parent / "doi.txt").exists()


def test_manifest_can_be_disabled(tmp_path):
    manifest = generate(tmp_path / "source", exporter__manifest__export=False)
    assert not manifest.exists()


def test_downloaded_reference_cache_is_archived_and_restored(tmp_path, monkeypatch):
    from synthea.helpers.resources import resource_path

    cached = tmp_path / "cache"
    (cached / "providers").mkdir(parents=True)
    source = resource_path("providers/hospitals.csv").read_bytes()
    (cached / "providers/hospitals.csv").write_bytes(source.replace(b"HOSPITAL", b"TEST HOSPITAL"))
    monkeypatch.setenv("SYNTHEA_DATA_DIR", str(cached))
    manifest = generate(tmp_path / "source")
    doc, _ = read_manifest(manifest)
    assert "providers/hospitals.csv" in doc["cached_inputs"]
    shutil.rmtree(cached)
    regenerate(manifest, tmp_path / "replayed", threads=2)
    assert tree(manifest.parent) == tree(tmp_path / "replayed")
    assert os.environ["SYNTHEA_DATA_DIR"] == str(cached)


@pytest.mark.slow
def test_genomics_pack_round_trip(tmp_path):
    root = tmp_path / "source"
    command = [sys.executable, "-m", "synthea.cli"]
    subprocess.run(
        command
        + [
            "--population",
            "40",
            "--seed",
            "20261017",
            "--age",
            "55-85",
            "--reference-date",
            "20261001",
            "--genomics-cohort",
            "--regenerate-reference",
            "-c",
            "examples/genomics-oncology-pack-recipe.properties",
            "-o",
            str(root),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        command
        + [
            "regenerate",
            str(root / "manifest.json"),
            "-o",
            str(tmp_path / "replayed"),
            "--threads",
            "2",
        ],
        check=True,
        capture_output=True,
    )
    assert len(list((root / "genomics-oncology-pack").rglob("*.pdf"))) > 0
    assert tree(root) == tree(tmp_path / "replayed")


@pytest.mark.parametrize("content", ["[]", "null", "{}", "invalid"])
def test_malformed_manifest_reports_a_cli_error(tmp_path, content):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(content)
    result = CliRunner().invoke(cli, ["regenerate", str(manifest)])
    assert result.exit_code == 1 and "Error:" in result.output
