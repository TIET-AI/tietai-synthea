"""Known-parameter recovery, declared bounds, replay and failure semantics."""

import copy
import json
import shutil
from datetime import datetime

import numpy as np
import pytest
from click.testing import CliRunner

from synthea.cli import cli
from synthea.engine.calibrate import calibrate, evaluate, propose
from synthea.engine.calibration_parameters import (
    CalibrationError,
    catalog,
    load_overlay,
    make_overlay,
    patch_definition,
)
from synthea.engine.generator import Generator, GeneratorOptions
from synthea.export.dataset_manifest import regenerate
from synthea.helpers.config import Config
from tests.test_population_targets import file, target


@pytest.fixture
def fixture_modules(tmp_path):
    root = tmp_path / "modules"
    root.mkdir()
    for name, code in [
        ("hypertension", "59621000"),
        ("diabetes_fixture", "44054006"),
        ("copd", "185086009"),
    ]:
        doc = {
            "name": name,
            "states": {
                "Initial": {
                    "type": "Initial",
                    "distributed_transition": [
                        {"transition": "Visit", "distribution": 0.15},
                        {"transition": "Terminal", "distribution": 0.85},
                    ],
                },
                "Visit": {
                    "type": "Encounter",
                    "encounter_class": "ambulatory",
                    "direct_transition": "Diagnose",
                },
                "Diagnose": {
                    "type": "ConditionOnset",
                    "codes": [{"system": "SNOMED-CT", "code": code, "display": name}],
                    "direct_transition": "End",
                },
                "End": {"type": "EncounterEnd", "direct_transition": "Terminal"},
                "Terminal": {"type": "Terminal"},
            },
            "calibration": {
                "parameters": {
                    "probability": {
                        "mode": "set",
                        "paths": ["/states/Initial/distributed_transition/0/distribution"],
                        "bounds": [0.02, 0.9],
                        "initial": 0.15,
                    }
                }
            },
        }
        (root / (name + ".json")).write_text(json.dumps(doc))
    return root


def options(seed=56, population=300):
    o = GeneratorOptions()
    o.seed, o.population_size = seed, population
    o.reference_date, o.reference_date_explicit = datetime(2023, 1, 1), True
    o.min_age = o.max_age = 0
    o.locale = "us"
    return o


def config(directory, output):
    c = Config()
    c.set("generate.core_modules", False)
    c.set("generate.clinical_notes", False)
    c.set("generate.modules.directory", str(directory))
    c.set("exporter.baseDirectory", str(output))
    c.set("exporter.fhir.export", False)
    c.set("exporter.report.export", False)
    c.set("exporter.manifest.export", False)
    return c


def targets(tmp_path, min_samples=30):
    return file(
        tmp_path,
        *[
            target(
                id=n,
                stratification={},
                window_days=None,
                value=v,
                min_samples=min_samples,
                tolerance={
                    "type": "absolute",
                    "value": 0.08,
                    "rationale": "Known synthetic recovery test",
                },
                selector={"system": "http://snomed.info/sct", "codes": [code]},
            )
            for n, code, v in [
                ("htn", "59621000", 0.3),
                ("diabetes", "44054006", 0.55),
                ("copd", "185086009", 0.7),
            ]
        ],
    )


def test_bayesian_search_recovers_unknown_parameters():
    truth = np.array([0.27, 0.61, 0.78])
    points, losses = [np.array([0.1, 0.1, 0.1])], [float(np.sum((0.1 - truth) ** 2))]
    rng = np.random.RandomState(42)
    for _ in range(50):
        point = propose(points, losses, rng)
        points.append(point)
        losses.append(float(np.sum((point - truth) ** 2)))
    assert min(losses) < 0.002
    assert max(abs(points[int(np.argmin(losses))] - truth)) < 0.05


