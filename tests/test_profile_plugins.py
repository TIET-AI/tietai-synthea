"""Third-party profile registration, CLI selection and reproducible export (#138)."""

import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from synthea import locale as locales
from synthea.cli import cli
from synthea.engine.generator import Generator, GeneratorOptions, _init_worker
from synthea.export import profiles
from synthea.export.dataset_manifest import ManifestError, fingerprints, regenerate
from synthea.export.fhir import FHIRExporter
from synthea.helpers.config import Config
from synthea.world.health_record import Code
from synthea.world.person import Person

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
from locale_test import PACK  # noqa: E402
from locale_test.profile import PROFILE  # noqa: E402

BUILTINS = {
    p.code: p
    for p in (
        profiles.US_CORE_PROFILE,
        profiles.IPS_PROFILE,
        profiles.EHDS_PROFILE,
        profiles.NO_PROFILE,
    )
}


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    locales.get("us")
    monkeypatch.setattr(profiles, "_PROFILES", dict(BUILTINS))
    monkeypatch.setattr(profiles, "_origins", {})
    monkeypatch.setattr(profiles, "_discovered", False)
    yield


def entrypoint(loaded=PROFILE, name="test-core"):
    return SimpleNamespace(
        name=name, value="locale_test.profile:PROFILE", dist=None, load=Mock(return_value=loaded)
    )


def discover(monkeypatch, points):
    original = metadata.entry_points

    def entries(**kwargs):
        if kwargs.get("group") == "synthea.profiles":
            return points
        return original(**kwargs)

    monkeypatch.setattr(metadata, "entry_points", entries)


@pytest.mark.parametrize("factory", [False, True])
def test_entrypoint_instance_and_factory_are_lazy_and_loaded_once(monkeypatch, factory):
    point = entrypoint((lambda: PROFILE) if factory else PROFILE)
    discover(monkeypatch, [point])
    assert not point.load.called
    assert profiles.get(" TEST-CORE ") is PROFILE
    assert profiles.get("test-core") is PROFILE
    assert PROFILE in profiles.available()
    point.load.assert_called_once()
    assert profiles.origin("test-core")["value"] == point.value


def test_factory_can_use_builtin_profiles_without_recursive_discovery(monkeypatch):
    point = entrypoint(lambda: replace(profiles.get("ips"), code="custom-ips"))
    discover(monkeypatch, [point])
    assert profiles.get("custom-ips").composition
    point.load.assert_called_once()


@pytest.mark.parametrize("code", ["us-core", "US-CORE", " ips ", "ehds", "none", "test-core"])
def test_duplicate_registration_cannot_override_existing_codes(code):
    profiles.register(PROFILE)
    with pytest.raises(ValueError, match="already registered"):
        profiles.register(replace(PROFILE, code=code))
    assert profiles._PROFILES == {**BUILTINS, "test-core": PROFILE}


@pytest.mark.parametrize(
    "value,error",
    [
        (None, TypeError),
        ({"code": "test"}, TypeError),
        (replace(PROFILE, code=""), ValueError),
        (replace(PROFILE, code=" "), ValueError),
    ],
)
def test_invalid_registration_is_rejected(value, error):
    with pytest.raises(error):
        profiles.register(value)


@pytest.mark.parametrize("failure", ["load", "factory", "wrong-type", "duplicate"])
def test_broken_entrypoint_warns_without_stopping_other_profiles(monkeypatch, caplog, failure):
    point = entrypoint(name="broken")
    if failure == "load":
        point.load.side_effect = ImportError("fixture load failure")
    elif failure == "factory":
        point.load.return_value = Mock(side_effect=RuntimeError("fixture factory failure"))
    elif failure == "wrong-type":
        point.load.return_value = {"code": "broken"}
    else:
        point.load.return_value = replace(PROFILE, code="US-CORE")
    discover(monkeypatch, [point, entrypoint()])
    with caplog.at_level("WARNING"):
        assert profiles.get("test-core") is PROFILE
    assert profiles.get("us-core") is profiles.US_CORE_PROFILE
    assert "broken" in caplog.text


def test_python39_entrypoint_api(monkeypatch):
    point = entrypoint()

    def entries(**kwargs):
        if kwargs:
            raise TypeError("legacy API")
        return {"synthea.profiles": [point]}

    monkeypatch.setattr(metadata, "entry_points", entries)
    assert profiles.get("test-core") is PROFILE


def test_cli_lists_installed_profiles_and_help_does_not_discover(monkeypatch):
    point = entrypoint()
    discover(monkeypatch, [point])
    help_result = CliRunner().invoke(cli, ["--help"])
    assert help_result.exit_code == 0 and "--list-profiles" in help_result.output
    point.load.assert_not_called()
    result = CliRunner().invoke(cli, ["--list-profiles"])
    assert result.exit_code == 0, result.output
    assert "test-core" in result.output and PROFILE.name in result.output
    assert "synthea.profiles" in result.output
    assert "Generating" not in result.output