def test_real_gmf_search_and_overlay_are_reproducible(fixture_modules, tmp_path):
    names = ["hypertension", "diabetes_fixture", "copd"]
    path = targets(tmp_path)
    original = {p.name: p.read_bytes() for p in fixture_modules.glob("*.json")}
    reports = []
    for n in (1, 2):
        out = tmp_path / str(n)
        report = calibrate(
            path,
            names,
            out,
            options(),
            config(fixture_modules, tmp_path / "unused"),
            evaluations=35,
            validation_seed=91,
            validation_population=1000,
        )
        reports.append(report)
        assert report["fit_passed"] and report["validation_passed"]
        assert all(not row["passed"] for row in report["before"])
        assert all(row["passed"] for row in report["after"])
        assert (
            max(
                abs(report["parameters"][name + ".probability"] - truth)
                for name, truth in zip(names, [0.3, 0.55, 0.7])
            )
            < 0.13
        )
    assert (tmp_path / "1/overlay.yml").read_bytes() == (tmp_path / "2/overlay.yml").read_bytes()
    assert reports[0] == reports[1]
    assert original == {p.name: p.read_bytes() for p in fixture_modules.glob("*.json")}


def test_overlay_bounds_hashes_and_original_definition(fixture_modules, tmp_path):
    declarations = catalog(["hypertension"], fixture_modules)
    doc = declarations["hypertension"]["definition"]
    patched = patch_definition("hypertension", doc, {"hypertension.probability": 0.6})
    assert doc["states"]["Initial"]["distributed_transition"][0]["distribution"] == 0.15
    assert patched["states"]["Initial"]["distributed_transition"][0]["distribution"] == 0.6
    with pytest.raises(CalibrationError):
        make_overlay("us", {"hypertension.probability": 1.1}, declarations)
    path = tmp_path / "overlay.json"
    path.write_text(json.dumps(make_overlay("us", {"hypertension.probability": 0.6}, declarations)))
    with pytest.raises(CalibrationError, match="locale"):
        load_overlay(path, "es", fixture_modules)
    (fixture_modules / "hypertension.json").write_text(json.dumps(patched))
    with pytest.raises(CalibrationError, match="changed"):
        load_overlay(path, "us", fixture_modules)


def test_insufficient_data_cannot_be_optimized_into_success(fixture_modules, tmp_path):
    path = targets(tmp_path, min_samples=100)
    out = tmp_path / "insufficient"
    report = calibrate(
        path,
        ["hypertension", "diabetes_fixture", "copd"],
        out,
        options(population=10),
        config(fixture_modules, tmp_path / "unused"),
        evaluations=5,
    )
    assert report["status"] == "insufficient_data"
    assert not (out / "overlay.yml").exists()
    assert not report["history"]


def test_holdout_seed_and_budget_failures_are_visible(fixture_modules, tmp_path):
    path = targets(tmp_path)
    args = (
        path,
        ["hypertension", "diabetes_fixture", "copd"],
        tmp_path / "out",
        options(),
        config(fixture_modules, tmp_path / "unused"),
    )
    with pytest.raises(CalibrationError, match="Validation seed"):
        calibrate(*args, validation_seed=56)
    report = calibrate(*args, evaluations=1)
    assert report["status"] == "not_converged"
    assert not report["fit_passed"]
    assert (tmp_path / "out/overlay.yml").exists()


def test_cli_exits_nonzero_for_inadequate_cohort(fixture_modules, tmp_path):
    path = targets(tmp_path, min_samples=100)
    result = CliRunner().invoke(
        cli,
        [
            "calibrate",
            "--targets",
            str(path),
            "--modules",
            "hypertension,diabetes_fixture,copd",
            "-d",
            str(fixture_modules),
            "-o",
            str(tmp_path / "cli"),
            "-p",
            "1",
            "-a",
            "0",
            "-r",
            "20230101",
            "--evaluations",
            "1",
        ],
    )
    assert result.exit_code == 1 and "insufficient_data" in result.output


def test_parallel_evaluation_preserves_measurements(fixture_modules, tmp_path):
    path = targets(tmp_path)
    c = config(fixture_modules, tmp_path / "data")
    o = options(population=50)
    serial = evaluate(o, c, path)
    o.threads = 2
    assert evaluate(o, c, path) == serial


def test_overlay_and_custom_modules_survive_manifest_replay(fixture_modules, tmp_path):
    from tests.test_dataset_manifest import tree

    declarations = catalog(["hypertension"], fixture_modules)
    overlay_path = tmp_path / "overlay.json"
    overlay_path.write_text(
        json.dumps(make_overlay("us", {"hypertension.probability": 0.9}, declarations))
    )
    c = config(fixture_modules, tmp_path / "original")
    c.set("generate.calibration.overlay", str(overlay_path))
    c.set("exporter.manifest.export", True)
    c.set("exporter.json.export", True)
    c.set("exporter.report.export", True)
    Generator(options(population=4), c).run()
    original = tree(tmp_path / "original")
    overlay_path.unlink()
    shutil.rmtree(fixture_modules)
    regenerate(tmp_path / "original/manifest.json", tmp_path / "replay", threads=2)
    assert tree(tmp_path / "replay") == original


def test_overlay_does_not_leak_to_next_generation(fixture_modules, tmp_path):
    from synthea.engine.module import Module

    declarations = catalog(["hypertension"], fixture_modules)
    overlay_path = tmp_path / "overlay.json"
    overlay_path.write_text(
        json.dumps(make_overlay("us", {"hypertension.probability": 0.9}, declarations))
    )
    c = config(fixture_modules, tmp_path / "data")
    c.set("generate.calibration.overlay", str(overlay_path))
    Generator(options(population=1), c)
    state = Module.get_module("hypertension").states["Initial"]
    assert state.definition["distributed_transition"][0]["distribution"] == 0.9
    c.set("generate.calibration.overlay", "")
    Generator(options(population=1), c)
    state = Module.get_module("hypertension").states["Initial"]
    assert state.definition["distributed_transition"][0]["distribution"] == 0.15


def test_bad_module_parameter_path_is_rejected_before_simulation(fixture_modules):
    path = fixture_modules / "hypertension.json"
    doc = json.loads(path.read_text())
    doc["calibration"]["parameters"]["probability"]["paths"] = ["/states/missing/value"]
    path.write_text(json.dumps(doc))
    with pytest.raises(CalibrationError, match="path"):
        catalog(["hypertension"], fixture_modules)


def test_probability_mass_cannot_exceed_one():
    from synthea.helpers.resources import resource_path

    document = json.loads(resource_path("modules/metabolic_syndrome_disease.json").read_text())
    with pytest.raises(CalibrationError, match="exceed one"):
        patch_definition(
            "metabolic_syndrome_disease", document, {"metabolic_syndrome_disease.risk_scale": 4}
        )


def test_simulation_errors_cannot_produce_success(fixture_modules, tmp_path, monkeypatch):
    import importlib

    module = importlib.import_module("synthea.engine.calibrate")

    def fail(*args):
        raise RuntimeError("broken module")

    monkeypatch.setattr(module, "evaluate", fail)
    out = tmp_path / "error"
    with pytest.raises(CalibrationError, match="broken module"):
        calibrate(
            targets(tmp_path),
            ["hypertension"],
            out,
            options(),
            config(fixture_modules, tmp_path / "unused"),
        )
    assert json.loads((out / "report.json").read_text())["status"] == "simulation_error"
    assert not (out / "overlay.yml").exists()


def test_generate_cli_honors_custom_directory_and_module_filter(fixture_modules, tmp_path):
    out = tmp_path / "generated"
    result = CliRunner().invoke(
        cli,
        [
            "-d",
            str(fixture_modules),
            "-m",
            "hypertension",
            "-p",
            "1",
            "-a",
            "0",
            "-s",
            "56",
            "-r",
            "20230101",
            "-o",
            str(out),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads((out / "report/population.json").read_text())
    assert "hypertension" in report["module_state_hits"]
    assert all(n == 0 for n in report["module_state_hits"]["diabetes_fixture"].values())
    assert all(n == 0 for n in report["module_state_hits"]["copd"].values())
    manifest = json.loads((out / "manifest.json").read_text())
    assert "diabetes_fixture" not in manifest["enabled_modules"]
    assert "copd" not in manifest["enabled_modules"]


def test_bundled_calibration_reference_files_validate():
    from synthea.helpers.resources import resource_path
    from synthea.export.targets import load_reference

    for name in ("us-targets.yml", "us-bmi-targets.yml", "es-bmi-targets.yml"):
        document, digest = load_reference(resource_path("calibration/" + name))
        assert document["targets"] and len(digest) == 64