def test_cli_accepts_plugin_code_and_rejects_unknown_code(monkeypatch, tmp_path):
    discover(monkeypatch, [entrypoint()])
    captured = []
    monkeypatch.setattr(
        Generator, "run", lambda self: captured.append(self.config.get("exporter.fhir.profile"))
    )
    result = CliRunner().invoke(cli, ["--profile", "TEST-CORE", "-o", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert captured == ["test-core"]
    bad = CliRunner().invoke(cli, ["--profile", "typo"])
    assert bad.exit_code == 2 and "test-core" in bad.output


def test_fixture_locale_exports_custom_uris_and_selection_order(monkeypatch, tmp_path):
    discover(monkeypatch, [entrypoint()])
    p = Person(138)
    p.locale = PACK
    p.attributes.update(
        first_name="Ada", last_name="Fixture", gender="F", birth_date=datetime(1980, 1, 1)
    )
    p.init_health_record()
    event = datetime(2019, 1, 1)
    p.record.encounter_start(event, "ambulatory")
    p.record.condition_start(event, Code("SNOMED-CT", "123", "Test condition"))
    p.record.observation(event, Code("LOINC", "8867-4", "Heart rate"), 70, "/min").category = (
        "vital-signs"
    )
    p.record.finalize(event)
    c = Config()
    c.load()
    assert profiles.resolve(c, PACK) is PROFILE
    bundle = FHIRExporter(c, tmp_path, PACK).create_bundle(p)
    assert bundle["type"] == "collection"
    for entry in bundle["entry"]:
        r = entry["resource"]
        if r["resourceType"] in ("Patient", "Condition"):
            assert r["meta"]["profile"] == [PROFILE.profiles[r["resourceType"]]]
        elif r["resourceType"] == "Observation":
            assert r["meta"]["profile"] == [PROFILE.vital_signs_profile]
    c.set("exporter.fhir.profile", "none")
    assert profiles.resolve(c, PACK) is profiles.NO_PROFILE
    c.set("exporter.fhir.profile", "")
    c.set("exporter.fhir.use_us_core_ig", False)
    assert profiles.resolve(c, PACK) is profiles.NO_PROFILE
    c.set("exporter.fhir.profile", "test-core")
    assert profiles.resolve(c, PACK) is PROFILE


def generate(root, profile, workers=1):
    options = GeneratorOptions()
    options.seed, options.population_size = 138, 1
    options.threads = workers
    options.min_age, options.max_age = 0, 1
    options.reference_date = datetime(2020, 1, 1)
    config = Config()
    config.load()
    config.set("exporter.baseDirectory", str(root))
    config.set("exporter.fhir.profile", profile)
    config.set("generate.modules.enabled", "allergies")
    Generator(options, config).run()
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and p.name != "manifest.json"
    }


@pytest.mark.parametrize("code", ["us-core", "ips", "ehds", "none"])
def test_seeded_builtin_output_unchanged_by_plugin_discovery(monkeypatch, tmp_path, code):
    discover(monkeypatch, [])
    before = generate(tmp_path / "before", code)
    monkeypatch.setattr(profiles, "_discovered", False)
    discover(monkeypatch, [entrypoint()])
    assert profiles.get("test-core") is PROFILE
    after = generate(tmp_path / "after", code)
    assert before == after


def test_manifest_tracks_selected_profile_and_rejects_changed_or_missing_plugin(
    monkeypatch, tmp_path
):
    discover(monkeypatch, [entrypoint()])
    generate(tmp_path / "original", "test-core")
    manifest = tmp_path / "original/manifest.json"
    document = json.loads(manifest.read_text())
    assert document["export_profile"]["definition"]["profiles"] == PROFILE.profiles
    assert document["export_profile"]["entry_point"]["name"] == "test-core"
    regenerate(manifest, tmp_path / "replay")
    changed = replace(PROFILE, profiles={"Patient": "https://example.org/changed"})
    monkeypatch.setitem(profiles._PROFILES, "test-core", changed)
    with pytest.raises(ManifestError, match="export_profile"):
        regenerate(manifest, tmp_path / "changed")
    assert not (tmp_path / "changed").exists()
    monkeypatch.delitem(profiles._PROFILES, "test-core")
    with pytest.raises(ManifestError, match="export_profile"):
        regenerate(manifest, tmp_path / "missing")


@pytest.mark.parametrize("legacy", [False, True])
def test_selected_plugin_distribution_is_recorded(monkeypatch, legacy):
    point = entrypoint()
    if legacy:
        del point.dist
        monkeypatch.setattr(
            "synthea.export.dataset_manifest.distribution_map",
            lambda: {"locale_test": ["profile-fixture"]},
        )
    else:
        point.dist = SimpleNamespace(metadata={"Name": "profile-fixture"}, version="1.2.3")
    discover(monkeypatch, [point])
    original = metadata.version
    monkeypatch.setattr(
        metadata, "version", lambda name: "1.2.3" if name == "profile-fixture" else original(name)
    )
    c = Config()
    c.set("exporter.fhir.profile", "test-core")
    recorded = fingerprints(locales.get("us"), c)["export_profile"]
    assert recorded["package_versions"]["profile-fixture"] == "1.2.3"
    assert recorded["entry_point"]["distribution"] == (None if legacy else "profile-fixture")


def test_direct_registration_survives_spawned_workers_and_replay(tmp_path):
    profiles.register(PROFILE)
    before = generate(tmp_path / "one", "test-core")
    after = generate(tmp_path / "many", "test-core", workers=2)
    assert before == after
    regenerate(tmp_path / "one/manifest.json", tmp_path / "replay", threads=2)
    assert (tmp_path / "one/manifest.json").read_bytes() == (
        tmp_path / "replay/manifest.json"
    ).read_bytes()


@pytest.mark.parametrize("option", ["--list-locales", "--list-profiles"])
def test_python_module_entrypoint_can_list_plugins(option):
    result = subprocess.run(
        [sys.executable, "-m", "synthea.cli", option], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert "installed" in result.stdout and "us" in result.stdout


def test_worker_rejects_conflicting_installed_definition():
    profiles.register(PROFILE)
    changed = replace(PROFILE, profiles={"Patient": "https://example.org/different"})
    with pytest.raises(ValueError, match="differs between parent and worker"):
        _init_worker(GeneratorOptions(), Config(), changed)
